"""Song as a sound track inside the timecode show, and the audio-against-light test.

The 2.3 manual lists only Ogg Vorbis as a sound format, with 100 MB for all sounds.
``Import Sound Library "x.ogg"`` works only once per file in onPC 2.3.2: afterwards onPC lists the
file under a name of its own and answers "Illegal object", leaving an empty sound.  Setting the
property FileName loads the file every time, also after it was overwritten.
"""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import numpy as np

SOUND_LIMIT_BYTES = 100 * 1024 * 1024
# Uneven spacing, so a click can never be matched to the wrong flash.
CLICK_TIMES = (2.0, 4.0, 6.5, 8.5, 11.5, 13.5, 16.0, 18.0, 21.0, 23.0)
CLICK_SHOW_S = 25.0


def sounds_folder() -> Path:
    base = Path(os.environ.get("PROGRAMDATA", "C:/ProgramData"))
    return base / "MALightingTechnology" / "gma3_library" / "media" / "sounds"


def safe_name(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "_", name).strip("_")[:60] or "song"


def to_ogg(wav: Path, target: Path) -> float:
    """Convert to Ogg Vorbis block by block; returns the length in seconds."""
    import soundfile as sf

    target.parent.mkdir(parents=True, exist_ok=True)
    with sf.SoundFile(str(wav)) as src:
        with sf.SoundFile(str(target), "w", src.samplerate, src.channels,
                          format="OGG", subtype="VORBIS") as dst:
            for block in src.blocks(blocksize=65536, dtype="float32", always_2d=True):
                dst.write(block)
        seconds = len(src) / src.samplerate
    if target.stat().st_size > SOUND_LIMIT_BYTES:
        raise ValueError(f"{target.name} is larger than the 100 MB MA3 allows for all sounds")
    return seconds


def sound_commands(file_name: str, sound_id: int, timecode_id: int) -> list[str]:
    """Load a file from the sounds folder and add it as second track of the timecode show."""
    return [
        f"Store Sound {sound_id} /NoConfirmation",
        f'Set Sound {sound_id} Property "FileName" "{file_name}"',
        f"Store Timecode {timecode_id}.1.2 /NoConfirmation",
        f"Assign Sound {sound_id} At Timecode {timecode_id}.1.2 /NoConfirmation",
    ]


# ---------------------------------------------------------------------------
# Click test
# ---------------------------------------------------------------------------

def click_wav(path: Path, rate: int = 44100) -> None:
    """Short beeps at CLICK_TIMES."""
    import soundfile as sf

    audio = np.zeros(int(CLICK_SHOW_S * rate), dtype="float32")
    n = int(0.08 * rate)
    beep = 0.8 * np.sin(2 * np.pi * 1000 * np.arange(n) / rate)
    beep[-n // 4:] *= np.linspace(1, 0, n // 4)
    for t in CLICK_TIMES:
        start = round(t * rate)
        audio[start:start + n] = beep
    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(path), audio, rate, subtype="PCM_16")


def click_draft() -> dict:
    """The whole rig flashes white with every beep."""
    ends = [*CLICK_TIMES[1:], CLICK_SHOW_S]
    everything = {"all": True, "vertical": [], "horizontal": [], "depth": []}
    return {"cues": [
        {"cue_number": i, "start_s": start, "end_s": end, "states": [
            {"group": everything, "colors": ["white"], "effect": "flash", "intensity": 100, "active": True}]}
        for i, (start, end) in enumerate(zip(CLICK_TIMES, ends), 1)]}


def measure_video(video: Path) -> dict:
    """Offset between beeps and flashes in a phone video.  Positive = light after sound."""
    fps = _frame_rate(video)
    size = 32
    raw = _ffmpeg(video, ["-an", "-vf", f"fps={fps},scale={size}:{size},format=gray", "-f", "rawvideo", "-"])
    frames = np.frombuffer(raw, np.uint8).reshape(-1, size * size).astype(float)
    # The screen may fill only part of the picture: use the pixels that change most.
    lively = np.argsort(frames.std(axis=0))[-size * size // 5:]
    light = _rises(frames[:, lively].mean(axis=1), fps)

    rate = 8000
    raw = _ffmpeg(video, ["-vn", "-ac", "1", "-ar", str(rate), "-f", "s16le", "-"])
    audio = np.frombuffer(raw, np.int16).astype(float)
    hop = 16                                                     # 2 ms
    audio = audio[: len(audio) // hop * hop].reshape(-1, hop)
    # Only the 1 kHz beep counts, not room noise or music.
    tone = np.exp(-2j * np.pi * 1000 * np.arange(hop) / rate)
    sound = _rises(np.convolve(np.abs(audio @ tone), np.ones(3) / 3, "same"), rate / hop)

    pairs = []
    for t in sound:
        near = light[np.abs(light - t).argmin()] if len(light) else np.inf
        if abs(near - t) < 0.5:
            pairs.append((near - t) * 1000)
    if len(pairs) < 5:
        raise ValueError(f"only {len(pairs)} beep/flash pairs found "
                         f"({len(sound)} beeps, {len(light)} flashes); 5 are needed")
    return {"offset_ms": float(np.median(pairs)), "min_ms": min(pairs), "max_ms": max(pairs),
            "pairs": len(pairs), "frame_ms": 1000 / fps}


def _rises(x: np.ndarray, rate: float) -> np.ndarray:
    """Times where the signal goes from low to half its height, at least 1 s apart."""
    low, high = np.percentile(x, 50), np.sort(x)[-max(5, len(x) // 500):].mean()
    above = x > low + 0.5 * (high - low)
    times, last = [], -np.inf
    for i in np.flatnonzero(above[1:] & ~above[:-1]) + 1:
        if i / rate - last > 1.0:
            times.append(i / rate)
            last = i / rate
    return np.array(times)


def _frame_rate(video: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=avg_frame_rate", "-of", "csv=p=0", str(video)],
                         capture_output=True, text=True, check=True).stdout.strip().split("\n")[0].strip(",")
    number, _, per = out.partition("/")
    return float(number) / float(per or 1)


def _ffmpeg(video: Path, args: list[str]) -> bytes:
    done = subprocess.run(["ffmpeg", "-v", "error", "-i", str(video), *args], capture_output=True)
    if done.returncode or not done.stdout:
        raise ValueError(f"ffmpeg could not read {video.name}: {done.stderr.decode(errors='replace')[:300]}")
    return done.stdout
