# Timecode in grandMA3 2.3.2: solved by /cmd

Tested on 2026-12-20 in onPC 2.3.2.0, show `MLI_Probe`. Script: `probes/ma3_timecode/timecode1.py`.

## The commands that work

Send each line as one `/cmd` string, in this order. Sequence 1 with its cues must exist first.

```
Store Timecode 1 /NoConfirmation
Store Timecode 1.1 /NoConfirmation
Assign Sequence 1 At Timecode 1.1.1 /NoConfirmation
Set Timecode 1 Property "LoopMode" "Off"
Lua "ObjectList('Timecode 1.1.1.1')[1]:Append('CmdSubTrack')"
```

Then one line per event. `RawTime` is seconds x 16777216, here 3 s for cue 2:

```
Lua "local e=ObjectList('Timecode 1.1.1.1.1')[1]:Append('CmdEvent') e:Set('RawTime',50331648) e:Set('Token','Goto') e:Set('CueDestination',ObjectList('Sequence 1 Cue 2')[1])"
```

Start with `Go Timecode 1`, rewind with `Top Timecode 1`, stop with `Off Timecode 1`.

## Evidence

| Check | Result |
|---|---|
| Events stored | 1.000000 / 3.000000 / 5.000000 s, Goto cue 1 / 2 / 3 (`results/T4_events_4.txt`) |
| Playback, 2 runs | Each cue active within one sample (about 35 ms) of its event time (`results/T5_play.json`) |
| Cue triggers | Stay on `Go`; no `TrigTime` needed |

## What does not work

| Command | Result |
|---|---|
| `Store Timecode 1.1.1.1.1` and `1.1.1.1.1.1` | Nothing stored, with and without setting `"Time"` first |
| `Set Timecode 902.1.1.1.1.1 Property "Time" "1"` | No event created |
| Old form: `Store Sequence 902 Cue 1 Timecode 902 At 00:00:01.00` | Adds an empty track group to the timecode show, no event |

## Other routes that also worked (2026-12-19)

- **XML import:** an exported file with edited event times imports correctly. Times are rounded to 1 ms.
- **Recording:** `Record Timecode N`, then `Go+`, then `Record Off Timecode N`. Runs in real time and is less exact.

## Limits

- `Append` and the event properties are not in the 2.3 manual (only `Lua`, `Store Timecode` and
  `Go`/`Top Timecode` are). Check again after an onPC update.
- The test cues are empty because `MLI_Probe` has no fixtures patched. Cue triggering is tested, light output is not.
- Not tested: a full song, what you hear against what you see, and the sound track inside the timecode show.

## Built into the bridge (2026-12-20)

`intent-to-show` writes the timecode show, `play-show --tc N` plays it (`src/mli_bridge/timecode.py`).
Measured in onPC with a silent WAV:

| Check | Result |
|---|---|
| Event at 0 s | Fires |
| 12 real cue times from `draft.json` (22.567-44 s) | 12 of 12 fired |
| MA3 cursor against PC clock over 45 s | About 2 ms change |
