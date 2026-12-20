"""JSON pretty-printing utility engine."""

from __future__ import annotations

from dataclasses import dataclass

from ustaad.core.contracts import CommandResult, ExecutionContext
from ustaad.exit_codes import ExitCode
from ustaad.utilities.json._common import (
    DEFAULT_INDENT,
    MAX_INDENT,
    MIN_INDENT,
    JsonValidationError,
    Refused,
    TextCommandFailure,
    decode_strict_utf8,
    error_result,
    execute_safe_write,
    format_byte_size,
    map_refused,
    parse_json_strict,
    read_input_safe,
    serialize_json,
    validate_input_path,
    validate_output_path,
    validation_error_result,
)
from ustaad.utilities.text._common import split_lines


@dataclass(frozen=True)
class JsonFormatOptions:
    """Explicit formatting options for ``json.format``."""

    indent: int = DEFAULT_INDENT
    sort_keys: bool = False
    ensure_ascii: bool = False
    dry_run: bool = False


@dataclass(frozen=True)
class JsonFormatRequest:
    """Validated request shape for ``json.format``."""

    input_path: str
    output_path: str
    options: JsonFormatOptions


def ensure_json_format_request(data: object) -> JsonFormatRequest:
    """Validate incoming request object for ``json.format``."""
    if not isinstance(data, JsonFormatRequest):
        raise ValueError("json format request")
    return data


def _validate_format_options(options: JsonFormatOptions) -> None:
    if isinstance(options.indent, bool) or not (
        MIN_INDENT <= options.indent <= MAX_INDENT
    ):
        raise TextCommandFailure(
            ExitCode.USAGE_ERROR,
            "invalid-indent",
            f"Indentation must be an integer between {MIN_INDENT} and {MAX_INDENT}.",
        )


def format_json_bytes(
    raw_bytes: bytes,
    options: JsonFormatOptions,
    *,
    max_depth: int = 32,
    max_output_bytes: int | None = None,
) -> tuple[bytes, str, int, int]:
    """Parse JSON strictly and serialize formatted UTF-8 LF bytes with exact numbers."""
    _validate_format_options(options)
    text, has_bom = decode_strict_utf8(raw_bytes, label="Input file")
    parsed = parse_json_strict(
        text, raw_bytes=raw_bytes, has_bom=has_bom, max_depth=max_depth
    )
    out_bytes = serialize_json(
        parsed.value,
        indent=options.indent,
        sort_keys=options.sort_keys,
        ensure_ascii=options.ensure_ascii,
        trailing_newline=True,
        max_output_bytes=max_output_bytes,
    )
    out_lines = len(split_lines(out_bytes.decode("utf-8")))
    return out_bytes, parsed.root_type, parsed.physical_lines, out_lines


def run_json_format(data: object, ctx: ExecutionContext) -> CommandResult:
    """Execute ``json.format`` safely into a new output file."""
    request = ensure_json_format_request(data)
    try:
        _validate_format_options(request.options)
        input_facts = validate_input_path(request.input_path, ctx)
        raw_bytes = read_input_safe(input_facts, ctx)
        output_facts = validate_output_path(request.output_path, ctx, input_facts)
        try:
            out_bytes, root_type, orig_lines, out_lines = format_json_bytes(
                raw_bytes,
                request.options,
                max_depth=ctx.budget.limits.depth,
                max_output_bytes=ctx.budget.limits.output_bytes,
            )
        except JsonValidationError as err:
            return validation_error_result(
                ctx,
                err,
                source_path=str(input_facts.path),
                file_size_bytes=len(raw_bytes),
            )

        summary = (
            ("Root type", root_type),
            ("Original size", format_byte_size(len(raw_bytes))),
            ("Output size", format_byte_size(len(out_bytes))),
            ("Indentation", f"{request.options.indent} spaces"),
            ("Key order", "Sorted" if request.options.sort_keys else "Preserved"),
            ("Encoding", "ASCII" if request.options.ensure_ascii else "UTF-8"),
            ("Original lines", str(orig_lines)),
            ("Output lines", str(out_lines)),
        )
        json_data: tuple[tuple[str, object], ...] = (
            ("file", str(input_facts.path)),
            ("output", str(output_facts.path)),
            ("root_type", root_type),
            ("original_size_bytes", len(raw_bytes)),
            ("output_size_bytes", len(out_bytes)),
            ("indent", request.options.indent),
            ("sort_keys", request.options.sort_keys),
            ("ensure_ascii", request.options.ensure_ascii),
            ("original_lines", orig_lines),
            ("output_lines", out_lines),
            ("dry_run", request.options.dry_run),
        )
        return execute_safe_write(
            ctx,
            output_facts,
            out_bytes,
            dry_run=request.options.dry_run,
            summary_items=summary,
            message_dry_run="Dry-run preview completed.",
            message_success="JSON formatted successfully.",
            notes=("Original input file preserved.",),
            data=json_data,
        )
    except TextCommandFailure as failure:
        return error_result(ctx, failure)
    except Refused as exc:
        return error_result(ctx, map_refused(exc))
