# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec for xj-scanner.
#
# Windows note: we build console=True so stdout/stderr are visible when the
# user runs the exe from a terminal or passes --cli DEMO.  A pure-GUI run
# (no --cli) opens a Tk window; the console window also appears but is
# harmless and can be minimised.  If a truly windowless build is ever needed,
# set console=False and redirect output inside the app.
#
# Build with: pyinstaller packaging/xj-scan.spec
# or via:     packaging/build.sh  /  packaging/build.ps1

import sys
import os

here = os.path.dirname(os.path.abspath(SPEC))
pc_dir = os.path.join(here, '..', 'pc')
tools_dir = os.path.join(here, '..', 'tools')

a = Analysis(
    [os.path.join(pc_dir, 'xj_scan.py')],
    pathex=[pc_dir, tools_dir],
    binaries=[],
    datas=[
        (os.path.join(here, 'icons', 'xj-scan-xj.svg'), 'packaging/icons'),
        (os.path.join(here, 'icons', 'xj-scan-trx.svg'), 'packaging/icons'),
        # Runtime data files. Frozen modules resolve __file__ under sys._MEIPASS,
        # so top-level pc/*.json go to the bundle root ('.') and pc/reference/*.json
        # go to 'reference/', matching the repo layout the loaders expect.
        (os.path.join(pc_dir, 'fj_enhanced_pids.json'), '.'),
        (os.path.join(pc_dir, 'reference', '*.json'), 'reference'),
    ],
    hiddenimports=[
        'trx_obd',
        'xj_protocol',
        'dtc_table',
        'xj_appdata',
        'xj_shortcuts',
        'summarize_tool',
        'drive_report_tool',
        'tkinter',
        'shift_log',
        'shift_ui',
        'virtual_tuning',
        'tuning_ui',
        'fj_simulator',
        'sim_ui',
        'fj_plus_store',
        'maintenance',
        'trip_log',
        'dtc_history',
        'fj_plus_ui',
        'tkinter.ttk',
        'tkinter.messagebox',
        'serial',
        'serial.tools',
        'serial.tools.list_ports',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='xj-scan',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    # console=True so the CLI mode (--cli DEMO etc.) works and error messages
    # are visible. See note at the top of this file.
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    # icon can be set to an .ico/.icns file; we ship SVG only so leave blank
    # icon=None,
)
