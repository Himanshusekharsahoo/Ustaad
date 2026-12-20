"""Markdown Table of Contents generation and optional export utility engine."""

from __future__ import annotations

from dataclasses import dataclass

from ustaad.core.contracts import CommandResult, ExecutionContext, Outcome
from ustaad.core.protection import terminal_text
from ustaad.exit_codes import ExitCode
from ustaad.utilities.markdown._common import (
    MarkdownHeading,
    Refused,
    TextCommandFailure,
    error_result,
    execute_safe_write,
    format_byte_size,
    map_refused,
    parse_markdown,
    read_input_safe,
    validate_input_path,
    validate_output_path,
)


@dataclass(frozen=True)
class MarkdownTocRequest:
    """Validated request shape for ``md.toc``."""

    input_path: str
    min_level: int = 1
    max_level: int = 6
    output_path: str | None = None
    dry_run: bool = False


def ensure_markdown_toc_request(data: object) -> MarkdownTocRequest:
    """Validate incoming request object for ``md.toc``."""
    if not isinstance(data, MarkdownTocRequest):
        raise ValueError("markdown toc request")
    return data


def _validate_toc_options(request: MarkdownTocRequest) -> None:
    if (
        isinstance(request.min_level, bool)
        or isinstance(request.max_level, bool)
        or not (1 <= request.min_level <= 6)
        or not (1 <= request.max_level <= 6)
        or request.min_level > request.max_level
    ):
        raise TextCommandFailure(
            ExitCode.USAGE_ERROR,
            "invalid-heading-range",
            "Heading levels must be integers between 1 and 6 "
            "with min-level <= max-level.",
        )
    if request.dry_run and not request.output_path:
        raise TextCommandFailure(
            ExitCode.USAGE_ERROR,
            "missing-output",
            "--dry-run requires --output when exporting a table of contents.",
        )


def _escape_md_label(label: str) -> str:
    return label.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")


def build_toc_markdown(
    headings: tuple[MarkdownHeading, ...],
    *,
    min_level: int = 1,
    max_level: int = 6,
) -> tuple[str, tuple[MarkdownHeading, ...]]:
    """Build deterministic hierarchical Markdown TOC and filtered heading tuple."""
    selected = tuple(h for h in headings if min_level <= h.level <= max_level)
    if not selected:
        return "", ()
    base_level = min(h.level for h in selected)
    lines = [
        f"{'  ' * (h.level - base_level)}"
        f"- [{_escape_md_label(h.text or h.anchor)}](#{h.anchor})"
        for h in selected
    ]
    return "\n".join(lines) + "\n", selected


def run_markdown_toc(data: object, ctx: ExecutionContext) -> CommandResult:
    """Execute ``md.toc`` (read-only display or safe export to a new file)."""
    request = ensure_markdown_toc_request(data)
    try:
        _validate_toc_options(request)
        input_facts = validate_input_path(request.input_path, ctx)
        raw_bytes = read_input_safe(input_facts, ctx)
        parsed = parse_markdown(raw_bytes)
        toc_text, selected = build_toc_markdown(
            parsed.headings,
            min_level=request.min_level,
            max_level=request.max_level,
        )

        toc_display_lines = (
            tuple(terminal_text(line) for line in toc_text.splitlines())
            if toc_text
            else ("(No headings matched the requested level range.)",)
        )
        json_headings = [
            {
                "level": h.level,
                "text": terminal_text(h.text),
                "anchor": terminal_text(h.anchor),
                "line": h.line,
                "style": h.style,
            }
            for h in selected
        ]
        summary = (
            ("Min level", str(request.min_level)),
            ("Max level", str(request.max_level)),
            ("Total headings", str(len(parsed.headings))),
            ("Included headings", str(len(selected))),
            ("TOC size", format_byte_size(len(toc_text.encode("utf-8")))),
        )
        json_data: tuple[tuple[str, object], ...] = (
            ("file", str(input_facts.path)),
            ("min_level", request.min_level),
            ("max_level", request.max_level),
            ("total_headings", len(parsed.headings)),
            ("included_headings", len(selected)),
            ("toc_markdown", terminal_text(toc_text)),
            ("headings", json_headings),
            *(
                (("output", request.output_path),)
                if request.output_path is not None
                else ()
            ),
        )

        if request.output_path is None:
            msg = (
                f"Generated table of contents ({len(selected)} heading(s))."
                if selected
                else "No headings matched the specified level range."
            )
            return CommandResult(
                ctx.command_id,
                results=(Outcome(0, "input", "read"),),
                message=msg,
                summary_items=summary,
                sections=(("TABLE OF CONTENTS", toc_display_lines),),
                notes=("Input file inspected read-only.",),
                data=json_data,
            )

        output_facts = validate_output_path(request.output_path, ctx, input_facts)
        output_bytes = toc_text.encode("utf-8")
        return execute_safe_write(
            ctx,
            output_facts,
            output_bytes,
            dry_run=request.dry_run,
            summary_items=summary,
            sections=(("TABLE OF CONTENTS", toc_display_lines),),
            message_dry_run="Dry-run preview completed.",
            message_success=f"Table of contents exported ({len(selected)} heading(s)).",
            notes=("Original input file preserved.",),
            data=json_data,
        )
    except TextCommandFailure as failure:
        return error_result(ctx, failure)
    except Refused as exc:
        return error_result(ctx, map_refused(exc))
