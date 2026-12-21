"""Turn a draft (``make_draft.py`` in MLI-cueplacement) into a :class:`ShowIntent`.

    draft -> look per cell -> look per fixture (rig.json) -> ShowIntent

All rules of the draft format live here:

* a state covers a box of cells; an empty axis means "no restriction", an empty group nothing
* where states overlap, the last one wins (same as the draft viewer)
* everything a cue does not light is dark, so every cue sets every fixture of the rig
* a flash is two cues: ``N`` at full level, ``N.5`` fades out (timing in rig.json)
"""
from __future__ import annotations

import json
import math
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mli_bridge.intent_schema import COLOR_MAP, CueIntent, Effect, EffectType, GroupState, ShowIntent
from mli_bridge.rig import COLUMNS, DEPTHS, HEIGHTS, Rig

EFFECTS = ("none", "pulse", "strobe", "chase", "color_change", "flash", "ab_switch")
DEFAULT_BPM = 120.0


class DraftError(ValueError):
    """The file is not a draft this bridge can read."""


@dataclass(frozen=True)
class FixtureLook:
    """What one fixture does during one cue.  ``effect`` is what is really written."""
    level: float = 0                               # dimmer percent
    rgb: tuple[int, int, int] = (0, 0, 0)
    effect: str = "dark"                           # dark, none, flash, pulse, strobe, ...
    colors: tuple[tuple[int, int, int], ...] = ()  # color_change only
    phase_deg: float = 0.0
    hz: float = 0.0                                # cycles per second of a repeating effect


@dataclass
class CuePlan:
    number: int
    start_s: float
    end_s: float
    looks: dict[int, FixtureLook]
    fade_out: tuple[float, float, float] | None = None   # flash: start, length, rest level factor


@dataclass
class DraftShow:
    intent: ShowIntent
    cues: list[CuePlan]
    warnings: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------

def load_draft(path: Path) -> dict[str, Any]:
    """Read a draft; files from ``draft_compare`` hold it one level down under "draft"."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise DraftError(f"{path} is not valid JSON: {exc}") from exc
    if isinstance(data, dict) and isinstance(data.get("draft"), dict):
        data = data["draft"]
    cues = data.get("cues") if isinstance(data, dict) else None
    if not isinstance(cues, list) or not cues:
        raise DraftError(f"{path} has no cues, so it is not a draft")
    _check_cues(cues)
    return data


def _check_cues(cues: list[dict[str, Any]]) -> None:
    previous = None
    for cue in cues:
        for key in ("cue_number", "start_s", "end_s", "states"):
            if key not in cue:
                raise DraftError(f"cue {cue.get('cue_number', '?')} has no '{key}'")
        number = cue["cue_number"]
        if not isinstance(number, int) or number < 1:
            raise DraftError(f"cue number {number!r} is not a whole number from 1")
        if not 0 <= cue["start_s"] < cue["end_s"]:
            raise DraftError(f"cue {number}: end_s must be after start_s")
        if previous and (number <= previous["cue_number"] or cue["start_s"] < previous["end_s"] - 0.0015):
            raise DraftError(f"cue {number} is not after cue {previous['cue_number']}")
        previous = cue
        for state in cue["states"]:
            _check_state(state, number)


def _check_state(state: dict[str, Any], number: int) -> None:
    group = state.get("group")
    if not isinstance(group, dict):
        raise DraftError(
            f"cue {number} uses the old format with a group name ({group!r}). "
            "Make the draft again with the current make_draft.py."
        )
    for axis, known in (("vertical", HEIGHTS), ("horizontal", COLUMNS), ("depth", DEPTHS)):
        unknown = set(group.get(axis) or []) - set(known)
        if unknown:
            raise DraftError(f"cue {number}: unknown {axis} {sorted(unknown)}")
    if state.get("effect") not in EFFECTS:
        raise DraftError(f"cue {number}: unknown effect {state.get('effect')!r}")
    if not state.get("colors"):
        raise DraftError(f"cue {number}: a state has no colour")
    level = state.get("intensity")
    if not isinstance(level, (int, float)) or not 0 <= level <= 100:
        raise DraftError(f"cue {number}: intensity {level!r} is not 0-100")


def _cells(group: dict[str, Any]) -> list[tuple[str, str]]:
    if group.get("all"):
        return [(h, c) for h in HEIGHTS for c in COLUMNS]
    rows, columns = group.get("vertical") or [], group.get("horizontal") or []
    if not rows and not columns:
        return []
    return [(h, c) for h in HEIGHTS if h in (rows or HEIGHTS)
            for c in COLUMNS if c in (columns or COLUMNS)]


# ---------------------------------------------------------------------------
# Adapting
# ---------------------------------------------------------------------------

class _Adapter:
    def __init__(self, rig: Rig, bpm: float) -> None:
        self.rig, self.bpm = rig, bpm
        self.place = _places(rig)
        self.warnings: Counter[str] = Counter()
        self.where: dict[str, list[int]] = {}

    def warn(self, text: str, cue: int) -> None:
        self.warnings[text] += 1
        cues = self.where.setdefault(text, [])
        if cue not in cues:
            cues.append(cue)

    def color(self, name: str, cue: int) -> tuple[int, int, int]:
        rgb = self.rig.colors.get(name) or COLOR_MAP.get(name)
        if rgb is None:
            raise DraftError(f"cue {cue}: colour {name!r} is unknown; add it to colors in rig.json")
        return tuple(rgb)

    def cue_looks(self, cue: dict[str, Any]) -> dict[int, FixtureLook]:
        number = cue["cue_number"]
        winner: dict[int, tuple] = {}
        for state in cue["states"]:
            if state.get("active") is False:
                continue
            depths = set(state["group"].get("depth") or DEPTHS)
            cells = _cells(state["group"])
            if not cells:
                self.warn("A state names no place, so it lights nothing", number)
            if len(depths) == 1 and any(not self.rig.shows_depth(h, c) for h, c in cells):
                self.warn("Depth (front/back) cannot be shown on this rig, the cell is lit anyway", number)
            look = (state["effect"], tuple(state["colors"]), float(state["intensity"]))
            for height, column in cells:
                for fid in self.rig.in_cell(height, column, depths):
                    winner[fid] = look

        looks = {fid: FixtureLook() for fid in self.rig.fixtures}
        # Equal looks form one group, so a chase runs across all boxes of the same look.
        for look in dict.fromkeys(winner.values()):
            looks.update(self._group([f for f in self.rig.fixtures if winner.get(f) == look], look, number))
        return looks

    def _group(self, fids: list[int], look: tuple, cue: int) -> dict[int, FixtureLook]:
        effect, names, level = look
        rgb = self.color(names[0], cue)
        if level == 0 or (rgb == (0, 0, 0) and len(names) == 1):
            return {fid: FixtureLook() for fid in fids}
        colors: tuple = ()
        phase = dict.fromkeys(fids, 0.0)

        if effect == "color_change":
            if len(set(names)) > 1:
                colors = tuple(self.color(n, cue) for n in names)
            else:
                self.warn("color_change with only one colour: shown as a static look", cue)
                effect = "none"
        elif len(names) > 1:
            self.warn("Several colours in one state: only the first is used", cue)
        if effect == "chase":
            columns = sorted({self.place[f][0] for f in fids})
            if len(columns) == 1:
                self.warn("chase on a single column: these fixtures pulse together", cue)
            for fid in fids:
                # A larger phase is further ahead, so the right side gets the smaller one.
                # Unverified in onPC until the light check has measured the direction.
                step = columns.index(self.place[fid][0])
                step = step if self.rig.chase_reverse else -step
                phase[fid] = (step * 360.0 / len(columns)) % 360.0
        if effect == "ab_switch":
            sides = {self.place[f][1] for f in fids}
            if len(sides) == 2:
                phase = {f: 180.0 if self.place[f][1] == "B" else 0.0 for f in fids}
            else:
                self.warn("ab_switch on one side only: shown as a static look", cue)
                effect = "none"
        hz = 0.0
        if effect not in ("none", "flash"):
            hz = self.bpm / 60.0 * getattr(self.rig.cycles_per_beat, effect)
        return {f: FixtureLook(level, rgb, effect, colors, phase[f], hz) for f in fids}


def _places(rig: Rig) -> dict[int, tuple[int, str]]:
    """Per fixture: position in its row from the left, and side A (left) or B (right)."""
    places: dict[int, tuple[int, str]] = {}
    for height in HEIGHTS:
        position = 0
        for column in COLUMNS:
            cell = rig.cells[height][column]
            layers = [cell] if isinstance(cell, list) else [cell[d] for d in DEPTHS]
            for layer in layers:                      # front and back share their positions
                for i, fid in enumerate(layer):
                    left_half = i < len(layer) / 2
                    side = {"left": "A", "right": "B"}.get(column, "A" if left_half else "B")
                    places[fid] = (position + i, side)
            position += max(len(layer) for layer in layers)
    return places


def _hex(rgb: tuple[int, int, int]) -> str:
    return "#{:02X}{:02X}{:02X}".format(*rgb)


def _states(looks: dict[int, FixtureLook], rig: Rig) -> list[GroupState]:
    """Group fixtures with the same look; static looks first, phasers after them."""
    groups: dict[tuple, list[int]] = {}
    for fid, look in looks.items():
        groups.setdefault((look.effect, look.rgb, look.level, look.colors), []).append(fid)
    states = []
    for (effect, rgb, level, colors), fids in sorted(
            groups.items(), key=lambda g: g[0][0] not in ("dark", "none", "flash")):
        static = effect in ("dark", "none", "flash")
        states.append(GroupState(
            fixtures=fids, intensity=round(level), color=_hex(rgb),
            effect=Effect() if static else Effect(
                type=EffectType(effect), cycles_per_beat=getattr(rig.cycles_per_beat, effect),
                colors=[_hex(c) for c in colors]),
            phase_deg=[] if static else [looks[f].phase_deg for f in fids],
        ))
    return states


def adapt_draft(draft: dict[str, Any], rig: Rig, bpm: float | None = None) -> DraftShow:
    """Translate a loaded draft for this rig."""
    adapter = _Adapter(rig, bpm or DEFAULT_BPM)
    intents: list[CueIntent] = []
    plans: list[CuePlan] = []
    for cue in draft["cues"]:
        number, start, end = cue["cue_number"], float(cue["start_s"]), float(cue["end_s"])
        plan = CuePlan(number, start, end, adapter.cue_looks(cue))
        plans.append(plan)
        intents.append(CueIntent(cue_number=number, start_s=start, duration_s=end - start,
                                 fade_s=0.0, states=_states(plan.looks, rig)))
        flashing = {f: k for f, k in plan.looks.items() if k.effect == "flash"}
        if not flashing:
            continue
        fade_at = round(start + rig.flash.hold_s, 3)
        length = math.floor(min(rig.flash.fade_s, end - fade_at) * 1000 + 1e-6) / 1000
        if fade_at >= end:
            adapter.warn("flash in a cue shorter than hold_s: no fade-out", number)
            continue
        rest = rig.flash.floor_pct / 100.0
        plan.fade_out = (fade_at, length, rest)
        intents.append(CueIntent(
            cue_number=number + 0.5, start_s=fade_at, duration_s=end - fade_at, fade_s=length,
            states=_states({f: FixtureLook(k.level * rest, k.rgb, "none" if rest else "dark")
                            for f, k in flashing.items()}, rig)))
    last = plans[-1]
    intents.append(CueIntent(cue_number=last.number + 1, start_s=last.end_s, duration_s=1.0, fade_s=0.0,
                             states=_states({f: FixtureLook() for f in rig.fixtures}, rig)))

    warnings = []
    for text, n in adapter.warnings.items():
        cues = adapter.where[text]
        more = f" and {len(cues) - 10} more" if len(cues) > 10 else ""
        warnings.append(f"{text} ({n}x; cue {', '.join(map(str, cues[:10]))}{more})")
    return DraftShow(ShowIntent(bpm=adapter.bpm, cues=intents), plans, warnings)
