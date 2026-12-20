"""Reusable, framework-independent text statistics utility."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ustaad.core.contracts import CommandResult, ExecutionContext, Outcome
from ustaad.core.limits import Refused
from ustaad.utilities.text._common import (
    TextCommandFailure,
    decode_strict_utf8,
    error_result,
    format_byte_size,
    map_refused,
    read_input_safe,
    split_lines,
    validate_input_path,
)


@dataclass(frozen=True)
class StatsRequest:
    """Request parameters for text statistics inspection."""

    input_path: str


@dataclass(frozen=True)
class TextStats:
    """Measured structural and line-ending statistics for a text file."""

    file_size_bytes: int
    total_lines: int
    non_empty_lines: int
    blank_lines: int
    word_count: int
    character_count: int
    longest_line_length: int
    average_line_length: float
    lf_lines: int
    crlf_lines: int
    cr_lines: int
    has_bom: bool
    has_final_newline: bool
    input_path: Path


def ensure_stats_request(data: object) -> StatsRequest:
    """Verify request object type for registry descriptor validation."""
    if not isinstance(data, StatsRequest):
        raise ValueError("stats request")
    return data


def compute_text_stats(raw: bytes, input_path: Path) -> TextStats:
    """Decode strict UTF-8 and calculate deterministic file statistics."""
    text, has_bom = decode_strict_utf8(raw, label="Input file")
    lines = split_lines(text)
    total_lines = len(lines)
    non_empty_lines = sum(1 for content, _ in lines if content.strip())
    blank_lines = total_lines - non_empty_lines
    word_count = len(text.split())
    character_count = len(text)
    line_lengths = [len(content) for content, _ in lines]
    longest_line_length = max(line_lengths, default=0)
    average_line_length = (
        round(sum(line_lengths) / total_lines, 2) if total_lines else 0.0
    )
    lf_lines = sum(1 for _, eol in lines if eol == "\n")
    crlf_lines = sum(1 for _, eol in lines if eol == "\r\n")
    cr_lines = sum(1 for _, eol in lines if eol == "\r")
    has_final_newline = bool(lines and lines[-1][1] != "")
    return TextStats(
        file_size_bytes=len(raw),
        total_lines=total_lines,
        non_empty_lines=non_empty_lines,
        blank_lines=blank_lines,
        word_count=word_count,
        character_count=character_count,
        longest_line_length=longest_line_length,
        average_line_length=average_line_length,
        lf_lines=lf_lines,
        crlf_lines=crlf_lines,
        cr_lines=cr_lines,
        has_bom=has_bom,
        has_final_newline=has_final_newline,
        input_path=input_path,
    )


def _summary_items(stats: TextStats) -> tuple[tuple[str, str], ...]:
    return (
        ("File size", format_byte_size(stats.file_size_bytes)),
        ("Total lines", str(stats.total_lines)),
        ("Non-empty lines", str(stats.non_empty_lines)),
        ("Blank lines", str(stats.blank_lines)),
        ("Words", str(stats.word_count)),
        ("Characters", str(stats.character_count)),
        ("Longest line", str(stats.longest_line_length)),
        ("Average line", f"{stats.average_line_length:.2f}"),
        ("LF endings", str(stats.lf_lines)),
        ("CRLF endings", str(stats.crlf_lines)),
        ("CR endings", str(stats.cr_lines)),
        ("UTF-8 BOM", "Yes" if stats.has_bom else "No"),
        ("Final newline", "Yes" if stats.has_final_newline else "No"),
    )


def _json_data(stats: TextStats) -> tuple[tuple[str, object], ...]:
    return (
        ("file", str(stats.input_path)),
        ("file_size_bytes", stats.file_size_bytes),
        ("total_lines", stats.total_lines),
        ("non_empty_lines", stats.non_empty_lines),
        ("blank_lines", stats.blank_lines),
        ("word_count", stats.word_count),
        ("character_count", stats.character_count),
        ("longest_line_length", stats.longest_line_length),
        ("average_line_length", stats.average_line_length),
        ("lf_lines", stats.lf_lines),
        ("crlf_lines", stats.crlf_lines),
        ("cr_lines", stats.cr_lines),
        ("has_bom", stats.has_bom),
        ("has_final_newline", stats.has_final_newline),
    )


def run_stats(data: object, ctx: ExecutionContext) -> CommandResult:
    """Shared command handler for ``text.stats`` across CLI and interactive mode."""
    try:
        request = ensure_stats_request(data)
        input_facts = validate_input_path(request.input_path, ctx)
        raw = read_input_safe(input_facts, ctx)
        stats = compute_text_stats(raw, input_facts.path)
        return CommandResult(
            ctx.command_id,
            results=(Outcome(0, "input", "read"),),
            message="Text statistics calculated.",
            summary_items=_summary_items(stats),
            notes=("Input file inspected read-only.",),
            data=_json_data(stats),
        )
    except TextCommandFailure as failure:
        return error_result(ctx, failure)
    except Refused as exc:
        return error_result(ctx, map_refused(exc))


__all__ = [
    "StatsRequest",
    "TextStats",
    "compute_text_stats",
    "ensure_stats_request",
    "run_stats",
]
