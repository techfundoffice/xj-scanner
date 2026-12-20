"""Tkinter Simulation tab: live FJ Cruiser driving simulator (simulation only)."""

from __future__ import annotations

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from fj_simulator import DRIVE_MODES, FJDriveSimulator

FJ_ONLY_NOTICE = (
    "The virtual FJ driving simulator is only available for the 2012 Toyota FJ Cruiser "
    "(1GR-FE / A750F)."
)
BANNER_TEXT = (
    "VIRTUAL FJ DRIVING SIMULATOR — Driven live by the active tune in Virtual ECU "
    "(default 295/75R17 + 3.73). Edit any block in the Tuning tab and apply to see "
    "immediate changes here."
)
BANNER_BG = "#dbeafe"
BANNER_FG = "#1e3a8a"
BADGE_ON = "#b02a37"
BADGE_OFF = "#198754"
STEP_DT = 0.1
TICK_MS = 100
CHART_SAMPLES = 120


class SimulationPanel(ttk.Frame):
    """FJ driving-simulator workspace. Shares VirtualFJEcu with TuningPanel."""

    def __init__(self, parent, ecu, get_vehicle, on_telemetry=None, say=None):
        super().__init__(parent, padding=4)
        self.ecu = ecu
        self.get_vehicle = get_vehicle or (lambda: "fj")
        self.on_telemetry = on_telemetry
        self.say = say or (lambda _m: None)
        self.sim = FJDriveSimulator(ecu)
        self._running = False
        self._after_id = None
        self._playback_samples = []
        self._playback_index = 0
        self._playing_back = False
        self._syncing = False
        self._last_state = None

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
        else:
            self.stop()
            self.fj_frame.pack_forget()
            if not self.notice_frame.winfo_ismapped():
                self.notice_frame.pack(fill="both", expand=True)

    def start(self):
        if not self._is_fj():
            return
        self._playing_back = False
        self._running = True
        self.status_var.set("Running")
        self._schedule_tick()

    def stop(self):
        self._running = False
        self._playing_back = False
        if self._after_id is not None:
            try:
                self.after_cancel(self._after_id)
            except tk.TclError:
                pass
            self._after_id = None
        if hasattr(self, "status_var"):
            self.status_var.set("Paused")

    def step_once(self):
        if self._playing_back:
            return self._playback_step()
        self._pull_controls_from_ui()
        state = self.sim.step(STEP_DT)
        self._apply_state(state)
        return state

    def apply_preset(self, name):
        self.sim.apply_preset(name)
        self._push_controls_to_ui()
        self.preset_status_var.set(f"Preset: {self.sim.preset_mode}")
        self.say(f"Simulator preset: {self.sim.preset_mode}")

    # -- layout ---------------------------------------------------------------
    def _build_fj_ui(self):
        banner = tk.Frame(self.fj_frame, background=BANNER_BG, padx=8, pady=6)
        banner.pack(fill="x")
        self.banner_label = tk.Label(
            banner,
            text=BANNER_TEXT,
            background=BANNER_BG,
            foreground=BANNER_FG,
            font=("Segoe UI", 9, "bold"),
            anchor="w",
            justify="left",
            wraplength=980,
        )
        self.banner_label.pack(fill="x")
        banner.bind("<Configure>", self._on_banner_configure)

        controls = ttk.LabelFrame(self.fj_frame, text="Drive Controls", padding=6)
        controls.pack(fill="x", pady=(6, 0))

        row1 = ttk.Frame(controls)
        row1.pack(fill="x")
        ttk.Button(row1, text="Start", command=self.start).pack(side="left")
        ttk.Button(row1, text="Pause", command=self.stop).pack(side="left", padx=4)
        ttk.Button(row1, text="Reset", command=self._on_reset).pack(side="left")
        ttk.Label(row1, text="Preset").pack(side="left", padx=(12, 4))
        for label, key in (
            ("Idle", "idle"),
            ("City", "city"),
            ("Highway", "highway"),
            ("Hill Climb", "hill_climb"),
            ("WOT Pull", "wot"),
            ("Drive Cycle", "drive_cycle"),
        ):
            ttk.Button(row1, text=label, command=lambda n=key: self.apply_preset(n)).pack(
                side="left", padx=2
            )
        ttk.Label(row1, text="Mode").pack(side="left", padx=(12, 4))
        self.mode_var = tk.StringVar(value="D")
        self.mode_box = ttk.Combobox(
            row1, textvariable=self.mode_var, width=4, state="readonly", values=list(DRIVE_MODES),
        )
        self.mode_box.pack(side="left")
        self.mode_box.bind("<<ComboboxSelected>>", lambda _e: self._on_manual_control())

        row2 = ttk.Frame(controls)
        row2.pack(fill="x", pady=(6, 0))
        self.throttle_var = tk.DoubleVar(value=0.0)
        self.brake_var = tk.DoubleVar(value=0.0)
        self.grade_var = tk.DoubleVar(value=0.0)
        self.payload_var = tk.DoubleVar(value=0.0)
        self.throttle_lbl = tk.StringVar(value="0%")
        self.brake_lbl = tk.StringVar(value="0%")
        self.grade_lbl = tk.StringVar(value="0%")
        self.payload_lbl = tk.StringVar(value="0 lbs")
        self._add_slider(row2, "Throttle %", self.throttle_var, 0, 100, self.throttle_lbl, 0)
        self._add_slider(row2, "Brake %", self.brake_var, 0, 100, self.brake_lbl, 1)
        self._add_slider(row2, "Road Grade %", self.grade_var, -10, 15, self.grade_lbl, 2)
        self._add_slider(row2, "Payload (lbs)", self.payload_var, 0, 1500, self.payload_lbl, 3)

        row3 = ttk.Frame(controls)
        row3.pack(fill="x", pady=(6, 0))
        self.feed_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            row3, text="Feed Main Live Data Gauges", variable=self.feed_var,
        ).pack(side="left")
        ttk.Button(row3, text="Record", command=self._on_record).pack(side="left", padx=(12, 2))
        ttk.Button(row3, text="Stop Rec", command=self._on_stop_rec).pack(side="left", padx=2)
        ttk.Button(row3, text="Save Run", command=self._on_save_run).pack(side="left", padx=2)
        ttk.Button(row3, text="Load & Playback", command=self._on_load_playback).pack(side="left", padx=2)
        self.rec_status_var = tk.StringVar(value="Not recording")
        ttk.Label(row3, textvariable=self.rec_status_var).pack(side="left", padx=8)
        self.preset_status_var = tk.StringVar(value="Preset: manual")
        ttk.Label(row3, textvariable=self.preset_status_var).pack(side="right")

        readout = ttk.LabelFrame(self.fj_frame, text="Live Readout", padding=6)
        readout.pack(fill="x", pady=(6, 0))
        self.readout_vars = {}
        fields = (
            ("true_speed", "True Speed"),
            ("indicated_speed", "Indicated Speed"),
            ("rpm", "RPM"),
            ("gear_tcc", "Gear / TCC"),
            ("throttle_load", "Throttle / Load"),
            ("lambda_afr", "Lambda / AFR"),
            ("spark_knock", "Spark / Knock"),
            ("vvt", "VVT In / Ex"),
            ("temps", "Coolant / ATF Pan / TQC"),
            ("tune", "Tune Rev / Checksum"),
        )
        for idx, (key, title) in enumerate(fields):
            cell = ttk.Frame(readout)
            cell.grid(row=idx // 5, column=idx % 5, sticky="nsew", padx=6, pady=3)
            ttk.Label(cell, text=title, font=("Segoe UI", 8), foreground="#4b5563").pack(anchor="w")
            var = tk.StringVar(value="—")
            self.readout_vars[key] = var
            ttk.Label(cell, textvariable=var, font=("Segoe UI", 11, "bold")).pack(anchor="w")
            readout.columnconfigure(idx % 5, weight=1)

        badge_row = ttk.Frame(readout)
        badge_row.grid(row=2, column=0, columnspan=5, sticky="w", pady=(4, 0))
        self.speed_badge = tk.Label(
            badge_row, text="SPEED LIMITER OFF", background=BADGE_OFF, foreground="#ffffff",
            font=("Segoe UI", 8, "bold"), padx=8, pady=2,
        )
        self.speed_badge.pack(side="left")
        self.rev_badge = tk.Label(
            badge_row, text="REV LIMITER OFF", background=BADGE_OFF, foreground="#ffffff",
            font=("Segoe UI", 8, "bold"), padx=8, pady=2,
        )
        self.rev_badge.pack(side="left", padx=6)
        self.status_var = tk.StringVar(value="Paused")
        ttk.Label(badge_row, textvariable=self.status_var).pack(side="left", padx=8)

        chart_box = ttk.LabelFrame(self.fj_frame, text="Live Strip Chart (last 120 samples)", padding=4)
        chart_box.pack(fill="both", expand=True, pady=(6, 0))
        self.chart = tk.Canvas(
            chart_box, height=220, background="#ffffff", highlightthickness=1,
            highlightbackground="#d1d5db",
        )
        self.chart.pack(fill="both", expand=True)
        self.chart.bind("<Configure>", lambda _e: self._redraw_chart())

        log_box = ttk.LabelFrame(self.fj_frame, text="Shift Events", padding=4)
        log_box.pack(fill="x", pady=(6, 0))
        self.shift_text = tk.Text(
            log_box, height=5, wrap="none", font=("TkFixedFont", 9),
            background="#f8fafc", relief="solid", borderwidth=1,
        )
        shift_scroll = ttk.Scrollbar(log_box, orient="vertical", command=self.shift_text.yview)
        self.shift_text.configure(yscrollcommand=shift_scroll.set)
        shift_scroll.pack(side="right", fill="y")
        self.shift_text.pack(side="left", fill="both", expand=True)
        self.shift_text.configure(state="disabled")

        self._push_controls_to_ui()
        self._apply_state(self._idle_preview_state())

    def _add_slider(self, parent, label, variable, lo, hi, value_var, column):
        wrap = ttk.Frame(parent)
        wrap.grid(row=0, column=column, sticky="ew", padx=6)
        parent.columnconfigure(column, weight=1)
        ttk.Label(wrap, text=label).pack(anchor="w")
        scale = ttk.Scale(
            wrap, from_=lo, to=hi, variable=variable, orient="horizontal",
            command=lambda _v: self._on_slider(),
        )
        scale.pack(fill="x")
        ttk.Label(wrap, textvariable=value_var).pack(anchor="w")

    def _on_banner_configure(self, event):
        self.banner_label.configure(wraplength=max(240, int(event.width) - 20))

    # -- control sync ---------------------------------------------------------
    def _is_fj(self) -> bool:
        try:
            return str(self.get_vehicle() or "").strip().lower() == "fj"
        except Exception:
            return False

    def _on_slider(self):
        if self._syncing:
            return
        self._refresh_slider_labels()
        self._on_manual_control()

    def _on_manual_control(self):
        if self._syncing:
            return
        self.sim.preset_mode = "manual"
        self.preset_status_var.set("Preset: manual")
        self._pull_controls_from_ui()

    def _refresh_slider_labels(self):
        self.throttle_lbl.set(f"{self.throttle_var.get():.0f}%")
        self.brake_lbl.set(f"{self.brake_var.get():.0f}%")
        self.grade_lbl.set(f"{self.grade_var.get():.1f}%")
        self.payload_lbl.set(f"{self.payload_var.get():.0f} lbs")

    def _pull_controls_from_ui(self):
        self.sim.set_throttle_pct(self.throttle_var.get())
        self.sim.set_brake_pct(self.brake_var.get())
        self.sim.set_road_grade_pct(self.grade_var.get())
        self.sim.set_payload_lbs(self.payload_var.get())
        self.sim.set_drive_mode(self.mode_var.get())

    def _push_controls_to_ui(self):
        self._syncing = True
        try:
            self.throttle_var.set(self.sim.throttle_pct)
            self.brake_var.set(self.sim.brake_pct)
            self.grade_var.set(self.sim.road_grade_pct)
            self.payload_var.set(self.sim.payload_lbs)
            self.mode_var.set(self.sim.drive_mode)
            self._refresh_slider_labels()
        finally:
            self._syncing = False

    def _idle_preview_state(self) -> dict:
        return {
            "true_speed_mph": 0.0,
            "indicated_speed_mph": 0.0,
            "rpm": self.sim.rpm,
            "gear": self.sim.gear,
            "tcc_locked": False,
            "throttle_pct": self.sim.throttle_pct,
            "engine_load_pct": 0.0,
            "target_lambda": 1.0,
            "afr": 14.7,
            "spark_timing_deg": 0.0,
            "knock_retard_deg": 0.0,
            "vvt_intake_deg": 0.0,
            "vvt_exhaust_deg": 0.0,
            "coolant_f": self.sim.coolant_f,
            "atf_pan_f": self.sim.atf_pan_f,
            "atf_tqc_f": self.sim.atf_tqc_f,
            "speed_limiter_active": False,
            "rev_limiter_active": False,
            "tune_revision": int(getattr(self.ecu, "revision", 0) or 0),
            "tune_checksum": self.ecu.checksum(self.ecu.current_calibration) if hasattr(self.ecu, "checksum") else "",
        }

    # -- run loop -------------------------------------------------------------
    def _schedule_tick(self):
        if self._after_id is not None:
            try:
                self.after_cancel(self._after_id)
            except tk.TclError:
                pass
        self._after_id = self.after(TICK_MS, self._tick)

    def _tick(self):
        self._after_id = None
        if not self._is_fj():
            self.stop()
            return
        if self._playing_back:
            self._playback_step()
            if self._playing_back:
                self._schedule_tick()
            return
        if not self._running:
            return
        if self.sim.preset_mode == "drive_cycle":
            state = self.sim.step(STEP_DT)
            self._push_controls_to_ui()
        else:
            self._pull_controls_from_ui()
            state = self.sim.step(STEP_DT)
        self._apply_state(state)
        if self._running:
            self._schedule_tick()

    def _apply_state(self, state):
        if not isinstance(state, dict):
            return
        self._last_state = state
        self.readout_vars["true_speed"].set(f"{float(state.get('true_speed_mph') or 0):.1f} mph")
        self.readout_vars["indicated_speed"].set(f"{float(state.get('indicated_speed_mph') or 0):.1f} mph")
        self.readout_vars["rpm"].set(f"{float(state.get('rpm') or 0):.0f}")
        tcc = "LOCKED" if state.get("tcc_locked") else "open"
        self.readout_vars["gear_tcc"].set(f"{state.get('gear')}  /  {tcc}")
        self.readout_vars["throttle_load"].set(
            f"{float(state.get('throttle_pct') or 0):.0f}%  /  {float(state.get('engine_load_pct') or 0):.0f}%"
        )
        self.readout_vars["lambda_afr"].set(
            f"{float(state.get('target_lambda') or 0):.3f}  /  {float(state.get('afr') or 0):.2f}"
        )
        self.readout_vars["spark_knock"].set(
            f"{float(state.get('spark_timing_deg') or 0):.1f}°  /  {float(state.get('knock_retard_deg') or 0):.1f}°"
        )
        self.readout_vars["vvt"].set(
            f"{float(state.get('vvt_intake_deg') or 0):.1f}°  /  {float(state.get('vvt_exhaust_deg') or 0):.1f}°"
        )
        self.readout_vars["temps"].set(
            f"{float(state.get('coolant_f') or 0):.0f} / "
            f"{float(state.get('atf_pan_f') or 0):.0f} / "
            f"{float(state.get('atf_tqc_f') or 0):.0f} °F"
        )
        checksum = str(state.get("tune_checksum") or "")
        self.readout_vars["tune"].set(f"Rev {state.get('tune_revision', 0)}  {checksum[:12]}")
        speed_on = bool(state.get("speed_limiter_active"))
        rev_on = bool(state.get("rev_limiter_active"))
        self.speed_badge.configure(
            text="SPEED LIMITER ON" if speed_on else "SPEED LIMITER OFF",
            background=BADGE_ON if speed_on else BADGE_OFF,
        )
        self.rev_badge.configure(
            text="REV LIMITER ON" if rev_on else "REV LIMITER OFF",
            background=BADGE_ON if rev_on else BADGE_OFF,
        )
        self._refresh_shift_log()
        self._redraw_chart()
        if (
            self.feed_var.get()
            and (self._running or self._playing_back)
            and callable(self.on_telemetry)
            and self._is_fj()
        ):
            try:
                self.on_telemetry(self.sim.to_obd_snapshot(state))
            except Exception as exc:
                self.say(f"Live-gauge feed failed: {exc}")

    def _refresh_shift_log(self):
        self.shift_text.configure(state="normal")
        self.shift_text.delete("1.0", "end")
        events = list(self.sim.shift_log[-40:])
        if not events:
            self.shift_text.insert("end", "No shifts yet.\n")
        for ev in events:
            self.shift_text.insert(
                "end",
                f"t={float(ev.get('time') or 0):.1f}s  "
                f"{ev.get('from_gear')}->{ev.get('to_gear')} @ "
                f"{float(ev.get('speed_mph') or 0):.1f} mph, "
                f"{float(ev.get('rpm') or 0):.0f} RPM, "
                f"{float(ev.get('throttle_pct') or 0):.0f}% thr\n",
            )
        self.shift_text.see("end")
        self.shift_text.configure(state="disabled")

    def _redraw_chart(self):
        canvas = self.chart
        canvas.delete("all")
        width = max(int(canvas.winfo_width()), 40)
        height = max(int(canvas.winfo_height()), 40)
        left, right, top, bottom = 42, 12, 16, 28
        plot_w = max(10, width - left - right)
        plot_h = max(10, height - top - bottom)
        canvas.create_rectangle(left, top, left + plot_w, top + plot_h, outline="#d1d5db")
        for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
            gy = top + plot_h * (1.0 - frac)
            canvas.create_line(left, gy, left + plot_w, gy, fill="#e5e7eb")
        samples = list(self.sim.history[-CHART_SAMPLES:])
        traces = (
            ("rpm", 0.0, 6500.0, "#1d4ed8", "RPM"),
            ("speed_mph", 0.0, 120.0, "#047857", "Speed"),
            ("throttle_pct", 0.0, 100.0, "#b45309", "Throttle"),
            ("gear", 1.0, 5.0, "#7c3aed", "Gear"),
        )
        if len(samples) >= 2:
            n = len(samples)
            for key, lo, hi, color, _label in traces:
                pts = []
                span = hi - lo if hi != lo else 1.0
                for idx, sample in enumerate(samples):
                    x = left + (idx / max(1, n - 1)) * plot_w
                    raw = float(sample.get(key) or 0.0)
                    if key == "gear" and raw < 1:
                        raw = 1.0
                    y = top + plot_h * (1.0 - _clamp01((raw - lo) / span))
                    pts.extend((x, y))
                canvas.create_line(*pts, fill=color, width=2)
        legend_x = left
        legend_y = height - 12
        for _key, _lo, _hi, color, label in traces:
            canvas.create_line(legend_x, legend_y, legend_x + 16, legend_y, fill=color, width=2)
            canvas.create_text(legend_x + 20, legend_y, text=label, anchor="w", fill="#111827",
                               font=("Segoe UI", 8))
            legend_x += 78
        canvas.create_text(8, top + plot_h / 2, text="scaled", fill="#6b7280", angle=90,
                           font=("Segoe UI", 8))

    # -- buttons --------------------------------------------------------------
    def _on_reset(self):
        self.stop()
        self.sim.reset()
        self.sim.preset_mode = "manual"
        self._playback_samples = []
        self._playing_back = False
        self._push_controls_to_ui()
        self.preset_status_var.set("Preset: manual")
        self.rec_status_var.set("Not recording")
        self._apply_state(self._idle_preview_state())
        self.say("Simulator reset.")

    def _on_record(self):
        self.sim.start_recording()
        self.rec_status_var.set("Recording…")
        self.say("Simulator recording started.")

    def _on_stop_rec(self):
        samples = self.sim.stop_recording()
        self.rec_status_var.set(f"Recorded {len(samples)} samples")
        self.say(f"Simulator recording stopped ({len(samples)} samples).")

    def _on_save_run(self):
        path = filedialog.asksaveasfilename(
            title="Save simulator recording",
            defaultextension=".json",
            filetypes=[("JSON recordings", "*.json"), ("All files", "*.*")],
        )
        if not path:
            return
        try:
            out = self.sim.save_recording(path)
        except OSError as exc:
            msg = f"Save recording failed: {exc}"
            self.say(msg)
            try:
                messagebox.showerror("Save Run", msg)
            except tk.TclError:
                pass
            return
        self.rec_status_var.set(f"Saved {out.name}")
        self.say(f"Saved simulator recording to {out}")

    def _on_load_playback(self):
        path = filedialog.askopenfilename(
            title="Load simulator recording",
            filetypes=[("JSON recordings", "*.json"), ("All files", "*.*")],
        )
        if not path:
            return
        try:
            data = self.sim.load_recording(path)
        except (OSError, ValueError) as exc:
            msg = f"Load recording failed: {exc}"
            self.say(msg)
            try:
                messagebox.showerror("Load & Playback", msg)
            except tk.TclError:
                pass
            return
        samples = list(data.get("samples") or [])
        if not samples:
            self.say("Recording has no samples.")
            self.rec_status_var.set("Empty recording")
            return
        self.stop()
        self._playback_samples = samples
        self._playback_index = 0
        self._playing_back = True
        self.sim.history = []
        self.rec_status_var.set(f"Playback 0/{len(samples)}")
        self.status_var.set("Playback")
        self.say(f"Playing simulator recording ({len(samples)} samples).")
        self._schedule_tick()

    def _playback_step(self):
        if not self._playback_samples:
            self._playing_back = False
            return None
        if self._playback_index >= len(self._playback_samples):
            self._playing_back = False
            self.status_var.set("Playback complete")
            self.rec_status_var.set(f"Playback {len(self._playback_samples)}/{len(self._playback_samples)}")
            return None
        state = self._playback_samples[self._playback_index]
        self._playback_index += 1
        self.sim.history.append({
            "t": state.get("sim_time"),
            "rpm": state.get("rpm"),
            "speed_mph": state.get("true_speed_mph"),
            "throttle_pct": state.get("throttle_pct"),
            "gear": state.get("gear"),
        })
        if len(self.sim.history) > CHART_SAMPLES:
            self.sim.history = self.sim.history[-CHART_SAMPLES:]
        if isinstance(state.get("shift_log"), list):
            self.sim.shift_log = list(state.get("shift_log") or [])
        self.rec_status_var.set(f"Playback {self._playback_index}/{len(self._playback_samples)}")
        self._apply_state(state)
        return state


def _clamp01(value: float) -> float:
    return min(max(float(value), 0.0), 1.0)
