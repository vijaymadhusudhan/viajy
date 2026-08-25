# viajy

Dhan index-options first-candle breakout terminal (tkinter) — paper and live modes.

- `dhan_breakout_terminal.py` — the app. `python dhan_breakout_terminal.py`
- `CODE_REVIEW.md` — full audit: 8 critical/high bugs found and fixed, with reasoning
- `tests/test_engine.py` — 16 headless regression tests (`python3 tests/test_engine.py`)
- `build_windows.bat` — one-click local build of the Windows executable

All times evaluated in IST. Market data stays within Dhan's documented rate limits
(1 req/s marketfeed, 1 req/3s option chain).

## Build (standalone Windows executable)

Install Python 3.10+ from [python.org](https://www.python.org/downloads/) (tick *Add to PATH* during
install — this is needed only **once**, to build), then double-click **`build_windows.bat`**.

The script installs dependencies, runs the 16 regression tests, and produces
**`dist\DhanBreakoutTerminal.exe`** — a single standalone file that runs on any Windows PC
without Python installed.

> Some antivirus products flag unsigned PyInstaller binaries. If Defender complains, add an
> exclusion — or change `--onefile` to `--onedir` in `build_windows.bat`.

## Run from source

```bash
pip install -r requirements.txt   # dhanhq SDK only needed for LIVE orders
python dhan_breakout_terminal.py

python3 tests/test_engine.py      # 16 regression tests, headless
```
