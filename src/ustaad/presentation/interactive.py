"""Interactive menu and guided utility workflows."""

from __future__ import annotations

import io
import os
import select
import sys
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, TextIO, cast

from rich.console import Console
from rich.live import Live
from rich.text import Text

from ustaad import __version__
from ustaad.commands import (
    ToolkitInfo,
    build_normalize_execution,
    discover_toolkits,
    registered_descriptors,
)
from ustaad.core import Mode
from ustaad.core.contracts import CommandResult, Grants
from ustaad.core.protection import sanitize_terminal_text
from ustaad.core.registry import Registry
from ustaad.core.reporting import resolve_exit
from ustaad.exit_codes import ExitCode
from ustaad.presentation.api_workflows import API_WORKFLOW_DISPATCH
from ustaad.presentation.cleanup_workflows import CLEANUP_WORKFLOW_DISPATCH
from ustaad.presentation.code_workflows import CODE_WORKFLOW_DISPATCH
from ustaad.presentation.csv_workflows import CSV_WORKFLOW_DISPATCH
from ustaad.presentation.debug_workflows import DEBUG_WORKFLOW_DISPATCH
from ustaad.presentation.dependency_workflows import DEPENDENCY_WORKFLOW_DISPATCH
from ustaad.presentation.environment_workflows import ENV_WORKFLOW_DISPATCH
from ustaad.presentation.files_workflows import FILES_WORKFLOW_DISPATCH
from ustaad.presentation.git_workflows import GIT_WORKFLOW_DISPATCH
from ustaad.presentation.help import interactive_help_renderable
from ustaad.presentation.json_workflows import JSON_WORKFLOW_DISPATCH
from ustaad.presentation.log_workflows import LOG_WORKFLOW_DISPATCH
from ustaad.presentation.markdown_workflows import MARKDOWN_WORKFLOW_DISPATCH
from ustaad.presentation.project_workflows import PROJECT_WORKFLOW_DISPATCH
from ustaad.presentation.results import render_usage_error, result_renderable
from ustaad.presentation.scaffold_workflows import SCAFFOLD_WORKFLOW_DISPATCH
from ustaad.presentation.secrets_workflows import SECRETS_WORKFLOW_DISPATCH
from ustaad.presentation.snapshot_workflows import SNAPSHOT_WORKFLOW_DISPATCH
from ustaad.presentation.system_workflows import SYSTEM_WORKFLOW_DISPATCH
from ustaad.presentation.text_workflows import (
    WORKFLOW_DISPATCH,
    FieldPrompt,
    WorkflowNav,
)
from ustaad.presentation.workflow_workflows import WORKFLOW_WORKFLOW_DISPATCH
from ustaad.utilities.text import (
    LineEnding,
    NormalizeOptions,
    clean_interactive_path,
    preflight_input_path,
    preflight_output_path,
)


@dataclass(frozen=True)
class MenuItem:
    label: str
    action: str


@dataclass
class _NormalizeWizard:
    step: Literal["input_path", "output_path", "options", "review", "result"] = (
        "input_path"
    )
    input_text: str = ""
    output_text: str = ""
    resolved_input: Path | None = None
    resolved_output: Path | None = None
    error: str | None = None
    remove_blank_lines: bool = True
    trim_trailing_whitespace: bool = False
    line_ending: LineEnding = "preserve"
    dry_run: bool = False
    option_cursor: int = 0
    review_cursor: int = 0
    result: CommandResult | None = None
    result_cursor: int = 0


def _root_items(toolkits: tuple[ToolkitInfo, ...]) -> tuple[MenuItem, ...]:
    items = [
        MenuItem(toolkit.title, f"toolkit:{toolkit.group}") for toolkit in toolkits
    ]
    items.extend(
        [
            MenuItem("Help", "help"),
            MenuItem("About Ustaad", "about"),
            MenuItem("Exit", "exit"),
        ]
    )
    return tuple(items)


ROOT_ITEMS = _root_items(discover_toolkits(Registry(registered_descriptors())))


def _color(stream: TextIO) -> bool:
    return os.environ.get("NO_COLOR") is None and bool(
        getattr(stream, "isatty", lambda: False)()
    )


def _separator(width: int) -> str:
    return "-" * min(56, max(20, width))


def _menu_renderable(
    items: tuple[MenuItem, ...] = ROOT_ITEMS,
    *,
    selected: int = 0,
    stream: TextIO | None = None,
    width: int | None = None,
    has_toolkits: bool = True,
) -> Text:
    target = stream if stream is not None else sys.stdout
    console = Console(file=target, highlight=False, soft_wrap=True)
    separator = _separator(width or console.width)
    heading = "SELECT A TOOLKIT" if has_toolkits else "INTERACTIVE MENU"
    lines = [
        f"USTAAD  v{__version__}",
        "Your Everyday Developer Companion.",
        "",
        separator,
        "",
        heading,
        "",
    ]
    if not has_toolkits:
        lines.append("No utility toolkits are available in this development version.")
    color = _color(target)
    output = Text()
    output.append(lines[0], style="bold #22D3EE" if color else None)
    for line in lines[1:]:
        output.append(
            "\n" + line,
            style=(
                "bold #22D3EE"
                if color and line == heading
                else ("#64748B" if color and line == separator else None)
            ),
        )
    for index, item in enumerate(items):
        marker = ">" if index == selected else " "
        line = f"  {marker} {item.label}"
        output.append(
            "\n" + line,
            style="#22D3EE" if color and index == selected else None,
        )
    output.append("\n\n")
    output.append(separator, style="#64748B" if color else None)
    output.append("\n\nUp/Down Navigate | Enter Select | Esc Back | Q Quit")
    return output


def _toolkit_renderable(
    toolkit: ToolkitInfo,
    items: tuple[MenuItem, ...],
    *,
    selected: int = 0,
    color: bool = False,
    width: int = 80,
) -> Text:
    separator = _separator(width)
    output = Text()
    output.append(
        f"USTAAD / {toolkit.title.upper()}",
        style="bold #22D3EE" if color else None,
    )
    output.append("\n\n")
    output.append(separator, style="#64748B" if color else None)
    output.append("\n\n")
    output.append("SELECT A TOOL", style="bold #22D3EE" if color else None)
    output.append("\n")
    for index, item in enumerate(items):
        marker = ">" if index == selected else " "
        output.append(
            f"\n  {marker} {item.label}",
            style="#22D3EE" if color and index == selected else None,
        )
    output.append("\n\n")
    output.append(separator, style="#64748B" if color else None)
    output.append("\n\nUp/Down Navigate | Enter Select | Esc Back | Q Quit")
    return output


_CURSOR_BLINK_INTERVAL = 0.5


def _wizard_io_renderable(
    wizard: _NormalizeWizard,
    *,
    color: bool = False,
    width: int = 80,
    cursor_visible: bool = True,
) -> Text:
    separator = _separator(width)
    output = Text()
    output.append("USTAAD / TEXT NORMALIZE", style="bold #22D3EE" if color else None)
    output.append("\n")
    output.append(separator, style="#64748B" if color else None)
    output.append("\n\n")
    output.append(
        "NORMALIZE TEXT / INPUT & OUTPUT",
        style="bold #22D3EE" if color else None,
    )
    active_input = wizard.step == "input_path"
    active_output = wizard.step == "output_path"

    output.append("\n\nInput file path:\n")
    output.append(
        f"> {sanitize_terminal_text(wizard.input_text)}",
        style="#22D3EE" if color and active_input else None,
    )
    if active_input and cursor_visible:
        output.append("_", style="bold #22D3EE" if color else None)

    output.append("\n\nOutput file path:\n")
    output.append(
        f"> {sanitize_terminal_text(wizard.output_text)}",
        style="#22D3EE" if color and active_output else None,
    )
    if active_output and cursor_visible:
        output.append("_", style="bold #22D3EE" if color else None)

    if wizard.error:
        output.append("\n\n")
        output.append(
            f"[ERROR] {sanitize_terminal_text(wizard.error)}",
            style="#F87171" if color else None,
        )
    output.append("\n\n")
    output.append(separator, style="#64748B" if color else None)
    output.append("\n\nEnter Confirm | Esc Back | Ctrl+C Interrupt")
    return output


def _wizard_options_renderable(
    wizard: _NormalizeWizard, *, color: bool = False, width: int = 80
) -> Text:
    separator = _separator(width)
    output = Text()
    output.append("USTAAD / TEXT NORMALIZE", style="bold #22D3EE" if color else None)
    output.append("\n")
    output.append(separator, style="#64748B" if color else None)
    output.append("\n\n")
    output.append("NORMALIZATION OPTIONS", style="bold #22D3EE" if color else None)
    output.append("\n\n")

    rows: list[tuple[int | None, str]] = [
        (
            0,
            f"[{'x' if wizard.remove_blank_lines else ' '}] Remove blank lines",
        ),
        (
            1,
            f"[{'x' if wizard.trim_trailing_whitespace else ' '}] "
            "Trim trailing whitespace",
        ),
        (None, ""),
        (None, "LINE ENDINGS"),
        (None, ""),
        (
            2,
            f"({'*' if wizard.line_ending == 'preserve' else ' '}) Preserve original",
        ),
        (3, f"({'*' if wizard.line_ending == 'lf' else ' '}) LF"),
        (4, f"({'*' if wizard.line_ending == 'crlf' else ' '}) CRLF"),
        (None, ""),
        (5, f"[{'x' if wizard.dry_run else ' '}] Dry run"),
        (None, ""),
        (6, "Continue"),
        (7, "Back"),
    ]
    for row_index, label in rows:
        if row_index is None:
            output.append(
                label + "\n",
                style="bold #22D3EE" if color and label == "LINE ENDINGS" else None,
            )
            continue
        focused = row_index == wizard.option_cursor
        marker = ">" if focused else " "
        output.append(
            f"  {marker} {label}\n",
            style="#22D3EE" if color and focused else None,
        )
    if wizard.error:
        output.append("\n")
        output.append(
            f"[ERROR] {sanitize_terminal_text(wizard.error)}\n",
            style="#F87171" if color else None,
        )
    output.append("\n")
    output.append(separator, style="#64748B" if color else None)
    output.append(
        "\n\nUp/Down Navigate | Space/Enter Toggle or Select | Esc Back | Q Quit"
    )
    return output


def _wizard_review_renderable(
    wizard: _NormalizeWizard,
    *,
    color: bool = False,
    width: int = 80,
    height: int = 25,
    scroll_offset: int = 0,
) -> tuple[Text, _ViewportMetrics]:
    separator = _separator(width)
    line_ending_labels = {
        "preserve": "Preserve",
        "lf": "LF",
        "crlf": "CRLF",
    }
    in_display = sanitize_terminal_text(str(wizard.resolved_input or wizard.input_text))
    out_display = sanitize_terminal_text(
        str(wizard.resolved_output or wizard.output_text)
    )
    body = Text(overflow="fold")
    body.append("USTAAD / TEXT NORMALIZE", style="bold #22D3EE" if color else None)
    body.append("\n")
    body.append(separator, style="#64748B" if color else None)
    body.append("\n\n")
    body.append("REVIEW OPERATION", style="bold #22D3EE" if color else None)
    body.append(
        f"\n\nInput:\n  {in_display}\n\n"
        f"Output:\n  {out_display}\n\n"
        f"Remove blank lines: {'Yes' if wizard.remove_blank_lines else 'No'}\n"
        f"Trim trailing whitespace: "
        f"{'Yes' if wizard.trim_trailing_whitespace else 'No'}\n"
        f"Line endings: {line_ending_labels[wizard.line_ending]}\n"
        f"Dry run: {'Yes' if wizard.dry_run else 'No'}\n\n"
        + (
            "Dry-run preview only. No files will be created or modified."
            if wizard.dry_run
            else "Original input file will be preserved."
        )
    )
    actions = (
        ("Execute normalization", "execute"),
        ("Back", "back"),
        ("Cancel", "cancel"),
    )
    return _layout_scrollable_viewport(
        body,
        actions,
        cursor=wizard.review_cursor,
        scroll_offset=scroll_offset,
        color=color,
        width=width,
        height=height,
        default_footer="Up/Down Navigate | Enter Select | Esc Back | Q Quit",
        exit_text=None,
    )


@dataclass(frozen=True)
class _ViewportMetrics:
    overflow: bool
    total_content_lines: int
    viewport_height: int
    clamped_offset: int
    max_scroll: int
    page_step: int


def _measure_wrapped_lines(renderable: Text, *, width: int) -> list[Text]:
    safe_width = max(1, width)
    measure_console = Console(
        file=io.StringIO(),
        width=safe_width,
        highlight=False,
        soft_wrap=True,
        no_color=True,
    )
    return list(renderable.wrap(measure_console, safe_width))


def _clip_line(text: str, width: int) -> str:
    safe_width = max(1, width)
    if len(text) <= safe_width:
        return text
    if safe_width <= 3:
        return text[:safe_width]
    return text[: safe_width - 3] + "..."


def _split_result_body_and_exit(
    wrapped: list[Text], result: CommandResult
) -> tuple[list[Text], str]:
    exit_text = f"Exit code: {int(resolve_exit(result))}"
    content = list(wrapped)
    if content and content[-1].plain.startswith("Exit code:"):
        content.pop()
        while content and content[-1].plain == "":
            content.pop()
    return content, exit_text


def _build_overflow_status_line(
    offset: int,
    viewport_height: int,
    total_lines: int,
    exit_text: str | None,
    width: int,
) -> str:
    suffix = f" | {exit_text}" if exit_text else ""
    if viewport_height <= 0 or total_lines == 0:
        label = "Result" if exit_text else "Content"
        full = f"{label}: {total_lines} lines{suffix}"
        compact = f"{total_lines}L{suffix}"
    else:
        start = offset + 1
        end = min(total_lines, offset + viewport_height)
        if offset == 0 and end < total_lines:
            pos = "More below: PgDn"
        elif offset > 0 and end < total_lines:
            pos = "PgUp / PgDn"
        elif offset > 0:
            pos = "Bottom: PgUp"
        else:
            pos = "End"
        full = f"Lines {start}-{end} of {total_lines} ({pos}){suffix}"
        compact = f"L{start}-{end}/{total_lines}{suffix}"
    if len(full) <= width:
        return full
    return _clip_line(compact, width)


def _layout_scrollable_viewport(
    body: Text,
    actions: tuple[tuple[str, str], ...],
    *,
    cursor: int,
    scroll_offset: int,
    color: bool,
    width: int,
    height: int,
    default_footer: str,
    exit_text: str | None = None,
    split_exit_from_body: CommandResult | None = None,
) -> tuple[Text, _ViewportMetrics]:
    safe_width = max(1, width)
    safe_height = height - 1 if height >= 4 else max(1, height)
    separator = _separator(safe_width)
    wrapped_body = _measure_wrapped_lines(body, width=safe_width)

    unscrolled = Text(overflow="fold")
    unscrolled.append_text(body)
    unscrolled.append("\n")
    for idx, (label, _) in enumerate(actions):
        marker = ">" if idx == cursor else " "
        unscrolled.append(
            f"\n  {marker} {label}",
            style="#22D3EE" if color and idx == cursor else None,
        )
    unscrolled.append("\n\n")
    unscrolled.append(separator, style="#64748B" if color else None)
    unscrolled.append(f"\n\n{default_footer}")

    wrapped_unscrolled = _measure_wrapped_lines(unscrolled, width=safe_width)
    if len(wrapped_unscrolled) <= safe_height:
        return unscrolled, _ViewportMetrics(
            overflow=False,
            total_content_lines=len(wrapped_body),
            viewport_height=len(wrapped_body),
            clamped_offset=0,
            max_scroll=0,
            page_step=max(1, len(wrapped_body)),
        )

    if split_exit_from_body is not None:
        content_lines, exit_text = _split_result_body_and_exit(
            wrapped_body, split_exit_from_body
        )
    else:
        content_lines = wrapped_body
    num_actions = len(actions)
    include_sep = safe_height >= 8
    include_hint = safe_height >= 6
    include_status = safe_height >= 3
    include_all_actions = safe_height >= 4

    chrome_count = (
        (1 if include_sep else 0)
        + (1 if include_status else 0)
        + (num_actions if include_all_actions else 1)
        + (1 if include_hint else 0)
    )
    viewport_height = max(0, safe_height - chrome_count)
    max_scroll = max(0, len(content_lines) - viewport_height)
    clamped = max(0, min(scroll_offset, max_scroll))
    page_step = max(1, viewport_height - 1) if viewport_height > 1 else 1
    visible = content_lines[clamped : clamped + viewport_height]

    footer_rows: list[Text] = []
    if include_sep:
        footer_rows.append(
            Text(_clip_line(separator, safe_width), style="#64748B" if color else "")
        )
    if include_status:
        status_str = _build_overflow_status_line(
            clamped,
            viewport_height,
            len(content_lines),
            exit_text,
            safe_width,
        )
        footer_rows.append(Text(status_str, style="#22D3EE" if color else ""))

    if include_all_actions:
        for idx, (label, _) in enumerate(actions):
            marker = ">" if idx == cursor else " "
            row_txt = _clip_line(f"  {marker} {label}", safe_width)
            footer_rows.append(
                Text(row_txt, style="#22D3EE" if color and idx == cursor else "")
            )
    else:
        row_txt = _clip_line(f"> {actions[cursor][0]}", safe_width)
        footer_rows.append(Text(row_txt, style="#22D3EE" if color else ""))

    if include_hint:
        full_hint = "PgUp/PgDn Scroll | Up/Down Menu | Enter Select | Esc Back | Q Quit"
        short_hint = "PgUp/Dn Scroll | Up/Dn | Enter/Esc/Q"
        hint_str = (
            full_hint
            if len(full_hint) <= safe_width
            else _clip_line(short_hint, safe_width)
        )
        footer_rows.append(Text(hint_str))

    combined_lines = visible + footer_rows[:safe_height]
    out = Text(overflow="fold")
    for i, row in enumerate(combined_lines):
        if i:
            out.append("\n")
        out.append_text(row)

    return out, _ViewportMetrics(
        overflow=True,
        total_content_lines=len(content_lines),
        viewport_height=viewport_height,
        clamped_offset=clamped,
        max_scroll=max_scroll,
        page_step=page_step,
    )


def _layout_result_viewport(
    result: CommandResult,
    actions: tuple[tuple[str, str], ...],
    *,
    cursor: int,
    scroll_offset: int,
    color: bool,
    width: int,
    height: int,
) -> tuple[Text, _ViewportMetrics]:
    body = result_renderable(result, color=color, width=max(1, width))
    return _layout_scrollable_viewport(
        body,
        actions,
        cursor=cursor,
        scroll_offset=scroll_offset,
        color=color,
        width=width,
        height=height,
        default_footer="Up/Down Navigate | Enter Select | Esc Back | Q Quit",
        split_exit_from_body=result,
    )


def render_result_viewport(
    result: CommandResult,
    actions: tuple[tuple[str, str], ...],
    *,
    cursor: int = 0,
    scroll_offset: int = 0,
    color: bool = False,
    width: int = 80,
    height: int = 25,
) -> Text:
    """Render a height-aware result screen with sticky actions and scroll status."""
    rendered, _ = _layout_result_viewport(
        result,
        actions,
        cursor=cursor,
        scroll_offset=scroll_offset,
        color=color,
        width=width,
        height=height,
    )
    return rendered


def render_review_viewport(
    *,
    input_path: str,
    output_path: str,
    color: bool = False,
    width: int = 80,
    height: int = 25,
    scroll_offset: int = 0,
) -> Text:
    """Render a width-wrapping, height-aware review screen for tests and previews."""
    wizard = _NormalizeWizard(
        step="review", input_text=input_path, output_text=output_path
    )
    rendered, _ = _wizard_review_renderable(
        wizard,
        color=color,
        width=width,
        height=height,
        scroll_offset=scroll_offset,
    )
    return rendered


def render_wizard_io(
    *,
    step: Literal["input_path", "output_path"],
    input_text: str = "",
    output_text: str = "",
    color: bool = False,
    width: int = 80,
    cursor_visible: bool = True,
) -> Text:
    """Render the interactive input/output prompt screen."""
    return _wizard_io_renderable(
        _NormalizeWizard(step=step, input_text=input_text, output_text=output_text),
        color=color,
        width=width,
        cursor_visible=cursor_visible,
    )


def render_menu(
    items: tuple[MenuItem, ...] = ROOT_ITEMS,
    *,
    selected: int = 0,
    stream: TextIO | None = None,
    width: int | None = None,
) -> None:
    target = stream if stream is not None else sys.stdout
    Console(file=target, highlight=False, soft_wrap=True).print(
        _menu_renderable(
            items,
            selected=selected,
            stream=target,
            width=width,
            has_toolkits=any(item.action.startswith("toolkit:") for item in items),
        )
    )


def read_key() -> str:
    if os.name == "nt":
        import msvcrt

        key = msvcrt.getwch()
        if key in {"\x00", "\xe0"}:
            return {
                "H": "up",
                "P": "down",
                "G": "home",
                "O": "end",
                "I": "page_up",
                "Q": "page_down",
            }.get(msvcrt.getwch(), "unknown")
        return {
            "\r": "enter",
            "\n": "enter",
            " ": "space",
            "\x03": "interrupt",
            "\x1b": "esc",
            "q": "q",
            "Q": "q",
        }.get(key, "unknown")
    import termios
    import tty

    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    try:
        tty.setraw(fd)
        key = sys.stdin.read(1)
        if key == "\x1b":
            ready, _, _ = select.select([fd], [], [], 0.02)
            if not ready:
                return "esc"
            seq = sys.stdin.read(1)
            if seq == "[":
                ch2 = sys.stdin.read(1)
                if ch2 in {"5", "6"}:
                    tilde_ready, _, _ = select.select([fd], [], [], 0.01)
                    if tilde_ready and sys.stdin.read(1) == "~":
                        return "page_up" if ch2 == "5" else "page_down"
                    return "unknown"
                return {"A": "up", "B": "down", "H": "home", "F": "end"}.get(ch2, "esc")
            return "esc"
        return {
            "\r": "enter",
            "\n": "enter",
            " ": "space",
            "q": "q",
            "Q": "q",
            "\x03": "interrupt",
        }.get(key, "unknown")
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)


@contextmanager
def _raw_stdin_mode() -> Generator[int | None, None, None]:
    """Enter raw mode on POSIX terminals and restore attributes unconditionally."""
    if os.name == "nt":
        yield None
        return
    import termios
    import tty

    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    try:
        tty.setraw(fd)
        yield fd
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)


def _read_posix_raw_event(fd: int) -> tuple[str, str]:
    ch = sys.stdin.read(1)
    if ch == "\x03":
        return ("interrupt", "")
    if ch in {"\r", "\n"}:
        return ("enter", "")
    if ch in {"\x08", "\x7f"}:
        return ("backspace", "")
    if ch == "\x1b":
        ready, _, _ = select.select([fd], [], [], 0.02)
        if not ready:
            return ("esc", "")
        seq = sys.stdin.read(1)
        if seq in {"[", "O"}:
            # Consume CSI/SS3 sequence (arrows, Home/End, bracketed paste markers).
            while True:
                more, _, _ = select.select([fd], [], [], 0.01)
                if not more:
                    break
                tail = sys.stdin.read(1)
                if tail.isalpha() or tail == "~":
                    break
        return ("nav", "")
    if ch.isprintable():
        return ("char", ch)
    return ("unknown", "")


def read_input_event() -> tuple[str, str]:
    """Read a single scoped text-input event without disturbing menu bindings."""
    if os.name == "nt":
        import msvcrt

        ch = msvcrt.getwch()
        if ch in {"\x00", "\xe0"}:
            msvcrt.getwch()
            return ("nav", "")
        if ch == "\x03":
            return ("interrupt", "")
        if ch == "\x1b":
            return ("esc", "")
        if ch in {"\r", "\n"}:
            return ("enter", "")
        if ch in {"\x08", "\x7f"}:
            return ("backspace", "")
        if ch.isprintable():
            chars = [ch]
            while msvcrt.kbhit():
                nxt = msvcrt.getwch()
                if nxt in {"\x00", "\xe0"}:
                    msvcrt.getwch()
                    continue
                if nxt in {"\r", "\n", "\x03", "\x1b", "\x08", "\x7f"}:
                    if hasattr(msvcrt, "ungetwch"):
                        msvcrt.ungetwch(nxt)
                    break
                if nxt.isprintable():
                    chars.append(nxt)
            return ("char", "".join(chars))
        return ("unknown", "")

    with _raw_stdin_mode() as fd:
        assert fd is not None
        return _read_posix_raw_event(fd)


def poll_input_event(
    timeout: float = 0.05, *, fd: int | None = None
) -> tuple[str, str] | None:
    """Poll for a text-input event up to ``timeout`` seconds without busy-waiting."""
    if os.name == "nt":
        import msvcrt

        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            if msvcrt.kbhit():
                return read_input_event()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            time.sleep(min(0.025, remaining))

    target_fd = fd if fd is not None else sys.stdin.fileno()
    buf = getattr(sys.stdin, "buffer", None)
    peek = getattr(buf, "peek", None)
    if callable(peek) and peek(1):
        return _read_posix_raw_event(target_fd)
    ready, _, _ = select.select([target_fd], [], [], max(0.0, timeout))
    if not ready:
        return None
    return _read_posix_raw_event(target_fd)


def _execute_wizard_normalization(
    wizard: _NormalizeWizard, registry: Registry, cwd: Path
) -> None:
    from ustaad.cli import execute_command

    options = NormalizeOptions(
        remove_blank_lines=wizard.remove_blank_lines,
        trim_trailing_whitespace=wizard.trim_trailing_whitespace,
        line_ending=wizard.line_ending,
        dry_run=wizard.dry_run,
    )
    input_arg = str(wizard.resolved_input or clean_interactive_path(wizard.input_text))
    output_arg = str(
        wizard.resolved_output or clean_interactive_path(wizard.output_text)
    )
    request, mode, grants = build_normalize_execution(
        input_arg, output_arg, options, cwd=cwd
    )
    result, _ = execute_command(
        registry,
        "text.normalize",
        request,
        cwd=cwd,
        root=cwd,
        mode=mode,
        grants=grants,
    )
    wizard.result = result
    wizard.result_cursor = 0
    wizard.step = "result"


def _render_fields_screen(
    header: str,
    subheading: str,
    fields: tuple[FieldPrompt, ...],
    values: list[str],
    active_idx: int,
    error: str | None,
    *,
    color: bool,
    width: int,
    cursor_visible: bool,
) -> Text:
    sep = _separator(width)
    out = Text()
    out.append(header, style="bold #22D3EE" if color else None)
    out.append("\n")
    out.append(sep, style="#64748B" if color else None)
    out.append("\n\n")
    out.append(subheading, style="bold #22D3EE" if color else None)
    for idx, field in enumerate(fields):
        active = idx == active_idx
        out.append(f"\n\n{field.label}\n")
        out.append(
            f"> {sanitize_terminal_text(values[idx])}",
            style="#22D3EE" if color and active else None,
        )
        if active and cursor_visible:
            out.append("_", style="bold #22D3EE" if color else None)
    if error:
        out.append("\n\n")
        out.append(
            f"[ERROR] {sanitize_terminal_text(error)}",
            style="#F87171" if color else None,
        )
    out.append("\n\n")
    out.append(sep, style="#64748B" if color else None)
    out.append("\n\nEnter Confirm | Esc Back | Ctrl+C Interrupt")
    return out


class _InteractiveHost:
    """Host bridge exposing shared Live rendering and input loops to workflows."""

    def __init__(
        self,
        *,
        display_fn: Callable[[Text], None],
        reader: Callable[[], str],
        source: TextIO,
        line_reader: Callable[[str], str] | None,
        input_event_reader: Callable[[], tuple[str, str] | None] | None,
        now_fn: Callable[[], float],
        use_live: bool,
        animate_cursor: bool,
        color: bool,
        size_fn: Callable[[], tuple[int, int]],
        cwd: Path,
        registry: Registry,
    ) -> None:
        self._display = display_fn
        self._reader = reader
        self._source = source
        self._line_reader = line_reader
        self._input_event_reader = input_event_reader
        self._now_fn = now_fn
        self._use_live = use_live
        self._animate_cursor = animate_cursor
        self._color = color
        self._size_fn = size_fn
        self._cwd = cwd
        self._registry = registry
        self._toolkit_titles = {t.group: t.title for t in discover_toolkits(registry)}
        self._active_toolkit_title: str | None = None

    def set_active_toolkit(self, title: str | None) -> None:
        """Bind or clear the active toolkit title for result navigation labels."""
        self._active_toolkit_title = title

    def _toolkit_return_label(self, result: CommandResult) -> str:
        if self._active_toolkit_title:
            return f"Back to {self._active_toolkit_title}"
        if result.command_id and "." in result.command_id:
            group = result.command_id.split(".", 1)[0]
            title = self._toolkit_titles.get(group)
            if title:
                return f"Back to {title}"
        return "Back to Toolkit"

    @property
    def color(self) -> bool:
        return self._color

    @property
    def width(self) -> int:
        return self._size_fn()[0]

    @property
    def height(self) -> int:
        return self._size_fn()[1]

    @property
    def cwd(self) -> Path:
        return self._cwd

    def display(self, renderable: Text) -> None:
        self._display(renderable)

    def read_menu_key(self) -> str:
        return self._reader()

    def execute(
        self,
        command_id: str,
        request: object,
        mode: Mode,
        grants: Grants,
    ) -> CommandResult:
        from ustaad.cli import execute_command

        result, _ = execute_command(
            self._registry,
            command_id,
            request,
            cwd=self._cwd,
            root=self._cwd,
            mode=mode,
            grants=grants,
        )
        return result

    def prompt_fields(
        self,
        header: str,
        subheading: str,
        fields: tuple[FieldPrompt, ...],
        *,
        initial: tuple[str, ...] = (),
    ) -> tuple[list[str] | None, ExitCode | None]:
        values = [initial[i] if i < len(initial) else "" for i in range(len(fields))]
        active = 0
        error: str | None = None
        cursor_visible = True
        last_blink = self._now_fn()
        dirty = True
        use_raw_scope = (
            self._use_live
            and self._input_event_reader is None
            and self._line_reader is None
            and self._reader is read_key
        )
        raw_ctx = (
            _raw_stdin_mode() if use_raw_scope else nullcontext(cast(int | None, None))
        )
        with raw_ctx as raw_fd:
            while active < len(fields):
                if dirty:
                    self._display(
                        _render_fields_screen(
                            header,
                            subheading,
                            fields,
                            values,
                            active,
                            error,
                            color=self._color,
                            width=self.width,
                            cursor_visible=(
                                cursor_visible if self._animate_cursor else True
                            ),
                        )
                    )
                    dirty = False
                submitted = False
                if self._line_reader is not None:
                    entered = self._line_reader(fields[active].label)
                    if entered == "\x1b":
                        if active > 0:
                            active -= 1
                            error = None
                            cursor_visible = True
                            last_blink = self._now_fn()
                            dirty = True
                            continue
                        return None, None
                    values[active] = entered
                    submitted = True
                elif self._input_event_reader is None and self._reader is not read_key:
                    line = self._source.readline()
                    if not line:
                        return None, None
                    values[active] = line.rstrip("\r\n")
                    submitted = True
                else:
                    if self._input_event_reader is not None:
                        ev = self._input_event_reader()
                    else:
                        remaining = max(
                            0.0,
                            _CURSOR_BLINK_INTERVAL - (self._now_fn() - last_blink),
                        )
                        ev = poll_input_event(min(0.05, remaining), fd=raw_fd)
                    if ev is None:
                        if self._animate_cursor:
                            now = self._now_fn()
                            if now - last_blink >= _CURSOR_BLINK_INTERVAL:
                                cursor_visible = not cursor_visible
                                last_blink = now
                                dirty = True
                        continue
                    ev_kind, ev_val = ev
                    if ev_kind == "interrupt":
                        return None, ExitCode.USER_INTERRUPTED
                    if ev_kind == "esc":
                        if active > 0:
                            active -= 1
                            error = None
                            cursor_visible = True
                            last_blink = self._now_fn()
                            dirty = True
                            continue
                        return None, None
                    if ev_kind == "backspace":
                        error = None
                        values[active] = values[active][:-1]
                        cursor_visible = True
                        last_blink = self._now_fn()
                        dirty = True
                        continue
                    if ev_kind == "char":
                        error = None
                        values[active] += ev_val
                        cursor_visible = True
                        last_blink = self._now_fn()
                        dirty = True
                        continue
                    if ev_kind == "enter":
                        submitted = True
                    else:
                        continue

                if submitted:
                    validator = fields[active].validate
                    err = (
                        validator(values[active], values[:active])
                        if validator is not None
                        else None
                    )
                    if err is not None:
                        error = err
                        cursor_visible = True
                        last_blink = self._now_fn()
                        dirty = True
                        continue
                    error = None
                    active += 1
                    cursor_visible = True
                    last_blink = self._now_fn()
                    dirty = True
        return values, None

    def run_menu(
        self,
        header: str,
        subheading: str,
        options: tuple[str, ...],
        *,
        body_lines: tuple[str, ...] = (),
        footer: str = "Up/Down Navigate | Enter Select | Esc Back | Q Quit",
        allow_esc_back: bool = True,
    ) -> tuple[int | None, ExitCode | None]:
        cursor = 0
        scroll_offset = 0
        actions = tuple((label, str(idx)) for idx, label in enumerate(options))
        while True:
            cur_width, cur_height = self._size_fn()
            sep = _separator(cur_width)
            body = Text(overflow="fold")
            body.append(header, style="bold #22D3EE" if self._color else None)
            body.append("\n")
            body.append(sep, style="#64748B" if self._color else None)
            body.append("\n\n")
            body.append(subheading, style="bold #22D3EE" if self._color else None)
            if body_lines:
                body.append("\n\n" + "\n".join(body_lines))
            out, metrics = _layout_scrollable_viewport(
                body,
                actions,
                cursor=cursor,
                scroll_offset=scroll_offset,
                color=self._color,
                width=cur_width,
                height=cur_height,
                default_footer=footer,
            )
            scroll_offset = metrics.clamped_offset
            self._display(out)

            key = self._reader()
            if key == "interrupt":
                return None, ExitCode.USER_INTERRUPTED
            if key == "q":
                return None, ExitCode.SUCCESS
            if key == "esc" and allow_esc_back:
                return None, None
            if key == "page_down":
                if metrics.overflow:
                    scroll_offset = min(
                        metrics.max_scroll, scroll_offset + metrics.page_step
                    )
                continue
            if key == "page_up":
                if metrics.overflow:
                    scroll_offset = max(0, scroll_offset - metrics.page_step)
                continue
            if key in {"up", "home", "down", "end"}:
                cursor = {
                    "up": (cursor - 1) % len(options),
                    "down": (cursor + 1) % len(options),
                    "home": 0,
                    "end": len(options) - 1,
                }[key]
                continue
            if key == "enter":
                return cursor, None

    def show_result(
        self, result: CommandResult, repeat_label: str
    ) -> tuple[WorkflowNav | None, ExitCode | None]:
        cursor = 0
        scroll_offset = 0
        actions: tuple[tuple[str, WorkflowNav], ...] = (
            (repeat_label, "repeat"),
            (self._toolkit_return_label(result), "toolkit"),
            ("Back to Main Menu", "root"),
        )
        while True:
            cur_width, cur_height = self._size_fn()
            rendered, metrics = _layout_result_viewport(
                result,
                actions,
                cursor=cursor,
                scroll_offset=scroll_offset,
                color=self._color,
                width=cur_width,
                height=cur_height,
            )
            scroll_offset = metrics.clamped_offset
            self._display(rendered)

            key = self._reader()
            if key == "interrupt":
                return None, ExitCode.USER_INTERRUPTED
            if key == "q":
                return None, ExitCode.SUCCESS
            if key == "esc":
                return "toolkit", None
            if key == "page_down":
                if metrics.overflow:
                    scroll_offset = min(
                        metrics.max_scroll, scroll_offset + metrics.page_step
                    )
                continue
            if key == "page_up":
                if metrics.overflow:
                    scroll_offset = max(0, scroll_offset - metrics.page_step)
                continue
            if key in {"up", "home", "down", "end"}:
                cursor = {
                    "up": (cursor - 1) % len(actions),
                    "down": (cursor + 1) % len(actions),
                    "home": 0,
                    "end": len(actions) - 1,
                }[key]
                continue
            if key == "enter":
                return actions[cursor][1], None


def run_interactive(
    *,
    input_stream: TextIO | None = None,
    output_stream: TextIO | None = None,
    key_reader: Callable[[], str] | None = None,
    line_reader: Callable[[str], str] | None = None,
    input_event_reader: Callable[[], tuple[str, str] | None] | None = None,
    registry: Registry | None = None,
    cwd: Path | None = None,
    clock: Callable[[], float] | None = None,
    terminal_size: tuple[int, int] | Callable[[], tuple[int, int]] | None = None,
) -> ExitCode:
    """Run the interactive toolkit menu and guided normalization workflow."""
    source = input_stream if input_stream is not None else sys.stdin
    target = output_stream if output_stream is not None else sys.stdout
    if (
        key_reader is None
        and input_event_reader is None
        and not (
            getattr(source, "isatty", lambda: False)()
            and getattr(target, "isatty", lambda: False)()
        )
    ):
        render_usage_error(
            "Interactive mode requires an interactive terminal.", stream=sys.stderr
        )
        return ExitCode.INPUT_ERROR

    active_registry = (
        registry if registry is not None else Registry(registered_descriptors())
    )
    toolkits = discover_toolkits(active_registry)
    toolkit_map = {t.group: t for t in toolkits}
    root_items = _root_items(toolkits)
    work_dir = cwd if cwd is not None else Path.cwd()
    reader = key_reader or read_key
    now_fn = clock if clock is not None else time.monotonic
    selected = 0
    sub_selected = 0
    view = "root"
    wizard = _NormalizeWizard()
    color_enabled = _color(target)

    def _display(
        live: Live,
        console: Console,
        renderable: Text,
        *,
        use_live: bool,
    ) -> None:
        if use_live:
            live.update(renderable, refresh=True)
        else:
            target.write(renderable.plain + "\n")

    try:
        console = Console(file=target, highlight=False, soft_wrap=False)
        use_live = (
            key_reader is None
            and line_reader is None
            and input_event_reader is None
            and console.is_terminal
        )
        animate_cursor = use_live or clock is not None
        if callable(terminal_size):
            size_fn = terminal_size
        elif terminal_size is not None:
            fixed_size = terminal_size

            def _fixed_size() -> tuple[int, int]:
                return fixed_size

            size_fn = _fixed_size
        else:

            def _console_size() -> tuple[int, int]:
                return (console.size.width, console.size.height)

            size_fn = _console_size
        host = _InteractiveHost(
            display_fn=lambda r: _display(live, console, r, use_live=use_live),
            reader=reader,
            source=source,
            line_reader=line_reader,
            input_event_reader=input_event_reader,
            now_fn=now_fn,
            use_live=use_live,
            animate_cursor=animate_cursor,
            color=color_enabled,
            size_fn=size_fn,
            cwd=work_dir,
            registry=active_registry,
        )
        with Live(
            _menu_renderable(
                root_items,
                selected=selected,
                stream=target,
                width=size_fn()[0],
                has_toolkits=bool(toolkits),
            ),
            console=console,
            auto_refresh=False,
            transient=True,
        ) as live:
            while True:
                width = size_fn()[0]
                if view == "help":
                    _display(
                        live,
                        console,
                        interactive_help_renderable(
                            color=color_enabled,
                            width=width,
                            registry=active_registry,
                        ),
                        use_live=use_live,
                    )
                    key = reader()
                    if key in {"enter", "esc", "q", "interrupt"}:
                        if key == "interrupt":
                            return ExitCode.USER_INTERRUPTED
                        if key == "q":
                            return ExitCode.SUCCESS
                        view = "root"
                    continue

                if view == "about":
                    about = (
                        f"USTAAD / ABOUT\n\nUstaad — Developer Productivity Toolkit\n\n"
                        f"Version: {__version__}\n\n"
                        "Offline-first developer productivity toolkit.\n\n"
                        "Built for developers. Designed for everyday use.\n\n"
                        "Esc Back | Q Quit"
                    )
                    _display(live, console, Text(about), use_live=use_live)
                    key = reader()
                    if key in {"q", "esc", "interrupt"}:
                        if key == "interrupt":
                            return ExitCode.USER_INTERRUPTED
                        if key == "q":
                            return ExitCode.SUCCESS
                        view = "root"
                    continue

                if view.startswith("toolkit:"):
                    group = view.split(":", 1)[1]
                    toolkit = toolkit_map[group]
                    sub_items = (
                        *(
                            MenuItem(cmd.label, f"command:{cmd.id}")
                            for cmd in toolkit.commands
                        ),
                        MenuItem("Back to Main Menu", "back"),
                    )
                    _display(
                        live,
                        console,
                        _toolkit_renderable(
                            toolkit,
                            sub_items,
                            selected=sub_selected,
                            color=color_enabled,
                            width=width,
                        ),
                        use_live=use_live,
                    )
                    key = reader()
                    if key == "interrupt":
                        return ExitCode.USER_INTERRUPTED
                    if key == "q":
                        return ExitCode.SUCCESS
                    if key == "esc":
                        view = "root"
                        continue
                    if key in {"up", "home", "down", "end"}:
                        sub_selected = {
                            "up": (sub_selected - 1) % len(sub_items),
                            "down": (sub_selected + 1) % len(sub_items),
                            "home": 0,
                            "end": len(sub_items) - 1,
                        }[key]
                        continue
                    if key != "enter":
                        continue
                    chosen = sub_items[sub_selected].action
                    if chosen == "back":
                        view = "root"
                    elif chosen == "command:text.normalize":
                        wizard = _NormalizeWizard()
                        view = "wizard:text.normalize"
                    elif (
                        chosen in WORKFLOW_DISPATCH
                        or chosen in MARKDOWN_WORKFLOW_DISPATCH
                        or chosen in JSON_WORKFLOW_DISPATCH
                        or chosen in LOG_WORKFLOW_DISPATCH
                        or chosen in CODE_WORKFLOW_DISPATCH
                        or chosen in FILES_WORKFLOW_DISPATCH
                        or chosen in GIT_WORKFLOW_DISPATCH
                        or chosen in PROJECT_WORKFLOW_DISPATCH
                        or chosen in ENV_WORKFLOW_DISPATCH
                        or chosen in SNAPSHOT_WORKFLOW_DISPATCH
                        or chosen in CSV_WORKFLOW_DISPATCH
                        or chosen in DEBUG_WORKFLOW_DISPATCH
                        or chosen in SYSTEM_WORKFLOW_DISPATCH
                        or chosen in CLEANUP_WORKFLOW_DISPATCH
                        or chosen in SECRETS_WORKFLOW_DISPATCH
                        or chosen in DEPENDENCY_WORKFLOW_DISPATCH
                        or chosen in API_WORKFLOW_DISPATCH
                        or chosen in SCAFFOLD_WORKFLOW_DISPATCH
                        or chosen in WORKFLOW_WORKFLOW_DISPATCH
                    ):
                        dispatch_table = {
                            **WORKFLOW_DISPATCH,
                            **MARKDOWN_WORKFLOW_DISPATCH,
                            **JSON_WORKFLOW_DISPATCH,
                            **LOG_WORKFLOW_DISPATCH,
                            **CODE_WORKFLOW_DISPATCH,
                            **FILES_WORKFLOW_DISPATCH,
                            **GIT_WORKFLOW_DISPATCH,
                            **PROJECT_WORKFLOW_DISPATCH,
                            **ENV_WORKFLOW_DISPATCH,
                            **SNAPSHOT_WORKFLOW_DISPATCH,
                            **CSV_WORKFLOW_DISPATCH,
                            **DEBUG_WORKFLOW_DISPATCH,
                            **SYSTEM_WORKFLOW_DISPATCH,
                            **CLEANUP_WORKFLOW_DISPATCH,
                            **SECRETS_WORKFLOW_DISPATCH,
                            **DEPENDENCY_WORKFLOW_DISPATCH,
                            **API_WORKFLOW_DISPATCH,
                            **SCAFFOLD_WORKFLOW_DISPATCH,
                            **WORKFLOW_WORKFLOW_DISPATCH,
                        }
                        host.set_active_toolkit(toolkit.title)
                        try:
                            nav, exit_code = dispatch_table[chosen](host)
                        finally:
                            host.set_active_toolkit(None)
                        if exit_code is not None:
                            return exit_code
                        view = "root" if nav == "root" else f"toolkit:{group}"
                    continue

                if view == "wizard:text.normalize":
                    if wizard.step in {"input_path", "output_path"}:
                        cursor_visible = True
                        last_blink = now_fn()
                        dirty = True
                        use_raw_scope = (
                            use_live
                            and input_event_reader is None
                            and line_reader is None
                            and key_reader is None
                        )
                        raw_ctx = (
                            _raw_stdin_mode()
                            if use_raw_scope
                            else nullcontext(cast(int | None, None))
                        )
                        with raw_ctx as raw_fd:
                            while view == "wizard:text.normalize" and wizard.step in {
                                "input_path",
                                "output_path",
                            }:
                                if dirty:
                                    _display(
                                        live,
                                        console,
                                        _wizard_io_renderable(
                                            wizard,
                                            color=color_enabled,
                                            width=width,
                                            cursor_visible=(
                                                cursor_visible
                                                if animate_cursor
                                                else True
                                            ),
                                        ),
                                        use_live=use_live,
                                    )
                                    dirty = False
                                submitted = False
                                if line_reader is not None:
                                    entered = line_reader(wizard.step)
                                    if entered == "\x1b":
                                        if wizard.step == "output_path":
                                            wizard.step = "input_path"
                                            wizard.error = None
                                            cursor_visible = True
                                            last_blink = now_fn()
                                            dirty = True
                                            continue
                                        view = "toolkit:text"
                                        break
                                    if wizard.step == "input_path":
                                        wizard.input_text = entered
                                    else:
                                        wizard.output_text = entered
                                    submitted = True
                                elif (
                                    input_event_reader is None
                                    and key_reader is not None
                                ):
                                    line = source.readline()
                                    if not line:
                                        view = "toolkit:text"
                                        break
                                    entered = line.rstrip("\r\n")
                                    if wizard.step == "input_path":
                                        wizard.input_text = entered
                                    else:
                                        wizard.output_text = entered
                                    submitted = True
                                else:
                                    if input_event_reader is not None:
                                        ev = input_event_reader()
                                    else:
                                        remaining = max(
                                            0.0,
                                            _CURSOR_BLINK_INTERVAL
                                            - (now_fn() - last_blink),
                                        )
                                        ev = poll_input_event(
                                            min(0.05, remaining), fd=raw_fd
                                        )
                                    if ev is None:
                                        if animate_cursor:
                                            now = now_fn()
                                            if (
                                                now - last_blink
                                                >= _CURSOR_BLINK_INTERVAL
                                            ):
                                                cursor_visible = not cursor_visible
                                                last_blink = now
                                                dirty = True
                                        continue
                                    ev_kind, ev_val = ev
                                    if ev_kind == "interrupt":
                                        return ExitCode.USER_INTERRUPTED
                                    if ev_kind == "esc":
                                        if wizard.step == "output_path":
                                            wizard.step = "input_path"
                                            wizard.error = None
                                            cursor_visible = True
                                            last_blink = now_fn()
                                            dirty = True
                                            continue
                                        view = "toolkit:text"
                                        break
                                    if ev_kind == "backspace":
                                        wizard.error = None
                                        if wizard.step == "input_path":
                                            wizard.input_text = wizard.input_text[:-1]
                                        else:
                                            wizard.output_text = wizard.output_text[:-1]
                                        cursor_visible = True
                                        last_blink = now_fn()
                                        dirty = True
                                        continue
                                    if ev_kind == "char":
                                        wizard.error = None
                                        if wizard.step == "input_path":
                                            wizard.input_text += ev_val
                                        else:
                                            wizard.output_text += ev_val
                                        cursor_visible = True
                                        last_blink = now_fn()
                                        dirty = True
                                        continue
                                    if ev_kind == "enter":
                                        submitted = True
                                    else:
                                        continue

                                if submitted:
                                    if wizard.step == "input_path":
                                        cleaned_in = clean_interactive_path(
                                            wizard.input_text
                                        )
                                        resolved_in, err = preflight_input_path(
                                            cleaned_in, work_dir
                                        )
                                        if err is not None:
                                            wizard.error = err
                                            cursor_visible = True
                                            last_blink = now_fn()
                                            dirty = True
                                            continue
                                        wizard.resolved_input = resolved_in
                                        wizard.error = None
                                        wizard.step = "output_path"
                                        cursor_visible = True
                                        last_blink = now_fn()
                                        dirty = True
                                    else:
                                        cleaned_in = clean_interactive_path(
                                            wizard.input_text
                                        )
                                        cleaned_out = clean_interactive_path(
                                            wizard.output_text
                                        )
                                        resolved_out, err = preflight_output_path(
                                            cleaned_out, cleaned_in, work_dir
                                        )
                                        if err is not None:
                                            wizard.error = err
                                            cursor_visible = True
                                            last_blink = now_fn()
                                            dirty = True
                                            continue
                                        wizard.resolved_output = resolved_out
                                        wizard.error = None
                                        wizard.option_cursor = 0
                                        wizard.step = "options"
                        continue

                    if wizard.step == "options":
                        _display(
                            live,
                            console,
                            _wizard_options_renderable(
                                wizard, color=color_enabled, width=width
                            ),
                            use_live=use_live,
                        )
                        key = reader()
                        if key == "interrupt":
                            return ExitCode.USER_INTERRUPTED
                        if key == "q":
                            return ExitCode.SUCCESS
                        if key == "esc":
                            wizard.error = None
                            wizard.step = "output_path"
                            continue
                        if key in {"up", "home", "down", "end"}:
                            wizard.option_cursor = {
                                "up": (wizard.option_cursor - 1) % 8,
                                "down": (wizard.option_cursor + 1) % 8,
                                "home": 0,
                                "end": 7,
                            }[key]
                            continue
                        if key not in {"enter", "space"}:
                            continue
                        wizard.error = None
                        idx = wizard.option_cursor
                        if idx == 0:
                            wizard.remove_blank_lines = not wizard.remove_blank_lines
                        elif idx == 1:
                            wizard.trim_trailing_whitespace = (
                                not wizard.trim_trailing_whitespace
                            )
                        elif idx == 2:
                            wizard.line_ending = "preserve"
                        elif idx == 3:
                            wizard.line_ending = "lf"
                        elif idx == 4:
                            wizard.line_ending = "crlf"
                        elif idx == 5:
                            wizard.dry_run = not wizard.dry_run
                        elif idx == 6:
                            opts = NormalizeOptions(
                                remove_blank_lines=wizard.remove_blank_lines,
                                trim_trailing_whitespace=wizard.trim_trailing_whitespace,
                                line_ending=wizard.line_ending,
                                dry_run=wizard.dry_run,
                            )
                            if not opts.has_effective_operation():
                                wizard.error = (
                                    "Select at least one normalization option "
                                    "or target line ending."
                                )
                            else:
                                wizard.review_cursor = 0
                                wizard.step = "review"
                        elif idx == 7:
                            wizard.step = "output_path"
                        continue

                    if wizard.step == "review":
                        review_scroll = 0
                        while (
                            view == "wizard:text.normalize" and wizard.step == "review"
                        ):
                            cur_width, cur_height = size_fn()
                            rendered_rev, rev_metrics = _wizard_review_renderable(
                                wizard,
                                color=color_enabled,
                                width=cur_width,
                                height=cur_height,
                                scroll_offset=review_scroll,
                            )
                            review_scroll = rev_metrics.clamped_offset
                            _display(
                                live,
                                console,
                                rendered_rev,
                                use_live=use_live,
                            )
                            key = reader()
                            if key == "interrupt":
                                return ExitCode.USER_INTERRUPTED
                            if key == "q":
                                return ExitCode.SUCCESS
                            if key == "esc":
                                wizard.step = "options"
                                break
                            if key == "page_down":
                                if rev_metrics.overflow:
                                    review_scroll = min(
                                        rev_metrics.max_scroll,
                                        review_scroll + rev_metrics.page_step,
                                    )
                                continue
                            if key == "page_up":
                                if rev_metrics.overflow:
                                    review_scroll = max(
                                        0, review_scroll - rev_metrics.page_step
                                    )
                                continue
                            if key in {"up", "home", "down", "end"}:
                                wizard.review_cursor = {
                                    "up": (wizard.review_cursor - 1) % 3,
                                    "down": (wizard.review_cursor + 1) % 3,
                                    "home": 0,
                                    "end": 2,
                                }[key]
                                continue
                            if key != "enter":
                                continue
                            if wizard.review_cursor == 0:
                                _execute_wizard_normalization(
                                    wizard, active_registry, work_dir
                                )
                            elif wizard.review_cursor == 1:
                                wizard.step = "options"
                            else:
                                view = "toolkit:text"
                        continue

                    if wizard.step == "result":
                        assert wizard.result is not None
                        host.set_active_toolkit("Text Toolkit")
                        try:
                            nav, exit_code = host.show_result(
                                wizard.result, "Normalize another file"
                            )
                        finally:
                            host.set_active_toolkit(None)
                        if exit_code is not None:
                            return exit_code
                        if nav == "repeat":
                            wizard = _NormalizeWizard()
                        elif nav == "root":
                            view = "root"
                        else:
                            view = "toolkit:text"
                        continue

                _display(
                    live,
                    console,
                    _menu_renderable(
                        root_items,
                        selected=selected,
                        stream=target,
                        width=width,
                        has_toolkits=bool(toolkits),
                    ),
                    use_live=use_live,
                )
                key = reader()
                if key in {"q", "esc", "interrupt"}:
                    return (
                        ExitCode.USER_INTERRUPTED
                        if key == "interrupt"
                        else ExitCode.SUCCESS
                    )
                if key in {"up", "home", "down", "end"}:
                    selected = {
                        "up": (selected - 1) % len(root_items),
                        "down": (selected + 1) % len(root_items),
                        "home": 0,
                        "end": len(root_items) - 1,
                    }[key]
                    continue
                if key != "enter":
                    continue
                action = root_items[selected].action
                if action == "exit":
                    return ExitCode.SUCCESS
                if action == "about":
                    view = "about"
                elif action == "help":
                    view = "help"
                elif action.startswith("toolkit:"):
                    sub_selected = 0
                    view = action
    except KeyboardInterrupt:
        return ExitCode.USER_INTERRUPTED
