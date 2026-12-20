"""Reusable, framework-independent text normalization engine."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from ustaad.core import Mode
from ustaad.core.contracts import CommandResult, ExecutionContext
from ustaad.core.limits import Refused
from ustaad.exit_codes import ExitCode
from ustaad.utilities.text._common import (
    TextCommandFailure,
    clean_interactive_path,
    decode_strict_utf8,
    encode_utf8_with_bom,
    error_result,
    execute_safe_write,
    format_byte_size,
    map_refused,
    preflight_input_path,
    preflight_output_path,
    read_input_safe,
    resolve_user_path,
    split_lines,
    validate_input_path,
    validate_output_path,
)

LineEnding = Literal["preserve", "lf", "crlf"]

_VALID_LINE_ENDINGS = frozenset({"preserve", "lf", "crlf"})


@dataclass(frozen=True)
class NormalizeOptions:
    """Normalization behavior flags."""

    remove_blank_lines: bool = False
    trim_trailing_whitespace: bool = False
    line_ending: LineEnding = "preserve"
    dry_run: bool = False

    def has_effective_operation(self) -> bool:
        """Return True when at least one explicit transformation is enabled."""
        return (
            self.remove_blank_lines
            or self.trim_trailing_whitespace
            or self.line_ending != "preserve"
        )


@dataclass(frozen=True)
class NormalizeRequest:
    """Validated or raw request parameters for text normalization."""

    input_path: str
    output_path: str
    options: NormalizeOptions


@dataclass(frozen=True)
class NormalizeStats:
    """Measured statistics for a normalization operation."""

    original_lines: int
    output_lines: int
    blank_lines_removed: int
    trailing_whitespace_lines: int
    original_bytes: int
    output_bytes: int
    line_ending: LineEnding
    input_path: Path
    output_path: Path
    output_created: bool
    dry_run: bool


@dataclass(frozen=True)
class NormalizeOutcome:
    """Normalized payload paired with exact operation statistics."""

    output_bytes: bytes
    stats: NormalizeStats


def normalize_text_bytes(
    raw: bytes, options: NormalizeOptions
) -> tuple[bytes, int, int, int, int]:
    """Decode strict UTF-8 (preserving optional BOM) and apply normalization."""
    text, has_bom = decode_strict_utf8(raw, label="Input file")
    lines = split_lines(text)
    original_lines = len(lines)
    had_final_newline = bool(lines and lines[-1][1] != "")
    blank_lines_removed = 0
    trailing_whitespace_lines = 0
    surviving: list[tuple[str, str]] = []

    for content, eol in lines:
        if options.remove_blank_lines and not content.strip():
            blank_lines_removed += 1
            continue
        new_content = content
        if options.trim_trailing_whitespace:
            trimmed = content.rstrip(" \t")
            if trimmed != content:
                trailing_whitespace_lines += 1
            new_content = trimmed
        new_eol = eol
        if eol:
            if options.line_ending == "lf":
                new_eol = "\n"
            elif options.line_ending == "crlf":
                new_eol = "\r\n"
        surviving.append((new_content, new_eol))

    if surviving and not had_final_newline:
        last_content, _ = surviving[-1]
        surviving[-1] = (last_content, "")

    normalized_text = "".join(content + eol for content, eol in surviving)
    output_lines = len(split_lines(normalized_text))
    output_bytes = encode_utf8_with_bom(normalized_text, has_bom)
    return (
        output_bytes,
        original_lines,
        output_lines,
        blank_lines_removed,
        trailing_whitespace_lines,
    )


def ensure_normalize_request(data: object) -> NormalizeRequest:
    """Verify request object type for registry descriptor validation."""
    if not isinstance(data, NormalizeRequest):
        raise ValueError("normalize request")
    return data


def validate_normalize_request(data: object) -> NormalizeRequest:
    """Validate incoming request structure and options before execution."""
    request = ensure_normalize_request(data)
    if request.options.line_ending not in _VALID_LINE_ENDINGS:
        raise TextCommandFailure(
            ExitCode.USAGE_ERROR,
            "invalid-line-ending",
            "Invalid line ending mode.",
            "Choose one of: preserve, lf, or crlf.",
        )
    if not request.options.has_effective_operation():
        raise TextCommandFailure(
            ExitCode.USAGE_ERROR,
            "no-operation",
            "No normalization operation selected.",
            "Specify at least one operation: --remove-blank-lines, "
            "--trim-trailing-whitespace, or --line-ending lf|crlf.",
        )
    return request


def _summary_items(stats: NormalizeStats) -> tuple[tuple[str, str], ...]:
    return (
        ("Original lines", str(stats.original_lines)),
        ("Output lines", str(stats.output_lines)),
        ("Blank lines removed", str(stats.blank_lines_removed)),
        ("Trailing whitespace", str(stats.trailing_whitespace_lines)),
        ("Original size", format_byte_size(stats.original_bytes)),
        ("Output size", format_byte_size(stats.output_bytes)),
    )


def run_normalize(data: object, ctx: ExecutionContext) -> CommandResult:
    """Shared command handler for ``text.normalize`` across CLI and interactive mode."""
    try:
        request = validate_normalize_request(data)
        input_facts = validate_input_path(request.input_path, ctx)
        output_facts = validate_output_path(request.output_path, ctx, input_facts)
        raw = read_input_safe(input_facts, ctx)
        (
            output_bytes,
            orig_lines,
            out_lines,
            blanks_removed,
            trailing_lines,
        ) = normalize_text_bytes(raw, request.options)

        dry_run = request.options.dry_run or ctx.mode == Mode.PREVIEW
        stats = NormalizeStats(
            original_lines=orig_lines,
            output_lines=out_lines,
            blank_lines_removed=blanks_removed,
            trailing_whitespace_lines=trailing_lines,
            original_bytes=len(raw),
            output_bytes=len(output_bytes),
            line_ending=request.options.line_ending,
            input_path=input_facts.path,
            output_path=output_facts.path,
            output_created=not dry_run,
            dry_run=dry_run,
        )
        return execute_safe_write(
            ctx,
            output_facts,
            output_bytes,
            dry_run=dry_run,
            summary_items=_summary_items(stats),
            message_dry_run="Preview completed.",
            message_success="Text normalized successfully.",
        )
    except TextCommandFailure as failure:
        return error_result(ctx, failure)
    except Refused as exc:
        return error_result(ctx, map_refused(exc))


__all__ = [
    "LineEnding",
    "NormalizeOptions",
    "NormalizeOutcome",
    "NormalizeRequest",
    "NormalizeStats",
    "clean_interactive_path",
    "ensure_normalize_request",
    "format_byte_size",
    "normalize_text_bytes",
    "preflight_input_path",
    "preflight_output_path",
    "resolve_user_path",
    "run_normalize",
    "split_lines",
    "validate_input_path",
    "validate_normalize_request",
    "validate_output_path",
]
