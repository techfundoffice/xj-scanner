"""Shift Log tab for the 2012 Toyota FJ Cruiser (read-only).

A live table of shift and lock-up events, a summary by shift and throttle band,
Start / Stop / Clear, CSV/JSON export, and "From recording..." which runs the
same detection over a recorded session (.jsonl from Record session).
"""

import os
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import shift_log
from shift_log import ShiftLog, event_label

EVENT_COLUMNS = [
    ("n", "#", 36),
    ("elapsed_s", "Time (s)", 64),
    ("event", "Event", 86),
    ("shift", "Gear", 56),
    ("rpm_before", "RPM before", 78),
    ("rpm_after", "RPM after", 74),
    ("mph", "mph", 48),
    ("kmh", "km/h", 52),
    ("throttle_pct", "Throttle %", 74),
    ("pedal_pct", "Pedal %", 62),
    ("load_pct", "Load %", 58),
    ("atf_f", "ATF °F", 56),
    ("lockup", "Lock-up", 60),
    ("throttle_band", "Band", 62),
]

SUMMARY_COLUMNS = [
    ("shift", "Shift", 60),
    ("type", "Type", 80),
    ("throttle_band", "Throttle", 70),
    ("count", "Count", 50),
    ("rpm_avg", "RPM avg", 66),
    ("rpm_min", "RPM min", 66),
    ("rpm_max", "RPM max", 66),
    ("mph_avg", "mph avg", 62),
    ("mph_min", "mph min", 62),
    ("mph_max", "mph max", 62),
]

NOTE = ("Read-only: logs where the A750F shifts now. Changing shift points needs ECU "
        "reprogramming, which this app does not do.")


def _cell(v):
    if v is None or v == "":
        return "-"
    if isinstance(v, float):
        return f"{v:.1f}" if abs(v) < 1000 else f"{v:.0f}"
    return str(v)


class ShiftLogPanel(ttk.Frame):
    def __init__(self, master, worker, state, get_vehicle, say=None):
        super().__init__(master, padding=6)
        self.worker = worker
        self.state = state
        self.get_vehicle = get_vehicle
        self.say = say or (lambda _t: None)
        self.log = ShiftLog()
        self.running = False
        self._build()
        self.set_vehicle(get_vehicle())

    def _build(self):
        top = ttk.Frame(self)
        top.pack(fill="x")
        self.header_var = tk.StringVar(value="Shift Log - 2012 FJ Cruiser A750F")
        ttk.Label(top, textvariable=self.header_var, font=("Segoe UI", 12, "bold")).pack(side="left")
        self.start_btn = ttk.Button(top, text="Start", command=self.on_start)
        self.start_btn.pack(side="left", padx=(16, 4))
        self.stop_btn = ttk.Button(top, text="Stop", command=self.on_stop, state="disabled")
        self.stop_btn.pack(side="left", padx=4)
        ttk.Button(top, text="Clear", command=self.on_clear).pack(side="left", padx=4)
        ttk.Button(top, text="Export CSV...", command=lambda: self.on_export(".csv")).pack(side="left", padx=(16, 4))
        ttk.Button(top, text="Export JSON...", command=lambda: self.on_export(".json")).pack(side="left", padx=4)
        ttk.Button(top, text="From recording...", command=self.on_from_recording).pack(side="left", padx=(16, 4))

        info = ttk.Frame(self)
        info.pack(fill="x", pady=(4, 2))
        self.status_var = tk.StringVar(value="Stopped")
        ttk.Label(info, textvariable=self.status_var).pack(side="left")
        self.live_var = tk.StringVar(value="")
        ttk.Label(info, textvariable=self.live_var).pack(side="right")
        ttk.Label(self, text=NOTE, foreground="#555555").pack(anchor="w", pady=(0, 4))

        self.notice_var = tk.StringVar(value="")
        self.notice = ttk.Label(self, textvariable=self.notice_var, foreground="#a04000")

        pane = ttk.Panedwindow(self, orient="vertical")
        pane.pack(fill="both", expand=True)
        self.pane = pane

        ev_frame = ttk.Labelframe(pane, text="Shift and lock-up events", padding=4)
        cols = [c[0] for c in EVENT_COLUMNS]
        self.events = ttk.Treeview(ev_frame, columns=cols, show="headings", height=10)
        for key, title, width in EVENT_COLUMNS:
            self.events.heading(key, text=title)
            self.events.column(key, width=width, anchor="center", stretch=True)
        self.events.tag_configure("upshift", foreground="#0b5d1e")
        self.events.tag_configure("downshift", foreground="#8a3b00")
        self.events.tag_configure("lock", foreground="#1f3f8f")
        sb = ttk.Scrollbar(ev_frame, orient="vertical", command=self.events.yview)
        self.events.configure(yscrollcommand=sb.set)
        self.events.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        pane.add(ev_frame, weight=3)

        sum_frame = ttk.Labelframe(pane, text="Summary by shift and throttle band "
                                   "(light < 20%, medium 20-45%, heavy > 45%)", padding=4)
        scols = [c[0] for c in SUMMARY_COLUMNS]
        self.summary = ttk.Treeview(sum_frame, columns=scols, show="headings", height=7)
        for key, title, width in SUMMARY_COLUMNS:
            self.summary.heading(key, text=title)
            self.summary.column(key, width=width, anchor="center", stretch=True)
        sb2 = ttk.Scrollbar(sum_frame, orient="vertical", command=self.summary.yview)
        self.summary.configure(yscrollcommand=sb2.set)
        self.summary.pack(side="left", fill="both", expand=True)
        sb2.pack(side="right", fill="y")
        pane.add(sum_frame, weight=2)

    # -- state ----------------------------------------------------------------

    def set_vehicle(self, vid):
        if vid == "fj":
            self.header_var.set("Shift Log - 2012 FJ Cruiser A750F")
        else:
            other = {"xj": "1994 Cherokee XJ", "trx": "2023 Ram 1500 TRX"}.get(vid, str(vid))
            self.header_var.set(f"Shift Log - FJ only (2012 FJ Cruiser A750F) - not available for {other}")
        if vid == "fj":
            self.notice_var.set("")
            self.notice.pack_forget()
            if not self.running:
                self.start_btn["state"] = "normal"
        else:
            if self.running:
                self.on_stop()
            self.notice_var.set("The Shift Log is for the 2012 Toyota FJ Cruiser. Pick it in the Vehicle list.")
            self.notice.pack(anchor="w", before=self.pane)
            self.start_btn["state"] = "disabled"

    def set_connected(self, connected):
        if not connected and self.running:
            self.running = False
            self.start_btn["state"] = "normal" if self.get_vehicle() == "fj" else "disabled"
            self.stop_btn["state"] = "disabled"
            self.status_var.set(f"Stopped (disconnected). {len(self.log.events)} events kept.")

    # -- buttons --------------------------------------------------------------

    def on_start(self):
        if self.get_vehicle() != "fj":
            return
        if not self.state.get("connected"):
            self.status_var.set("Connect first (DEMO works too), then press Start.")
            return
        self.worker.commands.put(("shift_log", True))

    def on_stop(self):
        self.worker.commands.put(("shift_log", False))

    def on_clear(self):
        self.log.clear()
        self.events.delete(*self.events.get_children())
        self.summary.delete(*self.summary.get_children())
        if not self.running:
            self.status_var.set("Cleared")

    def on_export(self, ext):
        if not self.log.events:
            messagebox.showinfo("Shift Log", "Nothing to export yet.")
            return
        path = filedialog.asksaveasfilename(
            title="Export Shift Log", defaultextension=ext,
            initialfile="fj-shift-log" + ext,
            filetypes=[("CSV", "*.csv"), ("JSON", "*.json")],
        )
        if not path:
            return
        try:
            written = self.log.export(path)
        except (OSError, ValueError) as e:
            messagebox.showerror("Shift Log", f"Export failed: {e}")
            return
        self.say("Shift Log exported: " + ", ".join(written))

    def on_from_recording(self):
        path = filedialog.askopenfilename(
            title="Build Shift Log from a recorded session (.jsonl)",
            filetypes=[("Session logs", "*.jsonl"), ("All files", "*.*")],
        )
        if path:
            self.load_recording(path)

    def load_recording(self, path):
        try:
            log = shift_log.analyze_recording(path)
        except Exception as e:  # bad file
            messagebox.showerror("Shift Log", f"Could not read {path}: {e}")
            return None
        if self.running:
            self.on_stop()
        self.log = log
        self.rebuild()
        self.status_var.set(f"From recording {os.path.basename(path)}: {len(log.events)} events "
                            f"(gear source: {log.gear_source})")
        self.say(f"Shift Log built from recording {path}: {len(log.events)} events.")
        return log

    # -- events from the worker -------------------------------------------------

    def handle_state(self, data):
        running, source = data
        self.running = running
        self.start_btn["state"] = "disabled" if running or self.get_vehicle() != "fj" else "normal"
        self.stop_btn["state"] = "normal" if running else "disabled"
        src = {"pid": "gear from Toyota PID 21 85", "inferred": "gear inferred from RPM / speed"}.get(source, "")
        if running:
            self.status_var.set("Logging shifts..." + (f"  ({src})" if src else ""))
        else:
            self.status_var.set(f"Stopped. {len(self.log.events)} events." + (f"  ({src})" if src else ""))

    def handle_sample(self, s):
        gear = s.get("gear")
        if s.get("gear_source") == "inferred":
            gear_txt = "inferred"
        else:
            gear_txt = "-" if gear is None else str(gear)
        lock = s.get("lockup")
        self.live_var.set(
            f"Gear {gear_txt}   {_cell(s.get('rpm'))} rpm   {_cell(s.get('mph'))} mph   "
            f"throttle {_cell(s.get('throttle'))}%   lock-up {'-' if lock is None else ('locked' if lock else 'open')}"
            f"   {s.get('rate', 0):.1f} samples/s"
        )
        if self.running and s.get("gear_source"):
            src = "gear from Toyota PID 21 85" if s["gear_source"] == "pid" else "gear inferred from RPM / speed"
            self.status_var.set(f"Logging shifts...  ({src})")

    def handle_events(self, evs):
        for e in evs:
            self.log.add([e])
            self._insert_event(self.log.events[-1])
        self.refresh_summary()

    def _insert_event(self, e):
        vals = []
        for key, _t, _w in EVENT_COLUMNS:
            if key == "event":
                vals.append(event_label(e))
            elif key == "shift":
                if e["event"] in ("upshift", "downshift"):
                    vals.append("{}->{}".format(e["from_gear"], e["to_gear"]))
                else:
                    vals.append(_cell(e.get("from_gear")))
            else:
                vals.append(_cell(e.get(key)))
        tag = e["event"] if e["event"] in ("upshift", "downshift") else "lock"
        iid = self.events.insert("", "end", values=vals, tags=(tag,))
        self.events.see(iid)

    def refresh_summary(self):
        self.summary.delete(*self.summary.get_children())
        for r in self.log.summary():
            self.summary.insert("", "end", values=[_cell(r[k]) for k, _t, _w in SUMMARY_COLUMNS])

    def rebuild(self):
        self.events.delete(*self.events.get_children())
        for e in self.log.events:
            self._insert_event(e)
        self.refresh_summary()
