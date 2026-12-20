"""Human-readable rendering of the shared :class:`CommandResult` contract."""

from __future__ import annotations

import os
import sys
from typing import Any, TextIO

from rich.console import Console
from rich.text import Text

from ustaad.core.contracts import CommandResult
from ustaad.core.protection import RedactionPolicy, sanitize_terminal_text
from ustaad.core.reporting import DEFAULT_POLICY, envelope, resolve_exit, status

COLORS = {
    "success": "#4ADE80",
    "warning": "#FBBF24",
    "error": "#F87171",
    "info": "#22D3EE",
    "preview": "#FBBF24",
    "partial": "#FBBF24",
}

_SECTION_HEADINGS = frozenset({"SUMMARY", "OUTPUT", "PLANNED OUTPUT", "SUGGESTION"})


def _safe(value: object) -> str:
    return sanitize_terminal_text(str(value))


def _color(stream: TextIO) -> bool:
    return os.environ.get("NO_COLOR") is None and bool(
        getattr(stream, "isatty", lambda: False)()
    )


def render_result_text(
    result: CommandResult,
    *,
    width: int = 80,
    policy: RedactionPolicy = DEFAULT_POLICY,
) -> str:
    """Return deterministic, ANSI-free human output for a command result."""
    data: dict[str, Any] = envelope(result, policy)
    state = status(result)
    display_state = (
        "warning"
        if state == "success"
        and (
            data["warnings"]
            or any(f["severity"] == "warning" for f in data["findings"])
        )
        else state
    )
    command = data.get("command_id") or "USTAAD"
    heading = _safe(command).replace(".", " ").upper()
    separator = "-" * min(56, max(20, width))
    lines = [f"USTAAD / {heading}", separator, ""]
    labels = {
        "success": "SUCCESS",
        "preview": "DRY RUN",
        "partial": "PARTIAL SUCCESS",
        "validation_failed": "VALIDATION_FAILED",
        "usage_error": "ERROR",
        "input_error": "ERROR",
        "refused": "ERROR",
        "external_failure": "ERROR",
        "interrupted": "WARNING",
    }
    label = labels.get(display_state, display_state.upper())
    headline = (
        _safe(result.message) if result.message else f"{data['summary'].capitalize()}."
    )
    lines.append(f"[{label}] {headline}")
    if state not in {"success", "preview"}:
        lines.append(f"Status: {state}")
    elif display_state == "warning":
        lines[-1] = "[SUCCESS] Completed with warnings."
    lines.append("")

    if result.summary_items:
        lines.extend(["SUMMARY", ""])
        safe_pairs = [(_safe(lbl), _safe(val)) for lbl, val in result.summary_items]
        label_width = max(22, max(len(lbl) for lbl, _ in safe_pairs) + 2)
        for item_label, item_value in safe_pairs:
            lines.append(f"  {item_label:<{label_width}}{item_value:>9}")
    else:
        outcomes = data["results"]
        if outcomes:
            lines.append(f"  Items              {len(outcomes)}")
            committed = sum(item["state"] == "committed" for item in outcomes)
            if committed:
                lines.append(f"  Committed           {committed}")

    for item in data["skipped"]:
        lines.append(
            f"  Skipped             {_safe(item['item'])}: {_safe(item['reason'])}"
        )

    for section_title, section_lines in result.sections:
        if lines[-1] != "":
            lines.append("")
        lines.extend([_safe(section_title), ""])
        lines.extend(f"  {_safe(line)}" for line in section_lines)

    if result.outputs:
        output_heading = "PLANNED OUTPUT" if state == "preview" else "OUTPUT"
        if lines[-1] != "":
            lines.append("")
        lines.extend([output_heading, ""])
        lines.extend(f"  {_safe(path)}" for path in result.outputs)

    if data["warnings"]:
        if lines[-1] != "":
            lines.append("")
        lines.append("WARNINGS")
        lines.extend(f"  {_safe(w)}" for w in data["warnings"])
    if data["errors"]:
        if lines[-1] != "":
            lines.append("")
        lines.append("ERRORS")
        lines.extend(f"  {e['code']}: {_safe(e['kind'])}" for e in data["errors"])
    if result.notes:
        if state in {"success", "preview"}:
            if state == "success":
                if lines[-1] != "":
                    lines.append("")
                lines.extend(_safe(note) for note in result.notes)
        else:
            if lines[-1] != "":
                lines.append("")
            lines.append("SUGGESTION")
            lines.extend(f"  {_safe(note)}" for note in result.notes)
    if state == "preview":
        lines.extend(["", "No files were created or modified."])
    lines.extend(["", f"Exit code: {int(resolve_exit(result))}"])
    return "\n".join(lines)


def result_renderable(
    result: CommandResult, *, color: bool = False, width: int = 80
) -> Text:
    """Build a Rich Text representation matching ``render_result_text``."""
    text = render_result_text(result, width=width)
    output = Text()
    if not color:
        output.append(text)
        return output
    state = status(result)
    display_state = (
        "warning"
        if state == "success"
        and (result.warnings or any(f.severity == "warning" for f in result.findings))
        else state
    )
    status_style = COLORS.get(display_state, COLORS["info"])
    error_prefixes = tuple(f"[{tag}]" for tag in ("ERROR", "VALIDATION_FAILED"))
    section_headings = _SECTION_HEADINGS | {
        _safe(title) for title, _ in result.sections
    }
    lines = text.splitlines()
    in_diff = False
    for index, line in enumerate(lines):
        if index:
            output.append("\n")
        if line in section_headings:
            in_diff = line == "DIFF"
            output.append(line, style="bold #22D3EE")
        elif line.startswith("["):
            line_style = (
                COLORS["error"] if line.startswith(error_prefixes) else status_style
            )
            output.append(line, style=line_style)
        elif line in {"WARNINGS", "ERRORS"}:
            in_diff = False
            output.append(line, style=COLORS["warning"])
        elif line.startswith("USTAAD /"):
            in_diff = False
            output.append(line, style="bold #22D3EE")
        elif line.startswith("Exit code"):
            in_diff = False
            output.append(line, style="dim")
        elif line and set(line) == {"-"}:
            output.append(line, style="#64748B")
        elif in_diff and line.startswith("  @@ "):
            output.append(line, style="#22D3EE")
        elif in_diff and line.startswith("  +") and not line.startswith("  +++ "):
            output.append(line, style=COLORS["success"])
        elif in_diff and line.startswith("  -") and not line.startswith("  --- "):
            output.append(line, style=COLORS["error"])
        else:
            output.append(line)
    return output


def render_result(
    result: CommandResult, *, stream: TextIO | None = None, width: int | None = None
) -> None:
    """Render a result with semantic Rich labels and safe literal values."""
    target = stream if stream is not None else sys.stdout
    console = Console(file=target, highlight=False, soft_wrap=True)
    effective_width = width or console.width
    if not _color(target):
        target.write(render_result_text(result, width=effective_width))
        return
    console.print(result_renderable(result, color=True, width=effective_width))


def render_success(
    result: CommandResult, *, stream: TextIO | None = None, width: int | None = None
) -> None:
    render_result(result, stream=stream, width=width)


def render_warning(
    result: CommandResult, *, stream: TextIO | None = None, width: int | None = None
) -> None:
    render_result(result, stream=stream, width=width)


def render_error(
    result: CommandResult, *, stream: TextIO | None = None, width: int | None = None
) -> None:
    render_result(result, stream=stream, width=width)


def render_info(
    result: CommandResult, *, stream: TextIO | None = None, width: int | None = None
) -> None:
    render_result(result, stream=stream, width=width)


def render_dry_run(
    result: CommandResult, *, stream: TextIO | None = None, width: int | None = None
) -> None:
    render_result(result, stream=stream, width=width)


def render_partial(
    result: CommandResult, *, stream: TextIO | None = None, width: int | None = None
) -> None:
    render_result(result, stream=stream, width=width)


def render_usage_error(
    message: str, *, unknown_command: bool = False, stream: TextIO | None = None
) -> None:
    """Render a parser usage error to diagnostics without changing its exit code."""
    target = stream if stream is not None else sys.stderr
    title = "Unknown command" if unknown_command else "Invalid option"
    suggestion = (
        "Run ustaad --help to view available commands."
        if unknown_command
        else "Run ustaad --help to view available options."
    )
    lines = [
        "[ERROR] " + title,
        "",
        "  " + _safe(message),
        "",
        "SUGGESTION",
        "  " + suggestion,
        "",
        "Exit code: 2",
    ]
    if _color(target):
        console = Console(file=target, highlight=False, soft_wrap=True)
        console.print(Text(lines[0], style="bold #F87171"))
        for line in lines[1:]:
            if line == "SUGGESTION":
                console.print(Text(line, style="bold #22D3EE"))
            elif line == "Exit code: 2":
                console.print(Text(line, style="dim"))
            else:
                console.print(line)
    else:
        target.write("\n".join(lines) + "\n")
