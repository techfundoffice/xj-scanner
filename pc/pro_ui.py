"""Modular Tkinter tabs for pro mechanic scan tool features.

Kept in its own module so pc/xj_scan.py stays compact and low-conflict with
other branches (such as kiro/mechanic-reference).
"""

import os
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from pro_obd import UNIMPLEMENTED_PRO_FEATURES
from pro_report import export_health_report


def _fmt(val):
    if val is None:
        return "-"
    if isinstance(val, float):
        return f"{val:.2f}".rstrip("0").rstrip(".")
    return str(val)


def pick_mono_font():
    """Return an installed monospace font family (avoids spaced-out Consolas fallback on Linux)."""
    try:
        from tkinter import font as tkfont
        fams = set(tkfont.families())
        for name in ("Consolas", "DejaVu Sans Mono", "Liberation Mono", "Ubuntu Mono", "Menlo", "Courier New", "TkFixedFont"):
            if name in fams:
                return (name, 10)
    except Exception:
        pass
    return ("TkFixedFont", 10)


class ProTabsController:
    """Manages Health Check, I/M Readiness, Freeze Frame, and Mode 06 notebook tabs."""

    def __init__(self, notebook, root, worker, state, get_vehicle, say, get_live_stats=None):
        self.notebook = notebook
        self.root = root
        self.worker = worker
        self.state = state
        self.get_vehicle = get_vehicle
        self.say = say
        self.get_live_stats = get_live_stats
        self.last_report = None

        self._build_health_tab()
        self._build_readiness_tab()
        self._build_freeze_tab()
        self._build_mode06_tab()

    # -- Tab 1: Auto Health Check & Reports ---------------------------------

    def _build_health_tab(self):
        tab = ttk.Frame(self.notebook, padding=8)
        self.notebook.add(tab, text="Health Check")
        self.health_tab = tab

        bar = ttk.Frame(tab)
        bar.pack(fill="x", pady=(0, 8))
        self.hc_btn = ttk.Button(bar, text="Run Auto Health Check", state="disabled",
                                 command=lambda: self._request("health_check"))
        self.hc_btn.pack(side="left")

        self.exp_all_btn = ttk.Button(bar, text="Export Report (HTML/JSON/CSV)", state="disabled",
                                      command=lambda: self._export(("html", "json", "csv")))
        self.exp_all_btn.pack(side="left", padx=(8, 4))
        self.exp_html_btn = ttk.Button(bar, text="Export HTML", state="disabled",
                                       command=lambda: self._export(("html",)))
        self.exp_html_btn.pack(side="left", padx=2)
        self.exp_json_btn = ttk.Button(bar, text="JSON", state="disabled",
                                       command=lambda: self._export(("json",)))
        self.exp_json_btn.pack(side="left", padx=2)
        self.exp_csv_btn = ttk.Button(bar, text="CSV", state="disabled",
                                      command=lambda: self._export(("csv",)))
        self.exp_csv_btn.pack(side="left", padx=2)

        self.hc_status_lbl = tk.Label(bar, text="NOT SCANNED", font=("Segoe UI", 10, "bold"),
                                      bg="#e2e8f0", fg="#334155", padx=10, pady=3)
        self.hc_status_lbl.pack(side="right")
        self.hc_mil_lbl = tk.Label(bar, text="MIL: -", font=("Segoe UI", 10, "bold"),
                                   bg="#e2e8f0", fg="#334155", padx=10, pady=3)
        self.hc_mil_lbl.pack(side="right", padx=(0, 6))

        # Vehicle identity grid
        id_box = ttk.LabelFrame(tab, text="Vehicle Identification (Mode 09)", padding=8)
        id_box.pack(fill="x", pady=(0, 8))
        self.vi_vars = {}
        fields = [
            ("vehicle_name", "Vehicle", 0, 0),
            ("obd_standard", "Protocol", 0, 2),
            ("vin", "VIN (09 02)", 1, 0),
            ("ecu_name", "ECU Name (09 0A)", 1, 2),
            ("calid", "CALID (09 04)", 2, 0),
            ("cvn", "CVN (09 06)", 2, 2),
            ("summary", "Summary", 3, 0),
        ]
        for key, label, r, c in fields:
            ttk.Label(id_box, text=label + ":", font=("Segoe UI", 9, "bold")).grid(
                row=r, column=c, sticky="w", padx=(0, 6), pady=2
            )
            var = tk.StringVar(value="-")
            self.vi_vars[key] = var
            span = 3 if key == "summary" else 1
            ttk.Label(id_box, textvariable=var).grid(
                row=r, column=c + 1, columnspan=span, sticky="w", padx=(0, 18), pady=2
            )

        # DTC list
        dtc_box = ttk.LabelFrame(tab, text="Diagnostic Trouble Codes (Modes 03 / 07 / 0A)", padding=6)
        dtc_box.pack(fill="both", expand=True, pady=(0, 6))
        self.hc_dtc_tree = ttk.Treeview(dtc_box, columns=("status", "code", "desc"), show="headings", height=7)
        for col, title, w in (("status", "Status", 140), ("code", "Code", 100), ("desc", "Description", 560)):
            self.hc_dtc_tree.heading(col, text=title)
            self.hc_dtc_tree.column(col, width=w, anchor="w")
        self.hc_dtc_tree.pack(fill="both", expand=True)

        note = ttk.Label(
            tab,
            text="Read-only pro diagnostics: bi-directional/active tests, ECU coding, adaptations, and OEM service resets are intentionally not implemented.",
            foreground="#475569",
            wraplength=920,
        )
        note.pack(anchor="w")

    # -- Tab 2: I/M Readiness -----------------------------------------------

    def _build_readiness_tab(self):
        tab = ttk.Frame(self.notebook, padding=8)
        self.notebook.add(tab, text="I/M Readiness")
        self.readiness_tab = tab

        bar = ttk.Frame(tab)
        bar.pack(fill="x", pady=(0, 8))
        self.rd_btn = ttk.Button(bar, text="Read I/M Readiness (PIDs 01 / 41 / 21 / 31 / 4D / 4E)",
                                 state="disabled", command=lambda: self._request("readiness"))
        self.rd_btn.pack(side="left")
        self.rd_summary_var = tk.StringVar(value="Connect and click Read I/M Readiness.")
        ttk.Label(bar, textvariable=self.rd_summary_var, font=("Segoe UI", 10, "bold")).pack(side="right")

        kpi = ttk.LabelFrame(tab, text="MIL & Reset Counters (Mode 01)", padding=8)
        kpi.pack(fill="x", pady=(0, 8))
        self.rd_kpis = {}
        for idx, (key, title) in enumerate([
            ("ignition", "Ignition"),
            ("dist_mil", "Dist w/ MIL (PID 21)"),
            ("dist_clr", "Dist Since Clear (PID 31)"),
            ("time_mil", "Time w/ MIL (PID 4D)"),
            ("time_clr", "Time Since Clear (PID 4E)"),
        ]):
            f = ttk.Frame(kpi)
            f.pack(side="left", expand=True, fill="x", padx=4)
            ttk.Label(f, text=title, font=("Segoe UI", 8, "bold"), foreground="#475569").pack(anchor="w")
            v = tk.StringVar(value="-")
            self.rd_kpis[key] = v
            ttk.Label(f, textvariable=v, font=("Segoe UI", 11)).pack(anchor="w")

        self.rd_tree = ttk.Treeview(tab, columns=("monitor", "type", "since_clear", "this_cycle"),
                                    show="headings", height=12)
        for col, title, w in (
            ("monitor", "Emissions Monitor", 260),
            ("type", "Type", 140),
            ("since_clear", "Since DTC Clear (PID 01)", 190),
            ("this_cycle", "This Drive Cycle (PID 41)", 190),
        ):
            self.rd_tree.heading(col, text=title)
            self.rd_tree.column(col, width=w, anchor="w")
        self.rd_tree.tag_configure("complete", foreground="#166534")
        self.rd_tree.tag_configure("incomplete", foreground="#b45309")
        self.rd_tree.tag_configure("na", foreground="#64748b")
        self.rd_tree.pack(fill="both", expand=True)

    # -- Tab 3: Freeze Frame ------------------------------------------------

    def _build_freeze_tab(self):
        tab = ttk.Frame(self.notebook, padding=8)
        self.notebook.add(tab, text="Freeze Frame")
        self.freeze_tab = tab

        bar = ttk.Frame(tab)
        bar.pack(fill="x", pady=(0, 8))
        self.ff_btn = ttk.Button(bar, text="Read Freeze Frame (Mode 02)", state="disabled",
                                 command=lambda: self._request("freeze_frame"))
        self.ff_btn.pack(side="left")
        self.ff_dtc_var = tk.StringVar(value="Trigger DTC: -")
        ttk.Label(bar, textvariable=self.ff_dtc_var, font=("Segoe UI", 10, "bold")).pack(side="left", padx=12)

        self.ff_tree = ttk.Treeview(tab, columns=("pid", "name", "value", "unit"), show="headings", height=14)
        for col, title, w, anc in (
            ("pid", "PID", 80, "w"),
            ("name", "Parameter", 360, "w"),
            ("value", "Snapshot Value", 160, "e"),
            ("unit", "Unit", 100, "w"),
        ):
            self.ff_tree.heading(col, text=title)
            self.ff_tree.column(col, width=w, anchor=anc)
        self.ff_tree.pack(fill="both", expand=True)

    # -- Tab 4: Mode 06 On-Board Monitor Tests ------------------------------

    def _build_mode06_tab(self):
        tab = ttk.Frame(self.notebook, padding=8)
        self.notebook.add(tab, text="Mode 06 Tests")
        self.mode06_tab = tab

        bar = ttk.Frame(tab)
        bar.pack(fill="x", pady=(0, 8))
        self.m6_btn = ttk.Button(bar, text="Read On-Board Monitor Tests (Mode 06)", state="disabled",
                                 command=lambda: self._request("mode06"))
        self.m6_btn.pack(side="left")
        self.m6_summary_var = tk.StringVar(value="Connect and click Read Mode 06 Tests.")
        ttk.Label(bar, textvariable=self.m6_summary_var, font=("Segoe UI", 10, "bold")).pack(side="right")

        cols = ("mid", "tid", "monitor", "test", "value", "min", "max", "unit", "status")
        self.m6_tree = ttk.Treeview(tab, columns=cols, show="headings", height=14)
        for col, title, w, anc in (
            ("mid", "MID", 62, "w"),
            ("tid", "TID", 62, "w"),
            ("monitor", "Monitor", 220, "w"),
            ("test", "Test Description", 210, "w"),
            ("value", "Value", 78, "e"),
            ("min", "Min", 72, "e"),
            ("max", "Max", 72, "e"),
            ("unit", "Unit", 64, "w"),
            ("status", "Status", 72, "center"),
        ):
            self.m6_tree.heading(col, text=title)
            self.m6_tree.column(col, width=w, anchor=anc)
        self.m6_tree.tag_configure("PASS", foreground="#166534")
        self.m6_tree.tag_configure("FAIL", foreground="#b91c1c")
        self.m6_tree.pack(fill="both", expand=True)

    # -- Worker dispatch & UI updates ---------------------------------------

    def _request(self, cmd):
        if not self.state.get("connected"):
            self.say("Connect first.")
            return
        stats = self.get_live_stats() if (cmd == "health_check" and self.get_live_stats) else None
        self.worker.commands.put((cmd, stats))

    def set_connected(self, connected):
        st = "normal" if connected else "disabled"
        for btn in (self.hc_btn, self.rd_btn, self.ff_btn, self.m6_btn):
            btn.configure(state=st)

    def clear_views(self):
        self.last_report = None
        for btn in (self.exp_all_btn, self.exp_html_btn, self.exp_json_btn, self.exp_csv_btn):
            btn.configure(state="disabled")
        for v in self.vi_vars.values():
            v.set("-")
        self.hc_status_lbl.configure(text="NOT SCANNED", bg="#e2e8f0", fg="#334155")
        self.hc_mil_lbl.configure(text="MIL: -", bg="#e2e8f0", fg="#334155")
        self.hc_dtc_tree.delete(*self.hc_dtc_tree.get_children())
        self.rd_tree.delete(*self.rd_tree.get_children())
        for v in self.rd_kpis.values():
            v.set("-")
        self.rd_summary_var.set("Connect and click Read I/M Readiness.")
        self.ff_tree.delete(*self.ff_tree.get_children())
        self.ff_dtc_var.set("Trigger DTC: -")
        self.m6_tree.delete(*self.m6_tree.get_children())
        self.m6_summary_var.set("Connect and click Read Mode 06 Tests.")

    def update_health_check(self, report):
        self.last_report = report
        for btn in (self.exp_all_btn, self.exp_html_btn, self.exp_json_btn, self.exp_csv_btn):
            btn.configure(state="normal")

        overall = report.get("overall_status", "UNKNOWN")
        bg, fg = ("#dcfce7", "#166534") if overall == "HEALTHY" else (
            ("#fef9c3", "#854d0e") if overall == "ADVISORY" else ("#fee2e2", "#991b1b")
        )
        self.hc_status_lbl.configure(text=overall, bg=bg, fg=fg)
        mil_on = report.get("mil_on", False)
        self.hc_mil_lbl.configure(
            text="MIL: ON" if mil_on else "MIL: OFF",
            bg="#fee2e2" if mil_on else "#dcfce7",
            fg="#991b1b" if mil_on else "#166534",
        )

        vi = report.get("vehicle_info", {})
        self.vi_vars["vehicle_name"].set(vi.get("vehicle_name") or "-")
        self.vi_vars["obd_standard"].set(vi.get("obd_standard") or "-")
        self.vi_vars["vin"].set(vi.get("vin") or "N/A")
        self.vi_vars["ecu_name"].set(vi.get("ecu_name") or "N/A")
        self.vi_vars["calid"].set(", ".join(vi.get("calid") or []) or "N/A")
        self.vi_vars["cvn"].set(", ".join(vi.get("cvn") or []) or "N/A")

        dtcs = report.get("dtcs", {})
        rd = report.get("readiness", {})
        m6 = report.get("mode06", {})
        sc = rd.get("since_clear") or {}
        rd_txt = (
            f"{sc.get('complete_count', 0)}/{sc.get('supported_count', 0)} monitors ready"
            if rd.get("supported") and sc else "N/A (pre-OBD-II)"
        )
        m6_txt = (
            f"Mode 06: {m6.get('pass_count', 0)} PASS / {m6.get('fail_count', 0)} FAIL"
            if m6.get("supported") else "Mode 06: N/A"
        )
        self.vi_vars["summary"].set(
            f"DTCs: {len(dtcs.get('stored', []))} stored, {len(dtcs.get('pending', []))} pending, "
            f"{len(dtcs.get('permanent', []))} permanent  |  {rd_txt}  |  {m6_txt}"
        )

        self.hc_dtc_tree.delete(*self.hc_dtc_tree.get_children())
        any_dtc = False
        for bucket, label in (("stored", "Stored (03)"), ("pending", "Pending (07)"), ("permanent", "Permanent (0A)")):
            for item in dtcs.get(bucket, []):
                any_dtc = True
                self.hc_dtc_tree.insert("", "end", values=(label, item["code"], item["description"]))
        if not any_dtc:
            self.hc_dtc_tree.insert("", "end", values=("-", "NONE", "No trouble codes stored."))

        # Also refresh the other three tabs with data from the health check!
        self.update_readiness(rd)
        self.update_freeze_frame(report.get("freeze_frame", {}))
        self.update_mode06(m6)
        self.say(f"Health Check complete: {overall} (DTCs={report.get('total_dtcs', 0)}, MIL={'ON' if mil_on else 'OFF'}).")

    def update_readiness(self, rd):
        self.rd_tree.delete(*self.rd_tree.get_children())
        if not rd.get("supported"):
            self.rd_summary_var.set(rd.get("note") or "Not supported on this vehicle.")
            for v in self.rd_kpis.values():
                v.set("N/A")
            return
        sc = rd.get("since_clear") or {}
        tc = rd.get("this_cycle") or {}
        tc_map = {m["name"]: m["status"] for m in tc.get("monitors", [])}

        self.rd_kpis["ignition"].set(sc.get("ignition_type", "-"))
        d_mil = rd.get("distance_mil_km")
        d_clr = rd.get("distance_since_clear_km")
        self.rd_kpis["dist_mil"].set(f"{d_mil} km ({d_mil * 0.621371:.1f} mi)" if d_mil is not None else "-")
        self.rd_kpis["dist_clr"].set(f"{d_clr} km ({d_clr * 0.621371:.1f} mi)" if d_clr is not None else "-")
        t_mil = rd.get("time_mil_min")
        t_clr = rd.get("time_since_clear_min")
        self.rd_kpis["time_mil"].set(f"{t_mil} min" if t_mil is not None else "-")
        self.rd_kpis["time_clr"].set(f"{t_clr} min" if t_clr is not None else "-")

        ready = sc.get("ready_for_im", False)
        self.rd_summary_var.set(
            f"MIL {'ON' if sc.get('mil_on') else 'OFF'}  |  "
            f"{sc.get('complete_count', 0)}/{sc.get('supported_count', 0)} Complete  |  "
            f"{'READY FOR I/M' if ready else 'NOT READY'}"
        )
        for m in sc.get("monitors", []):
            st = m["status"]
            tag = "complete" if st == "Complete" else ("incomplete" if st == "Incomplete" else "na")
            self.rd_tree.insert("", "end", values=(m["name"], m["type"], st, tc_map.get(m["name"], "-")), tags=(tag,))

    def update_freeze_frame(self, ff):
        self.ff_tree.delete(*self.ff_tree.get_children())
        if not ff.get("supported"):
            self.ff_dtc_var.set(ff.get("note") or "Not supported on this vehicle.")
            return
        if not ff.get("dtc"):
            self.ff_dtc_var.set(ff.get("note") or "No freeze frame stored.")
            return
        self.ff_dtc_var.set(f"Trigger DTC: {ff['dtc']} — {ff.get('dtc_description', '')}")
        for r in ff.get("readings", []):
            self.ff_tree.insert("", "end", values=(f"0x{r['pid']}", r["name"], _fmt(r["value"]), r["unit"]))

    def update_mode06(self, m6):
        self.m6_tree.delete(*self.m6_tree.get_children())
        if not m6.get("supported"):
            self.m6_summary_var.set(m6.get("note") or "Not supported on this vehicle.")
            return
        tests = m6.get("tests", [])
        if not tests:
            self.m6_summary_var.set(m6.get("note") or "No Mode 06 test results.")
            return
        self.m6_summary_var.set(f"{len(tests)} tests: {m6.get('pass_count', 0)} PASS, {m6.get('fail_count', 0)} FAIL")
        for t in tests:
            self.m6_tree.insert(
                "", "end",
                values=(t["mid"], t["tid"], t["monitor"], t["test"],
                        _fmt(t["value"]), _fmt(t["min"]), _fmt(t["max"]), t["unit"], t["status"]),
                tags=(t["status"],),
            )

    def _export(self, formats):
        if not self.last_report:
            self.say("Run Auto Health Check before exporting a report.")
            return
        veh = self.get_vehicle()
        default_name = f"{veh}-health-report"
        out_dir = filedialog.askdirectory(title="Select folder to save Health Report")
        if not out_dir:
            return
        written = export_health_report(self.last_report, os.path.join(out_dir, default_name), formats=formats)
        paths = ", ".join(written.values())
        self.say(f"Exported health report: {paths}")
        messagebox.showinfo("Health Report Exported", "Saved:\n" + "\n".join(written.values()))
