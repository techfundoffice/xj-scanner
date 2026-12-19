"""Break a drive log into speed bands and report load, O2 behaviour and fuel trim in each.

    python3 tools/drive_report.py pc/logs/xj_XXXX.csv [speed_scale]
    xj-drive-report pc/logs/xj_XXXX.csv [speed_scale]

speed_scale multiplies the logged vehicle speed (0.5 if this PCM reports half-mph units).
"""

# The full logic lives in pc/drive_report_tool.py (installed as xj-drive-report).
# When running from the repo, add pc/ to sys.path so we can import it.
import sys
import os

_pc = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "pc")
if os.path.isdir(_pc) and os.path.abspath(_pc) not in sys.path:
    sys.path.insert(0, os.path.abspath(_pc))

from drive_report_tool import main, drive_report  # noqa: E402

if __name__ == "__main__":
    main()
