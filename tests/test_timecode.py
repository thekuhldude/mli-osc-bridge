"""Timecode shows: commands, read-back parsing, CLI guards (no console needed)."""
from __future__ import annotations

import json
import re
import sys
import types
from pathlib import Path

import pytest
from typer.testing import CliRunner

from mli_bridge import timecode
from mli_bridge.cli.main import app
from mli_bridge.grid_groups import build_grid_from_fixtures
from mli_bridge.intent_schema import ShowIntent
from mli_bridge.intent_to_ma3 import translate_show
from mli_bridge.timecode import TICKS_PER_SECOND, TimecodeState, check_events, timecode_commands

GRID = build_grid_from_fixtures([{"id": i, "x_m": i % 4, "z_m": i // 4} for i in range(12)])
CUES = [(1, 22.567), (2, 24.867)]


def _show() -> dict:
    return {"cues": [{"cue_number": n, "start_s": t, "duration_s": 1.0,
                      "states": [{"group": "all", "intensity": 100, "color": "red"}]}
                     for n, t in CUES]}


class FakeClient:
    host, port = "fake", 0

    def __init__(self) -> None:
        self.sent: list[str] = []

    def send_command(self, cmd: str) -> None:
        self.sent.append(cmd)


# ------------------------------------------------------------------ commands

def test_events_hold_exact_song_time_of_every_cue():
    cmds = translate_show(ShowIntent(**_show()), GRID, sequence_id=3, timecode_id=7)
    events = [c for c in cmds if "CmdEvent" in c]
    ticks = [int(re.search(r"'RawTime',(\d+)", e)[1]) for e in events]
    assert ticks == [round(t * TICKS_PER_SECOND) for _, t in CUES]   # first cue not moved to 0
    assert "'Sequence 3 Cue 2'" in events[1] and "Timecode 7.1.1.1.1" in events[1]


def test_timecode_mode_leaves_no_time_trigger():
    cmds = translate_show(ShowIntent(**_show()), GRID, timecode_id=1)
    assert not [c for c in cmds if "TrigTime" in c or '"Time"' in c]
    assert sum('"TrigType" "Go"' in c for c in cmds) == len(CUES)
    last_cue = max(i for i, c in enumerate(cmds) if c.startswith("Store Sequence"))
    assert cmds.index("Store Timecode 1 /NoConfirmation") > last_cue


def test_every_lua_line_is_one_quoted_argument():
    lua = [c for c in timecode_commands(1, 1, CUES) if c.startswith("Lua ")]
    assert len(lua) == 1 + len(CUES)
    assert all(c.count('"') == 2 and c.endswith('"') for c in lua)


# ----------------------------------------------------------------- read-back

def test_parse_and_check():
    raw = [round(t * TICKS_PER_SECOND) for _, t in CUES]
    state = timecode._parse_state(
        f"show\tX\ntimecode\tMLI Sequence 1\nevent\t  1\t{raw[0]}\nevent\t  2\t{raw[1]}\n"
        "selffire\t  9\ndone\n")
    assert state.ours and state.showfile == "X" and state.time_triggered == [9.0]
    assert check_events(state, CUES) == []
    state.events.pop()
    assert check_events(state, CUES) == ["cue 2 at 24.867 s is missing"]
    state.events = [(1.0, raw[0] / TICKS_PER_SECOND)] * 2
    assert check_events(state, CUES[:1])


def test_read_state_gives_up_without_answer():
    assert timecode.read_state(FakeClient(), 1, 1, timeout_s=0.05) is None


# ----------------------------------------------------------------------- CLI

@pytest.fixture
def cli(tmp_path, monkeypatch):
    """Run intent-to-show --send against canned read-back answers."""
    intent = tmp_path / "i.json"
    intent.write_text(json.dumps(_show()), encoding="utf-8")
    client = FakeClient()
    monkeypatch.setattr("mli_bridge.cli.main._make_client", lambda: (
        client, types.SimpleNamespace(ma3_host="fake", ma3_port=0, audio_device=None)))
    monkeypatch.setattr("time.sleep", lambda s: None)
    monkeypatch.setattr("mli_bridge.patch_reader.list_fixture_parser.parse_list_fixture_output",
                        lambda text: [{"id": i, "x_m": i % 4, "z_m": i // 4} for i in range(12)])

    def run(*args, answers=()):
        replies = iter(answers)
        monkeypatch.setattr(timecode, "read_state", lambda *a, **k: next(replies))
        return CliRunner().invoke(app, ["intent-to-show", str(intent), str(intent), "--send", *args]), client.sent

    return run


STORED = TimecodeState("X", "MLI Sequence 1", [
    (float(c), round(t * TICKS_PER_SECOND) / TICKS_PER_SECOND) for c, t in CUES])


def test_cli_writes_and_checks(cli):
    result, sent = cli(answers=[TimecodeState("X"), STORED])
    assert result.exit_code == 0 and "Checked in onPC" in result.output
    assert not [c for c in sent if c.startswith("Delete")]


def test_cli_replaces_only_its_own_timecode(cli):
    result, sent = cli(answers=[STORED, STORED])
    assert result.exit_code == 0 and sent[:2] == ["Blind On", "Delete Timecode 1 /NoConfirmation"]
    assert sent[-2:] == ["ClearAll", "Blind Off"]


def test_cli_refuses_foreign_timecode(cli):
    result, sent = cli(answers=[TimecodeState("X", "Opening act")])
    assert result.exit_code == 1 and sent == []
    result, sent = cli("--overwrite-timecode", answers=[TimecodeState("X", "Opening act"), STORED])
    assert result.exit_code == 0 and sent[1].startswith("Delete Timecode 1")


def test_cli_sends_nothing_without_answer_and_fails_on_missing_events(cli):
    result, sent = cli(answers=[None])
    assert result.exit_code == 1 and sent == []
    result, _ = cli(answers=[TimecodeState("X"), TimecodeState("X", "MLI Sequence 1")])
    assert result.exit_code == 1 and "is missing" in result.output


def test_cli_old_time_triggers_still_available(cli):
    result, sent = cli("--time-triggers")
    assert result.exit_code == 0
    assert any("TrigTime" in c for c in sent) and not [c for c in sent if "Timecode" in c]


# ------------------------------------------------------------------ playback

def _fake_audio(monkeypatch, client, fail=False):
    """A sound card that runs the callback at once and notes when Go was sent."""
    import numpy as np

    class Stop(Exception):
        pass

    class Stream:
        def __init__(self, callback, finished_callback, **kw):
            self.callback, self.finished = callback, finished_callback

        def __enter__(self):
            assert not [c for c in client.sent if c.startswith("Go ")]   # audio first, then Go
            info = types.SimpleNamespace(outputBufferDacTime=0.01, currentTime=0.0)
            try:
                while True:
                    self.callback(np.zeros((64, 1), dtype="float32"), 64, info, None)
            except Stop:
                pass
            if not fail:
                self.finished()

        def __exit__(self, *a):
            return False

    monkeypatch.setitem(sys.modules, "sounddevice", types.SimpleNamespace(
        OutputStream=Stream, CallbackStop=Stop))
    monkeypatch.setitem(sys.modules, "soundfile", types.SimpleNamespace(
        read=lambda *a, **k: (np.ones((100, 1), dtype="float32"), 48000)))


def test_playback_rewinds_then_starts_with_audio(monkeypatch):
    client = FakeClient()
    _fake_audio(monkeypatch, client)
    timecode.play_with_audio(client, 1, 1, Path("x.wav"))
    assert client.sent == ["Off Timecode 1", "Off Sequence 1", "Top Timecode 1", "Go Timecode 1"]


def test_interrupt_stops_the_timecode(monkeypatch):
    client = FakeClient()
    _fake_audio(monkeypatch, client, fail=True)
    real_wait = timecode.threading.Event.wait

    def wait(self, timeout=None):
        if timeout == 0.2:
            raise KeyboardInterrupt
        return real_wait(self, timeout)

    monkeypatch.setattr(timecode.threading.Event, "wait", wait)
    with pytest.raises(KeyboardInterrupt):
        timecode.play_with_audio(client, 1, 1, Path("x.wav"))
    assert client.sent[-1] == "Off Timecode 1"
