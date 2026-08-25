# viajy

Dhan index-options first-candle breakout terminal (tkinter) — paper and live modes.

- `dhan_breakout_terminal.py` — the app. `python dhan_breakout_terminal.py`
- `CODE_REVIEW.md` — full audit: 8 critical/high bugs found and fixed, with reasoning
- `tests/test_engine.py` — 16 headless regression tests (`python3 tests/test_engine.py`)
- `build_windows.bat` — one-click local build of the Windows executable

All times evaluated in IST. Market data stays within Dhan's documented rate limits
(1 req/s marketfeed, 1 req/3s option chain).

## Build (standalone executable)

**Automatic:** every push builds `DhanBreakoutTerminal.exe` via GitHub Actions — grab it from
*Actions → Build App → (latest run) → Artifacts*.

**Local (Windows):** install Python 3.10+ from python.org, then double-click `build_windows.bat`.
The exe lands in `dist\DhanBreakoutTerminal.exe`. No Python is needed to run the built exe.

> Some antivirus products flag unsigned PyInstaller binaries. If Defender complains, add an
> exclusion — or build with `--onedir` instead of `--onefile`.

## Run from source

```bash
pip install -r requirements.txt   # dhanhq SDK only needed for LIVE orders
python dhan_breakout_terminal.py

python3 tests/test_engine.py      # 16 regression tests, headless
```
