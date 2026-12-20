"""JSON minification utility engine."""

from __future__ import annotations

from dataclasses import dataclass

from ustaad.core.contracts import CommandResult, ExecutionContext
from ustaad.utilities.json._common import (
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


@dataclass(frozen=True)
class JsonMinifyOptions:
    """Explicit minification options for ``json.minify``."""

    sort_keys: bool = False
    ensure_ascii: bool = False
    dry_run: bool = False


@dataclass(frozen=True)
class JsonMinifyRequest:
    """Validated request shape for ``json.minify``."""

    input_path: str
    output_path: str
    options: JsonMinifyOptions


def ensure_json_minify_request(data: object) -> JsonMinifyRequest:
    """Validate incoming request object for ``json.minify``."""
    if not isinstance(data, JsonMinifyRequest):
        raise ValueError("json minify request")
    return data


def minify_json_bytes(
    raw_bytes: bytes,
    options: JsonMinifyOptions,
    *,
    max_depth: int = 32,
    max_output_bytes: int | None = None,
) -> tuple[bytes, str]:
    """Parse JSON strictly and emit compact RFC 8259 UTF-8 bytes without newline."""
    text, has_bom = decode_strict_utf8(raw_bytes, label="Input file")
    parsed = parse_json_strict(
        text, raw_bytes=raw_bytes, has_bom=has_bom, max_depth=max_depth
    )
    out_bytes = serialize_json(
        parsed.value,
        indent=None,
        sort_keys=options.sort_keys,
        ensure_ascii=options.ensure_ascii,
        trailing_newline=False,
        max_output_bytes=max_output_bytes,
    )
    return out_bytes, parsed.root_type


def run_json_minify(data: object, ctx: ExecutionContext) -> CommandResult:
    """Execute ``json.minify`` safely into a new output file."""
    request = ensure_json_minify_request(data)
    try:
        input_facts = validate_input_path(request.input_path, ctx)
        raw_bytes = read_input_safe(input_facts, ctx)
        output_facts = validate_output_path(request.output_path, ctx, input_facts)
        try:
            out_bytes, root_type = minify_json_bytes(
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

        orig_size = len(raw_bytes)
        min_size = len(out_bytes)
        delta = orig_size - min_size
        bytes_saved = max(0, delta)
        bytes_added = max(0, -delta)
        pct_saved = round((bytes_saved / orig_size) * 100.0, 1) if orig_size else 0.0

        summary: list[tuple[str, str]] = [
            ("Root type", root_type),
            ("Original size", format_byte_size(orig_size)),
            ("Minified size", format_byte_size(min_size)),
            ("Bytes saved", format_byte_size(bytes_saved)),
            ("Reduction", f"{pct_saved:.1f}%"),
        ]
        notes = ["Original input file preserved."]
        if bytes_added > 0:
            summary.append(("Size increase", f"+{format_byte_size(bytes_added)}"))
            notes.append(
                "Minified output is larger than input due to escaping or numeric form."
            )
        summary.extend(
            [
                ("Key order", "Sorted" if request.options.sort_keys else "Preserved"),
                ("Encoding", "ASCII" if request.options.ensure_ascii else "UTF-8"),
            ]
        )

        json_data: tuple[tuple[str, object], ...] = (
            ("file", str(input_facts.path)),
            ("output", str(output_facts.path)),
            ("root_type", root_type),
            ("original_size_bytes", orig_size),
            ("minified_size_bytes", min_size),
            ("bytes_saved", bytes_saved),
            ("bytes_expanded", bytes_added),
            ("reduction_percent", pct_saved),
            ("sort_keys", request.options.sort_keys),
            ("ensure_ascii", request.options.ensure_ascii),
            ("dry_run", request.options.dry_run),
        )
        return execute_safe_write(
            ctx,
            output_facts,
            out_bytes,
            dry_run=request.options.dry_run,
            summary_items=tuple(summary),
            message_dry_run="Dry-run preview completed.",
            message_success="JSON minified successfully.",
            notes=tuple(notes),
            data=json_data,
        )
    except TextCommandFailure as failure:
        return error_result(ctx, failure)
    except Refused as exc:
        return error_result(ctx, map_refused(exc))
