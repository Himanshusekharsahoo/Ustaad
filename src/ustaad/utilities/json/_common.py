"""Shared RFC 8259 iterative JSON parser, duplicate-key validator, and bounds."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal, localcontext
from typing import Literal, cast

from ustaad.core.contracts import CommandResult, ExecutionContext, Finding, Outcome
from ustaad.core.json_codec import (
    MAX_SERIALIZED_NUMBER_LEN,
    format_json_number,
    format_json_string,
    iterencode_json,
)
from ustaad.core.limits import Refused
from ustaad.core.paths import PathFacts
from ustaad.core.protection import sanitize_terminal_text
from ustaad.exit_codes import ExitCode
from ustaad.utilities.text._common import (
    UTF8_BOM,
    TextCommandFailure,
    build_read_grants,
    build_targets,
    build_write_execution,
    clean_interactive_path,
    decode_strict_utf8,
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

DEFAULT_INDENT = 2
MIN_INDENT = 1
MAX_INDENT = 8
MAX_NUMBER_TOKEN_LEN = 256
MAX_EXPONENT_ABS = 10_000
MAX_JSON_NODES = 200_000
MAX_OBJECT_MEMBERS = 50_000
MAX_ARRAY_ELEMENTS = 100_000
MAX_QUERY_LENGTH = 512
MAX_QUERY_SEGMENTS = 64
MAX_QUERY_INDEX = 1_000_000
MAX_DIFF_OPS = 250_000
DEFAULT_MAX_FINDINGS = 200

_IDENT_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
SINGLE_ESCAPES: dict[str, str] = {
    '"': '"',
    "\\": "\\",
    "/": "/",
    "b": "\b",
    "f": "\f",
    "n": "\n",
    "r": "\r",
    "t": "\t",
}


class JsonValidationError(Exception):
    """Syntax, duplicate-key, or surrogate validation error with source location."""

    def __init__(
        self,
        kind: str,
        message: str,
        *,
        line: int,
        column: int,
        path: str = "$",
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.message = message
        self.line = line
        self.column = column
        self.path = path


@dataclass(frozen=True)
class ParsedJson:
    """Strictly validated JSON value with structural counts and file metadata."""

    value: object
    root_type: str
    node_count: int
    max_depth: int
    physical_lines: int
    has_bom: bool
    raw_bytes: bytes


def json_type_name(value: object) -> str:
    """Return the canonical RFC 8259 type label for any parsed Python JSON value."""
    if value is None:
        return "null"
    if type(value) is bool:
        return "boolean"
    if type(value) is int or isinstance(value, Decimal):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, dict):
        return "object"
    if isinstance(value, list):
        return "array"
    return type(value).__name__


def format_json_path(parent_path: str, key: str) -> str:
    """Format a member key cleanly onto an existing structural path."""
    if _IDENT_KEY_RE.fullmatch(key):
        return f"{parent_path}.{key}"
    quoted = format_json_string(key, ensure_ascii=False)
    return f"{parent_path}[{quoted}]"


def safe_value_preview(value: object, *, max_len: int = 80) -> str:
    """Render a bounded, terminal-safe preview of a JSON value for diagnostics."""
    if isinstance(value, dict):
        return f"<object ({len(cast(dict[object, object], value))} keys)>"
    if isinstance(value, list):
        return f"<array ({len(cast(list[object], value))} items)>"
    if value is None:
        return "null"
    if type(value) is bool:
        return "true" if value else "false"
    if type(value) is int or isinstance(value, Decimal):
        raw = str(value)
    elif isinstance(value, str):
        raw = format_json_string(value, ensure_ascii=False)
    else:  # pragma: no cover
        raw = str(value)
    safe = sanitize_terminal_text(raw)
    if len(safe) > max_len:
        return safe[: max_len - 3] + "..."
    return safe


@dataclass
class _ObjFrame:
    obj: dict[str, object]
    path: str
    state: Literal["key_or_end", "colon", "value", "comma_or_end"] = "key_or_end"
    pending_key: str = ""
    pending_key_line: int = 1
    pending_key_col: int = 1


@dataclass
class _ArrFrame:
    arr: list[object]
    path: str
    state: Literal["value_or_end", "comma_or_end"] = "value_or_end"


@dataclass
class _Scanner:
    text: str
    length: int = field(init=False)
    pos: int = 0
    line: int = 1
    line_start: int = 0

    def __post_init__(self) -> None:
        self.length = len(self.text)

    @property
    def column(self) -> int:
        return self.pos - self.line_start + 1

    def skip_ws(self) -> None:
        text = self.text
        n = self.length
        while self.pos < n:
            ch = text[self.pos]
            if ch in {" ", "\t", "\r"}:
                self.pos += 1
            elif ch == "\n":
                self.pos += 1
                self.line += 1
                self.line_start = self.pos
            else:
                break

    def _parse_hex4(self, line: int, col: int) -> int:
        if self.pos + 4 > self.length:
            raise JsonValidationError(
                "invalid-escape",
                f"Incomplete Unicode escape sequence at line {line}, column {col}.",
                line=line,
                column=col,
            )
        chunk = self.text[self.pos : self.pos + 4]
        try:
            code = int(chunk, 16)
        except ValueError:
            safe_chunk = sanitize_terminal_text(chunk)
            raise JsonValidationError(
                "invalid-escape",
                f"Invalid hex digits '\\u{safe_chunk}' at {line}:{col}.",
                line=line,
                column=col,
            ) from None
        if any(c not in "0123456789abcdefABCDEF" for c in chunk):
            safe_chunk = sanitize_terminal_text(chunk)
            raise JsonValidationError(
                "invalid-escape",
                f"Invalid Unicode escape '\\u{safe_chunk}' at {line}:{col}.",
                line=line,
                column=col,
            )
        self.pos += 4
        return code

    def parse_string(self) -> tuple[str, int, int]:
        start_line = self.line
        start_col = self.column
        self.pos += 1  # consume opening '"'
        parts: list[str] = []
        text = self.text
        n = self.length
        while self.pos < n:
            ch = text[self.pos]
            if ch == '"':
                self.pos += 1
                return "".join(parts), start_line, start_col
            code_pt = ord(ch)
            if code_pt < 0x20:
                raise JsonValidationError(
                    "invalid-string",
                    "Unescaped control character in JSON string "
                    f"at line {self.line}, column {self.column}.",
                    line=self.line,
                    column=self.column,
                )
            if 0xD800 <= code_pt <= 0xDFFF:
                raise JsonValidationError(
                    "unpaired-surrogate",
                    "Unpaired Unicode surrogate character in JSON string "
                    f"at line {self.line}, column {self.column}.",
                    line=self.line,
                    column=self.column,
                )
            if ch != "\\":
                parts.append(ch)
                self.pos += 1
                continue

            esc_line, esc_col = self.line, self.column
            self.pos += 1
            if self.pos >= n:
                raise JsonValidationError(
                    "unterminated-string",
                    "Unterminated escape in JSON string "
                    f"at line {esc_line}, column {esc_col}.",
                    line=esc_line,
                    column=esc_col,
                )
            esc = text[self.pos]
            self.pos += 1
            mapped = SINGLE_ESCAPES.get(esc)
            if mapped is not None:
                parts.append(mapped)
                continue
            if esc != "u":
                raise JsonValidationError(
                    "invalid-escape",
                    f"Invalid JSON escape '\\{sanitize_terminal_text(esc)}' "
                    f"at line {esc_line}, column {esc_col}.",
                    line=esc_line,
                    column=esc_col,
                )
            unit = self._parse_hex4(esc_line, esc_col)
            if 0xD800 <= unit <= 0xDBFF:
                if (
                    self.pos + 2 <= n
                    and text[self.pos] == "\\"
                    and text[self.pos + 1] == "u"
                ):
                    low_line, low_col = self.line, self.column
                    self.pos += 2
                    low = self._parse_hex4(low_line, low_col)
                    if 0xDC00 <= low <= 0xDFFF:
                        combined = 0x10000 + ((unit - 0xD800) << 10) + (low - 0xDC00)
                        parts.append(chr(combined))
                        continue
                raise JsonValidationError(
                    "unpaired-surrogate",
                    "Unpaired high Unicode surrogate escape "
                    f"at line {esc_line}, column {esc_col}.",
                    line=esc_line,
                    column=esc_col,
                )
            if 0xDC00 <= unit <= 0xDFFF:
                raise JsonValidationError(
                    "unpaired-surrogate",
                    "Unpaired low Unicode surrogate escape "
                    f"at line {esc_line}, column {esc_col}.",
                    line=esc_line,
                    column=esc_col,
                )
            parts.append(chr(unit))

        raise JsonValidationError(
            "unterminated-string",
            "Unterminated JSON string starting "
            f"at line {start_line}, column {start_col}.",
            line=start_line,
            column=start_col,
        )

    def parse_number(
        self,
        *,
        max_number_len: int,
        max_exponent: int,
    ) -> int | Decimal:
        start = self.pos
        start_line = self.line
        start_col = self.column
        text = self.text
        n = self.length

        if text[self.pos] == "-":
            self.pos += 1
            if self.pos >= n:
                raise JsonValidationError(
                    "json-syntax",
                    f"Incomplete number literal at {start_line}:{start_col}.",
                    line=start_line,
                    column=start_col,
                )
            if text[self.pos : self.pos + 8] == "Infinity":
                raise JsonValidationError(
                    "nonstandard-number",
                    "Non-standard numeric constant '-Infinity' "
                    f"at line {start_line}, column {start_col}.",
                    line=start_line,
                    column=start_col,
                )

        if self.pos >= n or not text[self.pos].isdigit():
            raise JsonValidationError(
                "json-syntax",
                f"Invalid number literal at line {start_line}, column {start_col}.",
                line=start_line,
                column=start_col,
            )

        if text[self.pos] == "0":
            self.pos += 1
            if self.pos < n and text[self.pos].isdigit():
                raise JsonValidationError(
                    "json-syntax",
                    "Leading zero is not permitted in JSON numbers "
                    f"at line {start_line}, column {start_col}.",
                    line=start_line,
                    column=start_col,
                )
        else:
            while self.pos < n and text[self.pos].isdigit():
                self.pos += 1

        is_decimal = False
        if self.pos < n and text[self.pos] == ".":
            is_decimal = True
            self.pos += 1
            if self.pos >= n or not text[self.pos].isdigit():
                raise JsonValidationError(
                    "json-syntax",
                    "Missing fractional digits in number "
                    f"at line {self.line}, column {self.column}.",
                    line=self.line,
                    column=self.column,
                )
            while self.pos < n and text[self.pos].isdigit():
                self.pos += 1

        exp_start: int | None = None
        if self.pos < n and text[self.pos] in {"e", "E"}:
            is_decimal = True
            self.pos += 1
            if self.pos < n and text[self.pos] in {"+", "-"}:
                self.pos += 1
            exp_start = self.pos
            if self.pos >= n or not text[self.pos].isdigit():
                raise JsonValidationError(
                    "json-syntax",
                    "Missing exponent digits in number "
                    f"at line {self.line}, column {self.column}.",
                    line=self.line,
                    column=self.column,
                )
            while self.pos < n and text[self.pos].isdigit():
                self.pos += 1

        token = text[start : self.pos]
        if len(token) > max_number_len:
            raise TextCommandFailure(
                ExitCode.SAFETY_REFUSAL,
                "limit-exceeded",
                f"JSON number token exceeds {max_number_len}-char limit "
                f"at line {start_line}.",
            )
        if exp_start is not None:
            exp_digits = text[exp_start : self.pos]
            if len(exp_digits.lstrip("0")) > 6 or int(exp_digits) > max_exponent:
                raise TextCommandFailure(
                    ExitCode.SAFETY_REFUSAL,
                    "limit-exceeded",
                    f"JSON numeric exponent exceeds limit ({max_exponent}) "
                    f"at line {start_line}.",
                )
        if is_decimal:
            return Decimal(token)
        return int(token)

    def parse_keyword(self) -> object:
        start_line, start_col = self.line, self.column
        text = self.text
        for lit, val in (("true", True), ("false", False), ("null", None)):
            if text.startswith(lit, self.pos):
                end = self.pos + len(lit)
                if end == self.length or not (text[end].isalnum() or text[end] == "_"):
                    self.pos = end
                    return val
        for bad in ("NaN", "Infinity"):
            if text.startswith(bad, self.pos):
                raise JsonValidationError(
                    "nonstandard-number",
                    f"Non-standard numeric constant '{bad}' "
                    f"at line {start_line}, column {start_col}.",
                    line=start_line,
                    column=start_col,
                )
        snippet = sanitize_terminal_text(text[self.pos : self.pos + 12])
        raise JsonValidationError(
            "json-syntax",
            f"Unexpected token '{snippet}' at line {start_line}, column {start_col}.",
            line=start_line,
            column=start_col,
        )


def parse_json_strict(
    text: str,
    *,
    raw_bytes: bytes = b"",
    has_bom: bool = False,
    max_depth: int = 32,
    max_nodes: int = MAX_JSON_NODES,
    max_members: int = MAX_OBJECT_MEMBERS,
    max_elements: int = MAX_ARRAY_ELEMENTS,
    max_number_len: int = MAX_NUMBER_TOKEN_LEN,
    max_exponent: int = MAX_EXPONENT_ABS,
) -> ParsedJson:
    """Iteratively parse RFC 8259 JSON with strict duplicate-key & resource limits."""
    scanner = _Scanner(text)
    scanner.skip_ws()
    if scanner.pos >= scanner.length:
        raise JsonValidationError(
            "empty-json",
            "Input contains no JSON document.",
            line=scanner.line,
            column=scanner.column,
        )

    stack: list[_ObjFrame | _ArrFrame] = []
    node_count = 0
    observed_max_depth = 0
    root_assigned = False
    root_value: object = None

    def _charge_node(depth: int) -> None:
        nonlocal node_count, observed_max_depth
        node_count += 1
        if node_count > max_nodes:
            raise TextCommandFailure(
                ExitCode.SAFETY_REFUSAL,
                "limit-exceeded",
                f"JSON document exceeds maximum node limit ({max_nodes}).",
            )
        if depth > observed_max_depth:
            observed_max_depth = depth

    def _attach_value(val: object, is_container: bool = False) -> None:
        nonlocal root_assigned, root_value
        if not stack:
            if not is_container:
                _charge_node(0)
            root_value = val
            root_assigned = True
            return
        parent = stack[-1]
        if isinstance(parent, _ObjFrame):
            if not is_container:
                _charge_node(len(stack))
            parent.obj[parent.pending_key] = val
            parent.state = "comma_or_end"
        else:
            if len(parent.arr) >= max_elements:
                raise TextCommandFailure(
                    ExitCode.SAFETY_REFUSAL,
                    "limit-exceeded",
                    f"JSON array exceeds element limit ({max_elements}) "
                    f"at {parent.path}.",
                )
            if not is_container:
                _charge_node(len(stack))
            parent.arr.append(val)
            parent.state = "comma_or_end"

    def _parse_scalar_or_open() -> None:
        scanner.skip_ws()
        if scanner.pos >= scanner.length:
            raise JsonValidationError(
                "json-syntax",
                "Unexpected end of input while expecting a JSON value "
                f"at line {scanner.line}, column {scanner.column}.",
                line=scanner.line,
                column=scanner.column,
            )
        ch = scanner.text[scanner.pos]
        if ch == "{":
            open_line = scanner.line
            next_depth = len(stack)
            if next_depth > max_depth:
                raise TextCommandFailure(
                    ExitCode.SAFETY_REFUSAL,
                    "limit-exceeded",
                    f"JSON nesting depth exceeds limit ({max_depth}) "
                    f"at line {open_line}.",
                )
            _charge_node(next_depth)
            path = (
                "$"
                if not stack
                else (
                    format_json_path(stack[-1].path, stack[-1].pending_key)
                    if isinstance(stack[-1], _ObjFrame)
                    else f"{stack[-1].path}[{len(stack[-1].arr)}]"
                )
            )
            obj: dict[str, object] = {}
            _attach_value(obj, is_container=True)
            scanner.pos += 1
            stack.append(_ObjFrame(obj=obj, path=path))
            return
        if ch == "[":
            open_line = scanner.line
            next_depth = len(stack)
            if next_depth > max_depth:
                raise TextCommandFailure(
                    ExitCode.SAFETY_REFUSAL,
                    "limit-exceeded",
                    f"JSON nesting depth exceeds limit ({max_depth}) "
                    f"at line {open_line}.",
                )
            _charge_node(next_depth)
            path = (
                "$"
                if not stack
                else (
                    format_json_path(stack[-1].path, stack[-1].pending_key)
                    if isinstance(stack[-1], _ObjFrame)
                    else f"{stack[-1].path}[{len(stack[-1].arr)}]"
                )
            )
            arr: list[object] = []
            _attach_value(arr, is_container=True)
            scanner.pos += 1
            stack.append(_ArrFrame(arr=arr, path=path))
            return
        if ch == '"':
            s_val, _, _ = scanner.parse_string()
            _attach_value(s_val)
            return
        if ch == "-" or ch.isdigit():
            num_val = scanner.parse_number(
                max_number_len=max_number_len, max_exponent=max_exponent
            )
            _attach_value(num_val)
            return
        if ch == "/" and (
            scanner.text.startswith("//", scanner.pos)
            or scanner.text.startswith("/*", scanner.pos)
        ):
            raise JsonValidationError(
                "json-comment",
                "Comments are not permitted in standard JSON "
                f"at line {scanner.line}, column {scanner.column}.",
                line=scanner.line,
                column=scanner.column,
            )
        if ch in {"]", "}"}:
            raise JsonValidationError(
                "trailing-comma",
                f"Trailing comma or unexpected '{ch}' "
                f"at line {scanner.line}, column {scanner.column}.",
                line=scanner.line,
                column=scanner.column,
            )
        _attach_value(scanner.parse_keyword())

    _parse_scalar_or_open()

    while stack:
        scanner.skip_ws()
        if scanner.pos >= scanner.length:
            raise JsonValidationError(
                "unterminated-container",
                "Unexpected end of input before closing delimiter "
                f"at line {scanner.line}, column {scanner.column}.",
                line=scanner.line,
                column=scanner.column,
            )
        top = stack[-1]
        ch = scanner.text[scanner.pos]
        if ch == "/" and (
            scanner.text.startswith("//", scanner.pos)
            or scanner.text.startswith("/*", scanner.pos)
        ):
            raise JsonValidationError(
                "json-comment",
                "Comments are not permitted in standard JSON "
                f"at line {scanner.line}, column {scanner.column}.",
                line=scanner.line,
                column=scanner.column,
            )
        if isinstance(top, _ObjFrame):
            if top.state == "key_or_end":
                if ch == "}":
                    scanner.pos += 1
                    stack.pop()
                    continue
                if ch != '"':
                    raise JsonValidationError(
                        "json-syntax",
                        "Expected object property string or '}' "
                        f"at line {scanner.line}, column {scanner.column}.",
                        line=scanner.line,
                        column=scanner.column,
                        path=top.path,
                    )
                if len(top.obj) >= max_members:
                    raise TextCommandFailure(
                        ExitCode.SAFETY_REFUSAL,
                        "limit-exceeded",
                        f"JSON object exceeds member limit ({max_members}) "
                        f"at {top.path}.",
                    )
                key_str, k_line, k_col = scanner.parse_string()
                if key_str in top.obj:
                    key_path = format_json_path(top.path, key_str)
                    raise JsonValidationError(
                        "duplicate-key",
                        f"Duplicate object key {safe_value_preview(key_str)} "
                        f"at {sanitize_terminal_text(key_path)} "
                        f"(line {k_line}, column {k_col}).",
                        line=k_line,
                        column=k_col,
                        path=key_path,
                    )
                top.pending_key = key_str
                top.pending_key_line = k_line
                top.pending_key_col = k_col
                top.state = "colon"
                continue
            if top.state == "colon":
                if ch != ":":
                    raise JsonValidationError(
                        "json-syntax",
                        "Expected ':' after object key "
                        f"at line {scanner.line}, column {scanner.column}.",
                        line=scanner.line,
                        column=scanner.column,
                        path=top.path,
                    )
                scanner.pos += 1
                top.state = "value"
                _parse_scalar_or_open()
                continue
            # top.state == "comma_or_end"
            if ch == "}":
                scanner.pos += 1
                stack.pop()
                continue
            if ch != ",":
                raise JsonValidationError(
                    "json-syntax",
                    "Expected ',' or '}' in object "
                    f"at line {scanner.line}, column {scanner.column}.",
                    line=scanner.line,
                    column=scanner.column,
                    path=top.path,
                )
            scanner.pos += 1
            scanner.skip_ws()
            if scanner.pos < scanner.length and scanner.text[scanner.pos] == "}":
                raise JsonValidationError(
                    "trailing-comma",
                    "Trailing comma in object before '}' "
                    f"at line {scanner.line}, column {scanner.column}.",
                    line=scanner.line,
                    column=scanner.column,
                    path=top.path,
                )
            top.state = "key_or_end"
            continue

        # Array frame
        if top.state == "value_or_end":
            if ch == "]":
                scanner.pos += 1
                stack.pop()
                continue
            _parse_scalar_or_open()
            continue
        if ch == "]":
            scanner.pos += 1
            stack.pop()
            continue
        if ch != ",":
            raise JsonValidationError(
                "json-syntax",
                "Expected ',' or ']' in array "
                f"at line {scanner.line}, column {scanner.column}.",
                line=scanner.line,
                column=scanner.column,
                path=top.path,
            )
        scanner.pos += 1
        scanner.skip_ws()
        if scanner.pos < scanner.length and scanner.text[scanner.pos] == "]":
            raise JsonValidationError(
                "trailing-comma",
                "Trailing comma in array before ']' "
                f"at line {scanner.line}, column {scanner.column}.",
                line=scanner.line,
                column=scanner.column,
                path=top.path,
            )
        _parse_scalar_or_open()

    assert root_assigned
    scanner.skip_ws()
    if scanner.pos < scanner.length:
        if scanner.text.startswith(("//", "/*"), scanner.pos):
            raise JsonValidationError(
                "json-comment",
                "Trailing comment after root JSON value "
                f"at line {scanner.line}, column {scanner.column}.",
                line=scanner.line,
                column=scanner.column,
            )
        raise JsonValidationError(
            "trailing-data",
            "Unexpected trailing content after root JSON value "
            f"at line {scanner.line}, column {scanner.column}.",
            line=scanner.line,
            column=scanner.column,
        )

    return ParsedJson(
        value=root_value,
        root_type=json_type_name(root_value),
        node_count=node_count,
        max_depth=observed_max_depth,
        physical_lines=len(split_lines(text)),
        has_bom=has_bom,
        raw_bytes=raw_bytes,
    )


def parse_json_bytes(
    raw_bytes: bytes,
    *,
    label: str = "Input file",
    max_depth: int = 32,
) -> ParsedJson:
    """Decode strict UTF-8 (preserving optional BOM) and parse JSON safely."""
    text, has_bom = decode_strict_utf8(raw_bytes, label=label)
    return parse_json_strict(
        text, raw_bytes=raw_bytes, has_bom=has_bom, max_depth=max_depth
    )


def load_and_parse_json(
    input_path: str,
    ctx: ExecutionContext,
    *,
    label: str = "Input file",
) -> tuple[PathFacts, ParsedJson]:
    """Validate path, read safely within budget, and parse JSON strictly."""
    input_facts = validate_input_path(input_path, ctx, label=label)
    raw_bytes = read_input_safe(input_facts, ctx, label=label.lower())
    parsed = parse_json_bytes(raw_bytes, label=label, max_depth=ctx.budget.limits.depth)
    return input_facts, parsed


def serialize_json(
    value: object,
    *,
    indent: int | None = None,
    sort_keys: bool = False,
    ensure_ascii: bool = False,
    trailing_newline: bool = False,
    max_output_bytes: int | None = None,
) -> bytes:
    """Serialize any valid JSON value to bounded UTF-8 bytes preserving precision."""
    buf = bytearray()
    for chunk in iterencode_json(
        value,
        indent=indent,
        sort_keys=sort_keys,
        ensure_ascii=ensure_ascii,
        max_number_len=MAX_SERIALIZED_NUMBER_LEN,
    ):
        encoded = chunk.encode("utf-8")
        if max_output_bytes is not None and len(buf) + len(encoded) > max_output_bytes:
            raise TextCommandFailure(
                ExitCode.SAFETY_REFUSAL,
                "limit-exceeded",
                "Serialized JSON output exceeds configured output byte limit.",
            )
        buf.extend(encoded)
    if trailing_newline:
        if max_output_bytes is not None and len(buf) + 1 > max_output_bytes:
            raise TextCommandFailure(
                ExitCode.SAFETY_REFUSAL,
                "limit-exceeded",
                "Serialized JSON output exceeds configured output byte limit.",
            )
        buf.append(0x0A)
    return bytes(buf)


def canonical_decimal(value: int | Decimal) -> Decimal:
    """Convert any parsed JSON number into an exact precision-preserving Decimal key."""
    d: Decimal = value if isinstance(value, Decimal) else Decimal(value)
    if d == 0:
        return Decimal(0)
    digits = len(d.as_tuple().digits)
    with localcontext() as ctx:
        ctx.prec = max(28, digits + 16)
        return d.normalize()


def numbers_equal(a: int | Decimal, b: int | Decimal) -> bool:
    """Compare two JSON numbers exactly without float rounding."""
    return canonical_decimal(a) == canonical_decimal(b)


def resolve_finding_budget(ctx: ExecutionContext) -> int:
    """Return bounded finding limit honoring both policy ceiling and user config."""
    return max(1, min(ctx.budget.limits.findings, DEFAULT_MAX_FINDINGS))


def validation_error_result(
    ctx: ExecutionContext,
    err: JsonValidationError,
    *,
    file_label: str = "input",
    source_path: str | None = None,
    file_size_bytes: int | None = None,
) -> CommandResult:
    """Build a structured ``VALIDATION_FAILURE`` result from ``JsonValidationError``."""
    summary: list[tuple[str, str]] = [
        ("Validity", "Invalid"),
        ("Root type", "Unknown"),
    ]
    if file_size_bytes is not None:
        summary.append(("Input size", format_byte_size(file_size_bytes)))
    summary.extend(
        [
            ("Duplicate key", "Yes" if err.kind == "duplicate-key" else "No"),
            ("Line", str(err.line)),
            ("Column", str(err.column)),
        ]
    )
    json_data: list[tuple[str, object]] = []
    if source_path is not None:
        json_data.append(("file", source_path))
    json_data.extend(
        [
            ("valid", False),
            ("error_kind", err.kind),
            ("duplicate_key", err.kind == "duplicate-key"),
            ("line", err.line),
            ("column", err.column),
            ("path", sanitize_terminal_text(err.path)),
            ("detail", sanitize_terminal_text(err.message)),
        ]
    )
    finding = Finding(
        kind=err.kind,
        severity="error",
        item=f"line:{err.line}:col:{err.column}",
        code=ExitCode.VALIDATION_FAILURE,
    )
    return CommandResult(
        ctx.command_id,
        results=(Outcome(0, file_label, "read"),),
        findings=(finding,),
        message=sanitize_terminal_text(err.message),
        summary_items=tuple(summary),
        sections=(("FINDINGS", (sanitize_terminal_text(err.message),)),),
        notes=("Input file inspected read-only; no file modifications occurred.",),
        data=tuple(json_data),
    )


__all__ = [
    "DEFAULT_INDENT",
    "DEFAULT_MAX_FINDINGS",
    "MAX_ARRAY_ELEMENTS",
    "MAX_DIFF_OPS",
    "MAX_EXPONENT_ABS",
    "MAX_INDENT",
    "MAX_JSON_NODES",
    "MAX_NUMBER_TOKEN_LEN",
    "MAX_OBJECT_MEMBERS",
    "MAX_QUERY_INDEX",
    "MAX_QUERY_LENGTH",
    "MAX_QUERY_SEGMENTS",
    "MIN_INDENT",
    "SINGLE_ESCAPES",
    "UTF8_BOM",
    "JsonValidationError",
    "ParsedJson",
    "Refused",
    "TextCommandFailure",
    "build_read_grants",
    "build_targets",
    "build_write_execution",
    "canonical_decimal",
    "clean_interactive_path",
    "decode_strict_utf8",
    "error_result",
    "execute_safe_write",
    "format_byte_size",
    "format_json_number",
    "format_json_path",
    "format_json_string",
    "iterencode_json",
    "json_type_name",
    "load_and_parse_json",
    "map_refused",
    "numbers_equal",
    "parse_json_bytes",
    "parse_json_strict",
    "preflight_input_path",
    "preflight_output_path",
    "read_input_safe",
    "resolve_finding_budget",
    "resolve_user_path",
    "safe_value_preview",
    "serialize_json",
    "validate_input_path",
    "validate_output_path",
    "validation_error_result",
]
