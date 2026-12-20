"""Interactive guided workflow tests for all five Markdown Toolkit commands."""

from __future__ import annotations

import io
import os
import sys
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from ustaad.core import Mode
from ustaad.core.contracts import CommandResult, Grants
from ustaad.core.registry import CommandDescriptor, Registry
from ustaad.exit_codes import ExitCode
from ustaad.presentation.interactive import (
    read_key,
    render_result_viewport,
    run_interactive,
)
from ustaad.presentation.text_workflows import (
    WORKFLOW_DISPATCH,
    WorkflowHost,
    WorkflowReturn,
)
from ustaad.utilities.markdown import MarkdownCleanOptions, clean_markdown_bytes


class _TTY(io.StringIO):
    def isatty(self) -> bool:
        return True


def _run(
    tmp_path: Path,
    keys: tuple[str, ...],
    lines: tuple[str, ...],
) -> tuple[ExitCode, str]:
    k_iter = iter(keys)
    l_iter = iter(lines)
    out = _TTY()
    code = run_interactive(
        input_stream=_TTY(),
        output_stream=out,
        key_reader=lambda: next(k_iter),
        line_reader=lambda _: next(l_iter),
        cwd=tmp_path,
    )
    return code, out.getvalue()


def test_interactive_markdown_toolkit_discovery_and_read_only_workflows(
    tmp_path: Path,
) -> None:
    doc = tmp_path / "guide.md"
    raw = (
        b"# Top Heading\n\n"
        b"### Jumped\n\n"
        b"Paragraph with [ext](https://example.org) and [bad](#nope).\n"
    )
    doc.write_bytes(raw)

    # 1. Root: down -> Markdown Toolkit (index 1), enter
    #    Check Markdown (index 1 in Markdown Toolkit):
    #    toggle strict (space), down (1: Check), enter ->
    #    result screen shows Exit code: 1 (validation failed), repeat -> Esc back
    code, out_chk = _run(
        tmp_path,
        (
            "down",
            "enter",  # Markdown Toolkit
            "down",
            "enter",  # Check Markdown
            "space",  # Strict mode
            "down",
            "enter",  # Check
            "enter",  # Check another file (repeat)
            "q",
        ),
        ("guide.md", "\x1b"),
    )
    assert code == ExitCode.SUCCESS
    assert "USTAAD / MD TOOLKIT" in out_chk or "MARKDOWN TOOLKIT" in out_chk
    assert "VALIDATION_FAILED" in out_chk
    assert "MD004" in out_chk

    # 2. Markdown Links (index 3 in Markdown Toolkit):
    #    select anchor filter (down*3, space), check local (down*2, space),
    #    down (Inspect), enter -> result -> Back to toolkit -> Q
    code, out_lnk = _run(
        tmp_path,
        (
            "down",
            "enter",  # Markdown Toolkit
            "down",
            "down",
            "down",
            "enter",  # Inspect Markdown Links
            "down",
            "down",
            "down",
            "space",  # Anchor filter (index 3)
            "down",
            "down",
            "space",  # Check local (index 5)
            "down",
            "enter",  # Inspect (index 6)
            "page_down",  # Scroll down to view link findings at 25-row height
            "down",
            "enter",  # Back to toolkit
            "q",
        ),
        ("guide.md",),
    )
    assert code == ExitCode.SUCCESS
    assert "missing-anchor" in out_lnk

    # 3. Markdown Statistics (index 4 in Markdown Toolkit):
    #    direct read-only execution -> repeat -> Esc back -> Q
    code, out_st = _run(
        tmp_path,
        ("down", "enter", "end", "up", "enter", "enter", "q"),
        ("guide.md", "\x1b"),
    )
    assert code == ExitCode.SUCCESS
    assert "USTAAD / MD STATS" in out_st
    assert "Prose words" in out_st
    assert doc.read_bytes() == raw


def test_interactive_markdown_clean_and_toc_workflows_navigation_and_interrupt(
    tmp_path: Path,
) -> None:
    src = tmp_path / "dirty.md"
    raw = b"# Head   \r\n\r\n\r\n## Sub\r\nPlain   \r\n"
    src.write_bytes(raw)
    cleaned_out = tmp_path / "cleaned.md"
    toc_out = tmp_path / "toc.md"

    # 1. Clean Markdown (index 0):
    #    Enter twice -> fields (src, cleaned_out)
    #    Toggle trim off (space) -> Continue (end, up, enter) shows validation error,
    #    then enable collapse (home, down, space) + trim + LF + Continue ->
    #    Review: Back (down, enter) -> Options Continue (enter) ->
    #    Review: Execute cleanup (enter) -> Repeat (enter) -> Esc fields -> Esc/Q
    code, out_cln = _run(
        tmp_path,
        (
            "down",
            "enter",  # Markdown Toolkit
            "enter",  # Clean Markdown
            "space",  # Toggle trim off -> nothing active
            "end",
            "up",
            "enter",  # Try Continue -> error banner
            "home",
            "space",  # Trim back on
            "down",
            "space",  # Collapse blanks on
            "down",
            "down",
            "space",  # Select LF
            "down",
            "down",
            "down",
            "enter",  # Continue
            "down",
            "enter",  # Review Back -> re-opens options with fresh defaults
            "down",
            "space",  # Collapse blanks on
            "down",
            "down",
            "space",  # Select LF
            "down",
            "down",
            "down",
            "enter",  # Continue
            "enter",  # Execute cleanup
            "enter",  # Clean another file (repeat)
            "q",
        ),
        ("dirty.md", "cleaned.md", "\x1b"),
    )
    assert code == ExitCode.SUCCESS
    assert "Select at least one cleanup option" in out_cln
    expected_bytes, _ = clean_markdown_bytes(
        raw,
        MarkdownCleanOptions(
            trim_trailing_whitespace=True,
            collapse_blank_lines=True,
            line_ending="lf",
        ),
    )
    assert cleaned_out.read_bytes() == expected_bytes
    assert src.read_bytes() == raw

    # 2. TOC Display then Export (index 2 in Markdown Toolkit):
    #    test level validation errors, Display (repeat), then Export dry-run + Cancel,
    #    then Export actual file
    code, out_toc = _run(
        tmp_path,
        (
            "down",
            "enter",  # Markdown Toolkit
            "down",
            "down",
            "enter",  # Generate Table of Contents
            "enter",  # Output mode: 0 Display TOC
            "enter",  # Repeat -> back to input
            "down",
            "enter",  # Output mode: 1 Export TOC
            "space",  # Dry run on
            "down",
            "enter",  # Continue
            "down",
            "down",
            "enter",  # Review Cancel -> toolkit
            "enter",  # Re-open TOC
            "down",
            "enter",  # Output mode: 1 Export TOC
            "down",
            "enter",  # Dry run off -> Continue
            "enter",  # Execute TOC export
            "q",
        ),
        (
            "dirty.md",
            "bad",  # invalid min int
            "0",  # out-of-range min
            "3",  # valid min
            "x",  # invalid max int
            "9",  # out-of-range max
            "2",  # max < min
            "6",  # valid max
            "dirty.md",
            "1",
            "6",
            "toc.md",
            "dirty.md",
            "1",
            "6",
            "toc.md",
        ),
    )
    assert code == ExitCode.SUCCESS
    assert "Minimum level must be an integer" in out_toc
    assert toc_out.is_file()
    assert "- [Head](#head)" in toc_out.read_text(encoding="utf-8")

    # 3. Interrupt handling in Markdown workflow options
    code_int, _ = _run(
        tmp_path,
        ("down", "enter", "down", "enter", "interrupt"),
        ("dirty.md",),
    )
    assert code_int == ExitCode.USER_INTERRUPTED


def test_interactive_markdown_back_esc_and_validation_paths(tmp_path: Path) -> None:
    doc = tmp_path / "note.md"
    doc.write_bytes(b"# H1\n## H2\n[l](https://example.org)\n")
    existing = tmp_path / "taken.md"
    existing.write_bytes(b"keep")

    # 1. Clean: Esc back from options -> Esc from input -> Check Back -> Links Back -> Q
    code, _ = _run(
        tmp_path,
        (
            "down",
            "enter",  # Markdown Toolkit
            "enter",  # Clean
            "esc",  # Options -> back to fields
            "down",
            "enter",  # Check
            "down",
            "down",
            "enter",  # Check Options: 2 Back -> fields
            "down",
            "down",
            "down",
            "enter",  # Links
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "enter",  # Links Options: 7 Back -> fields
            "q",
        ),
        (
            "note.md",
            "ignored_out.md",
            "\x1b",  # Clean fields -> Esc back to toolkit
            "note.md",
            "\x1b",  # Check fields -> Esc back to toolkit
            "note.md",
            "\x1b",  # Links fields -> Esc back to toolkit
        ),
    )
    assert code == ExitCode.SUCCESS

    # 2. TOC Back navigation: mode Back -> levels Esc -> input Esc -> Stats Esc -> Q
    code_toc, _ = _run(
        tmp_path,
        (
            "down",
            "enter",  # Markdown Toolkit
            "down",
            "down",
            "enter",  # TOC
            "down",
            "down",
            "enter",  # Mode: 2 Back -> levels
            "down",
            "down",
            "enter",  # Stats (cursor moved from 2 to 4)
            "q",
        ),
        ("note.md", "1", "6", "\x1b", "\x1b", "\x1b"),
    )
    assert code_toc == ExitCode.SUCCESS

    # 3. TOC export existing output validation + dry-run Back + review Back + interrupt

    code2, out2 = _run(
        tmp_path,
        (
            "down",
            "enter",  # Markdown Toolkit
            "down",
            "down",
            "enter",  # TOC
            "down",
            "enter",  # Export TOC
            "down",
            "down",
            "enter",  # Dry-run options Back -> output field
            "down",
            "enter",  # Continue
            "down",
            "enter",  # Review Back -> Dry-run options
            "interrupt",
        ),
        ("note.md", "1", "6", "taken.md", "new_toc.md", "new_toc2.md"),
    )
    assert code2 == ExitCode.USER_INTERRUPTED
    assert "Output file already exists" in out2


class _FrameTTY(io.StringIO):
    def __init__(self) -> None:
        super().__init__()
        self.frames: list[str] = []

    def isatty(self) -> bool:
        return True

    def write(self, s: str) -> int:
        self.frames.append(s)
        return super().write(s)


def _run_frames(
    tmp_path: Path,
    keys: tuple[str, ...],
    lines: tuple[str, ...],
) -> tuple[ExitCode, list[str]]:
    k_iter = iter(keys)
    l_iter = iter(lines)
    out = _FrameTTY()
    code = run_interactive(
        input_stream=_TTY(),
        output_stream=out,
        key_reader=lambda: next(k_iter),
        line_reader=lambda _: next(l_iter),
        cwd=tmp_path,
    )
    return code, out.frames


def test_markdown_and_text_result_navigation_labels_and_destinations(
    tmp_path: Path,
) -> None:
    src = tmp_path / "doc.md"
    src.write_bytes(b"# Title\n\n### Skipped\n\nText   \n[l](https://example.org)\n")

    # 1. Visit all 5 Markdown workflows, verify repeat & cross-toolkit switch to Text.
    keys = (
        # Enter Markdown Toolkit (index 1)
        "down",
        "enter",
        # Clean Markdown (0) -> Continue -> Execute -> Back to MD Toolkit
        "enter",
        "end",
        "up",
        "enter",
        "enter",
        "down",
        "enter",  # Back to Markdown Toolkit
        # Check Markdown (1) -> Strict -> Check (exit 1) -> Back to MD Toolkit
        "down",
        "enter",
        "space",
        "down",
        "enter",
        "down",
        "enter",  # Back to Markdown Toolkit
        # Generate TOC (2) -> Display (0) -> Back to MD Toolkit
        "down",
        "enter",
        "enter",
        "down",
        "enter",  # Back to Markdown Toolkit
        # Inspect Links (3) -> Inspect -> Esc back to MD Toolkit
        "down",
        "enter",
        "end",
        "up",
        "enter",
        "esc",  # Esc -> Back to Markdown Toolkit
        # Markdown Statistics (4) -> Execute -> Repeat -> Execute -> Back to Main Menu
        "down",
        "enter",
        "enter",  # Repeat
        "down",
        "down",
        "enter",  # Back to Main Menu
        # Switch to Text Toolkit (up -> Text), run Text Stats (6), Back to Text Toolkit
        "up",
        "enter",
        "end",
        "up",
        "enter",
        "down",
        "enter",  # Back to Text Toolkit
        "q",
    )
    lines = (
        "doc.md",
        "cleaned_nav.md",  # md clean
        "doc.md",  # md check
        "doc.md",
        "1",
        "6",  # md toc
        "doc.md",  # md links
        "doc.md",
        "doc.md",  # md stats x2
        "doc.md",  # text stats
    )
    code, frames = _run_frames(tmp_path, keys, lines)
    assert code == ExitCode.SUCCESS

    md_result_headers = (
        "USTAAD / MD CLEAN",
        "USTAAD / MD CHECK",
        "USTAAD / MD TOC",
        "USTAAD / MD LINKS",
        "USTAAD / MD STATS",
    )
    for frame in frames:
        if any(h in frame and "Exit code:" in frame for h in md_result_headers):
            assert "Back to Markdown Toolkit" in frame
            assert "Back to Text Toolkit" not in frame

    # Verify actual transition destinations after Back to Markdown Toolkit / Esc
    for i, frame in enumerate(frames[:-1]):
        if (
            "USTAAD / MD CHECK" in frame
            and "VALIDATION_FAILED" in frame
            and "> Back to Markdown Toolkit" in frame
        ):
            assert "USTAAD / MARKDOWN TOOLKIT" in frames[i + 1]
        if (
            "USTAAD / MD LINKS" in frame
            and "Exit code:" in frame
            and "Back to Markdown Toolkit" in frame
            and "USTAAD / MARKDOWN TOOLKIT" in frames[i + 1]
        ):
            break
    else:
        raise AssertionError(
            "Expected md.links result transition back to Markdown Toolkit"
        )

    # Verify repeat navigation re-entered MD STATS
    md_stats_results = [
        f for f in frames if "USTAAD / MD STATS" in f and "Exit code:" in f
    ]
    assert len(md_stats_results) >= 2

    # Verify Text Toolkit kept "Back to Text Toolkit" and returned to Text Toolkit
    text_stats_results = [
        i
        for i, f in enumerate(frames)
        if "USTAAD / TEXT STATS" in f and "> Back to Text Toolkit" in f
    ]
    assert text_stats_results
    assert "USTAAD / TEXT TOOLKIT" in frames[text_stats_results[-1] + 1]
    assert "Back to Markdown Toolkit" not in frames[text_stats_results[-1]]

    # 2. Failure & Dry-run states inside Markdown Toolkit also keep MD return label
    race_out = tmp_path / "race_out.md"
    l_calls = 0

    def _race_lines(_label: str) -> str:
        nonlocal l_calls
        l_calls += 1
        return "doc.md" if l_calls == 1 else "race_out.md"

    # Exercise dry-run TOC export, then trigger output collision before execution
    toc_dry_keys = (
        "down",
        "enter",  # Markdown Toolkit
        "down",
        "down",
        "enter",  # TOC
        "down",
        "enter",  # Export
        "space",  # Dry run
        "down",
        "enter",  # Continue
        "enter",  # Execute dry-run
        "down",
        "enter",  # Back to Markdown Toolkit
        "q",
    )
    code_dry, dry_frames = _run_frames(
        tmp_path, toc_dry_keys, ("doc.md", "1", "6", "toc_dry.md")
    )
    assert code_dry == ExitCode.SUCCESS
    dry_res_idx = [
        i
        for i, f in enumerate(dry_frames)
        if "USTAAD / MD TOC" in f
        and "[DRY RUN]" in f
        and "> Back to Markdown Toolkit" in f
    ]
    assert dry_res_idx
    assert "USTAAD / MARKDOWN TOOLKIT" in dry_frames[dry_res_idx[-1] + 1]

    # Race conflict during Clean -> failure result screen shows Back to Markdown Toolkit
    k_seq = [
        "down",
        "enter",  # Markdown Toolkit
        "enter",  # Clean Markdown
        "end",
        "up",
        "enter",  # Continue to Review
        "enter",  # Execute (we create race_out.md right when this key is read!)
        "down",
        "enter",  # Select Back to Markdown Toolkit
        "q",
    ]
    race_key_iter = iter(k_seq)

    def _r_key() -> str:
        nxt = next(race_key_iter)
        if (
            nxt == "enter"
            and l_calls >= 2
            and not race_out.exists()
            and len(race_frames_sink) > 0
            and "REVIEW OPERATION" in race_frames_sink[-1]
        ):
            race_out.write_bytes(b"conflict")
        return nxt

    class _RaceTTY(_FrameTTY):
        pass

    race_out_tty = _RaceTTY()
    race_frames_sink = race_out_tty.frames
    code_err = run_interactive(
        input_stream=_TTY(),
        output_stream=race_out_tty,
        key_reader=_r_key,
        line_reader=_race_lines,
        cwd=tmp_path,
    )
    assert code_err == ExitCode.SUCCESS
    err_idx = [
        i
        for i, f in enumerate(race_frames_sink)
        if "Status: refused" in f and "> Back to Markdown Toolkit" in f
    ]
    assert err_idx
    assert "USTAAD / MARKDOWN TOOLKIT" in race_frames_sink[err_idx[-1] + 1]


def test_interactive_host_future_toolkit_extensibility(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    desc = CommandDescriptor(
        group="log",
        name="tail",
        description="Inspect log lines.",
        validate=lambda d: d,
        handler=lambda _d, ctx: CommandResult(ctx.command_id, message="Inspected."),
    )
    reg = Registry((desc,))

    def _fake_workflow(host: WorkflowHost) -> WorkflowReturn:
        res = host.execute("log.tail", "payload", Mode.INSPECT, Grants())
        nav, ec = host.show_result(res, "Inspect another log file")
        return ("toolkit" if nav == "repeat" else nav), ec

    monkeypatch.setitem(WORKFLOW_DISPATCH, "command:log.tail", _fake_workflow)
    keys = iter(("enter", "enter", "down", "enter", "q"))
    out = _FrameTTY()
    code = run_interactive(
        input_stream=_TTY(),
        output_stream=out,
        key_reader=lambda: next(keys),
        registry=reg,
        cwd=tmp_path,
    )
    assert code == ExitCode.SUCCESS
    res_idx = [
        i
        for i, f in enumerate(out.frames)
        if "USTAAD / LOG TAIL" in f and "> Back to Log Toolkit" in f
    ]
    assert res_idx
    assert "USTAAD / LOG TOOLKIT" in out.frames[res_idx[-1] + 1]


def _run_frames_sized(
    tmp_path: Path,
    keys: tuple[str, ...],
    lines: tuple[str, ...],
    terminal_size: tuple[int, int] | Callable[[], tuple[int, int]],
) -> tuple[ExitCode, list[str]]:
    k_iter = iter(keys)
    l_iter = iter(lines)
    out = _FrameTTY()
    code = run_interactive(
        input_stream=_TTY(),
        output_stream=out,
        key_reader=lambda: next(k_iter),
        line_reader=lambda _: next(l_iter),
        cwd=tmp_path,
        terminal_size=terminal_size,
    )
    return code, out.frames


def test_result_viewport_overflow_scrolling_resize_and_small_terminals(
    tmp_path: Path,
) -> None:
    doc = tmp_path / "long.md"
    doc.write_bytes(
        b"---\ntitle: Long Doc\n---\n"
        b"# Top\n\n## Next\n\nWord here.\n\n"
        b"```python\nx = 1\n```\n"
    )

    # 1. Short result that fits at height=40 -> NO scroll indicator or PgUp/PgDn hint
    short_res = CommandResult(
        "md.check", message="Clean.", summary_items=(("Errors", "0"),)
    )
    short_actions = (
        ("Check another file", "repeat"),
        ("Back to Markdown Toolkit", "toolkit"),
        ("Back to Main Menu", "root"),
    )
    short_txt = render_result_viewport(
        short_res, short_actions, width=80, height=40
    ).plain
    assert "Exit code: 0" in short_txt
    assert "PgUp/PgDn Scroll" not in short_txt
    assert "More below" not in short_txt
    assert "Up/Down Navigate | Enter Select | Esc Back | Q Quit" in short_txt

    # 2. Long Markdown Statistics at height=14: sticky controls & Page Up/Down
    md_keys = (
        "down",
        "enter",  # Markdown Toolkit
        "end",
        "up",
        "enter",  # Markdown Statistics
        "page_up",  # Clamp at top (0)
        # Scroll down to reach & clamp at bottom; keep cursor on repeat (0)
        "page_down",
        "page_down",
        "page_down",
        "page_down",
        "page_down",
        "page_down",
        "down",  # Move menu cursor to Back to Markdown Toolkit while staying at bottom
        "page_up",
        "page_up",
        "page_up",
        "page_up",
        "page_up",  # Scroll back to top (menu cursor preserved at 1!)
        "enter",  # Activate focused Back to Markdown Toolkit
        "q",
    )
    code, frames = _run_frames_sized(tmp_path, md_keys, ("long.md",), (80, 14))
    assert code == ExitCode.SUCCESS

    stats_frames = [
        f
        for f in frames
        if "Analyze another file" in f and "Back to Markdown Toolkit" in f
    ]
    assert len(stats_frames) >= 10
    for f in stats_frames:
        lines_rendered = f.rstrip("\n").splitlines()
        assert len(lines_rendered) <= 13
        assert "Exit code: 0" in f
        assert "Analyze another file" in f
        assert "Back to Markdown Toolkit" in f
        assert "Back to Main Menu" in f
        assert "PgUp/PgDn Scroll" in f

    # Top had USTAAD / MD STATS; Page Down revealed Line endings / CODE LANGUAGES
    assert "USTAAD / MD STATS" in stats_frames[0]
    assert any("Line endings" in f or "CODE LANGUAGES" in f for f in stats_frames)
    assert "Lines 1-" in stats_frames[0]
    assert any("Bottom: PgUp" in f for f in stats_frames)
    # Cursor stayed on Back to Markdown Toolkit and returned to MD Toolkit
    assert "> Back to Markdown Toolkit" in stats_frames[-1]
    idx_last = frames.index(stats_frames[-1])
    assert "USTAAD / MARKDOWN TOOLKIT" in frames[idx_last + 1]

    # 3. Dynamic resize callback during active result screen (small -> large -> narrow)
    dyn_keys = (
        "down",
        "enter",
        "end",
        "up",
        "enter",
        "page_down",
        "noop",  # trigger redraw after grow to (80, 50)
        "noop",  # trigger redraw after shrink to (44, 10)
        "q",
    )
    key_step = 0
    dyn_iter = iter(dyn_keys)
    dyn_lines = iter(("long.md",))
    dyn_out = _FrameTTY()

    def _dyn_key() -> str:
        nonlocal key_step
        key_step += 1
        return next(dyn_iter)

    def _dynamic_sz() -> tuple[int, int]:
        if key_step < 6:
            return (80, 14)
        if key_step == 6:
            return (80, 80)
        return (44, 10)

    res_code = run_interactive(
        input_stream=_TTY(),
        output_stream=dyn_out,
        key_reader=_dyn_key,
        line_reader=lambda _: next(dyn_lines),
        cwd=tmp_path,
        terminal_size=_dynamic_sz,
    )
    dyn_frames = dyn_out.frames
    assert res_code == ExitCode.SUCCESS
    assert any(
        "Up/Down Navigate | Enter Select" in f and "Analyze another file" in f
        for f in dyn_frames
    )
    compact_frames = [
        f
        for f in dyn_frames
        if "Analyze another file" in f and ("\nL1-" in f or f.startswith("L1-"))
    ]
    assert compact_frames
    for cf in compact_frames:
        assert len(cf.rstrip("\n").splitlines()) <= 9
        assert all(len(row) <= 44 for row in cf.rstrip("\n").splitlines())

    # 4. Extremely small terminal dimensions never crash and honor height bound
    long_res = CommandResult(
        "md.stats",
        message="Markdown statistics collected.",
        summary_items=tuple((f"Metric {i}", str(i)) for i in range(1, 25)),
    )
    for w, h in ((35, 8), (28, 6), (24, 4), (20, 3), (16, 2)):
        rendered = render_result_viewport(
            long_res, short_actions, cursor=1, width=w, height=h
        ).plain
        rows = rendered.splitlines()
        assert len(rows) <= h
        assert "Back to " in rendered

    # Long Text Toolkit result + Normalize wizard overflow under height=14
    txt = tmp_path / "many.txt"
    txt.write_text(
        "\n".join(f"match line {i}" for i in range(30)) + "\n", encoding="utf-8"
    )
    txt_keys = (
        "enter",  # Text Toolkit
        "down",
        "down",
        "down",
        "down",
        "down",
        "enter",  # Search Text (5)
        "down",
        "down",
        "enter",  # Search
        "page_down",  # Scroll search matches
        "down",
        "enter",  # Back to Text Toolkit
        "home",
        "enter",  # Normalize Text (0)
        "end",
        "up",
        "enter",  # Continue
        "enter",  # Execute
        "page_down",  # Scroll normalize wizard result
        "down",
        "enter",  # Back to Text Toolkit
        "q",
    )
    t_code, t_frames = _run_frames_sized(
        tmp_path,
        txt_keys,
        ("many.txt", "match", "many.txt", "many_norm.txt"),
        (80, 14),
    )
    assert t_code == ExitCode.SUCCESS
    assert any(
        "USTAAD / TEXT SEARCH" in f
        and "Back to Text Toolkit" in f
        and len(f.rstrip("\n").splitlines()) <= 13
        for f in t_frames
    )
    assert any(
        "USTAAD / TEXT NORMALIZE" in f
        and "Back to Text Toolkit" in f
        and len(f.rstrip("\n").splitlines()) <= 13
        for f in t_frames
    )


def test_read_key_page_up_page_down_windows_and_posix() -> None:
    nt_keys = iter(("\xe0", "I", "\xe0", "Q"))
    with (
        patch("ustaad.presentation.interactive.os.name", "nt"),
        patch.dict(
            sys.modules,
            {"msvcrt": SimpleNamespace(getwch=lambda: next(nt_keys))},
        ),
    ):
        assert read_key() == "page_up"
        assert read_key() == "page_down"

    posix_chars = iter(("\x1b", "[", "5", "~", "\x1b", "[", "6", "~"))

    def _setraw(_fd: int) -> None:
        return None

    def _tcgetattr(_fd: int) -> list[object]:
        return []

    def _tcsetattr(_fd: int, _w: int, _old: object) -> None:
        return None

    fake_tty = SimpleNamespace(setraw=_setraw)
    fake_termios = SimpleNamespace(
        TCSADRAIN=0,
        tcgetattr=_tcgetattr,
        tcsetattr=_tcsetattr,
    )
    with (
        patch("ustaad.presentation.interactive.os.name", "posix"),
        patch.dict(
            sys.modules,
            {"tty": fake_tty, "termios": fake_termios},
        ),
        patch("ustaad.presentation.interactive.sys.stdin") as mock_stdin,
        patch(
            "ustaad.presentation.interactive.select.select",
            return_value=([0], [], []),
        ),
    ):
        mock_stdin.fileno.return_value = 0
        mock_stdin.read.side_effect = lambda _n=1: next(posix_chars)
        assert read_key() == "page_up"
        assert read_key() == "page_down"
    _ = os.name
