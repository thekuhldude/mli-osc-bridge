"""Read back what onPC stored in every cue and compare it with the draft.

Needs no DMX output: onPC without MA hardware does not grant any universe, so light cannot be
measured there.  This proves the programming (values, steps, speed, phase, fades), not how
onPC plays it.  Uses ``GetPresetData``; checked against onPC 2.3.2.0.
"""
from __future__ import annotations

import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from mli_bridge.draft_adapter import DraftShow, FixtureLook
from mli_bridge.osc.client import MA3OscClient

RGB = ("ColorRGB_R", "ColorRGB_G", "ColorRGB_B")
DEFAULT_SPEED_HZ = 1.0        # 60 BPM; onPC stores no speed for it

_LUA = """
local f = io.open("{out}", "w")
local function put(...) f:write(table.concat({{...}}, "\\t"), "\\n") end
local ok, err = pcall(function()
  local sq = DataPool().Sequences:Ptr({seq})
  for i = 1, sq:Count() do
    local cue = sq:Ptr(i)
    local no = cue and tonumber((cue:Get("No", Enums.Roles.Display)))
    local part = no and no > 0 and cue:Ptr(1)
    if part then
      put("cue", no, tostring((part:Get("CueInFade"))))
      local data = GetPresetData(part, false, true)
      for fid, attrs in pairs(data and data.by_fixtures or {{}}) do
        for attr, a in pairs(attrs) do
          if type(a) == "table" then
            local row = {{ "value", tostring(fid), tostring(attr), tostring(a.speed), tostring(a.phase) }}
            for _, s in ipairs(a) do row[#row + 1] = tostring(s.absolute) .. "/" .. tostring(s.trans) end
            put(table.unpack(row))
          end
        end
      end
    end
  end
end)
if not ok then put("error", tostring(err)) end
put("done")
f:close()
"""


@dataclass
class Value:
    steps: list[tuple[float, float | None]]     # (percent, transition percent)
    speed_hz: float = DEFAULT_SPEED_HZ          # steps per second
    phase: float = 0.0


@dataclass
class StoredCue:
    fade: str = ""
    values: dict[tuple[int, str], Value] = field(default_factory=dict)


def read_cues(client: MA3OscClient, sequence_id: int, timeout_s: float = 30.0) -> dict[float, StoredCue] | None:
    with tempfile.TemporaryDirectory(prefix="mli_bridge_") as tmp:
        out, script = Path(tmp) / "cues.txt", Path(tmp) / "read_cues.lua"
        script.write_text(_LUA.format(out=out.as_posix(), seq=sequence_id), encoding="utf-8")
        client.send_command(f'LuaFile "{script.as_posix()}"')
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            text = out.read_text(encoding="utf-8", errors="replace") if out.exists() else ""
            if text.endswith("done\n"):
                return parse_cues(text)
            time.sleep(0.05)
    return None


def parse_cues(text: str) -> dict[float, StoredCue]:
    cues: dict[float, StoredCue] = {}
    current = StoredCue()
    for line in text.splitlines():
        kind, *rest = line.split("\t")
        if kind == "cue":
            current = cues[float(rest[0])] = StoredCue(rest[1])
        elif kind == "error":
            raise RuntimeError(f"onPC could not read the cues: {rest[0]}")
        elif kind == "value":
            fid, attr, speed, phase, *steps = rest
            current.values[int(fid), attr] = Value(
                [(_num(s.split("/")[0], -1), _num(s.split("/")[1], None)) for s in steps],
                _num(speed, DEFAULT_SPEED_HZ), _num(phase, 0.0))
    return cues


def _num(text: str, default):
    try:
        return float(text)
    except ValueError:
        return default


def _wanted(look: FixtureLook) -> dict[str, Value]:
    if look.effect == "dark":
        return {"Dimmer": Value([(0, None)])}
    level = look.level
    values = {a: Value([(c / 2.55, None)]) for a, c in zip(RGB, look.rgb)}
    if look.effect in ("none", "flash"):
        values["Dimmer"] = Value([(level, None)])
    elif look.effect == "color_change":
        values["Dimmer"] = Value([(level, None)])
        for i, a in enumerate(RGB):
            values[a] = Value([(c[i] / 2.55, 0) for c in look.colors], look.hz * len(look.colors))
    else:
        edge = 100 if look.effect in ("pulse", "chase") else 0
        values["Dimmer"] = Value([(level, edge), (0, edge)], look.hz * 2, look.phase_deg)
    return values


def compare_cues(show: DraftShow, stored: dict[float, StoredCue]) -> list[str]:
    """Everything that differs from the draft; empty = every value is right."""
    problems: list[str] = []
    for plan in show.cues:
        _compare(plan.number, plan.looks, 0.0, stored, problems)
        if plan.fade_out:
            _, fade, rest = plan.fade_out
            after = {f: FixtureLook(round(k.level * rest), k.rgb, "none") if rest else FixtureLook()
                     for f, k in plan.looks.items() if k.effect == "flash"}
            _compare(plan.number + 0.5, after, fade, stored, problems)
    dark = {f: FixtureLook() for f in show.cues[-1].looks}
    _compare(show.cues[-1].number + 1, dark, 0.0, stored, problems)
    return problems


def _compare(number: float, looks: dict[int, FixtureLook], fade: float,
             stored: dict[float, StoredCue], problems: list[str]) -> None:
    cue = stored.get(float(number))
    if cue is None:
        problems.append(f"cue {number:g} is missing")
        return
    if abs(_num(cue.fade, 0.0) - fade) > 0.011:
        problems.append(f"cue {number:g}: fade {cue.fade}, wanted {fade:g} s")
    wanted = {(f, a): v for f, look in looks.items() for a, v in _wanted(look).items()}
    for key in sorted(set(wanted) | set(cue.values)):
        want, have = wanted.get(key), cue.values.get(key)
        if want is None or have is None or not _same(want, have):
            problems.append(f"cue {number:g} fixture {key[0]} {key[1]}: stored {_text(have)}, wanted {_text(want)}")


def _same(want: Value, have: Value) -> bool:
    if len(want.steps) != len(have.steps):
        return False
    if any(abs(w[0] - h[0]) > 0.3 for w, h in zip(want.steps, have.steps)):
        return False
    if len(want.steps) == 1:
        return True
    turn = abs(want.phase - have.phase) % 360
    return (all(abs((h[1] if h[1] is not None else 100) - w[1]) < 1 for w, h in zip(want.steps, have.steps))
            and abs(want.speed_hz - have.speed_hz) <= 0.02 * want.speed_hz and min(turn, 360 - turn) < 1)


def _text(v: Value | None) -> str:
    if v is None:
        return "nothing"
    if len(v.steps) == 1:
        return f"{v.steps[0][0]:.1f} %"
    steps = ", ".join(f"{p:.0f} % (transition {'-' if t is None else format(t, '.0f')})" for p, t in v.steps)
    return f"[{steps}] at {v.speed_hz * 60:.0f} BPM, phase {v.phase:.0f}"
