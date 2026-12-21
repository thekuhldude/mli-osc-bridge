"""Build Sequence 1 (3 cues) + Timecode 1 (events at 1, 3, 5 s) only with /cmd strings.

After every command the objects are read back from onPC, so each line of the output says
what that command really stored. Stops if Timecode 1 exists or Sequence 1 has cues.

    uv run python probes/ma3_timecode/timecode1.py
"""
from __future__ import annotations

import argparse

from probe import Probe

CUES = {1: 1.0, 2: 3.0, 3: 5.0}      # cue number -> seconds
TICKS = 16777216                     # per second, confirmed on 2.3.2.0


def sequence_commands() -> list[str]:
    out = ["ClearAll"]
    for cue, seconds in CUES.items():
        out += [f"Store Sequence 1 Cue {cue} /NoConfirmation",
                f'Label Sequence 1 Cue {cue} "at {seconds:.0f}s"']
    return out


def structure_commands() -> list[str]:
    return ["Store Timecode 1 /NoConfirmation",
            "Store Timecode 1.1 /NoConfirmation",
            "Assign Sequence 1 At Timecode 1.1.1 /NoConfirmation",
            'Set Timecode 1 Property "LoopMode" "Off"']


def keyword_candidates() -> list[str]:
    """Events without Lua. Not in the manual; expected to store nothing."""
    return ["Store Timecode 1.1.1.1.1 /NoConfirmation",
            "Store Timecode 1.1.1.1.1.1 /NoConfirmation",
            'Set Timecode 1 "Time" "1"',
            "Store Timecode 1.1.1.1.1.1 /NoConfirmation"]


def event_commands() -> list[str]:
    """Inline Lua: still one /cmd string per event, no file needed."""
    out = ["Lua \"ObjectList('Timecode 1.1.1.1')[1]:Append('CmdSubTrack')\""]
    for cue, seconds in CUES.items():
        out.append(
            "Lua \"local e=ObjectList('Timecode 1.1.1.1.1')[1]:Append('CmdEvent') "
            f"e:Set('RawTime',{round(seconds * TICKS)}) e:Set('Token','Goto') "
            f"e:Set('CueDestination',ObjectList('Sequence 1 Cue {cue}')[1])\"")
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8000)
    args = ap.parse_args()
    from mli_bridge.osc.client import MA3OscClient
    p = Probe(MA3OscClient(args.host, args.port), dry_run=False)

    state = p.need("T0_before", """
if pool("Timecodes", 1) then log("BUSY Timecode 1 exists") end
local s = pool("Sequences", 1)
if s then for i = 1, count(s) do
  local no = tonumber(shown(child(s, i), "No"))
  if no and no > 0 then log("BUSY Sequence 1 has cue " .. no) end
end end""")
    if "BUSY" in state:
        raise SystemExit("Nothing changed.")

    groups = [("T1_sequence", sequence_commands(), 'dump_pool("Sequences", 1, 1)'),
              ("T2_structure", structure_commands(), 'dump_pool("Timecodes", 1, 5)'),
              ("T3_keywords", keyword_candidates(), 'dump_pool("Timecodes", 1, 5)'),
              ("T4_events", event_commands(), 'dump_pool("Timecodes", 1, 5)')]
    for name, commands, readback in groups:
        for i, command in enumerate(commands, 1):
            p.cmd(command)
            print(f"\n>>> {command}")
            p.need(f"{name}_{i}", readback)


if __name__ == "__main__":
    main()
