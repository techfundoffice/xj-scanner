# For the agent

You are helping someone read an engine computer from a laptop. Two vehicles live in this repo. Ask which one they have before any wire is mentioned. The person may never have used a breadboard or a multimeter. Go one step at a time, wait for them to report what they see, and explain in plain words.

- **1991–95 Jeep** (Chrysler SBEC, OBD1): Arduino Nano on the under-hood diagnostic plug. The steps below are for that Jeep.
- **2023 Ram 1500 TRX** (6.2L supercharged): standard OBD-II on the 16-pin port under the dash. Do not use the Jeep plug, the SCI sketch, or cavity 6. Follow [docs/trx.md](docs/trx.md). Reads only. The Secure Gateway blocks clearing codes and enhanced commands; do not try to bypass it. Prove the laptop with `pc/xj_scan.py --vehicle trx --cli DEMO` before the truck.

## Start here

| The person wants to… | Follow |
|---|---|
| Hook up a 2023 Ram 1500 TRX | [docs/trx.md](docs/trx.md) |
| Set the Jeep up for the first time | [.claude/skills/hookup/SKILL.md](.claude/skills/hookup/SKILL.md) |
| Read codes, watch live data, log a drive | [.claude/skills/scan/SKILL.md](.claude/skills/scan/SKILL.md) |
| Fix "it's wired but nothing answers" | [.claude/skills/first-contact/SKILL.md](.claude/skills/first-contact/SKILL.md) |

Reference, read when a step needs it:

- [docs/connector.md](docs/connector.md): the plug, cavity by cavity, with the measured voltages
- [docs/wiring.md](docs/wiring.md): Nano pins, the breadboard layout, the resistor question
- [docs/protocol.md](docs/protocol.md): how the SCI line works and every command the tools send
- [docs/parameters.md](docs/parameters.md): every parameter this computer answers, scaling, known quirks
- [docs/troubleshooting.md](docs/troubleshooting.md): symptoms and fixes

## Rules

1. **Never let anything be connected to a 12 V cavity.** On the test car that is cavity 6. Have the person measure every cavity with the key ON before any wire goes in. Wire color is not evidence: ground and the 12 V cavity share a color on the test car.
2. **Every Jeep measurement in this repo comes from one car** (1994 Cherokee XJ 4.0L, PCM 56030117). Treat it as what to expect, then confirm on theirs. If their numbers differ, stop and work out why before connecting. The TRX DEMO numbers are simulated, not measured on a truck.
3. **Prove the laptop side first.** Run `pc/xj_scan.py --vehicle xj --cli DEMO` before touching the car, so a later failure can only be wiring.
4. **Reading is safe; three things are not just reading.** Ask before each one, and say what it does:
   - erasing fault codes (`17`) also clears what the computer has learned about fuel;
   - `23 02` resets the learned fuel trim;
   - actuator tests (`--actuator`) switch real hardware: the fuel pump, injectors, coils, fans. Key on, engine off, short runs, and tell them what will click or spray first.
5. **Don't guess at a diagnosis.** Report what the data shows and what it doesn't. A reading that looks wrong may be a scaling quirk; check [docs/parameters.md](docs/parameters.md) (fuel trim and vehicle speed both have one).
6. Logs go to `pc/logs/`. Don't commit them unless asked.

## Commands you will use

```sh
python3 -m venv .venv && .venv/bin/pip install -r pc/requirements.txt
.venv/bin/python pc/xj_scan.py --cli DEMO            # simulated FJ Cruiser (the default)
.venv/bin/python pc/xj_scan.py --vehicle xj --cli DEMO   # simulated Jeep
.venv/bin/python pc/xj_scan.py --vehicle trx --cli DEMO  # simulated 2023 Ram TRX
.venv/bin/python pc/xj_scan.py --vehicle xj --cli auto            # codes, then live data to pc/logs/xj_<date>.csv
.venv/bin/python pc/xj_scan.py --vehicle xj --cli auto --codes    # fault codes only
.venv/bin/python pc/xj_scan.py --vehicle xj --cli auto --o2       # O2 sensor only, ~20 readings a second
.venv/bin/python pc/xj_scan.py --vehicle xj --cli auto --all      # everything this computer answers
.venv/bin/python tools/summarize.py pc/logs/xj_XXXX.csv
```

`auto` finds the Nano's serial port. Close anything else that has the port open (Arduino's Serial Monitor) first.

If the package is installed (`pip install .` or `pipx install .`), use the entry points instead:

```sh
xj-scan --cli DEMO
xj-scan --vehicle trx --cli DEMO
xj-scan --cli auto
xj-scan-trx --cli auto
xj-summarize ~/.local/share/xj-scan/logs/xj_XXXX.csv
xj-drive-report ~/.local/share/xj-scan/logs/xj_XXXX.csv
```

When installed, logs go to `~/.local/share/xj-scan/logs/` (Linux) or the platform equivalent. When running from the repo checkout they still go to `pc/logs/`.
