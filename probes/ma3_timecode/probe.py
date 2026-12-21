"""Timecode feasibility probe for grandMA3 onPC 2.3.2 (Phase 0, throw-away).

Each phase sends /cmd commands through the existing MA3OscClient, then runs a small
Lua file inside onPC that writes what is REALLY stored to
``outputs/ma3_probe/results/<name>.txt``. The protocol for running it is in
``probes/ma3_timecode/PROTOCOL.md``.

    uv run python probes/ma3_timecode/probe.py ping
    uv run python probes/ma3_timecode/probe.py auto          # structure .. play
    uv run python probes/ma3_timecode/probe.py auto --dry-run

Only Sequence / Timecode / Sound numbers 901-906 are written. The probe stops if one
of them is already in use by something it did not create.
"""
from __future__ import annotations

import argparse
import json
import math
import shutil
import struct
import sys
import time
import wave
import xml.etree.ElementTree as ET
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(REPO / "src"))

OUT = REPO / "outputs" / "ma3_probe"
LIBRARY = Path(r"C:\ProgramData\MALightingTechnology\gma3_library")

# (seconds, cue). Deliberately not round: shows whether a route keeps precision.
EVENTS = [(1.0, 1), (3.033, 2), (5.512345, 3)]
SEQ = 901            # probe sequence, 3 cues
TC_LUA = 901         # structure by /cmd, events by Lua
TC_CMD = 902         # can /cmd alone create events?
TC_REIMPORT = 903    # import of an unchanged export
TC_EDITED = 904      # import of an XML edited outside MA3
TC_RECORD = 905      # recorded in real time
TC_DRIFT = 906       # long run
NUMBERS = range(901, 907)
XML_SHIFT_S = 0.25


def lua_events(events) -> str:
    return "{" + ", ".join(f"{{{t!r}, {c}}}" for t, c in events) + "}"


def shift_event_times(xml_text: str, shift_s: float) -> tuple[str, int]:
    """Add shift_s to the Time of every CmdEvent. Returns (xml, number changed)."""
    root = ET.fromstring(xml_text.lstrip("\ufeff"))
    changed = 0
    for event in root.iter("CmdEvent"):
        try:
            value = float(event.get("Time", ""))
        except ValueError:
            continue
        event.set("Time", f"{value + shift_s:.6f}")
        changed += 1
    body = ET.tostring(root, encoding="unicode")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + body + "\n", changed


def write_click_wav(path: Path, times, length_s: float = 8.0, rate: int = 48000) -> None:
    """Silence with a 30 ms beep at each event time."""
    samples = [0] * int(length_s * rate)
    for t in times:
        start = int(round(t * rate))
        for i in range(int(0.03 * rate)):
            samples[start + i] = int(20000 * math.sin(2 * math.pi * 1000 * i / rate))
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(struct.pack(f"<{len(samples)}h", *samples))


def fit_slope(xs, ys) -> float:
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sum((x - mx) ** 2 for x in xs)


class Probe:
    def __init__(self, client, dry_run: bool, gap_s: float = 0.15, wait_s: float = 6.0):
        self.client, self.dry, self.gap, self.wait = client, dry_run, gap_s, wait_s
        self.stamp = time.strftime("%Y%m%d_%H%M%S")
        self.lua_lib = (HERE / "lib.lua").read_text(encoding="utf-8")
        self.template = None     # how a Lua file is started; found by _start_template
        if not dry_run:
            for sub in ("generated", "results", "exports"):
                (OUT / sub).mkdir(parents=True, exist_ok=True)
            self.log_path = OUT / f"sent_{self.stamp}.jsonl"

    # ---------------------------------------------------------------- transport

    def cmd(self, command: str) -> float:
        """Send one command line; returns the perf_counter time of sending."""
        t = time.perf_counter()
        if self.dry:
            print("  /cmd", command)
            return t
        self.client.send_command(command)
        with self.log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"t": time.strftime("%H:%M:%S"), "cmd": command}) + "\n")
        time.sleep(self.gap)
        return t

    def lua(self, name: str, body: str, show: bool = True) -> str | None:
        """Run a Lua body inside onPC and return what it logged (None = no answer)."""
        if self.dry:
            print(f"  [Lua {name}]")
            return ""
        out = OUT / "results" / f"{name}.txt"
        script = OUT / "generated" / f"{name}.lua"
        out.unlink(missing_ok=True)
        script.write_text(
            f'local OUT = "{out.as_posix()}"\n{self.lua_lib}\n'
            f"try(\"main\", function()\n{body}\nend)\nlog(\"DONE\")\n",
            encoding="utf-8",
        )
        templates = [self.template] if self.template else [
            'LuaFile "{p}"', "Lua \"dofile('{p}')\""]
        for template in templates:
            self.cmd(template.format(p=script.as_posix()))
            text = self._await(out)
            if text is not None:
                self.template = template
                if show:
                    print(text)
                return text
        return None

    def _await(self, out: Path) -> str | None:
        deadline = time.perf_counter() + self.wait
        while time.perf_counter() < deadline:
            if out.exists():
                text = out.read_text(encoding="utf-8", errors="replace")
                if text.rstrip().endswith("DONE"):
                    return text
            time.sleep(0.02)
        return None

    def need(self, name: str, body: str) -> str:
        text = self.lua(name, body)
        if text is None:
            raise SystemExit(
                f"\nNo answer from onPC for '{name}'.\n"
                "  1. Is onPC running, OSC 'Enable Input' on, 'Receive Command' = Yes, port 8000?\n"
                "  2. Did the Command Line History show the LuaFile line? Please send me that line "
                "and any red text below it."
            )
        return text

    # ------------------------------------------------------------------- guards

    def guard(self, kinds_numbers) -> None:
        """Stop if a pool number is used by something that is not from this probe."""
        checks = "\n".join(
            f'do local h = pool("{k}", {n}); if h then local nm = tostring(shown(h, "Name"))\n'
            f'  if nm:sub(1, 9) ~= "MLI_PROBE" then log("OCCUPIED {k} {n} " .. nm)\n'
            f'  else log("REUSE {k} {n}") end end end' for k, n in kinds_numbers)
        text = self.need("guard", checks)
        if "OCCUPIED" in text:
            raise SystemExit("Pool numbers already in use (see above). Nothing was changed.")
        if "REUSE" in text:
            raise SystemExit("Probe objects from an earlier run exist. Run the 'cleanup' phase first.")

    def build_structure(self, tc: int) -> None:
        # Store Timecode N.G and Assign ... At Timecode N.G.T are used by MA's own shipped tests.
        self.cmd(f"Store Timecode {tc} /NoConfirmation")
        self.cmd(f'Label Timecode {tc} "MLI_PROBE_{tc}"')
        self.cmd(f"Store Timecode {tc}.1 /NoConfirmation")
        self.cmd(f"Assign Sequence {SEQ} At Timecode {tc}.1.1 /NoConfirmation")
        self.cmd(f'Set Timecode {tc} Property "LoopMode" "Off"')

    # ------------------------------------------------------------------- phases

    def ping(self) -> None:
        """Does /cmd -> Lua -> file work at all, and what does this version offer?"""
        self.cmd("Echo MLI-PROBE")
        self.need("ping", """
log("Version " .. tostring(quiet(function() return Version() end)))
for _, d in ipairs(GetObjApiDescriptor()) do
  local n = tostring(d[1])
  if n == "Append" or n == "Acquire" or n == "Aquire" or n == "Create" or n == "Insert"
     or n == "Import" or n == "Export" or n == "Set" or n == "Get" then
    log("API " .. n .. " args=" .. tostring(d[2]) .. " returns=" .. tostring(d[3]))
  end
end
try("tokens", function()
  for k, v in pairs(Enums.AssignmentTimecodeFunctions) do log("TOKEN " .. tostring(k) .. "=" .. tostring(v)) end
end)
for _, kind in ipairs({ "Sequences", "Timecodes" }) do
  local used = {}
  local p = DataPool()[kind]
  for i = 1, count(p) do if child(p, i) then used[#used + 1] = i end end
  log(kind .. " in use: " .. table.concat(used, " "))
end""")

    def structure(self) -> None:
        """3 cues + an empty timecode show with one track, all by /cmd."""
        self.guard([("Sequences", SEQ), ("Timecodes", TC_LUA)])
        self.cmd("ClearAll")
        # Cue 2 uses the 0-255 numbers the bridge sends today: the export shows what MA3 keeps.
        for cue, (r, g, b) in {1: (100, 50, 0), 2: (255, 150, 0), 3: (0, 0, 100)}.items():
            self.cmd("Fixture 1 Thru 4 At 100")
            for channel, value in zip("RGB", (r, g, b)):
                self.cmd(f'Attribute "ColorRGB_{channel}" At {value}')
            self.cmd(f"Store Sequence {SEQ} Cue {cue} /NoConfirmation")
            self.cmd("ClearAll")
        self.cmd(f'Label Sequence {SEQ} "MLI_PROBE_{SEQ}"')
        self.cmd(f'Set Cue 2 Sequence {SEQ} Property "CueFade" 0.5')
        self.build_structure(TC_LUA)
        self.cmd(f"List Timecode {TC_LUA}.1")
        self.need("A_structure", f'dump_pool("Sequences", {SEQ}, 1)\ndump_pool("Timecodes", {TC_LUA}, 5)')

    def cmdevents(self) -> None:
        """UNVERIFIED candidates: can /cmd alone create an event?"""
        self.guard([("Timecodes", TC_CMD), ("Sequences", TC_CMD)])
        self.cmd(f"Store Sequence {TC_CMD} Cue 1 /NoConfirmation")
        self.cmd(f'Label Sequence {TC_CMD} "MLI_PROBE_{TC_CMD}"')
        self.build_structure(TC_CMD)
        t = f"{TC_CMD}.1.1"
        candidates = [
            f"Store Timecode {t}.1 /NoConfirmation",
            f"Store Timecode {t}.1.1 /NoConfirmation",
            f"Store Timecode {t}.1.1.1 /NoConfirmation",
            f'Set Timecode {t}.1.1.1 Property "Time" "1"',
            f"Store Sequence {TC_CMD} Cue 1 Timecode {TC_CMD} At 00:00:01.00 /NoConfirmation",
        ]
        for i, candidate in enumerate(candidates, 1):
            self.cmd(candidate)
            self.need(f"B{i}_cmdevents",
                      f"log([[after: {candidate}]])\n"
                      f'dump_pool("Timecodes", {TC_CMD}, 5)\ndump_pool("Sequences", {TC_CMD}, 1)')
        self.cmd(f"List Timecode {t}")

    def luaevents(self) -> None:
        """Add the three events with Lua, then export both objects."""
        self.need("C_luaevents", f"add_events({TC_LUA}, {SEQ}, {lua_events(EVENTS)})")
        self.need("C_after", f'dump_pool("Timecodes", {TC_LUA}, 5)')
        self.cmd(f"List Timecode {TC_LUA}.1.1")
        self.export("Timecode", TC_LUA, "timecodes", "tc")
        self.export("Sequence", SEQ, "sequences", "seq")

    def export(self, kind: str, number: int, folder: str, short: str) -> None:
        name = f"mli_probe_{short}{number}_{self.stamp}"
        self.cmd(f'Export {kind} {number} "{name}"')
        if self.dry:
            return
        source = LIBRARY / "datapools" / folder / f"{name}.xml"
        for _ in range(30):
            if source.exists() and source.stat().st_size:
                time.sleep(0.2)
                shutil.copy2(source, OUT / "exports" / f"{short}{number}.xml")
                print(f"exported {source}")
                return
            time.sleep(0.1)
        print(f"NO EXPORT FILE at {source}")

    def importxml(self) -> None:
        """Import the export unchanged (903), then a version edited outside MA3 (904)."""
        self.guard([("Timecodes", TC_REIMPORT), ("Timecodes", TC_EDITED)])
        folder = LIBRARY / "datapools" / "timecodes"
        if self.dry:
            print("  [edit exported XML: every event +0.25 s]")
            names = {TC_REIMPORT: "unchanged.xml", TC_EDITED: "edited.xml"}
        else:
            exported = OUT / "exports" / f"tc{TC_LUA}.xml"
            if not exported.exists():
                print("SKIPPED: nothing to import, phase 'luaevents' exported no file.")
                return
            text = exported.read_text(encoding="utf-8-sig")
            edited, changed = shift_event_times(text, XML_SHIFT_S)
            print(f"edited XML: {changed} event time(s) shifted by {XML_SHIFT_S} s")
            names = {n: f"mli_probe_import{n}_{self.stamp}.xml" for n in (TC_REIMPORT, TC_EDITED)}
            (folder / names[TC_REIMPORT]).write_text(text, encoding="utf-8")
            (folder / names[TC_EDITED]).write_text(edited, encoding="utf-8")
        for number, name in names.items():
            self.cmd(f'Import Timecode Library "{name}" At Timecode {number} /NoConfirmation')
            # Keep the guard prefix, whatever name the file carried.
            self.cmd(f'Label Timecode {number} "MLI_PROBE_{number}"')
            self.need(f"D_import{number}", f'dump_pool("Timecodes", {number}, 5)')

    def record(self) -> None:
        """Fallback route: MA3 records Go+ commands in real time (about 5 s)."""
        self.guard([("Timecodes", TC_RECORD)])
        self.cmd(f"Off Sequence {SEQ}")
        self.cmd(f"Store Timecode {TC_RECORD} /NoConfirmation")
        self.cmd(f'Label Timecode {TC_RECORD} "MLI_PROBE_{TC_RECORD}"')
        self.cmd(f"Record Timecode {TC_RECORD}")
        for _ in range(3):
            if not self.dry:
                time.sleep(1.0)
            self.cmd(f"Go+ Sequence {SEQ}")
        self.cmd(f"Record Off Timecode {TC_RECORD}")
        self.cmd(f"Off Sequence {SEQ}")
        self.need("E_record", f'dump_pool("Timecodes", {TC_RECORD}, 5)')

    def sample(self, tc: int, name: str) -> dict | None:
        """Cursor and active cue right now. None if onPC did not answer."""
        t = time.perf_counter()
        text = self.lua(name, f"""
local tc, sq = pool("Timecodes", {tc}), pool("Sequences", {SEQ})
log("cursor=" .. tostring(shown(tc, "Cursor")))
log("rawcursor=" .. tostring(raw(tc, "Cursor")))
local cue = quiet(function() return sq:CurrentChild() end)
log("cue=" .. (cue and tostring(shown(cue, "No")) or "none"))""", show=False)
        if text is None:
            return None
        fields = dict(line.split("=", 1) for line in text.splitlines() if "=" in line)
        return {"pc_s": t, **fields}

    def play(self) -> None:
        """Run Timecode 901 once (7 s) and watch which cue is active."""
        self.cmd(f"Off Sequence {SEQ}")
        self.cmd(f"Top Timecode {TC_LUA}")
        start = self.cmd(f"Go Timecode {TC_LUA}")
        if self.dry:
            return
        rows = []
        while time.perf_counter() - start < 7.0:
            row = self.sample(TC_LUA, "F_sample")
            if row is None:
                raise SystemExit("onPC stopped answering during playback.")
            row["pc_s"] = round(row["pc_s"] - start, 3)
            rows.append(row)
            print(f"  PC {row['pc_s']:6.3f} s   cursor {row.get('cursor')}   cue {row.get('cue')}")
            time.sleep(0.2)
        (OUT / "results" / "F_play.json").write_text(json.dumps(rows, indent=1), encoding="utf-8")
        print("Expected: cue 1 from 1.0 s, cue 2 from 3.03 s, cue 3 from 5.51 s.")

    def sound(self) -> None:
        """Put a click track into Timecode 901 so MA3 plays audio and cues together."""
        name = f"mli_probe_click_{self.stamp}.wav"
        if not self.dry:
            write_click_wav(LIBRARY / "media" / "sounds" / name, [t for t, _ in EVENTS])
        # UNVERIFIED: analogous to MA's shipped 'import lib <file> at <image>' tests.
        self.cmd(f'Import Sound Library "{name}" At Sound 901 /NoConfirmation')
        self.cmd(f"Store Timecode {TC_LUA}.1.2 /NoConfirmation")
        self.cmd(f"Assign Sound 901 At Timecode {TC_LUA}.1.2 /NoConfirmation")
        self.need("H_sound", f'dump_pool("Timecodes", {TC_LUA}, 5)')
        self.cmd(f"Off Sequence {SEQ}")
        self.cmd(f"Top Timecode {TC_LUA}")
        self.cmd(f"Go Timecode {TC_LUA}")
        print("Listen: 3 beeps. Does each beep come exactly when the colour changes?")

    def drift(self, seconds: float) -> None:
        """Compare the MA3 timecode cursor with the PC clock over several minutes."""
        self.guard([("Timecodes", TC_DRIFT)])
        self.build_structure(TC_DRIFT)
        self.need("G_setup", f"add_events({TC_DRIFT}, {SEQ}, {{{{{seconds + 20!r}, 1}}}})")
        self.cmd(f'Set Timecode {TC_DRIFT} Property "Duration" "{seconds + 30:.0f}"')
        self.cmd(f"Top Timecode {TC_DRIFT}")
        start = self.cmd(f"Go Timecode {TC_DRIFT}")
        if self.dry:
            return
        rows = []
        while time.perf_counter() - start < seconds:
            row = self.sample(TC_DRIFT, "G_sample")
            if row:
                row["pc_s"] -= start
                rows.append(row)
                print(f"  PC {row['pc_s']:8.3f} s   cursor {row.get('cursor')}   raw {row.get('rawcursor')}")
            time.sleep(min(5.0, seconds / 6))
        self.cmd(f"Off Timecode {TC_DRIFT}")
        (OUT / "results" / "G_drift.json").write_text(json.dumps(rows, indent=1), encoding="utf-8")
        points = [(r["pc_s"], c) for r in rows if (c := parse_time(r.get("cursor"))) is not None]
        if len(points) < 3:
            print("Too few readable samples for a drift estimate; raw values are in G_drift.json.")
            return
        slope = fit_slope(*zip(*points))
        print(f"MA3 cursor vs PC clock: {(slope - 1) * 1000 * 60:+.1f} ms per minute "
              f"({len(points)} samples over {points[-1][0]:.0f} s)")

    def cleanup(self) -> None:
        """Delete probe objects (only those named MLI_PROBE...) from the open show."""
        self.need("cleanup", f"""
for _, spec in ipairs({{ {{"Timecodes", "Timecode"}}, {{"Sequences", "Sequence"}} }}) do
  for n = {NUMBERS[0]}, {NUMBERS[-1]} do
    local h = pool(spec[1], n)
    if h and tostring(shown(h, "Name")):sub(1, 9) == "MLI_PROBE" then
      log("delete " .. spec[2] .. " " .. n .. " -> " .. tostring(Cmd("Delete " .. spec[2] .. " " .. n .. " /NoConfirmation")))
    end
  end
end""")


def parse_time(text: str | None) -> float | None:
    """'1m02.50', '1:02.50' or '62.5' -> seconds."""
    if not text:
        return None
    total = 0.0
    try:
        for part in text.strip().lower().rstrip("s").replace("h", ":").replace("m", ":").split(":"):
            total = total * 60 + float(part)
    except ValueError:
        return None
    return total


AUTO = ["ping", "structure", "luaevents", "importxml", "play", "record", "cmdevents"]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("phase", choices=["auto", *AUTO, "sound", "drift", "cleanup"])
    ap.add_argument("--host", help="default: MA3_HOST from .env")
    ap.add_argument("--port", type=int)
    ap.add_argument("--seconds", type=float, default=180.0, help="length of the drift phase")
    ap.add_argument("--dry-run", action="store_true", help="print the commands, send nothing")
    args = ap.parse_args()

    client = None
    if not args.dry_run:
        from mli_bridge.osc.client import MA3OscClient
        from mli_bridge.settings import get_settings
        s = get_settings()
        client = MA3OscClient(args.host or s.ma3_host, args.port or s.ma3_port)
        print(f"sending to {client.host}:{client.port}")

    probe = Probe(client, args.dry_run)
    for phase in AUTO if args.phase == "auto" else [args.phase]:
        print(f"\n=== {phase}: {getattr(Probe, phase).__doc__}")
        if phase == "drift":
            probe.drift(args.seconds)
        else:
            getattr(probe, phase)()
    print("\nFinished. Results: outputs/ma3_probe/")


if __name__ == "__main__":
    main()
