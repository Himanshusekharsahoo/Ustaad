"""Interactive guided workflow and navigation tests for JSON Toolkit."""

from __future__ import annotations

import hashlib
import io
from pathlib import Path

from rich.console import Console
from rich.live import Live

from ustaad.exit_codes import ExitCode
from ustaad.presentation.interactive import (
    render_review_viewport,
    run_interactive,
)


class _TTY(io.StringIO):
    def isatty(self) -> bool:
        return True


class _FrameTTY(io.StringIO):
    def __init__(self) -> None:
        super().__init__()
        self.frames: list[str] = []

    def isatty(self) -> bool:
        return True

    def write(self, s: str) -> int:
        if s.strip():
            self.frames.append(s)
        return super().write(s)


def _run(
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


def test_interactive_json_toolkit_discovery_and_format_minify_workflows(
    tmp_path: Path,
) -> None:
    src = tmp_path / "src data.json"
    src.write_bytes(b'{"b": 2, "a": 1, "big": 9007199254740993}')
    src_sha = hashlib.sha256(src.read_bytes()).hexdigest()
    fmt_out = tmp_path / "formatted.json"
    min_out = tmp_path / "minified.json"

    # 1. Format JSON: Root down*2 -> JSON Toolkit, item 0 (Format JSON)
    #    Enter path quotes, toggle 4-space indent (down -> space),
    #    Continue (down*5 -> enter), Execute (enter), Back to toolkit (down -> enter), q
    code, fmt_frames = _run(
        tmp_path,
        (
            "down",
            "down",
            "enter",  # JSON Toolkit
            "enter",  # Format JSON
            "down",
            "space",  # 4 spaces
            "down",
            "down",
            "down",
            "down",
            "down",
            "enter",  # Continue
            "enter",  # Execute formatting
            "down",
            "enter",  # Back to JSON Toolkit
            "q",
        ),
        (f'"{src.name}"', fmt_out.name),
    )
    assert code == ExitCode.SUCCESS
    assert fmt_out.read_text(encoding="utf-8") == (
        '{\n    "b": 2,\n    "a": 1,\n    "big": 9007199254740993\n}\n'
    )
    assert hashlib.sha256(src.read_bytes()).hexdigest() == src_sha
    res_idx = [
        i
        for i, f in enumerate(fmt_frames)
        if "JSON formatted successfully." in f and "> Back to JSON Toolkit" in f
    ]
    assert res_idx
    assert "USTAAD / JSON TOOLKIT" in fmt_frames[res_idx[-1] + 1]

    # 2. Minify JSON: Root down*2 -> JSON Toolkit, down*2 -> Minify JSON,
    #    default options -> Continue (down*3 -> enter), Execute (enter), Main Menu, q
    code_min, min_frames = _run(
        tmp_path,
        (
            "down",
            "down",
            "enter",  # JSON Toolkit
            "down",
            "down",
            "enter",  # Minify JSON
            "down",
            "down",
            "down",
            "enter",  # Continue
            "enter",  # Execute minification
            "down",
            "down",
            "enter",  # Back to Main Menu
            "q",
        ),
        (fmt_out.name, min_out.name),
    )
    assert code_min == ExitCode.SUCCESS
    assert min_out.read_bytes() == b'{"b":2,"a":1,"big":9007199254740993}'
    min_idx = [
        i
        for i, f in enumerate(min_frames)
        if "minified" in f.lower() and "> Back to Main Menu" in f
    ]
    assert min_idx
    assert "SELECT A TOOLKIT" in min_frames[min_idx[-1] + 1]


def test_interactive_json_validate_diff_query_and_stats_with_overflow(
    tmp_path: Path,
) -> None:
    doc = tmp_path / "app.json"
    other = tmp_path / "other.json"
    dup = tmp_path / "dup.json"
    doc.write_text(
        '{"users": [{"name": "Ada"}], "items": [1, 2], "n": null}', encoding="utf-8"
    )
    other.write_text(
        '{"users": [{"name": "Ada"}], "items": [2, 1], "n": null}', encoding="utf-8"
    )
    dup.write_text('{"x": 1, "x": 2}', encoding="utf-8")

    # 1. Validate JSON (dup -> ExitCode.VALIDATION_FAILURE -> Back to JSON Toolkit)
    c_val, f_val = _run(
        tmp_path,
        (
            "down",
            "down",
            "enter",
            "down",
            "enter",  # Validate JSON
            "down",
            "enter",  # Back to JSON Toolkit
            "q",
        ),
        (dup.name,),
    )
    assert c_val == ExitCode.SUCCESS
    assert any(
        "Duplicate object key" in f
        and "Exit code: 1" in f
        and "> Back to JSON Toolkit" in f
        for f in f_val
    )

    # 2. Diff JSON: toggle Unordered arrays -> Compare (down -> enter), repeat with Esc
    c_diff, f_diff = _run(
        tmp_path,
        (
            "down",
            "down",
            "enter",
            "down",
            "down",
            "down",
            "enter",  # Compare JSON Documents
            "space",  # Unordered array comparison
            "down",
            "enter",  # Compare
            "enter",  # Compare other documents (repeat)
            "q",
        ),
        (doc.name, other.name, "\x1b"),
    )
    assert c_diff == ExitCode.SUCCESS
    assert any(
        "structurally equal" in f.lower() and "Exit code: 0" in f for f in f_diff
    )

    # 3. Query JSON: bad syntax validates inline before succeeding
    c_q, f_q = _run(
        tmp_path,
        (
            "down",
            "down",
            "enter",
            "down",
            "down",
            "down",
            "down",
            "enter",  # Query JSON
            "down",
            "enter",  # Back to JSON Toolkit
            "q",
        ),
        (doc.name, "bad[-1]", "users[0].name"),
    )
    assert c_q == ExitCode.SUCCESS
    assert any("VALUE" in f and "Ada" in f for f in f_q)

    # 4. Stats JSON under 14-row terminal keeps footer visible during scroll
    big = tmp_path / "big.json"
    entries = ",".join(f'"{k}": {i}' for i, k in enumerate(f"k{n}" for n in range(12)))
    big.write_text("{" + entries + "}", encoding="utf-8")

    k_stats = iter(
        (
            "down",
            "down",
            "enter",
            "down",
            "down",
            "down",
            "down",
            "down",
            "enter",  # JSON Statistics
            "page_down",
            "page_up",
            "down",
            "enter",  # Back to JSON Toolkit
            "q",
        )
    )
    l_stats = iter((big.name,))
    out_small = _FrameTTY()
    c_st = run_interactive(
        input_stream=_TTY(),
        output_stream=out_small,
        key_reader=lambda: next(k_stats),
        line_reader=lambda _: next(l_stats),
        cwd=tmp_path,
        terminal_size=(80, 14),
    )
    assert c_st == ExitCode.SUCCESS
    assert any(
        "Back to JSON Toolkit" in f and "PgUp/PgDn Scroll" in f
        for f in out_small.frames
    )


def test_b03_ui_001_interactive_quoted_key_input_and_markup_literal(
    tmp_path: Path,
) -> None:
    """Interactive typing preserves literal brackets, markup, and ANSI escaping."""
    doc = tmp_path / "data [v1].json"
    doc.write_text(
        '{"app.v": "1.0", "nested": {"[tag]": "[red]safe[/red]"}}',
        encoding="utf-8",
    )

    events: list[tuple[str, str]] = [
        *[("char", ch) for ch in doc.name],
        ("enter", ""),
        *[("char", ch) for ch in '["app.v"]'],
        ("enter", ""),
    ]
    menu_keys = iter(
        (
            "down",
            "down",
            "enter",  # JSON Toolkit
            "down",
            "down",
            "down",
            "down",
            "enter",  # Query JSON
            "down",
            "enter",  # Back to JSON Toolkit
            "q",
        )
    )
    ev_iter = iter(events)
    out = _FrameTTY()
    code = run_interactive(
        input_stream=_TTY(),
        output_stream=out,
        key_reader=lambda: next(menu_keys),
        input_event_reader=lambda: next(ev_iter),
        cwd=tmp_path,
        clock=lambda: 0.0,
    )
    assert code == ExitCode.SUCCESS
    joined = "\n".join(out.frames)
    assert '> ["app.v"]_' in joined
    assert "> data [v1].json" in joined
    assert '$["app.v"]' in joined
    assert "1.0" in joined
    assert "\\u005b" not in joined
    assert "\\u005d" not in joined

    # Malicious markup + literal \u005b + control chars remain safe in field screen
    ev2: list[tuple[str, str]] = [
        *[("char", ch) for ch in "[red]\\u005b\x1b[31m"],
        ("esc", ""),
    ]
    k2 = iter(("down", "down", "enter", "enter", "q"))
    ev2_iter = iter(ev2)
    out2 = _FrameTTY()
    assert (
        run_interactive(
            input_stream=_TTY(),
            output_stream=out2,
            key_reader=lambda: next(k2),
            input_event_reader=lambda: next(ev2_iter),
            cwd=tmp_path,
            clock=lambda: 0.0,
        )
        == ExitCode.SUCCESS
    )
    joined2 = "\n".join(out2.frames)
    assert "[red]\\u005b\\u001b[31m_" in joined2


def test_b03_ui_002_review_screen_wrapping_and_constrained_heights(
    tmp_path: Path,
) -> None:
    """Narrow and short terminals preserve full filenames & review controls."""
    deep_dir = (
        tmp_path
        / "nested folder with spaces"
        / "sub [bracket] ✨"
        / "another_very_long_segment"
    )
    deep_dir.mkdir(parents=True)
    src = deep_dir / "source_document_with_long_filename [2026].json"
    dst = deep_dir / "formatted_destination_very_long_filename [2026].json"
    src.write_bytes(b'{"z": 1, "a": 2}')
    src_sha = hashlib.sha256(src.read_bytes()).hexdigest()

    # 1. Real Rich Live render with soft_wrap=False wraps instead of cropping
    rev_text = render_review_viewport(
        input_path=str(src), output_path=str(dst), width=40, height=28
    )
    live_buf = io.StringIO()
    live_console = Console(
        file=live_buf,
        width=40,
        height=28,
        highlight=False,
        soft_wrap=False,
        force_terminal=True,
        legacy_windows=False,
    )
    live = Live(rev_text, console=live_console, auto_refresh=False)
    live.start()
    live.refresh()
    live.stop()
    collapsed_live = "".join(live_buf.getvalue().splitlines())
    assert "source_document_with_long_filename [2026].json" in collapsed_live
    assert "formatted_destination_very_long_filename [2026].json" in collapsed_live

    # 2. JSON Format interactive at constrained 40x12: Cancel aborts cleanly
    cancel_keys = iter(
        (
            "down",
            "down",
            "enter",  # JSON Toolkit
            "enter",  # Format JSON
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "enter",  # Continue (index 6)
            "page_down",
            "page_down",
            "page_down",
            "page_down",
            "page_up",
            "down",
            "down",
            "enter",  # Cancel (index 2)
            "q",
        )
    )
    cancel_lines = iter((str(src), str(dst)))
    out_narrow = _FrameTTY()
    c_cancel = run_interactive(
        input_stream=_TTY(),
        output_stream=out_narrow,
        key_reader=lambda: next(cancel_keys),
        line_reader=lambda _: next(cancel_lines),
        cwd=tmp_path,
        terminal_size=(40, 12),
    )
    assert c_cancel == ExitCode.SUCCESS
    assert not dst.exists()
    assert hashlib.sha256(src.read_bytes()).hexdigest() == src_sha
    assert any(
        "REVIEW OPERATION" in f
        and "Execute formatting" in f
        and "Cancel" in f
        and "PgUp/Dn Scroll" in f
        for f in out_narrow.frames
    )
    collapsed_narrow = "".join(
        line for f in out_narrow.frames for line in f.splitlines()
    )
    assert "source_document_with_long_filename [2026].json" in collapsed_narrow
    assert "formatted_destination_very_long_filename [2026].json" in collapsed_narrow

    # 3. Text Normalize wizard review at constrained 40x12 preserves Execute/Cancel
    wiz_keys = iter(
        (
            "enter",  # Text Toolkit
            "enter",  # Normalize Text
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "enter",  # Continue
            "page_down",
            "page_down",
            "page_down",
            "page_down",
            "page_up",
            "down",
            "down",
            "enter",  # Cancel
            "q",
        )
    )
    wiz_lines = iter((str(src), str(dst)))
    out_wiz = _FrameTTY()
    assert (
        run_interactive(
            input_stream=_TTY(),
            output_stream=out_wiz,
            key_reader=lambda: next(wiz_keys),
            line_reader=lambda _: next(wiz_lines),
            cwd=tmp_path,
            terminal_size=(40, 12),
        )
        == ExitCode.SUCCESS
    )
    assert not dst.exists()
    assert any("Cancel" in f and "PgUp/Dn Scroll" in f for f in out_wiz.frames)

    # 4. Normal 90-col width renders complete Markdown review screen without overflow
    md_src = deep_dir / "md_long_input [2026].md"
    md_dst = deep_dir / "md_long_output [2026].md"
    md_src.write_text("# Title  \n", encoding="utf-8")
    md_keys = iter(
        (
            "down",
            "enter",  # Markdown Toolkit
            "enter",  # Clean Markdown
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "enter",  # Continue (index 6)
            "down",
            "down",
            "enter",  # Cancel
            "q",
        )
    )
    md_lines = iter((str(md_src), str(md_dst)))
    out_md = _FrameTTY()
    assert (
        run_interactive(
            input_stream=_TTY(),
            output_stream=out_md,
            key_reader=lambda: next(md_keys),
            line_reader=lambda _: next(md_lines),
            cwd=tmp_path,
            terminal_size=(90, 30),
        )
        == ExitCode.SUCCESS
    )
    assert not md_dst.exists()
    assert any(
        "Input:" in f
        and str(md_src) in f
        and "Output:" in f
        and str(md_dst) in f
        and "Execute cleanup" in f
        for f in out_md.frames
    )
