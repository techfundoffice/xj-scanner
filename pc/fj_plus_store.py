"""Shared on-disk helpers for FJ Plus (maintenance, trips, DTC history).

Data lives under the xj-scanner config directory:
  $XJ_SCANNER_CONFIG_DIR  if set (tests)
  else $XDG_CONFIG_HOME/xj-scanner
  else ~/.config/xj-scanner
"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime


def config_dir():
    """Return the config directory, creating it on demand."""
    override = os.environ.get("XJ_SCANNER_CONFIG_DIR")
    if override:
        path = override
    else:
        xdg = os.environ.get("XDG_CONFIG_HOME")
        base = xdg if xdg else os.path.join(os.path.expanduser("~"), ".config")
        path = os.path.join(base, "xj-scanner")
    os.makedirs(path, exist_ok=True)
    return path


def store_path(filename):
    """Absolute path of a JSON file inside config_dir()."""
    return os.path.join(config_dir(), filename)


def load_json(path, default):
    """Load JSON from path. Missing or corrupt files return default (copied if a dict/list)."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return _clone_default(default)
    if data is None:
        return _clone_default(default)
    return data


def save_json(path, data):
    """Atomically write JSON: temp file in the same directory, then os.replace."""
    directory = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", suffix=".json", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def now_iso():
    """Local timestamp with UTC offset, seconds resolution."""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _clone_default(default):
    if isinstance(default, dict):
        return dict(default)
    if isinstance(default, list):
        return list(default)
    return default
