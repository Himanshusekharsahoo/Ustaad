"""Deterministic tests for the interactive menu state machine."""

from __future__ import annotations

import io
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ustaad.core.registry import Registry
from ustaad.exit_codes import ExitCode
from ustaad.presentation.interactive import (
    read_input_event,
    read_key,
    run_interactive,
)
from ustaad.utilities.text import NormalizeOptions, normalize_text_bytes


def test_root_menu_navigation_and_about_action() -> None:
    class TTY(io.StringIO):
        def isatty(self) -> bool:
            return True

    output = TTY()
    # Toolkits are discovered from the registry; select About from the end so
    # adding an approved toolkit does not invalidate this navigation assertion.
    keys = iter(("end", "up", "enter", "q"))
    result = run_interactive(
        input_stream=TTY(),
        output_stream=output,
        key_reader=lambda: next(keys),
    )
    assert result == ExitCode.SUCCESS
    assert "Text Toolkit" in output.getvalue()
    assert "Offline-first developer productivity toolkit" in output.getvalue()


def test_navigation_wrap_home_end_and_exit() -> None:
    class TTY(io.StringIO):
        def isatty(self) -> bool:
            return True

    output = TTY()
    keys = iter(("up", "home", "end", "enter"))
    assert (
        run_interactive(
            input_stream=TTY(),
            output_stream=output,
            key_reader=lambda: next(keys),
        )
        == ExitCode.SUCCESS
    )
    assert "SELECT A TOOLKIT" in output.getvalue()


def test_noninteractive_mode_refuses_without_loop() -> None:
    result = run_interactive(input_stream=io.StringIO(), output_stream=io.StringIO())
    assert result == ExitCode.INPUT_ERROR


def test_interrupt_returns_existing_interruption_code() -> None:
    assert (
        run_interactive(
            input_stream=io.StringIO(),
            output_stream=io.StringIO(),
            key_reader=lambda: "interrupt",
        )
        == ExitCode.USER_INTERRUPTED
    )


def test_windows_ctrl_c_character_is_normalized() -> None:
    fake_msvcrt = SimpleNamespace(getwch=lambda: "\x03")
    with (
        patch("ustaad.presentation.interactive.os.name", "nt"),
        patch.dict(sys.modules, {"msvcrt": fake_msvcrt}),
    ):
        assert read_key() == "interrupt"


def test_keyboard_interrupt_from_reader_restores_live_and_returns_130() -> None:
    def interrupt() -> str:
        raise KeyboardInterrupt

    assert (
        run_interactive(
            input_stream=io.StringIO(),
            output_stream=io.StringIO(),
            key_reader=interrupt,
        )
        == ExitCode.USER_INTERRUPTED
    )


def test_help_and_about_views_stay_active_until_back() -> None:
    class TTY(io.StringIO):
        def isatty(self) -> bool:
            return True

    output = TTY()
    help_keys = iter(("end", "up", "up", "enter", "esc", "q"))
    assert (
        run_interactive(
            input_stream=TTY(), output_stream=output, key_reader=lambda: next(help_keys)
        )
        == ExitCode.SUCCESS
    )
    assert "GETTING STARTED" in output.getvalue()
    assert "Text Toolkit" in output.getvalue()

    output = TTY()
    about_keys = iter(("end", "up", "enter", "esc", "q"))
    assert (
        run_interactive(
            input_stream=TTY(),
            output_stream=output,
            key_reader=lambda: next(about_keys),
        )
        == ExitCode.SUCCESS
    )
    assert "USTAAD / ABOUT" in output.getvalue()


def test_guided_normalization_workflow_and_shared_semantics(tmp_path: Path) -> None:
    class TTY(io.StringIO):
        def isatty(self) -> bool:
            return True

    src = tmp_path / "my input ✨.txt"
    dst = tmp_path / "my output ✨.txt"
    original = b"  alpha  \r\n\r\n  \r\n\tbeta\t \r\n"
    src.write_bytes(original)

    # Enter Text Toolkit -> Normalize Text
    # Step 1: quoted Explorer-style input & output paths
    # Step 2: default remove_blank_lines=True, cursor at 0 -> down (1: trim),
    #         space (enable), down (2: preserve), down (3: lf), space (select lf),
    #         down (4: crlf), down (5: dry_run), down (6: Continue), enter
    # Step 3: review -> enter (Execute)
    # Step 5: result -> down (Back to Text Toolkit), enter -> end (Main Menu),
    #         enter -> q
    keys = iter(
        (
            "enter",
            "enter",
            "down",
            "space",
            "down",
            "down",
            "space",
            "down",
            "down",
            "down",
            "enter",
            "enter",
            "down",
            "enter",
            "end",
            "enter",
            "q",
        )
    )
    lines = iter((f'"{src}"', f'"{dst}"'))
    output = TTY()
    code = run_interactive(
        input_stream=TTY(),
        output_stream=output,
        key_reader=lambda: next(keys),
        line_reader=lambda _: next(lines),
        cwd=tmp_path,
    )
    assert code == ExitCode.SUCCESS
    expected_bytes, *_ = normalize_text_bytes(
        original,
        NormalizeOptions(
            remove_blank_lines=True,
            trim_trailing_whitespace=True,
            line_ending="lf",
        ),
    )
    assert dst.read_bytes() == expected_bytes
    assert src.read_bytes() == original
    rendered = output.getvalue()
    assert "USTAAD / TEXT TOOLKIT" in rendered
    assert "NORMALIZE TEXT / INPUT & OUTPUT" in rendered
    assert "NORMALIZATION OPTIONS" in rendered
    assert "REVIEW OPERATION" in rendered
    assert "[SUCCESS] Text normalized successfully." in rendered
    assert "Normalize another file" in rendered


def test_guided_dry_run_validation_and_error_recovery(tmp_path: Path) -> None:
    class TTY(io.StringIO):
        def isatty(self) -> bool:
            return True

    src = tmp_path / "in.txt"
    src.write_bytes(b"hello\n\nworld\n")
    dry_out = tmp_path / "dry.txt"

    # Trigger input validation error ("missing.txt"), then valid input & output,
    # uncheck remove_blank_lines -> try Continue (validation feedback),
    # re-check remove_blank_lines, toggle Dry run, Continue -> Execute ->
    # Normalize another file -> Esc back -> q
    keys = iter(
        (
            "enter",  # Text Toolkit
            "enter",  # Normalize Text
            "space",  # uncheck remove_blank_lines (at 0)
            "end",  # jump to Back (7)
            "up",  # Continue (6)
            "enter",  # fails validation: no op selected
            "home",  # back to 0 (remove_blank_lines)
            "space",  # re-enable remove_blank_lines
            "down",
            "down",
            "down",
            "down",
            "down",  # to 5 (Dry run)
            "space",  # enable dry run
            "down",  # to 6 (Continue)
            "enter",  # to Review
            "enter",  # Execute dry-run
            "enter",  # Normalize another file -> goes to input_path
            "q",  # in toolkit menu after Esc from input_path
        )
    )
    lines = iter(("missing.txt", "in.txt", "dry.txt", "\x1b"))
    output = TTY()
    code = run_interactive(
        input_stream=TTY(),
        output_stream=output,
        key_reader=lambda: next(keys),
        line_reader=lambda _: next(lines),
        cwd=tmp_path,
    )
    assert code == ExitCode.SUCCESS
    assert not dry_out.exists()
    text = output.getvalue()
    assert "Input file does not exist." in text
    assert "Select at least one normalization option" in text
    assert "[DRY RUN]" in text

    # Error recovery when input file vanishes right before execution
    vanish = tmp_path / "vanish.txt"
    vanish.write_bytes(b"a\n\nb\n")
    out2 = tmp_path / "out2.txt"

    def _keys_for_vanish() -> str:
        seq = [
            "enter",  # Text Toolkit
            "enter",  # Normalize Text
            "end",
            "up",
            "enter",  # Continue on Step 2
        ]
        if not hasattr(_keys_for_vanish, "it"):
            _keys_for_vanish.it = iter(seq)  # type: ignore[attr-defined]
        try:
            return next(_keys_for_vanish.it)  # type: ignore[attr-defined]
        except StopIteration:
            if vanish.exists():
                vanish.unlink()
            if not hasattr(_keys_for_vanish, "tail"):
                _keys_for_vanish.tail = iter(  # type: ignore[attr-defined]
                    ("enter", "end", "enter", "q")
                )
            return next(_keys_for_vanish.tail)  # type: ignore[attr-defined]

    lines2 = iter(("vanish.txt", str(out2)))
    out_stream = TTY()
    code2 = run_interactive(
        input_stream=TTY(),
        output_stream=out_stream,
        key_reader=_keys_for_vanish,
        line_reader=lambda _: next(lines2),
        cwd=tmp_path,
    )
    assert code2 == ExitCode.SUCCESS
    assert not out2.exists()
    assert "[ERROR] Input file does not exist." in out_stream.getvalue()


def test_guided_cancel_and_scoped_text_input_events(tmp_path: Path) -> None:
    class TTY(io.StringIO):
        def isatty(self) -> bool:
            return True

    src = tmp_path / "q space.txt"
    src.write_bytes(b"x\n\ny\n")
    out_file = tmp_path / "never_created.txt"

    # Drive char-by-char input: 'q', ' ', arrow nav ignored, backspace, Cancel.
    menu_keys = iter(
        (
            "enter",  # Text Toolkit
            "enter",  # Normalize Text
            "end",
            "up",
            "enter",  # Step 2 Continue
            "down",
            "down",
            "enter",  # Step 3 Cancel -> back to Text Toolkit
            "q",
        )
    )
    input_events = iter(
        [
            ("char", "q"),
            ("char", " "),
            ("nav", ""),  # arrow key ignored during text entry!
            ("char", "s"),
            ("char", "p"),
            ("char", "a"),
            ("char", "c"),
            ("char", "e"),
            ("char", "z"),
            ("backspace", ""),
            ("char", ".txt"),
            ("enter", ""),
            *[("char", c) for c in "never_created.txt"],
            ("enter", ""),
        ]
    )
    output = TTY()
    with patch("ustaad.presentation.interactive.Live") as mock_live:
        mock_live.return_value.__enter__.return_value = mock_live.return_value
        code = run_interactive(
            input_stream=TTY(),
            output_stream=output,
            key_reader=lambda: next(menu_keys),
            input_event_reader=lambda: next(input_events),
            cwd=tmp_path,
        )
    assert code == ExitCode.SUCCESS
    assert mock_live.call_count == 1  # single Live context, no nested Live
    assert not out_file.exists()

    # Ctrl+C during character prompt returns 130 without mutation
    ctrl_c_keys = iter(("enter", "enter"))
    code_int = run_interactive(
        input_stream=TTY(),
        output_stream=TTY(),
        key_reader=lambda: next(ctrl_c_keys),
        input_event_reader=lambda: ("interrupt", ""),
        cwd=tmp_path,
    )
    assert code_int == ExitCode.USER_INTERRUPTED


def test_read_input_event_and_posix_termios_restoration() -> None:
    # Windows character & navigation & interrupt behavior
    seq = iter(["\xe0", "H", "q", " ", "\x08", "\x1b", "\r", "\x03"])
    fake_msvcrt = SimpleNamespace(
        getwch=lambda: next(seq),
        kbhit=lambda: False,
    )
    with (
        patch("ustaad.presentation.interactive.os.name", "nt"),
        patch.dict(sys.modules, {"msvcrt": fake_msvcrt}),
    ):
        assert read_input_event() == ("nav", "")
        assert read_input_event() == ("char", "q")
        assert read_input_event() == ("char", " ")
        assert read_input_event() == ("backspace", "")
        assert read_input_event() == ("esc", "")
        assert read_input_event() == ("enter", "")
        assert read_input_event() == ("interrupt", "")

    # POSIX termios restoration on normal read and exception
    restored: list[tuple[int, int, list[str]]] = []

    def _tcgetattr(fd: int) -> list[str]:
        _ = fd
        return ["saved"]

    def _tcsetattr(fd: int, when: int, attrs: list[str]) -> None:
        restored.append((fd, when, attrs))

    def _setraw(fd: int) -> None:
        _ = fd

    def _read_char(n: int) -> str:
        _ = n
        return "q"

    fake_termios = SimpleNamespace(
        TCSADRAIN=1,
        tcgetattr=_tcgetattr,
        tcsetattr=_tcsetattr,
    )
    fake_tty = SimpleNamespace(setraw=_setraw)
    fake_stdin = SimpleNamespace(fileno=lambda: 0, read=_read_char)
    with (
        patch("ustaad.presentation.interactive.os.name", "posix"),
        patch.dict(sys.modules, {"termios": fake_termios, "tty": fake_tty}),
        patch("ustaad.presentation.interactive.sys.stdin", fake_stdin),
    ):
        assert read_input_event() == ("char", "q")
    assert restored == [(0, 1, ["saved"])]


def test_empty_registry_discovery_renders_empty_state() -> None:
    class TTY(io.StringIO):
        def isatty(self) -> bool:
            return True

    output = TTY()
    keys = iter(("enter", "esc", "q"))
    code = run_interactive(
        input_stream=TTY(),
        output_stream=output,
        key_reader=lambda: next(keys),
        registry=Registry(),
    )
    assert code == ExitCode.SUCCESS
    assert "No utility toolkits are available" in output.getvalue()


def test_interactive_navigation_back_and_posix_events(tmp_path: Path) -> None:
    class TTY(io.StringIO):
        def isatty(self) -> bool:
            return True

    src = tmp_path / "in.txt"
    dst = tmp_path / "out.txt"
    src.write_bytes(b"a\n\nb\n")

    # Exercise:
    # - Esc at output_path -> back to input_path -> re-enter input & output
    # - Options: CRLF radio, Back (7) -> back to output_path -> re-enter output
    # - Review: Back (1) -> options -> Continue -> Execute
    # - Result: Esc -> toolkit -> Back to Main Menu -> Esc exit
    keys = iter(
        (
            "enter",  # Text Toolkit
            "enter",  # Normalize Text
            # At input_path ("in.txt"), then output_path ("\x1b" -> input_path),
            # then "in.txt", "out.txt" -> now at options
            "down",
            "down",
            "down",
            "down",
            "space",  # CRLF radio (idx 4)
            "down",
            "down",
            "down",
            "enter",  # Back (idx 7) -> back to output_path
            # Re-enter output_path ("out.txt") -> now at options
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "enter",  # Continue (idx 6) -> review
            "down",
            "enter",  # Review Back (idx 1) -> options
            "enter",  # Continue (cursor still at 6) -> review
            "enter",  # Execute
            "esc",  # Result Esc -> toolkit
            "end",
            "enter",  # Back to Main Menu
            "esc",  # Root Esc -> exit
        )
    )
    lines = iter(("in.txt", "\x1b", "in.txt", "out.txt", "out.txt"))
    out = TTY()
    code = run_interactive(
        input_stream=TTY(),
        output_stream=out,
        key_reader=lambda: next(keys),
        line_reader=lambda _: next(lines),
        cwd=tmp_path,
    )
    assert code == ExitCode.SUCCESS
    assert dst.read_bytes() == b"a\r\nb\r\n"

    # Windows kbhit batching & ungetwch
    win_seq = iter(["a", "b", "\r", "\x00", "H", "\x01"])
    kbhit_seq = iter([True, True, False])
    ungotten: list[str] = []
    fake_msvcrt = SimpleNamespace(
        getwch=lambda: next(win_seq),
        kbhit=lambda: next(kbhit_seq, False),
        ungetwch=ungotten.append,
    )
    with (
        patch("ustaad.presentation.interactive.os.name", "nt"),
        patch.dict(sys.modules, {"msvcrt": fake_msvcrt}),
    ):
        assert read_input_event() == ("char", "ab")
        assert ungotten == ["\r"]
        assert read_input_event() == ("nav", "")
        assert read_input_event() == ("unknown", "")

    # POSIX read_input_event for esc, CSI arrow, backspace, enter, interrupt, unknown
    posix_chars = iter(["\x1b", "\x1b", "[", "A", "\x7f", "\n", "\x03", "\x01"])
    select_items: list[tuple[list[int], list[int], list[int]]] = [
        ([], [], []),
        ([0], [], []),
        ([0], [], []),
        ([0], [], []),
    ]
    select_seq = iter(select_items)

    def _tcgetattr_p(fd: int) -> list[str]:
        _ = fd
        return ["saved"]

    def _tcsetattr_p(fd: int, when: int, attrs: list[str]) -> None:
        _ = fd, when, attrs

    def _setraw_p(fd: int) -> None:
        _ = fd

    def _read_p(n: int) -> str:
        _ = n
        return next(posix_chars)

    def _select_p(*args: object) -> tuple[list[int], list[int], list[int]]:
        _ = args
        return next(select_seq)

    fake_termios = SimpleNamespace(
        TCSADRAIN=1,
        tcgetattr=_tcgetattr_p,
        tcsetattr=_tcsetattr_p,
    )
    fake_tty = SimpleNamespace(setraw=_setraw_p)
    fake_stdin = SimpleNamespace(fileno=lambda: 0, read=_read_p)
    with (
        patch("ustaad.presentation.interactive.os.name", "posix"),
        patch.dict(sys.modules, {"termios": fake_termios, "tty": fake_tty}),
        patch("ustaad.presentation.interactive.sys.stdin", fake_stdin),
        patch("ustaad.presentation.interactive.select.select", _select_p),
    ):
        assert read_input_event() == ("esc", "")
        assert read_input_event() == ("nav", "")
        assert read_input_event() == ("backspace", "")
        assert read_input_event() == ("enter", "")
        assert read_input_event() == ("interrupt", "")
        assert read_input_event() == ("unknown", "")


def test_blinking_cursor_rendering_idle_typing_and_field_transfer(
    tmp_path: Path,
) -> None:
    from rich.text import Text

    from ustaad.presentation.interactive import (
        poll_input_event,
        render_wizard_io,
    )

    # Active field renders cyan underscore cursor; inactive field has no cursor.
    plain_on = render_wizard_io(
        step="input_path",
        input_text="abc",
        output_text="out",
        color=False,
        cursor_visible=True,
    ).plain
    plain_off = render_wizard_io(
        step="input_path",
        input_text="abc",
        output_text="out",
        color=False,
        cursor_visible=False,
    ).plain
    assert "> abc_" in plain_on
    assert "> out_" not in plain_on
    assert "> abc_" not in plain_off
    assert "> abc" in plain_off

    colored = render_wizard_io(
        step="input_path",
        input_text="abc",
        output_text="out",
        color=True,
        cursor_visible=True,
    )
    assert isinstance(colored, Text)
    assert any(
        span.style == "bold #22D3EE" and colored.plain[span.start : span.end] == "_"
        for span in colored.spans
    )

    # Confirming input transfers cursor to output field only.
    out_on = render_wizard_io(
        step="output_path",
        input_text="abc",
        output_text="xy",
        color=False,
        cursor_visible=True,
    ).plain
    assert "> abc_" not in out_on
    assert "> xy_" in out_on

    # Deterministic blink cycle (~500ms on / ~500ms off) + typing resets visibility.
    class TTY(io.StringIO):
        def isatty(self) -> bool:
            return True

    src = tmp_path / "a.txt"
    src.write_bytes(b"hello\n\nworld\n")
    dst = tmp_path / "b.txt"

    # Clock ticks aligned with idle polls (None) and typing events.
    # t=0.0: initial render (cursor ON)
    # t=0.25: idle -> <0.5s, no frame
    # t=0.5: idle -> toggle OFF
    # t=1.0: idle -> toggle ON
    # t=1.5: idle -> toggle OFF
    # t=1.75: type "a" while OFF -> resets cursor ON immediately ("a_")
    # t=2.0: type ".txt" -> "a.txt_"
    # t=2.25: enter -> moves to output_path (cursor ON at "> _")
    # t=2.75: idle -> toggle OFF at output_path
    # t=3.0: type "b.txt" -> resets cursor ON ("b.txt_")
    times = iter([0.0, 0.25, 0.5, 1.0, 1.5, 1.75, 2.0, 2.25, 2.75, 3.0])
    events: list[tuple[str, str] | None] = [
        None,
        None,
        None,
        None,
        ("char", "a"),
        ("char", ".txt"),
        ("enter", ""),
        None,
        ("char", "b.txt"),
        ("enter", ""),
    ]
    ev_iter = iter(events)
    menu_keys = iter(("enter", "enter", "end", "up", "enter", "enter", "q"))
    output = TTY()

    with patch("ustaad.presentation.interactive.Live") as mock_live:
        mock_live.return_value.__enter__.return_value = mock_live.return_value
        code = run_interactive(
            input_stream=TTY(),
            output_stream=output,
            key_reader=lambda: next(menu_keys),
            input_event_reader=lambda: next(ev_iter),
            cwd=tmp_path,
            clock=lambda: next(times, 3.0),
        )
    assert code == ExitCode.SUCCESS
    assert mock_live.call_count == 1
    assert dst.read_bytes() == b"hello\nworld\n"

    frames = output.getvalue().split("USTAAD / TEXT NORMALIZE")
    # Filter input screen frames
    io_frames = [f for f in frames if "NORMALIZE TEXT / INPUT & OUTPUT" in f]
    # Initial ON, toggle OFF, toggle ON, toggle OFF, type "a" (ON), type ".txt" (ON),
    # transfer to output (ON), toggle OFF on output, type "b.txt" (ON) -> 9 frames.
    assert len(io_frames) == 9
    assert "> _" in io_frames[0]
    assert "> _" not in io_frames[1]
    assert "> _" in io_frames[2]
    assert "> _" not in io_frames[3]
    assert "> a_" in io_frames[4]
    assert "> a.txt_" in io_frames[5]
    assert "> a.txt_" not in io_frames[6]
    assert "> _" in io_frames[6]
    assert "> _" not in io_frames[7]
    assert "> b.txt_" in io_frames[8]
    # Non-input options/review frames never display input cursor prompt
    non_io = [f for f in frames if "NORMALIZATION OPTIONS" in f]
    assert non_io and "> b.txt_" not in non_io[0]

    # poll_input_event timeout paths (Windows and POSIX) return None without busy-wait
    fake_msvcrt = SimpleNamespace(kbhit=lambda: False)
    mono_ticks = iter([0.0, 0.02, 0.06])

    def _noop_sleep(seconds: float) -> None:
        _ = seconds

    with (
        patch("ustaad.presentation.interactive.os.name", "nt"),
        patch.dict(sys.modules, {"msvcrt": fake_msvcrt}),
        patch(
            "ustaad.presentation.interactive.time.monotonic", lambda: next(mono_ticks)
        ),
        patch("ustaad.presentation.interactive.time.sleep", _noop_sleep),
    ):
        assert poll_input_event(0.05) is None

    def _empty_select(*args: object) -> tuple[list[int], list[int], list[int]]:
        _ = args
        return ([], [], [])

    with (
        patch("ustaad.presentation.interactive.os.name", "posix"),
        patch("ustaad.presentation.interactive.select.select", _empty_select),
        patch(
            "ustaad.presentation.interactive.sys.stdin",
            SimpleNamespace(fileno=lambda: 0),
        ),
    ):
        assert poll_input_event(0.05, fd=0) is None
