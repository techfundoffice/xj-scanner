"""ELM327 response-parsing and DTC-decoding tests.

Covers:
  - ElmTransport.request() with various real-world reply shapes
  - parse_dtcs() with padded and unpadded CAN Mode 03 payloads
  - TruckModel Mode 03 simulator output producing P0300 and P0171

Run with:
    .venv/bin/python pc/test_elm_dtc.py
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from trx_obd import ElmTransport, LinkError, TruckModel, parse_dtcs  # noqa: E402


def check(cond, msg):
    if not cond:
        raise SystemExit("FAIL: " + msg)


# ---------------------------------------------------------------------------
# Minimal fake serial: returns a fixed canned reply to every write.
# ---------------------------------------------------------------------------

class FakeSerial:
    def __init__(self, reply: bytes):
        self._reply = reply
        self.rx = bytearray()

    def reset_input_buffer(self):
        self.rx.clear()

    def write(self, data):
        self.rx += self._reply

    def read(self, n):
        r = bytes(self.rx[:n])
        del self.rx[:n]
        return r

    def close(self):
        pass


def make_transport(reply: bytes) -> ElmTransport:
    return ElmTransport(FakeSerial(reply))


# ---------------------------------------------------------------------------
# ElmTransport.request() tests
# ---------------------------------------------------------------------------

def test_ats0_unspaced():
    """ATS0 reply with no spaces: "410C1AF8" must decode to 0x41 0x0C 0x1A 0xF8."""
    t = make_transport(b"410C1AF8\r\r>")
    result = t.request(bytes([0x01, 0x0C]))
    check(result == bytes([0x41, 0x0C, 0x1A, 0xF8]),
          f"ATS0 unspaced: got {result.hex()!r}")


def test_ats1_spaced():
    """ATS1 reply with spaces: "41 0C 1A F8" must decode to the same bytes."""
    t = make_transport(b"41 0C 1A F8\r\r>")
    result = t.request(bytes([0x01, 0x0C]))
    check(result == bytes([0x41, 0x0C, 0x1A, 0xF8]),
          f"ATS1 spaced: got {result.hex()!r}")


def test_searching_before_reply():
    """SEARCHING... on the first line must be ignored; reply on the next line used."""
    t = make_transport(b"SEARCHING...\r410C1AF8\r\r>")
    result = t.request(bytes([0x01, 0x0C]))
    check(result == bytes([0x41, 0x0C, 0x1A, 0xF8]),
          f"SEARCHING ignored: got {result.hex()!r}")


def test_echoed_command():
    """Echo of the command on the first line must be dropped."""
    # _command() already strips the echo, so this tests the full chain.
    class EchoFakeSerial(FakeSerial):
        def write(self, data):
            # Prepend the echo of the command (without trailing \r).
            cmd = data.decode("ascii").strip().upper()
            full = (cmd + "\r410C1AF8\r\r>").encode("ascii")
            self.rx += full

    t = ElmTransport(EchoFakeSerial(b""))
    result = t.request(bytes([0x01, 0x0C]))
    check(result == bytes([0x41, 0x0C, 0x1A, 0xF8]),
          f"Echo stripped: got {result.hex()!r}")


def test_no_data_raises_link_error():
    """NO DATA reply must raise LinkError."""
    t = make_transport(b"NO DATA\r\r>")
    try:
        t.request(bytes([0x01, 0x0C]))
        raise SystemExit("FAIL: NO DATA should have raised LinkError")
    except LinkError:
        pass


def test_two_ecu_replies():
    """Two ECU lines (multi-ECU broadcast): return only the first complete response."""
    t = make_transport(b"410C1AF8\r410C2222\r\r>")
    result = t.request(bytes([0x01, 0x0C]))
    # First complete ECU response
    check(result == bytes([0x41, 0x0C, 0x1A, 0xF8]),
          f"Two-ECU: should return first, got {result.hex()!r}")


def test_multiframe_vin():
    """ELM327 multi-frame output: "014" header + "0:" / "1:" continuation lines."""
    # Simulate a VIN reply split over two frames.
    # Decoded bytes: 0x49 0x02 0x01 + "DEMOTRX" = 10 bytes
    # ELM multi-frame format: first line is total byte count in hex (e.g. "00A"),
    # then "0: <hex>", "1: <hex>" etc.
    vin_part0 = bytes([0x49, 0x02, 0x01]) + b"DEMOT"   # 8 bytes
    vin_part1 = b"RX"                                   # 2 bytes
    total = len(vin_part0) + len(vin_part1)             # 10 = 0x00A
    line0 = f"{total:03X}".encode()
    line1 = b"0:" + vin_part0.hex().upper().encode()
    line2 = b"1:" + vin_part1.hex().upper().encode()
    reply = line0 + b"\r" + line1 + b"\r" + line2 + b"\r\r>"
    t = make_transport(reply)
    result = t.request(bytes([0x09, 0x02]))
    expected = vin_part0 + vin_part1
    check(result == expected,
          f"Multi-frame VIN: got {result.hex()!r}, expected {expected.hex()!r}")


# ---------------------------------------------------------------------------
# parse_dtcs() tests
# ---------------------------------------------------------------------------

def test_parse_dtcs_padded_p0420():
    """43 01 04 20 00 00 00 (padded) must yield only P0420 (count=1)."""
    result = parse_dtcs(bytes([0x43, 0x01, 0x04, 0x20, 0x00, 0x00, 0x00]))
    check(result == ["P0420"],
          f"padded P0420: got {result!r}")


def test_parse_dtcs_two_codes():
    """43 02 01 33 C1 00 — count=2 must yield P0133 and U0100."""
    result = parse_dtcs(bytes([0x43, 0x02, 0x01, 0x33, 0xC1, 0x00]))
    check(result == ["P0133", "U0100"],
          f"two codes: got {result!r}")


def test_parse_dtcs_one_code():
    """43 01 01 33 — count=1, one pair, must yield P0133."""
    result = parse_dtcs(bytes([0x43, 0x01, 0x01, 0x33]))
    check(result == ["P0133"],
          f"one code: got {result!r}")


def test_parse_dtcs_padded_p0420_six_bytes():
    """43 01 04 20 00 00 (6 bytes) — count=1 must yield P0420, not P2000."""
    result = parse_dtcs(bytes([0x43, 0x01, 0x04, 0x20, 0x00, 0x00]))
    check(result == ["P0420"],
          f"6-byte padded P0420: got {result!r}")


def test_parse_dtcs_no_codes():
    """43 00 — count=0 must yield an empty list."""
    result = parse_dtcs(bytes([0x43, 0x00]))
    check(result == [],
          f"no codes: got {result!r}")


def test_parse_dtcs_too_short():
    """Single byte or empty payload must not raise, must return []."""
    check(parse_dtcs(bytes([0x43])) == [], "single byte")
    check(parse_dtcs(b"") == [], "empty")


# ---------------------------------------------------------------------------
# TruckModel simulator Mode 03 → P0300, P0171
# ---------------------------------------------------------------------------

def test_simulator_mode03_dtcs():
    """TruckModel Mode 03 reply must decode to P0300 and P0171."""
    model = TruckModel()
    payload = model.request(bytes([0x03]))
    check(payload is not None, "Mode 03 must return a payload")
    codes = parse_dtcs(payload)
    check("P0300" in codes, f"P0300 missing from simulator Mode 03: {codes!r}")
    check("P0171" in codes, f"P0171 missing from simulator Mode 03: {codes!r}")


def test_simulator_mode07_no_codes():
    """TruckModel Mode 07 reply must have count 0 and decode to no pending codes."""
    model = TruckModel()
    payload = model.request(bytes([0x07]))
    check(payload is not None, "Mode 07 must return a payload")
    codes = parse_dtcs(payload)
    check(codes == [], f"Mode 07 pending codes should be empty: {codes!r}")


def test_simulator_mode0a_no_codes():
    """TruckModel Mode 0A reply must have count 0 and decode to no permanent codes."""
    model = TruckModel()
    payload = model.request(bytes([0x0A]))
    check(payload is not None, "Mode 0A must return a payload")
    codes = parse_dtcs(payload)
    check(codes == [], f"Mode 0A permanent codes should be empty: {codes!r}")


# ---------------------------------------------------------------------------
# Run all tests
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    test_ats0_unspaced()
    test_ats1_spaced()
    test_searching_before_reply()
    test_echoed_command()
    test_no_data_raises_link_error()
    test_two_ecu_replies()
    test_multiframe_vin()
    test_parse_dtcs_padded_p0420()
    test_parse_dtcs_two_codes()
    test_parse_dtcs_one_code()
    test_parse_dtcs_padded_p0420_six_bytes()
    test_parse_dtcs_no_codes()
    test_parse_dtcs_too_short()
    test_simulator_mode03_dtcs()
    test_simulator_mode07_no_codes()
    test_simulator_mode0a_no_codes()
    print("ok")
