"""Bluetooth transports for the TRX OBD-II scanner.

Provides serial-like objects with the same interface trx_obd.py uses on pyserial:
  read(n), write(data), close(), reset_input_buffer(), in_waiting, timeout

Two transport classes:
  RfcommSerial  - classic Bluetooth SPP by MAC address (Linux, Windows 3.9+)
  BleSerial     - BLE adapters via the optional 'bleak' dependency

Address formats accepted by open_bt_transport():
  bt:AA:BB:CC:DD:EE:FF        RFCOMM channel 1
  bt:AA:BB:CC:DD:EE:FF/2      RFCOMM channel 2
  ble:AA:BB:CC:DD:EE:FF       BLE by address
  ble:iCar Pro                BLE by name substring
  DEMO-BT                     Fake ELM327 for testing (injected via open_bt_transport)

Scan helpers (best-effort, never raise):
  scan_classic()  -> list of (port_string, description)
  scan_ble()      -> list of (port_string, description), requires bleak
  list_adapters() -> serial ports + paired classic; BLE scan only when scan_ble=True
"""

import queue
import socket
import sys
import threading
import time

from xj_protocol import LinkError

# Well-known Nordic-UART / clone UART service UUIDs, most-specific first.
# (uuid, write_char_uuid, notify_char_uuid)
_BLE_UART_PROFILES = [
    # FFF0 / FFF1 notify / FFF2 write  (Vgate iCar Pro BLE, many clones)
    ("0000fff0-0000-1000-8000-00805f9b34fb",
     "0000fff2-0000-1000-8000-00805f9b34fb",
     "0000fff1-0000-1000-8000-00805f9b34fb"),
    # FFE0 / FFE1  (HM-10 based)
    ("0000ffe0-0000-1000-8000-00805f9b34fb",
     "0000ffe1-0000-1000-8000-00805f9b34fb",
     "0000ffe1-0000-1000-8000-00805f9b34fb"),
    # 18F0 / 2AF1 write / 2AF0 notify  (OBDLink CX)
    ("00018f00-0000-1000-8000-00805f9b34fb",
     "00002af1-0000-1000-8000-00805f9b34fb",
     "00002af0-0000-1000-8000-00805f9b34fb"),
    # Nordic UART Service
    ("6e400001-b5a3-f393-e0a9-e50e24dcca9e",
     "6e400002-b5a3-f393-e0a9-e50e24dcca9e",
     "6e400003-b5a3-f393-e0a9-e50e24dcca9e"),
    # ISSC transparent UART
    ("49535343-fe7d-4ae5-8fa9-9fafd205e455",
     "49535343-8841-43f4-a8d4-ecbe34729bb3",
     "49535343-1e4d-4bd9-ba61-23c647249616"),
]

_BLE_MTU = 20  # conservative default; real MTU negotiated by bleak but 20 always works


# ---------------------------------------------------------------------------
# RFCOMM (classic Bluetooth SPP)
# ---------------------------------------------------------------------------

def _rfcomm_available():
    """True when the platform socket module has AF_BLUETOOTH + BTPROTO_RFCOMM."""
    return (
        hasattr(socket, "AF_BLUETOOTH")
        and hasattr(socket, "BTPROTO_RFCOMM")
        and sys.platform != "darwin"  # macOS has the constants but raises at bind
    )


def _rfcomm_error_msg():
    if sys.platform == "darwin":
        return (
            "macOS Python does not support AF_BLUETOOTH RFCOMM sockets. "
            "Pair the adapter in System Settings → Bluetooth, then use "
            "/dev/cu.<adapter-name> as the port instead. "
            "BLE adapters work on macOS via bleak: use ble:<address>."
        )
    if sys.platform == "win32":
        return (
            "Windows: pair the adapter in Settings → Bluetooth & devices, "
            "then find the outgoing COM port in Device Manager → Ports. "
            "Pass that port (e.g. COM5) to --cli, or use bt:<MAC> with Python 3.9+."
        )
    return (
        "AF_BLUETOOTH is not available on this Python build. "
        "On Linux: either use 'sudo rfcomm bind 0 AA:BB:CC:DD:EE:FF 1' and pass "
        "/dev/rfcomm0, or install a Python build with Bluetooth socket support."
    )


class RfcommSerial:
    """Serial-like wrapper around a classic Bluetooth RFCOMM socket (SPP profile)."""

    def __init__(self, mac: str, channel: int = 1):
        if not _rfcomm_available():
            raise LinkError(_rfcomm_error_msg())
        self.timeout = 0.1
        self._mac = mac.upper()
        self._channel = channel
        try:
            self._sock = socket.socket(
                socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM  # type: ignore[attr-defined]
            )
        except OSError as e:
            raise LinkError(
                f"Could not create Bluetooth socket: {e}\n"
                "On Linux: make sure the Bluetooth kernel module is loaded "
                "(bluetoothd must be running). "
                "If AF_BLUETOOTH is unavailable in this Python build, "
                "use 'sudo rfcomm bind 0 AA:BB:CC:DD:EE:FF 1' and pass /dev/rfcomm0 instead."
            ) from e
        self._sock.settimeout(10)
        try:
            self._sock.connect((self._mac, self._channel))
        except OSError as e:
            self._sock.close()
            raise LinkError(
                f"Could not connect to Bluetooth adapter {self._mac} on channel {self._channel}: {e}\n"
                "Make sure the adapter is powered on and paired (bluetoothctl pair <MAC>)."
            ) from e
        self._sock.settimeout(self.timeout)
        self._buf = bytearray()

    # -- serial-like API -------------------------------------------------

    @property
    def in_waiting(self):
        return len(self._buf)

    def read(self, n: int) -> bytes:
        self._sock.settimeout(self.timeout)
        try:
            chunk = self._sock.recv(max(n, 64))
            if chunk:
                self._buf += chunk
        except (socket.timeout, BlockingIOError):
            pass
        except OSError as e:
            raise LinkError(f"Bluetooth read error: {e}") from e
        got = bytes(self._buf[:n])
        del self._buf[:n]
        return got

    def write(self, data: bytes) -> None:
        try:
            self._sock.sendall(data)
        except OSError as e:
            raise LinkError(f"Bluetooth write error: {e}") from e

    def close(self) -> None:
        try:
            self._sock.close()
        except OSError:
            pass

    def reset_input_buffer(self) -> None:
        self._buf.clear()
        self._sock.settimeout(0)
        try:
            while True:
                data = self._sock.recv(1024)
                if not data:
                    break
        except (socket.timeout, BlockingIOError, OSError):
            pass
        finally:
            self._sock.settimeout(self.timeout)


# ---------------------------------------------------------------------------
# BLE (Bluetooth Low Energy)
# ---------------------------------------------------------------------------

def _require_bleak():
    try:
        import bleak  # noqa: F401
        return bleak
    except ImportError:
        raise LinkError(
            "BLE support requires the 'bleak' package. "
            "Install it with:  pip install bleak>=0.21\n"
            "Or:  pip install -r pc/requirements-ble.txt"
        )


class BleSerial:
    """Serial-like BLE wrapper using bleak (optional dependency).

    Runs the bleak event loop on a background thread. The main thread calls
    read()/write() synchronously; notifications are buffered into a bytearray.
    """

    def __init__(self, address_or_name: str):
        bleak = _require_bleak()
        self.timeout = 0.1
        self._address = address_or_name
        self._rx = bytearray()
        self._rx_lock = threading.Lock()
        self._ready = threading.Event()
        self._closed = threading.Event()
        self._error: Exception | None = None
        self._client = None
        self._write_char = None
        self._loop = None
        self._thread = threading.Thread(target=self._run, daemon=True, name="ble-thread")
        self._thread.start()
        # Wait until connected and characteristic discovery is done (or failed)
        if not self._ready.wait(timeout=15):
            self._closed.set()
            raise LinkError(
                f"BLE adapter '{address_or_name}' did not connect within 15 seconds. "
                "Check the adapter is powered on and not connected to another device."
            )
        if self._error:
            raise LinkError(f"BLE connect failed: {self._error}") from self._error

    # -- internal async runner --------------------------------------------

    def _run(self):
        import asyncio
        import bleak

        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        try:
            loop.run_until_complete(self._async_run(bleak))
        finally:
            loop.close()

    async def _async_run(self, bleak):
        # Resolve name -> address if needed
        address = self._address
        if not _looks_like_mac(address):
            address = await self._scan_for_name(bleak, address)

        async with bleak.BleakClient(address) as client:
            self._client = client
            write_char, notify_char = self._find_chars(client)
            self._write_char = write_char

            def _notify(_handle, data: bytearray):
                with self._rx_lock:
                    self._rx += data

            await client.start_notify(notify_char, _notify)
            self._ready.set()
            # Keep the connection alive until close() is called
            while not self._closed.is_set():
                await asyncio.sleep(0.1)
                if not client.is_connected:
                    self._error = LinkError("BLE adapter disconnected unexpectedly.")
                    break
            await client.stop_notify(notify_char)

    @staticmethod
    async def _scan_for_name(bleak, name_fragment: str):
        devices = await bleak.BleakScanner.discover(timeout=8.0)
        fragment_lower = name_fragment.lower()
        for d in devices:
            if d.name and fragment_lower in d.name.lower():
                return d.address
        names = [d.name for d in devices if d.name]
        raise LinkError(
            f"No BLE device with '{name_fragment}' in its name found during 8-second scan. "
            f"Devices visible: {', '.join(names) or 'none'}. "
            "Make sure the adapter is in pairing/advertising mode."
        )

    @staticmethod
    def _find_chars(client):
        """Return (write_char_uuid, notify_char_uuid) from well-known UART profiles."""
        svcs = {str(s.uuid).lower(): s for s in client.services}
        chars_by_uuid: dict = {}
        for svc in client.services:
            for c in svc.characteristics:
                chars_by_uuid[str(c.uuid).lower()] = c

        for svc_uuid, write_uuid, notify_uuid in _BLE_UART_PROFILES:
            if svc_uuid in svcs or write_uuid in chars_by_uuid:
                w = chars_by_uuid.get(write_uuid)
                n = chars_by_uuid.get(notify_uuid)
                if w is not None and n is not None:
                    return str(w.uuid), str(n.uuid)

        # Fallback: find any writable + any notifiable characteristic
        writable = None
        notifiable = None
        for c_uuid, c in chars_by_uuid.items():
            props = [str(p).lower() for p in c.properties]
            if "write-without-response" in props or "write" in props:
                writable = c_uuid
            if "notify" in props:
                notifiable = c_uuid
        if writable and notifiable:
            return writable, notifiable
        raise LinkError(
            "No writable + notifiable characteristic pair found on this BLE adapter. "
            "It may not support OBD UART. Check the adapter model."
        )

    # -- serial-like API -------------------------------------------------

    @property
    def in_waiting(self):
        with self._rx_lock:
            return len(self._rx)

    def read(self, n: int) -> bytes:
        deadline = time.monotonic() + self.timeout
        while True:
            with self._rx_lock:
                if self._rx:
                    got = bytes(self._rx[:n])
                    del self._rx[:n]
                    return got
            if time.monotonic() >= deadline:
                return b""
            if self._error:
                raise LinkError(f"BLE error: {self._error}")
            time.sleep(0.005)

    def write(self, data: bytes) -> None:
        if self._error:
            raise LinkError(f"BLE error: {self._error}")
        if self._loop is None or self._write_char is None:
            raise LinkError("BLE not ready")
        # Chunk writes to MTU
        import asyncio
        for i in range(0, len(data), _BLE_MTU):
            chunk = data[i:i + _BLE_MTU]
            future = asyncio.run_coroutine_threadsafe(
                self._client.write_gatt_char(self._write_char, chunk, response=False),
                self._loop,
            )
            try:
                future.result(timeout=5)
            except Exception as e:
                raise LinkError(f"BLE write error: {e}") from e

    def close(self) -> None:
        self._closed.set()
        self._thread.join(timeout=3)

    def reset_input_buffer(self) -> None:
        with self._rx_lock:
            self._rx.clear()


# ---------------------------------------------------------------------------
# Address parsing
# ---------------------------------------------------------------------------

def _looks_like_mac(s: str) -> bool:
    """True if s looks like AA:BB:CC:DD:EE:FF (6 hex pairs, colon-separated)."""
    parts = s.split(":")
    if len(parts) != 6:
        return False
    return all(len(p) == 2 and all(c in "0123456789abcdefABCDEF" for c in p) for p in parts)


def parse_bt_address(port: str) -> tuple[str, int | None]:
    """Parse 'bt:MAC[/CHANNEL]'. Returns (mac, channel_or_None)."""
    after = port[3:]  # strip 'bt:'
    if "/" in after:
        mac, _, ch_str = after.rpartition("/")
        try:
            channel = int(ch_str)
        except ValueError:
            raise LinkError(f"Invalid Bluetooth channel in {port!r}: {ch_str!r}")
    else:
        mac, channel = after, None
    mac = mac.upper()
    if not _looks_like_mac(mac):
        raise LinkError(
            f"Invalid Bluetooth MAC address {mac!r} in {port!r}. "
            "Format: bt:AA:BB:CC:DD:EE:FF  or  bt:AA:BB:CC:DD:EE:FF/1"
        )
    return mac, channel


def parse_ble_address(port: str) -> str:
    """Parse 'ble:ADDR_OR_NAME'. Returns the address/name string."""
    after = port[4:]  # strip 'ble:'
    if not after:
        raise LinkError("ble: address is empty. Format: ble:AA:BB:CC:DD:EE:FF  or  ble:DeviceName")
    return after


def open_bt_transport(port: str):
    """Return a serial-like object for a bt: or ble: port string.

    bt:AA:BB:CC:DD:EE:FF[/CHANNEL]  -> RfcommSerial
    ble:ADDR_OR_NAME                -> BleSerial

    Raises LinkError with a helpful message on any failure.
    """
    low = port.lower()
    if low.startswith("bt:"):
        mac, channel = parse_bt_address(port)
        ch = channel if channel is not None else 1
        return RfcommSerial(mac, ch)
    if low.startswith("ble:"):
        addr = parse_ble_address(port)
        return BleSerial(addr)
    raise LinkError(f"Not a Bluetooth address: {port!r}")


def is_bt_port(port: str) -> bool:
    """True when this port string should be handled by bt_transport."""
    low = (port or "").lower()
    return low.startswith("bt:") or low.startswith("ble:")


# ---------------------------------------------------------------------------
# Scan helpers
# ---------------------------------------------------------------------------

def scan_classic() -> list[tuple[str, str]]:
    """Return paired/visible classic BT devices as [(port_string, description)].

    Best-effort: never raises, returns [] on failure or unavailability.
    Tries bluetoothctl on Linux; falls back to pyserial rfcomm/cu.* ports.
    """
    results: list[tuple[str, str]] = []
    # Walk serial ports for rfcomm* and /dev/cu.* (macOS paired BT)
    try:
        from serial.tools import list_ports
        for p in list_ports.comports():
            dev = p.device or ""
            desc = p.description or dev
            if "rfcomm" in dev or ("cu." in dev and "Bluetooth" in desc):
                results.append((dev, desc))
    except Exception:
        pass

    # Linux: use bluetoothctl to list paired devices
    if sys.platform.startswith("linux"):
        try:
            import subprocess
            out = subprocess.run(
                ["bluetoothctl", "devices", "Paired"],
                capture_output=True, text=True, timeout=5
            )
            if out.returncode != 0:
                # older bluetoothctl: 'devices Paired' may not work, try 'devices'
                out = subprocess.run(
                    ["bluetoothctl", "devices"],
                    capture_output=True, text=True, timeout=5
                )
            for line in out.stdout.splitlines():
                # Format: "Device AA:BB:CC:DD:EE:FF Name"
                parts = line.strip().split(" ", 2)
                if len(parts) >= 3 and parts[0] == "Device":
                    mac = parts[1]
                    name = parts[2]
                    if _looks_like_mac(mac):
                        port_str = f"bt:{mac}"
                        # Avoid duplicates from rfcomm listing
                        if not any(ps == port_str for ps, _ in results):
                            results.append((port_str, f"{name} (Bluetooth)"))
        except Exception:
            pass
    return results


def scan_ble(timeout: float = 8.0) -> list[tuple[str, str]]:
    """Return visible BLE devices as [(port_string, description)].

    Requires bleak. Returns [] if bleak is not installed (no error).
    Takes ~timeout seconds to complete.
    """
    try:
        import asyncio
        import bleak

        async def _scan():
            devices = await bleak.BleakScanner.discover(timeout=timeout)
            out = []
            for d in devices:
                name = d.name or "unknown"
                out.append((f"ble:{d.address}", f"{name} (BLE)"))
            return out

        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                # In a GUI thread: can't block; caller should run in a thread
                import concurrent.futures
                with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
                    fut = ex.submit(asyncio.run, _scan())
                    return fut.result(timeout=timeout + 2)
            return loop.run_until_complete(_scan())
        except Exception:
            return asyncio.run(_scan())
    except Exception:
        return []


def list_adapters(scan_ble_too: bool = False) -> list[tuple[str, str]]:
    """Return (port_string, description) for all likely OBD serial/BT ports.

    BLE scan is SKIPPED unless scan_ble_too=True (it takes ~8 seconds).
    Classic paired BT devices on Linux are always included via bluetoothctl.
    """
    results: list[tuple[str, str]] = []
    # Regular serial ports (USB, rfcomm, /dev/cu.*)
    try:
        from serial.tools import list_ports
        for p in list_ports.comports():
            dev = p.device or ""
            desc = p.description or dev
            results.append((dev, desc))
    except Exception:
        pass
    # Paired classic BT (adds bt:MAC entries on Linux)
    for port_str, desc in scan_classic():
        if not any(ps == port_str for ps, _ in results):
            results.append((port_str, desc))
    if scan_ble_too:
        for port_str, desc in scan_ble():
            if not any(ps == port_str for ps, _ in results):
                results.append((port_str, desc))
    return results
