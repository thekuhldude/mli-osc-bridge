# Acceptance test: draft to grandMA3 show

## Result: passed on 2026-12-22 (onPC 2.3.2, show `Test5_MLI`, judged by eye by the user)

| Step | Result |
|---|---|
| Test card | All 12 colours, rows, levels, ab_switch, color_change, pulse and flash right |
| Song 14 | All four checked cues right |
| Song 4 (watched) | Right; flash as wanted, defaults stay |
| Sound from MA3 | Light 18 ms after the sound (median of 10, range -15 to 51 ms) |
| Sound from the PC | Light 154 ms after the sound (median of 10, range 121 to 154 ms) |

**Found afterwards:** the 3D camera stood behind the stage, so left and right were swapped. The columns were
right (sent left, center, right; seen the other way round). The chase was not: it looked left to right, so for
the audience it ran right to left. Fixed on 2026-12-22 and checked in the 3D view. Any chase written before
that has to be written again.

The commands below are the test as it was run; `--ma3-sound` is now the default and the PC audio needs
`--pc-audio`.

---

About 15 minutes, onPC 2.3.2 on this PC. Run everything in PowerShell from the repo folder.
If a command ends in red, stop there and send me its text.

State 2026-12-21 (real onPC 2.3.2, show `Test5_MLI`): every stored value of the test card, song 14 and
song 4 was read back and matches the draft; cue timing measured for the test card and song 14; the sound
files load. onPC without MA hardware grants no DMX universe, so **light output cannot be measured and must
be judged by eye** in the 3D view. Not checked yet: how it looks, whether sound is audible, the offset.

## 1. Prepare (4 min)

In onPC: load `Test5`, then Backup menu > **Save as** > `Test5_MLI`. The bridge refuses to write while
`Test5` is open. Turn on OSC (Enable Input, Receive Command) and open the 3D view.

```powershell
cd "D:\Claude Code\MLI-osc-bridge"
uv run mli-bridge check-rig --show Test5_MLI
```

## 2. Test card (2 min)

```powershell
uv run mli-bridge draft-to-show examples/testcard.json --send --show Test5_MLI
uv run mli-bridge check-show examples/testcard.json --show Test5_MLI
```

Look at (38 s): 12 colours for 1 s each (red, green, blue, white, orange, yellow, cyan, lightblue, violet,
magenta, pink, dark), then rows, columns, 25/50/75 %, then a chase (second 20 to 26).
Report: any colour that looks wrong, and whether the chase runs left to right.

## 3. Song 14 (4 min)

```powershell
$draft = "D:\Claude Code\MLI-cueplacement\outputs\experiments\draft_compare\draft_14__deployed.json"
$song = "D:\Timecode_Shows\14\A_L8-CE2-Timecode-grandMA3.wav"
uv run mli-bridge draft-to-show $draft --bpm 100 --send --show Test5_MLI
uv run mli-bridge check-show $draft --bpm 100 --wav $song --show Test5_MLI
```

| Cue | Time | Should look like |
|---|---|---|
| 1 | 0:09.5 | Floor, outer two fixtures: cyan, half bright |
| 3 | 0:27.1 | Everything lit: white, but pink in the center of mid and floor |
| 7 | 1:04.4 | Truss only: left one strobes, the other three hit once and fade out |
| 9 | 1:23.7 | Truss, outer two fixtures: white |

Report: these four cues right or wrong.

## 4. Sound (5 min)

Turn up Sound Out in onPC. Use wired or built-in speakers, not Bluetooth.

```powershell
uv run mli-bridge sound-test --show Test5_MLI
```

Film the 3D view with your phone, with sound, at 60 fps if possible, once per command (25 s each).
The first one plays the sound in MA3, the second one on the PC:

```powershell
uv run mli-bridge play-show outputs\ma3_show\click.wav --tc 112 --seq 112 --ma3-sound
uv run mli-bridge play-show outputs\ma3_show\click.wav --tc 111 --seq 111
```

Copy both videos to the PC and measure:

```powershell
uv run mli-bridge measure-offset "PATH\TO\video1.mp4"
uv run mli-bridge measure-offset "PATH\TO\video2.mp4"
```

If you heard beeps in the first one, put the real song into the show and listen to about 30 s:

```powershell
uv run mli-bridge draft-to-show $draft --bpm 100 --wav $song --sound --send --show Test5_MLI
uv run mli-bridge play-show $song --tc 101 --seq 101 --ma3-sound
```

Report: beeps from MA3 yes or no, both offset lines, song from MA3 yes or no.

## 5. Song 4, only to watch, after song 14 passed (4 min)

```powershell
$draft4 = "D:\Claude Code\MLI-cueplacement\outputs\experiments\draft_compare\draft_4__deployed.json"
$song4 = "D:\Timecode_Shows\4\A_Timecoded-Lightshow-with-E_Cue-Live-by-M-SILVER.wav"
uv run mli-bridge draft-to-show $draft4 --bpm 85.7 --send --show Test5_MLI
uv run mli-bridge play-show $song4 --tc 101 --seq 101
```

This replaces song 14 in sequence and timecode 101. What to watch for:

- **Flash (0:03 to 0:12 and 0:41 to 0:47):** does one hit with a 1 s fade match what you meant? Too long or
  too dark: change `fade_s` or `floor_pct` in `rig.json`, then run both commands again.
- **Chase (1:46 to 2:44):** at 85.7 BPM one run takes 2.8 s, but 12 of 14 chase cues are shorter, so it may
  not read as movement. Try `"chase": 1` in `rig.json`.
- **Darkness:** 13 cues are completely dark, the longest from 1:27.5 for 9.8 s. This comes from the draft.
- **Tempo:** 85.7 BPM is an estimate. Effects follow the tempo but are not locked to the beat.
