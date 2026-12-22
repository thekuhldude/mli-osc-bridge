"""A small stand-in for onPC: runs the commands of a draft show and returns DMX samples.

Rules as in the 2.3 manual: one phaser beat = one step, transition = share of a step used to
reach its value, tracking keeps what a cue does not mention.  It knows nothing about drafts.
It cannot show that real onPC behaves this way; that is what check-show is for.
"""
from __future__ import annotations

import copy
import re

ATTRS = ("Dimmer", "ColorRGB_R", "ColorRGB_G", "ColorRGB_B")


class Sim:
    def __init__(self, commands: list[str]) -> None:
        self.programmer: dict = {}
        self.selection: list[int] = []
        self.step = 1
        self.cues: dict[float, dict] = {}
        self.fade: dict[float, float] = {}
        self.events: list[tuple[float, float]] = []
        for cmd in commands:
            self.run(cmd)

    def run(self, cmd: str) -> None:
        if cmd == "ClearAll":
            self.programmer, self.selection, self.step = {}, [], 1
        elif m := re.fullmatch(r"Fixture (\d+(?: \+ \d+)*)", cmd):
            self.selection = [int(x) for x in m[1].split(" + ")]
        elif m := re.fullmatch(r"Step (\d+)", cmd):
            self.step = int(m[1])
        elif m := re.fullmatch(r'Attribute "(\w+)" At (Absolute Decimal8|Absolute|Transition|Speed BPM|Phase) ([\d.]+)', cmd):
            attr, layer, value = m[1], m[2], float(m[3])
            assert attr in ATTRS and self.selection, cmd
            for fid in self.selection:
                a = self.programmer.setdefault(fid, {}).setdefault(attr, {"steps": {}})
                if layer.startswith("Absolute"):
                    value8 = value if layer.endswith("Decimal8") else value * 2.55
                    assert 0 <= value8 <= 255.001
                    a["steps"].setdefault(self.step, {})["v"] = value8
                elif layer == "Transition":
                    if len(a["steps"]) > 1:       # seen in onPC 2.3.2: ignored with a single step
                        a["steps"][self.step]["tr"] = value / 100
                else:
                    a["speed" if layer == "Speed BPM" else "phase"] = value
        elif m := re.fullmatch(r"Store Sequence \d+ Cue ([\d.]+) /NoConfirmation", cmd):
            assert self.programmer, "empty cue"
            assert float(m[1]) not in self.cues, "cue stored twice"
            self.cues[float(m[1])] = copy.deepcopy(self.programmer)
        elif m := re.fullmatch(r'Set Cue ([\d.]+) Sequence \d+ Property "CueFade" ([\d.]+)', cmd):
            self.fade[float(m[1])] = float(m[2])
        elif m := re.search(r"'RawTime',(\d+)\).*Cue ([\d.]+)'", cmd):
            self.events.append((int(m[1]) / 2**24, float(m[2])))
        else:
            assert re.match(r"Label |Set Cue [\d.]+ Sequence \d+ Property \"TrigType\" \"Go\"|Store Timecode "
                            r"|Assign Sequence |Set Timecode |Lua |Off Sequence ", cmd), f"unknown command: {cmd}"

    def tracked(self, number: float) -> dict:
        state: dict = {}
        for n in sorted(self.cues):
            if n <= number:
                for fid, attrs in self.cues[n].items():
                    for attr, a in attrs.items():
                        state.setdefault(fid, {}).setdefault(attr, {}).update(copy.deepcopy(a))
        return state

    @staticmethod
    def value(a: dict | None, t: float) -> float:
        if not a:
            return 0.0
        steps = [a["steps"][n] for n in sorted(a["steps"])]
        if len(steps) == 1:
            return steps[0]["v"]
        beat = t * a.get("speed", 60) / 60 - a.get("phase", 0) / 360 * len(steps)   # larger phase = later
        n, part = int(beat % len(steps)), beat % 1
        now, before, tr = steps[n]["v"], steps[n - 1]["v"], steps[n].get("tr", 1.0)
        return now if part >= tr else before + (now - before) * part / tr

    def sample(self, fixtures: list[int], until: float, dt: float = 0.03) -> str:
        """The same text the Lua sampler writes."""
        events = sorted(self.events)
        states = {n: self.tracked(n) for _, n in events}
        lines = []
        for i in range(round(until / dt)):
            t = i * dt
            past = [k for k, (at, _) in enumerate(events) if at <= t]
            cells = [f"{t:.2f}", "-"]
            if past:
                at, number = events[past[-1]]
                old = states[events[past[-2]][1]] if len(past) > 1 else {}
                mix = min(1.0, (t - at) / self.fade[number]) if self.fade[number] else 1.0
                cells[1] = f"  {number:g}"
            for fid in fixtures:
                if not past:
                    cells += ["0", "0", "0"]
                    continue
                v = {a: mix * self.value(states[number].get(fid, {}).get(a), t)
                     + (1 - mix) * self.value(old.get(fid, {}).get(a), t) for a in ATTRS}
                cells += [str(round(v[c] * v["Dimmer"] / 255)) for c in ATTRS[1:]]
            lines.append("\t".join(cells))
        return "\n".join(lines) + "\n"
