> **No longer needed (2026-12-20).** The command route works, so the manual part is obsolete.
> Result: `outputs/ma3_probe/timecode_result.md`.

# Timecode probe: what you do in onPC

About 20 minutes of your time. Part A is nearly automatic, part B is manual.
Work only in the copy `MLI_Probe`, never in a show you need.

| Step | Who | Time |
|---|---|---|
| 0 Prepare onPC | you | 3 min |
| A1 Automatic probe | script, you start it | 1 min |
| A2 Sound track | script, you listen | 1 min |
| A3 Long-run drift | script, can run alone | 3 min |
| B Build and export by hand | you | 10 min |
| C Report back | you | 2 min |

The scripts need no `List` reading from you: MA3 writes what it stored into
`outputs/ma3_probe/results/`. The probe Lua has never run in a real onPC yet, so an
error in step A1 is possible. If it stops, send me what it printed; nothing is lost.

## 0. Prepare onPC

1. Start grandMA3 onPC 2.3.2.
2. Type these in the **grandMA3 command line** (not PowerShell). `Test5` is any show that
   has the RGB fixtures 1-12:
   - `LoadShow "Test5"`
   - `SaveShow "MLI_Probe"`
3. Menu → In & Out → OSC: **Enable Input** on, and in the port 8000 line **Receive Command = Yes**.

The probe sends to the address in `.env` (currently `192.168.1.14`, this PC). If that gets
no answer, add `--host 127.0.0.1` to the commands below.

## A1. Automatic probe (PowerShell, about 1 minute)

```powershell
cd "D:\Claude Code\MLI-osc-bridge"
```

```powershell
uv run python probes/ma3_timecode/probe.py auto
```

It writes only to Sequences and Timecodes 901-906, and stops if one of them is already in use.

| Phase | Question it answers |
|---|---|
| ping | Can `/cmd` start a Lua file that reports back through a file? |
| structure | Do `Store Timecode N.1` and `Assign Sequence … At Timecode N.1.1` work by `/cmd`? |
| luaevents | Can Lua create the three cue events? What does the exported XML look like? |
| importxml | Does an XML file edited outside MA3 import with the right times? |
| play | Do the cues fire at 1.0 / 3.03 / 5.51 s? |
| record | Fallback: does `Record Timecode` capture `Go+` sent by `/cmd`? |
| cmdevents | Can the command line alone create events (no Lua)? |

## A2. Sound track (about 1 minute)

Turn up Sound Out in MA3, then:

```powershell
uv run python probes/ma3_timecode/probe.py sound
```

Note: did you hear three beeps, and did each one come exactly at a colour change?

## A3. Drift (3 minutes, you can walk away)

```powershell
uv run python probes/ma3_timecode/probe.py drift
```

## B. Build one by hand and export it (about 10 minutes)

This gives a reference made by MA3 itself, to compare with what the script made.

1. In the grandMA3 command line. The two `Delete` lines remove the old objects from the
   copy `MLI_Probe`, so check the show name first:
   - `Delete Timecode 1 /NoConfirmation`
   - `Delete Sequence 1 /NoConfirmation`
   - `ClearAll`
   - `Fixture 1 Thru 4 At 100` then `Store Sequence 1 Cue 1 /NoConfirmation`
   - `Fixture 1 Thru 4 At 50` then `Store Sequence 1 Cue 2 /NoConfirmation`
   - `Fixture 1 Thru 4 At 10` then `Store Sequence 1 Cue 3 /NoConfirmation`
   - `ClearAll`
   - `Store Timecode 1 /NoConfirmation`
2. Open a Timecode Viewer window showing Timecode 1 and switch on **Setup**.
3. Tap and hold **New Track Group**, then unfold it. It already contains one track.
4. Edit the **Target** cell of that track and choose Sequence 1.
5. Select the track and set **Selection Target** to **Events**.
6. Move the cursor to 1 s and tap **Add Event At Time Cursor**. Repeat at 3 s and 5 s.
7. Switch to text view. If the cue destination is empty, set cue 1, 2, 3. Note which token
   new events get by default (Go+ or Goto).
8. Press play once. Do the three cues fire?
9. Export, in the grandMA3 command line:
   - `Export Sequence 1 "manual_seq1"`
   - `Export Timecode 1 "manual_tc1"`

Steps 2-6 follow the manual page "Create a Timecode Show".

Then copy the two files (PowerShell). If one is missing, MA3 exported to another drive or folder.

```powershell
Copy-Item "C:\ProgramData\MALightingTechnology\gma3_library\datapools\sequences\manual_seq1.xml" "D:\Claude Code\MLI-osc-bridge\inputs\ma3_probe\"
```

```powershell
Copy-Item "C:\ProgramData\MALightingTechnology\gma3_library\datapools\timecodes\manual_tc1.xml" "D:\Claude Code\MLI-osc-bridge\inputs\ma3_probe\"
```

## C. Report back

Tell me "done" plus:

- anything the script printed as an error, or where it stopped
- A2: beeps heard, and in time with the colours?
- B7: default token, B8: did the cues fire?
- any pop-up that onPC opened during the probe (it would block later commands)

I read the result files myself.

## Optional: run again or clean up

A second `auto` run needs this first. It deletes only objects whose name starts with
`MLI_PROBE`:

```powershell
uv run python probes/ma3_timecode/probe.py cleanup
```

It leaves Sound 901 and the `mli_probe_*` files in `gma3_library` in place.
