"""JSON syntax, duplicate-key, and structural resource validation engine."""

from __future__ import annotations

from dataclasses import dataclass

from ustaad.core.contracts import CommandResult, ExecutionContext, Outcome
from ustaad.utilities.json._common import (
    JsonValidationError,
    Refused,
    TextCommandFailure,
    decode_strict_utf8,
    error_result,
    format_byte_size,
    map_refused,
    parse_json_strict,
    read_input_safe,
    validate_input_path,
    validation_error_result,
)


@dataclass(frozen=True)
class JsonValidateRequest:
    """Validated request shape for ``json.validate``."""

    input_path: str


def ensure_json_validate_request(data: object) -> JsonValidateRequest:
    """Validate incoming request object for ``json.validate``."""
    if not isinstance(data, JsonValidateRequest):
        raise ValueError("json validate request")
    return data


def run_json_validate(data: object, ctx: ExecutionContext) -> CommandResult:
    """Validate strict RFC 8259 syntax and unique object keys read-only."""
    request = ensure_json_validate_request(data)
    try:
        input_facts = validate_input_path(request.input_path, ctx)
        raw_bytes = read_input_safe(input_facts, ctx)
        text, has_bom = decode_strict_utf8(raw_bytes, label="Input file")
        try:
            parsed = parse_json_strict(
                text,
                raw_bytes=raw_bytes,
                has_bom=has_bom,
                max_depth=ctx.budget.limits.depth,
            )
        except JsonValidationError as err:
            return validation_error_result(
                ctx,
                err,
                source_path=str(input_facts.path),
                file_size_bytes=len(raw_bytes),
            )

        summary = (
            ("Validity", "Valid"),
            ("Root type", parsed.root_type),
            ("Input size", format_byte_size(len(raw_bytes))),
            ("Duplicate keys", "None"),
            ("Total nodes", str(parsed.node_count)),
            ("Max depth", str(parsed.max_depth)),
            ("UTF-8 BOM", "Yes" if parsed.has_bom else "No"),
        )
        json_data: tuple[tuple[str, object], ...] = (
            ("file", str(input_facts.path)),
            ("valid", True),
            ("root_type", parsed.root_type),
            ("input_size_bytes", len(raw_bytes)),
            ("duplicate_key", False),
            ("total_nodes", parsed.node_count),
            ("max_depth", parsed.max_depth),
            ("has_bom", parsed.has_bom),
        )
        return CommandResult(
            ctx.command_id,
            results=(Outcome(0, "input", "read"),),
            message="JSON document is valid.",
            summary_items=summary,
            notes=("Input file inspected read-only.",),
            data=json_data,
        )
    except TextCommandFailure as failure:
        return error_result(ctx, failure)
    except Refused as exc:
        return error_result(ctx, map_refused(exc))
