"""draft-to-show, check-rig, check-show and the sound parts, without onPC."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest
from typer.testing import CliRunner

from mli_bridge import cue_check, light_check, sound, timecode
from mli_bridge.cli import draft as draft_cli
from mli_bridge.cli import main as cli_main
from mli_bridge.draft_adapter import adapt_draft, load_draft
from mli_bridge.intent_to_ma3 import translate_draft_show
from mli_bridge.patch_reader.list_fixture_parser import parse_patch_column
from mli_bridge.rig import load_rig
from mli_bridge.timecode import SoundState, TimecodeState, _parse_state
from tests.ma3_sim import Sim

ROOT = Path(__file__).parents[1]
CARD, INTENT, FIXTURES = ROOT / "examples/testcard.json", ROOT / "example_intent.json", ROOT / "fixtures.txt"
SHOW = adapt_draft(load_draft(CARD), load_rig(ROOT / "rig.json"), 120)
TIMES = [(float(c.cue_number), round(c.start_s * 2**24) / 2**24) for c in SHOW.intent.cues]


def stored(name="Test5_MLI", **change):
    values = dict(showfile=name, name="MLI Sequence 101", events=TIMES, sequence="MLI Draft testcard",
                  cues=[c for c, _ in TIMES]) | change
    return TimecodeState(**values)


def stored_cues(commands):
    """What onPC would hold after these commands (rules as seen in onPC 2.3.2)."""
    sim = Sim([c for c in commands if not c.startswith(("Off Timecode", "Delete ", "Blind "))])
    return {n: cue_check.StoredCue(f"{sim.fade[n]:.2f}", {
        (f, a): cue_check.Value([(s["v"] / 2.55, 100 * s["tr"] if "tr" in s else None)
                                 for _, s in sorted(v["steps"].items())],
                                v.get("speed", 60) / 60, v.get("phase", 0.0))
        for f, attrs in cue.items() for a, v in attrs.items()}) for n, cue in sim.cues.items()}


class Client:
    def __init__(self):
        self.sent = []

    def send_command(self, cmd):
        self.sent.append(cmd)


@pytest.fixture
def run(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    for name in ("rig.json", "fixtures.txt"):
        shutil.copy(ROOT / name, tmp_path)
    client = Client()

    class Settings:
        audio_device = None

    monkeypatch.setattr(cli_main, "_make_client", lambda: (client, Settings()))
    monkeypatch.setattr(draft_cli, "SEND_GAP_S", 0)
    monkeypatch.setattr(cue_check, "read_cues", lambda c, *a, **k: stored_cues(c.sent))

    def call(*args, states=()):
        answers = list(states)
        monkeypatch.setattr(timecode, "read_state", lambda *a, **k: answers.pop(0))
        client.sent.clear()
        result = CliRunner().invoke(cli_main.app, [str(a) for a in args])
        assert result.exception is None or isinstance(result.exception, SystemExit), result.exception
        return result, client.sent
    return call


def test_dry_run_writes_files_and_sends_nothing(run, tmp_path):
    result, sent = run("draft-to-show", CARD)
    assert result.exit_code == 0 and sent == []
    lines = [json.loads(x) for x in (tmp_path / "outputs/ma3_show/testcard/commands.jsonl").read_text().splitlines()]
    assert all(set(x) == {"t", "cmd"} for x in lines) and lines[0] == {"t": None, "cmd": "ClearAll"}
    assert "**5 6 7 8** white 100 %" in (tmp_path / "outputs/ma3_show/testcard/cues.md").read_text()


@pytest.mark.parametrize("state", [
    None,
    stored("Test5"), stored("Test5.show"), stored("Other"),
    TimecodeState("Test5_MLI", "Opening act"),
    TimecodeState("Test5_MLI", sequence="Default"),
])
def test_send_refuses_and_sends_nothing(run, state):
    result, sent = run("draft-to-show", CARD, "--send", "--show", "Test5_MLI", states=[state])
    assert result.exit_code == 1 and sent == []


def test_send_needs_a_show_name_and_never_accepts_test5(run):
    assert run("draft-to-show", CARD, "--send")[1] == []
    result, sent = run("draft-to-show", CARD, "--send", "--show", "Test5", states=[stored("Test5")])
    assert result.exit_code == 1 and sent == [] and "protected" in result.output


def test_send_replaces_only_its_own_objects_and_checks(run):
    result, sent = run("draft-to-show", CARD, "--send", "--show", "Test5_MLI", states=[stored(), stored()])
    assert result.exit_code == 0 and "Checked in onPC" in result.output
    assert sent[0] == "Blind On" and sent[-2:] == ["ClearAll", "Blind Off"]
    assert sent[2] == "Delete Timecode 101 /NoConfirmation" and sent[4] == "Delete Sequence 101 /NoConfirmation"
    assert sent[5:-2] == [c for _, c in translate_draft_show(SHOW.intent, 101, 101, "testcard")]
    empty = TimecodeState("Test5_MLI")
    result, sent = run("draft-to-show", CARD, "--send", "--show", "Test5_MLI", states=[empty, stored()])
    assert result.exit_code == 0 and not [c for c in sent if c.startswith("Delete")]


def test_blind_is_switched_off_even_if_sending_breaks():
    client = Client()
    with pytest.raises(KeyboardInterrupt):
        with timecode.programmer_hidden(client):
            raise KeyboardInterrupt
    assert client.sent == ["Blind On", "ClearAll", "Blind Off"]


# ------------------------------------------------------------------ MA3 plays the sound

@pytest.fixture
def players(monkeypatch):
    played = []
    monkeypatch.setattr(timecode, "play_in_ma3", lambda c, tc, sq, seconds: played.append(("ma3", seconds)))
    monkeypatch.setattr(timecode, "play_with_audio", lambda c, tc, sq, wav, device=None: played.append(("pc", wav)))
    return played


def test_play_show_uses_the_sound_in_ma3_unless_told_otherwise(run, players, monkeypatch, tmp_path):
    wav = tmp_path / "click.wav"
    sound.click_wav(wav)

    def play(*args, answer=SoundState(track_file="mli_click.ogg", track_seconds=25.0)):
        players.clear()
        monkeypatch.setattr(timecode, "read_sound", lambda *a, **k: answer)
        return run("play-show", *args, states=[stored()])[0]

    for args in (["--tc", "101"], [wav, "--tc", "101"], [wav, "--tc", "101", "--ma3-sound"]):
        assert play(*args).exit_code == 0 and players == [("ma3", 25.5)]
    assert play(wav, "--tc", "101", "--pc-audio").exit_code == 0 and players == [("pc", wav)]
    result = play(wav, "--tc", "101", answer=SoundState())                  # would be silent
    assert result.exit_code == 1 and players == [] and "--pc-audio" in result.output
    assert "right song" in play(wav, "--tc", "101", answer=SoundState(track_file="x", track_seconds=99)).output
    assert play(wav, "--tc", "101", answer=None).exit_code == 0 and players == [("ma3", 25.5)]
    for args in (["--tc", "101", "--pc-audio"], [], [wav, "--tc", "101", "--pc-audio", "--ma3-sound"]):
        assert play(*args).exit_code == 1 and players == []
    assert play("--tc", "101", answer=None).exit_code == 1


def test_the_wav_becomes_the_sound_track_by_default(run, monkeypatch, tmp_path):
    wav = tmp_path / "click.wav"
    sound.click_wav(wav)
    added = []
    monkeypatch.setattr(draft_cli, "_add_sound", lambda c, w, tc: added.append((w, tc)))
    monkeypatch.setattr(timecode, "read_sound", lambda *a, **k: SoundState())
    send = ["draft-to-show", CARD, "--send", "--show", "Test5_MLI"]
    for extra, expected in ((["--wav", wav], [(wav, 101)]), (["--wav", wav, "--sound"], [(wav, 101)]),
                            (["--wav", wav, "--no-sound"], []), ([], [])):
        added.clear()
        result, _ = run(*send, *extra, states=[stored(), stored()])
        assert result.exit_code == 0 and added == expected
        assert ("--pc-audio" in result.output) == (not expected)
    monkeypatch.setattr(timecode, "read_sound", lambda *a, **k: SoundState("intro.ogg", 9.0))
    result, sent = run(*send, "--wav", wav, states=[stored(), stored()])
    assert result.exit_code == 1 and sent == []                             # stops before writing
    assert run("intent-to-show", INTENT, FIXTURES, "--wav", wav)[0].exit_code == 1


def test_send_fails_if_onpc_stored_less(run):
    result, _ = run("draft-to-show", CARD, "--send", "--show", "Test5_MLI",
                    states=[TimecodeState("Test5_MLI"), stored(cues=[1.0], events=TIMES[:-1])])
    assert result.exit_code == 1 and "not complete" in result.output


def test_check_show_measures_and_reports(run, monkeypatch, tmp_path):
    ids = load_rig(ROOT / "rig.json").fixtures
    patch = parse_patch_column(FIXTURES.read_text(encoding="utf-8"))
    monkeypatch.setattr(light_check, "read_rig", lambda *a, **k: (
        "Test5_MLI", {f: {"patch": patch[f], "pos": (0, 0, 0)} for f in ids}))
    commands = [c for _, c in translate_draft_show(SHOW.intent, 101, 101, "")]

    def measured(change):
        text = Sim([change(c) for c in commands]).sample(ids, 38.2)
        monkeypatch.setattr(light_check, "record", lambda *a, **k: light_check.parse_samples(text, ids))
        return run("check-show", CARD, "--show", "Test5_MLI", states=[stored()])[0]

    assert measured(lambda c: c).exit_code == 0
    report = (tmp_path / "outputs/ma3_show/testcard/light_check.md").read_text(encoding="utf-8")
    assert "**PASS**" in report and "## Failed" not in report
    result = measured(lambda c: c.replace("ColorRGB_G", "ColorRGB_B"))
    assert result.exit_code == 1 and "failed" in result.output


def test_check_rig_compares_patch_and_position(run, monkeypatch):
    fixtures = {1: (1, 2, .5), 2: (3, 2, .5), 3: (7, 2, .5), 4: (9, 2, .5), 5: (2, 4, 5.5), 6: (4, 4, 5.5),
                7: (7, 4, 5.5), 8: (9, 4, 5.5), 9: (2, 2, 3), 10: (4, 2, 3), 11: (7, 2, 3), 12: (9, 2, 3)}
    rig = {f: {"patch": f"1.{1 + 3 * (f - 1):03d}", "pos": p} for f, p in fixtures.items()}
    monkeypatch.setattr(light_check, "read_rig", lambda *a, **k: ("Test5_MLI", rig))
    assert run("check-rig", "--show", "Test5_MLI", states=[stored()])[0].exit_code == 0
    rig[7]["patch"] = "2.001"
    result, _ = run("check-rig", "--show", "Test5_MLI", states=[stored()])
    assert result.exit_code == 1 and "[7]" in result.output


# ------------------------------------------------------------------ intent-to-show stays the same

def test_intent_to_show_sends_colours_in_the_0_to_255_form(run):
    from mli_bridge.grid_groups import build_grid_from_fixtures
    from mli_bridge.intent_schema import ShowIntent
    from mli_bridge.intent_to_ma3 import translate_show
    from mli_bridge.patch_reader.list_fixture_parser import parse_list_fixture_output

    show = ShowIntent(**json.loads(INTENT.read_text(encoding="utf-8")))
    grid = build_grid_from_fixtures(parse_list_fixture_output(FIXTURES.read_text(encoding="utf-8")))
    old, new = translate_show(show, grid, timecode_id=1, decimal_colors=False), translate_show(show, grid, timecode_id=1)
    changed = [(a, b) for a, b in zip(old, new) if a != b]
    assert len(old) == len(new) and changed
    assert all("ColorRGB_" in a and b == a.replace(" At ", " At Absolute Decimal8 ") for a, b in changed)
    assert not any("Decimal8" in c for c in old) and sum("ColorRGB_" in c for c in old) == len(changed)
    assert "Decimal8" in run("intent-to-show", INTENT, FIXTURES)[0].output
    assert run("intent-to-show", INTENT, FIXTURES, "--decimal-colors")[0].exit_code == 0     # still accepted
    assert "Decimal8" not in run("intent-to-show", INTENT, FIXTURES, "--no-decimal-colors")[0].output

    show.cues[0].cue_number = 1.5
    with pytest.raises(ValueError, match="draft-to-show"):
        translate_show(show, grid)


# ------------------------------------------------------------------ reading onPC's answers

def test_state_with_sequence_and_half_cues():
    s = _parse_state("show\tX\ntimecode\tMLI Sequence 1\nevent\t  2.5\t16777216\nsequence\tMLI Draft a\ncue\t1.0\ncue\t2.5\ndone\n")
    assert (s.sequence, s.cues, s.events) == ("MLI Draft a", [1.0, 2.5], [(2.5, 1.0)])


def test_lua_scripts_survive_properties_without_a_value():
    """onPC 2.3.2 returns nothing (not nil) for the number of the OffCue; tostring() stops on that."""
    import re
    for script in (timecode._READ_LUA, timecode._SOUND_LUA, light_check._SAMPLE_LUA, light_check._RIG_LUA, cue_check._LUA):
        assert not re.search(r"to(string|number)\((?!\()\w+:Get\(", script)


def test_samples_keep_only_the_run_and_read_minutes():
    row = "\t1\t2\t3\n"
    text = "9.0\t-" + row + "".join(f"{t}\t  1" + row for t in ("0.03", "0.06", "59.99", "1:00.02", "1m1.5"))
    s = light_check.parse_samples(text, [5])
    assert s.t.tolist() == pytest.approx([0.03, 0.06, 59.99, 60.02, 61.5]) and s.dmx[5][0].tolist() == [1, 2, 3]


def test_missing_dmx_values_ask_for_the_eye():
    lines = "".join(f"{i * .03:.2f}\t1\t" + "\t".join(["-"] * 36) + "\n" for i in range(1300))
    findings = light_check.compare(SHOW, light_check.parse_samples(lines, load_rig(ROOT / "rig.json").fixtures))
    assert not [f for f in findings if f.fixture] and findings[-1].what == light_check.NO_DMX
    assert "light not measured" in light_check.report(findings, light_check.parse_samples(
        lines, load_rig(ROOT / "rig.json").fixtures), "x")


# ------------------------------------------------------------------ stored values

def test_stored_values_are_compared():
    good = [c for _, c in translate_draft_show(SHOW.intent, 101, 101, "")]
    assert cue_check.compare_cues(SHOW, stored_cues(good)) == []

    def differs(old, new):
        assert any(old in c for c in good)
        return cue_check.compare_cues(SHOW, stored_cues([c.replace(old, new) for c in good]))

    assert differs("Decimal8 100", "Decimal8 110")
    assert differs("At Transition 0", "At Transition 100")
    assert differs("Speed BPM 240", "Speed BPM 480")
    assert differs("Phase 180", "Phase 0")
    assert differs('"CueFade" 1', '"CueFade" 0')


def test_stored_values_are_read_as_onpc_writes_them():
    cues = cue_check.parse_cues("cue\t23.0\t0.00\nvalue\t8\tDimmer\t4.0\t180.0\t100.0/100.0\t0.0/0.0\n"
                                "value\t8\tColorRGB_G\tnil\tnil\t39.2157/nil\ndone\n")
    assert cues[23.0].values[8, "Dimmer"] == cue_check.Value([(100, 100), (0, 0)], 4.0, 180.0)
    assert cues[23.0].values[8, "ColorRGB_G"] == cue_check.Value([(39.2157, None)])


# ------------------------------------------------------------------ sound

def test_ogg_has_the_same_length_and_no_shift(tmp_path):
    import soundfile as sf
    wav, ogg = tmp_path / "c.wav", tmp_path / "c.ogg"
    sound.click_wav(wav)
    assert sound.to_ogg(wav, ogg) == pytest.approx(sound.CLICK_SHOW_S)
    a, rate = sf.read(wav)
    b, rate_b = sf.read(ogg)
    assert rate == rate_b and abs(len(a) - len(b)) <= 1
    for t in sound.CLICK_TIMES:
        i = round(t * rate)
        piece = slice(i - 200, i + 3000)
        lag = np.correlate(b[piece], a[piece], "full").argmax() - (len(a[piece]) - 1)
        assert abs(lag) <= 2


def test_sound_track_is_checked_and_foreign_sounds_are_kept(monkeypatch, tmp_path):
    wav = tmp_path / "My Song (live).wav"
    sound.click_wav(wav)
    monkeypatch.setattr(sound, "sounds_folder", lambda: tmp_path / "sounds")
    monkeypatch.setattr(draft_cli.time, "sleep", lambda s: None)
    client = Client()

    def add(*answers):
        client.sent.clear()
        queue = list(answers)
        monkeypatch.setattr(timecode, "read_sound", lambda *a, **k: queue.pop(0))
        draft_cli._add_sound(client, wav, 101)

    length = sound.CLICK_SHOW_S
    good = SoundState("mli_My_Song_live.ogg", length, True)
    add(SoundState(), good)
    assert client.sent[:2] == ["Store Sound 101 /NoConfirmation",
                               'Set Sound 101 Property "FileName" "mli_My_Song_live.ogg"']
    add(SoundState(""), good)                    # an empty sound may be replaced
    assert client.sent[0] == "Delete Sound 101 /NoConfirmation"
    assert (tmp_path / "sounds/mli_My_Song_live.ogg").exists()
    for answers in ([SoundState("intro.ogg")], [None], [SoundState(), SoundState()],
                    [SoundState(), SoundState("other.ogg", length, True)],
                    [SoundState(), SoundState("", 0, True)],
                    [SoundState(), SoundState("mli_My_Song_live.ogg", length - 5, True)],
                    [SoundState(), SoundState("mli_My_Song_live.ogg", length, False)]):
        with pytest.raises(cli_main.typer.Exit):
            add(*answers)
    for foreign in ("intro.ogg", ""):            # content without our file name is not ours
        with pytest.raises(cli_main.typer.Exit):
            add(SoundState(foreign, 12.0))
        assert client.sent == []


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
@pytest.mark.parametrize("shift", [0.0, 0.12, -0.08])
def test_offset_is_found_in_a_video(tmp_path, shift):
    """A 60 fps film of a small screen in a grey room, light shifted against the beeps."""
    wav, raw, video = tmp_path / "c.wav", tmp_path / "v.raw", tmp_path / "v.mp4"
    sound.click_wav(wav)
    rnd, fps = np.random.default_rng(1), 60
    t = np.arange(int(sound.CLICK_SHOW_S * fps)) / fps
    light = np.zeros_like(t)
    for c in sound.CLICK_TIMES:
        dt = t - (c + shift)
        light = np.maximum(light, np.where(dt >= 0, np.clip(1 - (dt - 0.1), 0, 1), 0))
    frames = rnd.integers(50, 60, (len(t), 48, 64), dtype=np.uint8)
    frames[:, 10:30, 20:45] = (20 + 220 * light)[:, None, None]
    raw.write_bytes(frames.tobytes())
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "gray", "-s", "64x48", "-r", str(fps),
                    "-i", str(raw), "-i", str(wav), "-pix_fmt", "yuv420p", "-c:a", "aac", str(video)], check=True)
    result = sound.measure_video(video)
    assert result["pairs"] == len(sound.CLICK_TIMES)
    assert result["offset_ms"] == pytest.approx(shift * 1000, abs=25)
