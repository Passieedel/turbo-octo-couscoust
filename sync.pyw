"""Silent sync for Windows Task Scheduler: run with pyw.exe, so no console window flashes.

Output is appended to data/sync.log (last ~500 lines kept).
"""
import contextlib
import datetime as dt
import io
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from dashboard.__main__ import main  # noqa: E402

buf = io.StringIO()
with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
    try:
        main(["sync"])
    except SystemExit:
        pass
    except Exception:
        traceback.print_exc()

log = ROOT / "data" / "sync.log"
log.parent.mkdir(exist_ok=True)
old = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
new = [f"--- {dt.datetime.now():%Y-%m-%d %H:%M}"] + buf.getvalue().rstrip().splitlines()
log.write_text("\n".join((old + new)[-500:]) + "\n", encoding="utf-8")
