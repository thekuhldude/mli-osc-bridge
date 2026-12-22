"""CLI commands that turn a draft into a grandMA3 show and check the light it makes.

    mli-bridge check-rig        Compare the open show's patch with fixtures.txt and rig.json
    mli-bridge draft-to-show    Draft -> commands.jsonl, or into onPC with --send
    mli-bridge check-show       Play the show, measure DMX, compare with the draft
    mli-bridge sound-test       Write the click shows for the audio-against-light test
    mli-bridge measure-offset   Read the offset from a phone video of the click show
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

console = Console()

PROTECTED_SHOWS = {"test5"}
OUT = Path("outputs/ma3_show")
SEND_GAP_S = 0.025

DRAFT = typer.Argument(..., help="draft.json from make_draft.py", exists=True)
RIG = typer.Option(Path("rig.json"), "--rig", help="Which fixtures belong to which cell")
FIXTURES = typer.Option(Path("fixtures.txt"), "--fixtures", help="'List Fixture' output from onPC")
SEQ = typer.Option(101, "--seq", "-s", min=1, help="MA3 sequence number")
TC = typer.Option(101, "--tc", "-t", min=1, help="MA3 timecode number")
BPM = typer.Option(None, "--bpm", min=20, max=400, help="Tempo of the song, sets the effect speeds")
SHOW = typer.Option("", "--show", help="Name of the show that must be open in onPC")


def _client():
    from mli_bridge.cli.main import _make_client    # main imports this module

    return _make_client()


def _fail(text: str) -> typer.Exit:
    console.print(f"[red]{text}[/red]")
    return typer.Exit(1)


def _load(draft: Path, rig_path: Path, fixtures: Path, bpm: float | None, wav: Path | None):
    """Draft, rig and tempo -> DraftShow.  Every problem ends the command with one message."""
    from mli_bridge.draft_adapter import DEFAULT_BPM, DraftError, adapt_draft, load_draft
    from mli_bridge.patch_reader.list_fixture_parser import parse_list_fixture_output
    from mli_bridge.rig import RigError, load_rig

    try:
        data, rig = load_draft(draft), load_rig(rig_path)
        patched = parse_list_fixture_output(fixtures.read_text(encoding="utf-8", errors="replace"))
        warnings = rig.check_against(patched)
        source = "--bpm"
        if bpm is None and data.get("bpm"):
            bpm, source = float(data["bpm"]), "the draft"
        if bpm is None and wav is not None:
            from mli_bridge.audio.analyzer import analyze
            bpm, source = round(float(analyze(wav).tempo_bpm), 1), "beat detection, an estimate"
        if bpm is None:
            bpm, source = DEFAULT_BPM, "default, not measured; give --bpm or --wav"
        show = adapt_draft(data, rig, bpm)
    except (DraftError, RigError, OSError) as exc:
        raise _fail(str(exc)) from exc
    show.warnings = warnings + show.warnings
    console.print(f"Tempo {bpm:g} BPM ({source})")
    return show, rig


def cue_list(show) -> str:
    """One readable line per cue, to compare with the stage."""
    from mli_bridge.intent_schema import COLOR_MAP

    names = {rgb: n for n, rgb in COLOR_MAP.items()} | {(120, 180, 255): "lightblue", (150, 80, 255): "violet"}
    lines = ["| Cue | Time | Lit fixtures (all others dark) |", "|---|---|---|"]
    for plan in show.cues:
        groups: dict[str, list[int]] = {}
        for fid, k in sorted(plan.looks.items()):
            if k.effect != "dark":
                effect = "" if k.effect == "none" else f" {k.effect}"
                name = " + ".join(names.get(c, "/".join(map(str, c))) for c in k.colors or (k.rgb,))
                groups.setdefault(f"{name}{effect} {k.level:g} %", []).append(fid)
        text = "; ".join(f"**{' '.join(map(str, f))}** {look}" for look, f in groups.items())
        lines.append(f"| {plan.number} | {_clock(plan.start_s)} | {text or 'all dark'} |")
    return "\n".join(lines) + "\n"


def _clock(t: float) -> str:
    return f"{int(t // 60)}:{t % 60:04.1f}"


def _read_state(client, timecode_id: int, sequence_id: int, timeout_s: float = 5.0):
    from mli_bridge import timecode

    try:
        return timecode.read_state(client, timecode_id, sequence_id, timeout_s)
    except RuntimeError as exc:
        raise _fail(str(exc)) from exc


def _require_show(client, wanted: str, timecode_id: int, sequence_id: int):
    """The state of onPC, but only if the right show is open."""
    if not wanted:
        raise _fail("Give the name of the open show with --show. Nothing was sent.")
    state = _read_state(client, timecode_id, sequence_id)
    if state is None:
        raise _fail("onPC did not answer. Is it running, with OSC Enable Input and Receive Command on?")
    name = Path(state.showfile).stem
    if name.lower() in PROTECTED_SHOWS:
        raise _fail(f"The open show is '{name}', which is protected. Save it under a new name first. "
                    "Nothing was sent.")
    if name.lower() != Path(wanted).stem.lower():
        raise _fail(f"The open show is '{name}', not '{wanted}'. Nothing was sent.")
    return state


def _write_show(client, state, commands: list[str], intent, timecode_id: int, sequence_id: int) -> None:
    """Replace our own objects, send, and read back what onPC stored."""
    from mli_bridge.intent_to_ma3 import SEQUENCE_PREFIX
    from mli_bridge.timecode import check_events, programmer_hidden

    if state.exists and not state.ours:
        raise _fail(f"Timecode {timecode_id} '{state.name}' was not made by this bridge. "
                    "Use another --tc. Nothing was sent.")
    if state.sequence is not None and not state.sequence.startswith(SEQUENCE_PREFIX):
        raise _fail(f"Sequence {sequence_id} '{state.sequence}' was not made by draft-to-show. "
                    "Use another --seq. Nothing was sent.")
    first = [f"Off Timecode {timecode_id}", f"Delete Timecode {timecode_id} /NoConfirmation"] if state.exists else []
    if state.sequence is not None:
        first += [f"Off Sequence {sequence_id}", f"Delete Sequence {sequence_id} /NoConfirmation"]
    everything = first + commands
    console.print(f"Sending {len(everything)} commands, about {len(everything) * SEND_GAP_S * 1.2:.0f} s ...")
    with programmer_hidden(client):
        for cmd in everything:
            client.send_command(cmd)
            time.sleep(SEND_GAP_S)

    stored = _read_state(client, timecode_id, sequence_id, timeout_s=30.0)
    if stored is None:
        raise _fail("Sent, but onPC did not answer the check.")
    problems = check_events(stored, [(c.cue_number, c.start_s) for c in intent.cues])
    wanted = {float(c.cue_number) for c in intent.cues}
    if set(stored.cues) != wanted:
        problems.append(f"cues missing: {sorted(wanted - set(stored.cues))}, "
                        f"unexpected: {sorted(set(stored.cues) - wanted)}")
    if problems:
        raise _fail("The show in onPC is not complete:\n  " + "\n  ".join(problems[:10]))
    console.print(f"[green]OK: Checked in onPC: {len(wanted)} cues and events in "
                      f"Seq {sequence_id} / Timecode {timecode_id}.[/green]")


def _check_values(client, adapted, sequence_id: int) -> None:
    """Compare every value onPC stored with the draft."""
    from mli_bridge.cue_check import compare_cues, read_cues

    try:
        stored = read_cues(client, sequence_id)
    except RuntimeError as exc:
        raise _fail(str(exc)) from exc
    if stored is None:
        raise _fail("onPC did not answer the check of the cue contents.")
    problems = compare_cues(adapted, stored)
    if problems:
        more = f"\n  and {len(problems) - 12} more" if len(problems) > 12 else ""
        raise _fail(f"{len(problems)} stored values differ from the draft:\n  " + "\n  ".join(problems[:12]) + more)
    count = sum(len(c.values) for c in stored.values())
    console.print(f"[green]OK: all {count} values stored in onPC match the draft.[/green]")


def _check_sound_slot(client, timecode_id: int):
    """The sound gets the number of the timecode show; stop if that sound belongs to the user."""
    from mli_bridge.timecode import SOUND_PREFIX, read_sound

    before = read_sound(client, timecode_id, timecode_id)
    if before is None:
        raise _fail("onPC did not answer the check for the sound pool.")
    empty = not before.sound and before.seconds == 0
    if not empty and not (before.sound or "").startswith(SOUND_PREFIX):
        raise _fail(f"Sound {timecode_id} '{before.sound}' was not made by this bridge. Use another --tc, "
                    "or --no-sound.")
    return before


def _add_sound(client, wav: Path, timecode_id: int) -> None:
    """Convert, load and assign the sound; the sound gets the number of the timecode show."""
    from mli_bridge.sound import safe_name, sound_commands, sounds_folder, to_ogg
    from mli_bridge.timecode import SOUND_PREFIX, read_sound

    before = _check_sound_slot(client, timecode_id)
    name = f"{SOUND_PREFIX}{safe_name(wav.stem)}.ogg"
    seconds = to_ogg(wav, sounds_folder() / name)
    commands = sound_commands(name, timecode_id, timecode_id)
    if before.sound is not None:
        commands.insert(0, f"Delete Sound {timecode_id} /NoConfirmation")
    for cmd in commands:
        client.send_command(cmd)
        time.sleep(0.5)                  # the import reads a file of several MB
    after = read_sound(client, timecode_id, timecode_id)
    loaded = bool(after and after.sound == name and abs(after.seconds - seconds) < 0.1)
    if loaded and after.on_track:
        console.print(f"[green]OK: Sound {timecode_id} '{name}' ({after.seconds:.1f} s) is on the timecode show.[/green]")
        return
    raise _fail(
        f"The sound track was not created (file loaded: {loaded}, on track: "
        f"{bool(after and after.on_track)}).\nThe file is ready: {sounds_folder() / name}\n"
        f"By hand: edit Sound {timecode_id} in the Sounds pool, tap Import, choose it; then set it as "
        f"target of a second track in Timecode {timecode_id}.")


def _playback(client, wav: Path | None, pc_audio: bool, seconds: float, timecode_id: int, sequence_id: int,
              device: str | None):
    from mli_bridge.timecode import play_in_ma3, play_with_audio

    if pc_audio:
        return lambda: play_with_audio(client, timecode_id, sequence_id, wav, device=device)
    return lambda: play_in_ma3(client, timecode_id, sequence_id, seconds)


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

def cmd_check_rig(show: str = SHOW, rig: Path = RIG, fixtures: Path = FIXTURES) -> None:
    """Is the open show patched the way fixtures.txt and rig.json say?  Changes nothing."""
    from mli_bridge.light_check import parse_patch, read_rig
    from mli_bridge.patch_reader.list_fixture_parser import parse_list_fixture_output, parse_patch_column
    from mli_bridge.rig import RigError, load_rig

    client, _ = _client()
    _require_show(client, show, 101, 101)
    try:
        ids = load_rig(rig).fixtures
    except (RigError, OSError) as exc:
        raise _fail(str(exc)) from exc
    text = fixtures.read_text(encoding="utf-8", errors="replace")
    wanted = {int(f["id"]): (f["x_m"], f["y_m"], f["z_m"]) for f in parse_list_fixture_output(text)}
    patch = parse_patch_column(text)
    answer = read_rig(client, ids)
    if answer is None:
        raise _fail("onPC did not answer.")
    table = Table("Fixture", "Patch", "Position x / y / z", "Same as fixtures.txt")
    bad = []
    for fid in ids:
        real = answer[1].get(fid)
        same = bool(real) and real["patch"] == patch.get(fid) and all(
            abs(a - b) < 0.01 for a, b in zip(real["pos"], wanted.get(fid, (1e9,) * 3)))
        if real:
            try:
                parse_patch(real["patch"])
            except ValueError:
                same = False
        if not same:
            bad.append(fid)
        table.add_row(str(fid), real["patch"] if real else "missing",
                      " / ".join(f"{v:g}" for v in real["pos"]) if real else "", "yes" if same else "NO")
    console.print(table)
    if bad:
        raise _fail(f"Different: fixtures {bad}. Export 'List Fixture' again into fixtures.txt.")
    console.print(f"[green]OK: {len(ids)} fixtures match.[/green]")


def cmd_draft_to_show(
    draft: Path = DRAFT, rig: Path = RIG, fixtures: Path = FIXTURES,
    bpm: Optional[float] = BPM,
    wav: Optional[Path] = typer.Option(None, "--wav", help="The song: for the tempo and for --sound", exists=True),
    sequence_id: int = SEQ, timecode_id: int = TC,
    dry_run: bool = typer.Option(False, "--dry-run", help="Only write the files (also the default)"),
    send: bool = typer.Option(False, "--send", help="Write the show into onPC"),
    show: str = SHOW,
    sound: Optional[bool] = typer.Option(
        None, "--sound/--no-sound", help="Put --wav into the timecode show as sound track (default with --wav)"),
    out: Optional[Path] = typer.Option(None, "--out", help="Folder for commands.jsonl and cues.md"),
) -> None:
    """Translate a draft into a sequence plus timecode show.

    Always writes commands.jsonl ({t, cmd}; t = song time of the cue, null = setup) and
    cues.md (what each cue should look like).  Without --send nothing goes to onPC.
    """
    from mli_bridge.intent_to_ma3 import translate_draft_show

    if send and dry_run:
        raise _fail("Use either --send or --dry-run.")
    if sound and not (send and wav):
        raise _fail("--sound needs --send and --wav.")
    sound = bool(send and wav) if sound is None else sound
    adapted, _ = _load(draft, rig, fixtures, bpm, wav)
    timed = translate_draft_show(adapted.intent, sequence_id, timecode_id, draft.stem)

    folder = out or OUT / draft.stem
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "commands.jsonl").write_text(
        "".join(json.dumps({"t": t, "cmd": cmd}) + "\n" for t, cmd in timed), encoding="utf-8")
    (folder / "cues.md").write_text(cue_list(adapted), encoding="utf-8")
    console.print(f"{len(adapted.cues)} draft cues, {len(adapted.intent.cues)} MA3 cues, {len(timed)} commands")
    for warning in adapted.warnings:
        console.print(f"[yellow]- {warning}[/yellow]")
    console.print(f"Written: {folder / 'commands.jsonl'} and {folder / 'cues.md'}")
    if not send:
        console.print("Dry run, nothing was sent.")
        return

    client, _ = _client()
    state = _require_show(client, show, timecode_id, sequence_id)
    if sound:
        _check_sound_slot(client, timecode_id)      # before anything is written
    _write_show(client, state, [c for _, c in timed], adapted.intent, timecode_id, sequence_id)
    _check_values(client, adapted, sequence_id)
    play = f"mli-bridge play-show --tc {timecode_id} --seq {sequence_id}"
    if sound:
        _add_sound(client, wav, timecode_id)
        console.print(f"Play it: {play}")
    else:
        console.print(f"[yellow]No sound track.[/yellow] Add one with --wav, or play it from the PC: "
                      f"{play} --pc-audio song.wav")


def cmd_check_show(
    draft: Path = DRAFT, rig: Path = RIG, fixtures: Path = FIXTURES,
    bpm: Optional[float] = BPM,
    wav: Optional[Path] = typer.Option(None, "--wav", help="The song: for the tempo and for --pc-audio", exists=True),
    pc_audio: bool = typer.Option(False, "--pc-audio", help="Fallback: play --wav on the PC instead of in MA3"),
    ma3_sound: bool = typer.Option(False, "--ma3-sound", hidden=True, help="The default since 2026-12-22"),
    sequence_id: int = SEQ, timecode_id: int = TC, show: str = SHOW,
) -> None:
    """Play a show written by draft-to-show, measure the DMX output, compare it with the draft.

    Use the same --bpm as for draft-to-show.
    """
    from mli_bridge.light_check import NO_DMX, compare, read_rig, record, report

    if pc_audio and (wav is None or ma3_sound):
        raise _fail("--pc-audio needs --wav and cannot be combined with --ma3-sound.")
    adapted, rig_data = _load(draft, rig, fixtures, bpm, wav)
    client, settings = _client()
    state = _require_show(client, show, timecode_id, sequence_id)
    if not state.events:
        raise _fail(f"Timecode {timecode_id} has no events. Write the show first with draft-to-show --send.")
    answer = read_rig(client, rig_data.fixtures)
    patch = {f: answer[1][f]["patch"] for f in rig_data.fixtures if answer and f in answer[1]}
    if len(patch) != len(rig_data.fixtures):
        raise _fail("Not all fixtures of rig.json are patched in the open show. Run check-rig.")
    seconds = adapted.intent.cues[-1].start_s + 0.5
    console.print(f"Playing and measuring, {seconds:.0f} s ...")
    try:
        samples = record(client, timecode_id, sequence_id, patch, _playback(
            client, wav, pc_audio, seconds, timecode_id, sequence_id, settings.audio_device))
    except (RuntimeError, ValueError) as exc:
        raise _fail(str(exc)) from exc
    findings = compare(adapted, samples)
    no_dmx = any(f.what == NO_DMX for f in findings)
    folder = OUT / draft.stem
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "light_check.md").write_text(report(findings, samples, draft.stem), encoding="utf-8")
    import numpy as np
    np.savez_compressed(folder / "samples.npz", t=samples.t, cue=samples.cue,
                        fixtures=np.array(list(samples.dmx)), dmx=np.stack(list(samples.dmx.values())))
    failed = [f for f in findings if f.result == "FAIL"]
    eye = sum(f.result == "eye" for f in findings)
    for f in failed[:12]:
        console.print(f"[red]Cue {f.cue:g} {'fixture ' + str(f.fixture) if f.fixture else f.what}: "
                          f"wanted {f.wanted}, measured {f.measured}[/red]")
    console.print(f"{len(findings) - len(failed) - eye} ok, {len(failed)} failed, {eye} to check by eye. "
                      f"Report: {folder / 'light_check.md'}")
    if failed:
        raise typer.Exit(1)
    if no_dmx:
        console.print("[green]Timing: PASS.[/green] [yellow]Light was not measured: onPC grants no DMX universe "
                      "(normal without MA hardware). Compare it by eye with cues.md.[/yellow]")
    else:
        console.print("[green]PASS[/green]")


def cmd_sound_test(show: str = SHOW, rig: Path = RIG, fixtures: Path = FIXTURES) -> None:
    """Write two click shows: 111 for PC audio, 112 with the clicks as MA3 sound track."""
    from mli_bridge.intent_to_ma3 import translate_draft_show
    from mli_bridge.sound import click_draft, click_wav

    OUT.mkdir(parents=True, exist_ok=True)
    wav, draft = OUT / "click.wav", OUT / "click.json"
    click_wav(wav)
    draft.write_text(json.dumps(click_draft(), indent=1), encoding="utf-8")
    adapted, _ = _load(draft, rig, fixtures, 120.0, None)
    client, _ = _client()
    for number in (111, 112):
        state = _require_show(client, show, number, number)
        timed = translate_draft_show(adapted.intent, number, number, "click")
        _write_show(client, state, [c for _, c in timed], adapted.intent, number, number)
    _add_sound(client, wav, 112)


def cmd_measure_offset(video: Path = typer.Argument(..., help="Phone video of a click show", exists=True)) -> None:
    """How far apart are beep and flash in the video?"""
    from mli_bridge.sound import measure_video

    try:
        r = measure_video(video)
    except (ValueError, OSError) as exc:
        raise _fail(str(exc)) from exc
    order = "after" if r["offset_ms"] >= 0 else "before"
    console.print(
        f"Light {abs(r['offset_ms']):.0f} ms {order} the sound (median of {r['pairs']}; "
        f"range {r['min_ms']:.0f} to {r['max_ms']:.0f} ms; one video frame is {r['frame_ms']:.0f} ms).")


def register(app: typer.Typer) -> None:
    app.command("check-rig")(cmd_check_rig)
    app.command("draft-to-show")(cmd_draft_to_show)
    app.command("check-show")(cmd_check_show)
    app.command("sound-test")(cmd_sound_test)
    app.command("measure-offset")(cmd_measure_offset)
