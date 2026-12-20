"""Reusable, framework-independent literal text replacement utility."""

from __future__ import annotations

import re
from dataclasses import dataclass

from ustaad.core import Mode
from ustaad.core.contracts import CommandResult, ExecutionContext
from ustaad.core.limits import Refused
from ustaad.exit_codes import ExitCode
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
class ReplaceRequest:
    """Request parameters for literal text replacement."""

    input_path: str
    output_path: str
    find: str
    replace: str
    ignore_case: bool = False
    dry_run: bool = False


def ensure_replace_request(data: object) -> ReplaceRequest:
    """Verify request object type for registry descriptor validation."""
    if not isinstance(data, ReplaceRequest):
        raise ValueError("replace request")
    return data


def validate_replace_request(data: object) -> ReplaceRequest:
    """Validate search string before reading or writing files."""
    request = ensure_replace_request(data)
    if request.find == "":
        raise TextCommandFailure(
            ExitCode.USAGE_ERROR,
            "empty-find",
            "Search string (--find) cannot be empty.",
            "Pass a non-empty literal search string with --find.",
        )
    return request


def replace_text_bytes(
    raw: bytes,
    find: str,
    replace: str,
    *,
    ignore_case: bool = False,
) -> tuple[bytes, int, int, int, int]:
    """Decode strict UTF-8 and apply literal replacement preserving BOM/EOLs."""
    if find == "":
        raise TextCommandFailure(
            ExitCode.USAGE_ERROR,
            "empty-find",
            "Search string (--find) cannot be empty.",
            "Pass a non-empty literal search string with --find.",
        )
    text, has_bom = decode_strict_utf8(raw, label="Input file")
    lines = split_lines(text)
    original_lines = len(lines)
    pattern = re.compile(re.escape(find), re.IGNORECASE) if ignore_case else None

    if "\n" in find or "\r" in find:
        if pattern is not None:
            new_text, replacements = pattern.subn(lambda _m: replace, text)
        else:
            replacements = text.count(find)
            new_text = text.replace(find, replace) if replacements else text
        lines_changed = (
            0
            if replacements == 0
            else max(1, original_lines - len(split_lines(new_text)))
        )
    else:
        replacements = 0
        lines_changed = 0
        out_parts: list[str] = []
        for content, eol in lines:
            if pattern is not None:
                new_content, occ = pattern.subn(lambda _m: replace, content)
            else:
                occ = content.count(find)
                new_content = content.replace(find, replace) if occ else content
            if occ > 0:
                replacements += occ
                if new_content != content:
                    lines_changed += 1
            out_parts.append(new_content + eol)
        new_text = "".join(out_parts)

    output_lines = len(split_lines(new_text))
    output_bytes = encode_utf8_with_bom(new_text, has_bom)
    return output_bytes, replacements, lines_changed, original_lines, output_lines


def run_replace(data: object, ctx: ExecutionContext) -> CommandResult:
    """Shared command handler for ``text.replace`` across CLI and interactive mode."""
    try:
        request = validate_replace_request(data)
        input_facts = validate_input_path(request.input_path, ctx)
        output_facts = validate_output_path(request.output_path, ctx, input_facts)
        raw = read_input_safe(input_facts, ctx)
        (
            output_bytes,
            replacements,
            lines_changed,
            original_lines,
            output_lines,
        ) = replace_text_bytes(
            raw,
            request.find,
            request.replace,
            ignore_case=request.ignore_case,
        )
        dry_run = request.dry_run or ctx.mode == Mode.PREVIEW
        summary = (
            ("Replacements", str(replacements)),
            ("Lines changed", str(lines_changed)),
            ("Original lines", str(original_lines)),
            ("Output lines", str(output_lines)),
            ("Original size", format_byte_size(len(raw))),
            ("Output size", format_byte_size(len(output_bytes))),
        )
        if replacements == 0:
            msg_dry = "No matches found; preview matches input."
            msg_ok = "No matches found; output created with original content."
        else:
            msg_dry = "Preview completed."
            msg_ok = "Text replaced successfully."
        return execute_safe_write(
            ctx,
            output_facts,
            output_bytes,
            dry_run=dry_run,
            summary_items=summary,
            message_dry_run=msg_dry,
            message_success=msg_ok,
        )
    except TextCommandFailure as failure:
        return error_result(ctx, failure)
    except Refused as exc:
        return error_result(ctx, map_refused(exc))


__all__ = [
    "ReplaceRequest",
    "ensure_replace_request",
    "replace_text_bytes",
    "run_replace",
    "validate_replace_request",
]
