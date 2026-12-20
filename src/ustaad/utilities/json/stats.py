"""JSON structural and data-type statistics utility engine."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import cast

from ustaad.core.contracts import CommandResult, ExecutionContext, Outcome
from ustaad.utilities.json._common import (
    JsonValidationError,
    ParsedJson,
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
class JsonStatsRequest:
    """Validated request shape for ``json.stats``."""

    input_path: str


@dataclass(frozen=True)
class JsonStats:
    """Exact structural and type statistics for a JSON document."""

    file_size_bytes: int
    physical_lines: int
    has_bom: bool
    root_type: str
    total_nodes: int
    max_depth: int
    object_count: int
    array_count: int
    string_count: int
    number_count: int
    boolean_count: int
    null_count: int
    object_members: int
    array_elements: int
    unique_key_count: int
    max_object_size: int
    max_array_length: int
    empty_object_count: int
    empty_array_count: int


def ensure_json_stats_request(data: object) -> JsonStatsRequest:
    """Validate incoming request object for ``json.stats``."""
    if not isinstance(data, JsonStatsRequest):
        raise ValueError("json stats request")
    return data


def compute_json_stats(parsed: ParsedJson) -> JsonStats:
    """Compute exact JSON structural statistics iteratively without recursion."""
    object_count = 0
    array_count = 0
    string_count = 0
    number_count = 0
    boolean_count = 0
    null_count = 0
    object_members = 0
    array_elements = 0
    unique_keys: set[str] = set()
    max_obj_size = 0
    max_arr_len = 0
    empty_obj_count = 0
    empty_arr_count = 0
    total_nodes = 0
    max_depth = 0

    stack: list[tuple[int, object]] = [(0, parsed.value)]
    while stack:
        depth, node = stack.pop()
        total_nodes += 1
        if depth > max_depth:
            max_depth = depth

        if node is None:
            null_count += 1
        elif type(node) is bool:
            boolean_count += 1
        elif type(node) is int or isinstance(node, Decimal):
            number_count += 1
        elif isinstance(node, str):
            string_count += 1
        elif isinstance(node, dict):
            mapping = cast(dict[str, object], node)
            object_count += 1
            size = len(mapping)
            object_members += size
            if size == 0:
                empty_obj_count += 1
            if size > max_obj_size:
                max_obj_size = size
            unique_keys.update(mapping.keys())
            child_depth = depth + 1
            for val in mapping.values():
                stack.append((child_depth, val))
        elif isinstance(node, list):
            seq = cast(list[object], node)
            array_count += 1
            length = len(seq)
            array_elements += length
            if length == 0:
                empty_arr_count += 1
            if length > max_arr_len:
                max_arr_len = length
            child_depth = depth + 1
            for elem in seq:
                stack.append((child_depth, elem))

    return JsonStats(
        file_size_bytes=len(parsed.raw_bytes),
        physical_lines=parsed.physical_lines,
        has_bom=parsed.has_bom,
        root_type=parsed.root_type,
        total_nodes=total_nodes,
        max_depth=max_depth,
        object_count=object_count,
        array_count=array_count,
        string_count=string_count,
        number_count=number_count,
        boolean_count=boolean_count,
        null_count=null_count,
        object_members=object_members,
        array_elements=array_elements,
        unique_key_count=len(unique_keys),
        max_object_size=max_obj_size,
        max_array_length=max_arr_len,
        empty_object_count=empty_obj_count,
        empty_array_count=empty_arr_count,
    )


def run_json_stats(data: object, ctx: ExecutionContext) -> CommandResult:
    """Analyze JSON structural and type statistics read-only."""
    request = ensure_json_stats_request(data)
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

        stats = compute_json_stats(parsed)
        summary = (
            ("File size", format_byte_size(stats.file_size_bytes)),
            ("Physical lines", str(stats.physical_lines)),
            ("UTF-8 BOM", "Yes" if stats.has_bom else "No"),
            ("Root type", stats.root_type),
            ("Total nodes", str(stats.total_nodes)),
            ("Max depth", str(stats.max_depth)),
            ("Objects", str(stats.object_count)),
            ("Arrays", str(stats.array_count)),
            ("Strings", str(stats.string_count)),
            ("Numbers", str(stats.number_count)),
            ("Booleans", str(stats.boolean_count)),
            ("Nulls", str(stats.null_count)),
            ("Object members", str(stats.object_members)),
            ("Array elements", str(stats.array_elements)),
            ("Unique object keys", str(stats.unique_key_count)),
            ("Max object size", str(stats.max_object_size)),
            ("Max array length", str(stats.max_array_length)),
            ("Empty objects", str(stats.empty_object_count)),
            ("Empty arrays", str(stats.empty_array_count)),
        )
        json_data: tuple[tuple[str, object], ...] = (
            ("file", str(input_facts.path)),
            ("file_size_bytes", stats.file_size_bytes),
            ("physical_lines", stats.physical_lines),
            ("has_bom", stats.has_bom),
            ("root_type", stats.root_type),
            ("total_nodes", stats.total_nodes),
            ("max_depth", stats.max_depth),
            ("object_count", stats.object_count),
            ("array_count", stats.array_count),
            ("string_count", stats.string_count),
            ("number_count", stats.number_count),
            ("boolean_count", stats.boolean_count),
            ("null_count", stats.null_count),
            ("object_members", stats.object_members),
            ("array_elements", stats.array_elements),
            ("unique_key_count", stats.unique_key_count),
            ("max_object_size", stats.max_object_size),
            ("max_array_length", stats.max_array_length),
            ("empty_object_count", stats.empty_object_count),
            ("empty_array_count", stats.empty_array_count),
        )
        return CommandResult(
            ctx.command_id,
            results=(Outcome(0, "input", "read"),),
            message="JSON statistics collected.",
            summary_items=summary,
            notes=("Input file inspected read-only.",),
            data=json_data,
        )
    except TextCommandFailure as failure:
        return error_result(ctx, failure)
    except Refused as exc:
        return error_result(ctx, map_refused(exc))
