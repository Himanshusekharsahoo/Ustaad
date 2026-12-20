"""Bounded, safe CSV inspection, validation, transformation, and conversion."""

# CSV rows are intentionally dynamic records; all input and output remains bounded.
# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false, reportArgumentType=false, reportUnknownMemberType=false, reportAttributeAccessIssue=false, reportGeneralTypeIssues=false
from __future__ import annotations

import csv as stdcsv
import io
import json
import math
import re
import statistics
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, replace
from functools import wraps
from typing import Any, Concatenate, ParamSpec, cast

from ustaad.core.contracts import CommandResult, ExecutionContext, Finding
from ustaad.core.limits import Refused
from ustaad.exit_codes import ExitCode
from ustaad.utilities.text._common import (
    TextCommandFailure,
    decode_strict_utf8,
    error_result,
    execute_safe_write,
    map_refused,
    read_input_safe,
    validate_input_path,
    validate_output_path,
)

MAX_ROWS = 100_000
MAX_COLUMNS = 1_000
MAX_SAMPLE = 20
_FORMULA_PREFIXES = ("=", "+", "-", "@")


@dataclass
class Table:
    headers: list[str]
    rows: list[list[str]]
    encoding: str
    delimiter: str
    quotechar: str
    header_detected: bool
    malformed: list[str]
    formula_cells: list[tuple[int, str]]


_P = ParamSpec("_P")


def _guard(
    fn: Callable[Concatenate[ExecutionContext, _P], CommandResult],
) -> Callable[Concatenate[ExecutionContext, _P], CommandResult]:
    """Preserve domain codes. Unexpected failures go to the shared dispatcher."""

    @wraps(fn)
    def guarded(
        ctx: ExecutionContext, *args: _P.args, **kwargs: _P.kwargs
    ) -> CommandResult:
        try:
            return fn(ctx, *args, **kwargs)
        except TextCommandFailure as exc:
            failure = exc
        except Refused as exc:
            failure = map_refused(exc)
        except (OSError, UnicodeError, stdcsv.Error, OverflowError):
            failure = TextCommandFailure(
                ExitCode.INPUT_ERROR, "csv-input", "Unable to process CSV input."
            )
        return replace(error_result(ctx, failure), data=(("complete", False),))

    return guarded


def _usage(kind: str, message: str) -> TextCommandFailure:
    return TextCommandFailure(ExitCode.USAGE_ERROR, kind, message)


def _table_limit() -> TextCommandFailure:
    return TextCommandFailure(
        ExitCode.SAFETY_REFUSAL,
        "limit-exceeded",
        "CSV row or column limit exceeded.",
    )


def _decode(raw: bytes) -> tuple[str, str]:
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16"), "utf-16"
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig"), "utf-8-bom"
    text, _ = decode_strict_utf8(raw, label="CSV input")
    return text, "utf-8"


def _dialect(text: str, delimiter: str | None = None) -> tuple[Any, str]:
    if delimiter is not None:
        if len(delimiter) != 1 or delimiter in "\r\n\x00":
            raise _usage("invalid-delimiter", "Use one non-newline delimiter.")
        return stdcsv.excel, delimiter
    try:
        detected = stdcsv.Sniffer().sniff(
            text[: min(len(text), 65_536)], delimiters=",;\t|"
        )
        return detected, detected.delimiter
    except stdcsv.Error:
        return stdcsv.excel, ","


def _header_guess(rows: list[list[str]]) -> bool:
    if len(rows) < 2 or not rows[0] or len(set(rows[0])) != len(rows[0]):
        return False
    return all(cell.strip() and _number(cell) is None for cell in rows[0])


def _number(value: str) -> int | float | None:
    text = value.strip()
    if not text:
        return None
    try:
        if any(ch in text for ch in ".eE"):
            result = float(text)
            return result if math.isfinite(result) else None
        return int(text)
    except ValueError:
        return None


def _load(
    ctx: ExecutionContext,
    path: str,
    *,
    delimiter: str | None = None,
    has_header: bool | None = None,
) -> Table:
    facts = validate_input_path(path, ctx, label="CSV input")
    text, encoding = _decode(read_input_safe(facts, ctx, label="CSV input"))
    dialect, delim = _dialect(text, delimiter)
    reader_kwargs = {"delimiter": delim} if delimiter else {}
    reader = stdcsv.reader(
        io.StringIO(text, newline=""), dialect, strict=True, **reader_kwargs
    )
    rows: list[list[str]] = []
    malformed: list[str] = []
    try:
        for row in reader:
            if len(rows) >= MAX_ROWS or len(row) > MAX_COLUMNS:
                raise _table_limit()
            ctx.budget.checkpoint()
            rows.append(row)
    except stdcsv.Error as exc:
        malformed.append(
            f"row {reader.line_num}: malformed CSV record ({type(exc).__name__})"
        )
    if not rows:
        return Table(
            [],
            [],
            encoding,
            delim,
            getattr(dialect, "quotechar", '"'),
            False,
            malformed,
            [],
        )
    detected = _header_guess(rows) if has_header is None else has_header
    headers = (
        rows[0]
        if detected
        else [f"column_{i + 1}" for i in range(max(map(len, rows), default=0))]
    )
    data_rows = rows[1:] if detected else rows
    formulas = [
        (index, headers[i] if i < len(headers) else f"column_{i + 1}")
        for index, row in enumerate(data_rows, 1)
        for i, value in enumerate(row)
        if _formula(value)
    ]
    return Table(
        headers,
        data_rows,
        encoding,
        delim,
        getattr(dialect, "quotechar", '"'),
        detected,
        malformed,
        formulas,
    )


def _formula(value: str) -> bool:
    return bool(value) and value[0] in _FORMULA_PREFIXES and _number(value) is None


def _result(
    ctx: ExecutionContext,
    message: str,
    data: dict[str, object],
    findings: tuple[Finding, ...] = (),
) -> CommandResult:
    return CommandResult(
        ctx.command_id,
        message=message,
        data=tuple(data.items()),
        findings=findings,
        summary_items=tuple(
            (k, str(v)) for k, v in data.items() if isinstance(v, (str, int, bool))
        ),
    )


def _headers_findings(table: Table) -> list[Finding]:
    findings: list[Finding] = []
    if not table.headers:
        findings.append(Finding("missing-header", "error"))
    seen: set[str] = set()
    for header in table.headers:
        if not header.strip():
            findings.append(Finding("missing-header", "error"))
        if header in seen:
            findings.append(Finding("duplicate-header", "error", header))
        seen.add(header)
    return findings


@_guard
def run_inspect(
    ctx: ExecutionContext,
    target: str,
    sample: int = 5,
    delimiter: str | None = None,
    has_header: bool | None = None,
    **_: object,
) -> CommandResult:
    table = _load(ctx, target, delimiter=delimiter, has_header=has_header)
    types = {
        header: _infer([row[i] for row in table.rows if i < len(row)])
        for i, header in enumerate(table.headers)
    }
    return _result(
        ctx,
        "CSV inspected.",
        {
            "encoding": table.encoding,
            "delimiter": table.delimiter,
            "quotechar": table.quotechar,
            "header_detected": table.header_detected,
            "columns": len(table.headers),
            "rows": len(table.rows),
            "headers": table.headers,
            "sample": table.rows[: min(sample, MAX_SAMPLE)],
            "inferred_types": types,
            "malformed_records": table.malformed,
            "formula_cells": len(table.formula_cells),
            "complete": not table.malformed,
        },
        _analysis_warnings(table),
    )


def _infer(values: list[str]) -> str:
    nonempty = [v for v in values if v != ""]
    if not nonempty:
        return "empty"
    if all(v.strip().lower() in {"true", "false"} for v in nonempty):
        return "boolean"
    if all(_number(v) is not None for v in nonempty):
        return "number"
    return "text"


@_guard
def run_validate(
    ctx: ExecutionContext,
    target: str,
    required: tuple[str, ...] = (),
    types: tuple[str, ...] = (),
    delimiter: str | None = None,
    has_header: bool | None = None,
    **_: object,
) -> CommandResult:
    numeric: set[str] = set()
    for spec in types:
        name, _separator, expected = spec.partition(":")
        if not name.strip() or expected not in {"number", "numeric"}:
            raise _usage("invalid-type", "Expected COLUMN:number or COLUMN:numeric.")
        numeric.add(name)
    table = _load(ctx, target, delimiter=delimiter, has_header=has_header)
    findings = _headers_findings(table)
    width = len(table.headers)
    indexes = {name: i for i, name in enumerate(table.headers)}
    required_names = set(required)
    for name in sorted(required_names - indexes.keys()):
        findings.append(Finding("missing-required-column", "error", name))
    for name in sorted(numeric - indexes.keys() - required_names):
        findings.append(Finding("unknown-type-column", "error", name))
    checks = [
        (idx, name)
        for name, idx in indexes.items()
        if name in required_names or name in numeric
    ]
    for number, row in enumerate(table.rows, 1):
        if len(row) != width:
            findings.append(Finding("inconsistent-width", "error", f"row {number}"))
        for idx, name in checks:
            value = row[idx] if idx < len(row) else ""
            if name in required_names and not value.strip():
                findings.append(
                    Finding("missing-required-value", "error", f"row {number}:{name}")
                )
            elif name in numeric and value and _number(value) is None:
                findings.append(
                    Finding("type-violation", "error", f"row {number}:{name}")
                )
        if len(findings) > ctx.budget.limits.findings:
            raise Refused("findings")
    findings.extend(
        Finding("malformed-record", "error", item) for item in table.malformed
    )
    ctx.budget.charge("findings", len(findings))
    coded = tuple(
        replace(f, code=ExitCode.VALIDATION_FAILURE) if f.severity == "error" else f
        for f in findings
    )
    issues = Counter(f.kind for f in coded if f.code == ExitCode.VALIDATION_FAILURE)
    return _result(
        ctx,
        "CSV validation failed. "
        + ", ".join(
            f"{kind.replace('-', ' ')} ({count})" for kind, count in issues.items()
        )
        if issues
        else "CSV validation complete.",
        {
            "valid": not issues,
            "rows": len(table.rows),
            "columns": width,
            "malformed_records": table.malformed,
            "findings_count": len(findings),
        },
        coded,
    )


@_guard
def run_stats(
    ctx: ExecutionContext,
    target: str,
    delimiter: str | None = None,
    has_header: bool | None = None,
    **_: object,
) -> CommandResult:
    table = _load(ctx, target, delimiter=delimiter, has_header=has_header)
    columns: dict[str, object] = {}
    for index, header in enumerate(table.headers):
        values = [row[index] if index < len(row) else "" for row in table.rows]
        nonempty = [v for v in values if v != ""]
        nums = [_number(v) for v in nonempty]
        numeric = [float(v) for v in nums if v is not None]
        frequencies = Counter(nonempty)
        columns[header] = {
            "count": len(values),
            "missing": len(values) - len(nonempty),
            "unique": len(set(nonempty)),
            "frequencies": dict(frequencies.most_common(20)),
            "numeric": {
                "min": min(numeric) if numeric else None,
                "max": max(numeric) if numeric else None,
                "mean": statistics.fmean(numeric) if numeric else None,
                "median": statistics.median(numeric) if numeric else None,
            },
            "text_length": {
                "min": min(map(len, nonempty), default=0),
                "max": max(map(len, nonempty), default=0),
                "mean": statistics.fmean(map(len, nonempty)) if nonempty else 0,
            },
        }
    return _result(
        ctx,
        "CSV statistics calculated.",
        {"rows": len(table.rows), "columns": columns, "complete": not table.malformed},
        _analysis_warnings(table),
    )


def _analysis_warnings(table: Table) -> tuple[Finding, ...]:
    warnings = [replace(f, severity="warning") for f in _headers_findings(table)]
    if table.malformed:
        warnings.append(Finding("malformed-record", "warning"))
    if any(len(row) != len(table.headers) for row in table.rows):
        warnings.append(Finding("inconsistent-width", "warning"))
    return tuple(warnings)


def _checked(table: Table) -> Table:
    """Do not export a partial parse or silently discard unnamed/extra cells."""
    if _analysis_warnings(table):
        raise TextCommandFailure(
            ExitCode.INPUT_ERROR,
            "invalid-table",
            "CSV input requires complete records and distinct nonempty columns.",
        )
    return table


def _parse_condition(headers: list[str], expression: str) -> tuple[int, str, str]:
    # A literal ! belongs to the header unless it starts the != operator.
    match = re.fullmatch(
        r"((?:[^!<>=]|!(?!=))+)(!=|>=|<=|>|<|=)(.*)", expression, re.DOTALL
    )
    if not match:
        raise _usage("invalid-filter", "Expected a column, operator and value.")
    column, op, raw = match.groups()
    if column not in headers:
        raise _usage("unknown-filter-column", "Filter column does not exist.")
    if op not in {"=", "!="} and _number(raw) is None:
        raise _usage("invalid-filter", "Numeric comparison requires a numeric operand.")
    return headers.index(column), op, raw


def _condition(row: list[str], condition: tuple[int, str, str]) -> bool:
    index, op, raw = condition
    value = row[index]
    if raw == "<EMPTY>":
        return (value == "") if op == "=" else value != ""
    if op in {">", "<", ">=", "<="}:
        left, right = _number(value), _number(raw)
        if left is None or right is None:
            raise TextCommandFailure(
                ExitCode.INPUT_ERROR,
                "nonnumeric-cell",
                "Numeric filter encountered nonnumeric data.",
            )
        return {
            ">": left > right,
            "<": left < right,
            ">=": left >= right,
            "<=": left <= right,
        }[op]
    return (value == raw) if op == "=" else (value != raw)


def _select(
    table: Table, rows: list[list[str]], columns: tuple[str, ...]
) -> tuple[list[str], list[list[str]]]:
    if not columns:
        return table.headers, rows
    if len(set(columns)) != len(columns):
        raise _usage("duplicate-selection", "Select each output column only once.")
    if any(name not in table.headers for name in columns):
        raise _usage("unknown-selected-column", "Selected column does not exist.")
    indexes = [table.headers.index(name) for name in columns]
    return list(columns), [
        [row[i] if i < len(row) else "" for i in indexes] for row in rows
    ]


def _write_csv(
    ctx: ExecutionContext,
    target: str,
    headers: list[str],
    rows: list[list[str]],
    output: str | None,
    preview: bool,
    reject_formulas: bool = False,
) -> CommandResult:
    formulas = sum(_formula(value) for row in rows for value in row)
    if reject_formulas and (formulas or any(_formula(h) for h in headers)):
        raise TextCommandFailure(
            ExitCode.SAFETY_REFUSAL,
            "formula-injection",
            "CSV output refused because formula-like cells were found.",
        )
    stream = io.StringIO(newline="")
    writer = stdcsv.writer(stream, lineterminator="\n")
    writer.writerow(headers)
    writer.writerows(rows)
    payload = stream.getvalue().encode("utf-8")
    if not output:
        return _result(
            ctx,
            "CSV transformation preview generated.",
            {
                "headers": headers,
                "rows": rows[:50],
                "row_count": len(rows),
                "formula_cells": formulas,
                "preview": True,
            },
        )
    facts = validate_output_path(
        output, ctx, validate_input_path(target, ctx, label="CSV input")
    )
    return execute_safe_write(
        ctx,
        facts,
        payload,
        dry_run=preview,
        summary_items=(("Rows", str(len(rows))),),
        message_dry_run="CSV preview complete.",
        message_success="CSV output written.",
        data=(
            ("row_count", len(rows)),
            ("formula_cells", formulas),
            ("preview", preview),
        ),
    )


@_guard
def run_filter(
    ctx: ExecutionContext,
    target: str,
    where: tuple[str, ...] = (),
    mode: str = "and",
    columns: tuple[str, ...] = (),
    output: str | None = None,
    preview: bool = False,
    reject_formulas: bool = False,
    **_: object,
) -> CommandResult:
    if mode not in {"and", "or"}:
        raise _usage("invalid-mode", "Filter mode must be 'and' or 'or'.")
    table = _checked(_load(ctx, target))
    conditions = [_parse_condition(table.headers, exp) for exp in where]
    combine = all if mode == "and" else any
    matched = [
        row for row in table.rows if combine(_condition(row, c) for c in conditions)
    ]
    headers, rows = _select(table, matched, columns)
    return _write_csv(ctx, target, headers, rows, output, preview, reject_formulas)


@_guard
def run_sort(
    ctx: ExecutionContext,
    target: str,
    by: tuple[str, ...] = (),
    output: str | None = None,
    preview: bool = False,
    empty: str = "last",
    **_: object,
) -> CommandResult:
    table = _checked(_load(ctx, target))
    if empty not in {"first", "last"}:
        raise _usage("invalid-empty", "Choose first or last for empty values.")
    rows = list(table.rows)
    specs = by or (table.headers[0] if table.headers else "",)
    for spec in reversed(specs):
        bits = spec.split(":")
        if set(bits[1:]) - {"asc", "desc", "number", "numeric"} or {
            "asc",
            "desc",
        } <= set(bits[1:]):
            raise _usage("invalid-sort", "Invalid sort modifiers.")
        name = bits[0]
        reverse = "desc" in bits[1:]
        numeric = "numeric" in bits[1:] or "number" in bits[1:]
        if name not in table.headers:
            raise _usage("unknown-sort-column", "Sort column does not exist.")
        index = table.headers.index(name)

        def key(
            row: list[str],
            sort_index: int = index,
            sort_numeric: bool = numeric,
            empty_first: bool = (empty == "first") != reverse,
        ) -> tuple[int, object]:
            value = row[sort_index] if sort_index < len(row) else ""
            if not value:
                return (0 if empty_first else 1, 0)
            parsed = _number(value) if sort_numeric else value.casefold()
            if parsed is None:
                raise TextCommandFailure(
                    ExitCode.INPUT_ERROR,
                    "nonnumeric-cell",
                    "Numeric sort encountered nonnumeric data.",
                )
            return (
                1 if empty_first else 0,
                parsed,
            )

        rows.sort(key=key, reverse=reverse)
    return _write_csv(ctx, target, table.headers, rows, output, preview)


@_guard
def run_dedupe(
    ctx: ExecutionContext,
    target: str,
    columns: tuple[str, ...] = (),
    keep: str = "first",
    output: str | None = None,
    preview: bool = False,
    **_: object,
) -> CommandResult:
    table = _checked(_load(ctx, target))
    if keep not in {"first", "last"}:
        raise _usage("invalid-keep", "Choose first or last for duplicates.")
    if any(name not in table.headers for name in columns):
        raise _usage("unknown-dedupe-column", "Deduplication column does not exist.")
    indexes = (
        [table.headers.index(name) for name in columns]
        if columns
        else list(range(len(table.headers)))
    )
    selected = (
        range(len(table.rows)) if keep == "first" else reversed(range(len(table.rows)))
    )
    seen: set[tuple[str, ...]] = set()
    retained: list[list[str]] = []
    for index in selected:
        row = table.rows[index]
        key = tuple(row[i] if i < len(row) else "" for i in indexes)
        if key not in seen:
            seen.add(key)
            retained.append(row)
    if keep == "last":
        retained.reverse()
    result = _write_csv(ctx, target, table.headers, retained, output, preview)
    return replace(
        result,
        data=(*result.data, ("duplicate_count", len(table.rows) - len(retained))),
    )


@_guard
def run_merge(
    ctx: ExecutionContext,
    target: str,
    inputs: tuple[str, ...] = (),
    mode: str = "strict",
    allow_missing: bool = False,
    source_column: str | None = None,
    output: str | None = None,
    preview: bool = False,
    **_: object,
) -> CommandResult:
    paths = inputs or (target,)
    if mode not in {"strict", "aligned"}:
        raise _usage("invalid-mode", "Merge mode must be strict or aligned.")
    tables: list[Table] = []
    row_count = 0
    for path in paths:
        table = _checked(_load(ctx, path))
        row_count += len(table.rows)
        if row_count > MAX_ROWS:
            raise _table_limit()
        tables.append(table)
    headers = list(tables[0].headers)
    if mode == "strict" and any(table.headers != headers for table in tables[1:]):
        raise TextCommandFailure(
            ExitCode.INPUT_ERROR,
            "incompatible-headers",
            "Strict merge requires identical headers.",
        )
    if mode == "aligned":
        for table in tables[1:]:
            for header in table.headers:
                if header not in headers:
                    headers.append(header)
                    if len(headers) > MAX_COLUMNS:
                        raise _table_limit()
    if (
        not allow_missing
        and mode == "aligned"
        and any(set(table.headers) != set(headers) for table in tables)
    ):
        raise TextCommandFailure(
            ExitCode.INPUT_ERROR,
            "incompatible-headers",
            "Missing columns require --allow-missing.",
        )
    if source_column:
        if source_column in headers or not source_column.strip():
            raise _usage("invalid-source-column", "Use a distinct source column name.")
        headers.append(source_column)
    if len(headers) > MAX_COLUMNS:
        raise _table_limit()
    rows: list[list[str]] = []
    for path, table in zip(paths, tables, strict=True):
        indexes = [
            table.headers.index(h) if h in table.headers else None
            for h in headers[: len(headers) - (1 if source_column else 0)]
        ]
        for row in table.rows:
            merged = [row[i] if i is not None and i < len(row) else "" for i in indexes]
            if source_column:
                merged.append(path)
            rows.append(merged)
    return _write_csv(ctx, paths[0], headers, rows, output, preview)


def _json_table(ctx: ExecutionContext, target: str, kind: str) -> Table:
    facts = validate_input_path(target, ctx, label="conversion input")
    raw = read_input_safe(facts, ctx, label="conversion input")
    text, encoding = _decode(raw)
    try:
        if kind == "jsonl":
            values = [json.loads(line) for line in text.splitlines() if line.strip()]
        else:
            values = json.loads(text)
    except (ValueError, RecursionError):
        raise TextCommandFailure(
            ExitCode.INPUT_ERROR, "invalid-json", "Invalid JSON input."
        ) from None
    if not isinstance(values, list) or any(
        not isinstance(item, dict) for item in values
    ):
        raise TextCommandFailure(
            ExitCode.INPUT_ERROR,
            "unsupported-structure",
            "JSON input must be an array of objects.",
        )
    if len(values) > MAX_ROWS:
        raise _table_limit()
    headers: list[str] = []
    for item in values:
        for key in item:
            if key not in headers:
                headers.append(str(key))
                if len(headers) > MAX_COLUMNS:
                    raise _table_limit()
    rows = [
        ["" if item.get(h) is None else str(item.get(h, "")) for h in headers]
        for item in cast(list[dict[str, object]], values)
    ]
    return Table(headers, rows, encoding, ",", '"', True, [], [])


@_guard
def run_convert(
    ctx: ExecutionContext,
    target: str,
    to: str = "json",
    from_format: str = "csv",
    output: str | None = None,
    preview: bool = False,
    reject_formulas: bool = False,
    **_: object,
) -> CommandResult:
    if from_format not in {"csv", "tsv", "json", "jsonl"}:
        raise _usage("invalid-source-format", "Unsupported conversion input format.")
    table = (
        _json_table(ctx, target, from_format)
        if from_format in {"json", "jsonl"}
        else _load(ctx, target, delimiter="\t" if from_format == "tsv" else None)
    )
    _checked(table)
    if reject_formulas and (
        any(_formula(h) for h in table.headers)
        or any(_formula(v) for row in table.rows for v in row)
    ):
        raise TextCommandFailure(
            ExitCode.SAFETY_REFUSAL,
            "formula-injection",
            "Conversion refused because formula-like cells were found.",
        )
    records: list[dict[str, str]] = []
    if to in {"json", "jsonl"}:
        records = [dict(zip(table.headers, row, strict=True)) for row in table.rows]
    if to == "json":
        payload = json.dumps(records, ensure_ascii=False, indent=2).encode()
    elif to == "jsonl":
        payload = (
            "\n".join(json.dumps(record, ensure_ascii=False) for record in records)
            + "\n"
        ).encode()
    elif to in {"csv", "tsv"}:
        stream = io.StringIO(newline="")
        writer = stdcsv.writer(
            stream, delimiter="\t" if to == "tsv" else ",", lineterminator="\n"
        )
        writer.writerow(table.headers)
        writer.writerows(table.rows)
        payload = stream.getvalue().encode()
    elif to == "markdown":
        payload = (
            "| "
            + " | ".join(table.headers)
            + " |\n| "
            + " | ".join("---" for _ in table.headers)
            + " |\n"
            + "\n".join("| " + " | ".join(row) + " |" for row in table.rows)
        ).encode()
    else:
        raise _usage("invalid-output-format", "Unsupported conversion format.")
    if not output:
        return _result(
            ctx,
            "CSV conversion preview generated.",
            {
                "to": to,
                "from": from_format,
                "rows": len(table.rows),
                "preview": True,
                "content": payload.decode(errors="replace")[:20_000],
            },
        )
    facts = validate_output_path(
        output, ctx, validate_input_path(target, ctx, label="conversion input")
    )
    return execute_safe_write(
        ctx,
        facts,
        payload,
        dry_run=preview,
        summary_items=(("Rows", str(len(table.rows))), ("Format", to)),
        message_dry_run="Conversion preview complete.",
        message_success="CSV conversion complete.",
        data=(
            ("rows", len(table.rows)),
            ("from", from_format),
            ("to", to),
            ("preview", preview),
        ),
    )
