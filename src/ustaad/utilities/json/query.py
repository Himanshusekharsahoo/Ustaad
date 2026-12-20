"""Deterministic, non-executable JSON query path utility (DEC-008)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import cast

from ustaad.core.contracts import CommandResult, ExecutionContext, Finding, Outcome
from ustaad.core.protection import sanitize_terminal_text
from ustaad.exit_codes import ExitCode
from ustaad.utilities.json._common import (
    MAX_QUERY_INDEX,
    MAX_QUERY_LENGTH,
    MAX_QUERY_SEGMENTS,
    SINGLE_ESCAPES,
    JsonValidationError,
    Refused,
    TextCommandFailure,
    decode_strict_utf8,
    error_result,
    json_type_name,
    map_refused,
    parse_json_strict,
    read_input_safe,
    serialize_json,
    validate_input_path,
    validation_error_result,
)
from ustaad.utilities.text._common import split_lines

_IDENT_SEG_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*")


@dataclass(frozen=True)
class KeySegment:
    """Object member lookup segment."""

    key: str


@dataclass(frozen=True)
class IndexSegment:
    """Array element lookup segment."""

    index: int


QuerySegment = KeySegment | IndexSegment


@dataclass(frozen=True)
class JsonQueryRequest:
    """Validated request shape for ``json.query``."""

    input_path: str
    query: str


def ensure_json_query_request(data: object) -> JsonQueryRequest:
    """Validate incoming request object for ``json.query``."""
    if not isinstance(data, JsonQueryRequest):
        raise ValueError("json query request")
    return data


def _parse_bracket_quoted_key(query: str, pos: int) -> tuple[str, int]:
    """Parse strict RFC 8259 double-quoted string key inside ``[...]``."""
    n = len(query)
    pos += 1  # consume opening '"'
    parts: list[str] = []
    while pos < n:
        ch = query[pos]
        if ch == '"':
            return "".join(parts), pos + 1
        code = ord(ch)
        if code < 0x20 or (0xD800 <= code <= 0xDFFF):
            raise TextCommandFailure(
                ExitCode.USAGE_ERROR,
                "invalid-query",
                "Invalid control or surrogate character inside quoted query key.",
            )
        if ch != "\\":
            parts.append(ch)
            pos += 1
            continue
        pos += 1
        if pos >= n:
            raise TextCommandFailure(
                ExitCode.USAGE_ERROR,
                "invalid-query",
                "Unterminated escape inside quoted query key.",
            )
        esc = query[pos]
        pos += 1
        mapped = SINGLE_ESCAPES.get(esc)
        if mapped is not None:
            parts.append(mapped)
            continue
        if esc != "u" or pos + 4 > n:
            raise TextCommandFailure(
                ExitCode.USAGE_ERROR,
                "invalid-query",
                "Invalid escape sequence inside quoted query key.",
            )
        hex4 = query[pos : pos + 4]
        if any(c not in "0123456789abcdefABCDEF" for c in hex4):
            raise TextCommandFailure(
                ExitCode.USAGE_ERROR,
                "invalid-query",
                "Invalid Unicode escape hex digits inside quoted query key.",
            )
        unit = int(hex4, 16)
        pos += 4
        if 0xD800 <= unit <= 0xDBFF:
            if pos + 6 <= n and query[pos : pos + 2] == "\\u":
                low_hex = query[pos + 2 : pos + 6]
                if all(c in "0123456789abcdefABCDEF" for c in low_hex):
                    low = int(low_hex, 16)
                    if 0xDC00 <= low <= 0xDFFF:
                        pos += 6
                        parts.append(
                            chr(0x10000 + ((unit - 0xD800) << 10) + (low - 0xDC00))
                        )
                        continue
            raise TextCommandFailure(
                ExitCode.USAGE_ERROR,
                "invalid-query",
                "Unpaired Unicode surrogate escape inside quoted query key.",
            )
        if 0xDC00 <= unit <= 0xDFFF:
            raise TextCommandFailure(
                ExitCode.USAGE_ERROR,
                "invalid-query",
                "Unpaired low Unicode surrogate escape inside quoted query key.",
            )
        parts.append(chr(unit))
    raise TextCommandFailure(
        ExitCode.USAGE_ERROR,
        "invalid-query",
        "Unterminated quoted key inside query path.",
    )


def parse_query_path(query: str) -> tuple[QuerySegment, ...]:
    """Parse a strict DEC-008 dotted/bracket JSON query path."""
    if not query or not query.strip():
        raise TextCommandFailure(
            ExitCode.USAGE_ERROR,
            "invalid-query",
            "Query path cannot be empty.",
        )
    if len(query) > MAX_QUERY_LENGTH:
        raise TextCommandFailure(
            ExitCode.SAFETY_REFUSAL,
            "limit-exceeded",
            f"Query path exceeds maximum length limit ({MAX_QUERY_LENGTH} characters).",
        )

    pos = 0
    n = len(query)
    segments: list[QuerySegment] = []

    if query[0] == "$":
        pos = 1
        if pos == n:
            return ()
        if query[pos] not in {".", "["}:
            raise TextCommandFailure(
                ExitCode.USAGE_ERROR,
                "invalid-query",
                "Root '$' must be followed by '.' or '[' in query path.",
            )
    elif query[0] != "[":
        match = _IDENT_SEG_RE.match(query, pos)
        if match is None:
            raise TextCommandFailure(
                ExitCode.USAGE_ERROR,
                "invalid-query",
                "Query path must start with '$', an identifier, or '[...]' key.",
            )
        segments.append(KeySegment(match.group(0)))
        pos = match.end()

    while pos < n:
        ch = query[pos]
        if ch == ".":
            pos += 1
            match = _IDENT_SEG_RE.match(query, pos)
            if match is None:
                raise TextCommandFailure(
                    ExitCode.USAGE_ERROR,
                    "invalid-query",
                    f"Invalid dotted property segment at position {pos} in query path.",
                )
            segments.append(KeySegment(match.group(0)))
            pos = match.end()
        elif ch == "[":
            pos += 1
            if pos >= n:
                raise TextCommandFailure(
                    ExitCode.USAGE_ERROR,
                    "invalid-query",
                    "Unterminated '[' segment in query path.",
                )
            if query[pos] == '"':
                key, pos = _parse_bracket_quoted_key(query, pos)
                if pos >= n or query[pos] != "]":
                    raise TextCommandFailure(
                        ExitCode.USAGE_ERROR,
                        "invalid-query",
                        "Expected closing ']' after quoted query key.",
                    )
                pos += 1
                segments.append(KeySegment(key))
            elif query[pos].isdigit():
                end_digits = pos
                while end_digits < n and query[end_digits].isdigit():
                    end_digits += 1
                if end_digits >= n or query[end_digits] != "]":
                    raise TextCommandFailure(
                        ExitCode.USAGE_ERROR,
                        "invalid-query",
                        "Expected non-negative integer index terminated by ']'.",
                    )
                digits = query[pos:end_digits]
                if len(digits) > 1 and digits[0] == "0":
                    raise TextCommandFailure(
                        ExitCode.USAGE_ERROR,
                        "invalid-query",
                        "Leading zeros are not permitted in array index selectors.",
                    )
                if len(digits) > 9 or int(digits) > MAX_QUERY_INDEX:
                    raise TextCommandFailure(
                        ExitCode.SAFETY_REFUSAL,
                        "limit-exceeded",
                        f"Array index exceeds bound ({MAX_QUERY_INDEX}).",
                    )
                segments.append(IndexSegment(int(digits)))
                pos = end_digits + 1
            else:
                raise TextCommandFailure(
                    ExitCode.USAGE_ERROR,
                    "invalid-query",
                    "Unsupported bracket selector; use index or double-quoted key.",
                )
        else:
            raise TextCommandFailure(
                ExitCode.USAGE_ERROR,
                "invalid-query",
                f"Unexpected character '{sanitize_terminal_text(ch)}' in query path.",
            )
        if len(segments) > MAX_QUERY_SEGMENTS:
            raise TextCommandFailure(
                ExitCode.SAFETY_REFUSAL,
                "limit-exceeded",
                f"Query path exceeds maximum segment count ({MAX_QUERY_SEGMENTS}).",
            )

    return tuple(segments)


def evaluate_query(
    root: object, segments: tuple[QuerySegment, ...]
) -> tuple[bool, object, str]:
    """Traverse parsed JSON value strictly using validated query segments."""
    cur = root
    for depth, seg in enumerate(segments):
        if isinstance(seg, KeySegment):
            if not isinstance(cur, dict):
                return (
                    False,
                    None,
                    f"Cannot access property '{sanitize_terminal_text(seg.key)}' on "
                    f"{json_type_name(cur)} at step {depth + 1}.",
                )
            mapping = cast(dict[str, object], cur)
            if seg.key not in mapping:
                return (
                    False,
                    None,
                    f"Property '{sanitize_terminal_text(seg.key)}' was not found.",
                )
            cur = mapping[seg.key]
        else:
            if not isinstance(cur, list):
                return (
                    False,
                    None,
                    f"Cannot apply array index [{seg.index}] to "
                    f"{json_type_name(cur)} at step {depth + 1}.",
                )
            seq = cast(list[object], cur)
            if seg.index >= len(seq):
                return (
                    False,
                    None,
                    f"Array index [{seg.index}] is out of range (length {len(seq)}).",
                )
            cur = seq[seg.index]
    return True, cur, ""


def _canonical_query_string(segments: tuple[QuerySegment, ...]) -> str:
    path = "$"
    for seg in segments:
        if isinstance(seg, KeySegment):
            if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", seg.key):
                path += f".{seg.key}"
            else:
                quoted = serialize_json(seg.key, ensure_ascii=False).decode("utf-8")
                path += f"[{quoted}]"
        else:
            path += f"[{seg.index}]"
    return path


def run_json_query(data: object, ctx: ExecutionContext) -> CommandResult:
    """Execute ``json.query`` read-only with type and precision preservation."""
    request = ensure_json_query_request(data)
    try:
        segments = parse_query_path(request.query)
        canonical_query = _canonical_query_string(segments)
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

        found, selected, fail_reason = evaluate_query(parsed.value, segments)
        if not found:
            finding = Finding(
                kind="unresolved-query-path",
                severity="error",
                item=sanitize_terminal_text(canonical_query),
                code=ExitCode.VALIDATION_FAILURE,
            )
            return CommandResult(
                ctx.command_id,
                results=(Outcome(0, "input", "read"),),
                findings=(finding,),
                message=fail_reason,
                summary_items=(
                    ("Query path", sanitize_terminal_text(canonical_query)),
                    ("Resolved", "No"),
                ),
                sections=(("FINDINGS", (fail_reason,)),),
                notes=("Input file inspected read-only.",),
                data=(
                    ("file", str(input_facts.path)),
                    ("query", request.query),
                    ("canonical_query", canonical_query),
                    ("found", False),
                    ("detail", fail_reason),
                ),
            )

        val_type = json_type_name(selected)
        rendered_bytes = serialize_json(
            selected,
            indent=2,
            sort_keys=False,
            ensure_ascii=False,
            max_output_bytes=ctx.budget.limits.output_bytes,
        )
        rendered_str = rendered_bytes.decode("utf-8")
        val_lines = tuple(content for content, _ in split_lines(rendered_str))
        return CommandResult(
            ctx.command_id,
            results=(Outcome(0, "input", "read"),),
            message="JSON query resolved successfully.",
            summary_items=(
                ("Query path", sanitize_terminal_text(canonical_query)),
                ("Resolved", "Yes"),
                ("Value type", val_type),
            ),
            sections=(("VALUE", val_lines),),
            notes=("Input file inspected read-only.",),
            data=(
                ("file", str(input_facts.path)),
                ("query", request.query),
                ("canonical_query", canonical_query),
                ("found", True),
                ("value_type", val_type),
                ("value", selected),
            ),
        )
    except TextCommandFailure as failure:
        return error_result(ctx, failure)
    except Refused as exc:
        return error_result(ctx, map_refused(exc))
