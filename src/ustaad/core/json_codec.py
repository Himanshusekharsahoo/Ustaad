"""Iterative precision-preserving JSON encoder supporting int and Decimal."""

from __future__ import annotations

import json.encoder
import math
from collections.abc import Iterator
from decimal import Decimal
from typing import cast

MAX_SERIALIZED_NUMBER_LEN = 320


def _contains_surrogate(text: str) -> bool:
    return any(0xD800 <= ord(ch) <= 0xDFFF for ch in text)


def format_json_string(value: str, *, ensure_ascii: bool = False) -> str:
    """Encode a Python string into a RFC 8259 JSON string literal."""
    if _contains_surrogate(value):
        raise ValueError("unpaired-surrogate")
    if ensure_ascii:
        return json.encoder.encode_basestring_ascii(value)
    return json.encoder.encode_basestring(value)


def format_json_number(
    value: int | Decimal | float,
    *,
    max_number_len: int = MAX_SERIALIZED_NUMBER_LEN,
) -> str:
    """Format a finite JSON number without binary float rounding or string quoting."""
    if isinstance(value, int) and not isinstance(value, bool):
        rendered = str(int(value))
    elif isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("non-finite-number")
        rendered = str(value)
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("non-finite-number")
        rendered = json.dumps(value, allow_nan=False)
    else:  # pragma: no cover
        raise TypeError("unsupported numeric type")
    if len(rendered) > max_number_len:
        raise ValueError("number-token-limit")
    return rendered


def iterencode_json(
    value: object,
    *,
    indent: int | None = None,
    sort_keys: bool = False,
    ensure_ascii: bool = False,
    max_number_len: int = MAX_SERIALIZED_NUMBER_LEN,
) -> Iterator[str]:
    """Stream valid JSON chunks iteratively while preserving int/Decimal precision."""
    if indent is not None and (isinstance(indent, bool) or indent < 0):
        raise ValueError("indent")

    # Stack items: ("val", depth, obj) or ("lit", text)
    stack: list[tuple[str, int, object]] = [("val", 0, value)]
    item_sep = "," if indent is None else ",\n"
    kv_sep = ":" if indent is None else ": "

    while stack:
        kind, depth, payload = stack.pop()
        if kind == "lit":
            yield cast(str, payload)
            continue

        if payload is None:
            yield "null"
        elif type(payload) is bool:
            yield "true" if payload else "false"
        elif isinstance(payload, (int, Decimal, float)):
            yield format_json_number(payload, max_number_len=max_number_len)
        elif isinstance(payload, str):
            yield format_json_string(payload, ensure_ascii=ensure_ascii)
        elif isinstance(payload, (list, tuple)):
            seq = cast(list[object] | tuple[object, ...], payload)
            if not seq:
                yield "[]"
                continue
            child_depth = depth + 1
            if indent is None:
                yield "["
                stack.append(("lit", depth, "]"))
                for idx in range(len(seq) - 1, -1, -1):
                    stack.append(("val", child_depth, seq[idx]))
                    if idx > 0:
                        stack.append(("lit", depth, item_sep))
            else:
                pad_child = " " * (indent * child_depth)
                pad_cur = " " * (indent * depth)
                yield "[\n" + pad_child
                stack.append(("lit", depth, "\n" + pad_cur + "]"))
                for idx in range(len(seq) - 1, -1, -1):
                    stack.append(("val", child_depth, seq[idx]))
                    if idx > 0:
                        stack.append(("lit", depth, item_sep + pad_child))
        elif isinstance(payload, dict):
            mapping = cast(dict[object, object], payload)
            raw_items: list[tuple[str, object]] = []
            for k, v in mapping.items():
                if not isinstance(k, str):
                    raise TypeError("JSON object keys must be strings")
                raw_items.append((k, v))
            if sort_keys:
                raw_items.sort(key=lambda kv: kv[0])
            if not raw_items:
                yield "{}"
                continue
            child_depth = depth + 1
            if indent is None:
                yield "{"
                stack.append(("lit", depth, "}"))
                for idx in range(len(raw_items) - 1, -1, -1):
                    k_str, v_obj = raw_items[idx]
                    stack.append(("val", child_depth, v_obj))
                    stack.append(
                        (
                            "lit",
                            depth,
                            format_json_string(k_str, ensure_ascii=ensure_ascii)
                            + kv_sep,
                        )
                    )
                    if idx > 0:
                        stack.append(("lit", depth, item_sep))
            else:
                pad_child = " " * (indent * child_depth)
                pad_cur = " " * (indent * depth)
                yield "{\n" + pad_child
                stack.append(("lit", depth, "\n" + pad_cur + "}"))
                for idx in range(len(raw_items) - 1, -1, -1):
                    k_str, v_obj = raw_items[idx]
                    stack.append(("val", child_depth, v_obj))
                    stack.append(
                        (
                            "lit",
                            depth,
                            format_json_string(k_str, ensure_ascii=ensure_ascii)
                            + kv_sep,
                        )
                    )
                    if idx > 0:
                        stack.append(("lit", depth, item_sep + pad_child))
        else:
            raise TypeError(
                f"Object of type {type(payload).__name__} is not JSON serializable"
            )
