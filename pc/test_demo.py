"""Laptop-side checks for the Jeep DEMO and the TRX DEMO. No adapter and no vehicle.

    .venv/bin/python pc/test_demo.py
"""

import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from trx_obd import SecureGatewayError, open_link  # noqa: E402
from xj_protocol import Link  # noqa: E402


def check(cond, msg):
    if not cond:
        raise SystemExit("FAIL: " + msg)


def test_xj_demo():
    link = Link.open("DEMO", inverted=True, on_info=lambda s: None)
    try:
        codes, ok, _raw = link.read_codes()
        check(ok and 0x1C in codes, "XJ DEMO should still return stored code 1C")
        volts = link.read_param(0x0A)
        check(11 < volts < 15, f"XJ battery voltage looked wrong ({volts})")
    finally:
        link.close()


def test_trx_elm_demo():
    notes = []
    link = open_link("DEMO", "elm", notes.append)
    try:
        text = "\n".join(notes)
        check("Secure Gateway" in text, "connect banner should mention the gateway")
        rpm = link.read_param(0x0C)
        check(500 < rpm < 7000, f"rpm out of range ({rpm})")
        boost = link.read_param(0x100)
        check(-15 < boost < 20, f"boost out of range ({boost})")
        lines = link.code_lines()
        joined = "\n".join(lines)
        check("P0300" in joined and "P0171" in joined, "demo stored codes missing")
        check("simulated" in joined, "demo codes must be labeled as simulated")
        model = link.transport.ser.model
        try:
            link.request(b"\x04")
            raise SystemExit("FAIL: Mode 04 should have been refused")
        except SecureGatewayError:
            pass
        check(0x04 not in model.services, "Mode 04 reached the simulated ECU")
        check(all(s in (0x01, 0x03, 0x07, 0x0A) for s in model.services),
              f"unexpected service bytes {model.services}")
    finally:
        link.close()


def test_trx_can_isotp():
    link = open_link("DEMO-CAN", "can", lambda s: None)
    try:
        payload = link.request(bytes([0x09, 0x02]))
        check(payload[3:] == b"DEMOTRXSIMULATED1", f"VIN reassembly failed: {payload!r}")
        rpm = link.read_param(0x0C)
        check(500 < rpm < 7000, f"CAN-path rpm out of range ({rpm})")
    finally:
        link.close()


def test_cli():
    env = os.environ.copy()
    xj = subprocess.run([sys.executable, "xj_scan.py", "--vehicle", "xj", "--cli", "DEMO", "--codes"],
                        cwd=HERE, capture_output=True, text=True)
    check(xj.returncode == 0 and "1C" in xj.stdout, xj.stdout + xj.stderr)
    trx = subprocess.run(
        [sys.executable, "xj_scan.py", "--vehicle", "trx", "--cli", "DEMO", "--seconds", "1"],
        cwd=HERE, capture_output=True, text=True)
    check(trx.returncode == 0 and "P0300" in trx.stdout and "Boost" in trx.stdout, trx.stdout + trx.stderr)
    blocked = subprocess.run(
        [sys.executable, "xj_scan.py", "--vehicle", "trx", "--cli", "DEMO", "--send", "04"],
        cwd=HERE, capture_output=True, text=True)
    check(blocked.returncode != 0 and "Secure Gateway" in (blocked.stdout + blocked.stderr),
          blocked.stdout + blocked.stderr)
    actuator = subprocess.run(
        [sys.executable, "xj_scan.py", "--vehicle", "trx", "--cli", "DEMO", "--actuator", "1A"],
        cwd=HERE, capture_output=True, text=True)
    check(actuator.returncode != 0, "TRX actuator test should be rejected")
    logs = [n for n in os.listdir(os.path.join(HERE, "logs")) if n.startswith("trx_")]
    check(logs, "TRX CLI did not write a log")
    newest = max((os.path.join(HERE, "logs", n) for n in logs), key=os.path.getmtime)
    summary = subprocess.run([sys.executable, os.path.join(HERE, "..", "tools", "summarize.py"), newest],
                             capture_output=True, text=True)
    check(summary.returncode == 0 and "lambda" in summary.stdout, summary.stdout + summary.stderr)
    report = subprocess.run([sys.executable, os.path.join(HERE, "..", "tools", "drive_report.py"), newest],
                            capture_output=True, text=True)
    check(report.returncode == 0 and "boost" in report.stdout, report.stdout + report.stderr)


if __name__ == "__main__":
    test_xj_demo()
    test_trx_elm_demo()
    test_trx_can_isotp()
    test_cli()
    print("ok")
