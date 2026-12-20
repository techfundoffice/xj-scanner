"""FJ Plus tabs: Overview, Maintenance, Trips, and DTC History.

Kept in its own module so pc/xj_scan.py stays compact. All vehicle I/O is
read-only and goes through the existing Worker command queue.
"""

from __future__ import annotations

import datetime
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import dtc_history
import maintenance
import trip_log
from fj_obd import ENH_ATF_PAN, ENH_GEAR

FONT = ("Segoe UI", 10)
FONT_B = ("Segoe UI", 11, "bold")
FONT_TITLE = ("Segoe UI", 14, "bold")
FONT_GAUGE = ("Segoe UI", 26, "bold")
FONT_SMALL = ("Segoe UI", 12, "bold")

VEHICLE_SUMMARY = (
    "1GR-FE 4.0L V6  ·  A750F 5-speed automatic  ·  tires 295/75R17  ·  axle 3.73"
)

# Overview heading + facts per vehicle. The 295/75R17 + 3.73 tire/axle facts are FJ-only.
VEHICLE_OVERVIEWS = {
    "fj": ("2012 Toyota FJ Cruiser - Overview", VEHICLE_SUMMARY),
    "xj": (
        "1994 Cherokee XJ - Overview",
        "4.0L I6  ·  Chrysler OBD1 SCI engine computer (1991-95)  ·  via Arduino SCI bridge",
    ),
    "trx": (
        "2023 Ram 1500 TRX - Overview",
        "6.2L supercharged HEMI V8  ·  standard OBD-II  ·  read-only (Stellantis Secure Gateway)",
    ),
}

VEHICLE_TAGS = {"fj": "FJ", "xj": "XJ", "trx": "TRX"}

STATUS_TAGS = {
    "OVERDUE": "overdue",
    "DUE SOON": "duesoon",
    "OK": "ok",
    "NO RECORD": "norecord",
}


def _fmt(val, digits=1):
    if val is None or val == "":
        return "—"
    if isinstance(val, bool):
        return str(val)
    if isinstance(val, (int, float)):
        if abs(val) >= 100 or float(val).is_integer():
            return f"{val:.0f}"
        return f"{val:.{digits}f}"
    return str(val)


def _fmt_duration(seconds):
    if seconds is None:
        return "—"
    seconds = max(0, int(round(float(seconds))))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h:d}:{m:02d}:{s:02d}"
    return f"{m:d}:{s:02d}"


def _safe(fn):
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Exception:
            return None
    return wrapper


class FjPlusTabs:
    """Adds Overview (index 0), Maintenance, Trips, and DTC History to the notebook."""

    def __init__(self, notebook, root, worker, state, get_vehicle, say, get_port_label=None):
        self.notebook = notebook
        self.root = root
        self.worker = worker
        self.state = state
        self.get_vehicle = get_vehicle
        self.say = say or (lambda _m: None)
        self.get_port_label = get_port_label or (lambda: "")

        self.connected = False
        self.live = False
        self.last_values = {}
        self.last_dtcs = {"stored": [], "pending": [], "permanent": []}
        self.last_readiness = None
        self.last_freeze = None
        self.trip = trip_log.TripRecorder()
        self.uses_dtc_detail = True
        self._maint_vehicle = None

        self._build_overview()
        self._build_maintenance()
        self._build_trips()
        self._build_dtc_history()
        self.refresh_maintenance()
        self.refresh_trips()
        self.refresh_dtc_history()
        self._refresh_overview_cards()

    # ------------------------------------------------------------------ Overview
    def _build_overview(self):
        tab = ttk.Frame(self.notebook, padding=8)
        self.notebook.insert(0, tab, text="Overview")
        self.overview_tab = tab

        self.ov_title_var = tk.StringVar(value=VEHICLE_OVERVIEWS["fj"][0])
        ttk.Label(tab, textvariable=self.ov_title_var, font=FONT_TITLE).pack(anchor="w")
        self.ov_conn_var = tk.StringVar(value="Not connected")
        ttk.Label(tab, textvariable=self.ov_conn_var, font=FONT_B).pack(anchor="w", pady=(2, 0))
        self.ov_summary_var = tk.StringVar(value=VEHICLE_OVERVIEWS["fj"][1])
        ttk.Label(tab, textvariable=self.ov_summary_var, font=FONT).pack(anchor="w", pady=(0, 8))

        gauges = ttk.Frame(tab)
        gauges.pack(fill="x", pady=(0, 6))
        self.gauge_vars = {}
        for key, title in (
            ("rpm", "RPM"),
            ("speed", "Speed mph"),
            ("coolant", "Coolant °F"),
            ("atf", "ATF temp °F"),
            ("battery", "Battery V"),
        ):
            tile = ttk.LabelFrame(gauges, text=title, padding=6)
            tile.pack(side="left", expand=True, fill="both", padx=3)
            var = tk.StringVar(value="—")
            self.gauge_vars[key] = var
            ttk.Label(tile, textvariable=var, font=FONT_GAUGE, anchor="center").pack(fill="x")

        small = ttk.Frame(tab)
        small.pack(fill="x", pady=(0, 8))
        self.small_vars = {}
        for key, title in (("gear", "Gear"), ("load", "Engine load %"), ("throttle", "Throttle %")):
            tile = ttk.LabelFrame(small, text=title, padding=4)
            tile.pack(side="left", expand=True, fill="both", padx=3)
            var = tk.StringVar(value="—")
            self.small_vars[key] = var
            ttk.Label(tile, textvariable=var, font=FONT_SMALL, anchor="center").pack(fill="x")

        cards = ttk.Frame(tab)
        cards.pack(fill="both", expand=True)
        cards.columnconfigure(0, weight=1)
        cards.columnconfigure(1, weight=1)

        dtc_card = ttk.LabelFrame(cards, text="Active DTCs", padding=8)
        dtc_card.grid(row=0, column=0, sticky="nsew", padx=3, pady=3)
        self.ov_dtc_var = tk.StringVar(value="Stored —  ·  Pending —  ·  Permanent —")
        ttk.Label(dtc_card, textvariable=self.ov_dtc_var, font=FONT_B).pack(anchor="w")
        self.ov_refresh_btn = ttk.Button(
            dtc_card, text="Refresh DTCs & readiness", command=self._refresh_plus_status
        )
        self.ov_refresh_btn.pack(anchor="w", pady=(6, 0))

        rd_card = ttk.LabelFrame(cards, text="I/M readiness", padding=8)
        rd_card.grid(row=0, column=1, sticky="nsew", padx=3, pady=3)
        self.ov_ready_var = tk.StringVar(value="Not read yet.")
        ttk.Label(rd_card, textvariable=self.ov_ready_var, font=FONT, wraplength=480, justify="left").pack(anchor="w")

        maint_card = ttk.LabelFrame(cards, text="Maintenance due", padding=8)
        maint_card.grid(row=1, column=0, sticky="nsew", padx=3, pady=3)
        self.ov_maint_var = tk.StringVar(value="")
        ttk.Label(maint_card, textvariable=self.ov_maint_var, font=FONT, wraplength=480, justify="left").pack(anchor="w")

        trip_card = ttk.LabelFrame(cards, text="Last trip", padding=8)
        trip_card.grid(row=1, column=1, sticky="nsew", padx=3, pady=3)
        self.ov_trip_var = tk.StringVar(value="No trips recorded.")
        ttk.Label(trip_card, textvariable=self.ov_trip_var, font=FONT, wraplength=480, justify="left").pack(anchor="w")

        hist_card = ttk.LabelFrame(cards, text="Recent DTC history", padding=8)
        hist_card.grid(row=2, column=0, columnspan=2, sticky="nsew", padx=3, pady=3)
        self.ov_hist_var = tk.StringVar(value="No DTC history yet.")
        ttk.Label(hist_card, textvariable=self.ov_hist_var, font=FONT, wraplength=980, justify="left").pack(anchor="w")

    def _refresh_plus_status(self):
        if not self.state.get("connected"):
            self.say("Connect first.")
            return
        self.worker.commands.put(("plus_status", None))

    def _update_connection_label(self):
        port = ""
        try:
            port = self.get_port_label() or ""
        except Exception:
            port = ""
        demo = str(port).upper().startswith("DEMO")
        if not self.connected:
            text = "Not connected"
        elif demo:
            text = "DEMO"
        else:
            text = "Connected"
        if self.connected:
            text += "  ·  live data running" if self.live else "  ·  live data stopped"
        self.ov_conn_var.set(text)

    def _apply_values_to_gauges(self, values):
        def pick(*keys):
            for k in keys:
                if k in values and values[k] not in (None, ""):
                    return values[k]
            return None

        self.gauge_vars["rpm"].set(_fmt(pick(0x0C, "0C", "0c"), 0))
        self.gauge_vars["speed"].set(_fmt(pick(0x0D, "0D", "0d"), 0))
        self.gauge_vars["coolant"].set(_fmt(pick(0x05, "05"), 0))
        self.gauge_vars["atf"].set(_fmt(pick(ENH_ATF_PAN), 0))
        self.gauge_vars["battery"].set(_fmt(pick(0x42, "42"), 2))
        gear = pick(ENH_GEAR)
        self.small_vars["gear"].set(_fmt(gear, 0) if gear is not None else "—")
        self.small_vars["load"].set(_fmt(pick(0x04, "04"), 0))
        self.small_vars["throttle"].set(_fmt(pick(0x11, "11"), 0))

    def _vid(self):
        try:
            return maintenance.normalize_vehicle(self.get_vehicle())
        except Exception:
            return "fj"

    def _refresh_overview_header(self):
        title, summary = VEHICLE_OVERVIEWS.get(self._vid(), VEHICLE_OVERVIEWS["fj"])
        self.ov_title_var.set(title)
        self.ov_summary_var.set(summary)

    def _refresh_overview_cards(self):
        self._refresh_overview_header()
        vid = self._vid()
        stored = self.last_dtcs.get("stored") or []
        pending = self.last_dtcs.get("pending") or []
        permanent = self.last_dtcs.get("permanent") or []
        self.ov_dtc_var.set(
            f"Stored {len(stored)}  ·  Pending {len(pending)}  ·  Permanent {len(permanent)}"
        )

        rd = self.last_readiness
        if not rd:
            self.ov_ready_var.set("Not read yet. Connect and click Refresh DTCs & readiness.")
        elif not rd.get("supported"):
            self.ov_ready_var.set(rd.get("note") or "Readiness not supported on this vehicle.")
        else:
            sc = rd.get("since_clear") or {}
            incomplete = [m["name"] for m in sc.get("monitors", []) if m.get("status") == "Incomplete"]
            ready = "yes" if sc.get("ready_for_im") else "no"
            mil = "ON" if sc.get("mil_on") else "OFF"
            text = (
                f"MIL {mil}  ·  monitors {sc.get('complete_count', 0)}/"
                f"{sc.get('supported_count', 0)} complete  ·  ready {ready}"
            )
            if incomplete:
                text += "\nIncomplete: " + ", ".join(incomplete)
            self.ov_ready_var.set(text)

        try:
            counts = maintenance.due_counts(vehicle=vid)
            odo = maintenance.load(vid).get("odometer")
            odo_txt = f"{odo} mi" if odo is not None else "odometer not set"
            self.ov_maint_var.set(
                f"{counts['overdue']} overdue  ·  {counts['due_soon']} due soon  ·  {odo_txt}"
            )
        except Exception:
            self.ov_maint_var.set("Maintenance data unavailable.")

        try:
            last = trip_log.last_trip()
            if not last:
                self.ov_trip_var.set("No trips recorded.")
            else:
                mpg = last.get("mpg")
                mpg_txt = f"{mpg:.1f} MPG" if isinstance(mpg, (int, float)) else "MPG n/a"
                self.ov_trip_var.set(
                    f"{last.get('start') or ''}  ·  {_fmt(last.get('distance_mi'), 2)} mi  ·  "
                    f"{_fmt_duration(last.get('duration_s'))}  ·  {mpg_txt}"
                )
        except Exception:
            self.ov_trip_var.set("Trip data unavailable.")

        try:
            recent = dtc_history.recent(6, vehicle=vid)
            if not recent:
                self.ov_hist_var.set(f"No DTC history yet for the {maintenance.VEHICLE_NAMES[vid]}.")
            else:
                lines = [
                    f"{r.get('timestamp', '')}  {r.get('code', '')}  "
                    f"{r.get('status') or '-'}  {r.get('description') or ''}"
                    for r in recent
                ]
                self.ov_hist_var.set("\n".join(lines))
        except Exception:
            self.ov_hist_var.set("DTC history unavailable.")

    # -------------------------------------------------------------- Maintenance
    def _build_maintenance(self):
        tab = ttk.Frame(self.notebook, padding=8)
        self.notebook.add(tab, text="Maintenance")
        self.maint_tab = tab

        self.maint_title_var = tk.StringVar(value="")
        ttk.Label(tab, textvariable=self.maint_title_var, font=FONT_TITLE).pack(anchor="w")
        self.maint_sched_note_var = tk.StringVar(value="")
        ttk.Label(tab, textvariable=self.maint_sched_note_var, font=FONT).pack(anchor="w", pady=(0, 6))

        top = ttk.Frame(tab)
        top.pack(fill="x", pady=(0, 6))
        ttk.Label(top, text="Odometer (mi)", font=FONT).pack(side="left")
        self.odo_var = tk.StringVar(value="")
        ttk.Entry(top, textvariable=self.odo_var, width=12, font=FONT).pack(side="left", padx=4)
        ttk.Button(top, text="Set", command=self._set_odometer).pack(side="left")
        self.odo_updated_var = tk.StringVar(value="")
        ttk.Label(top, textvariable=self.odo_updated_var, font=FONT).pack(side="left", padx=8)

        cols = ("item", "interval", "last", "next", "left", "status")
        self.maint_tree = ttk.Treeview(tab, columns=cols, show="headings", height=10)
        for col, title, w in (
            ("item", "Item", 280),
            ("interval", "Interval", 140),
            ("last", "Last done (mi/date)", 160),
            ("next", "Next due mi", 100),
            ("left", "Miles left", 90),
            ("status", "Status", 100),
        ):
            self.maint_tree.heading(col, text=title)
            self.maint_tree.column(col, width=w, anchor="w")
        self.maint_tree.tag_configure("overdue", background="#fecaca")
        self.maint_tree.tag_configure("duesoon", background="#fde68a")
        self.maint_tree.tag_configure("ok", background="#bbf7d0")
        self.maint_tree.tag_configure("norecord", background="#f1f5f9")
        self.maint_tree.pack(fill="both", expand=True)
        self.maint_tree.bind("<<TreeviewSelect>>", self._on_maint_select)

        self.maint_notes = tk.Text(tab, height=4, wrap="word", font=FONT, state="disabled")
        self.maint_notes.pack(fill="x", pady=(4, 6))

        form = ttk.LabelFrame(tab, text="Add service record", padding=6)
        form.pack(fill="x", pady=(0, 6))
        ttk.Label(form, text="Item").grid(row=0, column=0, sticky="w")
        self.maint_item_var = tk.StringVar()
        self.maint_item_box = ttk.Combobox(form, textvariable=self.maint_item_var, width=42, state="readonly")
        self.maint_item_box.grid(row=0, column=1, sticky="w", padx=4)
        ttk.Label(form, text="Date").grid(row=0, column=2, sticky="w")
        self.maint_date_var = tk.StringVar(value=datetime.date.today().isoformat())
        ttk.Entry(form, textvariable=self.maint_date_var, width=12).grid(row=0, column=3, padx=4)
        ttk.Label(form, text="Odometer").grid(row=0, column=4, sticky="w")
        self.maint_odo_var = tk.StringVar()
        ttk.Entry(form, textvariable=self.maint_odo_var, width=10).grid(row=0, column=5, padx=4)
        ttk.Label(form, text="Notes").grid(row=1, column=0, sticky="w", pady=(4, 0))
        self.maint_notes_var = tk.StringVar()
        ttk.Entry(form, textvariable=self.maint_notes_var, width=50).grid(
            row=1, column=1, columnspan=3, sticky="we", padx=4, pady=(4, 0)
        )
        ttk.Label(form, text="Cost").grid(row=1, column=4, sticky="w", pady=(4, 0))
        self.maint_cost_var = tk.StringVar()
        ttk.Entry(form, textvariable=self.maint_cost_var, width=10).grid(row=1, column=5, padx=4, pady=(4, 0))
        ttk.Button(form, text="Add record", command=self._add_maint_record).grid(
            row=0, column=6, rowspan=2, padx=8
        )
        self.maint_msg_var = tk.StringVar(value="")
        ttk.Label(form, textvariable=self.maint_msg_var, foreground="#b00020", font=FONT).grid(
            row=2, column=0, columnspan=7, sticky="w", pady=(4, 0)
        )

        ttk.Label(tab, text="Service history", font=FONT_B).pack(anchor="w")
        hcols = ("date", "item", "odo", "notes", "cost")
        self.hist_tree = ttk.Treeview(tab, columns=hcols, show="headings", height=6)
        for col, title, w in (
            ("date", "Date", 110),
            ("item", "Item", 260),
            ("odo", "Odometer", 90),
            ("notes", "Notes", 360),
            ("cost", "Cost", 70),
        ):
            self.hist_tree.heading(col, text=title)
            self.hist_tree.column(col, width=w, anchor="w")
        self.hist_tree.pack(fill="both", expand=True)
        ttk.Button(tab, text="Delete selected record", command=self._delete_maint_record).pack(anchor="w", pady=4)

        self._maint_item_ids = {}

    def refresh_maintenance(self):
        vid = self._vid()
        switched = self._maint_vehicle is not None and self._maint_vehicle != vid
        self._maint_vehicle = vid
        name = maintenance.VEHICLE_NAMES[vid]
        self.maint_title_var.set(f"{name} - Maintenance")
        self.maint_sched_note_var.set(maintenance.schedule_note(vid))
        data = maintenance.load(vid)
        odo = data.get("odometer")
        if switched:
            # Never carry another vehicle's odometer or item choice into this vehicle.
            self.odo_var.set("" if odo is None else str(odo))
            self.maint_odo_var.set("" if odo is None else str(odo))
            self.maint_item_var.set("")
            self.maint_msg_var.set("")
        elif odo is not None:
            self.odo_var.set(str(odo))
            if not self.maint_odo_var.get():
                self.maint_odo_var.set(str(odo))
        updated = data.get("odometer_updated") or ""
        self.odo_updated_var.set(f"updated {updated}" if updated else "")

        names = []
        self._maint_item_ids = {}
        for it in maintenance.all_items(vid):
            label = it.get("name") or it["id"]
            names.append(label)
            self._maint_item_ids[label] = it["id"]
        self.maint_item_box["values"] = names
        if self.maint_item_var.get() and self.maint_item_var.get() not in self._maint_item_ids:
            self.maint_item_var.set("")
        if names and not self.maint_item_var.get() and not switched and vid == "fj":
            self.maint_item_var.set(names[0])

        self.maint_tree.delete(*self.maint_tree.get_children())
        for row in maintenance.items_with_status(vehicle=vid):
            interval = []
            if row.get("interval_miles"):
                interval.append(f"{row['interval_miles']:,} mi")
            if row.get("interval_months"):
                interval.append(f"{row['interval_months']} mo")
            last = "—"
            if row.get("last_odometer") is not None or row.get("last_date"):
                bits = []
                if row.get("last_odometer") is not None:
                    bits.append(str(row["last_odometer"]))
                if row.get("last_date"):
                    bits.append(str(row["last_date"]))
                last = " / ".join(bits)
            self.maint_tree.insert(
                "", "end", iid=row["id"],
                values=(
                    row["name"],
                    " / ".join(interval) or "—",
                    last,
                    "—" if row.get("next_due_mi") is None else row["next_due_mi"],
                    "—" if row.get("miles_left") is None else row["miles_left"],
                    row["status"],
                ),
                tags=(STATUS_TAGS.get(row["status"], "norecord"),),
            )

        id_to_name = {it["id"]: it.get("name", it["id"]) for it in maintenance.all_items(vid)}
        self.hist_tree.delete(*self.hist_tree.get_children())
        for rec in maintenance.history(vid):
            self.hist_tree.insert(
                "", "end", iid=rec.get("id"),
                values=(
                    rec.get("date") or "",
                    id_to_name.get(rec.get("item_id"), rec.get("item_id")),
                    "" if rec.get("odometer") is None else rec.get("odometer"),
                    rec.get("notes") or "",
                    "" if rec.get("cost") is None else rec.get("cost"),
                ),
            )
        self._refresh_overview_cards()

    def _set_odometer(self):
        try:
            miles = int(str(self.odo_var.get()).replace(",", "").strip())
        except ValueError:
            messagebox.showerror("Odometer", "Enter the odometer as a whole number of miles.")
            return
        maintenance.set_odometer(miles, self._vid())
        self.maint_msg_var.set("")
        self.maint_odo_var.set(str(miles))
        self.refresh_maintenance()
        self.say(f"Odometer set to {miles} mi.")

    def _on_maint_select(self, _event=None):
        sel = self.maint_tree.selection()
        self.maint_notes.config(state="normal")
        self.maint_notes.delete("1.0", "end")
        if sel:
            item_id = sel[0]
            row = next((r for r in maintenance.items_with_status(vehicle=self._vid()) if r["id"] == item_id), None)
            if row:
                lines = [row.get("name") or item_id]
                if row.get("source_text"):
                    lines.append(row["source_text"])
                if row.get("notes"):
                    lines.append(row["notes"])
                if row.get("source"):
                    lines.append("Source: " + row["source"])
                if row.get("months_since") is not None:
                    lines.append(f"Months since last service: {row['months_since']}")
                self.maint_notes.insert("end", "\n".join(lines))
                name = row.get("name")
                if name:
                    self.maint_item_var.set(name)
        self.maint_notes.config(state="disabled")

    def _add_maint_record(self):
        label = self.maint_item_var.get()
        item_id = self._maint_item_ids.get(label)
        if not item_id:
            self.maint_msg_var.set("Select an Item from the list before adding a service record.")
            self.say("Maintenance: select an Item before adding a service record.")
            return
        self.maint_msg_var.set("")
        date = self.maint_date_var.get().strip() or datetime.date.today().isoformat()
        odo_txt = self.maint_odo_var.get().strip() or self.odo_var.get().strip()
        try:
            odo = int(odo_txt.replace(",", "")) if odo_txt else None
        except ValueError:
            messagebox.showerror("Maintenance", "Odometer must be a whole number of miles.")
            return
        cost_txt = self.maint_cost_var.get().strip()
        cost = None
        if cost_txt:
            try:
                cost = float(cost_txt)
            except ValueError:
                messagebox.showerror("Maintenance", "Cost must be a number.")
                return
        maintenance.add_record(item_id, date, odo, self.maint_notes_var.get().strip(), cost=cost,
                               vehicle=self._vid())
        self.maint_notes_var.set("")
        self.maint_cost_var.set("")
        self.refresh_maintenance()
        self.say(f"Recorded service: {label} at {odo if odo is not None else '—'} mi.")

    def _delete_maint_record(self):
        sel = self.hist_tree.selection()
        if not sel:
            return
        if not messagebox.askyesno("Delete record", "Delete the selected service record?"):
            return
        maintenance.delete_record(sel[0], self._vid())
        self.refresh_maintenance()

    # -------------------------------------------------------------------- Trips
    def _build_trips(self):
        tab = ttk.Frame(self.notebook, padding=8)
        self.notebook.add(tab, text="Trips")
        self.trips_tab = tab

        bar = ttk.Frame(tab)
        bar.pack(fill="x", pady=(0, 6))
        self.trip_start_btn = ttk.Button(bar, text="Start trip", command=self._start_trip)
        self.trip_start_btn.pack(side="left")
        self.trip_stop_btn = ttk.Button(bar, text="Stop trip", command=self._stop_trip, state="disabled")
        self.trip_stop_btn.pack(side="left", padx=4)
        ttk.Button(bar, text="Delete selected", command=self._delete_trip).pack(side="left", padx=4)
        ttk.Button(bar, text="Export CSV...", command=self._export_trips_csv).pack(side="left", padx=4)
        ttk.Button(bar, text="Export JSON...", command=self._export_trips_json).pack(side="left", padx=4)
        ttk.Button(bar, text="Import session log...", command=self._import_session).pack(side="left", padx=4)

        ttk.Label(
            tab,
            text="Live data must be running for trip samples. Disconnecting auto-stops and saves an active trip.",
            font=FONT,
        ).pack(anchor="w")

        live = ttk.LabelFrame(tab, text="Current trip", padding=6)
        live.pack(fill="x", pady=6)
        self.trip_live_var = tk.StringVar(value="Not recording.")
        ttk.Label(live, textvariable=self.trip_live_var, font=FONT_B).pack(anchor="w")

        cols = ("date", "duration", "distance", "avg", "idle", "fuel", "mpg", "method")
        self.trip_tree = ttk.Treeview(tab, columns=cols, show="headings", height=12)
        for col, title, w in (
            ("date", "Date", 170),
            ("duration", "Duration", 80),
            ("distance", "Distance", 80),
            ("avg", "Avg speed", 80),
            ("idle", "Idle", 70),
            ("fuel", "Fuel gal", 80),
            ("mpg", "MPG", 70),
            ("method", "Method", 320),
        ):
            self.trip_tree.heading(col, text=title)
            self.trip_tree.column(col, width=w, anchor="w")
        self.trip_tree.pack(fill="both", expand=True)

    def refresh_trips(self):
        self.trip_tree.delete(*self.trip_tree.get_children())
        for trip in trip_log.list_trips():
            self.trip_tree.insert(
                "", "end", iid=trip.get("id"),
                values=(
                    trip.get("start") or "",
                    _fmt_duration(trip.get("duration_s")),
                    _fmt(trip.get("distance_mi"), 2),
                    _fmt(trip.get("avg_speed_mph"), 1),
                    _fmt_duration(trip.get("idle_s")),
                    _fmt(trip.get("fuel_gal"), 3),
                    _fmt(trip.get("mpg"), 1),
                    trip.get("fuel_method") or "",
                ),
            )
        self._refresh_overview_cards()

    def _update_trip_live(self):
        if not self.trip.recording:
            self.trip_live_var.set("Not recording.")
            return
        snap = self.trip.snapshot()
        mpg = snap.get("mpg")
        mpg_txt = f"{mpg:.1f}" if isinstance(mpg, (int, float)) else "—"
        fuel = snap.get("fuel_gal")
        fuel_txt = f"{fuel:.3f} gal" if isinstance(fuel, (int, float)) else "—"
        self.trip_live_var.set(
            f"Elapsed {_fmt_duration(snap.get('duration_s'))}  ·  "
            f"{_fmt(snap.get('distance_mi'), 2)} mi  ·  "
            f"idle {_fmt_duration(snap.get('idle_s'))}  ·  "
            f"avg {_fmt(snap.get('avg_speed_mph'), 1)} mph  ·  "
            f"fuel {fuel_txt}  ·  MPG {mpg_txt}  ·  {snap.get('fuel_method')}"
        )

    def _start_trip(self):
        if not self.live:
            self.say("Start live data before recording a trip.")
        self.trip.start()
        self.trip_start_btn.configure(state="disabled")
        self.trip_stop_btn.configure(state="normal")
        self._update_trip_live()
        self.say("Trip recording started.")

    def _stop_trip(self, auto=False):
        if not self.trip.recording:
            return
        trip = self.trip.stop()
        trip_log.save_trip(trip)
        self.trip_start_btn.configure(state="normal")
        self.trip_stop_btn.configure(state="disabled")
        self._update_trip_live()
        self.refresh_trips()
        why = " (auto-stopped on disconnect)" if auto else ""
        self.say(
            f"Trip saved{why}: {_fmt(trip.get('distance_mi'), 2)} mi, "
            f"{_fmt_duration(trip.get('duration_s'))}."
        )

    def _delete_trip(self):
        sel = self.trip_tree.selection()
        if not sel:
            return
        if not messagebox.askyesno("Delete trip", "Delete the selected trip?"):
            return
        trip_log.delete_trip(sel[0])
        self.refresh_trips()

    def _export_trips_csv(self):
        path = filedialog.asksaveasfilename(
            title="Export trips CSV", defaultextension=".csv",
            filetypes=[("CSV", "*.csv"), ("All files", "*.*")],
        )
        if path:
            trip_log.export_csv(path)
            self.say(f"Exported trips CSV: {path}")

    def _export_trips_json(self):
        path = filedialog.asksaveasfilename(
            title="Export trips JSON", defaultextension=".json",
            filetypes=[("JSON", "*.json"), ("All files", "*.*")],
        )
        if path:
            trip_log.export_json(path)
            self.say(f"Exported trips JSON: {path}")

    def _import_session(self):
        path = filedialog.askopenfilename(
            title="Import recorded session log",
            filetypes=[("Session logs", "*.jsonl"), ("All files", "*.*")],
        )
        if not path:
            return
        try:
            trip = trip_log.trip_from_session_jsonl(path)
            trip_log.save_trip(trip)
        except Exception as e:
            messagebox.showerror("Import session log", str(e))
            return
        self.refresh_trips()
        self.say(
            f"Imported trip from {path}: {_fmt(trip.get('distance_mi'), 2)} mi, "
            f"{trip.get('sample_count')} samples."
        )

    # -------------------------------------------------------------- DTC History
    def _build_dtc_history(self):
        tab = ttk.Frame(self.notebook, padding=8)
        self.notebook.add(tab, text="DTC History")
        self.dtc_tab = tab

        bar = ttk.Frame(tab)
        bar.pack(fill="x", pady=(0, 6))
        ttk.Label(bar, text="Search", font=FONT).pack(side="left")
        self.dtc_query_var = tk.StringVar()
        ttk.Entry(bar, textvariable=self.dtc_query_var, width=28, font=FONT).pack(side="left", padx=4)
        ttk.Label(bar, text="Status", font=FONT).pack(side="left", padx=(8, 0))
        self.dtc_status_var = tk.StringVar(value="all")
        ttk.Combobox(
            bar, textvariable=self.dtc_status_var, width=12, state="readonly",
            values=["all", "stored", "pending", "permanent"],
        ).pack(side="left", padx=4)
        ttk.Button(bar, text="Record current codes", command=self._record_current_codes).pack(side="left", padx=8)
        ttk.Button(bar, text="Export CSV...", command=self._export_dtc_csv).pack(side="left", padx=2)
        ttk.Button(bar, text="Export JSON...", command=self._export_dtc_json).pack(side="left", padx=2)
        ttk.Button(bar, text="Delete selected", command=self._delete_dtc_entry).pack(side="left", padx=2)
        ttk.Button(bar, text="Clear history", command=self._clear_dtc_history).pack(side="left", padx=2)

        self.dtc_query_var.trace_add("write", lambda *_: self.refresh_dtc_history())
        self.dtc_status_var.trace_add("write", lambda *_: self.refresh_dtc_history())

        self.dtc_scope_var = tk.StringVar(value="")
        ttk.Label(bar, textvariable=self.dtc_scope_var, font=FONT_B).pack(side="left", padx=8)

        cols = ("timestamp", "vehicle", "code", "status", "source", "description")
        self.dtc_tree = ttk.Treeview(tab, columns=cols, show="headings", height=8)
        for col, title, w in (
            ("timestamp", "Timestamp", 180),
            ("vehicle", "Vehicle", 70),
            ("code", "Code", 80),
            ("status", "Status", 90),
            ("source", "Source", 140),
            ("description", "Description", 420),
        ):
            self.dtc_tree.heading(col, text=title)
            self.dtc_tree.column(col, width=w, anchor="w")
        self.dtc_tree.pack(fill="both", expand=True)
        self.dtc_tree.bind("<<TreeviewSelect>>", self._on_dtc_select)

        detail = ttk.LabelFrame(tab, text="Detail (reference lookup and freeze frame)", padding=6)
        detail.pack(fill="both", expand=True, pady=(6, 0))
        dtc_detail_scroll = ttk.Scrollbar(detail, orient="vertical")
        self.dtc_detail = tk.Text(detail, height=11, wrap="word", font=FONT, state="disabled",
                                 yscrollcommand=dtc_detail_scroll.set)
        dtc_detail_scroll.configure(command=self.dtc_detail.yview)
        dtc_detail_scroll.pack(side="right", fill="y")
        self.dtc_detail.pack(side="left", fill="both", expand=True)

        ttk.Label(tab, text="Per-code summary", font=FONT_B).pack(anchor="w", pady=(6, 0))
        scols = ("code", "count", "first", "last", "description")
        self.dtc_sum_tree = ttk.Treeview(tab, columns=scols, show="headings", height=5)
        for col, title, w in (
            ("code", "Code", 80),
            ("count", "Count", 60),
            ("first", "First seen", 180),
            ("last", "Last seen", 180),
            ("description", "Description", 420),
        ):
            self.dtc_sum_tree.heading(col, text=title)
            self.dtc_sum_tree.column(col, width=w, anchor="w")
        self.dtc_sum_tree.pack(fill="x")

    def refresh_dtc_history(self):
        query = self.dtc_query_var.get() if hasattr(self, "dtc_query_var") else ""
        status = self.dtc_status_var.get() if hasattr(self, "dtc_status_var") else "all"
        self.dtc_tree.delete(*self.dtc_tree.get_children())
        vid = self._vid()
        self.dtc_scope_var.set(f"Vehicle: {VEHICLE_TAGS[vid]}")
        for rec in dtc_history.search(query, vehicle=vid, status=status):
            self.dtc_tree.insert(
                "", "end", iid=rec.get("id"),
                values=(
                    rec.get("timestamp") or "",
                    VEHICLE_TAGS.get(dtc_history.entry_vehicle(rec), dtc_history.entry_vehicle(rec).upper()),
                    rec.get("code") or "",
                    rec.get("status") or "",
                    rec.get("source") or "",
                    rec.get("description") or "",
                ),
            )
        self.dtc_sum_tree.delete(*self.dtc_sum_tree.get_children())
        for row in dtc_history.summary(vehicle=vid):
            self.dtc_sum_tree.insert(
                "", "end",
                values=(
                    row.get("code"),
                    row.get("count"),
                    row.get("first_seen"),
                    row.get("last_seen"),
                    row.get("description") or "",
                ),
            )
        self._refresh_overview_cards()

    def _on_dtc_select(self, _event=None):
        sel = self.dtc_tree.selection()
        self.dtc_detail.config(state="normal")
        self.dtc_detail.delete("1.0", "end")
        if sel:
            rec = dtc_history.get_entry(sel[0])
            if rec:
                vid = rec.get("vehicle") or self.get_vehicle() or "fj"
                lines = [
                    f"{rec.get('code')}  {rec.get('status') or ''}  {rec.get('timestamp')}",
                    rec.get("description") or "",
                    "",
                ]
                text = dtc_history.detail(rec.get("code"), vid)
                lines.append(text or "No reference entry found.")
                ff = rec.get("freeze_frame")
                if ff:
                    lines.append("")
                    lines.append("Freeze frame:")
                    if isinstance(ff, dict):
                        if ff.get("dtc"):
                            lines.append(f"  Trigger DTC: {ff.get('dtc')} {ff.get('dtc_description') or ''}")
                        for r in ff.get("readings") or []:
                            lines.append(
                                f"  {r.get('name', r.get('pid'))}: {r.get('value')} {r.get('unit') or ''}".rstrip()
                            )
                        if ff.get("note") and not ff.get("readings"):
                            lines.append("  " + str(ff.get("note")))
                    else:
                        lines.append("  " + str(ff))
                self.dtc_detail.insert("end", "\n".join(lines))
        self.dtc_detail.config(state="disabled")

    def _record_current_codes(self):
        if not self.state.get("connected"):
            self.say("Connect first.")
            return
        self.worker.commands.put(("codes", None))

    def _delete_dtc_entry(self):
        sel = self.dtc_tree.selection()
        if not sel:
            return
        if not messagebox.askyesno("Delete entry", "Delete the selected DTC history entry?"):
            return
        dtc_history.delete_entry(sel[0])
        self.refresh_dtc_history()

    def _clear_dtc_history(self):
        vid = self._vid()
        name = maintenance.VEHICLE_NAMES[vid]
        if not messagebox.askyesno(
            "Clear history", f"Clear the DTC history for the {name}? This cannot be undone."
        ):
            return
        dtc_history.clear(vehicle=vid)
        self.refresh_dtc_history()
        self.say(f"DTC history cleared for the {name}.")

    def _export_dtc_csv(self):
        vid = self._vid()
        path = filedialog.asksaveasfilename(
            title="Export DTC history CSV", defaultextension=".csv",
            filetypes=[("CSV", "*.csv")],
        )
        if path:
            dtc_history.export_csv(path, vehicle=vid)
            self.say(f"Exported DTC history CSV ({maintenance.VEHICLE_NAMES[vid]}): {path}")

    def _export_dtc_json(self):
        vid = self._vid()
        path = filedialog.asksaveasfilename(
            title="Export DTC history JSON", defaultextension=".json",
            filetypes=[("JSON", "*.json")],
        )
        if path:
            dtc_history.export_json(path, vehicle=vid)
            self.say(f"Exported DTC history JSON ({maintenance.VEHICLE_NAMES[vid]}): {path}")

    def _ingest_dtc_buckets(self, dtcs, source, freeze_frame=None):
        if not isinstance(dtcs, dict):
            return
        vehicle = self.get_vehicle()
        for bucket in ("stored", "pending", "permanent"):
            items = dtcs.get(bucket) or []
            codes = []
            for item in items:
                if isinstance(item, dict):
                    codes.append(item)
                else:
                    codes.append(item)
            if codes:
                dtc_history.record_codes(
                    codes, vehicle, source, status=bucket, freeze_frame=freeze_frame
                )
        self.last_dtcs = {
            "stored": list(dtcs.get("stored") or []),
            "pending": list(dtcs.get("pending") or []),
            "permanent": list(dtcs.get("permanent") or []),
        }

    # ------------------------------------------------------------------- hooks
    @_safe
    def on_values(self, values):
        values = values or {}
        # Each poll only carries the PIDs that answered; keep the last good value per PID.
        merged = dict(self.last_values)
        merged.update({k: v for k, v in values.items() if v not in (None, "")})
        self.last_values = merged
        self._apply_values_to_gauges(merged)
        if self.trip.recording:
            self.trip.add_sample(values)
            self._update_trip_live()

    @_safe
    def on_connected(self, connected):
        self.connected = bool(connected)
        if not connected:
            self.live = False
            if self.trip.recording:
                self._stop_trip(auto=True)
            for var in list(self.gauge_vars.values()) + list(self.small_vars.values()):
                var.set("—")
            self.last_values = {}
        self._update_connection_label()
        st = "normal" if connected else "disabled"
        self.ov_refresh_btn.configure(state=st)

    @_safe
    def on_live(self, live):
        self.live = bool(live)
        self._update_connection_label()

    def _freeze_for_history(self):
        ff = self.last_freeze
        if isinstance(ff, dict) and ff.get("dtc"):
            return ff
        return None

    @_safe
    def on_dtc_read(self, codes):
        dtc_history.record_codes(codes or [], self.get_vehicle(), "Read fault codes",
                                freeze_frame=self._freeze_for_history())
        self.refresh_dtc_history()

    @_safe
    def on_health_check(self, report):
        report = report or {}
        ff = report.get("freeze_frame")
        self.last_freeze = ff
        self._ingest_dtc_buckets(report.get("dtcs") or {}, "Health Check", freeze_frame=ff)
        if report.get("readiness"):
            self.last_readiness = report.get("readiness")
        self.refresh_dtc_history()
        self._refresh_overview_cards()

    @_safe
    def on_readiness(self, rd):
        self.last_readiness = rd
        self._refresh_overview_cards()

    @_safe
    def on_freeze_frame(self, ff):
        self.last_freeze = ff

    @_safe
    def on_plus_status(self, payload):
        payload = payload or {}
        if payload.get("dtcs"):
            self._ingest_dtc_buckets(payload.get("dtcs") or {}, "Overview refresh")
        if payload.get("readiness"):
            self.last_readiness = payload.get("readiness")
        self.refresh_dtc_history()
        self._refresh_overview_cards()

    @_safe
    def on_vehicle_changed(self, vid):
        # Live DTC/readiness/freeze results belong to the previously selected vehicle.
        self.last_dtcs = {"stored": [], "pending": [], "permanent": []}
        self.last_readiness = None
        self.last_freeze = None
        self.refresh_maintenance()
        self.refresh_dtc_history()
        try:
            self.dtc_detail.config(state="normal")
            self.dtc_detail.delete("1.0", "end")
            self.dtc_detail.config(state="disabled")
        except Exception:
            pass
        self._refresh_overview_cards()
        self._update_connection_label()
