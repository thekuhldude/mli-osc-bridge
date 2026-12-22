"""Draft -> rig -> commands, checked with a simulated console."""
from __future__ import annotations

import copy
import json
import random
import re
from pathlib import Path

import pytest

from mli_bridge.draft_adapter import EFFECTS, DraftError, adapt_draft, load_draft
from mli_bridge.intent_schema import COLOR_MAP
from mli_bridge.intent_to_ma3 import translate_draft_show
from mli_bridge.light_check import compare, parse_samples
from mli_bridge.rig import COLUMNS, HEIGHTS, Rig, RigError, load_rig
from tests.ma3_sim import Sim

ROOT = Path(__file__).parents[1]
RIG = load_rig(ROOT / "rig.json")
CELL = {(h, c): RIG.cells[h][c] for h in HEIGHTS for c in COLUMNS}
DRAFT_COLORS = ["red", "orange", "yellow", "green", "cyan", "lightblue", "blue", "violet",
                "magenta", "pink", "white", "off"]


def state(v=(), h=(), colors=("white",), effect="none", intensity=100, depth=(), all_=False):
    return {"group": {"all": all_, "vertical": list(v), "horizontal": list(h), "depth": list(depth)},
            "colors": list(colors), "effect": effect, "intensity": intensity, "active": True}


def draft(*cues, length=2.0, start=1.0):
    return {"cues": [{"cue_number": i + 1, "start_s": start + i * length, "end_s": start + (i + 1) * length,
                      "states": list(s)} for i, s in enumerate(cues)]}


def commands(d, rig=RIG, bpm=120):
    return [c for _, c in translate_draft_show(adapt_draft(d, rig, bpm).intent, 7, 8, "x")]


def simulate(d, rig=RIG, bpm=120):
    show = adapt_draft(d, rig, bpm)
    text = Sim(commands(d, rig, bpm)).sample(rig.fixtures, show.intent.cues[-1].start_s + 0.5)
    samples = parse_samples(text, rig.fixtures)
    return show, samples, compare(show, samples)


def failed(findings):
    return [f for f in findings if f.result == "FAIL"]


# ------------------------------------------------------------------ looks

def test_every_cell_lights_exactly_its_fixtures():
    for (h, c), ids in CELL.items():
        looks = adapt_draft(draft([state([h], [c])]), RIG).cues[0].looks
        assert {f for f, k in looks.items() if k.effect != "dark"} == set(ids)
        assert set(looks) == set(range(1, 13))


def viewer(states):
    """Port of spatialCells in MLI-grideditor cue_look.js, without depth."""
    cells = {}
    for st in states:
        g = st["group"]
        if not g["all"] and not g["vertical"] and not g["horizontal"]:
            continue
        for h in (HEIGHTS if g["all"] or not g["vertical"] else g["vertical"]):
            for c in (COLUMNS if g["all"] or not g["horizontal"] else g["horizontal"]):
                cells[h, c] = (st["colors"][0], st["intensity"])
    return cells


def test_random_drafts_match_the_viewer():
    rnd = random.Random(4)
    for _ in range(300):
        states = [state(rnd.sample(HEIGHTS, rnd.randint(0, 3)), rnd.sample(COLUMNS, rnd.randint(0, 3)),
                        [rnd.choice(DRAFT_COLORS)], "none", rnd.choice([25, 50, 75, 100]),
                        all_=rnd.random() < 0.1) for _ in range(rnd.randint(0, 5))]
        looks, cells = adapt_draft(draft(states), RIG).cues[0].looks, viewer(states)
        for cell, ids in CELL.items():
            color, level = cells.get(cell, ("off", 0))
            for fid in ids:
                if color == "off":
                    assert looks[fid].effect == "dark"
                else:
                    rgb = RIG.colors.get(color) or COLOR_MAP[color]
                    assert (looks[fid].rgb, looks[fid].level) == (tuple(rgb), level)


def test_empty_cue_and_end_of_show_are_dark():
    _, samples, findings = simulate(draft([state(all_=True)], [], [state(["mid"])]))
    assert not failed(findings)
    for t, dark in ((2.0, False), (4.0, True), (6.0, False), (7.3, True)):
        i = abs(samples.t - t).argmin()
        assert all(v[i].sum() == 0 for v in samples.dmx.values()) == dark


def test_depth_is_reported_or_used_if_the_rig_has_it():
    d = draft([state(["truss"], ["center"], depth=["back"])])
    show = adapt_draft(d, RIG)
    assert any("Depth" in w for w in show.warnings) and show.cues[0].looks[6].effect == "none"
    cells = copy.deepcopy(RIG.cells)
    cells["truss"]["center"] = {"front": [6], "back": [7]}
    show = adapt_draft(d, Rig(cells=cells))
    assert not show.warnings
    assert (show.cues[0].looks[6].effect, show.cues[0].looks[7].effect) == ("dark", "none")


# ------------------------------------------------------------------ whole shows

@pytest.mark.parametrize("effect", EFFECTS)
@pytest.mark.parametrize("color", DRAFT_COLORS)
def test_every_effect_and_colour_gives_the_right_light(effect, color):
    colors = [color, "white"] if effect == "color_change" else [color]
    _, _, findings = simulate(draft([state(all_=True, colors=colors, effect=effect)],
                                    [state(["mid"], colors=["red"], intensity=50)], length=5.0))
    assert not failed(findings)


def test_card_passes_and_is_fully_measured():
    show, _, findings = simulate(load_draft(ROOT / "examples/testcard.json"))
    assert not failed(findings) and not show.warnings
    assert any(f.what == "chase" and f.result == "ok" for f in findings)


def test_random_shows_with_effects_mixed_in_one_cue():
    rnd = random.Random(11)
    cues = [[state(rnd.sample(HEIGHTS, rnd.randint(1, 3)), rnd.sample(COLUMNS, rnd.randint(1, 3)),
                   rnd.sample(DRAFT_COLORS[:-1], 2), rnd.choice(EFFECTS), rnd.choice([25, 50, 75, 100]))
             for _ in range(rnd.randint(0, 4))] for _ in range(40)]
    _, _, findings = simulate(draft(*cues))
    assert not failed(findings)


def test_the_light_check_notices_wrong_light():
    d = draft([state(["truss"], colors=["orange"])], [state(["mid"], effect="chase")], length=6.0)
    show, good = adapt_draft(d, RIG, 120), commands(d)

    def run(change):
        text = Sim([change(c) for c in good]).sample(RIG.fixtures, 13.5)
        return {f.what for f in failed(compare(show, parse_samples(text, RIG.fixtures)))}

    assert run(lambda c: c) == set()
    assert run(lambda c: c.replace("Decimal8 100", "Decimal8 110")) == {"none"}
    assert run(lambda c: c.replace("Fixture 5 + 6 + 7 + 8", "Fixture 5 + 6 + 7")) == {"none"}
    assert run(lambda c: c.replace("Speed BPM 60", "Speed BPM 120")) == {"chase"}
    assert run(lambda c: re.sub(r"Phase (\d+)", lambda m: f"Phase {(360 - int(m[1])) % 360}", c)) == {"chase"}
    late = lambda c: re.sub(r"'RawTime',(\d+)", lambda m: f"'RawTime',{int(m[1]) + 2**24 // 5}", c)
    assert "start" in run(late)


def test_a_chase_starts_on_the_left():
    """Left fixture first: in onPC a larger phase runs later."""
    show = adapt_draft(draft([state(all_=True, effect="chase")]), RIG, 120)
    looks = show.cues[0].looks
    assert [looks[f].phase_deg for f in (5, 6, 7, 8)] == [0, 90, 180, 270]
    back = adapt_draft(draft([state(all_=True, effect="chase")]), RIG.model_copy(update={"chase_reverse": True}), 120)
    assert [back.cues[0].looks[f].phase_deg for f in (5, 6, 7, 8)] == [0, 270, 180, 90]


def test_a_chase_shorter_than_one_run_is_left_to_the_eye():
    _, _, findings = simulate(draft([state(all_=True, effect="chase")], [state(["mid"])], length=1.0))
    assert not failed(findings) and any(f.result == "eye" for f in findings)


# ------------------------------------------------------------------ effects in detail

def test_flash_is_two_cues_and_follows_rig_json():
    d = draft([state(["truss"], effect="flash"), state(["mid"], colors=["red"])], length=3.0)
    intent = adapt_draft(d, RIG).intent
    assert [(c.cue_number, c.start_s, c.fade_s) for c in intent.cues] == [(1, 1.0, 0), (1.5, 1.1, 1.0), (2, 4.0, 0)]
    fade = intent.cues[1].states
    assert [s.fixtures for s in fade] == [[5, 6, 7, 8]] and fade[0].intensity == 0   # mid goes on

    custom = Rig(cells=RIG.cells, flash={"hold_s": 0.2, "fade_s": 0.5, "floor_pct": 30})
    cue = adapt_draft(d, custom).intent.cues[1]
    assert (cue.start_s, cue.fade_s, cue.states[0].intensity) == (1.2, 0.5, 30)
    assert not failed(simulate(d, custom)[2])


def test_flash_fade_ends_with_a_short_cue():
    d = draft([state(all_=True, effect="flash")], [state(all_=True, effect="flash")], length=0.5)
    cues = adapt_draft(d, RIG).intent.cues
    assert [c.cue_number for c in cues] == [1, 1.5, 2, 2.5, 3]
    for a, b in zip(cues, cues[1:]):
        assert a.start_s + a.fade_s <= b.start_s + 1e-9
    tiny = adapt_draft(draft([state(all_=True, effect="flash")], length=0.08), RIG)
    assert [c.cue_number for c in tiny.intent.cues] == [1, 2] and tiny.warnings


def test_effects_without_enough_information_become_static():
    show = adapt_draft(draft([state(["truss"], effect="color_change")],
                             [state(["truss"], ["left"], effect="ab_switch")],
                             [state(["truss"], colors=["red", "blue"])]), RIG)
    assert [show.cues[i].looks[5].effect for i in range(3)] == ["none"] * 3
    assert len(show.warnings) == 3 and show.cues[2].looks[5].rgb == (255, 0, 0)


def test_speed_counts_steps_and_always_has_a_unit():
    cmds = commands(draft([state(["truss"], effect="pulse")]), bpm=100)
    # 1 cycle per beat with 2 steps: 200 steps per minute
    assert 'Attribute "Dimmer" At Speed BPM 200' in cmds


def test_commands_carry_song_time_and_events_match():
    show = adapt_draft(draft([state(["mid"], effect="flash")], [state()]), RIG)
    timed = translate_draft_show(show.intent, 7, 8, 'a "b"; c')
    assert (None, "ClearAll") == timed[0] and any('"MLI Draft a b c"' in c for _, c in timed)
    events = [(t, c) for t, c in timed if "CmdEvent" in c]
    assert [t for t, _ in events] == [1.0, 1.1, 3.0, 5.0]
    assert "Cue 1.5'" in events[1][1] and str(round(1.1 * 2**24)) in events[1][1]


# ------------------------------------------------------------------ input files

def write(tmp_path, data):
    path = tmp_path / "d.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_both_draft_wrappers_are_read(tmp_path):
    d = draft([state(["mid"])])
    assert load_draft(write(tmp_path, d))["cues"] == d["cues"]
    assert load_draft(write(tmp_path, {"song": "14", "draft": d}))["cues"] == d["cues"]


def bad(**change):
    d = draft([state(["mid"])])
    target = d["cues"][0]["states"][0]
    target.update(change)
    return d


@pytest.mark.parametrize("data, message", [
    ({"cues": []}, "no cues"),
    ([1], "no cues"),
    (bad(group="truss"), "old format"),
    (bad(effect="laser"), "unknown effect"),
    (bad(colors=[]), "no colour"),
    (bad(intensity=140), "not 0-100"),
    (bad(group={"vertical": ["roof"]}), "unknown vertical"),
])
def test_bad_drafts_are_refused(tmp_path, data, message):
    with pytest.raises(DraftError, match=message):
        load_draft(write(tmp_path, data))


def test_unknown_colour_and_wrong_order_are_refused(tmp_path):
    with pytest.raises(DraftError, match="teal"):
        adapt_draft(bad(colors=["teal"]), RIG)
    d = draft([], [])
    d["cues"].reverse()
    with pytest.raises(DraftError, match="not after"):
        load_draft(write(tmp_path, d))


def test_bad_rig_files_are_refused(tmp_path):
    good = json.loads((ROOT / "rig.json").read_text(encoding="utf-8"))

    def load(change):
        data = copy.deepcopy(good)
        change(data)
        return load_rig(write(tmp_path, data))

    for change, message in [
        (lambda r: r["cells"].pop("mid"), "needs exactly"),
        (lambda r: r["cells"]["mid"].update(left=[5]), "more than one cell"),
        (lambda r: r["cells"]["mid"].update(left={"front": [9]}), "needs front and back"),
        (lambda r: r["flash"].update(fade=2), "fade"),
        (lambda r: r["colors"].update(violet=[1, 2, 300]), "0-255"),
    ]:
        with pytest.raises(RigError, match=message):
            load(change)
    patched = [{"id": i} for i in range(1, 14)]
    assert "13" in RIG.check_against(patched)[0]
    with pytest.raises(RigError, match="not patched"):
        RIG.check_against(patched[:5])
