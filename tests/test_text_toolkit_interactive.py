"""Interactive guided workflow tests for all six new Text Toolkit commands."""

from __future__ import annotations

import io
from pathlib import Path

from ustaad.exit_codes import ExitCode
from ustaad.presentation.interactive import run_interactive
from ustaad.utilities.text import (
    convert_encoding_bytes,
    dedupe_text_bytes,
    replace_text_bytes,
)


class _TTY(io.StringIO):
    def isatty(self) -> bool:
        return True


def test_interactive_read_only_workflows_stats_search_diff(tmp_path: Path) -> None:
    left = tmp_path / "left.txt"
    right = tmp_path / "right.txt"
    left.write_bytes(b"Alpha line\nError match\n")
    right.write_bytes(b"Alpha line\nError changed\n")

    # 1. Text Statistics (index 6 in Text Toolkit):
    # root enter -> Text Toolkit -> end (Back=7), up (Stats=6), enter ->
    # line "left.txt" -> result (Back to Main Menu: down, down, enter) -> q
    keys_stats = iter(("enter", "end", "up", "enter", "down", "down", "enter", "q"))
    lines_stats = iter(("left.txt",))
    out_stats = _TTY()
    assert (
        run_interactive(
            input_stream=_TTY(),
            output_stream=out_stats,
            key_reader=lambda: next(keys_stats),
            line_reader=lambda _: next(lines_stats),
            cwd=tmp_path,
        )
        == ExitCode.SUCCESS
    )
    assert "USTAAD / TEXT STATS" in out_stats.getvalue()
    assert "Total lines" in out_stats.getvalue()

    # 2. Text Search (index 5 in Text Toolkit):
    # root enter -> Text Toolkit -> down*5, enter -> input "left.txt", query ->
    # options: toggle Ignore case (0: space), down*2 (2: Search), enter ->
    # result -> esc (back to toolkit) -> q
    keys_search = iter(
        (
            "enter",
            "down",
            "down",
            "down",
            "down",
            "down",
            "enter",
            "space",
            "down",
            "down",
            "enter",
            "esc",
            "q",
        )
    )
    lines_search = iter(("left.txt", "error"))
    out_search = _TTY()
    assert (
        run_interactive(
            input_stream=_TTY(),
            output_stream=out_search,
            key_reader=lambda: next(keys_search),
            line_reader=lambda _: next(lines_search),
            cwd=tmp_path,
        )
        == ExitCode.SUCCESS
    )
    assert "Found 1 occurrence(s) across 1 line(s)." in out_search.getvalue()

    # 3. Text Diff (index 1 in Text Toolkit):
    # root enter -> Text Toolkit -> down (1: Diff Files), enter -> left, right ->
    # options: down*4 (4: Compare), enter -> result -> q
    keys_diff = iter(
        ("enter", "down", "enter", "down", "down", "down", "down", "enter", "q")
    )
    lines_diff = iter(("left.txt", "right.txt"))
    out_diff = _TTY()
    assert (
        run_interactive(
            input_stream=_TTY(),
            output_stream=out_diff,
            key_reader=lambda: next(keys_diff),
            line_reader=lambda _: next(lines_diff),
            cwd=tmp_path,
        )
        == ExitCode.SUCCESS
    )
    assert "Files differ." in out_diff.getvalue()
    assert left.read_bytes() == b"Alpha line\nError match\n"
    assert right.read_bytes() == b"Alpha line\nError changed\n"


def test_interactive_write_workflows_dedupe_replace_encoding(tmp_path: Path) -> None:
    src = tmp_path / "src.txt"
    orig = b"Line A\nLine B\nline a\n"
    src.write_bytes(orig)

    # 4. Text Dedupe (index 4 in Text Toolkit):
    # root enter -> Text Toolkit -> down*4, enter -> src.txt, ded_out.txt ->
    # options: Ignore case (0: space), down*2 (2: Continue), enter ->
    # review: Execute (0: enter) -> result -> q
    keys_dedupe = iter(
        (
            "enter",
            "down",
            "down",
            "down",
            "down",
            "enter",
            "space",
            "down",
            "down",
            "enter",
            "enter",
            "q",
        )
    )
    lines_dedupe = iter(("src.txt", "ded_out.txt"))
    out_dedupe = _TTY()
    assert (
        run_interactive(
            input_stream=_TTY(),
            output_stream=out_dedupe,
            key_reader=lambda: next(keys_dedupe),
            line_reader=lambda _: next(lines_dedupe),
            cwd=tmp_path,
        )
        == ExitCode.SUCCESS
    )
    expected_ded, *_ = dedupe_text_bytes(orig, ignore_case=True)
    assert (tmp_path / "ded_out.txt").read_bytes() == expected_ded

    # 5. Text Replace (index 2 in Text Toolkit):
    # Cancel first at Review (no file created), then run again and Execute!
    keys_replace = iter(
        (
            "enter",
            "down",
            "down",
            "enter",
            "down",
            "down",
            "enter",  # Continue on options
            "down",
            "down",
            "enter",  # Cancel on review -> back to toolkit
            "enter",  # Re-open Replace (cursor still at 2)
            "down",
            "down",
            "enter",  # Continue on options
            "enter",  # Execute replacement
            "q",
        )
    )
    lines_replace = iter(
        (
            "src.txt",
            "rep_cancel.txt",
            "Line",
            "Row",
            "src.txt",
            "rep_out.txt",
            "Line",
            "Row",
        )
    )
    out_replace = _TTY()
    assert (
        run_interactive(
            input_stream=_TTY(),
            output_stream=out_replace,
            key_reader=lambda: next(keys_replace),
            line_reader=lambda _: next(lines_replace),
            cwd=tmp_path,
        )
        == ExitCode.SUCCESS
    )
    assert not (tmp_path / "rep_cancel.txt").exists()
    expected_rep, *_ = replace_text_bytes(orig, "Line", "Row")
    assert (tmp_path / "rep_out.txt").read_bytes() == expected_rep

    # 6. Text Encoding (index 3 in Text Toolkit): inspect then convert utf-16-le.
    keys_enc = iter(
        (
            "enter",
            "down",
            "down",
            "down",
            "enter",  # Open Encoding
            "enter",  # Mode 0: Inspect file encoding
            "down",
            "enter",  # Result -> Back to Text Toolkit
            "enter",  # Re-open Encoding
            "down",
            "enter",  # Mode 1: Convert file encoding
            # Options: src=0 (utf-8), move to dst utf-16-le (idx 7 = 5 + 2)
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "space",  # Select utf-16-le target
            "end",
            "up",
            "enter",  # Continue (dry=10, cont=11, back=12)
            "enter",  # Execute conversion
            "q",
        )
    )
    lines_enc = iter(("src.txt", "src.txt", "u16_out.txt"))
    out_enc = _TTY()
    assert (
        run_interactive(
            input_stream=_TTY(),
            output_stream=out_enc,
            key_reader=lambda: next(keys_enc),
            line_reader=lambda _: next(lines_enc),
            cwd=tmp_path,
        )
        == ExitCode.SUCCESS
    )
    expected_enc, *_ = convert_encoding_bytes(orig, "utf-8", "utf-16-le")
    assert (tmp_path / "u16_out.txt").read_bytes() == expected_enc
    assert "ASCII-only bytes" in out_enc.getvalue()
    assert src.read_bytes() == orig


def test_interactive_prompt_fields_typing_validation_and_interrupt(
    tmp_path: Path,
) -> None:
    src = tmp_path / "ok.txt"
    src.write_bytes(b"hello\n")

    # Exercise _InteractiveHost.prompt_fields char events, validation, Ctrl+C.
    keys = iter(("enter", "down", "down", "down", "down", "down", "enter"))
    events = iter(
        [
            *[("char", c) for c in "ok.txt"],
            ("enter", ""),
            ("enter", ""),  # empty query triggers validation error
            ("char", "h"),
            ("nav", ""),
            ("char", "x"),
            ("backspace", ""),
            ("interrupt", ""),
        ]
    )
    out = _TTY()
    code = run_interactive(
        input_stream=_TTY(),
        output_stream=out,
        key_reader=lambda: next(keys),
        input_event_reader=lambda: next(events),
        cwd=tmp_path,
    )
    assert code == ExitCode.USER_INTERRUPTED
    assert "Search query cannot be empty." in out.getvalue()


def test_interactive_navigation_back_options_repeat_and_exits(tmp_path: Path) -> None:
    a = tmp_path / "a.txt"
    b = tmp_path / "b.txt"
    a.write_bytes(b"alpha one\nbeta one\n")
    b.write_bytes(b"alpha  one\nbeta two\n")

    def _run(keys: tuple[str, ...], lines: tuple[str, ...]) -> tuple[ExitCode, str]:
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

    # 1. Stats repeat + Esc input back + exit
    code, _ = _run(("enter", "end", "up", "enter", "enter", "q"), ("a.txt", "\x1b"))
    assert code == ExitCode.SUCCESS

    # 2. Search Back item, Count only, repeat, Esc in options, Q in options
    code, out_s = _run(
        (
            "enter",
            "down",
            "down",
            "down",
            "down",
            "down",
            "enter",
            "down",
            "down",
            "down",
            "enter",  # Back item -> back to fields
            "down",
            "space",  # Count only
            "down",
            "enter",  # Search
            "enter",  # Repeat
            "down",
            "down",
            "enter",  # Search again
            "down",
            "enter",  # Back to toolkit
            "enter",  # Re-open Search
            "esc",  # Esc in options -> back to fields
            "enter",  # Re-open Search
            "q",  # Quit in options
        ),
        (
            "a.txt",
            "\x1b",  # active 1 -> back to active 0
            "a.txt",
            "alpha",
            "a.txt",
            "alpha",
            "a.txt",
            "beta",
            "a.txt",
            "alpha",
            "\x1b",
            "a.txt",
            "alpha",
        ),
    )
    assert code == ExitCode.SUCCESS
    assert "Found 1 occurrence(s) across 1 line(s)." in out_s

    # 3. Diff options toggles (ignore whitespace, 0/5 lines), home/up, Back, repeat, Q
    code, _ = _run(
        (
            "enter",
            "down",
            "enter",
            "space",  # Ignore whitespace
            "down",
            "space",  # 0 lines
            "down",
            "down",
            "space",  # 5 lines
            "home",
            "up",
            "enter",  # Back item
            "noop",
            "end",
            "up",
            "enter",  # Compare
            "enter",  # Repeat
            "q",
        ),
        ("a.txt", "b.txt", "a.txt", "b.txt", "a.txt", "b.txt"),
    )
    assert code == ExitCode.SUCCESS

    # 4. Dedupe review Back, dry-run, repeat, Back item, interrupt in options
    code, _ = _run(
        (
            "enter",
            "down",
            "down",
            "down",
            "down",
            "enter",
            "down",
            "space",  # Dry run
            "down",
            "enter",  # Continue
            "down",
            "enter",  # Review Back
            "down",
            "enter",  # Continue
            "enter",  # Execute dry run
            "enter",  # Repeat
            "down",
            "down",
            "down",
            "enter",  # Options Back -> fields
            "enter",  # Re-open Dedupe
            "interrupt",  # Interrupt in options
        ),
        ("a.txt", "ded_1.txt", "a.txt", "ded_2.txt", "\x1b", "a.txt", "ded_2.txt"),
    )
    assert code == ExitCode.USER_INTERRUPTED
    assert not (tmp_path / "ded_1.txt").exists()

    # 5. Replace back from terms, review Back, dry-run, repeat, interrupt in review
    code, _ = _run(
        (
            "enter",
            "down",
            "down",
            "enter",
            "down",
            "space",  # Dry run
            "down",
            "enter",  # Continue
            "down",
            "enter",  # Review Back
            "down",
            "enter",  # Continue
            "enter",  # Execute dry run
            "enter",  # Repeat
            "down",
            "down",
            "enter",  # Continue
            "interrupt",  # Interrupt in review
        ),
        (
            "a.txt",
            "rep_1.txt",
            "\x1b",
            "a.txt",
            "rep_1.txt",
            "alpha",
            "BETA",
            "a.txt",
            "rep_2.txt",
            "alpha",
            "GAMMA",
        ),
    )
    assert code == ExitCode.USER_INTERRUPTED
    assert not (tmp_path / "rep_1.txt").exists()

    # 6. Encoding inspect repeat + Esc, convert src + dry-run + review Back + repeat
    code, _ = _run(
        (
            "enter",
            "down",
            "down",
            "down",
            "enter",
            "enter",  # Inspect mode
            "enter",  # Inspect repeat
            "down",
            "enter",  # Convert mode
            "space",  # Select src=0
            "end",
            "up",
            "enter",  # Continue
            "down",
            "enter",  # Review Back
            "end",
            "up",
            "up",
            "space",  # Toggle dry run
            "down",
            "enter",  # Continue
            "enter",  # Execute dry run
            "enter",  # Repeat
            "down",
            "down",
            "enter",  # Mode Back -> toolkit
            "q",
        ),
        ("a.txt", "\x1b", "a.txt", "enc_1.txt", "\x1b"),
    )
    assert code == ExitCode.SUCCESS
    assert not (tmp_path / "enc_1.txt").exists()
