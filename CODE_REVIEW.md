# Code Review — Dhan Index Options Live Breakout Terminal

**Scope:** full audit of `dhan_breakout_terminal.py` (engine, API client, GUI) for bugs, logic errors, thread-safety issues, and Dhan API misuse. All fixes are applied in this revision and tagged `# FIX(n)` in the source. Verified against the official DhanHQ v2 API docs and current NSE/BSE contract specs.

**Regression tests:** `python3 tests/test_engine.py` → 16/16 passing (runs headless; no GUI/SDK needed).

---

## Critical (could lose real money)

### 1. Fabricated candle levels on feed failure — instant false breakout 🔴
`fetch_specific_candle()`'s `else` branch returned `ltp, ltp` when the intraday API failed — locking **high == low == current spot**. The very next poll, spot is above or below that "level", the breakout condition is instantly true, and in live mode a **real market BUY fires on garbage data**. The `# Do NOT fabricate a price` comment in `execute_entry` shows the right instinct — the same rule was violated here.
**Fix:** return `(None, None)` on failure; the engine waits for real bars (and the 15:15 IST cutoff aborts cleanly). Regression-tested.

### 2. API rate-limit violations (2.5–5 req/s vs a 1 req/s limit) 🔴
The main loop slept **0.4s** while making up to **two** `marketfeed/ltp` calls per cycle (spot + option) when in a position. Dhan's data APIs are capped at 1 request/second ([docs](https://dhanhq.co/docs/v2/market-quote/)); option chain at 1 per 3s ([docs](https://dhanhq.co/docs/v2/option-chain/)). Throttling mid-trade means SL/target checks silently stop updating — the exact moment you need the feed most.
**Fix:** client-side rate limiter (1.05s spacing, thread-safe), poll cadence 1.0s, and **spot + option batched into a single request** (Dhan allows 1000 instruments per request). Also added one bounded retry (after 3.5s) on option-chain throttle/5xx, since the chain is fetched right after the expiry list.

### 3. Stale lot-size presets → live order rejections (DH-905) 🟠
Defaults were NIFTY 50, BANKNIFTY 15, FINNIFTY 25, MIDCPNIFTY 50, SENSEX 10. NSE revised index lots effective Jan 2026 contracts: NIFTY 65, BANKNIFTY 30, FINNIFTY 60, MIDCPNIFTY 120; SENSEX went 10→20 during 2025 ([Economic Times](https://economictimes.indiatimes.com/markets/stocks/news/revised-lot-sizes-for-index-fo-contracts-to-kick-in-tomorrow-heres-what-you-need-to-know/articleshow/126245263.cms)). Wrong sizes fail broker lot-size validation on every live order.
**Fix:** presets updated; also refreshed the default shown in the GUI.

### 4. Incomplete `/charts/intraday` request payload 🟠
The v2 charts contract requires `interval` and `fromDate`/`toDate` ([docs](https://dhanhq.co/docs/v2/historical-data/)). The original sent only `securityId`/`exchangeSegment`/`instrument` — a rejected request falls through to bug #1's LTP fallback.
**Fix:** sends `interval: "1"` plus today's IST session window (09:15–15:30). Also normalises epoch-**millisecond** timestamps (some feeds emit them) so the window alignment can't silently break.

### 5. Double-start race → duplicate live orders 🟠
`on_stop()` re-enabled START immediately, but the engine thread can live for another second (mid-iteration). Pressing START then ran a **second concurrent loop on the same engine object** — two threads both seeing "not in position" on a breakout → two live BUYs.
**Fix:** `on_start` refuses to launch while the previous thread is alive.

### 6. Emergency stop strands a live position 🟠
`stop()` only flipped a flag: a live position kept running at the broker with **no engine managing it**, and no square-off, no warning. Worse, `execute_entry` never re-checked `is_running` after its (now rate-limited) quote fetch — STOP during entry could still place a BUY afterwards.
**Fix:** entry re-checks the run flag before placing an order; `on_stop` detects an open live position, offers square-off, and calls the new race-safe `emergency_flatten()` (runs off-thread so the UI never blocks).

### 7. Time-exit booked PnL at the day's peak 🔴 (paper mode)
`execute_exit(self.highest_price, "TIME_SQUARE_OFF", ...)` passed the **highest price ever seen** as the exit price — in paper mode every 15:15 exit was scored at the top of the move, systematically inflating results (a losing strategy can look profitable).
**Fix:** exits fetch a fresh LTP; only if no quote is available does it fall back to `highest_price`, explicitly logged as an *estimate* (`TIME_SQUARE_OFF_ESTIMATE`).

### 8. Ambiguous order outcomes treated as "no order" 🔴
A `place_order` exception (timeout) or non-success response halted the engine with `in_position = False` — but the order **may have reached the exchange**. The user was left with a possible open position and zero indication.
**Fix:** loud `[CRITICAL] ... may have reached the exchange — check the Dhan terminal` logs on both entry and exit ambiguity; exit responses are now verified, with a critical warning when unconfirmed.

## High

### 9. Session clock assumed the machine is in IST
The 15:15 square-off used `datetime.now()` — wrong on any non-IST box (VPS abroad, Docker UTC). **Fix:** all session-time decisions use a fixed IST timezone helper.

### 10. Candle-wait loop had no cutoff
Started pre-market, on a holiday, or with a dead feed, the wait loop span forever. **Fix:** aborts after 15:15 IST.

### 11. Double-SELL race (engine vs emergency stop)
Without locking, the engine's exit and the UI-thread flatten could both pass `if self.in_position` and each send a SELL → **net short position you never asked for**. **Fix:** `execute_exit` is atomic under `threading.Lock` with an in-position re-check; idempotent (`EXIT SKIPPED` on the second caller). Tested.

## Medium

12. **Crash-prone price extractor** — `float()` on feed values like `"NA"`/`None`/nested dicts raised inside `_extract_price_recursive`, silently degrading every poll. Now a `_safe_float` guard (also used for the new chain-spot fallback).
13. **Stale expiry list on index switch** — `on_index_change` cleared the selection but left the previous index's expiries pickable → contracts armed for the wrong underlying. Values list is now cleared too.
14. **Log spam** — `[WAITING]` every 2s; now throttled to one line / 15s (per message class).
15. **`if c_high` falsy check** in the dashboard treated a legitimate `0.0` level as "no data"; now `is not None`.
16. **Plaintext token file** — `dhan_config.json` now gets `chmod 600` (it is still plaintext — see *Remaining risks*).
17. **Spot fallback for strike selection** — if marketfeed is throttled at arm-time, the ATM is now derived from the option chain's own `data.last_price` instead of aborting.

## Low / notes (no code change required)

- **(L)** `dhanhq` import was effectively mandatory — the fallback still raised `ImportError`, so **paper mode wouldn't even start** without the SDK installed. Import is now fully optional; live mode is refused up-front with a clear message if the SDK is missing.
- `connect_dhan`/`fetch_expiries` run network calls on the UI thread (bounded ~5–11s freeze on auth failure). Left as-is; cosmetic.
- Entry price for live trades is the pre-order LTP; real fills get slippage. Paper PnL is therefore optimistic by construction — by design of the original, kept.
- `manage_position` checks target before SL; if both are gapped through in one tick, target wins (optimistic). Kept.
- One trade per run: after an exit the engine stops (original design). Re-arm manually.
- Trailing SL (`trail` step < `sl_pts`) can lock the stop above entry then exit on the next tick — user-configurable behaviour, left intact.
- The `security_id` key in the v2 option chain is **correct** per the official docs (verified; the earlier suspicion that it must be `securityId` was wrong — `securityId` is only kept as a defensive fallback).
- In BOTH mode CE is evaluated before PE; a degenerate candle (high==low, impossible now that #1 is fixed) would have favoured CE.

## Remaining risks (be honest with yourself)

- **Plaintext credentials on disk** (`dhan_config.json`, opt-out checkbox). Consider an OS keyring.
- **Market orders for entry/exit** — slippage in fast markets is real; no limit/cap logic exists.
- **No order-fill confirmation polling** — `place_order` success means accepted, not filled (no partial-fill/reject handling).
- **REST polling, not websockets** — 1 req/s means up to ~1s of latency on SL checks.
- **Single-shot contract arming** — strike list is snapshotted once; it is not re-resolved if the chain changes.

## Verified against sources

| Fact | Source |
|---|---|
| marketfeed 1 req/s, 1000 instruments/request | dhanhq.co/docs/v2/market-quote |
| option chain 1 req/3s; response uses `security_id`, `data.oc`, strike keys like `"25650.000000"` | dhanhq.co/docs/v2/option-chain |
| `/charts/intraday` requires `interval`, `fromDate`, `toDate` | dhanhq.co/docs/v2/historical-data |
| Lot sizes effective Jan 2026: NIFTY 65, BANKNIFTY 30, FINNIFTY 60, MIDCPNIFTY 120; SENSEX 20 (2025) | Economic Times, Dec 30 2025; sahi.com lot-size table |

## Run

```bash
pip install requests dhanhq      # dhanhq only needed for LIVE orders
python dhan_breakout_terminal.py

python3 tests/test_engine.py     # 16 regression tests, headless
```
