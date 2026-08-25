# viajy

Dhan index-options first-candle breakout terminal (tkinter) — paper and live modes.

- `dhan_breakout_terminal.py` — the app. `python dhan_breakout_terminal.py`
- `CODE_REVIEW.md` — full audit: 8 critical/high bugs found and fixed, with reasoning
- `tests/test_engine.py` — 16 headless regression tests (`python3 tests/test_engine.py`)

Requires `pip install requests dhanhq` (the `dhanhq` SDK is only needed for live orders;
paper mode runs without it). All times evaluated in IST. Market data stays within Dhan's
documented rate limits (1 req/s marketfeed, 1 req/3s option chain).
