"""
Headless regression tests for dhan_breakout_terminal.py.

tkinter/requests/dhanhq are stubbed so this runs anywhere; the engine,
API client, and all trading logic run for real. Execute with:

    python3 tests/test_engine.py
"""

import importlib.util
import json
import os
import sys
import time
import types
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
MODULE_PATH = os.path.join(HERE, "..", "dhan_breakout_terminal.py")

# ---------------------------------------------------------------------------
# Stub third-party modules that don't exist in this sandbox.
# The module under test only needs them importable, not functional.
# ---------------------------------------------------------------------------
tk_stub = types.ModuleType("tkinter")
ttk_stub = types.ModuleType("tkinter.ttk")
mb_stub = types.ModuleType("tkinter.messagebox")
tk_stub.ttk = ttk_stub
tk_stub.messagebox = mb_stub
for attr in ("Tk", "Frame", "Label", "Text", "BooleanVar", "END", "StringVar", "Checkbutton", "Button"):
    setattr(tk_stub, attr, object)
for attr in ("Style", "Label", "LabelFrame", "Button", "Entry", "Combobox", "Scrollbar", "Checkbutton"):
    setattr(ttk_stub, attr, object)
for attr in ("showerror", "showwarning", "askyesno"):
    setattr(mb_stub, attr, lambda *a, **k: False)
sys.modules.setdefault("tkinter", tk_stub)
sys.modules.setdefault("tkinter.ttk", ttk_stub)
sys.modules.setdefault("tkinter.messagebox", mb_stub)

requests_stub = types.ModuleType("requests")


class _FakeRequestsSession:
    def __init__(self):
        self.headers = {}


requests_stub.Session = _FakeRequestsSession
sys.modules.setdefault("requests", requests_stub)

spec = importlib.util.spec_from_file_location("dbt", MODULE_PATH)
dbt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dbt)

IST = dbt.IST


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------
class FakeResponse:
    def __init__(self, payload, status=200):
        self._p = payload
        self.status_code = status
        self.text = json.dumps(payload)

    def json(self):
        return self._p


class FakeSession:
    def __init__(self, routes=None):
        self.headers = {}
        self.routes = routes or {}
        self.marketfeed_calls = []

    def get(self, url, timeout=5):
        return FakeResponse({"dhanClientId": "1100000001", "availabelBalance": 100000.0})

    def post(self, url, json=None, timeout=5):
        if "marketfeed" in url:
            self.marketfeed_calls.append(time.monotonic())
        for k, v in self.routes.items():
            if k in url:
                return FakeResponse(v)
        return FakeResponse({"status": "failure"}, status=404)


class FakeDhan:
    """Stand-in for the dhanhq SDK trading object."""

    def __init__(self, fail=False):
        self.orders = []
        self.fail = fail

    def place_order(self, **kwargs):
        self.orders.append(kwargs)
        if self.fail:
            raise TimeoutError("simulated network timeout after order send")
        return {"status": "success", "orderId": str(1000 + len(self.orders)), "orderStatus": "TRADED"}


def make_engine():
    logs = []

    def log(msg):
        logs.append(msg)

    def ui(*args):
        pass

    eng = dbt.DhanCandleBreakoutEngine(log, ui)
    eng.logs = logs
    return eng


def base_config(**over):
    cfg = {
        "index_name": "NIFTY 50",
        "trade_choice": "BOTH (CE & PE)",
        "candle_no": 1,
        "timeframe": "5 Min",
        "expiry": "2026-08-27",
        "offset": "ATM",
        "num_lots": 1,
        "lot_size": 65,
        "total_units": 65,
        "sl_pts": 15.0,
        "target_pts": 30.0,
        "trail_pts": 5.0,
        "auto_be": True,
        "is_paper": True,
    }
    cfg.update(over)
    return cfg


def docs_style_chain():
    """Option chain shaped exactly like the Dhan v2 API documentation."""
    return {
        "status": "success",
        "data": {
            "last_price": 25700.0,
            "oc": {
                "25650.000000": {
                    "ce": {"security_id": 42581, "last_price": 210.0},
                    "pe": {"security_id": 42582, "last_price": 95.0},
                },
                "25700.000000": {
                    "ce": {"security_id": 42584, "last_price": 150.0},
                    "pe": {"security_id": 42585, "last_price": 132.8},
                },
                "25750.000000": {
                    "ce": {"security_id": 42587, "last_price": 95.0},
                    "pe": {"security_id": 42588, "last_price": 210.0},
                },
            },
        },
    }


class FakeAPI:
    def __init__(self, chain=None, ltp=None, candles=None):
        self.chain = chain
        self.ltp = ltp
        self.candles = candles

    def get_option_chain(self, *a, **k):
        return self.chain if self.chain is not None else {"status": "failure", "remarks": "no chain"}

    def get_market_ltp(self, seg, sec_id):
        return self.ltp

    def get_market_ltp_batch(self, request_map):
        return {str(i): self.ltp for ids in request_map.values() for i in ids} if self.ltp else {}

    def get_intraday_candles(self, *a, **k):
        return self.candles if self.candles is not None else {"status": "failure", "remarks": "HTTP 400"}


def minute_candles(n_bars, start="09:15", with_ts=True, ms=False):
    t0 = datetime(2026, 8, 25, *[int(x) for x in start.split(":")], tzinfo=IST).timestamp()
    highs = [101.0 + i for i in range(n_bars)]
    lows = [91.0 + i for i in range(n_bars)]
    data = {"high": highs, "low": lows}
    if with_ts:
        ts = [t0 + i * 60 for i in range(n_bars)]
        if ms:
            ts = [t * 1000 for t in ts]
        data["timestamp"] = [int(t) for t in ts]
    return {"status": "success", "data": data}


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------
def test_extractor():
    c = dbt.DhanDirectAPIClient("x", "y")
    v2_ltp = {"data": {"data": {"IDX_I": {"13": 25700.5}, "NSE_FNO": {"42584": 150.25}}, "status": "success"}}
    assert c._extract_price_recursive(v2_ltp, "13") == 25700.5
    assert c._extract_price_recursive(v2_ltp, "42584") == 150.25
    assert c._extract_price_recursive(docs_style_chain(), "42585") == 132.8  # via security_id match
    # Malformed values must not raise (FIX 12)
    assert c._extract_price_recursive({"42584": {"last_price": "NA", "close": None}}, "42584") is None
    assert c._extract_price_recursive({"42584": {"ltp": "abcd"}}, "42584") is None
    print("PASS extractor (v2 nesting, chain fallback, malformed input safety)")


def test_batch_ltp():
    payload = {"data": {"data": {"IDX_I": {"13": 25700.5}, "NSE_FNO": {"42584": 150.25}}, "status": "success"}}
    c = dbt.DhanDirectAPIClient("x", "y")
    c.session = FakeSession(routes={"marketfeed/ltp": payload})
    out = c.get_market_ltp_batch({"IDX_I": [13], "NSE_FNO": [42584]})
    assert out == {"13": 25700.5, "42584": 150.25}, out
    assert len(c.session.marketfeed_calls) == 1, "spot+option must be ONE request (FIX 2)"
    print("PASS batched LTP (spot + option in a single marketfeed request)")


def test_rate_limit():
    payload = {"data": {"data": {"IDX_I": {"13": 25700.5}}, "status": "success"}}
    c = dbt.DhanDirectAPIClient("x", "y")
    c.session = FakeSession(routes={"marketfeed/ltp": payload})
    assert c.get_market_ltp("IDX_I", 13) == 25700.5
    assert c.get_market_ltp("IDX_I", 13) == 25700.5
    calls = c.session.marketfeed_calls
    assert len(calls) == 2 and calls[1] - calls[0] >= 1.0, calls
    print(f"PASS rate limiter (consecutive marketfeed calls spaced {calls[1]-calls[0]:.2f}s >= 1.0s)")


def test_contract_resolution():
    eng = make_engine()
    # marketfeed throttled/unavailable -> engine must fall back to chain last_price
    eng.api = FakeAPI(chain=docs_style_chain(), ltp=None)
    preset = dbt.INDEX_PRESETS["NIFTY 50"]
    assert eng.auto_resolve_contracts(preset, "2026-08-27", "ATM", "BOTH (CE & PE)") is True
    assert eng.ce_sec_id == "42584" and eng.pe_sec_id == "42585", (eng.ce_sec_id, eng.pe_sec_id)
    print("PASS contract resolution (ATM from chain last_price when marketfeed is down)")


def test_candle_timestamp_alignment():
    eng = make_engine()
    eng.api = FakeAPI(candles=minute_candles(10))
    hi, lo = eng.fetch_specific_candle("13", "IDX_I", "INDEX", 5, 1)
    assert (hi, lo) == (105.0, 91.0), (hi, lo)
    hi, lo = eng.fetch_specific_candle("13", "IDX_I", "INDEX", 5, 2)
    assert (hi, lo) == (110.0, 96.0), (hi, lo)
    # epoch-millis timestamps normalise to the same window (FIX 12)
    eng.api = FakeAPI(candles=minute_candles(10, ms=True))
    hi, lo = eng.fetch_specific_candle("13", "IDX_I", "INDEX", 5, 1)
    assert (hi, lo) == (105.0, 91.0), (hi, lo)
    # partial candle -> wait
    eng.api = FakeAPI(candles=minute_candles(3))
    assert eng.fetch_specific_candle("13", "IDX_I", "INDEX", 5, 1) == (None, None)
    print("PASS candle timestamp alignment (incl. millis normalisation, partial-candle wait)")


def test_candle_failure_returns_none():
    """Regression for the worst original bug: feed failure must NEVER
    fabricate candle levels from the LTP."""
    eng = make_engine()
    eng.api = FakeAPI(candles={"status": "failure", "remarks": "HTTP 400"}, ltp=25700.0)
    res = eng.fetch_specific_candle("13", "IDX_I", "INDEX", 5, 1)
    assert res == (None, None), res
    assert not any("25700" in m for m in eng.logs), "no LTP must leak into candle levels"
    print("PASS candle feed failure returns (None, None) - no fake breakout levels")


def test_candle_positional_fallback():
    eng = make_engine()
    eng.api = FakeAPI(candles=minute_candles(10, with_ts=False))
    hi, lo = eng.fetch_specific_candle("13", "IDX_I", "INDEX", 5, 2)
    assert (hi, lo) == (110.0, 96.0), (hi, lo)
    print("PASS positional fallback when feed has no timestamps")


def test_paper_entry_and_levels():
    eng = make_engine()
    eng.config = base_config()
    eng.is_running = True
    eng.actual_trade_quantity = 65
    eng.api = FakeAPI(ltp=150.0)
    eng.execute_entry("CE", "42584", "NSE_FNO")
    assert eng.in_position and eng.entry_price == 150.0
    assert eng.current_sl == 135.0 and eng.current_target == 180.0
    print("PASS paper entry records entry/SL/target from the live quote")


def test_entry_no_quote_no_trade():
    eng = make_engine()
    eng.config = base_config()
    eng.is_running = True
    eng.actual_trade_quantity = 65
    eng.api = FakeAPI(ltp=None)
    eng.execute_entry("CE", "42584", "NSE_FNO")
    assert not eng.in_position and eng.active_side is None
    print("PASS entry skipped cleanly when quote unavailable")


def test_entry_blocked_after_stop():
    """FIX 6: STOP pressed during the entry quote fetch -> no BUY, ever."""
    eng = make_engine()
    eng.config = base_config(is_paper=False)
    eng.dhan = FakeDhan()
    eng.is_running = False  # stopped before order placement
    eng.actual_trade_quantity = 65
    eng.api = FakeAPI(ltp=150.0)
    eng.execute_entry("CE", "42584", "NSE_FNO")
    assert not eng.in_position
    assert eng.dhan.orders == [], "no live order may be sent after stop"
    print("PASS live BUY suppressed when engine was stopped mid-entry")


def test_breakeven_and_trailing():
    eng = make_engine()
    eng.config = base_config()
    eng.in_position = True
    eng.entry_price = 100.0
    eng.current_sl = 85.0
    eng.current_target = 130.0
    eng.highest_price = 100.0
    eng.is_running = True
    eng.actual_trade_quantity = 65

    eng.manage_position(116.0, "NSE_FNO")  # +16 => BE at >=15, trail to 101
    assert eng.current_sl == 101.0, eng.current_sl
    eng.manage_position(120.0, "NSE_FNO")  # trail ratchets to 105
    assert eng.current_sl == 105.0, eng.current_sl
    assert eng.in_position, "still holding below target"
    print("PASS auto-breakeven + ratcheting trailing SL")


def test_target_exit_single_sell():
    eng = make_engine()
    eng.config = base_config(is_paper=False)
    eng.dhan = FakeDhan()
    eng.in_position = True
    eng.entry_price = 100.0
    eng.current_sl = 85.0
    eng.current_target = 130.0
    eng.highest_price = 100.0
    eng.is_running = True
    eng.actual_trade_quantity = 65
    eng.active_side = "CE"
    eng.active_sec_id = "42584"
    eng.active_opt_seg = "NSE_FNO"

    eng.manage_position(131.0, "NSE_FNO")
    assert not eng.in_position and not eng.is_running

    # FIX 11: a second exit attempt (e.g. emergency stop racing the engine)
    # must not SELL again - that would open a net short.
    eng.execute_exit(131.0, "EMERGENCY_STOP", "NSE_FNO")
    sells = [o for o in eng.dhan.orders if o["transaction_type"] == "SELL"]
    assert len(sells) == 1, sells
    print("PASS target exit + double-exit lock (exactly one SELL order)")


def test_exit_pnl_uses_given_price_not_highest():
    """FIX 7 regression: PnL must use the exit price passed in, never the
    session's highest price."""
    eng = make_engine()
    eng.config = base_config()
    eng.in_position = True
    eng.entry_price = 100.0
    eng.highest_price = 150.0
    eng.is_running = True
    eng.actual_trade_quantity = 65
    eng.active_sec_id = "42584"
    eng.active_opt_seg = "NSE_FNO"
    eng.execute_exit(120.0, "TIME_SQUARE_OFF", "NSE_FNO")
    pnl_line = [m for m in eng.logs if "Final Realized PnL" in m]
    assert pnl_line and "Rs. 1300.0" in pnl_line[0], pnl_line  # (120-100)*65
    print("PASS exit PnL uses fresh exit price (120), not highest (150)")


def test_emergency_flatten():
    eng = make_engine()
    eng.config = base_config()
    eng.api = FakeAPI(ltp=130.0)
    eng.in_position = True
    eng.entry_price = 100.0
    eng.highest_price = 148.0
    eng.is_running = True
    eng.actual_trade_quantity = 65
    eng.active_sec_id = "42584"
    eng.active_opt_seg = "NSE_FNO"
    eng.emergency_flatten()
    assert not eng.in_position and not eng.is_running
    pnl_line = [m for m in eng.logs if "Final Realized PnL" in m]
    assert pnl_line and "Rs. 1950.0" in pnl_line[0], pnl_line  # (130-100)*65
    eng.emergency_flatten()  # idempotent
    print("PASS emergency flatten squares off at fresh LTP and is idempotent")


def test_live_entry_exception_warns_and_halts():
    eng = make_engine()
    eng.config = base_config(is_paper=False)
    eng.dhan = FakeDhan(fail=True)  # order send raises TimeoutError
    eng.is_running = True
    eng.actual_trade_quantity = 65
    eng.api = FakeAPI(ltp=150.0)
    eng.execute_entry("CE", "42584", "NSE_FNO")
    assert not eng.is_running, "engine must halt on ambiguous order result"
    assert any("may still have reached the exchange" in m for m in eng.logs)
    print("PASS ambiguous live BUY failure halts engine with critical warning")


def test_lot_size_presets_current():
    lots = {k: v["default_lot"] for k, v in dbt.INDEX_PRESETS.items()}
    assert lots == {
        "NIFTY 50": 65, "NIFTY BANK": 30, "FINNIFTY": 60,
        "MIDCPNIFTY": 120, "SENSEX": 20,
    }, lots
    print("PASS lot-size presets match exchange values effective Jan 2026")


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for t in tests:
        t()
    print(f"\n{len(tests)}/{len(tests)} tests passed.")
