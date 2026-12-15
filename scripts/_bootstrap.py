import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# 19-Nov-2026: every script's screen output is ALSO saved to data/logs/<date>/<script>.log (append, colours
# removed), so a run can be read again later in the day. The screen shows exactly what it showed before.
# Switch off with the environment variable SI_NO_LOG=1. Logging must never break a script.
import os as _os
import re as _re
import threading as _threading
import time as _time

_ANSI = _re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


class _Tee:
    def __init__(self, stream, fh, lock):
        self._s, self._fh, self._lock = stream, fh, lock

    def write(self, text):
        n = self._s.write(text)
        try:
            with self._lock:
                self._fh.write(_ANSI.sub("", text))
                if "\n" in text:
                    self._fh.flush()
        except Exception:
            pass
        return n

    def flush(self):
        try:
            self._s.flush()
        finally:
            try:
                self._fh.flush()
            except Exception:
                pass

    def reconfigure(self, *a, **k):
        return self._s.reconfigure(*a, **k)

    def __getattr__(self, name):          # isatty, encoding, buffer, fileno ... -> the real console
        return getattr(self._s, name)


def _start_log():
    if _os.environ.get("SI_NO_LOG") == "1" or isinstance(sys.stdout, _Tee):
        return
    if "pytest" in sys.modules or "streamlit" in sys.modules:      # tests / the practice web app
        return
    try:
        root = Path(__file__).resolve().parent.parent / "data" / "logs" / _time.strftime("%Y-%m-%d")
        root.mkdir(parents=True, exist_ok=True)
        name = Path(sys.argv[0]).stem or "python"
        fh = open(root / f"{name}.log", "a", encoding="utf-8", errors="replace")
        fh.write(f"\n===== {_time.strftime('%Y-%m-%d %H:%M:%S')}  {name} {' '.join(sys.argv[1:])} =====\n")
        fh.flush()
        lock = _threading.Lock()
        sys.stdout = _Tee(sys.stdout, fh, lock)
        sys.stderr = _Tee(sys.stderr, fh, lock)
    except Exception:
        pass


_start_log()
