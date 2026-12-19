"""Summarize an xj_scan CSV: a timeline every N seconds plus O2 behaviour over the last window.

    python3 tools/summarize.py pc/logs/xj_XXXX.csv [step_seconds] [window_seconds]
    xj-summarize pc/logs/xj_XXXX.csv [step_seconds] [window_seconds]
"""

# The full logic lives in pc/summarize_tool.py (installed as xj-summarize).
# When running from the repo, add pc/ to sys.path so we can import it.
import sys
import os

_pc = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "pc")
if os.path.isdir(_pc) and os.path.abspath(_pc) not in sys.path:
    sys.path.insert(0, os.path.abspath(_pc))

from summarize_tool import main, summarize  # noqa: E402

if __name__ == "__main__":
    main()
