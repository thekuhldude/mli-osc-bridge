# MLI-OSC-Bridge

Real-time audio → grandMA3onPC light show controller via OSC.

Feed it a WAV file and it analyses the audio offline (beat detection,
energy, onset, frequency bands, structural segments), builds a
deterministic OSC event timeline, then fires commands at grandMA3 in
perfect sync with audio playback.

**No GPU. No API key. No network latency to an LLM.** Runs on CPU in
seconds of pre-analysis, then plays in real time.

> **Working on this repo:** start sessions in `D:\Claude Code\MLI-osc-bridge`, not in MLI-cueplacement.
> For read access to the drafts: `claude --add-dir "D:\Claude Code\MLI-cueplacement"`. Bridge code belongs
> only here. The change-note file is the `codex_aenderungen.md` in this folder.

There are two ways to use it: **live** from a WAV file (next section), or a **finished show from an MLI
draft** that MA3 plays itself, light and sound: [Show from a draft](#show-from-a-draft).

## What it does

1. **Analyses** your WAV with librosa (RMS, beats, onsets, spectral bands, structure).
2. **Builds** a sorted list of `OscEvent` objects — offline, no MA3 traffic yet.
3. **Plays** audio via sounddevice, capturing the exact `perf_counter()` sample-start time.
4. **Fires** OSC commands from a daemon thread, locked to the same clock as the audio.

### Light behaviours

| Trigger | MA3 action | Knob |
|---------|-----------|------|
| Every beat | Master fader flash (outer / inner col alternation) | `BEAT_FLASH_BRIGHTNESS` |
| Every frame (RMS changes) | Master fader follows energy | `ENERGY_DIMMER_FLOOR` |
| Strong onset inside loud section | Strobe burst (on/off/on) | `ONSET_STROBE_THRESHOLD`, `ONSET_ENERGY_GATE` |
| Structural segment boundary | `Goto Seq N Cue M` | automatic |

## Setup

```powershell
uv sync
copy .env.example .env
# Edit .env: set MA3_HOST, MA3_PORT
```

See [QUICKSTART.md](QUICKSTART.md) for step-by-step instructions.

## Usage

```powershell
# Verify MA3 is reachable
uv run mli-bridge test-connection

# Initialise MA3 show (groups, presets, sequence)
uv run mli-bridge setup-show patch_example.yaml

# Analyse audio (no MA3 traffic)
uv run mli-bridge analyze song.wav

# Preview first 20 events
uv run mli-bridge preview song.wav

# Play with lights
uv run mli-bridge play song.wav

# Play + setup show in one step
uv run mli-bridge play song.wav --patch patch_example.yaml
```

## Timecode show from an intent file

```powershell
# Write the cues, a timecode show that fires each cue at its start_s, and the song as its sound track
uv run mli-bridge intent-to-show example_intent.json fixtures.txt --send --seq 1 --tc 1 --wav song.wav

# MA3 plays light and sound
uv run mli-bridge play-show --tc 1 --seq 1
```

- Without `--wav` the show has no sound. Then the PC can play the song: `play-show song.wav --tc 1 --pc-audio`.
- Colours are sent as `At Absolute Decimal8 <0-255>`. `--no-decimal-colors` gives the old form, where MA3
  reads 0-255 as percent.
- After sending, the events are read back from onPC and compared. This needs onPC on the same
  PC; otherwise add `--no-check`.
- Cue numbers in the sequence are overwritten. An existing timecode show is replaced only if the
  bridge created it (name starts with `MLI Sequence`), or with `--overwrite-timecode`.
- `--time-triggers` gives the old behaviour without timecode. Play that with `play-show song.wav`.
- Tested on onPC 2.3.2.0. The Lua calls that create events are not in the official manual:
  run the command once after an onPC update, the check reports missing events.

## Show from a draft

From a `draft.json` to a show that MA3 plays itself. Tested in onPC 2.3.2.0 on 2026-12-22.

```
song.wav -> MLI-cueplacement make_draft.py -> draft.json
draft.json + rig.json + fixtures.txt -> draft-to-show -> sequence 101 + timecode 101 + sound 101 in onPC
play-show -> MA3 plays light and sound together
```

Set up onPC once as in [QUICKSTART.md](QUICKSTART.md#show-from-an-mli-draft). Then, for each song:

```powershell
# 1. The draft, in MLI-cueplacement
cd "D:\Claude Code\MLI-cueplacement"
uv run python scripts/make_draft.py "D:\path\song.wav" --output outputs/draft.json

# 2. Look at it first: writes commands.jsonl and cues.md to outputs/ma3_show/<draft>/, sends nothing
cd "D:\Claude Code\MLI-osc-bridge"
$draft = "D:\Claude Code\MLI-cueplacement\outputs\draft.json"
uv run mli-bridge draft-to-show $draft --wav "D:\path\song.wav"

# 3. Write it into the open show, with the song as sound track
uv run mli-bridge draft-to-show $draft --wav "D:\path\song.wav" --send --show MyShow

# 4. Play it
uv run mli-bridge play-show --tc 101 --seq 101
```

- **Safety:** `--show` must match the open show. A show named `Test5` is never written. Sequences, timecode
  shows and sounds that the bridge did not create are not replaced.
- **Check:** after sending, every stored value and event is read back from onPC and compared with the draft.
- **Stage stays dark while writing:** `Blind` is on during sending. The programmer is cleared.
- **Tempo:** effects need the BPM. `--bpm` wins; otherwise the draft, then an estimate from `--wav`.
- **Sound:** MA3 plays the song from its sound pool. The light was 18 ms after the sound (median of 10, one
  video frame is 33 ms). `play-show song.wav --tc 101 --seq 101 --pc-audio` is the fallback with the song on
  the PC; there the light was 154 ms late. `draft-to-show --no-sound` leaves the sound track out.
- **Timing only:** `check-show draft.json --bpm 120 --show MyShow` plays the show and measures when the cues
  start. It also measures the light if onPC outputs DMX, which needs MA hardware.

### rig.json

| Key | Meaning |
|---|---|
| `cells` | Fixtures per height (truss, mid, floor) and side. **Left is left as seen from the audience** (low X in MA3) |
| `colors` | RGB of colours that MA3 names do not cover |
| `flash` | `hold_s` at full, then `fade_s` down to `floor_pct` |
| `cycles_per_beat` | Effect speeds: 1 = once per beat, 0.25 = once in 4 beats |
| `chase_reverse` | `true`: chases run from right to left |

For another rig, export `List Fixture` from the MA3 System Monitor to `fixtures.txt`, change `cells`, then run
`uv run mli-bridge check-rig --show MyShow`. Front and back cannot be shown: a cell has one fixture depth.

## Architecture

```
song.wav → analyze() → EventScheduler.build_timeline()
                              │
              ┌───────────────┴───────────────┐
              │                               │
   sounddevice stream                    CueEngine thread
   (audio to DAC)                   (OSC → grandMA3onPC:8000)
              │                               │
              └──── shared clock (perf_counter t0) ──────┘
```

Full details in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Tests

```powershell
uv run pytest -q
```

The tests need neither MA3 nor an audio device. Drafts are checked against a simulated console
(`tests/ma3_sim.py`), which follows the rules seen in onPC 2.3.2.

## Configuration

All knobs are in `.env` (see `.env.example`):

| Variable | Default | Description |
|----------|---------|-------------|
| `MA3_HOST` | `127.0.0.1` | grandMA3 IP |
| `MA3_PORT` | `8000` | OSC UDP port |
| `FPS` | `30` | Analysis frame rate |
| `PRE_ROLL_SECONDS` | `0.5` | Silence before audio |
| `BEAT_FLASH_BRIGHTNESS` | `1.0` | Peak flash level |
| `ENERGY_DIMMER_FLOOR` | `0.05` | Never fully black |
| `ONSET_STROBE_THRESHOLD` | `0.80` | Strobe trigger level |
| `ONSET_ENERGY_GATE` | `0.55` | Min RMS for strobe |
| `PLAYBACK_LOOP_INTERVAL_MS` | `1` | Engine poll rate |

## Requirements

- Python 3.11+
- `ffmpeg` not required (pure Python audio via sounddevice + soundfile)
- grandMA3onPC with OSC input enabled on port 8000

## Limitations

- Live mode only: controls the master dimmer fader and sequence cues by default.
  Per-fixture RGB control requires patching group executor mappings in
  `engine/cue_engine.py`.
- OSC gives no feedback. Timecode shows are read back through files instead, so onPC must run on the
  same PC for that.
- Timing precision is OS-dependent; Windows process priority may need
  raising for sub-5 ms jitter on loaded systems.
