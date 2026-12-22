"""Measure what onPC really outputs and compare it with the draft.

A small Lua file, started about 30 times a second over ``/cmd``, appends one line per call:
timecode position, active cue, DMX value of every fixture channel.  The lines are read
after the song.  Position and light come from the same moment, so OSC delay does not matter.

Assumes 3 channels per fixture in the order red, green, blue with a virtual dimmer (the
"LED - RGB 8 bit" type in fixtures.txt).  The first colours of the test card prove or refute it.
"""
from __future__ import annotations

import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from mli_bridge.draft_adapter import CuePlan, DraftShow, FixtureLook
from mli_bridge.osc.client import MA3OscClient

TOLERANCE = 3           # of 255
SETTLE_S = 0.10         # a cue may need this long until its values are out
MAX_LATE_S = 0.05
SPEED_TOLERANCE = 0.10
NO_DMX = "light not measured"

_SAMPLE_LUA = """
local ok, line = pcall(function()
  local tc, sq = DataPool().Timecodes:Ptr({tc}), DataPool().Sequences:Ptr({seq})
  local cue = sq:CurrentChild()
  local out = {{ tostring((tc:Get("Cursor"))), cue and tostring((cue:Get("No", Enums.Roles.Display))) or "-" }}
  for _, a in ipairs({{ {addresses} }}) do out[#out + 1] = tostring(GetDMXValue(a[2], a[1], false) or "-") end
  return table.concat(out, "\\t")
end)
local f = io.open("{out}", "a")
if f then f:write(ok and line or ("error\\t" .. tostring(line)), "\\n") f:close() end
"""

_RIG_LUA = """
local f = io.open("{out}", "w")
local function put(...) f:write(table.concat({{...}}, "\\t"), "\\n") end
local ok, err = pcall(function()
  put("show", tostring(Root().ManetSocket.Showfile))
  for _, id in ipairs({{ {ids} }}) do
    local h = ObjectList("Fixture " .. id)[1]
    if h then
      put("fixture", id, tostring((h:Get("Patch", Enums.Roles.Display))), tostring((h:Get("PosX"))),
          tostring((h:Get("PosY"))), tostring((h:Get("PosZ"))))
    end
  end
end)
if not ok then put("error", tostring(err)) end
put("done")
f:close()
"""


@dataclass
class Samples:
    t: np.ndarray                 # seconds on the timecode
    cue: np.ndarray               # active cue number, nan = none
    dmx: dict[int, np.ndarray]    # fixture -> samples x 3 (red, green, blue), nan = no value


@dataclass
class Finding:
    cue: float
    fixture: int | None
    what: str
    wanted: str
    measured: str
    result: str                   # ok, FAIL, eye


# ---------------------------------------------------------------------------
# onPC side
# ---------------------------------------------------------------------------

def read_rig(client: MA3OscClient, ids: list[int], timeout_s: float = 5.0) -> tuple[str, dict[int, dict]] | None:
    """Name of the open show and ``{fixture: {patch, pos}}`` as onPC holds them."""
    with tempfile.TemporaryDirectory(prefix="mli_bridge_") as tmp:
        out, script = Path(tmp) / "rig.txt", Path(tmp) / "read_rig.lua"
        script.write_text(_RIG_LUA.format(out=out.as_posix(), ids=", ".join(map(str, ids))), encoding="utf-8")
        client.send_command(f'LuaFile "{script.as_posix()}"')
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            text = out.read_text(encoding="utf-8", errors="replace") if out.exists() else ""
            if text.endswith("done\n"):
                return parse_rig(text)
            time.sleep(0.02)
    return None


def parse_rig(text: str) -> tuple[str, dict[int, dict]]:
    show, fixtures = "", {}
    for line in text.splitlines():
        kind, *rest = line.split("\t")
        if kind == "show":
            show = rest[0]
        elif kind == "error":
            raise RuntimeError(f"onPC could not read the fixtures: {rest[0]}")
        elif kind == "fixture":
            fixtures[int(float(rest[0]))] = {
                "patch": rest[1].strip(), "pos": tuple(_number(v) for v in rest[2:5])}
    return show, fixtures


def _number(text: str) -> float:
    try:
        return float(text)
    except ValueError:
        return float("nan")


def parse_patch(patch: str) -> tuple[int, int]:
    """``"1.004"`` -> universe 1, address 4."""
    universe, address = patch.split(".")
    return int(universe), int(address)


def record(client: MA3OscClient, timecode_id: int, sequence_id: int, patch: dict[int, str],
           play: Callable[[], None], interval_s: float = 0.03) -> Samples:
    """Sample while *play* runs (it blocks until the show is over)."""
    order = list(patch)
    addresses = []
    for fid in order:
        universe, address = parse_patch(patch[fid])
        addresses += [f"{{{universe}, {address + i}}}" for i in range(3)]
    with tempfile.TemporaryDirectory(prefix="mli_bridge_", ignore_cleanup_errors=True) as tmp:
        out, script = Path(tmp) / "samples.txt", Path(tmp) / "sample.lua"
        script.write_text(_SAMPLE_LUA.format(out=out.as_posix(), tc=timecode_id, seq=sequence_id,
                                             addresses=", ".join(addresses)), encoding="utf-8")
        stop = threading.Event()

        def loop() -> None:
            while not stop.wait(interval_s):
                client.send_command(f'LuaFile "{script.as_posix()}"')

        thread = threading.Thread(target=loop, daemon=True)
        thread.start()
        try:
            play()
        finally:
            stop.set()
            thread.join()
            time.sleep(0.5)       # let onPC work off what is still queued
        text = out.read_text(encoding="utf-8", errors="replace") if out.exists() else ""
    return parse_samples(text, order)


def parse_samples(text: str, order: list[int]) -> Samples:
    rows = []
    for line in text.splitlines():
        cells = line.split("\t")
        if cells[0] == "error":
            raise RuntimeError(f"onPC could not measure: {' '.join(cells[1:])}")
        if len(cells) == 2 + 3 * len(order):
            rows.append([_seconds(cells[0])] + [_number(c) for c in cells[1:]])
    if not rows:
        raise RuntimeError("onPC returned no measurements")
    data = np.array(rows)
    data = data[np.isfinite(data[:, 0])]
    # Drop what was sampled before the start or after a rewind: keep the longest forward run.
    breaks = np.flatnonzero(np.diff(data[:, 0]) < -0.05) + 1
    data = max(np.split(data, breaks), key=len)
    return Samples(data[:, 0], data[:, 1],
                   {f: data[:, 2 + 3 * i: 5 + 3 * i] for i, f in enumerate(order)})


def _seconds(text: str) -> float:
    """``"63.37"``, ``"1:03.37"`` or ``"1m3.37"`` -> seconds (above one minute the form is unverified)."""
    total = 0.0
    for part in text.strip().rstrip("s").replace("h", ":").replace("m", ":").split(":"):
        value = _number(part)
        total = total * 60 + value
    return total


# ---------------------------------------------------------------------------
# Comparison
# ---------------------------------------------------------------------------

def compare(show: DraftShow, samples: Samples) -> list[Finding]:
    findings: list[Finding] = []
    if all(np.isnan(v).all() for v in samples.dmx.values()):
        note = Finding(0, None, NO_DMX, "", "onPC grants no DMX universe, compare by eye with cues.md", "eye")
        return [_check_time(plan, samples) for plan in show.cues] + [note]
    for plan in show.cues:
        findings.append(_check_time(plan, samples))
        inside = (samples.t >= plan.start_s + SETTLE_S) & (samples.t <= plan.end_s - 0.05)
        for fid, look in plan.looks.items():
            findings.append(_check_fixture(plan, fid, look, samples, inside))
        findings += _check_chase(plan, samples, inside)
    return findings


def _check_time(plan: CuePlan, s: Samples) -> Finding:
    wanted = f"{plan.start_s:.3f} s"
    active = np.flatnonzero((s.cue >= plan.number) & (s.cue < plan.number + 1))
    if not len(active):
        return Finding(plan.number, None, "start", wanted, "never active", "FAIL")
    first = active[0]
    latest = s.t[first] - plan.start_s
    earliest = s.t[first - 1] - plan.start_s if first else -np.inf   # not active yet at this moment
    bad = earliest > MAX_LATE_S or latest < -MAX_LATE_S
    return Finding(plan.number, None, "start", wanted, f"at most {latest * 1000:.0f} ms late",
                   "FAIL" if bad else "ok")


def _check_fixture(plan: CuePlan, fid: int, look: FixtureLook, s: Samples, inside: np.ndarray) -> Finding:
    full = np.array(look.rgb) * look.level / 100.0
    wanted = f"{look.effect} {_rgb(full)}"

    def finding(measured: str, result: str) -> Finding:
        return Finding(plan.number, fid, look.effect, wanted, measured, result)

    values = s.dmx[fid][inside]
    if len(values) and np.isnan(values).all():
        return finding("no DMX value", "eye")
    if len(values) < 2:
        return finding("too few samples", "eye")

    if look.effect in ("dark", "none"):
        worst = values[np.abs(values - full).max(axis=1).argmax()]
        return finding(_rgb(worst), "ok" if np.abs(worst - full).max() <= TOLERANCE else "FAIL")

    if look.effect == "flash":
        early = s.dmx[fid][(s.t >= plan.start_s) & (s.t <= plan.start_s + 0.25)]
        if not len(early):
            return finding("too few samples", "eye")
        peak, last = early[early.sum(axis=1).argmax()], values[-1]
        rest = plan.fade_out[2] if plan.fade_out else 1.0
        ok = (np.abs(peak - full).max() <= 0.15 * 255 and _hue_ok(peak, full)
              and np.all(last <= full * (rest + 0.15) + TOLERANCE))
        return finding(f"peak {_rgb(peak)}, end {_rgb(last)}", "ok" if ok else "FAIL")

    if look.effect == "color_change":
        far = max(min(np.abs(v - np.array(c) * look.level / 100.0).max() for c in look.colors) for v in values)
        seen = {min(range(len(look.colors)),
                    key=lambda i: np.abs(v - np.array(look.colors[i]) * look.level / 100.0).max()) for v in values}
        ok = far <= TOLERANCE and len(seen) == len(look.colors)
        return finding(f"{len(seen)} of {len(look.colors)} colours, off by {far:.0f}", "ok" if ok else "FAIL")

    # pulse, chase, strobe, ab_switch: brightness goes between 0 and full
    level = values.sum(axis=1) / max(full.sum(), 1)
    span = f"{level.min() * 100:.0f}-{level.max() * 100:.0f} %"
    times = s.t[inside]
    cycles = (times[-1] - times[0]) * look.hz
    rate = (len(times) - 1) / max(times[-1] - times[0], 1e-6)
    if cycles < 2 or rate < 3 * look.hz:
        why = "cue too short" if cycles < 2 else "too fast to sample"
        # In less than one full cycle a fixture need not reach its peak.
        lit = level.max() >= (0.85 if cycles >= 1 else 0.02) and _hue_ok(values[level.argmax()], full, 0.2)
        return finding(f"{span}, speed: {why}", "eye" if lit or cycles < 0.5 else "FAIL")
    hz = _dominant_hz(times, level, look.hz)
    ok = (level.min() <= 0.15 and level.max() >= 0.85 and level.max() <= 1.02
          and _hue_ok(values[level.argmax()], full) and abs(hz / look.hz - 1) <= SPEED_TOLERANCE)
    return finding(f"{span}, {hz:.2f} Hz (wanted {look.hz:.2f})", "ok" if ok else "FAIL")


def _check_chase(plan: CuePlan, s: Samples, inside: np.ndarray) -> list[Finding]:
    chasing = {f: k for f, k in plan.looks.items() if k.effect == "chase"}
    phases = sorted({k.phase_deg for k in chasing.values()})
    if len(phases) < 3:
        return []          # with two positions there is no direction
    times = s.t[inside]
    hz = next(iter(chasing.values())).hz
    wanted = "runs in the direction set in rig.json"
    if len(times) < 4 or (times[-1] - times[0]) * hz < 1.5:
        return [Finding(plan.number, None, "chase", wanted, "cue too short", "eye")]
    wave = np.exp(-2j * np.pi * hz * times)
    signs = []
    for fid, look in chasing.items():
        x = s.dmx[fid][inside].sum(axis=1)
        measured = np.angle(((x - x.mean()) * wave).sum())
        signs.append((-np.radians(look.phase_deg), measured))      # larger phase = later
    p, m = np.array(signs).T
    same, mirrored = abs(np.exp(1j * (m - p)).mean()), abs(np.exp(1j * (m + p)).mean())
    if np.isnan(same) or abs(same - mirrored) < 0.3:
        return [Finding(plan.number, None, "chase", wanted, "direction unclear", "eye")]
    if same > mirrored:
        return [Finding(plan.number, None, "chase", wanted, "as wanted", "ok")]
    return [Finding(plan.number, None, "chase", wanted,
                    "runs the other way", "FAIL")]


def _dominant_hz(t: np.ndarray, x: np.ndarray, near: float) -> float:
    candidates = np.linspace(near * 0.4, near * 2.2, 1500)
    power = np.abs(np.exp(-2j * np.pi * candidates[:, None] * t[None, :]) @ (x - x.mean()))
    return float(candidates[power.argmax()])


def _hue_ok(measured: np.ndarray, full: np.ndarray, tolerance: float = 0.05) -> bool:
    """Same colour, whatever the brightness."""
    if measured.max() <= 0 or full.max() <= 0:
        return False
    return bool(np.abs(measured / measured.max() - full / full.max()).max() <= tolerance)


def _rgb(values: np.ndarray) -> str:
    return "/".join("-" if np.isnan(v) else f"{v:.0f}" for v in values)


def report(findings: list[Finding], samples: Samples, title: str) -> str:
    """Markdown: verdict first, then everything that is not ok, then the full table."""
    count = {r: sum(f.result == r for f in findings) for r in ("ok", "FAIL", "eye")}
    gaps = np.diff(samples.t)
    typical = float(np.median(gaps)) if len(gaps) else float("nan")
    timing_only = " (timing only, light not measured)" if any(f.what == NO_DMX for f in findings) else ""
    lines = [
        f"# Light check: {title}", "",
        f"**{'PASS' if not count['FAIL'] else 'FAIL'}{timing_only}**: {count['ok']} ok, {count['FAIL']} failed, "
        f"{count['eye']} to check by eye.", "",
        f"{len(samples.t)} samples, typically {typical * 1000:.0f} ms apart, longest gap "
        f"{(gaps.max() if len(gaps) else 0) * 1000:.0f} ms. DMX values are 0-255 as red/green/blue.", "",
    ]
    header = ["| Cue | Fixture | Wanted | Measured | Result |", "|---|---|---|---|---|"]

    def row(f: Finding) -> str:
        what = f.wanted if f.fixture is not None else f"{f.what} {f.wanted}"
        return f"| {f.cue:g} | {f.fixture or 'all'} | {what} | {f.measured} | {f.result} |"

    for heading, wanted in (("Failed", "FAIL"), ("Check by eye", "eye")):
        rows = [row(f) for f in findings if f.result == wanted]
        if rows:
            lines += [f"## {heading}", "", *header, *rows, ""]
    return "\n".join([*lines, "## All", "", *header, *map(row, findings), ""])
