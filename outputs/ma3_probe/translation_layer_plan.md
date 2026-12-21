# Phase 1 plan: from draft.json to a playable grandMA3 show

2026-12-21. **Approved and built the same day; the test in onPC is still open** (`acceptance_test.md`).
Decisions: all defaults. The colour fix for `intent-to-show` stays behind `--decimal-colors` until the
measured DMX values are right. "Unverified" = not tested in onPC.
Counts come from 7 real drafts (`draft.json` = song 43, and the deployed drafts of songs 2, 4, 5, 14,
16, 20): 318 cues, 686 states.

## 1. How a draft becomes commands

**An adapter, plus three small optional additions to `intent_schema`.** New command:
`mli-bridge draft-to-show draft.json rig.json [--bpm N] [--dry-run | --send --show NAME]`

draft → look per cell → look per fixture (via `rig.json`) → `ShowIntent` → existing translator and timecode

- **Why an adapter:** boxes, depth, "last state wins" and dark cells are rules of the draft. They stay
  in one file (`draft_adapter.py`) if the draft format changes again.
- **Why the schema still changes:** it cannot address single fixtures (`fixtures: [5, 8]`), number a cue
  2.5 (needed for flash), or describe two-colour and A/B effects. Old intent files stay valid.
- **Input:** `draft.json` as written by `make_draft.py`, or the `draft_compare` files, which hold the
  same draft one level down under `"draft"`. The old group-name format is refused with a clear message.
- **Dry run:** writes `commands.jsonl`, one `{t, cmd}` per line. `t` is the song time of the cue the
  command belongs to, `null` for setup. It also prints one line per cue and everything the rig cannot show.
- **Safety:** `--send` stops if the open show is not the one named in `--show`, and always for `Test5`.

## 2. rig.json

```json
{"cells": {"truss": {"left": [5], "center": [6, 7],   "right": [8]},
           "mid":   {"left": [9], "center": [10, 11], "right": [12]},
           "floor": {"left": [1], "center": [2, 3],   "right": [4]}},
 "colors": {"lightblue": [120, 180, 255], "violet": [150, 80, 255]},
 "flash": {"hold_s": 0.1, "fade_s": 1.0, "floor_pct": 0},
 "cycles_per_beat": {"pulse": 1, "chase": 0.25, "strobe": 4, "color_change": 1, "ab_switch": 1}}
```

- A cell can also be `{"front": [...], "back": [...]}`. IDs are checked against `fixtures.txt`: unknown
  or doubly used fixtures are an error, unused ones a warning.
- **Depth cannot be shown on this rig:** each cell has fixtures at one depth only (truss y = 4 m, mid and
  floor y = 2 m). 323 of 686 states name a depth. Default: light the cell anyway and list it in the dry run.

## 3. Decisions

| Gap (how often) | Recommended default | Alternative |
|---|---|---|
| **flash** (197 states) | One hit: full level at once, hold 0.1 s, then fade to dark over 1 s, or by the end of the cue if sooner. Built as a second cue `N.5` with its own timecode event | Repeat on the beat; fade to a rest level (`floor_pct`); hold like `none` |
| **color_change** (11) | Static in the drafted colour, with a warning: these drafts give one colour and no speed. With 2+ colours: a colour phaser | Alternate with white |
| **ab_switch** (5) | Left and right fixtures of the state alternate; drafts do not say what A and B are. If the state has only one side: static | Alternate every second fixture |
| **center** | The two inner columns; left and right are the outer ones. Every fixture is in exactly one cell | Left = 2, right = 2, center = the inner two again (cells then share fixtures) |
| **Several colours per state** (0) | Use the first, list the rest | Spread them over the fixtures |
| **lightblue** (17), **violet** (10) | RGB values of your labelling tool. The other ten names keep the bridge's values | Labelling-tool values for all |
| **Intensity** 25/50/75/100 | Same number as dimmer percent | A curve in `rig.json` |
| **Empty cues** (19) | All fixtures dark, as in the draft viewer | Keep the previous look |
| **Overlapping states** (80 cues) | Last state wins, as in the viewer. In these drafts overlapping states never disagree | Stop with an error |
| **Unlit places** | Dark: every cue sets all 12 fixtures. Colour `off` (7 states) is dark too, and so is everything after the last cue | Keep the previous value |
| **Fades** (not in the draft) | 0 s, except the flash fade-out | One fixed fade for all cues |
| **Tempo** (not in the draft) | `--bpm`; otherwise the bridge's own beat detection, printed as an estimate | Fixed speeds in Hz |

**About flash:** the labelling tool offers the word but does not define it. In your labels (23 shows
with looks, frozen test shows left out) a cue with flash lasts 1.26 s in the middle case. In `draft.json` 105 of 130
states are flash, so this choice sets the look of the whole show.

## 4. The five faults from phase0_findings §1

| Fault | On the timecode route | With `--time-triggers` |
|---|---|---|
| 1. First cue's time ignored | **Fixed** | Remains |
| 2. Pre-roll 2.0 s against 0.5 s | **Fixed**, no pre-roll | Remains |
| 3. Rounding adds up | **Fixed**, each event has its own absolute time | Remains |
| 4. `fade_s` never sent | **Remains.** Fix: `Set Cue … Property "CueFade"` (stored correctly in the probe export). Used by `draft-to-show` only | Remains |
| 5. Colours sent as 0-255 | **Remains**, effect unverified. Fix: `At Absolute Decimal8 150`, the manual's 0-255 form. I recommend it for `intent-to-show` too | Same |

Reading the code and manual turned up two more. Both would affect the draft route:

- **Effect speed:** `1/4` at 120 BPM is sent as 480 without a unit. The manual says MA3 then uses the unit set
  in the user profile, possibly Hz. Even as BPM it gives two cycles per beat, not one: one beat is one phaser
  step, and a cycle has two (corrected; this plan first said four). `draft-to-show` counts steps and always
  sends `BPM`. `intent-to-show` is unchanged.
- **Mixed cues:** after an effect, the next group in the same cue may land in phaser step 2 (unverified).
  Fix: write static fixtures first and select the step explicitly.

## 5. Acceptance test (onPC 2.3.2; your part about 15 minutes)

**Song 14** (`draft_14__deployed.json`): 88 s, 11 cues, every effect except chase and ab_switch. A
30-second **test card** adds those two and all 12 colours.

| Step | You | Script | Pass |
|---|---|---|---|
| 1. Prepare (4 min) | Load Test5, save as `Test5_MLI`, turn on OSC input, open the 3D view | Reads show name, fixtures, positions and DMX addresses | Same as `fixtures.txt` |
| 2. Test card (2 min) | Watch: are the 12 colours right, does the chase run left to right? | Reads DMX values during playback | See below |
| 3. Song 14 (4 min) | Compare 4 cues with a printed list: 1 (floor outer, cyan), 3 (all lit, white, pink in the center of mid and floor), 7 (flash), 9 (truss outer only) | Reads DMX, writes a table: cue × fixture, wanted / measured | See below |
| 4. Sound (5 min) | Turn up Sound Out, film the screen with your phone during a click test | Builds the sound track; measures the offset from your video | See below |

- **Light:** every steady cue has exactly the right fixtures lit, each colour value within 3 of 255. Effects
  reach both end values; pulse and chase speed within 10 %; strobe is judged by eye if sampling is too slow.
- **Timing:** all events are read back correctly and every cue is active within 50 ms of its time.
- **How light is measured:** Lua `GetDMXValue` is in the manual and in MA's own tests, but unverified on your
  PC. If it returns nothing, you compare all 11 cues by eye (about 5 minutes more).
- **Sound:** the manual lists only Ogg Vorbis (`.ogg`), so the bridge converts the WAV; size limit is 100 MB
  for all sounds. Import and track commands are unverified. If the song plays and the offset is at most
  40 ms, MA3 becomes the default player and the separate PC audio start goes. If not, I measure
  `play-show` the same way and report its offset. A 60 fps video resolves about 17 ms.

## 6. Build (after approval)

`draft_adapter.py`, `rig.json`, `draft-to-show`, test card, DMX reader, `.ogg` conversion. Tests: cells to
fixtures, last wins, dark and empty cues, flash timing, every effect and colour, both draft wrappers, bad rig
files, and `intent-to-show` output unchanged except for the colour fix if you approve it. Not included:
commits, or any change to MLI-cueplacement or Models A/B.
