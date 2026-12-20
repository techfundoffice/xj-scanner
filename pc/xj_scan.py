"""XJ Scan: live engine data from a 1991-1995 Jeep, a 2023 Ram 1500 TRX, or a 2012 Toyota FJ Cruiser.

    python3 xj_scan.py                         window for the 2012 FJ Cruiser (the default vehicle)
    python3 xj_scan.py --cli DEMO              text mode against the simulated FJ Cruiser
    python3 xj_scan.py --vehicle xj --cli DEMO text mode against the simulated Jeep
    python3 xj_scan.py --vehicle trx --cli DEMO
                                               text mode against a simulated 6.2L TRX
    python3 xj_scan.py --vehicle trx           window for the TRX (DEMO, an ELM327, or the CAN bridge)
    python3 xj_scan.py --vehicle fj --cli DEMO
                                               text mode against a simulated 2012 FJ Cruiser
    python3 xj_scan.py --vehicle fj            window for the FJ Cruiser (DEMO, ELM327, or CAN bridge)
"""

from __future__ import annotations

import argparse
import csv
import datetime
import os
import queue
import sys
import threading
import time

from fj_obd import (
    FJ_ALL_BY_ID, FJ_BY_PID as FJ_PARAMS_BY_PID, FJ_ENHANCED_PARAMS, FJ_PARAMS, JEEP_ONLY_MSG,
    open_link as open_fj,
)
from trx_obd import SGW_LONG, SGW_SHORT, TRX_BY_PID, TRX_PARAMS, open_link as open_trx
from xj_appdata import __version__, log_dir
from xj_protocol import ACTUATOR_TESTS, PARAMS, PARAMS_BY_PID, Link, LinkError, describe_code, hexs
from pro_obd import (
    LiveStats,
    SessionPlayer,
    SessionRecorder,
    presets_for_vehicle,
    read_freeze_frame,
    read_im_readiness,
    read_mode06,
    run_health_check,
)
from pro_report import export_health_report
from reference_data import (
    NO_REFERENCE_MSG, format_dtc_detail, format_reference_text, list_sections,
    load_vehicle_reference, lookup_dtc,
)
from fj_plus_ui import FjPlusTabs
import manuals

# The vehicle used when --vehicle is not given (CLI and window).
DEFAULT_VEHICLE = "fj"

# Resolved at first use so tests can override via XJ_LOG_DIR before importing.
_LOG_DIR_CACHE: str | None = None


def _log_dir() -> str:
    global _LOG_DIR_CACHE
    if _LOG_DIR_CACHE is None:
        _LOG_DIR_CACHE = str(log_dir())
    return _LOG_DIR_CACHE


class CsvLog:
    def __init__(self, pids, by_pid=None, prefix="xj"):
        self.by_pid = PARAMS_BY_PID if by_pid is None else by_pid
        log_directory = _log_dir()
        os.makedirs(log_directory, exist_ok=True)
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        self.path = os.path.join(log_directory, f"{prefix}_{stamp}.csv")
        self.pids = list(pids)
        self.file = open(self.path, "w", newline="", encoding="utf-8")
        self.writer = csv.writer(self.file)
        self.writer.writerow(["time", "elapsed_s"] + [self.by_pid[p].label for p in self.pids])
        self.t0 = time.monotonic()

    def write(self, values):
        now = datetime.datetime.now().isoformat(timespec="milliseconds")
        row = [now, f"{time.monotonic() - self.t0:.2f}"] + [values.get(p, "") for p in self.pids]
        self.writer.writerow(row)
        self.file.flush()

    def close(self):
        self.file.close()


def connect(port, inverted, byte_order, info):
    """Open the bridge and settle the byte order. Returns a ready Link."""
    link = Link.open(port, inverted=inverted, on_info=info)
    if byte_order == "auto":
        swap, volts = link.detect_byte_order()
        if swap is None:
            info("Could not read battery voltage in either byte order. Check wiring (see README: troubleshooting).")
        else:
            info(f"PCM is talking. Battery {volts:.2f} V, byte order: {'nibble-swapped' if swap else 'normal'}")
    else:
        link.nibble_swap = byte_order == "swap"
    return link


# --- text mode ----------------------------------------------------------------

# --all: everything this 1994 PCM answers. Fast-changing readings every row; the slow ones take
# turns, SLOW_PER_ROW per row, so each still refreshes every few seconds without slowing O2/rpm.
ALL_FAST = [0x11, 0x02, 0x0B, 0x07, 0x10, 0x15, 0x41]
ALL_SLOW = [0x05, 0x1B, 0x0A, 0x0E, 0x0C, 0x42, 0x45, 0x47, 0x46, 0x20, 0x1D, 0x24, 0x08, 0x0F,
            0x06, 0x1C, 0x40, 0x2D, 0x13, 0x27, 0x0D, 0x22, 0x23, 0x1E, 0x1F]
SLOW_PER_ROW = 2


def run_cli(port, inverted, byte_order, codes_only, pids=None, seconds=None, slow_pids=None, idle_rpm=None,
            slow_per_row=SLOW_PER_ROW):
    link = connect(port, inverted, byte_order, print)
    try:
        try:
            codes, ok, raw = link.read_codes()
            print(f"Fault codes: {hexs(raw)}  checksum {'OK' if ok else 'BAD'}")
            for c in codes:
                print(f"  {c:02X}  {describe_code(c)}")
            if not codes:
                print("  none stored")
        except LinkError as e:
            print(f"Fault codes: could not read ({e})")
        if codes_only:
            return
        pids = pids or [p.pid for p in PARAMS if p.default_on]
        slow_pids = slow_pids or []
        log = CsvLog(pids + slow_pids)
        print(f"Logging to {log.path}  (Ctrl+C to stop)", flush=True)
        stop_at = time.monotonic() + seconds if seconds else None
        turn = 0
        try:
            while stop_at is None or time.monotonic() < stop_at:
                if idle_rpm:
                    # ChryslerScanner's "set idle speed": 19 <rpm/8>, resent every ~0.5 s; the PCM
                    # goes back to its own idle when the messages stop.
                    link.raw_send(bytes([0x19, min(255, idle_rpm // 8)]))
                batch = list(pids)
                if slow_pids:
                    batch += [slow_pids[(turn + i) % len(slow_pids)] for i in range(min(slow_per_row, len(slow_pids)))]
                    turn += slow_per_row
                values = {}
                for pid in batch:
                    try:
                        values[pid] = link.read_param(pid)
                    except LinkError as e:
                        values[pid] = ""
                        print(f"  {PARAMS_BY_PID[pid].name}: {e}")
                log.write(values)
                print(" | ".join(f"{PARAMS_BY_PID[p].name}: {values[p]}{PARAMS_BY_PID[p].unit}" for p in batch), flush=True)
        except KeyboardInterrupt:
            pass
        finally:
            log.close()
            print(f"Saved {log.path}")
    finally:
        link.close()


def run_actuator(port, inverted, test_id, seconds, force):
    """Run one PCM actuator test for `seconds`, engine off unless forced, then stop it."""
    link = connect(port, inverted, "auto", print)
    try:
        rpm = link.read_param(0x11)
        if rpm > 0 and not force:
            sys.exit(f"Engine is running ({rpm} rpm). Actuator tests are for key on, engine off. "
                     "Use --force only if you know this test is safe with the engine running.")
        name = ACTUATOR_TESTS.get(test_id, "unknown test")
        print(f"Starting actuator test {test_id:02X} ({name}) for {seconds:.0f} s")
        print(f"  PCM replied: {hexs(link.actuator_start(test_id)) or 'nothing'}", flush=True)
        stop_at = time.monotonic() + seconds
        try:
            while time.monotonic() < stop_at:
                extra = link._collect(0.2, 0.05)
                if extra:
                    print(f"  PCM: {hexs(extra)}", flush=True)
        except KeyboardInterrupt:
            pass
        finally:
            print(f"Stopping: PCM replied {hexs(link.actuator_stop()) or 'nothing'}")
    finally:
        link.close()


# --- window -------------------------------------------------------------------

class Worker(threading.Thread):
    """Owns the serial link; the window talks to it through two queues."""

    def __init__(self, events):
        super().__init__(daemon=True)
        self.commands = queue.Queue()
        self.events = events
        self.link = None
        self.live = False
        self.pids = []
        self.log = None
        self.show_raw = False
        self.vehicle = "xj"
        self.by_pid = PARAMS_BY_PID
        # Shift Log (FJ, read-only): polls its own small PID set while active.
        self.shift_active = False
        self.shift_sampler = None
        self.shift_detector = None

    def info(self, text):
        self.events.put(("info", text))

    def raw(self, text):
        if self.show_raw:
            self.events.put(("raw", text))

    def run(self):
        while True:
            try:
                cmd, arg = self.commands.get(timeout=0.01 if (self.live or self.shift_active) else 0.2)
                self.handle(cmd, arg)
            except queue.Empty:
                pass
            except LinkError as e:
                self.info(f"ERROR: {e}")
            except Exception as e:  # keep the worker alive whatever happens
                self.info(f"ERROR: {type(e).__name__}: {e}")
            if self.shift_active and self.link:
                self.shift_poll()
            elif self.shift_active and not self.link:
                self.stop_shift_log()
            if self.live and self.link:
                self.poll_once()

    def handle(self, cmd, arg):
        if cmd == "connect":
            self.disconnect()
            self.vehicle = arg.get("vehicle", "xj")
            if self.vehicle == "trx":
                self.by_pid = TRX_BY_PID
                self.link = open_trx(arg["port"], arg.get("adapter", "auto"), self.info, arg.get("can_clock", 8))
            elif self.vehicle == "fj":
                self.by_pid = FJ_ALL_BY_ID
                self.link = open_fj(arg["port"], arg.get("adapter", "auto"), self.info, arg.get("can_clock", 8))
            else:
                self.by_pid = PARAMS_BY_PID
                self.link = connect(arg["port"], arg["inverted"], arg["byte_order"], self.info)
            self.link.on_raw = self.raw
            self.events.put(("connected", True))
        elif cmd == "vehicle":
            self.vehicle = arg
            self.by_pid = TRX_BY_PID if arg == "trx" else PARAMS_BY_PID
            if arg == "fj":
                self.by_pid = FJ_ALL_BY_ID
        elif cmd == "disconnect":
            self.disconnect()
        elif cmd == "pids":
            self.pids = list(arg)
        elif cmd == "live":
            self.live = bool(arg) and self.link is not None
            self.events.put(("live", self.live))
        elif cmd == "log":
            if arg and self.log is None:
                os.makedirs(_log_dir(), exist_ok=True)
                self.log = SessionRecorder(self.vehicle if self.vehicle in ("trx", "fj") else "xj", self.pids, self.by_pid, out_dir=_log_dir())
                self.info(f"Recording session to {self.log.jsonl_path} and {self.log.csv_path}")
            elif not arg and self.log is not None:
                self.log.close()
                self.info(f"Saved session ({self.log.frame_count} frames): {self.log.jsonl_path}")
                self.log = None
            self.events.put(("logging", self.log is not None))
        elif cmd == "shift_log":
            if arg:
                if self.link is None:
                    self.info("Connect first.")
                elif self.vehicle != "fj":
                    self.info("The Shift Log is for the 2012 Toyota FJ Cruiser.")
                else:
                    import shift_log
                    self.shift_sampler = shift_log.ShiftSampler(self.link)
                    self.shift_detector = shift_log.ShiftDetector()
                    self.shift_active = True
                    self.shift_count = 0
                    self.shift_t = time.monotonic()
                    self.info("Shift Log started (read-only): polling rpm, speed, throttle, pedal, load, "
                              "gear/lock-up (21 85) and ATF temp (21 82).")
                    self.events.put(("shift_state", (True, self.shift_sampler.gear_source)))
            else:
                self.stop_shift_log()
        elif cmd == "show_raw":
            self.show_raw = bool(arg)
        elif self.link is None:
            self.info("Connect first.")
        elif cmd == "codes":
            if self.vehicle == "fj":
                read_codes = []
                read_entries = []
                section = ""
                for line in self.link.code_lines():
                    self.info(line)
                    head = line.strip().lower()
                    for key in ("stored", "pending", "permanent"):
                        if head.startswith(key):
                            section = key
                    parts = line.strip().split()
                    if parts and len(parts[0]) == 5 and parts[0][0] in "PBCU" and parts[0][1:].isalnum():
                        code = parts[0].upper()
                        read_entries.append({"code": code, "status": section})
                        if code not in read_codes:
                            read_codes.append(code)
                        detail = format_dtc_detail(code, "fj", indent="    ")
                        if detail:
                            self.info(detail)
                self.events.put(("dtc_read", read_codes))
                self.events.put(("dtc_read_detail", read_entries))
            elif self.vehicle == "trx":
                for line in self.link.code_lines():
                    self.info(line)
            else:
                codes, ok, raw = self.link.read_codes()
                self.info(f"Fault code response: {hexs(raw)} (checksum {'OK' if ok else 'BAD'})")
                if not codes:
                    self.info("No stored fault codes.")
                for c in codes:
                    self.info(f"  CODE {c:02X}: {describe_code(c)}")
        elif cmd == "erase":
            if self.vehicle == "trx":
                self.info(SGW_LONG)
            elif self.vehicle == "fj":
                # No Secure Gateway on a 2012 Toyota; the window asked for confirmation first.
                self.link.clear_codes()
                self.info("Erase sent (Mode 04). Reading codes again:")
                for line in self.link.code_lines():
                    self.info(line)
            else:
                self.info(f"Erase response: {hexs(self.link.erase_codes()) or 'nothing'}")
        elif cmd == "rawsend":
            if self.vehicle in ("trx", "fj"):
                self.info(self.link.raw_request(arg))
            else:
                self.info(f"Sent {hexs(arg)}  ->  received {hexs(self.link.raw_send(arg)) or 'nothing'}")
        elif cmd == "ai_context":
            if self.link is None:
                self.events.put(("ai_context", None))
            else:
                ctx = {}
                try:
                    from pro_obd import read_all_dtcs
                    dtcs = read_all_dtcs(self.link, self.vehicle)
                    for key in ("stored", "pending", "permanent"):
                        ctx[key] = [f"{d['code']} {d.get('description', '')}".strip() for d in dtcs.get(key, [])]
                except Exception:
                    pass
                try:
                    import ai_assistant
                    ctx["freeze_frame"] = ai_assistant.describe_freeze_frame(read_freeze_frame(self.link, self.vehicle))
                except Exception:
                    pass
                self.events.put(("ai_context", ctx))
        elif cmd == "health_check":
            self.info("Running Auto Health Check (Mode 09, DTCs, Readiness, Freeze Frame, Mode 06)...")
            rep = run_health_check(self.link, self.vehicle, live_stats=arg)
            self.events.put(("health_check", rep))
        elif cmd == "plus_status":
            from pro_obd import read_all_dtcs
            dtcs = read_all_dtcs(self.link, self.vehicle)
            rd = read_im_readiness(self.link, self.vehicle)
            self.events.put(("plus_status", {"dtcs": dtcs, "readiness": rd}))
        elif cmd == "readiness":
            rd = read_im_readiness(self.link, self.vehicle)
            self.events.put(("readiness", rd))
            self.info("I/M Readiness updated.")
        elif cmd == "freeze_frame":
            ff = read_freeze_frame(self.link, self.vehicle)
            self.events.put(("freeze_frame", ff))
            self.info("Freeze Frame updated.")
        elif cmd == "mode06":
            m6 = read_mode06(self.link, self.vehicle)
            self.events.put(("mode06", m6))
            self.info(f"Mode 06 updated ({len(m6.get('tests', []))} tests).")

    def stop_shift_log(self):
        if not self.shift_active:
            return
        self.shift_active = False
        if self.shift_detector is not None:
            tail = self.shift_detector.flush()
            if tail:
                self.events.put(("shift_events", tail))
        source = self.shift_sampler.gear_source if self.shift_sampler else None
        self.events.put(("shift_state", (False, source)))
        self.info("Shift Log stopped.")

    def shift_poll(self):
        s = self.shift_sampler.sample()
        self.shift_count += 1
        el = time.monotonic() - self.shift_t
        s["rate"] = self.shift_count / el if el > 0 else 0.0
        self.events.put(("shift_sample", s))
        evs = self.shift_detector.feed(s)
        if evs:
            self.events.put(("shift_events", evs))

    def disconnect(self):
        self.stop_shift_log()
        self.live = False
        if self.log:
            self.handle("log", False)
        if self.link:
            self.link.close()
            self.link = None
            self.info("Disconnected.")
        self.events.put(("connected", False))
        self.events.put(("live", False))

    def poll_once(self):
        start = time.monotonic()
        values, errors = {}, []
        for pid in list(self.pids):
            if not self.commands.empty():
                return  # let a button press through; the next loop resumes polling
            try:
                if self.vehicle == "fj":
                    values[pid] = self.link.read_any(pid)   # int Mode 01 PID or enhanced string id
                else:
                    values[pid] = self.link.read_param(pid)
            except LinkError as e:
                name = self.by_pid[pid].name if pid in self.by_pid else (f"{pid:02X}" if isinstance(pid, int) else str(pid))
                errors.append(f"{name}: {e}")
        if values and self.log:
            self.log.write(values)
        rate = 1.0 / max(1e-3, time.monotonic() - start)
        self.events.put(("values", (values, rate, errors)))


def run_gui(initial_vehicle=DEFAULT_VEHICLE, initial_tab="live"):
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk
    from pro_ui import ProTabsController, pick_mono_font

    try:
        from serial.tools import list_ports
    except ImportError:
        list_ports = None

    root = tk.Tk()
    root.title("XJ Scan - 1991-95 Jeep engine data")
    root.geometry("1120x780")
    events = queue.Queue()
    worker = Worker(events)
    worker.start()

    style = ttk.Style()
    style.configure("Big.Treeview", font=("Segoe UI", 14), rowheight=30)
    style.configure("Big.Treeview.Heading", font=("Segoe UI", 11, "bold"))

    veh_labels = {"xj": "1994 Cherokee XJ", "trx": "2023 Ram 1500 TRX", "fj": "2012 Toyota FJ Cruiser"}
    label_to_vehicle = {label: key for key, label in veh_labels.items()}
    adapter_ids = {
        "auto": ("auto", 8),
        "ELM327 / STN": ("elm", 8),
        "Nano + CAN (8 MHz)": ("can", 8),
        "Nano + CAN (16 MHz)": ("can", 16),
    }

    veh = ttk.Frame(root, padding=(6, 6, 6, 0))
    veh.pack(fill="x")
    ttk.Label(veh, text="Vehicle").pack(side="left")
    vehicle_var = tk.StringVar(value=veh_labels.get(initial_vehicle, veh_labels["xj"]))
    ttk.Combobox(veh, textvariable=vehicle_var, width=24, state="readonly",
                 values=list(veh_labels.values())).pack(side="left", padx=4)
    adapter_label = ttk.Label(veh, text="Adapter")
    adapter_var = tk.StringVar(value="auto")
    adapter_box = ttk.Combobox(veh, textvariable=adapter_var, width=22, state="readonly",
                               values=list(adapter_ids))

    def current_vehicle():
        return label_to_vehicle.get(vehicle_var.get(), "xj")

    # top bar
    top = ttk.Frame(root, padding=6)
    top.pack(fill="x")
    ttk.Label(top, text="Port").pack(side="left")
    port_var = tk.StringVar()
    port_box = ttk.Combobox(top, textvariable=port_var, width=28, state="readonly")
    port_box.pack(side="left", padx=4)

    def refresh_ports():
        found = list(list_ports.comports()) if list_ports else []
        ports = [f"{p.device} - {p.description}" for p in found]
        demo = {"trx": "DEMO - simulated TRX", "fj": "DEMO - simulated FJ Cruiser"}.get(
            current_vehicle(), "DEMO - simulated Jeep")
        choices = ports + [demo]
        port_box["values"] = choices
        if port_var.get() in choices:
            return
        # Same idea as --cli auto: a built-in serial port (ttyS0, COM1) is not the adapter.
        names = ("usbserial", "wchusbserial", "usbmodem", "ttyUSB", "ttyACM", "rfcomm")
        for p, label in zip(found, ports):
            if p.vid == 0x1A86 or any(n in (p.device or "") for n in names):
                port_var.set(label)
                return
        port_var.set(demo)

    ttk.Button(top, text="Refresh", command=refresh_ports).pack(side="left")

    sci_frame = ttk.Frame(top)
    sci_frame.pack(side="left")
    ttk.Label(sci_frame, text="  Logic").pack(side="left")
    logic_var = tk.StringVar(value="OBD1 inverted (1991-95)")
    ttk.Combobox(sci_frame, textvariable=logic_var, width=22, state="readonly",
                 values=["OBD1 inverted (1991-95)", "Normal"]).pack(side="left", padx=4)
    ttk.Label(sci_frame, text="Byte order").pack(side="left")
    order_var = tk.StringVar(value="auto")
    ttk.Combobox(sci_frame, textvariable=order_var, width=7, state="readonly",
                 values=["auto", "normal", "swap"]).pack(side="left", padx=4)

    connect_btn = ttk.Button(top, text="Connect")
    connect_btn.pack(side="left", padx=8)

    # main notebook: Live Data + pro tabs + Mechanic Reference tab (follows selected vehicle)
    nb = ttk.Notebook(root)
    nb.pack(fill="both", expand=True, padx=6, pady=(4, 4))

    # Live Data tab: parameter picks on the left, live values on the right.
    # The list is taller than the default window, so it scrolls. Otherwise it
    # pushes the console (fault codes, connection messages) out of sight.
    mid = ttk.Frame(nb, padding=6)
    nb.add(mid, text="Live Data")

    # Reference tab: per-vehicle mechanic reference (2012 FJ Cruiser only; others show empty notice)
    ref_tab = ttk.Frame(nb, padding=6)
    picks_wrap = ttk.Frame(mid)
    picks_wrap.pack(side="left", fill="y")
    preset_row = ttk.Frame(picks_wrap)
    preset_row.pack(fill="x", pady=(0, 4))
    ttk.Label(preset_row, text="Preset").pack(side="left")
    preset_var = tk.StringVar(value="Default")
    preset_box = ttk.Combobox(preset_row, textvariable=preset_var, width=18, state="readonly")
    preset_box.pack(side="left", padx=4)
    picks_canvas = tk.Canvas(picks_wrap, width=300, highlightthickness=0,
                             background=style.lookup("TFrame", "background"))
    picks_scroll = ttk.Scrollbar(picks_wrap, orient="vertical", command=picks_canvas.yview)
    picks_canvas.configure(yscrollcommand=picks_scroll.set)
    picks_scroll.pack(side="right", fill="y")
    picks_canvas.pack(side="left", fill="y", expand=True)
    picks = ttk.LabelFrame(picks_canvas, text="Parameters", padding=6)
    picks_window = picks_canvas.create_window((0, 0), window=picks, anchor="nw")

    def _fit_picks(_event=None):
        picks_canvas.configure(scrollregion=picks_canvas.bbox("all"))
        picks_canvas.itemconfigure(picks_window, width=picks_canvas.winfo_width())

    picks.bind("<Configure>", _fit_picks)

    def _over_picks(event):
        w = root.winfo_containing(event.x_root, event.y_root)
        while w is not None:
            if w == picks_wrap:
                return True
            w = w.master
        return False

    def _wheel(event):
        if not _over_picks(event):
            return
        if getattr(event, "num", None) == 4:
            picks_canvas.yview_scroll(-3, "units")
        elif getattr(event, "num", None) == 5:
            picks_canvas.yview_scroll(3, "units")
        else:
            picks_canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")
        return "break"

    root.bind_all("<Button-4>", _wheel)
    root.bind_all("<Button-5>", _wheel)
    root.bind_all("<MouseWheel>", _wheel)

    pick_vars = {}

    def param_list():
        if current_vehicle() == "fj":
            return FJ_PARAMS + list(FJ_ENHANCED_PARAMS.values())
        return TRX_PARAMS if current_vehicle() == "trx" else PARAMS

    def rebuild_picks():
        for child in picks.winfo_children():
            child.destroy()
        pick_vars.clear()
        for p in param_list():
            v = tk.BooleanVar(value=p.default_on)
            pick_vars[p.pid] = v
            ttk.Checkbutton(picks, text=p.label, variable=v, command=lambda: send_pids()).pack(anchor="w")
        send_pids()

    right = ttk.Frame(mid)
    right.pack(side="left", fill="both", expand=True, padx=(8, 0))
    table = ttk.Treeview(right, columns=("value", "min", "max", "avg", "unit"), style="Big.Treeview")
    table.heading("#0", text="Parameter")
    table.heading("value", text="Value")
    table.heading("min", text="Min")
    table.heading("max", text="Max")
    table.heading("avg", text="Avg")
    table.heading("unit", text="Unit")
    table.column("#0", width=280)
    table.column("value", width=105, anchor="e")
    table.column("min", width=85, anchor="e")
    table.column("max", width=85, anchor="e")
    table.column("avg", width=85, anchor="e")
    table.column("unit", width=65)
    table.pack(fill="both", expand=True)
    rate_var = tk.StringVar(value="Not connected")
    ttk.Label(right, textvariable=rate_var).pack(anchor="w")

    buttons = ttk.Frame(right)
    buttons.pack(fill="x", pady=4)
    live_btn = ttk.Button(buttons, text="Start live data", state="disabled")
    live_btn.pack(side="left")
    pause_btn = ttk.Button(buttons, text="Pause", state="disabled")
    pause_btn.pack(side="left", padx=4)
    reset_stats_btn = ttk.Button(buttons, text="Reset Min/Max")
    reset_stats_btn.pack(side="left", padx=2)
    log_btn = ttk.Button(buttons, text="Record session", state="disabled")
    log_btn.pack(side="left", padx=4)
    load_log_btn = ttk.Button(buttons, text="Play log...")
    load_log_btn.pack(side="left", padx=2)
    codes_btn = ttk.Button(buttons, text="Read fault codes", state="disabled",
                           command=lambda: worker.commands.put(("codes", None)))
    codes_btn.pack(side="left", padx=4)

    def erase():
        if current_vehicle() == "trx":
            messagebox.showinfo("Secure Gateway", SGW_LONG)
            return
        if messagebox.askyesno("Erase fault codes", "Erase the stored fault codes in the engine computer?"):
            worker.commands.put(("erase", None))

    erase_btn = ttk.Button(buttons, text="Erase fault codes", state="disabled", command=erase)
    erase_btn.pack(side="left", padx=4)

    raw_row = ttk.Frame(right)
    raw_row.pack(fill="x")
    ttk.Label(raw_row, text="Raw bytes (hex)").pack(side="left")
    raw_var = tk.StringVar(value="14 0A")
    ttk.Entry(raw_row, textvariable=raw_var, width=20).pack(side="left", padx=4)

    def raw_send():
        try:
            data = bytes.fromhex(raw_var.get())
        except ValueError:
            messagebox.showerror("Raw bytes", "Enter hex bytes like: 14 0A")
            return
        worker.commands.put(("rawsend", data))

    raw_btn = ttk.Button(raw_row, text="Send", state="disabled", command=raw_send)
    raw_btn.pack(side="left")
    show_raw_var = tk.BooleanVar(value=False)
    ttk.Checkbutton(raw_row, text="Show all traffic in the console", variable=show_raw_var,
                    command=lambda: worker.commands.put(("show_raw", show_raw_var.get()))).pack(side="left", padx=8)

    # playback bar (shown when a recorded .jsonl log is loaded)
    pb_bar = ttk.Frame(right)
    pb_prev_btn = ttk.Button(pb_bar, text="< Prev", width=7)
    pb_prev_btn.pack(side="left")
    pb_play_btn = ttk.Button(pb_bar, text="Play", width=7)
    pb_play_btn.pack(side="left", padx=2)
    pb_next_btn = ttk.Button(pb_bar, text="Next >", width=7)
    pb_next_btn.pack(side="left", padx=2)
    pb_scale = ttk.Scale(pb_bar, from_=0, to=0, orient="horizontal")
    pb_scale.pack(side="left", fill="x", expand=True, padx=6)
    pb_lbl_var = tk.StringVar(value="")
    ttk.Label(pb_bar, textvariable=pb_lbl_var, width=22).pack(side="left")
    pb_exit_btn = ttk.Button(pb_bar, text="Close Log")
    pb_exit_btn.pack(side="left", padx=2)

    # console (pick an installed monospace font so Linux never falls back to wide-spaced font)
    console = tk.Text(root, height=8, font=pick_mono_font())

    # --- Reference tab UI -----------------------------------------------------
    import webbrowser

    ref_header = ttk.Frame(ref_tab)
    ref_header.pack(fill="x", pady=(0, 4))
    ref_title_var = tk.StringVar(value="")
    ttk.Label(ref_header, textvariable=ref_title_var, font=("Segoe UI", 11, "bold")).pack(side="left")
    ref_filter_var = tk.StringVar(value="")
    ref_filter_frame = ttk.Frame(ref_header)
    ref_filter_frame.pack(side="right")
    ttk.Label(ref_filter_frame, text="Filter:").pack(side="left", padx=(0, 4))
    ref_filter_entry = ttk.Entry(ref_filter_frame, textvariable=ref_filter_var, width=22)
    ref_filter_entry.pack(side="left")

    ref_empty_label = ttk.Label(ref_tab, text=NO_REFERENCE_MSG, font=("Segoe UI", 12))

    ref_body = ttk.Frame(ref_tab)
    ref_left = ttk.Frame(ref_body, width=250)
    ref_left.pack(side="left", fill="y", padx=(0, 8))
    ref_sections_list = tk.Listbox(ref_left, width=36, exportselection=False, font=("TkDefaultFont", 10))
    ref_sections_list.pack(fill="both", expand=True)

    ref_right = ttk.Frame(ref_body)
    ref_right.pack(side="left", fill="both", expand=True)
    ref_scroll = ttk.Scrollbar(ref_right, orient="vertical")
    ref_text = tk.Text(ref_right, wrap="word", font=("TkDefaultFont", 10), yscrollcommand=ref_scroll.set,
                       state="disabled", padx=8, pady=6)
    ref_scroll.config(command=ref_text.yview)
    ref_scroll.pack(side="right", fill="y")
    ref_text.pack(side="left", fill="both", expand=True)

    ref_text.tag_configure("heading", font=("TkDefaultFont", 11, "bold"))
    ref_text.tag_configure("label", font=("TkDefaultFont", 10, "bold"))
    ref_text.tag_configure("muted", foreground="#555555")
    ref_text.tag_configure("link", foreground="#0055aa", underline=True)
    ref_text.tag_bind("link", "<Enter>", lambda _e: ref_text.config(cursor="hand2"))
    ref_text.tag_bind("link", "<Leave>", lambda _e: ref_text.config(cursor=""))

    ref_section_keys = []
    last_read_dtcs = []

    def _insert_link(url):
        tag_name = f"url_{len(ref_text.tag_names())}"
        ref_text.tag_configure(tag_name, foreground="#0055aa", underline=True)
        ref_text.tag_bind(tag_name, "<Button-1>", lambda _e, u=url: webbrowser.open(u))
        ref_text.tag_bind(tag_name, "<Enter>", lambda _e: ref_text.config(cursor="hand2"))
        ref_text.tag_bind(tag_name, "<Leave>", lambda _e: ref_text.config(cursor=""))
        ref_text.insert("end", url, (tag_name,))

    manuals_panel = {"panel": None}

    def _show_manuals_panel(show):
        if show:
            if manuals_panel["panel"] is None:
                from manuals_ui import ManualsPanel
                manuals_panel["panel"] = ManualsPanel(ref_right, say=say)
            ref_scroll.pack_forget()
            ref_text.pack_forget()
            manuals_panel["panel"].pack(fill="both", expand=True)
        else:
            if manuals_panel["panel"] is not None:
                manuals_panel["panel"].pack_forget()
            if not ref_scroll.winfo_manager():
                ref_scroll.pack(side="right", fill="y")
                ref_text.pack(side="left", fill="both", expand=True)

    def _insert_action(label, func):
        tag_name = f"act_{len(ref_text.tag_names())}"
        ref_text.tag_configure(tag_name, foreground="#0055aa", underline=True)
        ref_text.tag_bind(tag_name, "<Button-1>", lambda _e: func())
        ref_text.tag_bind(tag_name, "<Enter>", lambda _e: ref_text.config(cursor="hand2"))
        ref_text.tag_bind(tag_name, "<Leave>", lambda _e: ref_text.config(cursor=""))
        ref_text.insert("end", label, (tag_name,))

    def _insert_section_links(key, vid):
        if vid != "fj":
            return
        links = manuals.section_links(key, vid)
        if not links:
            return
        ref_text.insert("end", "Manual pages: ", "label")
        for i, link in enumerate(links):
            if i:
                ref_text.insert("end", "   ")
            doc = manuals.find_document(link["doc"])
            _insert_action(link["label"], lambda d=doc, pg=link.get("page"): manuals.open_document(d, pg))
        ref_text.insert("end", "\n\n")

    def render_reference_section(*_args):
        vid = current_vehicle()
        ref = load_vehicle_reference(vid)
        sel0 = ref_sections_list.curselection()
        if ref and ref_section_keys and sel0 and sel0[0] < len(ref_section_keys) \
                and ref_section_keys[sel0[0]] == "__manuals__":
            _show_manuals_panel(True)
            return
        _show_manuals_panel(False)
        ref_text.config(state="normal")
        ref_text.delete("1.0", "end")
        if not ref or not ref_section_keys:
            ref_text.config(state="disabled")
            return
        sel = ref_sections_list.curselection()
        idx = sel[0] if sel else 0
        if idx >= len(ref_section_keys):
            idx = 0
        key = ref_section_keys[idx]
        needle = ref_filter_var.get().strip().lower()

        if key == "__last_dtcs__":
            ref_text.insert("end", "Last Read DTCs — Reference Lookup\n\n", "heading")
            if not last_read_dtcs:
                ref_text.insert("end", "No DTCs read yet in this session.\n", "muted")
            for code in last_read_dtcs:
                entry = lookup_dtc(code, vid)
                ref_text.insert("end", f"{code} — ", "label")
                if entry:
                    ref_text.insert("end", f"{entry.get('meaning', '')}\n")
                    if entry.get("likely_causes"):
                        ref_text.insert("end", "  Likely causes:\n", "label")
                        for c in entry["likely_causes"]:
                            ref_text.insert("end", f"    • {c}\n")
                    if entry.get("checks"):
                        ref_text.insert("end", "  Checks:\n", "label")
                        for ch in entry["checks"]:
                            ref_text.insert("end", f"    • {ch}\n")
                    if entry.get("source"):
                        ref_text.insert("end", "  Source: ", "muted")
                        _insert_link(entry["source"])
                        ref_text.insert("end", "\n")
                else:
                    ref_text.insert("end", "No reference entry found.\n", "muted")
                ref_text.insert("end", "\n")
        elif key == "service_portals":
            ref_text.insert("end", "Official Service Info Portals\n\n", "heading")
            for p in ref.get("service_portals", []):
                if needle and needle not in p["label"].lower() and needle not in p["url"].lower():
                    continue
                ref_text.insert("end", f"• {p['label']}\n  ", "label")
                _insert_link(p["url"])
                ref_text.insert("end", "\n\n")
            if ref.get("attributions"):
                ref_text.insert("end", "Data Attributions\n\n", "heading")
                for a in ref["attributions"]:
                    blob = f"{a['name']} {a['license']} {a['usage']}".lower()
                    if needle and needle not in blob:
                        continue
                    ref_text.insert("end", f"• {a['name']} ({a['license']})\n", "label")
                    ref_text.insert("end", f"  {a['usage']}\n  Source: ")
                    _insert_link(a["source"])
                    ref_text.insert("end", "\n\n")
        else:
            sec = ref.get("sections", {}).get(key, {})
            ref_text.insert("end", f"{sec.get('title', key)}\n\n", "heading")
            _insert_section_links(key, vid)
            shown = 0
            for item in sec.get("items", []):
                blob = " ".join(str(v) for v in item.values()).lower()
                if needle and needle not in blob:
                    continue
                shown += 1
                if "code" in item:
                    ref_text.insert("end", f"[{item['code']}] {item.get('meaning', '')}\n", "label")
                    if item.get("likely_causes"):
                        ref_text.insert("end", "  Likely causes:\n", "muted")
                        for c in item["likely_causes"]:
                            ref_text.insert("end", f"    • {c}\n")
                    if item.get("checks"):
                        ref_text.insert("end", "  Checks:\n", "muted")
                        for ch in item["checks"]:
                            ref_text.insert("end", f"    • {ch}\n")
                    ref_text.insert("end", "  Source: ", "muted")
                    _insert_link(item["source"])
                    ref_text.insert("end", "\n\n")
                elif "campaign" in item:
                    ref_text.insert("end", f"[{item['campaign']}] ({item.get('date', '')}) {item.get('component', '')}\n", "label")
                    ref_text.insert("end", f"  Summary: {item.get('summary', '')}\n")
                    if item.get("consequence"):
                        ref_text.insert("end", f"  Consequence: {item['consequence']}\n")
                    if item.get("remedy"):
                        ref_text.insert("end", f"  Remedy: {item['remedy']}\n")
                    ref_text.insert("end", "  Source: ", "muted")
                    _insert_link(item["source"])
                    ref_text.insert("end", "\n")
                    pdata = manuals.load_pdf_data(vid)
                    if pdata:
                        camp = next((c for c in pdata.get("recall_campaigns", [])
                                     if c["campaign"] == item["campaign"]), None)
                        if camp and camp["documents"]:
                            ref_text.insert("end", "  Recall PDFs: ", "muted")
                            by_id = {d["id"]: d for d in pdata.get("recall_documents", [])}
                            for j, did in enumerate(camp["documents"]):
                                if j:
                                    ref_text.insert("end", " | ", "muted")
                                d = by_id.get(did)
                                if d:
                                    _insert_action(d["doc_type"], lambda dd=d: manuals.open_document(dd))
                            ref_text.insert("end", "\n")
                    ref_text.insert("end", "\n")
                else:
                    ref_text.insert("end", f"{item['label']}: ", "label")
                    ref_text.insert("end", f"{item['value']}\n")
                    if item.get("notes"):
                        ref_text.insert("end", f"  Notes: {item['notes']}\n", "muted")
                    ref_text.insert("end", "  Source: ", "muted")
                    _insert_link(item["source"])
                    ref_text.insert("end", "\n\n")
            if shown == 0:
                ref_text.insert("end", f"No entries match filter {needle!r}.\n", "muted")
        ref_text.config(state="disabled")

    ref_sections_list.bind("<<ListboxSelect>>", render_reference_section)
    ref_filter_var.trace_add("write", render_reference_section)

    def rebuild_reference():
        vid = current_vehicle()
        ref = load_vehicle_reference(vid)
        ref_sections_list.delete(0, "end")
        ref_section_keys.clear()
        if not ref:
            ref_title_var.set("")
            ref_filter_frame.pack_forget()
            ref_body.pack_forget()
            ref_empty_label.pack(expand=True, pady=40)
            return
        ref_empty_label.pack_forget()
        ref_title_var.set(ref["vehicle"])
        if not ref_filter_frame.winfo_ismapped():
            ref_filter_frame.pack(side="right")
        if not ref_body.winfo_ismapped():
            ref_body.pack(fill="both", expand=True)
        if last_read_dtcs and vid == "fj":
            ref_section_keys.append("__last_dtcs__")
            ref_sections_list.insert("end", f"Last Read DTCs ({len(last_read_dtcs)})")
        for k, title in list_sections(vid):
            ref_section_keys.append(k)
            ref_sections_list.insert("end", title)
            if k == "recalls_tsbs" and vid == "fj" and manuals.load_pdf_data("fj"):
                ref_section_keys.append("__manuals__")
                ref_sections_list.insert("end", "Manuals & PDFs")
        if ref_section_keys:
            ref_sections_list.selection_set(0)
        render_reference_section()

    console.pack(fill="x", padx=6, pady=(0, 6))

    def say(text):
        console.insert("end", text + "\n")
        console.see("end")
        if int(console.index("end-1c").split(".")[0]) > 2000:
            console.delete("1.0", "500.0")

    state = {"connected": False, "live": False, "logging": False, "paused": False}
    live_stats = LiveStats()
    pb_state = {"player": None, "index": 0, "playing": False, "after_id": None}

    def _fmt_stat(v):
        if v is None:
            return "-"
        return f"{v:.1f}" if abs(v) < 1000 else f"{v:.0f}"

    pro_tabs = ProTabsController(
        nb, root, worker, state, current_vehicle, say, get_live_stats=lambda: live_stats
    )
    fj_plus = FjPlusTabs(
        nb, root, worker, state, current_vehicle, say, get_port_label=lambda: port_var.get()
    )
    nb.add(ref_tab, text="Reference")  # last tab, after the pro tabs

    # Ask tab: AI mechanic assistant (FJ manuals retrieval + OpenAI-compatible chat)
    ask_tab = ttk.Frame(nb, padding=2)
    nb.add(ask_tab, text="Ask")

    # Shift Log tab (FJ, read-only): shifts and torque converter lock-up
    from shift_ui import ShiftLogPanel
    shift_panel = ShiftLogPanel(nb, worker, state, current_vehicle, say=say)
    nb.add(shift_panel, text="Shift Log")
    ask_cache = {"dtcs": {}, "freeze_frame": "", "health_read": False}

    def ai_snapshot():
        snap = {"vehicle": current_vehicle(), "connected": bool(state["connected"]),
                "demo": port_var.get().startswith("DEMO")}
        if not state["connected"]:
            return snap
        live = []
        for iid in table.get_children():
            vals = table.item(iid, "values")
            if vals and str(vals[0]) not in ("", "-"):
                live.append((table.item(iid, "text") or iid, vals[0], vals[4] if len(vals) > 4 else ""))
        snap["live"] = live
        snap.update(ask_cache["dtcs"])
        if not ask_cache["dtcs"] and last_read_dtcs:
            snap["stored"] = list(last_read_dtcs)
        if ask_cache["freeze_frame"]:
            snap["freeze_frame"] = ask_cache["freeze_frame"]
        return snap

    from ai_ui import AskPanel
    ask_panel = AskPanel(ask_tab, get_snapshot=ai_snapshot, say=say)
    ask_panel.pack(fill="both", expand=True)

    # Tuning tab: virtual FJ Cruiser calibration editor (simulation only)
    tuning_tab = ttk.Frame(nb, padding=2)
    nb.add(tuning_tab, text="Tuning")
    from tuning_ui import TuningPanel
    from virtual_tuning import VirtualFJEcu
    from sim_ui import SimulationPanel
    shared_ecu = VirtualFJEcu()
    tuning_panel = TuningPanel(
        tuning_tab, get_vehicle=current_vehicle, get_port=lambda: port_var.get(), say=say,
        ecu=shared_ecu,
    )
    tuning_panel.pack(fill="both", expand=True)

    sim_tab = ttk.Frame(nb, padding=2)
    nb.add(sim_tab, text="Simulation")

    def inject_sim_telemetry(snap):
        if current_vehicle() != "fj" or not isinstance(snap, dict):
            return
        for pid, value in snap.items():
            st = live_stats.update(pid, value)
            iid = str(pid)
            if table.exists(iid):
                table.set(iid, "value", value)
                table.set(iid, "min", _fmt_stat(st["min"]))
                table.set(iid, "max", _fmt_stat(st["max"]))
                table.set(iid, "avg", _fmt_stat(st["avg"]))
        if not state["paused"]:
            rate_var.set("Simulation feed")

    sim_panel = SimulationPanel(
        sim_tab, ecu=shared_ecu, get_vehicle=current_vehicle,
        on_telemetry=inject_sim_telemetry, say=say,
    )
    sim_panel.pack(fill="both", expand=True)

    def selected_pids():
        return [p.pid for p in param_list() if pick_vars.get(p.pid) and pick_vars[p.pid].get()]

    def send_pids():
        pids = selected_pids()
        by_pid = TRX_BY_PID if current_vehicle() == "trx" else PARAMS_BY_PID
        if current_vehicle() == "fj":
            by_pid = FJ_ALL_BY_ID
        worker.commands.put(("pids", pids))
        table.delete(*table.get_children())
        for pid in pids:
            p = by_pid[pid]
            st = live_stats.get(pid)
            if st:
                table.insert("", "end", iid=str(pid), text=p.name, values=(
                    st["current"], _fmt_stat(st["min"]), _fmt_stat(st["max"]), _fmt_stat(st["avg"]), p.unit
                ))
            else:
                table.insert("", "end", iid=str(pid), text=p.name, values=("-", "-", "-", "-", p.unit))

    def apply_vehicle(*_args):
        vid = current_vehicle()
        if state["connected"]:
            worker.commands.put(("disconnect", None))
        worker.commands.put(("vehicle", vid))
        if vid == "trx":
            sci_frame.pack_forget()
            adapter_label.pack(side="left", padx=(12, 0))
            adapter_box.pack(side="left", padx=4)
            root.title("TRX Scan - 2023 Ram 1500")
            raw_var.set("01 0C")
        elif vid == "fj":
            sci_frame.pack_forget()
            adapter_label.pack(side="left", padx=(12, 0))
            adapter_box.pack(side="left", padx=4)
            root.title("FJ Scan - 2012 Toyota FJ Cruiser")
            raw_var.set("01 0C")
        else:
            adapter_label.pack_forget()
            adapter_box.pack_forget()
            if not sci_frame.winfo_ismapped():
                sci_frame.pack(side="left", before=connect_btn)
            root.title("XJ Scan - 1991-95 Jeep engine data")
            raw_var.set("14 0A")
        live_stats.reset()
        pro_tabs.clear_views()
        shift_panel.set_vehicle(vid)
        fj_plus.on_vehicle_changed(vid)
        presets = presets_for_vehicle(vid)
        preset_box["values"] = list(presets.keys())
        preset_var.set("Default")
        refresh_ports()
        rebuild_picks()
        last_read_dtcs.clear()
        rebuild_reference()
        tuning_panel.refresh_vehicle()
        sim_panel.refresh_vehicle()
        if vid == "trx":
            say(SGW_SHORT)

    def on_connect():
        if state["connected"]:
            worker.commands.put(("disconnect", None))
            return
        port = port_var.get().split(" - ")[0]
        vid = current_vehicle()
        kind, clock = adapter_ids.get(adapter_var.get(), ("auto", 8))
        say(f"Connecting to {port}...")
        worker.commands.put(("connect", {
            "port": port,
            "inverted": logic_var.get().startswith("OBD1"),
            "byte_order": order_var.get(),
            "vehicle": vid,
            "adapter": kind,
            "can_clock": clock,
        }))

    def on_live():
        worker.commands.put(("live", not state["live"]))

    def on_log():
        worker.commands.put(("log", not state["logging"]))

    def on_preset(_event=None):
        presets = presets_for_vehicle(current_vehicle())
        chosen = set(presets.get(preset_var.get(), []))
        for pid, var in pick_vars.items():
            var.set(pid in chosen)
        send_pids()

    def on_pause():
        state["paused"] = not state["paused"]
        pause_btn["text"] = "Resume" if state["paused"] else "Pause"
        say("Live display paused." if state["paused"] else "Live display resumed.")

    def on_reset_stats():
        live_stats.reset()
        send_pids()
        say("Min/Max/Avg statistics reset.")

    def _show_pb_frame(idx):
        pl = pb_state["player"]
        if not pl or len(pl) == 0:
            return
        idx = max(0, min(idx, len(pl) - 1))
        pb_state["index"] = idx
        pb_scale.set(idx)
        fr = pl.frame(idx)
        pb_lbl_var.set(f"Frame {idx + 1}/{len(pl)} ({fr['elapsed_s']:.1f}s)")
        vals = fr.get("values", {})
        for info in pl.pids:
            k = info["key"]
            if k in vals:
                st = live_stats.update(k, vals[k])
                if table.exists(k):
                    table.set(k, "value", vals[k])
                    table.set(k, "min", _fmt_stat(st["min"]))
                    table.set(k, "max", _fmt_stat(st["max"]))
                    table.set(k, "avg", _fmt_stat(st["avg"]))

    def _pb_tick():
        if not pb_state["playing"] or not pb_state["player"]:
            return
        nxt = pb_state["index"] + 1
        if nxt >= len(pb_state["player"]):
            pb_state["playing"] = False
            pb_play_btn["text"] = "Play"
            return
        _show_pb_frame(nxt)
        pb_state["after_id"] = root.after(250, _pb_tick)

    def on_pb_play():
        if not pb_state["player"]:
            return
        pb_state["playing"] = not pb_state["playing"]
        pb_play_btn["text"] = "Pause" if pb_state["playing"] else "Play"
        if pb_state["playing"]:
            if pb_state["index"] >= len(pb_state["player"]) - 1:
                pb_state["index"] = -1
            _pb_tick()

    def on_pb_exit():
        pb_state["playing"] = False
        if pb_state["after_id"]:
            root.after_cancel(pb_state["after_id"])
            pb_state["after_id"] = None
        pb_state["player"] = None
        pb_bar.pack_forget()
        live_stats.reset()
        send_pids()
        say("Closed playback log.")

    def on_load_log():
        path = filedialog.askopenfilename(
            title="Open Recorded Session Log (.jsonl)",
            filetypes=[("Session logs", "*.jsonl"), ("All files", "*.*")],
        )
        if not path:
            return
        pl = SessionPlayer(path)
        if len(pl) == 0:
            messagebox.showinfo("Play Log", "This log file has no recorded frames.")
            return
        if state["live"]:
            worker.commands.put(("live", False))
        pb_state["player"] = pl
        pb_state["playing"] = False
        pb_play_btn["text"] = "Play"
        live_stats.reset()
        table.delete(*table.get_children())
        for info in pl.pids:
            table.insert("", "end", iid=info["key"], text=info["name"], values=("-", "-", "-", "-", info["unit"]))
        pb_scale.configure(from_=0, to=max(0, len(pl) - 1), command=lambda v: _show_pb_frame(int(float(v))))
        if not pb_bar.winfo_ismapped():
            pb_bar.pack(fill="x", pady=(4, 0))
        _show_pb_frame(0)
        say(f"Loaded log {path} ({len(pl)} frames, vehicle={pl.vehicle}).")

    preset_box.bind("<<ComboboxSelected>>", on_preset)
    pause_btn["command"] = on_pause
    reset_stats_btn["command"] = on_reset_stats
    load_log_btn["command"] = on_load_log
    pb_prev_btn["command"] = lambda: _show_pb_frame(pb_state["index"] - 1)
    pb_next_btn["command"] = lambda: _show_pb_frame(pb_state["index"] + 1)
    pb_play_btn["command"] = on_pb_play
    pb_exit_btn["command"] = on_pb_exit

    connect_btn["command"] = on_connect
    live_btn["command"] = on_live
    log_btn["command"] = on_log
    vehicle_var.trace_add("write", apply_vehicle)
    apply_vehicle()

    last_error_shown = [0.0]

    def pump():
        while True:
            try:
                kind, data = events.get_nowait()
            except queue.Empty:
                break
            if kind in ("info", "raw"):
                say(data)
            elif kind == "connected":
                state["connected"] = data
                if data:
                    worker.commands.put(("ai_context", None))
                else:
                    ask_cache["dtcs"] = {}
                    ask_cache["freeze_frame"] = ""
                connect_btn["text"] = "Disconnect" if data else "Connect"
                for b in (live_btn, codes_btn, erase_btn, raw_btn, log_btn):
                    b["state"] = "normal" if data else "disabled"
                if not data:
                    state["paused"] = False
                    pause_btn["text"] = "Pause"
                    pause_btn["state"] = "disabled"
                pro_tabs.set_connected(data)
                shift_panel.set_connected(data)
                fj_plus.on_connected(data)
                rate_var.set("Connected" if data else "Not connected")
            elif kind == "live":
                state["live"] = data
                fj_plus.on_live(data)
                live_btn["text"] = "Stop live data" if data else "Start live data"
                pause_btn["state"] = "normal" if data else "disabled"
                if not data:
                    state["paused"] = False
                    pause_btn["text"] = "Pause"
            elif kind == "logging":
                state["logging"] = data
                log_btn["text"] = "Stop recording" if data else "Record session"
                for child in picks.winfo_children():
                    child["state"] = "disabled" if data else "normal"
            elif kind == "values":
                values, rate, errors = data
                for pid, v in values.items():
                    st = live_stats.update(pid, v)
                    if not state["paused"] and table.exists(str(pid)):
                        table.set(str(pid), "value", v)
                        table.set(str(pid), "min", _fmt_stat(st["min"]))
                        table.set(str(pid), "max", _fmt_stat(st["max"]))
                        table.set(str(pid), "avg", _fmt_stat(st["avg"]))
                if not state["paused"]:
                    rate_var.set(f"{rate:.1f} updates/s" + (f"   ({len(errors)} parameters not answering)" if errors else ""))
                else:
                    rate_var.set(f"PAUSED ({rate:.1f} updates/s in background)")
                if errors and time.monotonic() - last_error_shown[0] > 5:
                    last_error_shown[0] = time.monotonic()
                    say("Not answering: " + "; ".join(errors))
                fj_plus.on_values(values)
            elif kind == "ai_context":
                if data:
                    ask_cache["freeze_frame"] = data.pop("freeze_frame", "")
                    ask_cache["dtcs"] = data
            elif kind == "health_check":
                ask_cache["dtcs"] = {k: [f"{d['code']} {d.get('description', '')}".strip() for d in v]
                                    for k, v in (data.get("dtcs") or {}).items() if isinstance(v, list)}
                try:
                    import ai_assistant
                    ask_cache["freeze_frame"] = ai_assistant.describe_freeze_frame(data.get("freeze_frame"))
                except Exception:
                    pass
                pro_tabs.update_health_check(data)
                fj_plus.on_health_check(data)
            elif kind == "readiness":
                pro_tabs.update_readiness(data)
                fj_plus.on_readiness(data)
            elif kind == "plus_status":
                fj_plus.on_plus_status(data)
                if data and data.get("readiness"):
                    pro_tabs.update_readiness(data["readiness"])
            elif kind == "freeze_frame":
                try:
                    import ai_assistant
                    ask_cache["freeze_frame"] = ai_assistant.describe_freeze_frame(data)
                except Exception:
                    pass
                pro_tabs.update_freeze_frame(data)
                fj_plus.on_freeze_frame(data)
            elif kind == "mode06":
                pro_tabs.update_mode06(data)
            elif kind == "shift_state":
                shift_panel.handle_state(data)
            elif kind == "shift_sample":
                shift_panel.handle_sample(data)
            elif kind == "shift_events":
                shift_panel.handle_events(data)
            elif kind == "dtc_read_detail":
                fj_plus.on_dtc_read(data)
            elif kind == "dtc_read":
                last_read_dtcs.clear()
                last_read_dtcs.extend(data)
                if not getattr(fj_plus, "uses_dtc_detail", False):
                    fj_plus.on_dtc_read(data)
                if current_vehicle() == "fj":
                    rebuild_reference()
        root.after(50, pump)

    def on_close():
        worker.commands.put(("disconnect", None))
        root.after(300, root.destroy)

    root.protocol("WM_DELETE_WINDOW", on_close)
    if current_vehicle() == "xj":
        say("1) Pick the Arduino's COM port (or DEMO), 2) Connect, 3) Start live data.")
    if initial_tab == "reference":
        nb.select(ref_tab)
    elif initial_tab == "ask":
        nb.select(ask_tab)
    elif initial_tab == "shift":
        nb.select(shift_panel)
    elif initial_tab == "overview":
        nb.select(fj_plus.overview_tab)
    pump()
    root.mainloop()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", action="version", version=f"xj-scanner {__version__}")
    ap.add_argument("--vehicle", choices=["xj", "trx", "fj"], default=DEFAULT_VEHICLE,
                    help="xj: 1991-95 Jeep SCI. trx: 2023 Ram 1500 TRX, standard OBD-II. "
                         "fj: 2012 Toyota FJ Cruiser (default), standard OBD-II plus Toyota ATF/gear reads")
    ap.add_argument("--clear-codes", action="store_true",
                    help="FJ only, with --cli: clear fault codes (Mode 04) after typing YES")
    ap.add_argument("--yes", action="store_true", help="with --clear-codes: skip the YES prompt")
    ap.add_argument("--adapter", choices=["auto", "elm", "can"], default="auto",
                    help="TRX only: ELM327/STN, the Nano+MCP2515 bridge, or probe the port")
    ap.add_argument("--can-clock", type=int, choices=[8, 16], default=8,
                    help="TRX CAN bridge crystal in MHz (the common blue module is 8)")
    ap.add_argument("--cli", metavar="PORT", help="text mode on this port (e.g. COM5, or DEMO)")
    ap.add_argument("--normal-logic", action="store_true", help="non-inverted SCI (not for 1991-95 OBD1)")
    ap.add_argument("--byte-order", choices=["auto", "normal", "swap"], default="auto")
    ap.add_argument("--codes", action="store_true", help="with --cli: read fault codes and exit")
    ap.add_argument("--o2", action="store_true", help="with --cli: read only the O2 sensor, as fast as possible")
    ap.add_argument("--pids", help="with --cli: comma-separated parameter IDs in hex, e.g. 02,11,05")
    ap.add_argument("--seconds", type=float, help="with --cli: stop logging after this many seconds")
    ap.add_argument("--fast-o2", action="store_true", help="with --cli: O2 every row (~7/s) plus trim, rpm, "
                    "MAP, coolant, intake air taking turns one per row")
    ap.add_argument("--all", action="store_true", help="with --cli: log everything this PCM answers "
                    "(fast readings every row, the rest in rotation)")
    ap.add_argument("--actuator", metavar="ID", help="with --cli: run PCM actuator test ID (hex, e.g. 1A) "
                    "for --seconds (default 5), key on engine off, then stop it")
    ap.add_argument("--force", action="store_true", help="allow --actuator with the engine running")
    ap.add_argument("--idle", type=int, metavar="RPM", help="with --cli: ask the PCM to hold this idle "
                    "speed (max 2040) while logging; park only. Use a short --pids list so it's resent often")
    ap.add_argument("--send", metavar="HEX", help="with --cli: send raw bytes (e.g. '1A 02' switch test, "
                    "'15 01 23' read memory) one at a time with echo, print the reply, and exit")
    ap.add_argument("--health-check", action="store_true",
                    help="with --cli: run Auto Health Check (Mode 09, DTCs, Readiness, Freeze Frame, Mode 06)")
    ap.add_argument("--readiness", action="store_true",
                    help="with --cli: print I/M Readiness monitors (PIDs 01, 41, 21, 31, 4D, 4E)")
    ap.add_argument("--freeze-frame", action="store_true",
                    help="with --cli: print Mode 02 Freeze Frame data")
    ap.add_argument("--mode06", action="store_true",
                    help="with --cli: print Mode 06 On-Board Monitor test results")
    ap.add_argument("--export-report", metavar="PATH",
                    help="with --cli: run Auto Health Check and export HTML, JSON, and CSV reports to PATH")
    ap.add_argument("--playback", metavar="FILE",
                    help="play back a recorded .jsonl session log in the terminal and exit")
    ap.add_argument("--shift-log", action="store_true",
                    help="FJ only, read-only: log transmission shifts and torque converter lock-up "
                         "(with --cli PORT|DEMO, or --playback FILE to analyze a recording)")
    ap.add_argument("--export", metavar="PATH", default=None,
                    help="with --shift-log: write the events and summary to PATH (.csv, .json, or both "
                         "when PATH has no extension)")
    ap.add_argument("--reference", nargs="?", const="all", default=None, metavar="SECTION",
                    help="print mechanic reference for the selected vehicle (optional section name, e.g. fluids, dtcs) and exit")
    ap.add_argument("--manuals", nargs="*", default=None, metavar="ACTION",
                    help="FJ only: list manuals/PDFs (--manuals or --manuals list [WORDS]), "
                         "--manuals open ID [--page N], --manuals download ID, --manuals download-all, "
                         "--manuals ingest [ID|all], --manuals search QUERY [--limit N] [--json], "
                         "--manuals export-jsonl PATH, --manuals index-stats")
    ap.add_argument("--limit", type=int, default=5, help="with --manuals search: maximum results (default 5)")
    ap.add_argument("--json", action="store_true", help="with --manuals search/ingest or --ask: machine-readable JSON output")
    ap.add_argument("--ask", metavar="QUESTION", default=None,
                    help="ask the AI mechanic assistant (uses the manuals index; add --cli PORT or --cli DEMO "
                         "to include live data, DTCs and freeze frame; --json for machine-readable output)")
    ap.add_argument("--tuning", nargs="*", default=None, metavar="ACTION",
                    help="FJ virtual tuning CLI: show, unlock, export PATH, import PATH, apply PATH, "
                         "recommend-tires [TIRE], context [query...]")
    ap.add_argument("--lock-password", action="store_true",
                    help="with --tuning: disable Experimental Test Vehicle mode and require password unlock")
    ap.add_argument("--page", type=int, default=None, help="with --manuals open: open the PDF at this page")
    ap.add_argument("--install-shortcut", action="store_true",
                    help="create desktop/Start-Menu launchers for XJ Scan (Jeep) and XJ Scan (TRX)")
    ap.add_argument("--uninstall-shortcut", action="store_true",
                    help="remove launchers created by --install-shortcut")
    ap.add_argument("--shortcut-dir", metavar="DIR", default="",
                    help="override the directory where shortcuts are written (for testing)")
    args = ap.parse_args()

    if args.install_shortcut or args.uninstall_shortcut:
        from xj_shortcuts import manage_shortcuts
        manage_shortcuts(
            install=args.install_shortcut,
            override_dir=args.shortcut_dir or None,
        )
        return

    if args.reference is not None:
        print(format_reference_text(args.vehicle, None if args.reference == "all" else args.reference))
        return

    if args.ask is not None:
        import ai_assistant

        def _open(port):
            if args.vehicle == "trx":
                return open_trx(port, args.adapter, lambda _m: None, args.can_clock)
            if args.vehicle == "fj":
                return open_fj(port, args.adapter, lambda _m: None, args.can_clock)
            return connect(port, not args.normal_logic, args.byte_order, lambda _m: None)
        sys.exit(ai_assistant.run_ask_cli(args.ask, args.vehicle, port=args.cli or "", adapter=args.adapter,
                                         as_json=args.json, open_link=_open))

    if args.manuals is not None:
        margs = list(args.manuals)
        query = ""
        if margs and margs[0].lower() == "list":
            query = " ".join(margs[1:])
            margs = ["list"]
        sys.exit(manuals.run_manuals_cli(margs, args.vehicle, page=args.page, query=query,
                                        limit=args.limit, as_json=args.json))

    if args.shift_log:
        if args.vehicle != "fj":
            sys.exit("--shift-log is for the 2012 Toyota FJ Cruiser (--vehicle fj, the default).")
        import shift_log
        if not args.cli and not args.playback:
            sys.exit("--shift-log needs --cli PORT (or --cli DEMO), or --playback FILE.")
        try:
            sys.exit(shift_log.run_shift_log_cli(args.cli, args.adapter, args.seconds, args.export,
                                                 args.can_clock, playback=args.playback))
        except LinkError as e:
            sys.exit(f"ERROR: {e}")
    if args.tuning is not None:
        import virtual_tuning
        rc = virtual_tuning.run_tuning_cli(
            actions=args.tuning,
            port=args.cli or "DEMO",
            vehicle=args.vehicle,
            json_mode=args.json,
            experimental_mode=not args.lock_password,
        )
        if rc != 0:
            sys.exit(rc)
        return

    if args.playback:
        pl = SessionPlayer(args.playback)
        print(f"Playback: {pl.path} (vehicle={pl.vehicle}, frames={len(pl)}, started={pl.started_at})")
        for idx in range(len(pl)):
            fr = pl.frame(idx)
            pairs = ", ".join(f"{k}={v}" for k, v in fr["values"].items())
            print(f"[{idx + 1:3d}] t={fr['elapsed_s']:6.2f}s  {pairs}")
        return

    if args.cli and (args.health_check or args.readiness or args.freeze_frame or args.mode06 or args.export_report):
        if args.vehicle == "trx":
            link = open_trx(args.cli, args.adapter, print, args.can_clock)
        elif args.vehicle == "fj":
            link = open_fj(args.cli, args.adapter, print, args.can_clock)
        else:
            link = connect(args.cli, not args.normal_logic, args.byte_order, print)
        try:
            if args.health_check or args.export_report:
                rep = run_health_check(link, args.vehicle)
                vi = rep["vehicle_info"]
                print(f"=== Auto Health Check: {vi['vehicle_name']} ===")
                print(f"Overall: {rep['overall_status']} | MIL: {'ON' if rep['mil_on'] else 'OFF'} | Total DTCs: {rep['total_dtcs']}")
                print(f"VIN: {vi.get('vin') or 'N/A'} | ECU: {vi.get('ecu_name') or 'N/A'} | CALID: {', '.join(vi.get('calid') or []) or 'N/A'} | CVN: {', '.join(vi.get('cvn') or []) or 'N/A'}")
                for b in ("stored", "pending", "permanent"):
                    for item in rep["dtcs"].get(b, []):
                        print(f"  [{b.upper()}] {item['code']}: {item['description']}")
                if args.export_report:
                    written = export_health_report(rep, args.export_report, formats=("html", "json", "csv"))
                    for fmt, path in written.items():
                        print(f"Exported {fmt.upper()}: {path}")
            if args.readiness:
                rd = read_im_readiness(link, args.vehicle)
                if not rd["supported"]:
                    print(rd["note"])
                else:
                    sc = rd["since_clear"] or {}
                    print(f"=== I/M Readiness ({sc.get('ignition_type', '-')}) ===")
                    print(f"MIL: {'ON' if sc.get('mil_on') else 'OFF'} | Complete: {sc.get('complete_count', 0)}/{sc.get('supported_count', 0)} | Dist MIL: {rd['distance_mil_km']} km | Dist Clear: {rd['distance_since_clear_km']} km")
                    for m in sc.get("monitors", []):
                        print(f"  {m['name']:28s} {m['status']}")
            if args.freeze_frame:
                ff = read_freeze_frame(link, args.vehicle)
                if not ff["supported"] or not ff["dtc"]:
                    print(ff.get("note") or "No freeze frame stored.")
                else:
                    print(f"=== Freeze Frame (Trigger DTC: {ff['dtc']} - {ff['dtc_description']}) ===")
                    for r in ff["readings"]:
                        print(f"  0x{r['pid']} {r['name']:34s} {r['value']} {r['unit']}")
            if args.mode06:
                m6 = read_mode06(link, args.vehicle)
                if not m6["supported"] or not m6["tests"]:
                    print(m6.get("note") or "No Mode 06 test results.")
                else:
                    print(f"=== Mode 06 Tests ({m6['pass_count']} PASS / {m6['fail_count']} FAIL) ===")
                    for t in m6["tests"]:
                        print(f"  {t['mid']}/{t['tid']} {t['monitor']:34s} {t['value']} [{t['min']}..{t['max']}] {t['unit']} -> {t['status']}")
        finally:
            link.close()
        return
    if args.clear_codes and args.vehicle != "fj":
        sys.exit("--clear-codes is for the FJ Cruiser profile (--vehicle fj)."
                 + (" " + SGW_SHORT if args.vehicle == "trx" else ""))

    if args.vehicle == "trx":
        if args.actuator or args.idle or args.fast_o2 or args.normal_logic:
            sys.exit("That switch talks to the 1991-95 Jeep SCI bus. "
                     "The TRX profile only reads standard OBD-II. " + SGW_SHORT)
        if not args.cli:
            run_gui("trx")
            return
        pids = None
        if args.pids:
            try:
                pids = [int(p, 16) for p in args.pids.split(",")]
            except ValueError:
                sys.exit("PIDs are hex, for example 0C,0D,05. Use 100 for computed boost.")
            unknown = [f"{p:02X}" if p <= 0xFF else str(p) for p in pids if p not in TRX_BY_PID]
            if unknown:
                sys.exit("No published Mode 01 formula for: " + ", ".join(unknown)
                         + ". This tool does not invent enhanced PID addresses. 100 is computed boost.")
        try:
            from trx_obd import run_cli as run_trx_cli
            run_trx_cli(args.cli, args.adapter, args.codes, pids, args.seconds, args.all, args.o2,
                        args.send, args.can_clock)
        except LinkError as e:
            sys.exit(f"ERROR: {e}")
        return
    if args.vehicle == "fj":
        if args.actuator or args.idle or args.fast_o2 or args.normal_logic:
            sys.exit(JEEP_ONLY_MSG)
        if args.o2:
            sys.exit("--o2 is for the Jeep and the TRX. For the FJ use --pids 24,28.")
        if not args.cli:
            run_gui("fj")
            return
        pids = None
        if args.pids:
            pids = []
            for tok in args.pids.split(","):
                tok = tok.strip()
                try:
                    pid = int(tok, 16)
                except ValueError:
                    sys.exit(f"PIDs are hex, for example 0C,0D,10. Got {tok!r}.")
                if pid in FJ_PARAMS_BY_PID:
                    pids.append(pid)
                else:
                    sys.exit(f"No FJ formula for PID {pid:02X}. This tool does not invent PID addresses.")
        try:
            from fj_obd import run_cli as run_fj_cli
            run_fj_cli(args.cli, args.adapter, args.codes, pids, args.seconds, args.all,
                       args.clear_codes, args.yes, args.can_clock, send=args.send)
        except LinkError as e:
            sys.exit(f"ERROR: {e}")
        return
    pids = None
    slow = None
    per_row = SLOW_PER_ROW
    if args.fast_o2:
        pids, slow, per_row = [0x02], [0x0E, 0x11, 0x0B, 0x05, 0x1B], 1
    elif args.all:
        pids, slow = ALL_FAST, ALL_SLOW
    elif args.o2:
        pids = [0x02]
    elif args.pids:
        pids = [int(p, 16) for p in args.pids.split(",")]
        unknown = [f"{p:02X}" for p in pids if p not in PARAMS_BY_PID]
        if unknown:
            sys.exit(f"Unknown parameter IDs: {', '.join(unknown)}")
    if args.cli and args.send:
        link = connect(args.cli, not args.normal_logic, "auto", print)
        try:
            data = bytes.fromhex(args.send)
            print(f"Sent {hexs(data)} -> {hexs(link.raw_send(data)) or 'nothing'}")
        finally:
            link.close()
    elif args.cli and args.actuator:
        try:
            run_actuator(args.cli, not args.normal_logic, int(args.actuator, 16), args.seconds or 5, args.force)
        except LinkError as e:
            sys.exit(f"ERROR: {e}")
    elif args.cli:
        try:
            run_cli(args.cli, not args.normal_logic, args.byte_order, args.codes, pids, args.seconds, slow,
                    min(args.idle, 2040) if args.idle else None, per_row)
        except LinkError as e:
            sys.exit(f"ERROR: {e}")
    else:
        run_gui("xj")


def main_trx() -> None:
    """Entry point that defaults --vehicle to trx (used by the xj-scan-trx console script)."""
    import sys
    # Inject --vehicle trx at position 1 if not already specified
    if "--vehicle" not in sys.argv:
        sys.argv.insert(1, "trx")
        sys.argv.insert(1, "--vehicle")
    main()


if __name__ == "__main__":
    main()
