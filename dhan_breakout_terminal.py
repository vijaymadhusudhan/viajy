"""
Dhan Index Options - Live Breakout Terminal (Custom Lot Sizing)

Fixed revision. Every behavioural change is tagged with a `# FIX:` comment.
See CODE_REVIEW.md for the full audit trail of what was wrong and why.

Requires: pip install requests dhanhq   (dhanhq only needed for LIVE orders;
paper mode works without it)
"""

import tkinter as tk
from tkinter import ttk, messagebox
import threading
import time
import json
import os
import requests
from datetime import datetime, timezone, timedelta

# DhanHQ SDK Import Handler
# FIX(L): SDK import must be fully optional - the original fallback still
# raised ImportError when dhanhq was not installed, which blocked PAPER mode
# even though paper trading never touches the SDK.
try:
    from dhanhq import dhanhq, DhanContext
except ImportError:
    try:
        from dhanhq import dhanhq
        DhanContext = None
    except ImportError:
        dhanhq = None
        DhanContext = None

CONFIG_FILE = "dhan_config.json"
BASE_URL_V2 = "https://api.dhan.co/v2"
BASE_URL_V1 = "https://api.dhan.co"

# FIX(3): Lot-size defaults were years out of date. NSE revised index lots
# effective Jan 2026 contracts (NIFTY 75->65, BANKNIFTY 35->30, FINNIFTY
# 65->60, MIDCPNIFTY 140->120); SENSEX went 10->20 in 2025. Wrong defaults
# produce DH-905 "lot size not multiple" rejections on live orders.
INDEX_PRESETS = {
    "NIFTY 50": {"seg": "IDX_I", "opt_seg": "NSE_FNO", "id": "13", "step": 50, "default_lot": 65, "inst": "INDEX"},
    "NIFTY BANK": {"seg": "IDX_I", "opt_seg": "NSE_FNO", "id": "25", "step": 100, "default_lot": 30, "inst": "INDEX"},
    "FINNIFTY": {"seg": "IDX_I", "opt_seg": "NSE_FNO", "id": "27", "step": 50, "default_lot": 60, "inst": "INDEX"},
    "MIDCPNIFTY": {"seg": "IDX_I", "opt_seg": "NSE_FNO", "id": "44", "step": 25, "default_lot": 120, "inst": "INDEX"},
    "SENSEX": {"seg": "IDX_I", "opt_seg": "BSE_FNO", "id": "51", "step": 100, "default_lot": 20, "inst": "INDEX"}
}

STRIKE_OFFSETS = {
    "ITM 2": -2,
    "ITM 1": -1,
    "ATM": 0,
    "OTM 1": 1,
    "OTM 2": 2
}

TIMEFRAMES = {
    "1 Min": 1,
    "3 Min": 3,
    "5 Min": 5,
    "15 Min": 15,
    "30 Min": 30,
    "1 Hour": 60
}

# FIX(9): All session-clock decisions must use IST, not the machine's local
# timezone, so the 15:15 square-off fires correctly even on a non-IST box.
IST = timezone(timedelta(hours=5, minutes=30))


def now_ist():
    return datetime.now(IST)


class DhanDirectAPIClient:
    # Dhan docs: marketfeed (ltp/ohlc/quote) is capped at 1 request/second;
    # option chain at 1 request/3 seconds. The original client fired LTP
    # polls every 0.4s (2.5-5 req/s) which gets the token throttled
    # mid-trade. FIX(2): enforce the limit client-side.
    MARKETFEED_MIN_INTERVAL = 1.05

    def __init__(self, client_id, access_token):
        self.client_id = "".join(client_id.split())
        self.access_token = "".join(access_token.split())
        self.session = requests.Session()
        self.session.headers.update({
            "access-token": self.access_token,
            "client-id": self.client_id,
            "Content-Type": "application/json",
            "Accept": "application/json"
        })
        self.cached_chain_data = None
        self._mf_lock = threading.Lock()
        self._last_mf_call = 0.0

    def _respect_marketfeed_rate_limit(self):
        """FIX(2): guarantee >=1s spacing between marketfeed calls."""
        with self._mf_lock:
            wait = self.MARKETFEED_MIN_INTERVAL - (time.monotonic() - self._last_mf_call)
            if wait > 0:
                time.sleep(wait)
            self._last_mf_call = time.monotonic()

    @staticmethod
    def _safe_float(v):
        """FIX(12): never let a malformed feed value ('NA', None, dict...)
        raise inside the recursive extractor - a crash here silently drops
        every LTP poll to the slower fallbacks."""
        if isinstance(v, bool) or v is None:
            return None
        try:
            return float(v)
        except (TypeError, ValueError):
            return None

    def get_fund_limits(self):
        for url in [f"{BASE_URL_V2}/fundlimit", f"{BASE_URL_V1}/fundlimit"]:
            try:
                r = self.session.get(url, timeout=5)
                if r.status_code == 200:
                    return r.json()
                elif r.status_code in [401, 403]:
                    return {"status": "failure", "remarks": "401 Unauthorized - Access Token has expired or is invalid."}
            except Exception:
                continue
        return {"status": "failure", "remarks": "Unable to connect to Dhan API servers."}

    def get_expiry_list(self, underlying_scrip, underlying_seg):
        try:
            payload = {"UnderlyingScrip": int(underlying_scrip), "UnderlyingSeg": underlying_seg}
            r = self.session.post(f"{BASE_URL_V2}/optionchain/expirylist", json=payload, timeout=6)
            if r.status_code == 200:
                data = r.json()
                if data.get("status") == "success":
                    return [str(x).strip() for x in data.get("data", []) if str(x).strip()]
            return []
        except Exception:
            return []

    def _extract_price_recursive(self, data, target_sec_id):
        target_str = str(target_sec_id)
        if isinstance(data, dict):
            if target_str in data:
                sub = data[target_str]
                if isinstance(sub, (int, float)):
                    price = self._safe_float(sub)
                    if price is not None and price > 0:
                        return price
                if isinstance(sub, dict):
                    for k in ["last_price", "lastPrice", "ltp", "Ltp", "close", "previous_close", "prev_close", "price"]:
                        if k in sub:
                            price = self._safe_float(sub[k])
                            if price is not None and price > 0:
                                return price

            sec_val = str(data.get("securityId") or data.get("security_id") or data.get("sec_id") or "")
            if sec_val == target_str:
                for k in ["last_price", "lastPrice", "ltp", "Ltp", "close", "previous_close", "prev_close", "price"]:
                    if k in data:
                        price = self._safe_float(data[k])
                        if price is not None and price > 0:
                            return price

            for v in data.values():
                res = self._extract_price_recursive(v, target_sec_id)
                if res is not None:
                    return res

        elif isinstance(data, list):
            for item in data:
                res = self._extract_price_recursive(item, target_sec_id)
                if res is not None:
                    return res

        return None

    def get_market_ltp(self, seg, sec_id):
        sec_int = int(sec_id)
        payload = {seg: [sec_int]}

        self._respect_marketfeed_rate_limit()
        try:
            r = self.session.post(f"{BASE_URL_V2}/marketfeed/ltp", json=payload, timeout=4)
            if r.status_code == 200:
                price = self._extract_price_recursive(r.json(), sec_id)
                if price is not None and price > 0:
                    return price
        except Exception:
            pass

        # FIX(2): try the (free) cached option chain before burning another
        # throttled request on /marketfeed/quote.
        if self.cached_chain_data:
            price = self._extract_price_recursive(self.cached_chain_data, sec_id)
            if price is not None and price > 0:
                return price

        self._respect_marketfeed_rate_limit()
        try:
            r_q = self.session.post(f"{BASE_URL_V2}/marketfeed/quote", json=payload, timeout=4)
            if r_q.status_code == 200:
                price = self._extract_price_recursive(r_q.json(), sec_id)
                if price is not None and price > 0:
                    return price
        except Exception:
            pass

        return None

    def get_market_ltp_batch(self, request_map):
        """FIX(2): Dhan allows up to 1000 instruments per marketfeed request.
        Batching spot + option into ONE call keeps the poll loop inside the
        1 req/sec limit instead of doubling it while a position is open.
        request_map: {"IDX_I": [13], "NSE_FNO": [49081]}
        Returns: {"13": 25642.8, "49081": 134.5} (only resolved ids)."""
        payload = {seg: [int(i) for i in ids] for seg, ids in request_map.items()}
        self._respect_marketfeed_rate_limit()
        try:
            r = self.session.post(f"{BASE_URL_V2}/marketfeed/ltp", json=payload, timeout=4)
            if r.status_code == 200:
                body = r.json()
                found = {}
                for seg, ids in payload.items():
                    for sid in ids:
                        price = self._extract_price_recursive(body, sid)
                        if price is not None and price > 0:
                            found[str(sid)] = price
                if found:
                    return found
        except Exception:
            pass

        fallback = {}
        if self.cached_chain_data:
            for seg, ids in payload.items():
                for sid in ids:
                    price = self._extract_price_recursive(self.cached_chain_data, sid)
                    if price is not None and price > 0:
                        fallback[str(sid)] = price
        return fallback

    def get_option_chain(self, underlying_scrip, underlying_seg, expiry):
        payload = {
            "UnderlyingScrip": int(underlying_scrip),
            "UnderlyingSeg": underlying_seg,
            "Expiry": expiry
        }
        for attempt in range(2):
            try:
                r = self.session.post(f"{BASE_URL_V2}/optionchain", json=payload, timeout=6)
                if r.status_code == 200:
                    res = r.json()
                    self.cached_chain_data = res
                    return res
                # FIX(2): option chain is limited to 1 req/3s; a throttle or
                # transient 5xx right after fetching the expiry list is
                # common - wait out the window and retry once.
                if attempt == 0 and r.status_code in (429, 500, 502, 503):
                    time.sleep(3.5)
                    continue
                return {"status": "failure", "remarks": f"HTTP {r.status_code}: {r.text[:200]}"}
            except Exception as e:
                if attempt == 0:
                    time.sleep(3.5)
                    continue
                return {"status": "failure", "remarks": str(e)}
        return {"status": "failure", "remarks": "option chain request failed after retry"}

    def get_intraday_candles(self, sec_id, seg, inst_type):
        # FIX(4): the v2 /charts/intraday contract requires interval and
        # fromDate/toDate ("YYYY-MM-DD HH:MM:SS"). Omitting them risks a
        # rejected/ambiguous request - and combined with the old LTP
        # fallback in fetch_specific_candle that meant fake candle levels.
        today = now_ist().strftime("%Y-%m-%d")
        try:
            payload = {
                "securityId": str(sec_id),
                "exchangeSegment": seg,
                "instrument": inst_type,
                "interval": "1",
                "oi": False,
                "fromDate": f"{today} 09:15:00",
                "toDate": f"{today} 15:30:00"
            }
            r = self.session.post(f"{BASE_URL_V2}/charts/intraday", json=payload, timeout=6)
            if r.status_code == 200:
                return r.json()
            return {"status": "failure", "remarks": f"HTTP {r.status_code}: {r.text[:200]}"}
        except Exception as e:
            return {"status": "failure", "remarks": str(e)}


class DhanCandleBreakoutEngine:
    def __init__(self, log_cb, update_ui_cb):
        self.is_running = False
        self.in_position = False
        self.active_side = None
        self.active_sec_id = None
        self.active_opt_seg = None

        self.ce_sec_id = None
        self.pe_sec_id = None
        self.candle_high = None
        self.candle_low = None

        self.entry_price = 0.0
        self.current_sl = 0.0
        self.current_target = 0.0
        self.highest_price = 0.0
        self.actual_trade_quantity = 0

        # FIX(6)/(11): guards so a position can never be exited (and thus
        # double-SOLD) by two threads at once - engine loop vs emergency stop.
        self.exit_lock = threading.Lock()

        self.api = None
        self.dhan = None
        self.log = log_cb
        self.update_ui = update_ui_cb
        self.config = {}
        self._throttle_log_ts = {}

    def _throttled_log(self, key, message, min_interval=15.0):
        """FIX(14): the wait loops used to spam the terminal every 2s."""
        now = time.monotonic()
        if now - self._throttle_log_ts.get(key, 0.0) >= min_interval:
            self._throttle_log_ts[key] = now
            self.log(message)

    def connect_dhan(self, client_id, access_token):
        clean_cid = "".join(client_id.split())
        clean_token = "".join(access_token.split())

        try:
            self.api = DhanDirectAPIClient(clean_cid, clean_token)
            funds = self.api.get_fund_limits()

            if isinstance(funds, dict):
                if funds.get("status") == "failure" or "errorType" in str(funds):
                    err_msg = funds.get("remarks") or funds.get("errorMessage") or funds
                    self.log(f"[AUTH ERROR] {err_msg}")
                    return False

                avail = funds.get("availabelBalance") or funds.get("availableBalance") or funds.get("sodLimit")
                if avail is None and isinstance(funds.get("data"), dict):
                    avail = funds["data"].get("availabelBalance") or funds["data"].get("availableBalance") or funds["data"].get("sodLimit")

                if avail is not None or "dhanClientId" in funds:
                    balance_str = f"Rs. {avail}" if avail is not None else "Verified"
                    self.log(f"[AUTH SUCCESS] Connected to DhanHQ. Margin: {balance_str}")

                    # FIX(L): build the SDK if present, but never crash or
                    # block paper mode when it is missing.
                    self.dhan = None
                    if dhanhq is not None:
                        try:
                            if DhanContext:
                                try:
                                    self.dhan = dhanhq(DhanContext(clean_cid, clean_token))
                                except Exception:
                                    self.dhan = dhanhq(clean_cid, clean_token)
                            else:
                                self.dhan = dhanhq(clean_cid, clean_token)
                        except Exception as e:
                            self.log(f"[SDK WARNING] dhanhq SDK init failed ({e}) - LIVE orders unavailable.")
                    else:
                        self.log("[NOTE] dhanhq SDK not installed - LIVE orders unavailable (PAPER mode still works).")
                    return True

            self.log(f"[AUTH FAILED] {funds}")
            return False
        except Exception as e:
            self.log(f"[AUTH EXCEPTION] {str(e)}")
            return False

    def fetch_dhan_broker_expiries(self, index_name):
        preset = INDEX_PRESETS[index_name]
        return self.api.get_expiry_list(preset["id"], preset["seg"])

    def auto_resolve_contracts(self, preset, expiry, offset_label, trade_choice):
        try:
            # Fetch the chain first: it also carries the underlying LTP
            # (data.last_price), so a throttled marketfeed can't block
            # strike selection.
            chain = self.api.get_option_chain(preset["id"], preset["seg"], expiry)
            if not (isinstance(chain, dict) and chain.get("status") == "success" and isinstance(chain.get("data"), dict)):
                self.log(f"[CHAIN ERROR] Failed to fetch option chain: {chain}")
                return False

            raw_oc = chain["data"]
            oc_data = raw_oc.get("oc") or raw_oc.get(expiry) or raw_oc

            spot = self.api.get_market_ltp(preset["seg"], preset["id"])
            if spot is None:
                spot = self._safe_chain_spot(raw_oc)
            if spot is None:
                self.log(f"[FEED ERROR] Could not fetch spot price for {preset['id']}")
                return False

            base_atm = round(spot / preset["step"]) * preset["step"]
            offset = STRIKE_OFFSETS.get(offset_label, 0)

            ce_strike = float(base_atm + (offset * preset["step"]))
            pe_strike = float(base_atm - (offset * preset["step"]))

            self.log(f"[DHAN FEED] Spot: {spot:.2f} | Calculated ATM: {base_atm}")

            for strike_key, contract_obj in oc_data.items():
                try:
                    strike_val = float(strike_key)
                except ValueError:
                    continue
                if not isinstance(contract_obj, dict):
                    continue

                if trade_choice in ["ONLY CE", "BOTH (CE & PE)"] and abs(strike_val - ce_strike) < 0.05:
                    ce_dict = contract_obj.get("ce") or contract_obj.get("CE") or {}
                    # v2 option chain uses "security_id" per the API docs;
                    # the extra keys are defensive fallbacks.
                    ce_id = ce_dict.get("security_id") or ce_dict.get("securityId") or ce_dict.get("sec_id")
                    if ce_id:
                        self.ce_sec_id = str(ce_id)
                        self.log(f"[ARMED CE] Strike {ce_strike} -> Dhan Sec ID: {self.ce_sec_id}")

                if trade_choice in ["ONLY PE", "BOTH (CE & PE)"] and abs(strike_val - pe_strike) < 0.05:
                    pe_dict = contract_obj.get("pe") or contract_obj.get("PE") or {}
                    pe_id = pe_dict.get("security_id") or pe_dict.get("securityId") or pe_dict.get("sec_id")
                    if pe_id:
                        self.pe_sec_id = str(pe_id)
                        self.log(f"[ARMED PE] Strike {pe_strike} -> Dhan Sec ID: {self.pe_sec_id}")

            if (trade_choice == "ONLY CE" and self.ce_sec_id) or \
               (trade_choice == "ONLY PE" and self.pe_sec_id) or \
               (trade_choice == "BOTH (CE & PE)" and self.ce_sec_id and self.pe_sec_id):
                return True
            self.log("[WARNING] Could not resolve contracts from option chain.")
            return False
        except Exception as e:
            self.log(f"[CHAIN LOOKUP ERROR] {str(e)}")
            return False

    @staticmethod
    def _safe_chain_spot(raw_oc):
        for k in ("last_price", "lastPrice", "ltp"):
            v = DhanDirectAPIClient._safe_float(raw_oc.get(k)) if isinstance(raw_oc, dict) else None
            if v is not None and v > 0:
                return v
        return None

    def fetch_specific_candle(self, sec_id, seg, inst_type, tf_mins, candle_no):
        """
        Locks the high/low of the Nth timeframe candle since market open,
        aligned by actual bar timestamp rather than raw list position, so
        gaps or a feed that doesn't start exactly at 09:15 don't shift the
        window silently.

        FIX(1): returns (None, None) on feed failure. The original fell back
        to `return ltp, ltp` - locking candle high == low == current LTP,
        which guarantees an instant false "breakout" the moment spot moves
        either way. In live mode that fired a REAL market order.
        """
        try:
            res = self.api.get_intraday_candles(sec_id, seg, inst_type)
            if isinstance(res, dict) and res.get("status") == "success" and isinstance(res.get("data"), dict):
                candles = res["data"]
                highs = candles.get("high") or []
                lows = candles.get("low") or []
                timestamps = candles.get("timestamp") or candles.get("start_Time") or candles.get("start_time")

                if not highs or not lows:
                    self._throttled_log("wait", "[WAITING] No 1-min bars returned yet...")
                    return None, None

                if timestamps and len(timestamps) == len(highs):
                    # Align to real clock time: candle #1 covers the first
                    # tf_mins minutes after the session's first bar, etc.
                    try:
                        def _ts(v):
                            f = float(v)
                            # FIX(12): some feeds emit epoch millis; seconds
                            # epochs today are ~1.7e9, millis ~1.7e12.
                            return f / 1000.0 if f > 1e12 else f

                        first_ts = _ts(timestamps[0])
                        window_start = first_ts + (candle_no - 1) * tf_mins * 60
                        window_end = first_ts + candle_no * tf_mins * 60
                        idxs = [i for i, t in enumerate(timestamps) if window_start <= _ts(t) < window_end]
                    except (TypeError, ValueError):
                        idxs = None

                    if idxs is not None:
                        if len(idxs) >= tf_mins:
                            c_high = max(highs[i] for i in idxs)
                            c_low = min(lows[i] for i in idxs)
                            return float(c_high), float(c_low)
                        needed = tf_mins - len(idxs)
                        self._throttled_log("wait", f"[WAITING] Real Candle #{candle_no} in formation. Awaiting {needed} more 1-min bar(s)...")
                        return None, None

                # Fallback: no usable timestamp array from the feed. Use
                # positional slicing, but only once we have strictly more
                # bars than the window needs, and log clearly that this is
                # an unverified (non-timestamp-aligned) read.
                start_idx = (candle_no - 1) * tf_mins
                end_idx = candle_no * tf_mins

                if len(highs) >= end_idx:
                    self._throttled_log("positional", f"[NOTICE] Candle feed has no timestamps - using positional slice for candle #{candle_no}. Verify against the broker chart before trusting this level.")
                    c_high = max(highs[start_idx:end_idx])
                    c_low = min(lows[start_idx:end_idx])
                    return float(c_high), float(c_low)

                bars_needed = end_idx - len(highs)
                self._throttled_log("wait", f"[WAITING] Real Candle #{candle_no} in formation. Awaiting {bars_needed} more 1-min bar(s)...")
                return None, None

            # FIX(1): feed failed - do NOT fabricate levels from LTP.
            self._throttled_log("candle_err", f"[CANDLE FEED ERROR] Intraday API returned no usable data: {res}. Refusing to trade on fabricated levels.")
            return None, None
        except Exception as e:
            self.log(f"[CANDLE DATA ERROR] {str(e)}")
            return None, None

    def start(self, config):
        self.config = config
        self.is_running = True
        self.in_position = False
        self.active_side = None
        self.active_sec_id = None
        self.active_opt_seg = None
        self.candle_high = None
        self.candle_low = None
        self.ce_sec_id = None
        self.pe_sec_id = None
        self._throttle_log_ts = {}
        self.actual_trade_quantity = int(config['total_units'])

        preset = INDEX_PRESETS[config['index_name']]
        opt_seg = preset["opt_seg"]
        tf_mins = TIMEFRAMES[config['timeframe']]
        candle_no = config['candle_no']
        mode = "PAPER TRADING (LIVE DHAN DATA)" if config['is_paper'] else "LIVE BROKER EXECUTION"

        self.log(f"[ENGINE ACTIVE] Mode: {mode}")
        self.log(f"Asset: {config['index_name']} | Direction: {config['trade_choice']} | Total Units: {self.actual_trade_quantity} ({config['num_lots']} Lots x {config['lot_size']} Lot Size)")
        self.log(f"Setup: Candle #{candle_no} ({config['timeframe']}) | Expiry: {config['expiry']}")

        # 1. Option Chain lookup
        self.log("[STEP 1] Querying live Option Chain via DhanHQ Engine...")
        if not self.auto_resolve_contracts(preset, config['expiry'], config['offset'], config['trade_choice']):
            self.log("[ABORT] Contract resolution failed. Check expiry date and network.")
            self.is_running = False
            return

        # 2. Lock Candle High/Low
        self.log(f"[STEP 2] Fetching candle #{candle_no} boundaries from Dhan...")
        while self.is_running and (self.candle_high is None or self.candle_low is None):
            # FIX(10): the original wait loop had no session cutoff, so a
            # start before market open (or a dead feed) span forever.
            now = now_ist()
            if now.hour == 15 and now.minute >= 15:
                self.log("[ABORT] 3:15 PM IST reached before the candle could be locked. Not starting a new trade this session.")
                self.is_running = False
                return

            high, low = self.fetch_specific_candle(preset['id'], preset['seg'], preset['inst'], tf_mins, candle_no)
            if high is not None and low is not None:
                self.candle_high = round(high, 2)
                self.candle_low = round(low, 2)
                self.log(f"==================================================")
                self.log(f"[DHAN CANDLE #{candle_no} LOCKED] HIGH = {self.candle_high} | LOW = {self.candle_low}")
                if config['trade_choice'] in ["ONLY CE", "BOTH (CE & PE)"]:
                    self.log(f"Trigger CE: Real Spot >= {self.candle_high} -> BUY CE (ID: {self.ce_sec_id})")
                if config['trade_choice'] in ["ONLY PE", "BOTH (CE & PE)"]:
                    self.log(f"Trigger PE: Real Spot <= {self.candle_low} -> BUY PE (ID: {self.pe_sec_id})")
                self.log(f"==================================================")
                break
            time.sleep(2)

        # 3. Execution & Management Loop
        # FIX(2): poll at 1s (was 0.4s) with batched quotes so spot+option
        # count as ONE marketfeed request. This is the fastest cadence
        # Dhan's 1 req/sec data limit allows.
        last_spot = None
        while self.is_running:
            now = now_ist()
            if now.hour == 15 and now.minute >= 15:
                self.log("[TIME EXIT] 3:15 PM IST reached. Auto closing positions.")
                if self.in_position:
                    # FIX(7): exit at a FRESH quote. The original passed
                    # self.highest_price (the day's peak), booking paper PnL
                    # at the high of the move - wildly overstated results.
                    ltp = self.api.get_market_ltp(self.active_opt_seg, self.active_sec_id)
                    if ltp is not None and ltp > 0:
                        self.execute_exit(ltp, "TIME_SQUARE_OFF", self.active_opt_seg)
                    else:
                        self.log("[WARNING] No fresh quote for time-exit - PnL below is an ESTIMATE based on the last known high.")
                        self.execute_exit(self.highest_price, "TIME_SQUARE_OFF_ESTIMATE", self.active_opt_seg)
                self.is_running = False
                break

            if not self.in_position:
                quotes = self.api.get_market_ltp_batch({preset['seg']: [preset['id']]})
                spot_ltp = quotes.get(str(preset['id']))
                if spot_ltp is not None:
                    last_spot = spot_ltp
                    self.update_ui(spot_ltp, 0.0, 0.0, self.candle_high, self.candle_low)
                    self.check_breakout(spot_ltp, opt_seg)
            else:
                # Batch spot + active option into a single request.
                req_map = {preset['seg']: [preset['id']]}
                req_map.setdefault(opt_seg, []).append(self.active_sec_id)
                quotes = self.api.get_market_ltp_batch(req_map)
                spot_ltp = quotes.get(str(preset['id']))
                if spot_ltp is not None:
                    last_spot = spot_ltp
                opt_ltp = quotes.get(str(self.active_sec_id))
                if opt_ltp is not None and opt_ltp > 0:
                    pnl = self.calculate_pnl(opt_ltp)
                    self.update_ui(last_spot if last_spot is not None else 0.0, opt_ltp, pnl, self.candle_high, self.candle_low)
                    self.manage_position(opt_ltp, opt_seg)

            time.sleep(1.0)

    def check_breakout(self, spot_ltp, opt_seg):
        cfg = self.config
        choice = cfg['trade_choice']

        if choice in ["ONLY CE", "BOTH (CE & PE)"] and spot_ltp >= self.candle_high:
            if self.ce_sec_id:
                self.log(f"[BREAKOUT HIGH] Spot ({spot_ltp}) >= Candle #{cfg['candle_no']} High ({self.candle_high})")
                self.execute_entry("CE", self.ce_sec_id, opt_seg)

        elif choice in ["ONLY PE", "BOTH (CE & PE)"] and spot_ltp <= self.candle_low:
            if self.pe_sec_id:
                self.log(f"[BREAKDOWN LOW] Spot ({spot_ltp}) <= Candle #{cfg['candle_no']} Low ({self.candle_low})")
                self.execute_entry("PE", self.pe_sec_id, opt_seg)

    def execute_entry(self, side, sec_id, opt_seg):
        cfg = self.config
        self.active_side = side
        self.active_sec_id = sec_id
        self.active_opt_seg = opt_seg

        current_opt_price = self.api.get_market_ltp(opt_seg, sec_id)

        if current_opt_price is None or current_opt_price <= 0:
            # Do NOT fabricate a price, even in paper mode - a fake fill
            # price silently corrupts every PnL number that follows and
            # can make a losing strategy look profitable in testing.
            self.log(f"[ERROR] Quote unavailable for contract {sec_id}. Skipping this trigger - will retry on next breakout check.")
            self.active_side = None
            self.active_sec_id = None
            self.active_opt_seg = None
            return

        # FIX(6): STOP may have been pressed during the (throttled) quote
        # fetch above. Never place a live BUY for a halted engine - it
        # would open a position nobody is managing.
        if not self.is_running:
            self.log(f"[ENTRY ABORTED] Engine stopped before the {side} order could be sent.")
            self.active_side = None
            self.active_sec_id = None
            self.active_opt_seg = None
            return

        self.entry_price = current_opt_price
        self.highest_price = current_opt_price
        self.current_sl = round(current_opt_price - cfg['sl_pts'], 2)
        self.current_target = round(current_opt_price + cfg['target_pts'], 2)

        qty = int(self.actual_trade_quantity)

        if not cfg['is_paper']:
            if self.dhan is None:
                # FIX(L): guard for SDK-less installs; should be unreachable
                # because on_start refuses live mode without the SDK.
                self.log("[CRITICAL] dhanhq SDK unavailable - cannot send live order. Halting.")
                self.is_running = False
                return
            try:
                order = self.dhan.place_order(
                    security_id=str(sec_id),
                    exchange_segment=opt_seg,
                    transaction_type="BUY",
                    quantity=qty,
                    order_type="MARKET",
                    product_type="INTRADAY",
                    price=0.0
                )
                self.log(f"[LIVE {side} ORDER SENT] Sec ID: {sec_id} | Units: {qty} | Response: {order}")

                if not (isinstance(order, dict) and order.get("status") == "success"):
                    remarks = order.get("remarks") if isinstance(order, dict) else order
                    self.log(f"[ORDER NOT CONFIRMED] Dhan Response: {remarks}")
                    self.log(">> Tip: If DH-905 persists, adjust 'Lot Size (Units/Lot)' on the dashboard to match the active series.")
                    # FIX(8): a rejected order is safe, but an ambiguous one
                    # is not - make sure the user checks before re-arming.
                    self.log("[ACTION REQUIRED] Verify the ORDERS tab on your Dhan terminal to confirm nothing was filled before restarting.")
                    self.is_running = False
                    return
            except Exception as e:
                # FIX(8): a timeout/exception does NOT mean the order failed
                # - it may have reached the exchange. The engine can't
                # manage what it can't see, so say so loudly.
                self.log(f"[ORDER FAILURE] {str(e)}")
                self.log("[CRITICAL] The BUY order may still have reached the exchange. CHECK POSITIONS ON THE DHAN TERMINAL NOW - the engine will halt and cannot manage it.")
                self.is_running = False
                return
        else:
            self.log(f"[PAPER {side} EXECUTED] Virtual Entry @ LTP: Rs. {self.entry_price} | Units: {qty}")

        self.in_position = True
        self.log(f"[POSITION ACTIVE] {side} Entry: {self.entry_price} | SL: {self.current_sl} | Target: {self.current_target}")

    def manage_position(self, current_price, opt_seg):
        cfg = self.config
        if current_price > self.highest_price:
            self.highest_price = current_price

        gain = current_price - self.entry_price

        if cfg['auto_be'] and gain >= (cfg['target_pts'] * 0.5) and self.current_sl < self.entry_price:
            self.current_sl = self.entry_price
            self.log(f"[BREAKEVEN ACTIVATED] Stop Loss shifted to Entry: {self.entry_price}")

        if cfg['trail_pts'] > 0 and gain >= cfg['trail_pts']:
            new_sl = round(current_price - cfg['sl_pts'], 2)
            if new_sl > self.current_sl:
                self.current_sl = new_sl
                self.log(f"[TRAILING SL] SL adjusted upward to: {self.current_sl}")

        if current_price >= self.current_target:
            self.log(f"[TARGET HIT] Real Option Price ({current_price}) >= Target ({self.current_target})")
            self.execute_exit(current_price, "TARGET_ACHIEVED", opt_seg)

        elif current_price <= self.current_sl:
            self.log(f"[STOP LOSS HIT] Real Option Price ({current_price}) <= SL ({self.current_sl})")
            self.execute_exit(current_price, "STOP_LOSS_HIT", opt_seg)

    def execute_exit(self, price, reason, opt_seg):
        cfg = self.config
        qty = int(self.actual_trade_quantity)

        # FIX(11): atomic guard - the engine thread and an emergency-stop
        # flatten from the UI thread can race here; without the lock both
        # would SELL, leaving an unintended net SHORT position.
        with self.exit_lock:
            if not self.in_position:
                self.log(f"[EXIT SKIPPED] No open position (or already exited). Reason: {reason}")
                return

            if not cfg.get('is_paper', True):
                try:
                    res = self.dhan.place_order(
                        security_id=str(self.active_sec_id),
                        exchange_segment=opt_seg,
                        transaction_type="SELL",
                        quantity=qty,
                        order_type="MARKET",
                        product_type="INTRADAY",
                        price=0.0
                    )
                    self.log(f"[LIVE EXIT EXECUTED] Reason: {reason} | Qty: {qty} | Res: {res}")
                    # FIX(8): an unconfirmed exit leaves a REAL open
                    # position behind once this engine halts.
                    if not (isinstance(res, dict) and res.get("status") == "success"):
                        self.log("[CRITICAL] EXIT ORDER NOT CONFIRMED - your position may still be OPEN. Check the Dhan terminal and square off manually if needed.")
                except Exception as e:
                    self.log(f"[EMERGENCY ERROR] {str(e)}")
                    self.log("[CRITICAL] EXIT order raised an exception - it may still have reached the exchange. VERIFY AND SQUARE OFF MANUALLY on the Dhan terminal NOW.")
            else:
                self.log(f"[PAPER EXIT COMPLETED] Closed @ Rs. {price} | Reason: {reason}")

            pnl = self.calculate_pnl(price)
            self.log(f"[TRADE FINISHED] Final Realized PnL: Rs. {pnl}")
            self.in_position = False

        self.is_running = False

    def emergency_flatten(self):
        """FIX(6): square off an open position when the user hits EMERGENCY
        STOP. Safe to call from any thread - execute_exit's lock makes it
        idempotent against the engine's own exit."""
        if not self.in_position or not self.active_sec_id:
            self.log("[FLATTEN] No open position to square off.")
            self.is_running = False
            return

        ltp = None
        if self.api and self.active_opt_seg:
            ltp = self.api.get_market_ltp(self.active_opt_seg, self.active_sec_id)
        price = ltp if (ltp is not None and ltp > 0) else self.highest_price
        if ltp is None or ltp <= 0:
            self.log("[FLATTEN WARNING] No fresh quote available - exit will be sent at market; paper PnL shown is an estimate.")

        seg = self.active_opt_seg or INDEX_PRESETS[self.config.get('index_name', 'NIFTY 50')]["opt_seg"]
        self.execute_exit(price, "EMERGENCY_STOP", seg)
        self.is_running = False

    def calculate_pnl(self, current_price):
        if not self.in_position:
            return 0.0
        return round((current_price - self.entry_price) * int(self.actual_trade_quantity), 2)

    def stop(self):
        self.is_running = False
        self.log("[STOPPED] Algo execution halted.")


class DhanCandleGUI:
    def __init__(self, root):
        self.root = root
        self.root.title("Dhan Index Options - Live Breakout Terminal (Custom Lot Sizing)")
        self.root.geometry("860x840")
        self.root.configure(bg="#181a1f")

        self.apply_theme()
        # Engine callbacks are invoked from the background trading thread.
        # Tkinter widgets are not thread-safe, so every callback marshals
        # the actual widget update back onto the main/UI thread via
        # root.after(0, ...) instead of touching widgets directly here.
        self.engine = DhanCandleBreakoutEngine(self.log_from_thread, self.dashboard_from_thread)
        self.thread = None

        self.build_ui()
        self.load_saved_config()
        self.update_total_units_display()

    def apply_theme(self):
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("TLabel", background="#181a1f", foreground="#abb2bf", font=("Segoe UI", 9))
        style.configure("TLabelframe", background="#181a1f", foreground="#61afef", bordercolor="#282c34")
        style.configure("TLabelframe.Label", background="#181a1f", foreground="#61afef", font=("Segoe UI", 10, "bold"))
        style.configure("TButton", font=("Segoe UI", 9, "bold"), background="#282c34", foreground="#ffffff")
        style.map("TButton", background=[("active", "#3e4451")])

    def build_ui(self):
        dash = tk.Frame(self.root, bg="#21252b", bd=1, relief="solid")
        dash.pack(fill="x", padx=12, pady=6)

        self.lbl_spot_ltp = tk.Label(dash, text="Real Spot LTP: ---", font=("Segoe UI", 12, "bold"), bg="#21252b", fg="#61afef")
        self.lbl_spot_ltp.pack(side="left", padx=14, pady=8)

        self.lbl_candle_levels = tk.Label(dash, text="Candle Levels: High=--- | Low=---", font=("Segoe UI", 11), bg="#21252b", fg="#abb2bf")
        self.lbl_candle_levels.pack(side="left", padx=14, pady=8)

        self.lbl_pnl = tk.Label(dash, text="PnL: Rs. 0.00", font=("Segoe UI", 13, "bold"), bg="#21252b", fg="#98c379")
        self.lbl_pnl.pack(side="right", padx=14, pady=8)

        # 1. Credentials
        auth_f = ttk.LabelFrame(self.root, text=" 1. DhanHQ API Credentials ", padding=8)
        auth_f.pack(fill="x", padx=12, pady=3)

        ttk.Label(auth_f, text="Client ID:").grid(row=0, column=0, sticky="w", padx=4)
        self.ent_client_id = ttk.Entry(auth_f, width=15)
        self.ent_client_id.grid(row=0, column=1, sticky="w", padx=4)

        ttk.Label(auth_f, text="Access Token:").grid(row=0, column=2, sticky="w", padx=4)
        self.ent_token = ttk.Entry(auth_f, width=35, show="*")
        self.ent_token.grid(row=0, column=3, sticky="w", padx=4)

        self.chk_save_creds = tk.BooleanVar(value=True)
        ttk.Checkbutton(auth_f, text="Remember", variable=self.chk_save_creds).grid(row=0, column=4, padx=6)

        # 2. Strategy Parameters
        setup_f = ttk.LabelFrame(self.root, text=" 2. Strategy & Direction Setup ", padding=8)
        setup_f.pack(fill="x", padx=12, pady=3)

        ttk.Label(setup_f, text="Index / Asset:").grid(row=0, column=0, sticky="w", padx=4, pady=3)
        self.cb_index = ttk.Combobox(setup_f, values=list(INDEX_PRESETS.keys()), width=14, state="readonly")
        self.cb_index.set("NIFTY 50")
        self.cb_index.grid(row=0, column=1, sticky="w", padx=4, pady=3)
        self.cb_index.bind("<<ComboboxSelected>>", self.on_index_change)

        ttk.Label(setup_f, text="Trade Direction:").grid(row=0, column=2, sticky="w", padx=4, pady=3)
        self.cb_trade_choice = ttk.Combobox(setup_f, values=["BOTH (CE & PE)", "ONLY CE", "ONLY PE"], width=16, state="readonly")
        self.cb_trade_choice.set("BOTH (CE & PE)")
        self.cb_trade_choice.grid(row=0, column=3, sticky="w", pady=3)

        ttk.Label(setup_f, text="Timeframe:").grid(row=1, column=0, sticky="w", padx=4, pady=3)
        self.cb_timeframe = ttk.Combobox(setup_f, values=list(TIMEFRAMES.keys()), width=14, state="readonly")
        self.cb_timeframe.set("5 Min")
        self.cb_timeframe.grid(row=1, column=1, sticky="w", padx=4, pady=3)

        ttk.Label(setup_f, text="Candle Number (e.g. 1):").grid(row=1, column=2, sticky="w", padx=4, pady=3)
        self.ent_candle_no = ttk.Entry(setup_f, width=17)
        self.ent_candle_no.insert(0, "1")
        self.ent_candle_no.grid(row=1, column=3, sticky="w", padx=4, pady=3)

        ttk.Label(setup_f, text="Strike Selection:").grid(row=2, column=0, sticky="w", padx=4, pady=3)
        self.cb_offset = ttk.Combobox(setup_f, values=list(STRIKE_OFFSETS.keys()), width=14, state="readonly")
        self.cb_offset.set("ATM")
        self.cb_offset.grid(row=2, column=1, sticky="w", padx=4, pady=3)

        ttk.Label(setup_f, text="Dhan Expiry Date:").grid(row=2, column=2, sticky="w", padx=4, pady=3)
        self.cb_expiry = ttk.Combobox(setup_f, width=16, state="readonly")
        self.cb_expiry.grid(row=2, column=3, sticky="w", pady=3)

        self.btn_load_expiry = ttk.Button(setup_f, text="Fetch Dhan Expiries", command=self.fetch_expiries)
        self.btn_load_expiry.grid(row=2, column=4, padx=4, pady=3)

        # 3. Risk & Position Sizing
        risk_f = ttk.LabelFrame(self.root, text=" 3. Risk Management & Position Sizing ", padding=8)
        risk_f.pack(fill="x", padx=12, pady=3)

        ttk.Label(risk_f, text="Number of Lots:").grid(row=0, column=0, sticky="w", padx=4, pady=3)
        self.ent_num_lots = ttk.Entry(risk_f, width=15)
        self.ent_num_lots.insert(0, "1")
        self.ent_num_lots.grid(row=0, column=1, sticky="w", padx=4, pady=3)
        self.ent_num_lots.bind("<KeyRelease>", self.update_total_units_display)

        ttk.Label(risk_f, text="Lot Size (Units/Lot):").grid(row=0, column=2, sticky="w", padx=4, pady=3)
        self.ent_lot_size = ttk.Entry(risk_f, width=15)
        self.ent_lot_size.insert(0, "65")
        self.ent_lot_size.grid(row=0, column=3, sticky="w", pady=3)
        self.ent_lot_size.bind("<KeyRelease>", self.update_total_units_display)

        self.lbl_units_info = tk.Label(risk_f, text="Total Order Quantity: 65 Units", font=("Segoe UI", 9, "bold"), bg="#181a1f", fg="#61afef")
        self.lbl_units_info.grid(row=1, column=0, columnspan=2, sticky="w", padx=4, pady=3)

        ttk.Label(risk_f, text="Stop Loss (Points):").grid(row=2, column=0, sticky="w", padx=4, pady=3)
        self.ent_sl = ttk.Entry(risk_f, width=15)
        self.ent_sl.insert(0, "15.0")
        self.ent_sl.grid(row=2, column=1, sticky="w", padx=4, pady=3)

        ttk.Label(risk_f, text="Target (Points):").grid(row=2, column=2, sticky="w", padx=4, pady=3)
        self.ent_target = ttk.Entry(risk_f, width=15)
        self.ent_target.insert(0, "30.0")
        self.ent_target.grid(row=2, column=3, sticky="w", pady=4)

        ttk.Label(risk_f, text="Trailing SL Step (0=Off):").grid(row=3, column=0, sticky="w", padx=4, pady=3)
        self.ent_trail = ttk.Entry(risk_f, width=15)
        self.ent_trail.insert(0, "5.0")
        self.ent_trail.grid(row=3, column=1, sticky="w", padx=4, pady=3)

        self.auto_be_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(risk_f, text="Auto-Breakeven at 50% TP", variable=self.auto_be_var).grid(row=3, column=2, columnspan=2, sticky="w", padx=4, pady=3)

        self.paper_mode_var = tk.BooleanVar(value=True)
        chk_paper = tk.Checkbutton(risk_f, text="PAPER TRADING (Simulated Orders + Real Dhan Data)", variable=self.paper_mode_var, bg="#181a1f", fg="#98c379", font=("Segoe UI", 9, "bold"), selectcolor="#21252b")
        chk_paper.grid(row=4, column=0, columnspan=4, sticky="w", padx=4, pady=4)

        # 4. Action Controls
        btn_f = tk.Frame(self.root, bg="#181a1f")
        btn_f.pack(fill="x", padx=12, pady=4)

        self.start_btn = tk.Button(btn_f, text="START CANDLE BREAKOUT ALGO", bg="#98c379", fg="#181a1f", font=("Segoe UI", 10, "bold"), relief="flat", command=self.on_start)
        self.start_btn.pack(side="left", fill="x", expand=True, padx=2)

        self.stop_btn = tk.Button(btn_f, text="EMERGENCY STOP", bg="#e06c75", fg="#ffffff", font=("Segoe UI", 10, "bold"), relief="flat", command=self.on_stop, state="disabled")
        self.stop_btn.pack(side="right", fill="x", expand=True, padx=2)

        # 5. Live Logs
        log_f = ttk.LabelFrame(self.root, text=" 4. Live Terminal Logs ", padding=6)
        log_f.pack(fill="both", expand=True, padx=12, pady=4)

        self.log_txt = tk.Text(log_f, wrap="word", bg="#0f1115", fg="#56b6c2", font=("Consolas", 9), relief="flat")
        self.log_txt.pack(side="left", fill="both", expand=True)

        scroller = ttk.Scrollbar(log_f, orient="vertical", command=self.log_txt.yview)
        scroller.pack(side="right", fill="y")
        self.log_txt.config(yscrollcommand=scroller.set)

    def update_total_units_display(self, event=None):
        try:
            num_lots = int(self.ent_num_lots.get().strip())
            lot_size = int(self.ent_lot_size.get().strip())
            total = num_lots * lot_size
            self.lbl_units_info.config(text=f"Total Order Quantity: {total} Units")
        except ValueError:
            self.lbl_units_info.config(text="Total Order Quantity: Invalid Values")

    def on_index_change(self, event=None):
        preset = INDEX_PRESETS[self.cb_index.get()]
        self.ent_lot_size.delete(0, tk.END)
        self.ent_lot_size.insert(0, str(preset["default_lot"]))
        self.update_total_units_display()
        # FIX(13): clearing only the selection left the PREVIOUS index's
        # expiry list in the dropdown - picking one armed contracts for the
        # wrong underlying.
        self.cb_expiry.set("")
        self.cb_expiry['values'] = []

    def fetch_expiries(self):
        cid = self.ent_client_id.get().strip()
        tok = self.ent_token.get().strip()
        idx = self.cb_index.get()

        if not cid or not tok:
            messagebox.showerror("Credentials Missing", "Dhan Client ID and Access Token are required.")
            return

        if not self.engine.connect_dhan(cid, tok):
            messagebox.showerror("Auth Error", "Authentication failed. Please check credentials.")
            return

        self.append_log(f"Contacting Dhan broker servers for {idx} live expiries...")
        expiries = self.engine.fetch_dhan_broker_expiries(idx)

        if expiries:
            self.cb_expiry['values'] = expiries
            self.cb_expiry.set(expiries[0])
            self.append_log(f"[DHAN SERVER SUCCESS] Loaded {len(expiries)} live expiries.")
        else:
            self.append_log(f"[DHAN NOTICE] No expiries returned by Dhan for {idx}.")
            messagebox.showwarning("No Expiries", f"Dhan broker returned no active expiry list for {idx}.")

    # --- Thread-safe callback shims -----------------------------------
    # These are the functions handed to the engine. They may be called
    # from the background trading thread, so they never touch a Tk
    # widget directly - they hand the real work to root.after(0, ...),
    # which runs it on the main thread on the next event-loop tick.
    def log_from_thread(self, text):
        self.root.after(0, self.append_log, text)

    def dashboard_from_thread(self, spot_ltp, opt_ltp, pnl, c_high, c_low):
        self.root.after(0, self.update_dashboard, spot_ltp, opt_ltp, pnl, c_high, c_low)

    def append_log(self, text):
        t = datetime.now().strftime("%H:%M:%S")
        self.log_txt.insert(tk.END, f"[{t}] {text}\n")
        self.log_txt.see(tk.END)

    def update_dashboard(self, spot_ltp, opt_ltp, pnl, c_high, c_low):
        self.lbl_spot_ltp.config(text=f"Real Spot LTP: {spot_ltp:.2f}")
        # FIX(15): `if c_high` treated a legitimate 0.0 level as "no data".
        h_str = f"{c_high:.2f}" if c_high is not None else "---"
        l_str = f"{c_low:.2f}" if c_low is not None else "---"
        self.lbl_candle_levels.config(text=f"Candle Levels: High={h_str} | Low={l_str}")
        pnl_color = "#98c379" if pnl >= 0 else "#e06c75"
        self.lbl_pnl.config(text=f"PnL: Rs. {pnl:.2f}", fg=pnl_color)

    def save_config_file(self):
        if self.chk_save_creds.get():
            cfg = {
                "client_id": self.ent_client_id.get().strip(),
                "access_token": self.ent_token.get().strip()
            }
            try:
                with open(CONFIG_FILE, "w") as f:
                    json.dump(cfg, f)
                # FIX(16): the token is stored in plaintext - at least keep
                # the file private to the current user.
                try:
                    os.chmod(CONFIG_FILE, 0o600)
                except OSError:
                    pass
            except Exception:
                pass

    def load_saved_config(self):
        if os.path.exists(CONFIG_FILE):
            try:
                with open(CONFIG_FILE, "r") as f:
                    data = json.load(f)
                    self.ent_client_id.insert(0, data.get("client_id", ""))
                    self.ent_token.insert(0, data.get("access_token", ""))
            except Exception:
                pass

    def on_start(self):
        # FIX(5): if the previous engine thread is still shutting down,
        # starting again would run TWO loops on the same engine object -
        # duplicate live orders. Refuse until it is dead.
        if self.thread is not None and self.thread.is_alive():
            messagebox.showwarning("Engine Busy", "The previous run is still shutting down. Wait a moment and try again.")
            return

        cid = self.ent_client_id.get().strip()
        token = self.ent_token.get().strip()
        is_paper = self.paper_mode_var.get()

        if not cid or not token:
            messagebox.showerror("Credentials Missing", "Dhan Client ID and Access Token are required.")
            return

        if not is_paper and self.engine.dhan is None:
            # FIX(L): live mode is impossible without the SDK - fail BEFORE
            # any market data starts, not at first order.
            messagebox.showerror("SDK Missing", "Live execution needs the dhanhq package (pip install dhanhq). Install it or enable PAPER mode.")
            return

        if not self.engine.connect_dhan(cid, token):
            messagebox.showerror("Auth Error", "Authentication failed. Check your Access Token.")
            return

        expiry = self.cb_expiry.get().strip()
        if not expiry:
            messagebox.showerror("Input Error", "Please click 'Fetch Dhan Expiries' and select an Expiry Date.")
            return

        try:
            num_lots = int(self.ent_num_lots.get().strip())
            lot_size = int(self.ent_lot_size.get().strip())
            if num_lots <= 0 or lot_size <= 0:
                raise ValueError
            total_units = num_lots * lot_size
        except ValueError:
            messagebox.showerror("Format Error", "Please enter valid integers (> 0) for Number of Lots and Lot Size.")
            return

        self.save_config_file()

        try:
            config = {
                "index_name": self.cb_index.get(),
                "trade_choice": self.cb_trade_choice.get(),
                "candle_no": int(self.ent_candle_no.get().strip()),
                "timeframe": self.cb_timeframe.get(),
                "expiry": expiry,
                "offset": self.cb_offset.get(),
                "num_lots": num_lots,
                "lot_size": lot_size,
                "total_units": total_units,
                "sl_pts": float(self.ent_sl.get().strip()),
                "target_pts": float(self.ent_target.get().strip()),
                "trail_pts": float(self.ent_trail.get().strip()),
                "auto_be": self.auto_be_var.get(),
                "is_paper": is_paper
            }
        except ValueError:
            messagebox.showerror("Format Error", "Verify Candle Number, SL, and Target are numbers.")
            return

        self.start_btn.config(state="disabled", bg="#4b5263")
        self.stop_btn.config(state="normal")

        self.thread = threading.Thread(target=self.engine.start, args=(config,), daemon=True)
        self.thread.start()

    def on_stop(self):
        self.engine.stop()
        self.start_btn.config(state="normal", bg="#98c379")
        self.stop_btn.config(state="disabled")

        # FIX(6): EMERGENCY STOP used to strand a LIVE position with no
        # engine managing it and no prompt to the user. Offer square-off;
        # emergency_flatten is race-safe against the engine's own exit.
        engine_paper = self.engine.config.get('is_paper', True) if self.engine.config else self.paper_mode_var.get()
        if self.engine.in_position and not engine_paper:
            if messagebox.askyesno("Square Off Position?", "A LIVE position is still open.\n\nSquare it off NOW?"):
                threading.Thread(target=self.engine.emergency_flatten, daemon=True).start()
            else:
                messagebox.showwarning(
                    "Position Still Open",
                    "The engine is halted but your LIVE position remains OPEN.\nManage it manually on your Dhan terminal immediately."
                )


if __name__ == "__main__":
    root = tk.Tk()
    app = DhanCandleGUI(root)
    root.mainloop()
