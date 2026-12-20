"""Parser-informed conservative Markdown cleanup utility engine."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from ustaad.core.contracts import CommandResult, ExecutionContext
from ustaad.exit_codes import ExitCode
from ustaad.utilities.markdown._common import (
    Refused,
    TextCommandFailure,
    encode_utf8_with_bom,
    error_result,
    execute_safe_write,
    format_byte_size,
    map_refused,
    parse_markdown,
    read_input_safe,
    validate_input_path,
    validate_output_path,
)

LineEnding = Literal["preserve", "lf", "crlf"]
_VALID_LINE_ENDINGS = frozenset({"preserve", "lf", "crlf"})


@dataclass(frozen=True)
class MarkdownCleanOptions:
    """Explicit cleanup options for ``md.clean``."""

    trim_trailing_whitespace: bool = False
    collapse_blank_lines: bool = False
    line_ending: LineEnding = "preserve"
    dry_run: bool = False

    def has_effective_operation(self) -> bool:
        """Return True only when at least one transformation was requested."""
        return (
            self.trim_trailing_whitespace
            or self.collapse_blank_lines
            or self.line_ending != "preserve"
        )


@dataclass(frozen=True)
class MarkdownCleanRequest:
    """Validated request shape for ``md.clean``."""

    input_path: str
    output_path: str
    options: MarkdownCleanOptions


@dataclass(frozen=True)
class MarkdownCleanStats:
    """Exact transformation statistics for a cleaned Markdown document."""

    original_lines: int
    output_lines: int
    trailing_ws_trimmed: int
    blank_lines_collapsed: int
    line_endings_changed: int
    hard_breaks_preserved: int
    protected_lines_skipped: int
    skipped_transformations: int
    has_bom: bool


def ensure_markdown_clean_request(data: object) -> MarkdownCleanRequest:
    """Validate incoming request object for ``md.clean``."""
    if not isinstance(data, MarkdownCleanRequest):
        raise ValueError("markdown clean request")
    return data


def _validate_clean_options(options: MarkdownCleanOptions) -> None:
    if options.line_ending not in _VALID_LINE_ENDINGS:
        raise TextCommandFailure(
            ExitCode.USAGE_ERROR,
            "invalid-line-ending",
            f"Unsupported line-ending mode '{options.line_ending}'. "
            "Use preserve, lf, or crlf.",
        )
    if not options.has_effective_operation():
        raise TextCommandFailure(
            ExitCode.USAGE_ERROR,
            "no-operation-selected",
            "No Markdown cleanup operation selected.",
            note=(
                "Enable --trim-trailing-whitespace, --collapse-blank-lines, "
                "or --line-ending lf|crlf."
            ),
        )


def clean_markdown_bytes(
    raw_bytes: bytes, options: MarkdownCleanOptions
) -> tuple[bytes, MarkdownCleanStats]:
    """Conservatively clean Markdown bytes while protecting structural contexts."""
    _validate_clean_options(options)
    parsed = parse_markdown(raw_bytes)
    lines = parsed.lines
    protected = parsed.protected_lines
    hardbreaks = parsed.hardbreak_lines

    out_chunks: list[str] = []
    out_line_count = 0
    trailing_trimmed = 0
    blank_collapsed = 0
    eol_changed = 0
    hardbreaks_preserved = 0
    protected_skipped = 0

    unprotected_blank_run = 0
    protected_blank_run = 0

    for idx, (content, eol) in enumerate(lines):
        is_protected = idx in protected
        is_blank = content.strip(" \t") == ""

        if is_protected:
            unprotected_blank_run = 0
            if is_blank:
                protected_blank_run += 1
                if options.collapse_blank_lines and protected_blank_run > 1:
                    protected_skipped += 1
            else:
                protected_blank_run = 0
        else:
            protected_blank_run = 0
            if is_blank:
                unprotected_blank_run += 1
                if options.collapse_blank_lines and unprotected_blank_run > 1:
                    blank_collapsed += 1
                    continue
            else:
                unprotected_blank_run = 0

        new_content = content
        if options.trim_trailing_whitespace:
            stripped = content.rstrip(" \t")
            if stripped != content:
                if is_protected:
                    protected_skipped += 1
                elif idx in hardbreaks:
                    hardbreaks_preserved += 1
                else:
                    new_content = stripped
                    trailing_trimmed += 1

        new_eol = eol
        if eol and options.line_ending != "preserve":
            target_eol = "\n" if options.line_ending == "lf" else "\r\n"
            if eol != target_eol:
                eol_changed += 1
            new_eol = target_eol

        out_chunks.append(new_content + new_eol)
        out_line_count += 1

    output_text = "".join(out_chunks)
    output_bytes = encode_utf8_with_bom(output_text, parsed.has_bom)
    skipped_total = hardbreaks_preserved + protected_skipped
    return output_bytes, MarkdownCleanStats(
        original_lines=len(lines),
        output_lines=out_line_count,
        trailing_ws_trimmed=trailing_trimmed,
        blank_lines_collapsed=blank_collapsed,
        line_endings_changed=eol_changed,
        hard_breaks_preserved=hardbreaks_preserved,
        protected_lines_skipped=protected_skipped,
        skipped_transformations=skipped_total,
        has_bom=parsed.has_bom,
    )


def run_markdown_clean(data: object, ctx: ExecutionContext) -> CommandResult:
    """Execute ``md.clean`` against input and new output paths."""
    request = ensure_markdown_clean_request(data)
    try:
        _validate_clean_options(request.options)
        input_facts = validate_input_path(request.input_path, ctx)
        raw_bytes = read_input_safe(input_facts, ctx)
        output_facts = validate_output_path(request.output_path, ctx, input_facts)
        output_bytes, stats = clean_markdown_bytes(raw_bytes, request.options)

        summary = (
            ("Original lines", str(stats.original_lines)),
            ("Output lines", str(stats.output_lines)),
            ("Trailing ws trimmed", str(stats.trailing_ws_trimmed)),
            ("Blank lines collapsed", str(stats.blank_lines_collapsed)),
            ("Line endings changed", str(stats.line_endings_changed)),
            ("Hard breaks kept", str(stats.hard_breaks_preserved)),
            ("Protected skipped", str(stats.protected_lines_skipped)),
            ("Skipped transforms", str(stats.skipped_transformations)),
            ("Original size", format_byte_size(len(raw_bytes))),
            ("Output size", format_byte_size(len(output_bytes))),
            ("UTF-8 BOM", "Yes" if stats.has_bom else "No"),
        )
        return execute_safe_write(
            ctx,
            output_facts,
            output_bytes,
            dry_run=request.options.dry_run,
            summary_items=summary,
            message_dry_run="Dry-run preview completed.",
            message_success="Markdown cleaned successfully.",
            notes=("Original input file preserved.",),
        )
    except TextCommandFailure as failure:
        return error_result(ctx, failure)
    except Refused as exc:
        return error_result(ctx, map_refused(exc))
