"""Break a drive log into speed bands and report load, O2 behaviour and fuel trim in each.

This module contains the full logic and is the installed entry point.
tools/drive_report.py is a thin wrapper that calls main() from here.

    xj-drive-report pc/logs/xj_XXXX.csv [speed_scale]
    python3 tools/drive_report.py pc/logs/xj_XXXX.csv [speed_scale]

speed_scale multiplies the logged vehicle speed (0.5 if this PCM reports half-mph units).
"""

import csv
import sys


def drive_report(path: str, speed_scale: float = 1.0) -> None:
    rows = list(csv.DictReader(open(path, encoding="utf-8")))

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
                d["mph"] *= speed_scale
                data.append(d)
            except (ValueError, KeyError):
                pass
        if not data:
            sys.exit(f"No usable rows in {path}. A TRX report needs rpm, speed, throttle, boost, lambda and fuel trim.")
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

    if rows and "Boost (MAP - baro) (psi)" in rows[0]:
        report_trx(rows)
        return

    C = {
        "t": "elapsed_s", "rpm": "Engine speed (rpm)", "mph": "Vehicle speed (mph)",
        "tps": "Throttle position sensor (V)",
        "map": "MAP (manifold pressure) (psi)", "o2": "Upstream O2 sensor (V)",
        "o2s": "Upstream O2 state",
        "spk": "Spark advance (deg)", "ltft": "Long-term fuel trim (counts from 128)",
        "ect": "Coolant temp (°F)", "iac": "Target IAC position (steps)",
    }
    data = []
    for r in rows:
        try:
            # O2 state is only in an --all log. A normal live-data log still has the voltage.
            d = {k: (r.get(v, "") if k == "o2s" else float(r[v])) for k, v in C.items()}
            d["mph"] *= speed_scale
            data.append(d)
        except (ValueError, KeyError):
            pass

    if not data:
        sys.exit(f"No usable rows in {path}. This report needs a live-data log with rpm, speed, O2 and fuel trim.")

    print(f"{len(data)} usable rows, {data[0]['t']:.0f}–{data[-1]['t']:.0f} s, "
          f"coolant {min(d['ect'] for d in data):.0f}–{max(d['ect'] for d in data):.0f} °F")

    # timeline every ~10 s
    print("\n   t  mph   rpm   tps   map    o2  state   spk  ltft")
    nxt = 0
    for d in data:
        if d["t"] >= nxt:
            nxt = d["t"] + 10
            print(f"{d['t']:4.0f} {d['mph']:4.0f} {d['rpm']:5.0f} {d['tps']:5.2f} {d['map']:5.2f} "
                  f"{d['o2']:5.2f} {d['o2s']:>6} {d['spk']:5.1f} {d['ltft']:5.1f}")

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
        print(f"  rpm {avg('rpm'):.0f}  tps {avg('tps'):.2f} V  MAP {avg('map'):.2f} psi "
              f"(vacuum {14.7 - avg('map'):.1f} psi)  spark {avg('spk'):.1f}°")
        if secs:
            print(f"  O2 mean {sum(o2)/len(o2):.2f} V, min {min(o2):.2f}, max {max(o2):.2f}; "
                  f"rich {100*rich/len(o2):.0f}%, lean {100*lean/len(o2):.0f}%, "
                  f"crossings {cross} ({60*cross/secs:.0f}/min at ~1.5 samples/s)")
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


def main() -> None:
    if len(sys.argv) < 2:
        sys.exit("usage: xj-drive-report <log.csv> [speed_scale]")
    path = sys.argv[1]
    speed_scale = float(sys.argv[2]) if len(sys.argv) > 2 else 1.0
    drive_report(path, speed_scale)


if __name__ == "__main__":
    main()
