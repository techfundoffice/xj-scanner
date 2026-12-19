"""Health report exporter (HTML, JSON, CSV) for xj-scanner pro scan tool."""

import csv
from datetime import datetime
import html
import json
import os


def _esc(val):
    return html.escape("-" if val is None else str(val))


def _fmt_num(val):
    if val is None:
        return "-"
    if isinstance(val, float):
        return f"{val:.2f}".rstrip("0").rstrip(".")
    return str(val)


def render_html_report(report):
    """Render a clean, printable mechanic diagnostic health report as HTML."""
    vi = report.get("vehicle_info", {})
    dtcs = report.get("dtcs", {})
    readiness = report.get("readiness", {})
    freeze = report.get("freeze_frame", {})
    mode06 = report.get("mode06", {})
    snapshot = report.get("live_snapshot", [])
    unimpl = report.get("unimplemented_pro_features", [])

    overall = report.get("overall_status", "UNKNOWN")
    overall_cls = "ok" if overall == "HEALTHY" else ("warn" if overall == "ADVISORY" else "fail")
    mil_str = "ON" if report.get("mil_on") else "OFF"
    mil_cls = "fail" if report.get("mil_on") else "ok"

    # DTC rows
    dtc_rows = []
    for bucket, label in (("stored", "Stored (Mode 03)"), ("pending", "Pending (Mode 07)"), ("permanent", "Permanent (Mode 0A)")):
        for item in dtcs.get(bucket, []):
            dtc_rows.append(
                f"<tr><td>{_esc(label)}</td><td><strong>{_esc(item['code'])}</strong></td>"
                f"<td>{_esc(item['description'])}</td></tr>"
            )
    if not dtc_rows:
        dtc_rows.append('<tr><td colspan="3" class="muted">No trouble codes detected.</td></tr>')

    # Readiness rows
    rd_html = ""
    if not readiness.get("supported"):
        rd_html = f'<p class="muted">{_esc(readiness.get("note", "Not supported"))}</p>'
    else:
        sc = readiness.get("since_clear") or {}
        tc = readiness.get("this_cycle") or {}
        tc_map = {m["name"]: m["status"] for m in tc.get("monitors", [])}
        rows = []
        for m in sc.get("monitors", []):
            st = m["status"]
            cls = "ok" if st == "Complete" else ("warn" if st == "Incomplete" else "muted")
            tc_st = tc_map.get(m["name"], "-")
            rows.append(
                f"<tr><td>{_esc(m['name'])}</td><td>{_esc(m['type'])}</td>"
                f'<td><span class="badge {cls}">{_esc(st)}</span></td>'
                f"<td>{_esc(tc_st)}</td></tr>"
            )
        dist_mil = readiness.get("distance_mil_km")
        dist_clr = readiness.get("distance_since_clear_km")
        time_mil = readiness.get("time_mil_min")
        time_clr = readiness.get("time_since_clear_min")
        rd_html = f"""
        <div class="kpi-row">
          <div class="kpi"><span class="k">Ignition</span><span class="v">{_esc(sc.get('ignition_type', '-'))}</span></div>
          <div class="kpi"><span class="k">Monitors Complete</span><span class="v">{_esc(sc.get('complete_count', 0))} / {_esc(sc.get('supported_count', 0))}</span></div>
          <div class="kpi"><span class="k">Distance w/ MIL On</span><span class="v">{_esc(dist_mil)} km</span></div>
          <div class="kpi"><span class="k">Distance Since Clear</span><span class="v">{_esc(dist_clr)} km</span></div>
          <div class="kpi"><span class="k">Time w/ MIL On</span><span class="v">{_esc(time_mil)} min</span></div>
          <div class="kpi"><span class="k">Time Since Clear</span><span class="v">{_esc(time_clr)} min</span></div>
        </div>
        <table>
          <thead><tr><th>Monitor</th><th>Type</th><th>Since Clear (PID 01)</th><th>This Drive Cycle (PID 41)</th></tr></thead>
          <tbody>{''.join(rows)}</tbody>
        </table>
        """

    # Freeze Frame
    if not freeze.get("supported") or not freeze.get("dtc"):
        ff_html = f'<p class="muted">{_esc(freeze.get("note", "No freeze frame data."))}</p>'
    else:
        ff_rows = "".join(
            f"<tr><td>0x{_esc(r['pid'])}</td><td>{_esc(r['name'])}</td>"
            f"<td class='num'>{_esc(_fmt_num(r['value']))}</td><td>{_esc(r['unit'])}</td></tr>"
            for r in freeze.get("readings", [])
        )
        ff_html = f"""
        <p><strong>Trigger DTC:</strong> {_esc(freeze['dtc'])} &mdash; {_esc(freeze.get('dtc_description', ''))}</p>
        <table>
          <thead><tr><th>PID</th><th>Parameter</th><th class="num">Value</th><th>Unit</th></tr></thead>
          <tbody>{ff_rows}</tbody>
        </table>
        """

    # Mode 06
    if not mode06.get("supported") or not mode06.get("tests"):
        m6_html = f'<p class="muted">{_esc(mode06.get("note", "No Mode 06 test results."))}</p>'
    else:
        m6_rows = "".join(
            f"<tr><td>{_esc(t['mid'])}</td><td>{_esc(t['tid'])}</td>"
            f"<td>{_esc(t['monitor'])}</td><td>{_esc(t['test'])}</td>"
            f"<td class='num'>{_esc(_fmt_num(t['value']))}</td>"
            f"<td class='num'>{_esc(_fmt_num(t['min']))}</td>"
            f"<td class='num'>{_esc(_fmt_num(t['max']))}</td>"
            f"<td>{_esc(t['unit'])}</td>"
            f'<td><span class="badge {"ok" if t["passed"] else "fail"}">{_esc(t["status"])}</span></td></tr>'
            for t in mode06.get("tests", [])
        )
        m6_html = f"""
        <p><strong>Summary:</strong> {mode06.get('pass_count', 0)} PASS, {mode06.get('fail_count', 0)} FAIL</p>
        <table>
          <thead><tr><th>MID</th><th>TID</th><th>Monitor</th><th>Test</th><th class="num">Value</th><th class="num">Min</th><th class="num">Max</th><th>Unit</th><th>Result</th></tr></thead>
          <tbody>{m6_rows}</tbody>
        </table>
        """

    # Live snapshot
    live_rows = "".join(
        f"<tr><td>{_esc(r['pid'])}</td><td>{_esc(r['name'])}</td>"
        f"<td class='num'>{_esc(_fmt_num(r['value']))}</td>"
        f"<td class='num'>{_esc(_fmt_num(r.get('min')))}</td>"
        f"<td class='num'>{_esc(_fmt_num(r.get('max')))}</td>"
        f"<td class='num'>{_esc(_fmt_num(r.get('avg')))}</td>"
        f"<td>{_esc(r['unit'])}</td></tr>"
        for r in snapshot
    ) or '<tr><td colspan="7" class="muted">No live snapshot readings.</td></tr>'

    unimpl_li = "".join(f"<li>{_esc(item)}</li>" for item in unimpl)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Vehicle Health Report - {_esc(vi.get('vehicle_name', 'Vehicle'))}</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; color: #1e293b; background: #f8fafc; margin: 0; padding: 24px; }}
  .wrap {{ max-width: 1024px; margin: 0 auto; background: #ffffff; border: 1px solid #cbd5e1; border-radius: 8px; padding: 24px 32px; }}
  header {{ display: flex; justify-content: space-between; align-items: flex-start; border-bottom: 2px solid #0f172a; padding-bottom: 14px; margin-bottom: 20px; }}
  h1 {{ margin: 0 0 4px 0; font-size: 22px; }}
  h2 {{ font-size: 16px; border-bottom: 1px solid #e2e8f0; padding-bottom: 6px; margin-top: 24px; color: #0f172a; }}
  .meta {{ font-size: 13px; color: #475569; }}
  .kpi-row {{ display: flex; flex-wrap: wrap; gap: 10px; margin: 12px 0; }}
  .kpi {{ background: #f1f5f9; border: 1px solid #e2e8f0; border-radius: 6px; padding: 8px 12px; min-width: 130px; }}
  .kpi .k {{ display: block; font-size: 11px; text-transform: uppercase; color: #64748b; }}
  .kpi .v {{ display: block; font-size: 14px; font-weight: 600; color: #0f172a; margin-top: 2px; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 13px; margin-top: 8px; }}
  th, td {{ border: 1px solid #e2e8f0; padding: 6px 8px; text-align: left; }}
  th {{ background: #f1f5f9; font-weight: 600; }}
  td.num, th.num {{ text-align: right; font-variant-numeric: tabular-nums; }}
  .badge {{ display: inline-block; padding: 2px 8px; border-radius: 12px; font-size: 11px; font-weight: 700; }}
  .badge.ok {{ background: #dcfce7; color: #166534; }}
  .badge.warn {{ background: #fef9c3; color: #854d0e; }}
  .badge.fail {{ background: #fee2e2; color: #991b1b; }}
  .badge.muted {{ background: #e2e8f0; color: #475569; }}
  .muted {{ color: #64748b; font-style: italic; }}
  ul {{ font-size: 13px; color: #475569; }}
  @media print {{ body {{ background: #fff; padding: 0; }} .wrap {{ border: none; }} }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <h1>Vehicle Diagnostic Health Report</h1>
      <div class="meta">{_esc(vi.get('vehicle_name'))} &bull; {_esc(vi.get('obd_standard'))}</div>
      <div class="meta">Generated: {_esc(report.get('generated_at'))}</div>
    </div>
    <div>
      <span class="badge {overall_cls}">{_esc(overall)}</span>
      <span class="badge {mil_cls}">MIL: {mil_str}</span>
    </div>
  </header>

  <h2>1. Vehicle Identification (Mode 09)</h2>
  <div class="kpi-row">
    <div class="kpi"><span class="k">VIN</span><span class="v">{_esc(vi.get('vin') or 'N/A')}</span></div>
    <div class="kpi"><span class="k">ECU Name</span><span class="v">{_esc(vi.get('ecu_name') or 'N/A')}</span></div>
    <div class="kpi"><span class="k">CALID</span><span class="v">{_esc(', '.join(vi.get('calid') or []) or 'N/A')}</span></div>
    <div class="kpi"><span class="k">CVN</span><span class="v">{_esc(', '.join(vi.get('cvn') or []) or 'N/A')}</span></div>
    <div class="kpi"><span class="k">Total DTCs</span><span class="v">{_esc(report.get('total_dtcs', 0))}</span></div>
  </div>

  <h2>2. Diagnostic Trouble Codes (Modes 03 / 07 / 0A)</h2>
  <table>
    <thead><tr><th>Status</th><th>Code</th><th>Description</th></tr></thead>
    <tbody>{''.join(dtc_rows)}</tbody>
  </table>

  <h2>3. I/M Readiness Monitors (PIDs 01 / 41 / 21 / 31 / 4D / 4E)</h2>
  {rd_html}

  <h2>4. Freeze Frame Data (Mode 02)</h2>
  {ff_html}

  <h2>5. On-Board Monitor Test Results (Mode 06)</h2>
  {m6_html}

  <h2>6. Live Data Snapshot</h2>
  <table>
    <thead><tr><th>PID</th><th>Parameter</th><th class="num">Current</th><th class="num">Min</th><th class="num">Max</th><th class="num">Avg</th><th>Unit</th></tr></thead>
    <tbody>{live_rows}</tbody>
  </table>

  <h2>Pro-Tool Features Not Implemented (Require OEM Security / Write Access)</h2>
  <ul>{unimpl_li}</ul>
</div>
</body>
</html>
"""


def write_csv_report(report, path):
    """Write a flat CSV summary of the health report (vehicle, DTCs, readiness, freeze, mode06, live)."""
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["Section", "Key", "Value", "Extra", "Status"])
        vi = report.get("vehicle_info", {})
        w.writerow(["Vehicle", "Name", vi.get("vehicle_name", ""), vi.get("obd_standard", ""), report.get("overall_status", "")])
        w.writerow(["Vehicle", "VIN", vi.get("vin") or "N/A", "", ""])
        w.writerow(["Vehicle", "ECU Name", vi.get("ecu_name") or "N/A", "", ""])
        w.writerow(["Vehicle", "CALID", "; ".join(vi.get("calid") or []) or "N/A", "", ""])
        w.writerow(["Vehicle", "CVN", "; ".join(vi.get("cvn") or []) or "N/A", "", ""])
        w.writerow(["Vehicle", "MIL", "ON" if report.get("mil_on") else "OFF", f"Total DTCs: {report.get('total_dtcs', 0)}", ""])

        dtcs = report.get("dtcs", {})
        for bucket in ("stored", "pending", "permanent"):
            for item in dtcs.get(bucket, []):
                w.writerow(["DTC", item["code"], item["description"], bucket, "FAULT"])

        rd = report.get("readiness", {})
        if rd.get("since_clear"):
            for m in rd["since_clear"].get("monitors", []):
                w.writerow(["Readiness", m["name"], m["status"], m["type"], m["status"]])

        ff = report.get("freeze_frame", {})
        if ff.get("dtc"):
            w.writerow(["FreezeFrame", "Trigger DTC", ff["dtc"], ff.get("dtc_description", ""), ""])
            for r in ff.get("readings", []):
                w.writerow(["FreezeFrame", r["name"], r["value"], r["unit"], f"0x{r['pid']}"])

        for t in report.get("mode06", {}).get("tests", []):
            w.writerow(["Mode06", f"{t['mid']}/{t['tid']} {t['monitor']}", t["value"], f"[{t['min']}..{t['max']}] {t['unit']}", t["status"]])

        for r in report.get("live_snapshot", []):
            w.writerow(["LiveData", r["name"], r["value"], r["unit"], f"min={r.get('min', '-')} max={r.get('max', '-')} avg={r.get('avg', '-')}"])


def export_health_report(report, base_path=None, formats=("html", "json", "csv")):
    """Export health report to requested formats. Returns dict of {fmt: filepath}."""
    veh = report.get("vehicle_info", {}).get("vehicle", "vehicle")
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    if base_path is None:
        base = os.path.abspath(f"{veh}-health-report-{stamp}")
    elif os.path.isdir(base_path):
        base = os.path.join(base_path, f"{veh}-health-report-{stamp}")
    else:
        root, ext = os.path.splitext(base_path)
        base = root if ext.lower() in (".html", ".json", ".csv") else base_path
        parent = os.path.dirname(base)
        if parent:
            os.makedirs(parent, exist_ok=True)

    written = {}
    if "html" in formats:
        p = base + ".html"
        with open(p, "w", encoding="utf-8") as f:
            f.write(render_html_report(report))
        written["html"] = p
    if "json" in formats:
        p = base + ".json"
        with open(p, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2)
        written["json"] = p
    if "csv" in formats:
        p = base + ".csv"
        write_csv_report(report, p)
        written["csv"] = p
    return written
