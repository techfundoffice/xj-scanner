"""User-data directory for xj-scanner.

When running from the repo (the pc/ directory exists next to this file), logs
go to pc/logs/ exactly as they always did.  When installed as a package the
repo layout is gone and we fall back to a platform-appropriate user data dir.

No new dependencies: pathlib and os are stdlib.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

# Version is kept here and imported by entry points.
__version__ = "0.4.1"


def _is_repo_root(path: Path) -> bool:
    """Return True if *path* looks like the actual repo root (not a venv lib dir)."""
    # Must have pc/xj_scan.py AND at least one other root-level checkout marker.
    return (
        (path / "pc" / "xj_scan.py").is_file()
        and (
            (path / "pyproject.toml").is_file()
            or (path / "README.md").is_file()
            or (path / "docs").is_dir()
        )
    )


def _repo_root() -> Path | None:
    """Return the repo root if this module is being run from a checkout."""
    # Case 1: installed as <root>/pc/xj_appdata.py  (repo layout: pc/ beside pyproject.toml)
    candidate = Path(__file__).resolve().parent.parent
    if _is_repo_root(candidate):
        return candidate
    # Case 2: running directly from inside the pc/ directory (e.g. python pc/xj_scan.py from root)
    candidate2 = Path(__file__).resolve().parent
    if _is_repo_root(candidate2.parent):
        return candidate2.parent
    return None


def _user_data_dir() -> Path:
    """
    Platform data directory for user logs when not running from a repo.

    - Linux/other: ~/.local/share/xj-scan
    - macOS:       ~/Library/Application Support/xj-scan
    - Windows:     %LOCALAPPDATA%/xj-scan  (falls back to ~/AppData/Local/xj-scan)
    """
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local"
        return Path(base) / "xj-scan"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "xj-scan"
    xdg = os.environ.get("XDG_DATA_HOME", "")
    base = Path(xdg) if xdg else Path.home() / ".local" / "share"
    return base / "xj-scan"


def log_dir(override: str | None = None) -> Path:
    """Return the directory where CSV logs should be written.

    Priority:
    1. `override` argument (used by tests via XJ_LOG_DIR env var).
    2. Repo checkout  →  <root>/pc/logs/
    3. Installed package  →  platform user data dir / logs
    """
    if override is None:
        override = os.environ.get("XJ_LOG_DIR")
    if override:
        return Path(override)
    root = _repo_root()
    if root is not None:
        return root / "pc" / "logs"
    return _user_data_dir() / "logs"
