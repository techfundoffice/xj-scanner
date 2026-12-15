"""Break a drive log into speed bands and report load, O2 behaviour and fuel trim in each.

    python3 tools/drive_report.py pc/logs/xj_XXXX.csv [speed_scale]

speed_scale multiplies the logged vehicle speed (0.5 if this PCM reports half-mph units).
"""

import csv
import os
import sys

rows = list(csv.DictReader(open(sys.argv[1], encoding="utf-8")))
SPEED_SCALE = float(sys.argv[2]) if len(sys.argv) > 2 else 1.0


def report_trx(rows):
    """TRX logs already store mph. Throttle is percent, long-term trim is percent, boost is psi."""
    C = {
        "t": "elapsed_s", "rpm": "Engine speed (rpm)", "mph": "Vehicle speed (mph)",
        "tps": "Throttle position (%)", "boost": "Boost (MAP - baro) (psi)",
        "lam": "O2 bank 1 sensor 1 (lambda)", "spk": "Timing advance (deg)",
        "ltft": "Long-term fuel trim bank 1 (%)", "ect": "Coolant temp (°F)",
        "load": "Engine load (%)",
    }
    data = []
    for r in rows:
        try:
            d = {k: float(r[v]) for k, v in C.items()}
            d["mph"] *= SPEED_SCALE
            data.append(d)
        except (ValueError, KeyError):
            pass
    if not data:
        sys.exit(f"No usable rows in {sys.argv[1]}. A TRX report needs rpm, speed, throttle, boost, lambda and fuel trim.")
    print(f"{len(data)} usable rows, {data[0]['t']:.0f}–{data[-1]['t']:.0f} s, "
          f"coolant {min(d['ect'] for d in data):.0f}–{max(d['ect'] for d in data):.0f} °F  (2023 Ram 1500 TRX)")
    print("\n   t  mph   rpm  load   thr  boost    lam   spk  ltft")
    nxt = 0
    for d in data:
        if d["t"] >= nxt:
            nxt = d["t"] + 10
            print(f"{d['t']:4.0f} {d['mph']:4.0f} {d['rpm']:5.0f} {d['load']:5.0f} {d['tps']:5.0f} "
                  f"{d['boost']:6.1f} {d['lam']:6.3f} {d['spk']:5.1f} {d['ltft']:5.1f}")

    def band(name, sel):
        ds = [d for d in data if sel(d)]
        if not ds:
            print(f"\n{name}: no rows")
            return
        lam = [d["lam"] for d in ds]
        rich = sum(1 for v in lam if v < 0.98)
        lean = sum(1 for v in lam if v > 1.02)
        cross = sum(1 for a, b in zip(ds, ds[1:]) if b["t"] - a["t"] < 2 and (a["lam"] - 1) * (b["lam"] - 1) < 0)
        secs = sum(b["t"] - a["t"] for a, b in zip(ds, ds[1:]) if b["t"] - a["t"] < 2)

        def avg(k):
            return sum(d[k] for d in ds) / len(ds)

        print(f"\n{name}: {len(ds)} rows (~{secs:.0f} s)")
        print(f"  rpm {avg('rpm'):.0f}  throttle {avg('tps'):.0f}%  load {avg('load'):.0f}%  "
              f"boost {avg('boost'):.1f} psi  spark {avg('spk'):.1f}°")
        print(f"  lambda mean {sum(lam)/len(lam):.3f}, min {min(lam):.3f}, max {max(lam):.3f}; "
              f"rich {100*rich/len(lam):.0f}%, lean {100*lean/len(lam):.0f}%"
              + (f", crossings of 1.0: {cross} ({60*cross/secs:.0f}/min)" if secs else ""))
        print(f"  LTFT bank 1 {min(d['ltft'] for d in ds):.1f}–{max(d['ltft'] for d in ds):.1f} %")

    band("Stopped / idle (0 mph)", lambda d: d["mph"] == 0)
    band("Crawl (1–9 mph)", lambda d: 1 <= d["mph"] <= 9)
    band("~15 mph (11–19)", lambda d: 11 <= d["mph"] <= 19)
    band("~25 mph (21–30)", lambda d: 21 <= d["mph"] <= 30)
    band("Above 30 mph", lambda d: d["mph"] > 30)
    band("Decel (closed throttle, moving)", lambda d: d["mph"] > 5 and d["tps"] < 8)
    lt = [(d["t"], d["ltft"]) for d in data]
    changes = [(t, v) for (t, v), (_, p) in zip(lt[1:], lt) if abs(v - p) > 0.2]
    print(f"\nLTFT bank 1 changes during the drive: {changes or 'none'}")
    print("Speed is already mph (OBD km/h converted). The XJ half-speed scale does not apply.")

    # --- Lean-under-boost heuristic flags -----------------------------------
    _report_lean_flags(sys.argv[1])


def _report_lean_flags(csv_path):
    """Read the CSV and run the lean-under-boost heuristic. Print a clearly-labeled section."""
    # Import from pc/ alongside this tools/ directory
    pc_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "pc")
    sys.path.insert(0, os.path.normpath(pc_dir))
    try:
        from trx_analysis import (
            BOOST_MIN_PSI,
            DEBOUNCE_SECONDS,
            LAMBDA_LEAN,
            LEAN_MIN_SECONDS,
            LEAN_TRIM_PCT,
            LOAD_HIGH_PCT,
            TIMING_PULL_DEG,
            TIMING_WINDOW_S,
            csv_row_to_internal,
            detect_events,
        )
    except ImportError as exc:
        print(f"\n[lean-flag section skipped: {exc}]")
        return

    with open(csv_path, encoding="utf-8") as fh:
        raw_rows = list(csv.DictReader(fh))
    internal = [csv_row_to_internal(r) for r in raw_rows]
    events = detect_events(internal)

    print("\n" + "=" * 72)
    print("LEAN-UNDER-BOOST HEURISTIC FLAGS")
    print("  *** HEURISTIC FLAG — not a tuner's diagnosis ***")
    print("  Verify every finding with a proper datalogger and tuning software")
    print("  (e.g. HP Tuners, EFI Live) before drawing conclusions.")
    print(f"\nThresholds used:")
    print(f"  Under-boost when: boost >= {BOOST_MIN_PSI} psi  OR  load >= {LOAD_HIGH_PCT} %")
    print(f"  Rule A — combined trim (STFT+LTFT) on either bank >= {LEAN_TRIM_PCT} %")
    print(f"  Rule B — wideband lambda > {LAMBDA_LEAN} (or narrowband voltage < 0.45 V)")
    print(f"  Rule C — timing drop from {TIMING_WINDOW_S:.0f}-s rolling max >= {TIMING_PULL_DEG} deg")
    print(f"  Min duration: {LEAN_MIN_SECONDS} s   Merge gap: {DEBOUNCE_SECONDS} s")
    print(f"  Severity: 1 rule = WATCH, 2+ rules = WARNING")

    if not events:
        print("\nNo lean-under-boost events detected.")
        print("=" * 72)
        return

    print(f"\n{len(events)} event(s) detected:\n")
    for i, evt in enumerate(events, 1):
        sev = evt.severity.upper()
        rules_str = " + ".join(
            [f"A (trim)" if "A" in evt.rules else "",
             f"B (lambda)" if "B" in evt.rules else "",
             f"C (timing-pull)" if "C" in evt.rules else ""]
        )
        rules_str = "  ".join(p for p in rules_str.split("  ") if p.strip())
        rule_labels = []
        if "A" in evt.rules:
            rule_labels.append("A (trim)")
        if "B" in evt.rules:
            rule_labels.append("B (lambda)")
        if "C" in evt.rules:
            rule_labels.append("C (timing-pull)")
        rules_str = " + ".join(rule_labels)
        print(f"  [{i}] {sev}  t={evt.start_ts:.1f}–{evt.end_ts:.1f} s  "
              f"({evt.duration_s:.1f} s)  Rules: {rules_str}")
        print(f"       Peak boost: {evt.peak_boost:.1f} psi   Peak rpm: {evt.peak_rpm:.0f}")
        s1, l1 = evt.trim_b1
        s2, l2 = evt.trim_b2
        print(f"       Trims  B1: STFT {s1:+.1f}% LTFT {l1:+.1f}% (combined {s1+l1:+.1f}%)")
        print(f"              B2: STFT {s2:+.1f}% LTFT {l2:+.1f}% (combined {s2+l2:+.1f}%)")
        if evt.lambda1 is not None:
            print(f"       Lambda B1 (worst): {evt.lambda1:.3f}   "
                  + (f"B2: {evt.lambda2:.3f}" if evt.lambda2 is not None else ""))
        print(f"       Timing drop from rolling max: {evt.timing_drop:.1f} deg")
    print("=" * 72)


if rows and "Boost (MAP - baro) (psi)" in rows[0]:
    report_trx(rows)
    raise SystemExit

C = {
    "t": "elapsed_s", "rpm": "Engine speed (rpm)", "mph": "Vehicle speed (mph)", "tps": "Throttle position sensor (V)",
    "map": "MAP (manifold pressure) (psi)", "o2": "Upstream O2 sensor (V)", "o2s": "Upstream O2 state",
    "spk": "Spark advance (deg)", "ltft": "Long-term fuel trim (counts from 128)", "ect": "Coolant temp (°F)", "iac": "Target IAC position (steps)",
}
data = []
for r in rows:
    try:
        # O2 state is only in an --all log. A normal live-data log still has the voltage.
        d = {k: (r.get(v, "") if k == "o2s" else float(r[v])) for k, v in C.items()}
        d["mph"] *= SPEED_SCALE
        data.append(d)
    except (ValueError, KeyError):
        pass

if not data:
    sys.exit(f"No usable rows in {sys.argv[1]}. This report needs a live-data log with rpm, speed, O2 and fuel trim.")

print(f"{len(data)} usable rows, {data[0]['t']:.0f}–{data[-1]['t']:.0f} s, "
      f"coolant {min(d['ect'] for d in data):.0f}–{max(d['ect'] for d in data):.0f} °F")

# timeline every ~10 s
print("\n   t  mph   rpm   tps   map    o2  state   spk  ltft")
nxt = 0
for d in data:
    if d["t"] >= nxt:
        nxt = d["t"] + 10
        print(f"{d['t']:4.0f} {d['mph']:4.0f} {d['rpm']:5.0f} {d['tps']:5.2f} {d['map']:5.2f} {d['o2']:5.2f} {d['o2s']:>6} {d['spk']:5.1f} {d['ltft']:5.1f}")


def band(name, sel):
    ds = [d for d in data if sel(d)]
    if not ds:
        print(f"\n{name}: no rows")
        return
    o2 = [d["o2"] for d in ds]
    rich = sum(1 for v in o2 if v > 0.55)
    lean = sum(1 for v in o2 if v < 0.35)
    cross = sum(1 for a, b in zip(ds, ds[1:]) if b["t"] - a["t"] < 2 and (a["o2"] - 0.45) * (b["o2"] - 0.45) < 0)
    secs = sum(b["t"] - a["t"] for a, b in zip(ds, ds[1:]) if b["t"] - a["t"] < 2)

    def avg(k):
        return sum(d[k] for d in ds) / len(ds)

    print(f"\n{name}: {len(ds)} rows (~{secs:.0f} s)")
    print(f"  rpm {avg('rpm'):.0f}  tps {avg('tps'):.2f} V  MAP {avg('map'):.2f} psi (vacuum {14.7 - avg('map'):.1f} psi)  spark {avg('spk'):.1f}°")
    print(f"  O2 mean {sum(o2)/len(o2):.2f} V, min {min(o2):.2f}, max {max(o2):.2f}; rich {100*rich/len(o2):.0f}%, lean {100*lean/len(o2):.0f}%, "
          f"crossings {cross} ({60*cross/secs:.0f}/min at ~1.5 samples/s)" if secs else "")
    print(f"  LTFT {min(d['ltft'] for d in ds):.1f}–{max(d['ltft'] for d in ds):.1f} counts from 128")


band("Stopped / idle (0 mph)", lambda d: d["mph"] == 0)
band("Crawl (1–9 mph)", lambda d: 1 <= d["mph"] <= 9)
band("~15 mph (11–19)", lambda d: 11 <= d["mph"] <= 19)
band("~25 mph (21–30)", lambda d: 21 <= d["mph"] <= 30)
band("Above 30 mph", lambda d: d["mph"] > 30)
band("Decel (closed throttle, moving)", lambda d: d["mph"] > 5 and d["tps"] < 0.75)

lt = [(d["t"], d["ltft"]) for d in data]
changes = [(t, v) for (t, v), (_, p) in zip(lt[1:], lt) if v != p]
print(f"\nLTFT changes during the drive: {changes or 'none'}")
