"""Desktop / Start-Menu shortcut installer for xj-scanner.

Creates launchers so users can start XJ Scan without opening a terminal.

Linux   → ~/.local/share/applications/xj-scan-*.desktop
           (optionally also ~/Desktop/xj-scan-*.desktop if Desktop/ exists)
Windows → %APPDATA%\\Microsoft\\Windows\\Start Menu\\Programs\\XJ Scan\\*.lnk
           via PowerShell WScript.Shell (no extra dependencies)
macOS   → ~/Applications/XJ Scan *.command  (executable shell scripts)

Call manage_shortcuts(install=True) to create, manage_shortcuts(install=False)
to remove.  Pass override_dir to put files somewhere else (used by tests).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

# ---------------------------------------------------------------------------
# Icon management
# ---------------------------------------------------------------------------

_SVG_TEMPLATE = """\
<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" width="64" height="64">
  <rect width="64" height="64" rx="10" fill="{bg}"/>
  <text x="32" y="46" font-family="monospace,sans-serif" font-size="28"
        font-weight="bold" fill="white" text-anchor="middle">{label}</text>
</svg>
"""

_ICON_COLOR = {"xj": "#1a7a30", "trx": "#b22222"}  # dark green / fire-engine red
_ICON_LABEL = {"xj": "XJ", "trx": "TRX"}


def _svg_path(vehicle: str) -> Path:
    """Return (and create if needed) the installed SVG icon path."""
    dest = Path.home() / ".local" / "share" / "icons" / "hicolor" / "scalable" / "apps"
    dest.mkdir(parents=True, exist_ok=True)
    p = dest / f"xj-scan-{vehicle}.svg"
    if not p.exists():
        p.write_text(
            _SVG_TEMPLATE.format(bg=_ICON_COLOR[vehicle], label=_ICON_LABEL[vehicle]),
            encoding="utf-8",
        )
    return p


def _icon_asset(vehicle: str) -> Path:
    """Return the committed SVG asset bundled with the package, falling back to generated."""
    here = Path(__file__).resolve().parent
    # In a repo checkout: pc/../packaging/icons/xj-scan-<vehicle>.svg
    asset = here.parent / "packaging" / "icons" / f"xj-scan-{vehicle}.svg"
    if asset.exists():
        return asset
    # Installed: use the generated icon
    return _svg_path(vehicle)


# ---------------------------------------------------------------------------
# Executable path detection
# ---------------------------------------------------------------------------

def _exe_path() -> str:
    """Return the path to the installed 'xj-scan' executable."""
    if getattr(sys, "frozen", False):
        # Running as a PyInstaller bundle
        return sys.executable
    # Prefer a co-installed script on PATH
    exe = shutil.which("xj-scan")
    if exe:
        return exe
    # Fall back to running this Python with -m (not ideal but works)
    return f"{sys.executable} -m xj_scan"


# ---------------------------------------------------------------------------
# Platform implementations
# ---------------------------------------------------------------------------

def _linux_desktop_dir(override_dir: str | None) -> Path:
    if override_dir:
        return Path(override_dir)
    xdg = os.environ.get("XDG_DATA_HOME", "")
    base = Path(xdg) if xdg else Path.home() / ".local" / "share"
    return base / "applications"


_DESKTOP_TEMPLATE = """\
[Desktop Entry]
Version=1.0
Type=Application
Name={name}
Comment={comment}
Exec={exec_line}
Icon={icon}
Terminal=false
Categories=Utility;
"""

_APPS = [
    {
        "vehicle": "xj",
        "name": "XJ Scan (Jeep)",
        "comment": "Read live engine data from a 1991-95 Jeep Cherokee",
        "extra_args": "",
        "filename": "xj-scan-jeep",
    },
    {
        "vehicle": "trx",
        "name": "XJ Scan (TRX)",
        "comment": "Read OBD-II data from a 2023 Ram 1500 TRX",
        "extra_args": "--vehicle trx",
        "filename": "xj-scan-trx",
    },
]


def _install_linux(override_dir: str | None) -> None:
    desktop_dir = _linux_desktop_dir(override_dir)
    desktop_dir.mkdir(parents=True, exist_ok=True)

    for app in _APPS:
        icon = _icon_asset(app["vehicle"])
        exec_line = _exe_path()
        if app["extra_args"]:
            exec_line = f"{exec_line} {app['extra_args']}"
        content = _DESKTOP_TEMPLATE.format(
            name=app["name"],
            comment=app["comment"],
            exec_line=exec_line,
            icon=str(icon),
        )
        dest = desktop_dir / f"{app['filename']}.desktop"
        dest.write_text(content, encoding="utf-8")
        dest.chmod(0o755)
        print(f"Created {dest}")

        # Optional: also put a copy on ~/Desktop if that directory exists
        if not override_dir:
            user_desktop = Path.home() / "Desktop"
            if user_desktop.is_dir():
                copy = user_desktop / f"{app['filename']}.desktop"
                shutil.copy2(dest, copy)
                copy.chmod(0o755)
                print(f"  Also copied to {copy}")

    # Refresh the desktop database if the tool is available
    if not override_dir and shutil.which("update-desktop-database"):
        subprocess.run(
            ["update-desktop-database", str(desktop_dir)],
            check=False, capture_output=True,
        )


def _uninstall_linux(override_dir: str | None) -> None:
    desktop_dir = _linux_desktop_dir(override_dir)
    for app in _APPS:
        for path in [
            desktop_dir / f"{app['filename']}.desktop",
            Path.home() / "Desktop" / f"{app['filename']}.desktop",
        ]:
            if path.exists():
                path.unlink()
                print(f"Removed {path}")


_PS1_TEMPLATE = r"""
$WshShell = New-Object -ComObject WScript.Shell
$startDir = [System.IO.Path]::Combine($env:APPDATA, 'Microsoft\Windows\Start Menu\Programs\XJ Scan')
New-Item -ItemType Directory -Force -Path $startDir | Out-Null
{shortcuts}
Write-Output "Shortcuts created in $startDir"
"""

_LNK_BLOCK = r"""
$lnk = $WshShell.CreateShortcut((Join-Path $startDir '{filename}.lnk'))
$lnk.TargetPath = '{target}'
$lnk.Arguments = '{args}'
$lnk.Description = '{desc}'
$lnk.WorkingDirectory = $env:USERPROFILE
$lnk.Save()
"""


def _install_windows(override_dir: str | None) -> None:
    target = _exe_path()
    blocks = []
    for app in _APPS:
        blocks.append(
            _LNK_BLOCK.format(
                filename=app["filename"],
                target=target.replace("\\", "\\\\"),
                args=app["extra_args"],
                desc=app["comment"],
            )
        )
    ps1 = _PS1_TEMPLATE.format(shortcuts="".join(blocks))

    if override_dir:
        # In test mode: write the .ps1 to override_dir and report it
        ps1_path = Path(override_dir) / "create-shortcuts.ps1"
        ps1_path.parent.mkdir(parents=True, exist_ok=True)
        ps1_path.write_text(ps1, encoding="utf-8")
        print(f"PowerShell script written to {ps1_path} (not executed in test mode)")
        return

    result = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps1],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        print("WARNING: shortcut creation failed:", result.stderr.strip(), file=sys.stderr)
    else:
        print(result.stdout.strip())


def _uninstall_windows(override_dir: str | None) -> None:
    if override_dir:
        ps1_path = Path(override_dir) / "create-shortcuts.ps1"
        if ps1_path.exists():
            ps1_path.unlink()
            print(f"Removed {ps1_path}")
        return
    start_dir = (
        Path(os.environ.get("APPDATA", ""))
        / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "XJ Scan"
    )
    if start_dir.exists():
        shutil.rmtree(start_dir)
        print(f"Removed {start_dir}")


_COMMAND_TEMPLATE = """\
#!/bin/bash
# {name} launcher
exec "{target}" {args} "$@"
"""


def _install_macos(override_dir: str | None) -> None:
    if override_dir:
        dest_dir = Path(override_dir)
    else:
        dest_dir = Path.home() / "Applications"
    dest_dir.mkdir(parents=True, exist_ok=True)
    target = _exe_path()
    for app in _APPS:
        dest = dest_dir / f"{app['name']}.command"
        content = _COMMAND_TEMPLATE.format(
            name=app["name"],
            target=target,
            args=app["extra_args"],
        )
        dest.write_text(content, encoding="utf-8")
        dest.chmod(0o755)
        print(f"Created {dest}")
        if not override_dir:
            print(
                f"  Tip: on first launch, right-click → Open to bypass Gatekeeper for unsigned apps."
            )


def _uninstall_macos(override_dir: str | None) -> None:
    if override_dir:
        dest_dir = Path(override_dir)
    else:
        dest_dir = Path.home() / "Applications"
    for app in _APPS:
        p = dest_dir / f"{app['name']}.command"
        if p.exists():
            p.unlink()
            print(f"Removed {p}")


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def manage_shortcuts(install: bool, override_dir: str | None = None) -> None:
    """Create (install=True) or remove (install=False) desktop launchers."""
    platform = sys.platform
    if platform.startswith("linux"):
        fn = _install_linux if install else _uninstall_linux
        fn(override_dir)
    elif platform == "win32":
        fn = _install_windows if install else _uninstall_windows
        fn(override_dir)
    elif platform == "darwin":
        fn = _install_macos if install else _uninstall_macos
        fn(override_dir)
    else:
        print(
            f"Shortcuts not supported on {platform}. "
            "Run xj-scan or xj-scan --vehicle trx directly.",
            file=sys.stderr,
        )
