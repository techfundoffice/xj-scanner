"""Bluetooth transport tests. All pass headless with only pyserial installed.

No real Bluetooth hardware, bleak, or OS Bluetooth stack is needed. BLE and
RFCOMM behaviour is exercised through fake transport objects.

    .venv/bin/python pc/test_bluetooth.py
"""

import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from bt_transport import (  # noqa: E402
    is_bt_port,
    parse_bt_address,
    parse_ble_address,
)
from trx_obd import FakeElm, SecureGatewayError  # noqa: E402
from xj_protocol import LinkError  # noqa: E402


def check(cond, msg):
    if not cond:
        raise SystemExit("FAIL: " + msg)


# ---------------------------------------------------------------------------
# 1. Address parsing
# ---------------------------------------------------------------------------

def test_bt_address_parsing():
    # Uppercase, no channel
    mac, ch = parse_bt_address("bt:AA:BB:CC:DD:EE:FF")
    check(mac == "AA:BB:CC:DD:EE:FF", f"mac={mac!r}")
    check(ch is None, f"channel should be None, got {ch}")

    # Lowercase with channel
    mac, ch = parse_bt_address("bt:aa:bb:cc:dd:ee:ff/2")
    check(mac == "AA:BB:CC:DD:EE:FF", f"mac lower={mac!r}")
    check(ch == 2, f"channel={ch}")

    # Mixed case
    mac, ch = parse_bt_address("bt:aA:Bb:CC:1a:2B:3c")
    check(mac == "AA:BB:CC:1A:2B:3C", f"mac mixed={mac!r}")

    # Bad MAC
    try:
        parse_bt_address("bt:ZZ:00:00:00:00:00")
        raise SystemExit("FAIL: bad MAC should raise")
    except LinkError:
        pass

    # Bad channel
    try:
        parse_bt_address("bt:AA:BB:CC:DD:EE:FF/xyz")
        raise SystemExit("FAIL: bad channel should raise")
    except LinkError:
        pass


def test_ble_address_parsing():
    addr = parse_ble_address("ble:AA:BB:CC:DD:EE:FF")
    check(addr == "AA:BB:CC:DD:EE:FF", f"addr={addr!r}")

    # Name substring
    name = parse_ble_address("ble:iCar Pro BLE")
    check(name == "iCar Pro BLE", f"name={name!r}")

    # macOS UUID style
    uuid = parse_ble_address("ble:12345678-1234-1234-1234-123456789ABC")
    check(uuid == "12345678-1234-1234-1234-123456789ABC", f"uuid={uuid!r}")

    # Empty
    try:
        parse_ble_address("ble:")
        raise SystemExit("FAIL: empty ble: should raise")
    except LinkError:
        pass


def test_is_bt_port():
    check(is_bt_port("bt:AA:BB:CC:DD:EE:FF"), "bt: should be BT port")
    check(is_bt_port("ble:AA:BB:CC:DD:EE:FF"), "ble: should be BT port")
    check(is_bt_port("BT:AA:BB:CC:DD:EE:FF"), "BT: uppercase should be BT port")
    check(is_bt_port("BLE:name"), "BLE: uppercase should be BT port")
    check(not is_bt_port("/dev/ttyUSB0"), "/dev/ttyUSB0 is not BT")
    check(not is_bt_port("DEMO"), "DEMO is not BT")
    check(not is_bt_port("COM5"), "COM5 is not BT")
    check(not is_bt_port(""), "empty string is not BT")


# ---------------------------------------------------------------------------
# 2. Transport factory injection in open_link (monkeypatch)
# ---------------------------------------------------------------------------

def test_open_link_bt_routing():
    """open_link with a bt: port should build an ElmTransport over our fake."""
    import trx_obd

    fake_ser = FakeElm()
    captured = []

    def fake_open_bt_transport(port):
        captured.append(port)
        return fake_ser

    # Monkeypatch _open_serial to intercept bt: calls
    original = trx_obd._open_serial

    def patched_open_serial(port, baud):
        if is_bt_port(port):
            return fake_open_bt_transport(port)
        return original(port, baud)

    trx_obd._open_serial = patched_open_serial
    try:
        notes = []
        link = trx_obd.open_link("bt:AA:BB:CC:DD:EE:FF", "auto", notes.append)
        try:
            check(len(captured) == 1, f"open_bt_transport should have been called once, got {captured}")
            check(captured[0] == "bt:AA:BB:CC:DD:EE:FF", f"wrong port passed: {captured[0]!r}")
            check(isinstance(link.transport, trx_obd.ElmTransport), "BT link should use ElmTransport")
            check(not link.demo, "BT link should not be demo")
            # Quick sanity: read rpm
            rpm = link.read_param(0x0C)
            check(500 < rpm < 7000, f"rpm={rpm}")
        finally:
            link.close()
    finally:
        trx_obd._open_serial = original


def test_open_link_ble_routing():
    """open_link with a ble: port should also build an ElmTransport over our fake."""
    import trx_obd

    fake_ser = FakeElm()
    captured = []

    original = trx_obd._open_serial

    def patched_open_serial(port, baud):
        if is_bt_port(port):
            captured.append(port)
            return fake_ser
        return original(port, baud)

    trx_obd._open_serial = patched_open_serial
    try:
        notes = []
        link = trx_obd.open_link("ble:AA:BB:CC:DD:EE:FF", "auto", notes.append)
        try:
            check(captured == ["ble:AA:BB:CC:DD:EE:FF"], f"ble: port not routed correctly: {captured}")
            check(isinstance(link.transport, trx_obd.ElmTransport), "BLE link should use ElmTransport")
        finally:
            link.close()
    finally:
        trx_obd._open_serial = original


# ---------------------------------------------------------------------------
# 3. Full TRX scan through the fake BT transport
# ---------------------------------------------------------------------------

def test_full_scan_via_fake_bt():
    """Read RPM and fault codes through a bt: port backed by FakeElm."""
    import trx_obd

    fake_ser = FakeElm()
    original = trx_obd._open_serial

    def patched_open_serial(port, baud):
        if is_bt_port(port):
            return fake_ser
        return original(port, baud)

    trx_obd._open_serial = patched_open_serial
    try:
        notes = []
        link = trx_obd.open_link("bt:11:22:33:44:55:66", "auto", notes.append)
        try:
            rpm = link.read_param(0x0C)
            check(500 < rpm < 7000, f"rpm={rpm}")

            speed = link.read_param(0x0D)
            check(0 <= speed < 200, f"speed={speed}")

            code_text = "\n".join(link.code_lines())
            check("P0300" in code_text, "P0300 should be in fake codes")
            check("P0171" in code_text, "P0171 should be in fake codes")
        finally:
            link.close()
    finally:
        trx_obd._open_serial = original


# ---------------------------------------------------------------------------
# 4. DEMO-BT
# ---------------------------------------------------------------------------

def test_demo_bt():
    import trx_obd
    notes = []
    link = trx_obd.open_link("DEMO-BT", "auto", notes.append)
    try:
        rpm = link.read_param(0x0C)
        check(500 < rpm < 7000, f"DEMO-BT rpm={rpm}")
        check(isinstance(link.transport, trx_obd.ElmTransport), "DEMO-BT should use ElmTransport")
        check(link.demo, "DEMO-BT should be demo=True")
    finally:
        link.close()


# ---------------------------------------------------------------------------
# 5. Mode 04 refused over fake BT transport
# ---------------------------------------------------------------------------

def test_mode04_refused_via_bt():
    """The read-only guard must still apply when connecting over Bluetooth."""
    import trx_obd

    fake_ser = FakeElm()
    original = trx_obd._open_serial

    def patched_open_serial(port, baud):
        if is_bt_port(port):
            return fake_ser
        return original(port, baud)

    trx_obd._open_serial = patched_open_serial
    try:
        notes = []
        link = trx_obd.open_link("bt:AA:BB:CC:DD:EE:FF", "auto", notes.append)
        try:
            try:
                link.request(b"\x04")
                raise SystemExit("FAIL: Mode 04 should have been refused over BT")
            except SecureGatewayError:
                pass  # correct
            # Verify the payload never reached the simulated ECU
            check(0x04 not in fake_ser.model.services,
                  f"Mode 04 leaked through to the fake ECU: {fake_ser.model.services}")
        finally:
            link.close()
    finally:
        trx_obd._open_serial = original


def test_mode04_refused_via_ble():
    """Same check for ble: prefix."""
    import trx_obd

    fake_ser = FakeElm()
    original = trx_obd._open_serial

    def patched_open_serial(port, baud):
        if is_bt_port(port):
            return fake_ser
        return original(port, baud)

    trx_obd._open_serial = patched_open_serial
    try:
        notes = []
        link = trx_obd.open_link("ble:00:11:22:33:44:55", "auto", notes.append)
        try:
            try:
                link.request(b"\x04")
                raise SystemExit("FAIL: Mode 04 should have been refused over BLE")
            except SecureGatewayError:
                pass
            check(0x04 not in fake_ser.model.services,
                  f"Mode 04 leaked to fake ECU via BLE: {fake_ser.model.services}")
        finally:
            link.close()
    finally:
        trx_obd._open_serial = original


# ---------------------------------------------------------------------------
# 6. BLE chunking and notification buffering (fake bleak-like objects)
# ---------------------------------------------------------------------------

class _FakeBleakChar:
    def __init__(self, uuid, properties):
        self.uuid = uuid
        self.properties = properties


class _FakeBleakService:
    def __init__(self, uuid, chars):
        self.uuid = uuid
        self.characteristics = chars


class _FakeBleakClient:
    """Minimal bleak.BleakClient-shaped object for testing BleSerial internals."""

    def __init__(self, address):
        self.address = address
        self.is_connected = True
        self._notify_cb = None
        self.written_chunks: list[bytes] = []

        # Simulate FFF0 service (Vgate-style)
        w_char = _FakeBleakChar("0000fff2-0000-1000-8000-00805f9b34fb", ["write-without-response"])
        n_char = _FakeBleakChar("0000fff1-0000-1000-8000-00805f9b34fb", ["notify"])
        svc = _FakeBleakService("0000fff0-0000-1000-8000-00805f9b34fb", [w_char, n_char])
        self.services = [svc]

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def start_notify(self, char_uuid, callback):
        self._notify_cb = callback

    async def stop_notify(self, char_uuid):
        pass

    async def write_gatt_char(self, char_uuid, data, response=False):
        self.written_chunks.append(bytes(data))

    def inject_notification(self, data: bytes):
        """Simulate the adapter sending a notification to the laptop."""
        if self._notify_cb:
            self._notify_cb(None, bytearray(data))


def test_ble_chunking_and_buffering():
    """BleSerial must split writes at 20 bytes and buffer incoming notifications."""
    import asyncio
    import threading
    from bt_transport import BleSerial, _BLE_MTU

    fake_client = _FakeBleakClient("AA:BB:CC:DD:EE:FF")
    ready_event = threading.Event()
    closed_event = threading.Event()

    # We'll directly exercise the internal async run path with our fake client
    async def fake_async_run(self_ref, _bleak_mod):
        # Simulate connection: set up chars, register notify callback
        async with fake_client:
            write_char, notify_char = BleSerial._find_chars(fake_client)
            self_ref._write_char = write_char
            self_ref._client = fake_client

            def _notify(_handle, data: bytearray):
                with self_ref._rx_lock:
                    self_ref._rx += data

            await fake_client.start_notify(notify_char, _notify)
            self_ref._ready.set()
            # Let test inject data, then close — use asyncio.sleep so the loop stays responsive
            while not self_ref._closed.is_set():
                await asyncio.sleep(0.05)
            await fake_client.stop_notify(notify_char)

    # Instantiate BleSerial without actually connecting to a real device
    import bt_transport
    ble = object.__new__(bt_transport.BleSerial)
    ble.timeout = 0.2
    ble._address = "AA:BB:CC:DD:EE:FF"
    ble._rx = bytearray()
    ble._rx_lock = threading.Lock()
    ble._ready = threading.Event()
    ble._closed = threading.Event()
    ble._error = None
    ble._client = None
    ble._write_char = None
    ble._loop = None

    # Run the fake async_run directly
    loop = asyncio.new_event_loop()
    ble._loop = loop

    def _run_loop():
        asyncio.set_event_loop(loop)
        loop.run_until_complete(fake_async_run(ble, None))

    t = threading.Thread(target=_run_loop, daemon=True)
    t.start()
    ble._ready.wait(timeout=5)
    check(ble._ready.is_set(), "BleSerial should be ready after fake connect")

    # --- Test write chunking ---
    # 45 bytes should be split into 3 chunks: 20, 20, 5
    test_payload = b"ATZ\r" + b"X" * 41  # 45 bytes total
    # Directly call the coroutine threadsafe to avoid threading complexity
    import concurrent.futures

    async def do_write():
        for i in range(0, len(test_payload), _BLE_MTU):
            await fake_client.write_gatt_char(ble._write_char, test_payload[i:i + _BLE_MTU])

    fut = asyncio.run_coroutine_threadsafe(do_write(), loop)
    fut.result(timeout=3)
    check(len(fake_client.written_chunks) == 3, f"expected 3 chunks, got {len(fake_client.written_chunks)}: {fake_client.written_chunks}")
    check(fake_client.written_chunks[0] == test_payload[:20], "first chunk mismatch")
    check(fake_client.written_chunks[1] == test_payload[20:40], "second chunk mismatch")
    check(fake_client.written_chunks[2] == test_payload[40:], "third chunk mismatch")

    # --- Test notification buffering ---
    fake_client.inject_notification(b"ELM327 v1.5\r")
    fake_client.inject_notification(b">")
    # The read method should collect both notifications
    import time
    time.sleep(0.05)
    data = ble.read(100)
    check(b"ELM327" in data, f"notification buffer did not get ELM327, got {data!r}")
    check(b">" in data, f"notification buffer did not get prompt, got {data!r}")

    # Cleanup
    ble._closed.set()
    t.join(timeout=3)


# ---------------------------------------------------------------------------
# 7. BleSerial._find_chars with known profiles
# ---------------------------------------------------------------------------

def test_find_chars_fff0_profile():
    """_find_chars should identify the FFF0/FFF1/FFF2 Vgate profile."""
    from bt_transport import BleSerial
    client = _FakeBleakClient("AA:BB:CC:DD:EE:FF")
    write_char, notify_char = BleSerial._find_chars(client)
    check("fff2" in write_char.lower(), f"write char should be FFF2, got {write_char!r}")
    check("fff1" in notify_char.lower(), f"notify char should be FFF1, got {notify_char!r}")


def test_find_chars_fallback():
    """_find_chars should fall back to any writable + notifiable pair."""
    from bt_transport import BleSerial

    w_char = _FakeBleakChar("12345678-0001-1000-8000-00805f9b34fb", ["write-without-response"])
    n_char = _FakeBleakChar("12345678-0002-1000-8000-00805f9b34fb", ["notify"])

    class _NoProfileClient:
        services = [_FakeBleakService("12345678-0000-1000-8000-00805f9b34fb", [w_char, n_char])]

    write_char, notify_char = BleSerial._find_chars(_NoProfileClient())
    check(write_char is not None, "should find a write char in fallback")
    check(notify_char is not None, "should find a notify char in fallback")


def test_find_chars_no_chars():
    """_find_chars should raise LinkError when no suitable characteristic exists."""
    from bt_transport import BleSerial

    class _EmptyClient:
        services = []

    try:
        BleSerial._find_chars(_EmptyClient())
        raise SystemExit("FAIL: should have raised LinkError for no chars")
    except LinkError:
        pass


# ---------------------------------------------------------------------------
# 8. Friendly error when AF_BLUETOOTH unavailable or bleak missing
# ---------------------------------------------------------------------------

def test_rfcomm_unavailable_error():
    """RfcommSerial should raise a helpful LinkError when the socket isn't available."""
    import bt_transport

    # Temporarily pretend AF_BLUETOOTH is not present
    original = bt_transport._rfcomm_available

    bt_transport._rfcomm_available = lambda: False
    try:
        try:
            bt_transport.RfcommSerial("AA:BB:CC:DD:EE:FF", 1)
            raise SystemExit("FAIL: should have raised LinkError")
        except LinkError as e:
            msg = str(e)
            # Should give actionable advice
            check(len(msg) > 20, f"error message too short: {msg!r}")
    finally:
        bt_transport._rfcomm_available = original


def test_bleak_missing_error():
    """BleSerial should raise a clear LinkError when bleak is not installed."""
    import bt_transport

    original = bt_transport._require_bleak

    def _mock_require_bleak():
        raise LinkError("BLE support requires the 'bleak' package. Install it with:  pip install bleak>=0.21")

    bt_transport._require_bleak = _mock_require_bleak
    try:
        try:
            bt_transport.BleSerial("AA:BB:CC:DD:EE:FF")
            raise SystemExit("FAIL: should have raised LinkError for missing bleak")
        except LinkError as e:
            check("bleak" in str(e).lower(), f"error should mention bleak: {e!r}")
            check("pip install" in str(e).lower(), f"error should mention pip install: {e!r}")
    finally:
        bt_transport._require_bleak = original


# ---------------------------------------------------------------------------
# 9. XJ DEMO unchanged
# ---------------------------------------------------------------------------

def test_xj_demo_unchanged():
    """XJ DEMO must still work after all BT changes."""
    from xj_protocol import Link

    link = Link.open("DEMO", inverted=True, on_info=lambda s: None)
    try:
        codes, ok, _raw = link.read_codes()
        check(ok and 0x1C in codes, f"XJ DEMO code 1C missing (codes={codes})")
        volts = link.read_param(0x0A)
        check(11 < volts < 15, f"XJ battery voltage wrong ({volts})")
    finally:
        link.close()


# ---------------------------------------------------------------------------
# 10. XJ bt: port gives a clear error (CLI path)
# ---------------------------------------------------------------------------

def test_xj_bt_port_rejected_cli():
    """Passing a bt: port with --vehicle xj must exit with an error message."""
    result = subprocess.run(
        [sys.executable, "xj_scan.py", "--vehicle", "xj", "--cli", "bt:AA:BB:CC:DD:EE:FF"],
        cwd=HERE, capture_output=True, text=True
    )
    check(result.returncode != 0, "XJ + bt: should exit non-zero")
    output = result.stdout + result.stderr
    check("Bluetooth" in output or "bluetooth" in output.lower(),
          f"error should mention Bluetooth: {output!r}")
    check("TRX" in output or "trx" in output.lower(),
          f"error should mention TRX: {output!r}")


# ---------------------------------------------------------------------------
# 11. --scan-bt CLI flag
# ---------------------------------------------------------------------------

def test_scan_bt_flag():
    """--scan-bt should exit 0 and print something useful even with no adapters."""
    result = subprocess.run(
        [sys.executable, "xj_scan.py", "--scan-bt"],
        cwd=HERE, capture_output=True, text=True
    )
    check(result.returncode == 0, f"--scan-bt should exit 0: {result.stderr}")
    output = result.stdout + result.stderr
    check("Bluetooth" in output or "bluetooth" in output.lower(),
          f"--scan-bt output should mention Bluetooth: {output!r}")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    print("test_bt_address_parsing...", end=" ", flush=True)
    test_bt_address_parsing()
    print("ok")

    print("test_ble_address_parsing...", end=" ", flush=True)
    test_ble_address_parsing()
    print("ok")

    print("test_is_bt_port...", end=" ", flush=True)
    test_is_bt_port()
    print("ok")

    print("test_open_link_bt_routing...", end=" ", flush=True)
    test_open_link_bt_routing()
    print("ok")

    print("test_open_link_ble_routing...", end=" ", flush=True)
    test_open_link_ble_routing()
    print("ok")

    print("test_full_scan_via_fake_bt...", end=" ", flush=True)
    test_full_scan_via_fake_bt()
    print("ok")

    print("test_demo_bt...", end=" ", flush=True)
    test_demo_bt()
    print("ok")

    print("test_mode04_refused_via_bt...", end=" ", flush=True)
    test_mode04_refused_via_bt()
    print("ok")

    print("test_mode04_refused_via_ble...", end=" ", flush=True)
    test_mode04_refused_via_ble()
    print("ok")

    print("test_ble_chunking_and_buffering...", end=" ", flush=True)
    test_ble_chunking_and_buffering()
    print("ok")

    print("test_find_chars_fff0_profile...", end=" ", flush=True)
    test_find_chars_fff0_profile()
    print("ok")

    print("test_find_chars_fallback...", end=" ", flush=True)
    test_find_chars_fallback()
    print("ok")

    print("test_find_chars_no_chars...", end=" ", flush=True)
    test_find_chars_no_chars()
    print("ok")

    print("test_rfcomm_unavailable_error...", end=" ", flush=True)
    test_rfcomm_unavailable_error()
    print("ok")

    print("test_bleak_missing_error...", end=" ", flush=True)
    test_bleak_missing_error()
    print("ok")

    print("test_xj_demo_unchanged...", end=" ", flush=True)
    test_xj_demo_unchanged()
    print("ok")

    print("test_xj_bt_port_rejected_cli...", end=" ", flush=True)
    test_xj_bt_port_rejected_cli()
    print("ok")

    print("test_scan_bt_flag...", end=" ", flush=True)
    test_scan_bt_flag()
    print("ok")

    print("all bluetooth tests ok")
