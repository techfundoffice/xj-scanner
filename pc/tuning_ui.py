"""Tkinter Tuning tab: virtual FJ Cruiser calibration editor (simulation only)."""

from __future__ import annotations

import copy
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import virtual_tuning as vt

FJ_ONLY_NOTICE = (
    "Virtual Tuning is only available for the 2012 Toyota FJ Cruiser (1GR-FE / A750F)."
)
ALWAYS_CLEAR = (
    "VIRTUAL ECU simulation only (representative values, not Toyota factory data). "
    "Real-ECU flashing requires VF Tuner (OVTune) WiFlash with a verified Primary "
    "Calibration ID (HP Tuners does not support 2010+ FJ PCM)."
)
BANNER_BG = "#fff3cd"
BANNER_FG = "#664d03"
BADGE_GREEN = "#198754"
BADGE_RED = "#b02a37"
MODIFIED_BG = "#dbeafe"
CELL_BG = "#ffffff"
LOCKED_BG = "#f3f4f6"
STOCK_LINE = "#94a3b8"
ROW_COLORS = ("#1d4ed8", "#b45309", "#047857", "#be123c", "#7c3aed", "#0f766e", "#0369a1")
CATEGORY_PREFIX = {
    "Transmission": "Trans",
    "Engine & Chassis": "Engine",
}
FINAL_DRIVE_CHOICES = ("3.73", "4.10", "4.56", "4.88")


def _pick_mono_font():
    try:
        from tkinter import font as tkfont
        fams = set(tkfont.families())
        for name in (
            "Consolas", "DejaVu Sans Mono", "Liberation Mono", "Ubuntu Mono",
            "Menlo", "Courier New", "TkFixedFont",
        ):
            if name in fams:
                return (name, 9)
    except Exception:
        pass
    return ("TkFixedFont", 9)


def _fmt_num(value) -> str:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return "" if value is None else str(value)
    if abs(num - round(num)) < 1e-9:
        return str(int(round(num)))
    text = f"{num:.3f}".rstrip("0").rstrip(".")
    return text


def _x_header(value) -> str:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return str(value)
    if abs(num - round(num)) < 1e-9:
        return str(int(round(num)))
    return _fmt_num(num)


class _Tooltip:
    def __init__(self, widget, text_fn):
        self.widget = widget
        self.text_fn = text_fn
        self.tip = None
        widget.bind("<Enter>", self._show, add="+")
        widget.bind("<Leave>", self._hide, add="+")

    def _show(self, _event=None):
        text = self.text_fn() if callable(self.text_fn) else str(self.text_fn or "")
        if not text:
            return
        self._hide()
        x = self.widget.winfo_rootx() + 12
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 4
        self.tip = tw = tk.Toplevel(self.widget)
        tw.wm_overrideredirect(True)
        tw.wm_geometry(f"+{x}+{y}")
        tk.Label(
            tw, text=text, justify="left", background="#111827", foreground="#f9fafb",
            relief="solid", borderwidth=1, padx=6, pady=3, font=("Segoe UI", 8),
        ).pack()

    def _hide(self, _event=None):
        if self.tip is not None:
            try:
                self.tip.destroy()
            except tk.TclError:
                pass
            self.tip = None


class TuningPanel(ttk.Frame):
    """FJ virtual-tuning workspace. Inactive for XJ and TRX."""

    def __init__(self, parent, get_vehicle, get_port, say=None, config_path=None, ecu=None):
        super().__init__(parent, padding=4)
        self.get_vehicle = get_vehicle or (lambda: "fj")
        self.get_port = get_port or (lambda: "DEMO")
        self.say = say or (lambda _m: None)
        self.config_path = config_path
        self.auth = vt.TuningAuth(config_path=config_path, experimental_mode=True)
        self.ecu = ecu if ecu is not None else vt.VirtualFJEcu()
        self.definitions = self.ecu.definitions
        self.working_calibration = self.ecu.read_calibration()
        self.current_map_key = vt.MAP_KEYS[0]
        self._cell_vars = {}
        self._cell_entries = {}
        self._map_labels = []
        self._map_label_to_key = {}
        self._building_table = False
        self._syncing_fields = False
        self._graph_after = None
        self._last_flash_result = None
        self.mono = _pick_mono_font()

        self.notice_frame = ttk.Frame(self)
        ttk.Label(
            self.notice_frame,
            text=FJ_ONLY_NOTICE,
            wraplength=720,
            justify="center",
            font=("Segoe UI", 12),
        ).pack(expand=True, pady=40)

        self.fj_frame = ttk.Frame(self)
        self._build_fj_ui()
        self.refresh_vehicle()

    # -- public helpers -------------------------------------------------------
    def refresh_vehicle(self):
        vid = ""
        try:
            vid = str(self.get_vehicle() or "").strip().lower()
        except Exception:
            vid = ""
        if vid == "fj":
            self.notice_frame.pack_forget()
            if not self.fj_frame.winfo_ismapped():
                self.fj_frame.pack(fill="both", expand=True)
            self._refresh_all()
        else:
            self.fj_frame.pack_forget()
            if not self.notice_frame.winfo_ismapped():
                self.notice_frame.pack(fill="both", expand=True)

    def select_map(self, map_key: str):
        key = str(map_key or "").strip()
        if key not in vt.MAP_KEYS:
            raise vt.TuningValidationError(f"Unknown map {map_key!r}.")
        self.current_map_key = key
        label = self._friendly_map_label(key)
        self.map_var.set(label)
        self._rebuild_table()
        self._redraw_graph()
        self._refresh_diff_summary()

    def set_cell_value(self, map_key: str, row_name: str, col_idx: int, value: float):
        if not self.auth.is_unlocked:
            raise vt.TuningLockedError("Virtual tuning is locked. Unlock with the tuning password first.")
        key = str(map_key)
        if key not in vt.MAP_KEYS:
            raise vt.TuningValidationError(f"Unknown map {map_key!r}.")
        try:
            numeric = float(value)
        except (TypeError, ValueError) as exc:
            raise vt.TuningValidationError(f"Cell value must be a float, got {value!r}.") from exc
        maps = self.working_calibration.setdefault("maps", {})
        block = maps.get(key)
        if not isinstance(block, dict):
            raise vt.TuningValidationError(f"Working calibration is missing map {key}.")
        rows = block.setdefault("rows", {})
        values = rows.get(row_name)
        if not isinstance(values, list):
            raise vt.TuningValidationError(f"Unknown row {row_name!r} on map {key}.")
        idx = int(col_idx)
        if idx < 0 or idx >= len(values):
            raise vt.TuningValidationError(f"Column index {idx} is out of range for {key}.{row_name}.")
        values[idx] = numeric
        if self.current_map_key != key:
            self.select_map(key)
        else:
            self._sync_table_from_working()
            self._redraw_graph()
            self._refresh_diff_summary()

    def apply_to_ecu(self):
        self._sync_fields_into_working()
        port = self._normalized_port()
        self._append_log(f"Apply to Virtual ECU requested (port {port}).")
        try:
            backend = vt.get_flash_backend(port, self.ecu)
            result = backend.flash_and_verify(self.working_calibration, self.auth)
        except vt.RealEcuBlockedError as exc:
            msg = str(exc)
            self._append_log(msg)
            self.say(msg)
            self._set_status(msg)
            try:
                messagebox.showerror("Real ECU flash blocked", msg)
            except tk.TclError:
                pass
            return None
        except (vt.TuningLockedError, vt.TuningValidationError, vt.TuningError) as exc:
            msg = str(exc)
            self._append_log(msg)
            self.say(msg)
            self._set_status(msg)
            try:
                messagebox.showerror("Apply failed", msg)
            except tk.TclError:
                pass
            return None
        self._last_flash_result = result
        self._log_programming_session(result)
        self.working_calibration = self.ecu.read_calibration()
        self._refresh_all()
        summary = (
            f"{result.message} Revision {result.revision}; "
            f"checksum {result.checksum_readback[:16]}…"
        )
        self.say(summary)
        self._set_status(summary)
        return result

    def recommend_for_tires(self):
        self._sync_fields_into_working()
        try:
            adjusted, summary = vt.recommend_tire_shift_adjustments(
                self.working_calibration, self.definitions
            )
        except (TypeError, ValueError, vt.TuningError) as exc:
            msg = f"Tire recommendation failed: {exc}"
            self.say(msg)
            self._set_status(msg)
            return None
        self.working_calibration = adjusted
        self._load_fields_from_working()
        self._rebuild_table()
        self._redraw_graph()
        self._refresh_diff_summary()
        self._append_log(summary)
        self.say(summary)
        self._set_status(summary)
        return adjusted, summary

    def set_experimental_mode(self, enabled: bool):
        enabled = bool(enabled)
        self.experimental_var.set(enabled)
        self._apply_experimental_mode(enabled)

    # -- layout ---------------------------------------------------------------
    def _build_fj_ui(self):
        self.banner_wrap = tk.Frame(self.fj_frame, background=BANNER_BG, padx=8, pady=6)
        self.banner_wrap.pack(fill="x")
        self.banner_header = tk.Label(
            self.banner_wrap,
            text="VIRTUAL TUNING — SIMULATION ONLY",
            background=BANNER_BG,
            foreground=BANNER_FG,
            font=("Segoe UI", 11, "bold"),
            anchor="w",
            justify="left",
        )
        self.banner_header.pack(fill="x")
        self.banner_label = tk.Label(
            self.banner_wrap,
            text="",
            background=BANNER_BG,
            foreground=BANNER_FG,
            font=("Segoe UI", 9),
            anchor="w",
            justify="left",
            wraplength=980,
        )
        self.banner_label.pack(fill="x")
        self.banner_wrap.bind("<Configure>", self._on_banner_configure)

        self._build_security_bar()
        self._build_drivetrain_bar()
        self._build_workspace()
        self._load_fields_from_working()
        self._refresh_banner_and_badge()
        self._refresh_lock_state()

    def _build_security_bar(self):
        bar = ttk.LabelFrame(self.fj_frame, text="Security / Mode Control", padding=6)
        bar.pack(fill="x", pady=(6, 0))

        self.badge_var = tk.StringVar(value="EXPERIMENTAL UNLOCKED")
        self.badge_label = tk.Label(
            bar, textvariable=self.badge_var, background=BADGE_GREEN, foreground="#ffffff",
            font=("Segoe UI", 9, "bold"), padx=8, pady=2,
        )
        self.badge_label.grid(row=0, column=0, sticky="w", padx=(0, 8))

        self.experimental_var = tk.BooleanVar(value=True)
        self.experimental_check = ttk.Checkbutton(
            bar,
            text="Experimental Test Vehicle (Unlock All)",
            variable=self.experimental_var,
            command=self._on_experimental_toggled,
        )
        self.experimental_check.grid(row=0, column=1, sticky="w")

        ttk.Label(bar, text="Password").grid(row=0, column=2, sticky="e", padx=(12, 4))
        self.password_var = tk.StringVar()
        self.password_entry = ttk.Entry(bar, textvariable=self.password_var, show="*", width=16)
        self.password_entry.grid(row=0, column=3, sticky="w")
        self.password_entry.bind("<Return>", lambda _e: self._unlock_or_set_password())
        self.unlock_btn = ttk.Button(bar, text="Unlock / Set Password", command=self._unlock_or_set_password)
        self.unlock_btn.grid(row=0, column=4, sticky="w", padx=4)
        self.lock_btn = ttk.Button(bar, text="Lock", command=self._lock_session)
        self.lock_btn.grid(row=0, column=5, sticky="w")

        ttk.Label(bar, text="Primary Cal ID (VF Tuner):").grid(
            row=1, column=0, columnspan=2, sticky="w", pady=(6, 0)
        )
        self.cal_id_var = tk.StringVar()
        self.cal_id_entry = ttk.Entry(bar, textvariable=self.cal_id_var, width=18)
        self.cal_id_entry.grid(row=1, column=2, columnspan=2, sticky="w", pady=(6, 0))
        self.cal_id_entry.bind("<FocusOut>", lambda _e: self._on_cal_id_changed())
        self.cal_id_entry.bind("<Return>", lambda _e: self._on_cal_id_changed())
        ttk.Label(
            bar, text="Verify on VF Tuner selector before real flash", foreground="#555",
        ).grid(row=1, column=4, columnspan=2, sticky="w", padx=6, pady=(6, 0))
        bar.columnconfigure(1, weight=1)

    def _build_drivetrain_bar(self):
        box = ttk.LabelFrame(
            self.fj_frame,
            text="Drivetrain & Speedometer Calibration (295/75R17 + 3.73 Default)",
            padding=6,
        )
        box.pack(fill="x", pady=(6, 0))

        ttk.Label(box, text="Tire Size").grid(row=0, column=0, sticky="w")
        self.tire_var = tk.StringVar(value="295/75R17")
        self.tire_entry = ttk.Entry(box, textvariable=self.tire_var, width=14)
        self.tire_entry.grid(row=0, column=1, sticky="w", padx=4)
        self.tire_entry.bind("<FocusOut>", lambda _e: self._on_drivetrain_changed())
        self.tire_entry.bind("<Return>", lambda _e: self._on_drivetrain_changed())

        ttk.Label(box, text="Final Drive").grid(row=0, column=2, sticky="w", padx=(10, 0))
        self.fd_var = tk.StringVar(value="3.73")
        self.fd_box = ttk.Combobox(
            box, textvariable=self.fd_var, width=8, values=list(FINAL_DRIVE_CHOICES),
        )
        self.fd_box.grid(row=0, column=3, sticky="w", padx=4)
        self.fd_box.bind("<<ComboboxSelected>>", lambda _e: self._on_drivetrain_changed())
        self.fd_box.bind("<FocusOut>", lambda _e: self._on_drivetrain_changed())
        self.fd_box.bind("<Return>", lambda _e: self._on_drivetrain_changed())

        self.recommend_btn = ttk.Button(
            box, text="Recommend Shift Adjustments", command=self.recommend_for_tires,
        )
        self.recommend_btn.grid(row=0, column=4, sticky="w", padx=(10, 0))

        self.metrics_var = tk.StringVar(value="")
        self.metrics_label = ttk.Label(box, textvariable=self.metrics_var, wraplength=980, justify="left")
        self.metrics_label.grid(row=1, column=0, columnspan=5, sticky="we", pady=(6, 0))
        box.columnconfigure(4, weight=1)
        box.bind("<Configure>", self._on_metrics_configure)

    def _build_workspace(self):
        pane = ttk.PanedWindow(self.fj_frame, orient="horizontal")
        pane.pack(fill="both", expand=True, pady=(6, 0))

        left = ttk.Frame(pane, padding=(0, 0, 4, 0))
        right = ttk.Frame(pane, padding=(4, 0, 0, 0))
        pane.add(left, weight=68)
        pane.add(right, weight=32)

        selector = ttk.Frame(left)
        selector.pack(fill="x")
        ttk.Label(selector, text="Map").pack(side="left")
        self.map_var = tk.StringVar()
        self._map_labels = [self._friendly_map_label(key) for key in vt.MAP_KEYS]
        self._map_label_to_key = {self._friendly_map_label(key): key for key in vt.MAP_KEYS}
        self.map_box = ttk.Combobox(
            selector, textvariable=self.map_var, state="readonly", width=28, values=self._map_labels,
        )
        self.map_box.pack(side="left", padx=4)
        self.map_box.bind("<<ComboboxSelected>>", self._on_map_selected)
        self.map_var.set(self._map_labels[0])

        ttk.Label(selector, text="Rev RPM").pack(side="left", padx=(8, 0))
        rev_spec = (self.definitions.get("limiters") or {}).get("rev_limiter_rpm") or {}
        self.rev_var = tk.StringVar(value=str(int(rev_spec.get("stock") or 5600)))
        self.rev_spin = ttk.Spinbox(
            selector, textvariable=self.rev_var, width=7,
            from_=float(rev_spec.get("min") or 4500),
            to=float(rev_spec.get("max") or 6500),
            increment=float(rev_spec.get("step") or 50),
            command=self._on_limiter_changed,
        )
        self.rev_spin.pack(side="left", padx=4)
        self.rev_spin.bind("<FocusOut>", lambda _e: self._on_limiter_changed())
        self.rev_spin.bind("<Return>", lambda _e: self._on_limiter_changed())

        ttk.Label(selector, text="Speed mph").pack(side="left", padx=(6, 0))
        spd_spec = (self.definitions.get("limiters") or {}).get("speed_limiter_mph") or {}
        self.speed_var = tk.StringVar(value=str(int(spd_spec.get("stock") or 112)))
        self.speed_spin = ttk.Spinbox(
            selector, textvariable=self.speed_var, width=6,
            from_=float(spd_spec.get("min") or 60),
            to=float(spd_spec.get("max") or 130),
            increment=float(spd_spec.get("step") or 1),
            command=self._on_limiter_changed,
        )
        self.speed_spin.pack(side="left", padx=4)
        self.speed_spin.bind("<FocusOut>", lambda _e: self._on_limiter_changed())
        self.speed_spin.bind("<Return>", lambda _e: self._on_limiter_changed())

        table_wrap = ttk.Frame(left)
        table_wrap.pack(fill="x", pady=(6, 0))
        self.table_canvas = tk.Canvas(table_wrap, highlightthickness=0, height=136)
        table_scroll_y = ttk.Scrollbar(table_wrap, orient="vertical", command=self.table_canvas.yview)
        table_scroll_x = ttk.Scrollbar(table_wrap, orient="horizontal", command=self.table_canvas.xview)
        self.table_canvas.configure(yscrollcommand=table_scroll_y.set, xscrollcommand=table_scroll_x.set)
        table_scroll_y.pack(side="right", fill="y")
        table_scroll_x.pack(side="bottom", fill="x")
        self.table_canvas.pack(side="left", fill="both", expand=True)
        self.table_frame = ttk.Frame(self.table_canvas)
        self._table_window = self.table_canvas.create_window((0, 0), window=self.table_frame, anchor="nw")
        self.table_frame.bind("<Configure>", self._on_table_configure)

        self.diff_var = tk.StringVar(value="Modified cells: 0")
        ttk.Label(left, textvariable=self.diff_var, wraplength=760, justify="left").pack(
            fill="x", pady=(4, 0)
        )

        actions = ttk.Frame(left)
        actions.pack(side="bottom", fill="x", pady=(6, 2))

        graph_box = ttk.LabelFrame(left, text="Live Curve Graph", padding=4)
        graph_box.pack(fill="both", expand=True, pady=(4, 0))
        self.graph = tk.Canvas(graph_box, height=180, background="#ffffff", highlightthickness=1,
                               highlightbackground="#d1d5db")
        self.graph.pack(fill="both", expand=True)
        self.graph.bind("<Configure>", self._on_graph_configure)
        ttk.Button(actions, text="Apply to Virtual ECU", command=self.apply_to_ecu).pack(side="left")
        ttk.Button(actions, text="Read Back ECU", command=self.read_back_ecu).pack(side="left", padx=4)
        ttk.Button(actions, text="Reset to Stock", command=self.reset_to_stock).pack(side="left")
        ttk.Button(actions, text="Save Profile (JSON)", command=self.save_profile).pack(side="left", padx=4)
        ttk.Button(actions, text="Load Profile (JSON)", command=self.load_profile).pack(side="left")
        self.ecu_status_var = tk.StringVar(value="")
        ttk.Label(actions, textvariable=self.ecu_status_var).pack(side="left", padx=8)

        notebook = ttk.Notebook(right)
        notebook.pack(fill="both", expand=True)
        log_tab = ttk.Frame(notebook, padding=4)
        ref_tab = ttk.Frame(notebook, padding=4)
        notebook.add(log_tab, text="UDS Session & Diff Log")
        notebook.add(ref_tab, text="Reference & Manuals")

        self.log_text = tk.Text(
            log_tab, wrap="word", font=self.mono, height=18, background="#f8fafc",
            relief="solid", borderwidth=1,
        )
        log_scroll = ttk.Scrollbar(log_tab, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=log_scroll.set)
        log_scroll.pack(side="right", fill="y")
        self.log_text.pack(side="left", fill="both", expand=True)
        self.log_text.configure(state="disabled")

        self.ref_text = tk.Text(
            ref_tab, wrap="word", font=("Segoe UI", 9), height=12, background="#f8fafc",
            relief="solid", borderwidth=1,
        )
        ref_scroll = ttk.Scrollbar(ref_tab, orient="vertical", command=self.ref_text.yview)
        self.ref_text.configure(yscrollcommand=ref_scroll.set)
        search_row = ttk.Frame(ref_tab)
        search_row.pack(fill="x", pady=(0, 4))
        ttk.Label(search_row, text="Search").pack(side="left")
        self.manual_query_var = tk.StringVar(value="A750F shift")
        self.manual_query_entry = ttk.Entry(search_row, textvariable=self.manual_query_var, width=22)
        self.manual_query_entry.pack(side="left", padx=4, fill="x", expand=True)
        self.manual_query_entry.bind("<Return>", lambda _e: self.search_manuals())
        ttk.Button(search_row, text="Search Manuals", command=self.search_manuals).pack(side="left")
        ref_scroll.pack(side="right", fill="y")
        self.ref_text.pack(side="left", fill="both", expand=True)
        self._populate_reference()

        self.status_var = tk.StringVar(value="")
        ttk.Label(self.fj_frame, textvariable=self.status_var, foreground="#374151").pack(
            fill="x", pady=(4, 0)
        )

    # -- event handlers -------------------------------------------------------
    def _on_banner_configure(self, event):
        width = max(240, int(event.width) - 20)
        self.banner_label.configure(wraplength=width)
        self.banner_header.configure(wraplength=width)

    def _on_metrics_configure(self, event):
        self.metrics_label.configure(wraplength=max(240, int(event.width) - 16))

    def _on_table_configure(self, _event=None):
        self.table_canvas.configure(scrollregion=self.table_canvas.bbox("all"))

    def _on_graph_configure(self, _event=None):
        if self._graph_after is not None:
            try:
                self.after_cancel(self._graph_after)
            except tk.TclError:
                pass
        self._graph_after = self.after(30, self._redraw_graph)

    def _on_map_selected(self, _event=None):
        label = self.map_var.get()
        key = self._map_label_to_key.get(label)
        if key:
            self.current_map_key = key
            self._rebuild_table()
            self._redraw_graph()
            self._refresh_diff_summary()

    def _on_experimental_toggled(self):
        self._apply_experimental_mode(bool(self.experimental_var.get()))

    def _apply_experimental_mode(self, enabled: bool):
        self.auth.experimental_mode = bool(enabled)
        if enabled:
            self._append_log("Experimental Test Vehicle mode ON — all virtual maps unlocked.")
            self.say("Experimental Test Vehicle mode ON — virtual editing unlocked.")
        else:
            self.auth.lock()
            self._append_log("Experimental Test Vehicle mode OFF — PBKDF2 password lock engaged.")
            self.say("Experimental Test Vehicle mode OFF — password lock engaged.")
        self.password_var.set("")
        self._refresh_banner_and_badge()
        self._refresh_lock_state()
        self._rebuild_table()

    def _unlock_or_set_password(self):
        password = self.password_var.get()
        self.password_var.set("")
        try:
            if not self.auth.is_password_set():
                self.auth.set_password(password)
                msg = "Tuning password set and session unlocked."
            elif self.auth.unlock(password):
                msg = "Virtual tuning session unlocked."
            else:
                msg = "Unlock failed: incorrect password."
                self.say(msg)
                self._set_status(msg)
                self._refresh_banner_and_badge()
                self._refresh_lock_state()
                self._rebuild_table()
                return
        except vt.TuningValidationError as exc:
            msg = str(exc)
            self.say(msg)
            self._set_status(msg)
            return
        finally:
            password = ""
        self.say(msg)
        self._set_status(msg)
        self._append_log(msg)
        self._refresh_banner_and_badge()
        self._refresh_lock_state()
        self._rebuild_table()

    def _lock_session(self):
        self.auth.lock()
        self.password_var.set("")
        msg = "Virtual tuning session locked."
        self.say(msg)
        self._set_status(msg)
        self._append_log(msg)
        self._refresh_banner_and_badge()
        self._refresh_lock_state()
        self._rebuild_table()

    def _on_cal_id_changed(self):
        if self._syncing_fields:
            return
        drivetrain = self.working_calibration.setdefault("drivetrain", {})
        drivetrain["primary_calibration_id"] = self.cal_id_var.get().strip()
        self._refresh_diff_summary()

    def _on_drivetrain_changed(self):
        if self._syncing_fields:
            return
        self._sync_fields_into_working()
        self._refresh_metrics()
        self._refresh_diff_summary()

    def _on_limiter_changed(self):
        if self._syncing_fields:
            return
        if not self.auth.is_unlocked:
            self._load_fields_from_working()
            return
        limiters = self.working_calibration.setdefault("limiters", {})
        try:
            rev = float(self.rev_var.get())
            spd = float(self.speed_var.get())
        except (TypeError, ValueError):
            self._load_fields_from_working()
            return
        self._set_limiter_value(limiters, "rev_limiter_rpm", rev)
        self._set_limiter_value(limiters, "speed_limiter_mph", spd)
        self._refresh_diff_summary()

    def _on_cell_commit(self, row_name, col_idx, _event=None):
        if self._building_table:
            return
        if not self.auth.is_unlocked:
            self._sync_table_from_working()
            return
        var = self._cell_vars.get((row_name, col_idx))
        if var is None:
            return
        raw = var.get().strip()
        try:
            numeric = float(raw)
        except (TypeError, ValueError):
            self._sync_table_from_working()
            self._set_status(f"Invalid number in {row_name} column {col_idx}: {raw!r}")
            return
        block = ((self.working_calibration.get("maps") or {}).get(self.current_map_key) or {})
        rows = block.get("rows") or {}
        values = rows.get(row_name)
        if not isinstance(values, list) or col_idx >= len(values):
            return
        spec = (self.definitions.get("maps") or {}).get(self.current_map_key) or {}
        lo = spec.get("min")
        hi = spec.get("max")
        try:
            if lo is not None and numeric < float(lo):
                raise ValueError(f"below min {lo}")
            if hi is not None and numeric > float(hi):
                raise ValueError(f"above max {hi}")
        except ValueError as exc:
            self._sync_table_from_working()
            self._set_status(f"{self.current_map_key}.{row_name}[{col_idx}] {exc}")
            return
        values[col_idx] = numeric
        var.set(_fmt_num(numeric))
        self._paint_cell(row_name, col_idx)
        self._redraw_graph()
        self._refresh_diff_summary()

    # -- actions --------------------------------------------------------------
    def read_back_ecu(self):
        cal = self.ecu.read_calibration()
        checksum = self.ecu.checksum(cal)
        msg = (
            f"Read back virtual ECU revision {self.ecu.revision}; "
            f"checksum {checksum[:16]}…; calibration {self.ecu.calibration_id}."
        )
        self._append_log(msg)
        self.say(msg)
        self._set_status(msg)
        self.ecu_status_var.set(f"Rev {self.ecu.revision}  {checksum[:12]}")
        return cal

    def reset_to_stock(self):
        if not self.auth.is_unlocked:
            msg = "Virtual tuning is locked. Unlock with the tuning password first."
            self.say(msg)
            self._set_status(msg)
            return
        # Reset restores the factory representative MAPS/limiters only. The configured
        # drivetrain (tire size, final drive, cal ID) is the vehicle setup shown in the
        # "295/75R17 + 3.73 Default" heading, so keep it.
        self._sync_fields_into_working()
        kept_drivetrain = copy.deepcopy(self.working_calibration.get("drivetrain") or {})
        self.working_calibration = copy.deepcopy(self.ecu.stock_calibration)
        if kept_drivetrain:
            self.working_calibration["drivetrain"] = kept_drivetrain
        self._load_fields_from_working()
        self._rebuild_table()
        self._redraw_graph()
        self._refresh_diff_summary()
        tire_now = str((self.working_calibration.get("drivetrain") or {}).get("tire_size") or "")
        msg = ("Working calibration maps reset to stock representative maps"
               + (f" (tire {tire_now} and axle kept)." if tire_now else "."))
        self.say(msg)
        self._set_status(msg)
        self._append_log(msg)

    def save_profile(self):
        self._sync_fields_into_working()
        path = filedialog.asksaveasfilename(
            title="Save virtual tuning profile",
            defaultextension=".json",
            filetypes=[("JSON profiles", "*.json"), ("All files", "*.*")],
        )
        if not path:
            return
        try:
            out = self.ecu.export_profile(path, self.working_calibration)
        except (vt.TuningValidationError, OSError) as exc:
            msg = f"Save failed: {exc}"
            self.say(msg)
            self._set_status(msg)
            try:
                messagebox.showerror("Save Profile", msg)
            except tk.TclError:
                pass
            return
        msg = f"Saved virtual tuning profile to {out}"
        self.say(msg)
        self._set_status(msg)
        self._append_log(msg)

    def load_profile(self):
        if not self.auth.is_unlocked:
            msg = "Virtual tuning is locked. Unlock with the tuning password first."
            self.say(msg)
            self._set_status(msg)
            return
        path = filedialog.askopenfilename(
            title="Load virtual tuning profile",
            filetypes=[("JSON profiles", "*.json"), ("All files", "*.*")],
        )
        if not path:
            return
        try:
            imported = self.ecu.import_profile(path)
        except (vt.TuningValidationError, OSError) as exc:
            msg = f"Load failed: {exc}"
            self.say(msg)
            self._set_status(msg)
            try:
                messagebox.showerror("Load Profile", msg)
            except tk.TclError:
                pass
            return
        self.working_calibration = copy.deepcopy(imported["calibration"])
        self._load_fields_from_working()
        self._show_tire_from_working()
        self._rebuild_table()
        self._redraw_graph()
        self._refresh_diff_summary()
        msg = f"Loaded profile {imported.get('name')!r} from {imported.get('path')}"
        self.say(msg)
        self._set_status(msg)
        self._append_log(msg)

    def search_manuals(self):
        query = self.manual_query_var.get().strip()
        self.ref_text.configure(state="normal")
        self.ref_text.delete("1.0", "end")
        self._insert_reference_summary()
        self.ref_text.insert("end", "\nManual search\n", "heading")
        if not query:
            self.ref_text.insert("end", "Enter a search query.\n")
            self.ref_text.configure(state="disabled")
            return
        try:
            import manuals_index
            hits = manuals_index.search(query, limit=5) or []
        except Exception as exc:
            self.ref_text.insert("end", f"Manuals index unavailable: {exc}\n")
            self.ref_text.configure(state="disabled")
            return
        if not hits:
            self.ref_text.insert("end", f"No manual hits for {query!r}.\n")
        for hit in hits:
            title = hit.get("title") or hit.get("doc_id") or "Manual"
            page = hit.get("page")
            excerpt = (hit.get("text") or "").strip().replace("\n", " ")
            if len(excerpt) > 420:
                excerpt = excerpt[:417] + "..."
            self.ref_text.insert("end", f"\n{title}  p.{page}\n", "hit")
            self.ref_text.insert("end", excerpt + "\n")
        self.ref_text.configure(state="disabled")

    # -- refresh helpers ------------------------------------------------------
    def _refresh_all(self):
        self._load_fields_from_working()
        self._refresh_banner_and_badge()
        self._refresh_lock_state()
        self._rebuild_table()
        self._redraw_graph()
        self._refresh_diff_summary()
        checksum = self.ecu.checksum(self.ecu.current_calibration)
        self.ecu_status_var.set(f"Rev {self.ecu.revision}  {checksum[:12]}")

    def _refresh_banner_and_badge(self):
        experimental = bool(self.auth.experimental_mode)
        banner = vt.EXPERIMENTAL_BANNER if experimental else vt.VIRTUAL_BANNER
        self.banner_header.configure(
            text="EXPERIMENTAL TEST VEHICLE MODE" if experimental else "VIRTUAL TUNING — SIMULATION ONLY"
        )
        self.banner_label.configure(text=f"{banner} {ALWAYS_CLEAR}")
        if experimental:
            self.badge_var.set("EXPERIMENTAL UNLOCKED")
            self.badge_label.configure(background=BADGE_GREEN)
        elif self.auth.is_unlocked:
            self.badge_var.set("UNLOCKED")
            self.badge_label.configure(background=BADGE_GREEN)
        else:
            self.badge_var.set("LOCKED")
            self.badge_label.configure(background=BADGE_RED)

    def _refresh_lock_state(self):
        unlocked = bool(self.auth.is_unlocked)
        experimental = bool(self.auth.experimental_mode)
        # Password controls stay available so a password can be set or tested.
        self.password_entry.configure(state="normal")
        self.unlock_btn.configure(state="normal")
        self.lock_btn.configure(state="disabled" if experimental else "normal")
        edit_state = "normal" if unlocked else "disabled"
        for widget in (
            self.tire_entry, self.fd_box, self.recommend_btn, self.rev_spin,
            self.speed_spin, self.cal_id_entry,
        ):
            try:
                widget.configure(state=edit_state if widget is not self.fd_box else (
                    "normal" if unlocked else "disabled"
                ))
            except tk.TclError:
                pass
        self._sync_table_from_working()

    def _refresh_metrics(self):
        drivetrain = self.working_calibration.get("drivetrain") or {}
        tire_size = str(drivetrain.get("tire_size") or self.tire_var.get() or "295/75R17")
        stock_dt = (self.ecu.stock_calibration or {}).get("drivetrain") or {}
        try:
            dia = drivetrain.get("tire_diameter_in")
            if dia is None:
                dia = vt.parse_tire_diameter_in(tire_size)
            metrics = vt.compute_drivetrain_metrics(
                tire_size=tire_size,
                tire_diameter_in=float(dia),
                final_drive_ratio=float(drivetrain.get("final_drive_ratio") or 3.73),
                stock_diameter_in=float(stock_dt.get("tire_diameter_in") or 31.61),
                stock_final_drive=float(stock_dt.get("final_drive_ratio") or 3.73),
            )
        except (TypeError, ValueError) as exc:
            self.metrics_var.set(f"Tire metrics unavailable: {exc}")
            return
        stock_size = stock_dt.get("tire_size") or "265/70R17"
        self.metrics_var.set(
            f"Diameter {metrics['tire_diameter_in']:.2f} in "
            f"({metrics['diameter_pct_change']:+.2f}% vs stock {stock_size})  |  "
            f"Revs/mi {metrics['revs_per_mile']:.1f}  |  "
            f"Speedo Correction Factor {metrics['speedo_correction_factor']:.4f}  |  "
            f"Effective Final Drive {metrics['effective_final_drive']:.2f}  |  "
            f"60 mph indicated = {metrics['indicated_60_actual_mph']:.1f} mph actual"
        )

    def _refresh_diff_summary(self):
        changes = self.ecu.diff_calibrations(self.ecu.stock_calibration, self.working_calibration)
        map_changes = [c for c in changes if c.get("section") in vt.MAP_KEYS]
        example = ""
        current = [c for c in map_changes if c.get("section") == self.current_map_key]
        pick = current[0] if current else (map_changes[0] if map_changes else None)
        if pick is not None:
            unit = ""
            spec = (self.definitions.get("maps") or {}).get(pick.get("section")) or {}
            if spec.get("unit"):
                unit = f" {spec.get('unit')}"
            throttle = pick.get("throttle")
            axis = f" @ {_x_header(throttle)}" if throttle is not None else ""
            delta = pick.get("delta")
            delta_txt = ""
            if isinstance(delta, (int, float)):
                delta_txt = f" ({delta:+.1f}{unit})"
            example = (
                f" | Example: {pick.get('row')}{axis}: "
                f"{_fmt_num(pick.get('before'))} -> {_fmt_num(pick.get('after'))}{delta_txt}"
            )
        extra = len(changes) - len(map_changes)
        extra_txt = f" | Other fields: {extra}" if extra else ""
        self.diff_var.set(f"Modified cells: {len(map_changes)}{example}{extra_txt}")
        self._refresh_log_diff(changes)

    def _refresh_log_diff(self, changes):
        # Keep the live diff table at the bottom of the log without wiping UDS history.
        marker = "----- Before / After Diff -----"
        self.log_text.configure(state="normal")
        content = self.log_text.get("1.0", "end")
        if marker in content:
            start = content.index(marker)
            # Convert character offset to text index approximately by deleting from marker.
            idx = self.log_text.search(marker, "1.0", stopindex="end")
            if idx:
                self.log_text.delete(idx, "end")
        lines = [marker, f"Modified parameters: {len(changes)}"]
        if not changes:
            lines.append("No differences versus stock representative calibration.")
        else:
            lines.append(f"{'Section':<22} {'Row':<28} {'X':>6} {'Before':>10} {'After':>10} {'Delta':>8}")
            for item in changes[:80]:
                section = str(item.get("section") or "")
                row = str(item.get("row") or "")
                axis = "" if item.get("throttle") is None else _x_header(item.get("throttle"))
                before = _fmt_num(item.get("before")) if not isinstance(item.get("before"), str) else str(item.get("before"))
                after = _fmt_num(item.get("after")) if not isinstance(item.get("after"), str) else str(item.get("after"))
                delta = item.get("delta")
                delta_txt = f"{delta:+.2f}" if isinstance(delta, (int, float)) else ""
                lines.append(
                    f"{section:<22} {row:<28} {axis:>6} {before:>10} {after:>10} {delta_txt:>8}"
                )
            if len(changes) > 80:
                lines.append(f"... {len(changes) - 80} more")
        self.log_text.insert("end", "\n".join(lines) + "\n")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _load_fields_from_working(self):
        self._syncing_fields = True
        try:
            drivetrain = self.working_calibration.get("drivetrain") or {}
            self.tire_var.set(str(drivetrain.get("tire_size") or "295/75R17"))
            fd = drivetrain.get("final_drive_ratio")
            self.fd_var.set(_fmt_num(fd if fd is not None else 3.73))
            self.cal_id_var.set(str(drivetrain.get("primary_calibration_id") or ""))
            limiters = self.working_calibration.get("limiters") or {}
            rev = vt._limiter_value(limiters.get("rev_limiter_rpm"))
            spd = vt._limiter_value(limiters.get("speed_limiter_mph"))
            if rev is not None:
                self.rev_var.set(_fmt_num(rev))
            if spd is not None:
                self.speed_var.set(_fmt_num(spd))
        finally:
            self._syncing_fields = False
        self._refresh_metrics()

    def _show_tire_from_working(self):
        """Force the Tire Size box to show the working calibration's tire."""
        drivetrain = self.working_calibration.get("drivetrain") or {}
        tire = str(drivetrain.get("tire_size") or "295/75R17")
        self._syncing_fields = True
        try:
            self.tire_var.set(tire)
            try:
                state = str(self.tire_entry.cget("state"))
                if state != "normal":
                    self.tire_entry.configure(state="normal")
                self.tire_entry.delete(0, "end")
                self.tire_entry.insert(0, tire)
                if state != "normal":
                    self.tire_entry.configure(state=state)
            except tk.TclError:
                pass
        finally:
            self._syncing_fields = False
        self._refresh_metrics()

    def _sync_fields_into_working(self):
        drivetrain = self.working_calibration.setdefault("drivetrain", {})
        tire_size = self.tire_var.get().strip() or "295/75R17"
        drivetrain["tire_size"] = tire_size
        try:
            drivetrain["tire_diameter_in"] = vt.parse_tire_diameter_in(tire_size)
        except ValueError:
            pass
        try:
            drivetrain["final_drive_ratio"] = float(self.fd_var.get())
        except (TypeError, ValueError):
            pass
        drivetrain["primary_calibration_id"] = self.cal_id_var.get().strip()
        if self.auth.is_unlocked:
            limiters = self.working_calibration.setdefault("limiters", {})
            try:
                self._set_limiter_value(limiters, "rev_limiter_rpm", float(self.rev_var.get()))
            except (TypeError, ValueError):
                pass
            try:
                self._set_limiter_value(limiters, "speed_limiter_mph", float(self.speed_var.get()))
            except (TypeError, ValueError):
                pass

    def _set_limiter_value(self, limiters, key, value):
        entry = limiters.get(key)
        if isinstance(entry, dict):
            entry["value"] = float(value)
        else:
            spec = copy.deepcopy((self.definitions.get("limiters") or {}).get(key) or {})
            spec["value"] = float(value)
            limiters[key] = spec

    # -- table / graph --------------------------------------------------------
    def _friendly_map_label(self, map_key: str) -> str:
        spec = (self.definitions.get("maps") or {}).get(map_key) or {}
        category = spec.get("category") or ""
        prefix = CATEGORY_PREFIX.get(category, category or "Map")
        label = spec.get("label") or map_key
        short = label.split("(")[0].strip()
        return f"[{prefix}] {short}"

    def _map_block(self, calibration, map_key):
        return ((calibration or {}).get("maps") or {}).get(map_key) or {}

    def _map_x_values(self, map_key):
        spec = (self.definitions.get("maps") or {}).get(map_key) or {}
        block = self._map_block(self.working_calibration, map_key)
        return self.ecu._map_x_values(map_key, spec, block)

    def _rebuild_table(self):
        self._building_table = True
        try:
            for child in self.table_frame.winfo_children():
                child.destroy()
            self._cell_vars = {}
            self._cell_entries = {}
            map_key = self.current_map_key
            spec = (self.definitions.get("maps") or {}).get(map_key) or {}
            block = self._map_block(self.working_calibration, map_key)
            rows = block.get("rows") or spec.get("rows") or {}
            x_values = self._map_x_values(map_key)
            x_label = spec.get("x_label") or "X"
            ttk.Label(self.table_frame, text=x_label, font=("Segoe UI", 8, "bold")).grid(
                row=0, column=0, sticky="w", padx=2, pady=2
            )
            for col, xv in enumerate(x_values):
                header = _x_header(xv)
                if "throttle" in x_label.lower() or "pedal" in x_label.lower():
                    header = f"{header}%"
                ttk.Label(self.table_frame, text=header, font=("Segoe UI", 8, "bold")).grid(
                    row=0, column=col + 1, padx=2, pady=2
                )
            unlocked = bool(self.auth.is_unlocked)
            for r_idx, (row_name, values) in enumerate(rows.items(), start=1):
                ttk.Label(self.table_frame, text=row_name).grid(
                    row=r_idx, column=0, sticky="w", padx=2, pady=1
                )
                if not isinstance(values, list):
                    continue
                for c_idx, raw in enumerate(values):
                    var = tk.StringVar(value=_fmt_num(raw))
                    entry = tk.Entry(
                        self.table_frame, textvariable=var, width=7, justify="right",
                        relief="solid", borderwidth=1,
                    )
                    entry.grid(row=r_idx, column=c_idx + 1, padx=1, pady=1)
                    if not unlocked:
                        entry.configure(state="readonly", readonlybackground=LOCKED_BG)
                    entry.bind("<Return>", lambda e, rn=row_name, ci=c_idx: self._on_cell_commit(rn, ci, e))
                    entry.bind("<FocusOut>", lambda e, rn=row_name, ci=c_idx: self._on_cell_commit(rn, ci, e))
                    self._cell_vars[(row_name, c_idx)] = var
                    self._cell_entries[(row_name, c_idx)] = entry
                    _Tooltip(entry, lambda rn=row_name, ci=c_idx: self._cell_tooltip(rn, ci))
                    self._paint_cell(row_name, c_idx)
        finally:
            self._building_table = False
        self._on_table_configure()

    def _sync_table_from_working(self):
        if not self._cell_vars:
            self._rebuild_table()
            return
        block = self._map_block(self.working_calibration, self.current_map_key)
        rows = block.get("rows") or {}
        unlocked = bool(self.auth.is_unlocked)
        self._building_table = True
        try:
            for (row_name, c_idx), var in self._cell_vars.items():
                values = rows.get(row_name) or []
                if c_idx < len(values):
                    var.set(_fmt_num(values[c_idx]))
                entry = self._cell_entries.get((row_name, c_idx))
                if entry is None:
                    continue
                if unlocked:
                    entry.configure(state="normal")
                else:
                    entry.configure(state="readonly", readonlybackground=LOCKED_BG)
                self._paint_cell(row_name, c_idx)
        finally:
            self._building_table = False

    def _stock_cell(self, map_key, row_name, col_idx):
        block = self._map_block(self.ecu.stock_calibration, map_key)
        values = ((block.get("rows") or {}).get(row_name) or [])
        if col_idx < len(values):
            return values[col_idx]
        return None

    def _working_cell(self, map_key, row_name, col_idx):
        block = self._map_block(self.working_calibration, map_key)
        values = ((block.get("rows") or {}).get(row_name) or [])
        if col_idx < len(values):
            return values[col_idx]
        return None

    def _cell_modified(self, map_key, row_name, col_idx) -> bool:
        before = self._stock_cell(map_key, row_name, col_idx)
        after = self._working_cell(map_key, row_name, col_idx)
        try:
            return float(before) != float(after)
        except (TypeError, ValueError):
            return before != after

    def _paint_cell(self, row_name, col_idx):
        entry = self._cell_entries.get((row_name, col_idx))
        if entry is None:
            return
        modified = self._cell_modified(self.current_map_key, row_name, col_idx)
        if not self.auth.is_unlocked:
            bg = LOCKED_BG
        elif modified:
            bg = MODIFIED_BG
        else:
            bg = CELL_BG
        try:
            if str(entry.cget("state")) == "readonly":
                entry.configure(readonlybackground=bg if modified else LOCKED_BG)
            else:
                entry.configure(background=bg)
        except tk.TclError:
            pass

    def _cell_tooltip(self, row_name, col_idx) -> str:
        before = self._stock_cell(self.current_map_key, row_name, col_idx)
        after = self._working_cell(self.current_map_key, row_name, col_idx)
        spec = (self.definitions.get("maps") or {}).get(self.current_map_key) or {}
        unit = spec.get("unit") or ""
        x_values = self._map_x_values(self.current_map_key)
        axis = _x_header(x_values[col_idx]) if col_idx < len(x_values) else str(col_idx)
        try:
            delta = float(after) - float(before)
            delta_txt = f" ({delta:+.2f} {unit})".rstrip()
        except (TypeError, ValueError):
            delta_txt = ""
        return (
            f"{row_name} @ {axis}: Before {_fmt_num(before)} -> After {_fmt_num(after)}"
            f"{delta_txt}"
        )

    def _redraw_graph(self):
        self._graph_after = None
        canvas = self.graph
        canvas.delete("all")
        width = max(int(canvas.winfo_width()), 40)
        height = max(int(canvas.winfo_height()), 40)
        if width < 80 or height < 80:
            return
        map_key = self.current_map_key
        spec = (self.definitions.get("maps") or {}).get(map_key) or {}
        current_block = self._map_block(self.working_calibration, map_key)
        stock_block = self._map_block(self.ecu.stock_calibration, map_key)
        x_values = self._map_x_values(map_key)
        current_rows = current_block.get("rows") or {}
        stock_rows = stock_block.get("rows") or {}
        row_names = list(current_rows.keys()) or list(stock_rows.keys())
        series = []
        y_vals = []
        for name in row_names:
            cur = current_rows.get(name) if isinstance(current_rows.get(name), list) else []
            stk = stock_rows.get(name) if isinstance(stock_rows.get(name), list) else []
            series.append((name, stk, cur))
            for raw in list(stk) + list(cur):
                try:
                    y_vals.append(float(raw))
                except (TypeError, ValueError):
                    pass
        if not x_values or not y_vals:
            canvas.create_text(width / 2, height / 2, text="No curve data", fill="#6b7280")
            return
        y_min = min(y_vals)
        y_max = max(y_vals)
        if abs(y_max - y_min) < 1e-9:
            y_min -= 1.0
            y_max += 1.0
        pad = (y_max - y_min) * 0.08
        y_min -= pad
        y_max += pad
        left, right, top, bottom = 58, 16, 14, 42
        plot_w = max(10, width - left - right)
        plot_h = max(10, height - top - bottom)
        x_min = float(x_values[0])
        x_max = float(x_values[-1])
        if abs(x_max - x_min) < 1e-9:
            x_max = x_min + 1.0

        def xy(x, y):
            px = left + ((float(x) - x_min) / (x_max - x_min)) * plot_w
            py = top + (1.0 - ((float(y) - y_min) / (y_max - y_min))) * plot_h
            return px, py

        # grid + axes
        canvas.create_rectangle(left, top, left + plot_w, top + plot_h, outline="#d1d5db")
        for i in range(5):
            gy = top + plot_h * i / 4.0
            canvas.create_line(left, gy, left + plot_w, gy, fill="#e5e7eb")
            y_tick = y_max - (y_max - y_min) * i / 4.0
            canvas.create_text(left - 6, gy, text=f"{y_tick:.1f}", anchor="e", fill="#4b5563",
                               font=("Segoe UI", 8))
        for xv in x_values:
            px, _ = xy(xv, y_min)
            canvas.create_line(px, top, px, top + plot_h, fill="#e5e7eb")
            canvas.create_text(px, top + plot_h + 12, text=_x_header(xv), fill="#4b5563",
                               font=("Segoe UI", 8))
        x_label = spec.get("x_label") or "X"
        unit = spec.get("unit") or ""
        canvas.create_text(left + plot_w / 2, height - 10, text=x_label, fill="#111827",
                           font=("Segoe UI", 8, "bold"))
        canvas.create_text(12, top + plot_h / 2, text=unit, fill="#111827", angle=90,
                           font=("Segoe UI", 8, "bold"))

        def draw_series(values, color, dashed=False, markers=False):
            pts = []
            for idx, xv in enumerate(x_values):
                if idx >= len(values):
                    break
                try:
                    yv = float(values[idx])
                except (TypeError, ValueError):
                    continue
                pts.append(xy(xv, yv))
            if len(pts) >= 2:
                flat = [c for p in pts for c in p]
                canvas.create_line(
                    *flat, fill=color, width=1 if dashed else 2,
                    dash=(4, 3) if dashed else None, smooth=False,
                )
            if markers:
                for px, py in pts:
                    canvas.create_oval(px - 3, py - 3, px + 3, py + 3, fill=color, outline=color)

        for idx, (name, stock_vals, cur_vals) in enumerate(series):
            color = ROW_COLORS[idx % len(ROW_COLORS)]
            draw_series(stock_vals, STOCK_LINE, dashed=True, markers=False)
            draw_series(cur_vals, color, dashed=False, markers=True)

        # legend
        lx = left + 8
        ly = top + 8
        canvas.create_line(lx, ly, lx + 18, ly, fill=STOCK_LINE, dash=(4, 3))
        canvas.create_text(lx + 22, ly, text="Stock", anchor="w", fill="#4b5563", font=("Segoe UI", 8))
        ly += 14
        for idx, name in enumerate(row_names[:6]):
            color = ROW_COLORS[idx % len(ROW_COLORS)]
            canvas.create_line(lx, ly, lx + 18, ly, fill=color, width=2)
            canvas.create_oval(lx + 7, ly - 3, lx + 13, ly + 3, fill=color, outline=color)
            canvas.create_text(lx + 22, ly, text=name, anchor="w", fill="#111827", font=("Segoe UI", 8))
            ly += 14

    # -- log / reference ------------------------------------------------------
    def _append_log(self, text: str):
        self.log_text.configure(state="normal")
        marker = "----- Before / After Diff -----"
        idx = self.log_text.search(marker, "1.0", stopindex="end")
        if idx:
            self.log_text.insert(idx, text.rstrip() + "\n")
        else:
            self.log_text.insert("end", text.rstrip() + "\n")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _log_programming_session(self, result):
        self._append_log(result.message)
        self._append_log(
            f"Backend {result.backend}  port {result.port}  verified={result.verified}  "
            f"revision={result.revision}"
        )
        self._append_log(f"Checksum written  {result.checksum_written}")
        self._append_log(f"Checksum readback {result.checksum_readback}")
        for step in result.steps:
            self._append_log(
                f"  {step.request_hex:<20} -> {step.response_hex:<24} [{step.status}] {step.detail}"
            )

    def _populate_reference(self):
        self.ref_text.configure(state="normal")
        self.ref_text.delete("1.0", "end")
        self.ref_text.tag_configure("heading", font=("Segoe UI", 10, "bold"))
        self.ref_text.tag_configure("hit", font=("Segoe UI", 9, "bold"))
        self._insert_reference_summary()
        self.ref_text.configure(state="disabled")

    def _insert_reference_summary(self):
        try:
            ctx = vt.load_tuning_context()
        except Exception as exc:
            self.ref_text.insert("end", f"Reference context unavailable: {exc}\n")
            return
        self.ref_text.insert("end", "1GR-FE / A750F Reference Summary\n", "heading")
        self.ref_text.insert("end", (ctx.get("disclaimer") or "") + "\n")
        self.ref_text.insert("end", f"Vehicle: {ctx.get('vehicle')}\n")
        self.ref_text.insert("end", ALWAYS_CLEAR + "\n\n")
        summary = ctx.get("reference_summary") or {}
        self.ref_text.insert("end", "Engine\n", "heading")
        for item in summary.get("engine") or []:
            self.ref_text.insert("end", f"  {item.get('label')}: {item.get('value')}\n")
        self.ref_text.insert("end", "\nTransmission\n", "heading")
        for item in summary.get("transmission") or []:
            self.ref_text.insert("end", f"  {item.get('label')}: {item.get('value')}\n")
        self.ref_text.insert("end", "\nFluids / ATF\n", "heading")
        for item in summary.get("fluids") or []:
            notes = f" ({item.get('notes')})" if item.get("notes") else ""
            self.ref_text.insert("end", f"  {item.get('label')}: {item.get('value')}{notes}\n")
        self.ref_text.insert("end", "\nMode 21 PIDs\n", "heading")
        for pid in ctx.get("enhanced_pids") or []:
            self.ref_text.insert(
                "end",
                f"  {pid.get('command')}  {pid.get('name')} — {pid.get('note')}\n",
            )
        flash = (self.definitions.get("real_world_flash_backend") or {})
        self.ref_text.insert("end", "\nVF Tuner WiFlash\n", "heading")
        self.ref_text.insert("end", (flash.get("notes") or ALWAYS_CLEAR) + "\n")
        if flash.get("vehicle_selector_url"):
            self.ref_text.insert("end", f"  Vehicle selector: {flash.get('vehicle_selector_url')}\n")
        if flash.get("setup_guide_url"):
            self.ref_text.insert("end", f"  Setup guide: {flash.get('setup_guide_url')}\n")
        topics = ctx.get("manual_search_topics") or []
        if topics:
            self.ref_text.insert("end", "\nSuggested manual topics: " + ", ".join(topics) + "\n")
        self.ref_text.insert("end", f"\nIndex: {ctx.get('index_status')}\n")

    def _normalized_port(self) -> str:
        try:
            raw = self.get_port()
        except Exception:
            raw = "DEMO"
        text = str(raw or "").strip()
        if not text:
            return "DEMO"
        return text.split(" - ")[0].strip() or "DEMO"

    def _set_status(self, text: str):
        self.status_var.set(text)
