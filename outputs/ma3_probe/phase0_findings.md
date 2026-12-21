# Phase 0: inventory and timecode findings

> **Update 2026-12-20: timecode is solved and tested, see `timecode_result.md`.** The text below is
> the state before the test. Statements marked unverified there are settled in that file.

As of 2026-12-19, before anything was tried in onPC. `translation_layer_plan.md` follows
once the probe results are in.

**Short version:** grandMA3 has no timecode trigger on cues, which is why the old command did
nothing. Timecode is its own object whose events point at cues. Most likely route: build cues
and timecode structure by `/cmd`, add the events with a small Lua file also started by `/cmd`.

## 1. Inventory

| Part | State | Evidence |
|---|---|---|
| OSC client, `/cmd` | Works (you filmed it) | Command control via `/cmd` is documented [1] |
| `intent-to-show` | Works for `example_intent.json`; rejects today's drafts | Dry run: 293 commands for 4 cues |
| `grid-to-ma3`, `play-show` | Work with time triggers, drift | Input is the old `.npz` grid, not drafts |
| `read-patch-file`, `grid_groups` | Work; 12 fixtures, 3 rows x **4** columns | Drafts use 3 columns |
| `read-patch` (TCP 30000) | Replaced by `read-patch-file` (commit 33180c4) | Not run |
| `setup-show` colour presets | Probably broken: `SelectAll` and `ColorPreset` have no page in the 2.3 manual | Not run |
| `play`, `preview` (live values) | Run, but do not scale to many fixtures | Your finding |
| README, QUICKSTART | Outdated: describe live mode only, "9 tests" | 91 tests before this session |
| `.env` | `MA3_HOST=192.168.1.14` (this PC), not 127.0.0.1 | `.env.example` is deleted locally, uncommitted |

### What the bridge expects and what a draft delivers

Two draft formats exist. `make_draft.py` writes the **9-cell** one today (`outputs/draft.json`,
`SYSTEM_REFERENCE.md` §2.6). The numbered `draft_*.json` files use the older one with a group
name. Both fail `ShowIntent` validation.

| Field | `intent_schema` | `draft.json` (9 cells) |
|---|---|---|
| Place | `group`: all/truss/mid/floor/left/right | `group`: object with `vertical`, `horizontal`, `depth`; no "center" in the bridge |
| Colour | `color`, one name | `colors`, a list; `lightblue` and `violet` are unknown to the bridge |
| Effect | object with type and speed; none/pulse/strobe/chase | plain text, no speed; also flash, color_change, ab_switch |
| Intensity | 0-100 | 25/50/75/100 |
| Time | `start_s`, `duration_s` (required), `fade_s` | `start_s`, `end_s`; no fade |
| Tempo | `bpm` | missing |
| Empty cue | rejected | occurs (3 of 77) |
| Overlap | not defined | last state wins (§5.2); 5 of 77 cues |
| Unlit places | keep their previous value | are dark |

`flash` is the biggest gap: 105 of 130 states in `draft.json`, and the bridge has no flash.

### Faults in the current translation (found by reading, not changed)

1. **The first cue's time is ignored.** Cue 1 always fires when the audio starts
   (`intent_to_ma3.py:407`). In `draft.json` the first cue is at 22.567 s, so the whole show
   would run 22.6 s early. The example starts at 0 s, which hides this.
2. **Pre-roll differs.** `intent-to-show` writes 2.0 s, `play-show` waits 0.5 s (`.env`).
   That alone is a 1.5 s offset unless `--pre-roll 0.5` is passed.
3. **Rounding adds up.** Each gap is rounded to 10 ms (`:410`). Worst accumulated error on four
   real drafts: 24-50 ms. It explains part of the drift, not necessarily all of it.
4. **`fade_s` is never sent.**
5. **Colour values 0-255** are sent to `At`. Whether MA3 reads 150 as 100 % is unverified; the
   probe stores one such cue to find out.

## 2. Timecode: what is known

Confidence: **Manual** = official 2.3 manual. **MA tests** = MA's own test scripts installed
with 2.3.2 under `shared/resource/lib_plugins/systemtests`, strong but not a documented
interface. **Community** = third party, other or unknown version, so unverified for 2.3.2.

| Statement | Source |
|---|---|
| Cue trigger types are Go, Time, Follow, Sound, BPM. There is no timecode type | Manual [2] |
| Structure: timecode show → track group → track (has a target) → time range → events | Manual [3][4][5] |
| `Store Timecode`, `Go`, `Top`, `Set Timecode … "Duration"` | Manual [6] |
| Recording: `Record (On/Off) Timecode N` | Manual [7] |
| Adding events is described only for the screen, not for command line or Lua | Manual [3] |
| `Store Timecode N.1` makes a group with one track; `Assign <sequence> At Timecode N.1.1` sets the target | MA tests: `db/system_test_timecode_move_special.lua`, `…_record.lua` |
| An event has `RawTime`, `Token` (e.g. Goto) and `CueDestination` | MA tests: `…_record.lua` |
| Recording `Go` from the command line creates Goto events with the right cue | MA tests: `…_record.lua` |
| Lua can create events: `Append("CmdSubTrack")`, `Append("CmdEvent")`, then `Set` | Community [8] (measured on 2.5.1) and [9] (no version) |
| One second = 16777216 ticks | Community [8][9] |
| The command line alone cannot address events | Community [8]; MA tests use `Set <event> Property "Time"`, so the probe checks |
| `Import … Library "file.xml" At …`, `Export …` | Manual [10][11]; timecode files land in `gma3_library/datapools/timecodes` [12] |
| Timecode XML format (`CmdEvent Time="…" CueDestination="…"`) | Community [13], written for data version 1.4 |
| A sound can be a track target, so MA3 plays the audio itself. Limit 100 MB for all sounds | Manual [5][14] |
| `LuaFile "path"` runs a Lua file without importing it | Manual [15] |

### Routes compared

| Route | For | Against | Probe phase |
|---|---|---|---|
| **/cmd + Lua events** (expected choice) | Exact times, no file exchange, Lua can also read back what was stored | `Append` for events is undocumented | structure, luaevents |
| XML import | Reviewable file | Undocumented format, may change per version, refers to cues internally | importxml |
| Recording | Documented | Takes the song's full length, imprecise | record |
| /cmd only | Simplest | Probably impossible | cmdevents |

If the sound track works, MA3 plays audio and cues from one timeline. That would remove the
separate audio start and the pre-roll.

## 3. Sources

Manual pages were read from the copy installed with onPC 2.3.2 and have the same file names
under `https://help.malighting.com/grandMA3/2.3/HTML/`. Several of them are still headed
"Version 2.2" by MA.

1. `remote_inputs_osc.html`
2. `cue_sequence_sheet.html` (Trig Type)
3. `timecode_create.html`
4. `timecode_track_groups.html`, `timceode_time_ranges.html` (MA's spelling)
5. `timecode_tracks.html`
6. `keyword_timecode.html`
7. `keyword_record.html`
8. https://github.com/bdstark/gma3-mcp/blob/HEAD/docs/probes/sb-08-timecode-macos-2.5.1.md
9. https://forum.malighting.com/forum/thread/68641-lua-for-creating-new-timecode-events/
10. `keyword_import.html`
11. `keyword_export.html`
12. `fm_folder_structure.html`
13. https://github.com/edendolev1/Reaper_Markers_GrandMA3 (`venv/Example_timecode.xml`)
14. `sound_pool.html`
15. `keyword_luafile.html`

The 2.3 release notes list nothing that contradicts this. Their last part was only available to
me as a summary, not word for word.
