# Quick Start — MLI-OSC-Bridge

Get lights reacting to music in grandMA3onPC in under 5 minutes.

## Prerequisites

- Python 3.11+
- [uv](https://github.com/astral-sh/uv) (`pip install uv`)
- grandMA3onPC installed and running
- A WAV file to play

## 1. Install

```powershell
cd "D:\Claude Code\MLI-osc-bridge"
uv sync
```

## 2. Configure

```powershell
copy .env.example .env
```

Edit `.env`:

```env
MA3_HOST=127.0.0.1   # IP of the machine running MA3 (loopback if same machine)
MA3_PORT=8000         # must match MA3 → Settings → Network → OSC port
```

See [`docs/MA3_SETUP.md`](docs/MA3_SETUP.md) for how to enable OSC in MA3.

## 3. Test the connection

```powershell
uv run mli-bridge test-connection
```

Check the **grandMA3 command line** for `MLI-PING`.

## 4. (Optional) Set up your show

Edit `patch_example.yaml` to match your MA3 patch, then:

```powershell
uv run mli-bridge setup-show patch_example.yaml
```

This creates groups, colour presets, and the main sequence in MA3.

## 5. Preview the event timeline

```powershell
uv run mli-bridge preview path/to/song.wav --events 30
```

Shows the first 30 OSC events without sending anything.

## 6. Play

```powershell
uv run mli-bridge play path/to/song.wav
```

Audio plays through your default output device; OSC commands fire in sync.

To also run show setup before playing:

```powershell
uv run mli-bridge play path/to/song.wav --patch patch_example.yaml
```

### Dry run (no OSC)

```powershell
uv run mli-bridge play path/to/song.wav --dry-run
```

## 7. Tune the show

All weights and thresholds live in `.env`.  Common tweaks:

```env
# Stronger beat flash:
BEAT_FLASH_BRIGHTNESS=1.0

# No strobe (ambient material):
ONSET_STROBE_THRESHOLD=1.1   # impossible threshold = disabled

# Snappier response (less smoothing):
PLAYBACK_LOOP_INTERVAL_MS=0.5

# Earlier audio start (shorter pre-roll):
PRE_ROLL_SECONDS=0.2
```

## Show from an MLI draft

MA3 plays light and song itself; the PC only writes the show. Tested in onPC 2.3.2.0.

### Once: set up onPC

1. Load a show with the 12 RGB fixtures patched and save it under a new name, for example `Test5_MLI`.
   The bridge refuses to write into `Test5`.
2. Open **Menu > In & Out > OSC**. Add a line with port `8000`, mode UDP, no prefix and **Receive Command** = Yes,
   and switch on **Enable Input**.
3. Set `MA3_HOST` and `MA3_PORT` in `.env` to that interface and port. onPC must run on the same PC.
4. Turn up **Sound Out**.
5. In the 3D window pick the camera **Front**. From behind the stage, left and right are swapped.
6. Compare the patch with `fixtures.txt` and `rig.json`:

```powershell
uv run mli-bridge check-rig --show Test5_MLI
```

### For each song

```powershell
$draft = "D:\Claude Code\MLI-cueplacement\outputs\draft.json"
$song = "D:\path\song.wav"
```
```powershell
uv run mli-bridge draft-to-show $draft --wav $song --send --show Test5_MLI
```
```powershell
uv run mli-bridge play-show --tc 101 --seq 101
```

Add `--bpm` if you know the tempo; otherwise it is estimated from the song. The stage stays dark while the
show is written. A new song replaces the last one unless you give other numbers with `--seq` and `--tc`.
Save the show in onPC to keep it.

| Problem | Fix |
|---|---|
| `onPC did not answer` | Is onPC running, with Enable Input and Receive Command on? Is `MA3_HOST` right? |
| `The open show is ...` | Load the right show, or give its name with `--show` |
| `has no sound track` | Write the show again with `--wav`, or play it with `--pc-audio` |
| Left and right swapped | 3D camera is behind the stage: pick **Front** |
| Flash too long or too dark | Change `fade_s` or `floor_pct` in `rig.json`, write the show again |

How to make a draft and what `rig.json` contains: [README](README.md#show-from-a-draft).

## Troubleshooting

| Problem | Fix |
|---------|-----|
| `test-connection` fails | Check MA3 is running and OSC is enabled on port 8000 |
| Lights flash but colours are wrong | Run `setup-show` to load colour presets |
| Audio crackles | Raise sounddevice buffer size (not configurable via .env yet; edit `playback.py`) |
| Events arrive late | Raise `PLAYBACK_LOOP_INTERVAL_MS` to `5` |

## Run the tests

```powershell
uv run pytest -q
```

All tests run without a real MA3 or audio device.
