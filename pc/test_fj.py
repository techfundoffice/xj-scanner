"""Laptop-side checks for the 2012 Toyota FJ Cruiser profile. No adapter and no vehicle.

    .venv/bin/python pc/test_fj.py
"""

import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import fj_obd  # noqa: E402
from fj_obd import (  # noqa: E402
    ENH_ATF_PAN, ENH_ATF_TQC, ENH_GEAR, ENH_LOCKUP, FJ_ALL_BY_ID, FJ_PARAMS, open_link,
)
from trx_obd import SecureGatewayError, open_link as open_trx  # noqa: E402
from xj_protocol import LinkError  # noqa: E402

PY = sys.executable


def check(cond, msg):
    if not cond:
        raise SystemExit("FAIL: " + msg)


def run_cli(*args, stdin=None):
    return subprocess.run([PY, "xj_scan.py", *args], cwd=HERE, input=stdin,
                          capture_output=True, text=True, timeout=60)


def test_fj_demo_values():
    ranges = {
        0x0C: (500, 5000), 0x0D: (0, 120), 0x05: (150, 230), 0x0F: (40, 160),
        0x04: (0, 100), 0x11: (0, 100), 0x0B: (15, 99), 0x33: (80, 105),
        0x0E: (-10, 50), 0x10: (1, 120),
        0x06: (-15, 15), 0x07: (-15, 15), 0x08: (-15, 15), 0x09: (-15, 15),
        0x24: (0.7, 1.3), 0x28: (0.7, 1.3), 0x15: (0, 1.1), 0x19: (0, 1.1),
        0x3C: (500, 1700), 0x3D: (500, 1700), 0x3E: (500, 1700), 0x3F: (500, 1700),
        0x2F: (0, 100), 0x42: (11, 15.5),
    }
    for port, adapter in (("DEMO", "elm"), ("DEMO-CAN", "can")):
        link = open_link(port, adapter, lambda s: None)
        try:
            for pid, (lo, hi) in ranges.items():
                v = link.read_param(pid)
                check(lo <= v <= hi, f"{port}: PID {pid:02X} = {v} outside {lo}..{hi}")
            check(link.read_param(0x0B) < link.read_param(0x33),
                  f"{port}: MAP should stay below baro on a naturally aspirated engine")
            for key in (ENH_ATF_PAN, ENH_ATF_TQC):
                v = link.read_enhanced(key)
                check(80 <= v <= 260, f"{port}: {key} = {v} F looks wrong")
            g = link.read_enhanced(ENH_GEAR)
            check(g in (1, 2, 3, 4, 5), f"{port}: gear {g}")
            check(link.read_enhanced(ENH_LOCKUP) in (0, 1), f"{port}: lock-up not 0/1")
        finally:
            link.close()


def test_no_boost():
    names = " ".join(p.name.lower() for p in FJ_ALL_BY_ID.values())
    check("boost" not in names, "FJ must not have a boost parameter")
    check(0x100 not in FJ_ALL_BY_ID, "TRX computed boost id leaked into the FJ list")


def test_support_bitmap():
    link = open_link("DEMO", "elm", lambda s: None)
    try:
        sup = link.supported_pids()
        check(sup is not None, "DEMO should report a support bitmap")
        for p in FJ_PARAMS:
            check(p.pid in sup, f"DEMO bitmap missing PID {p.pid:02X}")
        check(link.is_pid_supported(0x10) and not link.is_pid_supported(0x5E),
              "support check wrong")
        # Unknown bitmap: do not hide parameters.
        link._supported_known = False
        check(link.is_pid_supported(0x5E), "unknown bitmap should not mark PIDs unsupported")
    finally:
        link.close()


def test_dtcs_and_clear():
    link = open_link("DEMO", "elm", lambda s: None)
    try:
        stored = link.read_dtcs(0x03)
        check("P0456" in stored and "P0171" in stored, f"demo stored codes {stored}")
        check("P0171" in link.read_dtcs(0x07), "demo pending code missing")
        model = link.transport.ser.model
        link.clear_codes()
        check(0x04 in model.services, "Mode 04 did not reach the simulated FJ ECU")
        check(link.read_dtcs(0x03) == [] and link.read_dtcs(0x07) == [], "codes not cleared")
    finally:
        link.close()

    trx = open_trx("DEMO", "elm", lambda s: None)
    try:
        try:
            trx.request(b"\x04")
            raise SystemExit("FAIL: TRX Mode 04 should still be refused")
        except SecureGatewayError:
            pass
    finally:
        trx.close()


def test_service_limits():
    link = open_link("DEMO", "elm", lambda s: None)
    try:
        for bad in (b"\x08\x01", b"\x2E\x01\x02", b"\x21\x81", b"\x31\x01"):
            try:
                link.request(bad)
                raise SystemExit(f"FAIL: {bad.hex()} should be refused for the FJ")
            except LinkError:
                pass
    finally:
        link.close()


class _RecordedTransport:
    """Hands back payload bytes captured from OBDb's recorded 2012 replies."""

    def __init__(self, replies):
        self.replies = replies

    def request(self, payload, timeout=1.5):
        return self.replies[bytes(payload)]

    def close(self):
        pass


def _payload(frame_hex):
    """OBDb records a full CAN frame: 7E8, PCI length, then the payload."""
    check(frame_hex.startswith("7E8"), f"unexpected id in {frame_hex}")
    raw = bytes.fromhex(frame_hex[3:])   # 11-bit id is 3 hex digits
    n = raw[0] & 0x0F
    return raw[1:1 + n]


def test_obdb_recorded_decode():
    defs = json.load(open(os.path.join(HERE, "fj_enhanced_pids.json"), encoding="utf-8"))
    check(defs["license"] == "CC-BY-SA-4.0" and "OBDb" in defs["attribution"], "missing OBDb credit")
    check(defs["model_year"] == 2012, "data file should say model year 2012")
    cases_2182 = [
        ("7E80661825C805C80", 52.5, 52.5),
        ("7E80661827C6083E0", 84.375, 91.875),
        ("7E80661827E407EE0", 86.25, 86.875),
    ]
    for frame, pan_c, tqc_c in cases_2182:
        link = fj_obd.FjLink(_RecordedTransport({b"\x21\x82": _payload(frame)}))
        pan = link.read_enhanced(ENH_ATF_PAN)
        tqc = link.read_enhanced(ENH_ATF_TQC)
        check(abs(pan - (pan_c * 1.8 + 32)) < 0.1, f"{frame}: pan {pan}")
        check(abs(tqc - (tqc_c * 1.8 + 32)) < 0.1, f"{frame}: converter {tqc}")
    for frame, gear, lock in (("7E8056185010010", 1, 0), ("7E8056185050010", 5, 0),
                              ("7E8056185058018", 5, 1)):
        link = fj_obd.FjLink(_RecordedTransport({b"\x21\x85": _payload(frame)}))
        check(link.read_enhanced(ENH_GEAR) == gear, f"{frame}: gear")
        check(link.read_enhanced(ENH_LOCKUP) == lock, f"{frame}: lock-up")


def test_cli():
    r = run_cli("--vehicle", "fj", "--cli", "DEMO", "--seconds", "1")
    # With no --vehicle the FJ is the default, in text mode too.
    d = run_cli("--cli", "DEMO", "--seconds", "1")
    check(d.returncode == 0 and "FJ" in d.stdout and "Jeep" not in d.stdout,
          "no --vehicle should run the FJ demo\n" + d.stdout + d.stderr)
    check(r.returncode == 0, r.stdout + r.stderr)
    for text in ("FJ Cruiser", "P0456", "Mass air flow", "ATF pan temp", "Gear"):
        check(text in r.stdout, f"FJ CLI output missing {text!r}\n{r.stdout}")
    check("Boost" not in r.stdout, "FJ CLI printed boost")
    logs = [n for n in os.listdir(os.path.join(HERE, "logs")) if n.startswith("fj_")]
    check(logs, "FJ CLI did not write an fj_ log")

    r = run_cli("--vehicle", "fj", "--cli", "DEMO-CAN", "--seconds", "1")
    check(r.returncode == 0 and "Engine speed" in r.stdout, r.stdout + r.stderr)

    r = run_cli("--vehicle", "fj", "--cli", "DEMO", "--actuator", "1A")
    check(r.returncode != 0, "FJ actuator switch should be rejected")

    # Clear codes asks first; anything but YES leaves them alone.
    r = run_cli("--vehicle", "fj", "--cli", "DEMO", "--clear-codes", "--codes", stdin="no\n")
    check(r.returncode == 0 and "Aborted" in r.stdout and "Codes cleared." not in r.stdout, r.stdout + r.stderr)
    r = run_cli("--vehicle", "fj", "--cli", "DEMO", "--clear-codes", "--yes", "--codes")
    check(r.returncode == 0 and "Codes cleared." in r.stdout and "Stored (Mode 03): none" in r.stdout,
          r.stdout + r.stderr)

    r = run_cli("--vehicle", "trx", "--cli", "DEMO", "--send", "04")
    check(r.returncode != 0 and "Secure Gateway" in r.stdout + r.stderr, "TRX clear must stay refused")
    r = run_cli("--vehicle", "trx", "--clear-codes", "--cli", "DEMO")
    check(r.returncode != 0, "--clear-codes must be refused for the TRX")


def test_gui_dropdown():
    try:
        import tkinter as tk
        probe = tk.Tk()
        probe.destroy()
    except Exception as e:  # no display
        print(f"skip GUI check: {e}")
        return
    from tkinter import ttk
    import xj_scan
    found, titles = [], []
    real_mainloop = tk.Misc.mainloop

    def fake_mainloop(self, *a, **k):
        titles.append(self.title())

        def walk(w):
            for c in w.winfo_children():
                if isinstance(c, ttk.Combobox):
                    found.extend(c.cget("values"))
                walk(c)
        walk(self)
        self.destroy()

    tk.Misc.mainloop = fake_mainloop
    try:
        xj_scan.run_gui()  # no argument: the window should open on the default vehicle, the FJ
    finally:
        tk.Misc.mainloop = real_mainloop
    check("2012 Toyota FJ Cruiser" in found, f"dropdown values {found}")
    check(titles and titles[0].startswith("FJ Scan"), f"window title {titles!r}")
    check("DEMO - simulated FJ Cruiser" in found, f"port list should offer the FJ demo: {found}")


if __name__ == "__main__":
    test_fj_demo_values()
    test_no_boost()
    test_support_bitmap()
    test_dtcs_and_clear()
    test_service_limits()
    test_obdb_recorded_decode()
    test_cli()
    if "--gui" in sys.argv:
        test_gui_dropdown()
    print("ok")
