"""Reusable, framework-independent line deduplication utility."""

from __future__ import annotations

from dataclasses import dataclass

from ustaad.core import Mode
from ustaad.core.contracts import CommandResult, ExecutionContext
from ustaad.core.limits import Budget, Refused
from ustaad.utilities.text._common import (
    TextCommandFailure,
    decode_strict_utf8,
    encode_utf8_with_bom,
    error_result,
    execute_safe_write,
    format_byte_size,
    map_refused,
    read_input_safe,
    split_lines,
    validate_input_path,
    validate_output_path,
)


@dataclass(frozen=True)
class DedupeRequest:
    """Request parameters for line deduplication."""

    input_path: str
    output_path: str
    ignore_case: bool = False
    dry_run: bool = False


def ensure_dedupe_request(data: object) -> DedupeRequest:
    """Verify request object type for registry descriptor validation."""
    if not isinstance(data, DedupeRequest):
        raise ValueError("dedupe request")
    return data


def dedupe_text_bytes(
    raw: bytes,
    *,
    ignore_case: bool = False,
    budget: Budget | None = None,
) -> tuple[bytes, int, int, int]:
    """Remove duplicate logical lines preserving first occurrence and order."""
    text, has_bom = decode_strict_utf8(raw, label="Input file")
    lines = split_lines(text)
    original_lines = len(lines)
    had_final_newline = bool(lines and lines[-1][1] != "")
    seen: set[str] = set()
    retained: list[tuple[str, str]] = []

    for idx, (content, eol) in enumerate(lines, start=1):
        if budget is not None and idx % 1000 == 0:
            budget.checkpoint()
        key = content.casefold() if ignore_case else content
        if key in seen:
            continue
        seen.add(key)
        retained.append((content, eol))

    if retained and not had_final_newline:
        last_content, _ = retained[-1]
        retained[-1] = (last_content, "")

    output_text = "".join(content + eol for content, eol in retained)
    output_bytes = encode_utf8_with_bom(output_text, has_bom)
    retained_lines = len(retained)
    duplicates_removed = original_lines - retained_lines
    return output_bytes, original_lines, retained_lines, duplicates_removed


def run_dedupe(data: object, ctx: ExecutionContext) -> CommandResult:
    """Shared command handler for ``text.dedupe`` across CLI and interactive mode."""
    try:
        request = ensure_dedupe_request(data)
        input_facts = validate_input_path(request.input_path, ctx)
        output_facts = validate_output_path(request.output_path, ctx, input_facts)
        raw = read_input_safe(input_facts, ctx)
        output_bytes, original_lines, retained_lines, duplicates_removed = (
            dedupe_text_bytes(
                raw,
                ignore_case=request.ignore_case,
                budget=ctx.budget,
            )
        )
        dry_run = request.dry_run or ctx.mode == Mode.PREVIEW
        summary = (
            ("Original lines", str(original_lines)),
            ("Retained lines", str(retained_lines)),
            ("Duplicates removed", str(duplicates_removed)),
            ("Original size", format_byte_size(len(raw))),
            ("Output size", format_byte_size(len(output_bytes))),
        )
        return execute_safe_write(
            ctx,
            output_facts,
            output_bytes,
            dry_run=dry_run,
            summary_items=summary,
            message_dry_run="Preview completed.",
            message_success="Duplicate lines removed successfully.",
        )
    except TextCommandFailure as failure:
        return error_result(ctx, failure)
    except Refused as exc:
        return error_result(ctx, map_refused(exc))


__all__ = [
    "DedupeRequest",
    "dedupe_text_bytes",
    "ensure_dedupe_request",
    "run_dedupe",
]
