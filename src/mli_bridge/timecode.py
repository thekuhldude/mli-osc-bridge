"""grandMA3 timecode shows: events that fire the cues of a sequence at fixed times.

Cues have no timecode trigger in MA3.  Timecode is its own pool object:
timecode > track group > track (target: a sequence) > time range > events.

Structure is created with normal keywords, events with inline ``Lua "..."`` lines; all
of it is sent as plain ``/cmd`` strings.  Verified on onPC 2.3.2.0, see
``outputs/ma3_probe/timecode_result.md``.  The Lua calls that create events are not in the
official manual, so re-check them after an onPC update.

OSC gives no answer, so :func:`read_state` lets onPC write what it really stored into a
temporary file.  That needs onPC to run on this PC.
"""
from __future__ import annotations

import tempfile
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from loguru import logger

from mli_bridge.osc.client import MA3OscClient

TICKS_PER_SECOND = 16777216   # unit of an event's RawTime (2**24)
NAME_PREFIX = "MLI Sequence"  # marks timecode shows this bridge may replace
SOUND_PREFIX = "mli_"         # marks sounds this bridge may replace


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

def timecode_commands(
    timecode_id: int, sequence_id: int, cue_times: list[tuple[int | float, float]]
) -> list[str]:
    """Commands that create timecode show *timecode_id* from ``(cue number, seconds)``.

    The timecode number must be free and the cues must already be stored.
    """
    tc = timecode_id
    cmds = [
        f"Store Timecode {tc} /NoConfirmation",
        f'Label Timecode {tc} "{NAME_PREFIX} {sequence_id}"',
        f"Store Timecode {tc}.1 /NoConfirmation",
        f"Assign Sequence {sequence_id} At Timecode {tc}.1.1 /NoConfirmation",
        f'Set Timecode {tc} Property "LoopMode" "Off"',
        f"Lua \"ObjectList('Timecode {tc}.1.1.1')[1]:Append('CmdSubTrack')\"",
    ]
    for cue_number, seconds in cue_times:
        cmds.append(
            f"Lua \"local e=ObjectList('Timecode {tc}.1.1.1.1')[1]:Append('CmdEvent') "
            f"e:Set('RawTime',{round(seconds * TICKS_PER_SECOND)}) e:Set('Token','Goto') "
            f"e:Set('CueDestination',ObjectList('Sequence {sequence_id} Cue {cue_number}')[1])\""
        )
    return cmds


# ---------------------------------------------------------------------------
# Read-back
# ---------------------------------------------------------------------------

@dataclass
class TimecodeState:
    """What onPC really holds."""
    showfile: str = ""
    name: str | None = None                                     # None = number is free
    events: list[tuple[float, float]] = field(default_factory=list)   # (cue, seconds)
    time_triggered: list[float] = field(default_factory=list)   # cues that fire by themselves
    sequence: str | None = None                                 # name; None = number is free
    cues: list[float] = field(default_factory=list)             # cue numbers in the sequence

    @property
    def exists(self) -> bool:
        return self.name is not None

    @property
    def ours(self) -> bool:
        return self.exists and self.name.startswith(NAME_PREFIX)


# In these scripts h:Get(...) stands in parentheses: for an empty property (the OffCue has no
# number) onPC returns no value at all, and tostring()/tonumber() stop with an error on that.
_READ_LUA = """
local f = io.open("{out}", "w")
local function put(...) f:write(table.concat({{...}}, "\\t"), "\\n") end
local function walk(h)
  for i = 1, h:Count() do
    local c = h:Ptr(i)
    if c then
      if c:GetClass() == "CmdEvent" then
        local cue = c:Get("CueDestination")
        put("event", cue and cue:Get("No", Enums.Roles.Display) or "-1", tostring((c:Get("RawTime"))))
      else walk(c) end
    end
  end
end
local ok, err = pcall(function()
  local okShow, show = pcall(function() return Root().ManetSocket.Showfile end)
  put("show", okShow and tostring(show) or "?")
  local tc = DataPool().Timecodes:Ptr({tc})
  if tc then put("timecode", tostring((tc:Get("Name")))) walk(tc) end
  local sq = DataPool().Sequences:Ptr({seq})
  if sq then
    put("sequence", tostring((sq:Get("Name"))))
    for i = 1, sq:Count() do
      local c = sq:Ptr(i)
      local no = c and tonumber((c:Get("No", Enums.Roles.Display)))
      if no and no > 0 then put("cue", no) end
      local trig = c and c:Get("TrigType", Enums.Roles.Display)
      if trig == "Time" or trig == "Follow" then put("selffire", no or -1) end
    end
  end
end)
if not ok then put("error", tostring(err)) end
put("done")
f:close()
"""


def read_state(
    client: MA3OscClient, timecode_id: int, sequence_id: int, timeout_s: float = 5.0
) -> TimecodeState | None:
    """Ask onPC what is stored.  ``None`` = no answer (not running, OSC off, other PC)."""
    with tempfile.TemporaryDirectory(prefix="mli_bridge_") as tmp:
        out, script = Path(tmp) / "state.txt", Path(tmp) / "read_state.lua"
        script.write_text(
            _READ_LUA.format(out=out.as_posix(), tc=timecode_id, seq=sequence_id),
            encoding="utf-8",
        )
        client.send_command(f'LuaFile "{script.as_posix()}"')
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            text = out.read_text(encoding="utf-8", errors="replace") if out.exists() else ""
            if text.endswith("done\n"):
                return _parse_state(text)
            time.sleep(0.02)
    return None


@dataclass
class SoundState:
    sound: str | None = None      # file name; None = number is free
    seconds: float = 0.0          # length onPC loaded; 0 = nothing in it
    on_track: bool = False        # a track of the timecode show has it as target
    track_file: str = ""          # any sound on a track, whatever its number
    track_seconds: float = 0.0    # 0 = the timecode show plays silently


_SOUND_LUA = """
local f = io.open("{out}", "w")
local ok, err = pcall(function()
  local s = ShowData().MediaPools.Sounds:Ptr({sound})
  if s then f:write("sound\\t", tostring((s:Get("FileName"))), "\\t", tostring((s:Get("Duration"))), "\\n") end
  local function walk(h)
    for i = 1, h:Count() do
      local c = h:Ptr(i)
      if c and c:GetClass() == "Track" then
        local target = c:Get("Target")
        if s and target and target:ToAddr() == s:ToAddr() then f:write("track\\n") end
        if target and target:GetClass() == "Sound" then
          f:write("plays\\t", tostring((target:Get("FileName"))), "\\t", tostring((target:Get("Duration"))), "\\n")
        end
      elseif c then walk(c) end
    end
  end
  local tc = DataPool().Timecodes:Ptr({tc})
  if tc then walk(tc) end
end)
if not ok then f:write("error\\t", tostring(err), "\\n") end
f:write("done\\n")
f:close()
"""


def read_sound(
    client: MA3OscClient, sound_id: int, timecode_id: int, timeout_s: float = 10.0
) -> SoundState | None:
    """Is the sound in the pool, and is it a track of the timecode show?  ``None`` = no answer."""
    with tempfile.TemporaryDirectory(prefix="mli_bridge_") as tmp:
        out, script = Path(tmp) / "sound.txt", Path(tmp) / "read_sound.lua"
        script.write_text(_SOUND_LUA.format(out=out.as_posix(), sound=sound_id, tc=timecode_id), encoding="utf-8")
        client.send_command(f'LuaFile "{script.as_posix()}"')
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            text = out.read_text(encoding="utf-8", errors="replace") if out.exists() else ""
            if text.endswith("done\n"):
                state = SoundState()
                for line in text.splitlines():
                    kind, _, rest = line.partition("\t")
                    if kind == "sound":
                        state.sound, _, length = rest.partition("\t")
                        state.seconds = float(length)
                    elif kind == "plays":
                        file, _, length = rest.partition("\t")
                        if float(length) > state.track_seconds:
                            state.track_file, state.track_seconds = file, float(length)
                    elif kind == "track":
                        state.on_track = True
                    elif kind == "error":
                        logger.warning("onPC could not read the sound: {}", rest)
                return state
            time.sleep(0.02)
    return None


def _parse_state(text: str) -> TimecodeState:
    state = TimecodeState()
    for line in text.splitlines():
        kind, *rest = line.split("\t")
        if kind == "show":
            state.showfile = rest[0]
        elif kind == "timecode":
            state.name = rest[0]
        elif kind == "event":
            state.events.append((float(rest[0]), int(float(rest[1])) / TICKS_PER_SECOND))
        elif kind == "sequence":
            state.sequence = rest[0]
        elif kind == "cue":
            state.cues.append(float(rest[0]))
        elif kind == "selffire":
            state.time_triggered.append(float(rest[0]))
        elif kind == "error":
            raise RuntimeError(f"onPC could not read the timecode show: {rest[0]}")
    return state


def check_events(state: TimecodeState, cue_times: list[tuple[int | float, float]]) -> list[str]:
    """Differences between the stored and the wanted events; empty = all correct."""
    wanted = [(float(c), round(t * TICKS_PER_SECOND) / TICKS_PER_SECOND) for c, t in cue_times]
    if state.events == wanted:
        return []
    problems = [f"cue {c:g} at {t:.3f} s is missing" for c, t in wanted if (c, t) not in state.events]
    problems += [f"unexpected event: cue {c:g} at {t:.3f} s"
                 for c, t in state.events if (c, t) not in wanted]
    return problems or ["events are stored twice or in another order"]


# ---------------------------------------------------------------------------
# Playback
# ---------------------------------------------------------------------------

@contextmanager
def programmer_hidden(client: MA3OscClient):
    """Keep the looks that are being stored off the stage: onPC's Blind hides the programmer.

    Storing is not affected.  Blind is switched off again even if sending is interrupted.
    """
    client.send_command("Blind On")
    try:
        yield
    finally:
        client.send_command("ClearAll")      # leaving Blind would show what is left in the programmer
        client.send_command("Blind Off")


def _rewind(client: MA3OscClient, timecode_id: int, sequence_id: int) -> None:
    for cmd in (f"Off Timecode {timecode_id}", f"Off Sequence {sequence_id}",
                f"Top Timecode {timecode_id}"):
        client.send_command(cmd)
        time.sleep(0.1)


def play_in_ma3(client: MA3OscClient, timecode_id: int, sequence_id: int, seconds: float) -> None:
    """Play the timecode show for *seconds*; the PC plays no audio.  Blocks until done."""
    _rewind(client, timecode_id, sequence_id)
    client.send_command(f"Go Timecode {timecode_id}")
    end = time.monotonic() + seconds
    try:
        while time.monotonic() < end:
            time.sleep(min(0.2, max(0.0, end - time.monotonic())))   # keeps Ctrl+C working
    finally:
        client.send_command(f"Off Timecode {timecode_id}")


def play_with_audio(
    client: MA3OscClient,
    timecode_id: int,
    sequence_id: int,
    audio_path: Path,
    device: str | None = None,
) -> None:
    """Play the timecode show and the audio file from 0 s together.  Blocks until done.

    ``Go Timecode`` is sent when the first sample reaches the output, using the delay the
    sound card reports.  No pre-roll is needed: event times are positions in the song.
    """
    import sounddevice as sd
    import soundfile as sf

    data, rate = sf.read(str(audio_path), dtype="float32", always_2d=True)

    _rewind(client, timecode_id, sequence_id)

    first, done = threading.Event(), threading.Event()
    audible_at = 0.0
    position = 0

    def callback(outdata, frames, time_info, status) -> None:
        nonlocal audible_at, position
        if status:
            logger.warning("audio: {}", status)
        if not first.is_set():
            delay = time_info.outputBufferDacTime - time_info.currentTime
            audible_at = time.perf_counter() + min(max(delay, 0.0), 1.0)
            first.set()
        chunk = data[position:position + frames]
        outdata[:len(chunk)] = chunk
        outdata[len(chunk):] = 0
        position += len(chunk)
        if position >= len(data):
            raise sd.CallbackStop

    finished = False
    try:
        with sd.OutputStream(samplerate=rate, channels=data.shape[1], dtype="float32",
                             device=device or None, callback=callback,
                             finished_callback=done.set):
            if not first.wait(timeout=5.0):
                raise RuntimeError("The audio device did not start.")
            time.sleep(max(0.0, audible_at - time.perf_counter()))
            client.send_command(f"Go Timecode {timecode_id}")
            logger.info("Go Timecode {} sent; audio {:.1f} s", timecode_id, len(data) / rate)
            while not done.wait(timeout=0.2):    # short waits keep Ctrl+C working
                pass
        finished = True
    finally:
        if not finished:
            client.send_command(f"Off Timecode {timecode_id}")
