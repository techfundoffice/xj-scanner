"""Tests for the packaging additions: log-dir detection, shortcuts, and entry-point shims.

    python3 pc/test_packaging.py
"""

import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

from xj_appdata import _is_repo_root, _user_data_dir, log_dir  # noqa: E402
from xj_shortcuts import manage_shortcuts  # noqa: E402


def check(cond, msg):
    if not cond:
        raise SystemExit("FAIL: " + msg)


# ---------------------------------------------------------------------------
# xj_appdata: log directory resolution
# ---------------------------------------------------------------------------

def test_repo_root_detection():
    """_is_repo_root returns True for the real repo, False for a venv lib dir."""
    root = Path(REPO_ROOT)
    check(_is_repo_root(root), f"should recognise {root} as repo root")

    # Simulate the venv lib dir that caused the original bug:
    with tempfile.TemporaryDirectory() as td:
        fake_lib = Path(td) / "python3.13"
        fake_pc = fake_lib / "pc"
        fake_pc.mkdir(parents=True)
        # No pyproject.toml / README.md / docs at fake_lib level
        check(not _is_repo_root(fake_lib), "venv python3.x/ dir should NOT be repo root")

        # Even if there's a pc/xj_scan.py but no other root markers
        (fake_pc / "xj_scan.py").write_text("")
        check(not _is_repo_root(fake_lib), "pc/xj_scan.py alone should NOT make it a repo root")

        # With a README.md it should pass
        (fake_lib / "README.md").write_text("")
        check(_is_repo_root(fake_lib), "pc/xj_scan.py + README.md should make it a repo root")


def test_log_dir_in_repo():
    """log_dir() inside a repo checkout points to pc/logs/."""
    d = log_dir()
    expected = str(Path(REPO_ROOT) / "pc" / "logs")
    check(str(d) == expected, f"expected {expected}, got {d}")


def test_log_dir_override():
    """XJ_LOG_DIR env var overrides the directory."""
    old = os.environ.pop("XJ_LOG_DIR", None)
    try:
        os.environ["XJ_LOG_DIR"] = "/tmp/xj_test_logs"
        d = log_dir()
        check(str(d) == "/tmp/xj_test_logs", f"env override failed: {d}")
    finally:
        if old is not None:
            os.environ["XJ_LOG_DIR"] = old
        else:
            os.environ.pop("XJ_LOG_DIR", None)


def test_user_data_dir():
    """_user_data_dir() returns a path under the home directory (Linux)."""
    d = _user_data_dir()
    home = str(Path.home())
    check(str(d).startswith(home), f"user data dir {d} not under home {home}")
    check("xj-scan" in str(d), f"user data dir {d} should contain 'xj-scan'")


# ---------------------------------------------------------------------------
# xj_shortcuts: Linux .desktop creation and removal
# ---------------------------------------------------------------------------

def test_shortcuts_install_uninstall():
    """manage_shortcuts creates and removes .desktop files in override_dir."""
    with tempfile.TemporaryDirectory() as td:
        manage_shortcuts(install=True, override_dir=td)
        files = list(Path(td).glob("*.desktop"))
        check(len(files) == 2, f"expected 2 .desktop files, got {[f.name for f in files]}")

        for f in files:
            text = f.read_text(encoding="utf-8")
            check("[Desktop Entry]" in text, f"{f.name} missing [Desktop Entry] header")
            check("Type=Application" in text, f"{f.name} missing Type=Application")
            check("Exec=" in text, f"{f.name} missing Exec= line")
            check("Terminal=false" in text, f"{f.name} has Terminal=false")

        jeep = Path(td) / "xj-scan-jeep.desktop"
        trx = Path(td) / "xj-scan-trx.desktop"
        check(jeep.exists(), "xj-scan-jeep.desktop not created")
        check(trx.exists(), "xj-scan-trx.desktop not created")
        check("--vehicle trx" in trx.read_text(), "TRX .desktop missing --vehicle trx")
        check("--vehicle" not in jeep.read_text(), "Jeep .desktop should not have --vehicle flag")

        manage_shortcuts(install=False, override_dir=td)
        remaining = list(Path(td).glob("*.desktop"))
        check(len(remaining) == 0, f"uninstall left files: {[f.name for f in remaining]}")


# ---------------------------------------------------------------------------
# Entry-point shims: tools/summarize.py and tools/drive_report.py
# ---------------------------------------------------------------------------

def _make_trx_log() -> str:
    """Run a 2s TRX DEMO and return the path of the log it wrote."""
    env = os.environ.copy()
    env["XJ_LOG_DIR"] = "/tmp/xj_packaging_test_logs"
    os.makedirs("/tmp/xj_packaging_test_logs", exist_ok=True)
    r = subprocess.run(
        [sys.executable, os.path.join(HERE, "xj_scan.py"),
         "--vehicle", "trx", "--cli", "DEMO", "--seconds", "2"],
        cwd=HERE, capture_output=True, text=True, env=env,
    )
    check(r.returncode == 0, f"TRX DEMO failed:\n{r.stdout}\n{r.stderr}")
    logs = sorted(Path("/tmp/xj_packaging_test_logs").glob("trx_*.csv"))
    check(logs, "TRX DEMO did not write a log to XJ_LOG_DIR")
    return str(logs[-1])


def test_tools_summarize():
    """python3 tools/summarize.py works on a TRX log."""
    log = _make_trx_log()
    r = subprocess.run(
        [sys.executable, os.path.join(REPO_ROOT, "tools", "summarize.py"), log],
        capture_output=True, text=True,
    )
    check(r.returncode == 0, f"summarize.py failed:\n{r.stdout}\n{r.stderr}")
    check("lambda" in r.stdout, f"summarize.py output missing 'lambda':\n{r.stdout}")
    check("TRX" in r.stdout, f"summarize.py output missing 'TRX':\n{r.stdout}")


def test_tools_drive_report():
    """python3 tools/drive_report.py works on a TRX log."""
    log = _make_trx_log()
    r = subprocess.run(
        [sys.executable, os.path.join(REPO_ROOT, "tools", "drive_report.py"), log],
        capture_output=True, text=True,
    )
    check(r.returncode == 0, f"drive_report.py failed:\n{r.stdout}\n{r.stderr}")
    check("boost" in r.stdout, f"drive_report.py output missing 'boost':\n{r.stdout}")


def test_summarize_tool_no_args():
    """xj-summarize (summarize_tool.main) exits with usage message, not a traceback."""
    r = subprocess.run(
        [sys.executable, os.path.join(HERE, "summarize_tool.py")],
        capture_output=True, text=True,
    )
    check(r.returncode != 0, "summarize_tool should exit non-zero with no args")
    check("usage" in r.stderr.lower() or "usage" in r.stdout.lower(),
          f"expected usage message, got:\n{r.stdout}\n{r.stderr}")


def test_drive_report_tool_no_args():
    """xj-drive-report (drive_report_tool.main) exits with usage message, not a traceback."""
    r = subprocess.run(
        [sys.executable, os.path.join(HERE, "drive_report_tool.py")],
        capture_output=True, text=True,
    )
    check(r.returncode != 0, "drive_report_tool should exit non-zero with no args")
    check("usage" in r.stderr.lower() or "usage" in r.stdout.lower(),
          f"expected usage message, got:\n{r.stdout}\n{r.stderr}")


# ---------------------------------------------------------------------------

if __name__ == "__main__":
    test_repo_root_detection()
    print("ok: repo root detection")
    test_log_dir_in_repo()
    print("ok: log_dir in repo")
    test_log_dir_override()
    print("ok: log_dir override")
    test_user_data_dir()
    print("ok: user data dir")
    test_shortcuts_install_uninstall()
    print("ok: shortcuts install/uninstall")
    test_tools_summarize()
    print("ok: tools/summarize.py")
    test_tools_drive_report()
    print("ok: tools/drive_report.py")
    test_summarize_tool_no_args()
    print("ok: summarize_tool no-args usage")
    test_drive_report_tool_no_args()
    print("ok: drive_report_tool no-args usage")
    print("\nAll packaging tests passed.")
