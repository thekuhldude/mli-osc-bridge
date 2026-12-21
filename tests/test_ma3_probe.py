"""Checks the Phase 0 timecode probe without a console: a fake onPC answers over UDP."""
from __future__ import annotations

import importlib.util
import re
import socket
import threading
import wave
from pathlib import Path

import pytest
from pythonosc.osc_message import OscMessage

from mli_bridge.osc.client import MA3OscClient

PROBE = Path(__file__).resolve().parents[1] / "probes" / "ma3_timecode" / "probe.py"
spec = importlib.util.spec_from_file_location("ma3_probe", PROBE)
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)

XML = ('<?xml version="1.0" encoding="UTF-8"?><GMA3 DataVersion="2.3.2.0"><Timecode Name="x">'
       '<CmdSubTrack><CmdEvent Name="Goto" Time="1.000"><RealtimeCmd Type="Key"/></CmdEvent>'
       '<CmdEvent Time="3.033"/><CmdEvent Time="?"/></CmdSubTrack></Timecode></GMA3>')


class FakeOnPC(threading.Thread):
    """Answers Lua calls by writing DONE, Export by writing an XML file."""

    def __init__(self, library: Path, luafile_works: bool = True, answer: str = ""):
        super().__init__(daemon=True)
        self.library, self.luafile_works, self.answer = library, luafile_works, answer
        self.commands: list[str] = []
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]

    def run(self) -> None:
        while True:
            try:
                data, _ = self.sock.recvfrom(65535)
            except OSError:
                return
            command = OscMessage(data).params[0]
            self.commands.append(command)
            lua = re.search(r"""["']([^"'(]+\.lua)["']""", command)
            if lua and (self.luafile_works or command.startswith("Lua ")):
                source = Path(lua[1]).read_text(encoding="utf-8")
                out = Path(re.match(r'local OUT = "(.*?)"', source)[1])
                out.write_text(f"{self.answer}cursor=1.00\ncue=1\nDONE\n", encoding="utf-8")
            exported = re.match(r'Export (\w+) \d+ "(.*)"', command)
            if exported:
                folder = self.library / "datapools" / f"{exported[1].lower()}s"
                (folder / f"{exported[2]}.xml").write_text(XML, encoding="utf-8")


@pytest.fixture
def rig(tmp_path, monkeypatch):
    library = tmp_path / "lib"
    for sub in ("datapools/timecodes", "datapools/sequences", "media/sounds"):
        (library / sub).mkdir(parents=True)
    monkeypatch.setattr(probe, "LIBRARY", library)
    monkeypatch.setattr(probe, "OUT", tmp_path / "out")

    def start(**kwargs):
        fake = FakeOnPC(library, **kwargs)
        fake.start()
        client = MA3OscClient("127.0.0.1", fake.port)
        return fake, probe.Probe(client, dry_run=False, gap_s=0.002, wait_s=0.5)

    return start


def test_phases_talk_to_console_and_edit_export(rig):
    fake, p = rig()
    p.ping(), p.structure(), p.luaevents(), p.importxml(), p.cmdevents()
    assert "Assign Sequence 901 At Timecode 901.1.1 /NoConfirmation" in fake.commands
    imports = [c for c in fake.commands if c.startswith("Import Timecode")]
    assert len(imports) == 2
    edited = next((probe.LIBRARY / "datapools/timecodes").glob("mli_probe_import904_*"))
    assert re.findall(r'Time="(.*?)"', edited.read_text(encoding="utf-8")) == ["1.250000", "3.283000", "?"]


def test_falls_back_to_dofile(rig):
    fake, p = rig(luafile_works=False)
    p.ping()
    assert p.template.startswith("Lua ")


def test_playback_and_drift_sampling(rig, monkeypatch, capsys):
    fake, p = rig()
    monkeypatch.setattr(probe.time, "sleep", lambda s: None)
    ticks = iter(i * 0.05 for i in range(10**6))
    monkeypatch.setattr(probe.time, "perf_counter", lambda: next(ticks))
    monkeypatch.setattr(p, "lua", lambda *a, **k: "cursor=1.00\ncue=1\nDONE")
    p.play()
    p.drift(5.0)
    out = capsys.readouterr().out
    assert "cue 1" in out and "ms per minute" in out
    assert "Go Timecode 906" in p.log_path.read_text()


def test_stops_before_touching_foreign_objects(rig):
    fake, p = rig(answer="OCCUPIED Sequences 901 My Show\n")
    with pytest.raises(SystemExit):
        p.structure()
    assert not [c for c in fake.commands if c.startswith(("Store", "Label", "Delete"))]


def test_reports_silent_console(rig):
    fake, p = rig()
    fake.sock.close()
    with pytest.raises(SystemExit, match="No answer"):
        p.ping()


def test_only_probe_numbers_are_written(capsys):
    p = probe.Probe(None, dry_run=True)
    for phase in [*probe.AUTO, "sound"]:
        getattr(p, phase)()
    p.drift(180.0)
    out = capsys.readouterr().out
    used = {int(n) for n in re.findall(r"(?:Sequence|Timecode|Sound) (\d+)", out)}
    assert used == set(probe.NUMBERS)


def test_click_wav_and_time_parsing(tmp_path):
    path = tmp_path / "c.wav"
    probe.write_click_wav(path, [1.0])
    with wave.open(str(path)) as w:
        assert w.getnframes() == 8 * 48000
    assert probe.parse_time("1m02.50") == 62.5
    assert probe.parse_time("62.5") == 62.5
    assert probe.parse_time("nil") is None


def test_lua_blocks_balance():
    """No Lua engine here, so at least catch unbalanced blocks."""
    text = re.sub(r"--.*", "", (PROBE.parent / "lib.lua").read_text(encoding="utf-8"))
    text = re.sub(r'"[^"]*"', '""', text)
    opened = len(re.findall(r"\b(?:function|if|do)\b", text))
    assert opened == len(re.findall(r"\bend\b", text))


def test_timecode1_event_commands(monkeypatch):
    monkeypatch.syspath_prepend(str(PROBE.parent))
    import timecode1
    events = timecode1.event_commands()[1:]
    assert [int(re.search(r"'RawTime',(\d+)", e)[1]) / 2**24 for e in events] == [1.0, 3.0, 5.0]
    assert all(e.count('"') == 2 for e in events)      # one quoted Lua argument per /cmd string
