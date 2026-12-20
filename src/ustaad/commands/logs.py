"""Log Toolkit CLI commands, registry descriptors, and shared safety integration."""

from __future__ import annotations

import hashlib
import re
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, BinaryIO, cast

import typer

from ustaad.core import Effect, Mode
from ustaad.core.contracts import (
    Cause,
    CommandResult,
    ExecutionContext,
    Grants,
    Outcome,
)
from ustaad.core.limits import Refused
from ustaad.core.paths import PathFacts, directory
from ustaad.core.protection import RedactionPolicy, sanitize_terminal_text
from ustaad.core.registry import CommandDescriptor
from ustaad.core.reporting import resolve_exit
from ustaad.exit_codes import ExitCode
from ustaad.utilities.logs import (
    DEFAULT_PREVIEW_LIMIT,
    DEFAULT_TOP_PATTERNS,
    MAX_INPUT,
    MAX_LINE,
    MAX_RESULTS,
    MAX_RETAINED_PREVIEW_BYTES,
    MAX_SEARCH_CONTEXT,
    MAX_TOP_PATTERNS,
    LogEntry,
    LogFormat,
    LogInputError,
    LogLimitError,
    LogUsageError,
    SearchLine,
    analyze_log,
    extract_errors,
    filter_log,
    normalize_levels,
    search_log,
    statistics_log,
    validate_boundaries,
)
from ustaad.utilities.text import build_read_grants, build_write_execution
from ustaad.utilities.text._common import (
    TextCommandFailure,
    error_result,
    execute_safe_write_stream,
    iter_input_lines_safe,
    map_refused,
    validate_input_path,
    validate_output_path,
)

_BEARER_RE = re.compile(r"(?i)(Bearer\s+)\S+")
_KV_SECRET_RE = re.compile(
    r"(?i)\b(password|passwd|secret|api[_-]?key|token)\s*([:=])\s*\S+"
)
_URL_CRED_RE = re.compile(r"(https?://)[^/\s:@]+:[^/\s@]+@")


def _request(data: object) -> dict[str, object]:
    if not isinstance(data, dict):
        raise ValueError("invalid log request")
    return cast(dict[str, object], data)


def _redact_and_sanitize(text: str, policy: RedactionPolicy) -> str:
    """Apply conservative redaction and terminal sanitization for diagnostic display."""
    cleaned = text
    for secret in policy.secrets:
        if secret:
            cleaned = cleaned.replace(secret, "[redacted]")
    cleaned = _BEARER_RE.sub(r"\1[redacted]", cleaned)
    cleaned = _KV_SECRET_RE.sub(r"\1\2[redacted]", cleaned)
    cleaned = _URL_CRED_RE.sub(r"\1[redacted]@", cleaned)
    return sanitize_terminal_text(cleaned)


def _failure_result(
    ctx: ExecutionContext, code: ExitCode, kind: str, message: str
) -> CommandResult:
    return CommandResult(
        ctx.command_id,
        message=_redact_and_sanitize(message, ctx.diagnostics),
        errors=(Cause(1, 0, code, kind),),
    )


def _entry_to_json(entry: LogEntry, policy: RedactionPolicy) -> dict[str, object]:
    return {
        "start_line": entry.start_line,
        "end_line": entry.end_line,
        "level": entry.level,
        "timestamp": entry.timestamp_raw,
        "logger": (
            _redact_and_sanitize(entry.logger, policy) if entry.logger else None
        ),
        "http_status": entry.http_status,
        "malformed": entry.malformed,
        "continuation": entry.continuation,
        "message": _redact_and_sanitize(entry.message, policy),
    }


def _search_line_to_json(
    item: SearchLine, policy: RedactionPolicy
) -> dict[str, object]:
    return {
        "line": item.line_number,
        "text": _redact_and_sanitize(item.text, policy),
        "match": item.is_match,
    }


def _format_search_sections(
    matches: tuple[SearchLine, ...], policy: RedactionPolicy
) -> tuple[str, ...]:
    lines: list[str] = []
    prev_ln: int | None = None
    for item in matches:
        if prev_ln is not None and item.line_number - prev_ln > 1:
            lines.append("--")
        marker = ">" if item.is_match else ":"
        lines.append(
            f"{item.line_number}{marker} {_redact_and_sanitize(item.text, policy)}"
        )
        prev_ln = item.line_number
    return tuple(lines)


def _sanitize_json_payload(
    values: dict[str, object], policy: RedactionPolicy
) -> tuple[tuple[str, object], ...]:
    out: list[tuple[str, object]] = []
    for k, v in values.items():
        if k == "entries":
            entries = cast(tuple[LogEntry, ...], v)
            out.append(("entries", [_entry_to_json(e, policy) for e in entries]))
        elif k == "matches":
            matches = cast(tuple[SearchLine, ...], v)
            out.append(("matches", [_search_line_to_json(m, policy) for m in matches]))
        elif k == "top_errors":
            top_errs = cast(tuple[tuple[str, int], ...], v)
            out.append(
                (
                    "top_errors",
                    [
                        {
                            "pattern": _redact_and_sanitize(pat, policy),
                            "count": cnt,
                        }
                        for pat, cnt in top_errs
                    ],
                )
            )
        elif k == "unique_occurrences":
            occ = cast(dict[str, int], v)
            out.append(
                (
                    "unique_occurrences",
                    {
                        _redact_and_sanitize(pat, policy): cnt
                        for pat, cnt in occ.items()
                    },
                )
            )
        elif k == "findings":
            f_list = cast(tuple[str, ...], v)
            out.append(
                (
                    "diagnostic_findings",
                    [_redact_and_sanitize(x, policy) for x in f_list],
                )
            )
        elif isinstance(v, str):
            out.append((k, _redact_and_sanitize(v, policy)))
        else:
            out.append((k, v))
    return tuple(out)


def _build_sections_and_warnings(
    ctx: ExecutionContext,
    values: dict[str, object],
) -> tuple[
    tuple[tuple[str, tuple[str, ...]], ...],
    tuple[str, ...],
    tuple[tuple[str, str], ...],
    tuple[tuple[str, object], ...],
]:
    policy = ctx.diagnostics
    data_payload = _sanitize_json_payload(values, policy)
    work = dict(values)
    entries = cast(tuple[LogEntry, ...], work.pop("entries", ()))
    matches = cast(tuple[SearchLine, ...], work.pop("matches", ()))
    top_errors = cast(tuple[tuple[str, int], ...], work.pop("top_errors", ()))
    severity = cast(dict[str, int] | None, work.pop("severity", None))
    percentages = cast(dict[str, float] | None, work.pop("severity_percentages", None))
    buckets = cast(dict[str, int] | None, work.pop("buckets", None))
    status_counts = cast(dict[str, int] | None, work.pop("http_status_counts", None))
    status_classes = cast(dict[str, int] | None, work.pop("http_status_classes", None))
    diag_findings = cast(tuple[str, ...], work.pop("findings", ()))
    unique_occ = cast(dict[str, int] | None, work.pop("unique_occurrences", None))

    sections_list: list[tuple[str, tuple[str, ...]]] = []
    if severity:
        sev_lines: list[str] = []
        for lvl, cnt in severity.items():
            pct = (
                f" ({percentages[lvl]:.1f}%)"
                if percentages and lvl in percentages
                else ""
            )
            sev_lines.append(f"{lvl}: {cnt}{pct}")
        sections_list.append(("SEVERITY", tuple(sev_lines)))
    if status_counts:
        http_lines = [f"HTTP {code}: {cnt}" for code, cnt in status_counts.items()]
        if status_classes:
            http_lines.extend(
                f"Class {cls}: {cnt}" for cls, cnt in status_classes.items()
            )
        sections_list.append(("HTTP STATUS", tuple(http_lines)))
    if top_errors:
        sections_list.append(
            (
                "TOP ERRORS",
                tuple(
                    f"{cnt}x {_redact_and_sanitize(msg, policy)}"
                    for msg, cnt in top_errors
                ),
            )
        )
    if diag_findings:
        sections_list.append(
            (
                "FINDINGS",
                tuple(_redact_and_sanitize(f, policy) for f in diag_findings),
            )
        )
    if buckets:
        sections_list.append(
            ("TIME BUCKETS", tuple(f"{bkt}: {cnt}" for bkt, cnt in buckets.items()))
        )
    if entries:
        entry_lines: list[str] = []
        for entry in entries:
            occ_suffix = (
                f" ({unique_occ[entry.message]}x)"
                if unique_occ and entry.message in unique_occ
                else ""
            )
            entry_lines.append(
                f"{entry.start_line}: "
                f"{_redact_and_sanitize(entry.message, policy)}{occ_suffix}"
            )
        sections_list.append(("ENTRIES", tuple(entry_lines)))
    if matches:
        sections_list.append(("MATCHES", _format_search_sections(matches, policy)))

    warnings_list: list[str] = []
    if work.get("truncated"):
        warnings_list.append("Output truncated at configured selection limit.")
    if work.get("preview_bytes_truncated"):
        warnings_list.append("Displayed preview truncated at retained byte budget.")

    summary_items = tuple(
        (str(k).replace("_", " ").title(), _format_summary_value(v))
        for k, v in work.items()
        if v is not None and not isinstance(v, (tuple, list, dict))
    )
    return (
        tuple(sections_list),
        tuple(warnings_list),
        summary_items,
        data_payload,
    )


def _format_summary_value(value: object) -> str:
    if isinstance(value, float):
        rounded = round(value, 2)
        if rounded == 0:
            return "0"
        return f"{rounded:.2f}".rstrip("0").rstrip(".")
    return str(value)


def _apply_preview_cap(
    fn: Callable[..., dict[str, object]],
    kwargs: dict[str, object],
    ctx: ExecutionContext,
) -> dict[str, object]:
    call_kwargs = dict(kwargs)
    if fn in {extract_errors, filter_log, search_log}:
        raw_cap = call_kwargs.pop("max_preview_bytes", MAX_RETAINED_PREVIEW_BYTES)
        cap = int(cast(int, raw_cap))
        call_kwargs["max_preview_bytes"] = min(cap, ctx.budget.limits.output_bytes)
    return call_kwargs


def _run_read_only(
    fn: Callable[..., dict[str, object]],
    title: str,
    input_facts: PathFacts,
    kwargs: dict[str, object],
    ctx: ExecutionContext,
) -> CommandResult:
    meta_out: dict[str, object] = {}
    call_kwargs = _apply_preview_cap(fn, kwargs, ctx)
    values = fn(
        input_facts.path,
        **call_kwargs,
        line_source=iter_input_lines_safe(
            input_facts,
            ctx,
            max_input_bytes=MAX_INPUT,
            max_line_bytes=MAX_LINE,
            meta_out=meta_out,
        ),
        budget=ctx.budget,
        meta_out=meta_out,
        preserve_safety=True,
    )
    sections, warnings, summary, data_payload = _build_sections_and_warnings(
        ctx, values
    )
    return CommandResult(
        ctx.command_id,
        results=(Outcome(0, "input", "read", ("inspected",)),),
        message=title,
        warnings=warnings,
        summary_items=summary,
        notes=("Input file inspected read-only.",),
        sections=sections,
        data=data_payload,
    )


def _run_export(
    fn: Callable[..., dict[str, object]],
    title: str,
    input_facts: PathFacts,
    output_facts: PathFacts,
    kwargs: dict[str, object],
    ctx: ExecutionContext,
    *,
    dry_run: bool,
) -> CommandResult:
    if dry_run or ctx.mode == Mode.PREVIEW:
        meta_out: dict[str, object] = {}

        def _charge_dry(chunk: bytes) -> None:
            ctx.budget.charge("output_bytes", len(chunk))

        try:
            call_kwargs = _apply_preview_cap(fn, kwargs, ctx)
            values = fn(
                input_facts.path,
                **call_kwargs,
                is_export=True,
                line_source=iter_input_lines_safe(
                    input_facts,
                    ctx,
                    max_input_bytes=MAX_INPUT,
                    max_line_bytes=MAX_LINE,
                    meta_out=meta_out,
                ),
                budget=ctx.budget,
                meta_out=meta_out,
                preserve_safety=True,
                on_export_chunk=_charge_dry,
            )
            if directory(output_facts.path.parent) != output_facts.parents:
                raise Refused("parent changed")
            if output_facts.path.exists() or output_facts.path.is_symlink():
                raise Refused("collision")
        except Refused as exc:
            raise map_refused(exc) from None

        values["dry_run"] = True
        sections, warnings, summary, data_payload = _build_sections_and_warnings(
            ctx, values
        )
        return CommandResult(
            ctx.command_id,
            results=(Outcome(0, "output", "planned"),),
            preview=True,
            message="Dry-run preview completed.",
            warnings=warnings,
            summary_items=summary,
            outputs=(str(output_facts.path),),
            notes=(
                "Dry-run preview only. No files will be created or modified.",
                "Warning: Raw exported logs may contain sensitive information.",
            ),
            sections=sections,
            data=data_payload,
        )

    export_state: dict[str, object] = {}
    deferred_error: list[Exception] = []

    def _write_export(stream: BinaryIO) -> bytes:
        hasher = hashlib.sha256()
        meta_out: dict[str, object] = {}

        def _emit_chunk(chunk: bytes) -> None:
            ctx.budget.charge("output_bytes", len(chunk))
            if stream.write(chunk) != len(chunk):
                raise OSError("short write")
            hasher.update(chunk)

        try:
            call_kwargs = _apply_preview_cap(fn, kwargs, ctx)
            values = fn(
                input_facts.path,
                **call_kwargs,
                is_export=True,
                line_source=iter_input_lines_safe(
                    input_facts,
                    ctx,
                    max_input_bytes=MAX_INPUT,
                    max_line_bytes=MAX_LINE,
                    meta_out=meta_out,
                ),
                budget=ctx.budget,
                meta_out=meta_out,
                preserve_safety=True,
                on_export_chunk=_emit_chunk,
            )
        except (TextCommandFailure, LogLimitError, LogInputError, LogUsageError) as exc:
            deferred_error.append(exc)
            raise Refused("abort-export") from None
        values["output"] = str(output_facts.path)
        export_state["values"] = values
        return hasher.digest()

    notes = (
        "Original input file preserved.",
        "Warning: Raw exported logs may contain sensitive information.",
    )
    sections_box: list[tuple[tuple[str, tuple[str, ...]], ...]] = []
    summary_box: list[tuple[tuple[str, str], ...]] = []
    data_box: list[tuple[tuple[str, object], ...]] = []
    warn_box: list[tuple[str, ...]] = []

    def _prepare() -> None:
        if summary_box:
            return
        values = cast(dict[str, object], export_state["values"])
        secs, warns, sums, data_p = _build_sections_and_warnings(ctx, values)
        sections_box.append(secs)
        warn_box.append(warns)
        summary_box.append(sums)
        data_box.append(data_p)

    def _summary() -> tuple[tuple[str, str], ...]:
        _prepare()
        return summary_box[0]

    def _sections() -> tuple[tuple[str, tuple[str, ...]], ...]:
        _prepare()
        return sections_box[0]

    def _data() -> tuple[tuple[str, object], ...]:
        _prepare()
        return data_box[0]

    res = execute_safe_write_stream(
        ctx,
        output_facts,
        _write_export,
        summary_items_fn=_summary,
        message_success=title,
        notes=notes,
        sections_fn=_sections,
        data_fn=_data,
    )
    if deferred_error:
        raise deferred_error[0]
    if resolve_exit(res) == ExitCode.SUCCESS and warn_box and warn_box[0]:
        return CommandResult(
            res.command_id,
            results=res.results,
            warnings=warn_box[0],
            message=res.message,
            summary_items=res.summary_items,
            outputs=res.outputs,
            notes=res.notes,
            sections=res.sections,
            data=res.data,
        )
    return res


def _run(
    fn: Callable[..., dict[str, object]],
    title: str,
    data: object,
    ctx: ExecutionContext,
    *,
    supports_export_mode: bool = False,
) -> CommandResult:
    try:
        request = _request(data)
        output_path = request.get("output_path")
        dry_run = bool(request.get("dry_run", False))
        if dry_run and not output_path:
            raise LogUsageError("Dry-run export requires an output destination.")
        if output_path is not None and not supports_export_mode:
            raise LogUsageError("This command does not support file export.")

        input_facts = validate_input_path(str(request["input"]), ctx)
        output_facts: PathFacts | None = (
            validate_output_path(str(output_path), ctx, input_facts)
            if output_path is not None
            else None
        )

        kwargs: dict[str, object] = {
            k: v
            for k, v in request.items()
            if k not in {"input", "format", "output_path", "dry_run"}
        }
        if "format" in request and request["format"] is not None:
            kwargs["fmt"] = request["format"]

        if output_facts is not None:
            return _run_export(
                fn,
                title,
                input_facts,
                output_facts,
                kwargs,
                ctx,
                dry_run=dry_run,
            )
        return _run_read_only(fn, title, input_facts, kwargs, ctx)
    except TextCommandFailure as failure:
        redacted = TextCommandFailure(
            failure.code,
            failure.kind,
            _redact_and_sanitize(failure.message, ctx.diagnostics),
            _redact_and_sanitize(failure.note, ctx.diagnostics)
            if failure.note
            else None,
        )
        return error_result(ctx, redacted)
    except Refused as exc:
        mapped = map_refused(exc)
        return error_result(ctx, mapped)
    except LogUsageError as exc:
        return _failure_result(ctx, ExitCode.USAGE_ERROR, "invalid-option", str(exc))
    except LogLimitError as exc:
        return _failure_result(ctx, ExitCode.SAFETY_REFUSAL, "limit-exceeded", str(exc))
    except (LogInputError, OSError, UnicodeError, ValueError) as exc:
        return _failure_result(ctx, ExitCode.INPUT_ERROR, "log-input", str(exc))


def _format(value: str) -> LogFormat:
    try:
        return LogFormat(value)
    except ValueError:
        raise typer.BadParameter("unsupported log format") from None


def _normalize_output_format(value: str) -> str:
    return "human" if value == "plain" else value


LOG_ANALYZE = CommandDescriptor(
    "logs",
    "analyze",
    "Analyze log structure and severity patterns.",
    _request,
    lambda d, c: _run(analyze_log, "Log analysis complete.", d, c),
    capabilities=Grants(effects=frozenset({Effect.READ})),
    formats=("human", "json"),
)
LOG_ERRORS = CommandDescriptor(
    "logs",
    "errors",
    "Extract error and fatal log entries.",
    _request,
    lambda d, c: _run(
        extract_errors,
        "Error extraction complete.",
        d,
        c,
        supports_export_mode=True,
    ),
    capabilities=Grants(effects=frozenset({Effect.READ, Effect.CREATE})),
    formats=("human", "json"),
)
LOG_FILTER = CommandDescriptor(
    "logs",
    "filter",
    "Filter log entries by literal predicates.",
    _request,
    lambda d, c: _run(
        filter_log,
        "Log filtering complete.",
        d,
        c,
        supports_export_mode=True,
    ),
    capabilities=Grants(effects=frozenset({Effect.READ, Effect.CREATE})),
    formats=("human", "json"),
)
LOG_STATS = CommandDescriptor(
    "logs",
    "stats",
    "Calculate log statistics.",
    _request,
    lambda d, c: _run(statistics_log, "Log statistics complete.", d, c),
    capabilities=Grants(effects=frozenset({Effect.READ})),
    formats=("human", "json"),
)
LOG_SEARCH = CommandDescriptor(
    "logs",
    "search",
    "Search log messages literally.",
    _request,
    lambda d, c: _run(search_log, "Log search complete.", d, c),
    capabilities=Grants(effects=frozenset({Effect.READ})),
    formats=("human", "json"),
)
LOG_DESCRIPTORS = (LOG_ANALYZE, LOG_ERRORS, LOG_FILTER, LOG_STATS, LOG_SEARCH)

logs_app = typer.Typer(
    name="logs",
    help="Log analysis and search utilities.",
    no_args_is_help=True,
    add_completion=False,
    context_settings={"help_option_names": ["--help"]},
    rich_markup_mode=None,
)


def _dispatch(
    name: str,
    data: dict[str, object],
    output_format: str,
    *,
    mode: Mode,
    grants: Grants,
    cwd: Path,
) -> None:
    from ustaad.cli import compose, dispatch

    code = dispatch(
        compose(),
        "logs." + name,
        data,
        cwd=cwd,
        root=cwd,
        output=sys.stdout.buffer,
        diagnostic=sys.stderr.buffer,
        mode=mode,
        grants=grants,
        options={"format": _normalize_output_format(output_format)},
    )
    raise typer.Exit(code=int(code))


Fmt = Annotated[
    str,
    typer.Option(
        "--log-format",
        help=(
            "Input format: auto, plain, timestamped, python, jsonl, access, or syslog."
        ),
    ),
]
OutFmt = Annotated[
    str,
    typer.Option(
        "--format",
        metavar="[plain|human|json]",
        help="Result output format: plain, human, or json.",
    ),
]


@logs_app.command("analyze")
def analyze(
    input: Annotated[str, typer.Argument(..., metavar="INPUT")],
    log_format: Fmt = "auto",
    top: int = typer.Option(
        DEFAULT_TOP_PATTERNS,
        min=0,
        max=MAX_TOP_PATTERNS,
        help="Number of top error patterns (0-100).",
    ),
    output_format: OutFmt = "human",
) -> None:
    """Analyze log structure and error patterns read-only."""
    cwd = Path.cwd()
    _dispatch(
        "analyze",
        {"input": input, "format": _format(log_format), "top": top},
        output_format,
        mode=Mode.INSPECT,
        grants=build_read_grants((input,), cwd),
        cwd=cwd,
    )


@logs_app.command("errors")
def errors(
    input: Annotated[str, typer.Argument(..., metavar="INPUT")],
    log_format: Fmt = "auto",
    include_warnings: bool = False,
    unique: bool = False,
    limit: Annotated[
        int | None,
        typer.Option(
            "--limit",
            min=0,
            max=MAX_RESULTS,
            help=("Explicit entry limit (default: 100 preview, all on export)."),
        ),
    ] = None,
    output_path: Annotated[str | None, typer.Option("--output", "-o")] = None,
    dry_run: bool = False,
    output_format: OutFmt = "human",
) -> None:
    """Extract errors and fatal log entries safely."""
    if dry_run and not output_path:
        raise typer.BadParameter("--dry-run requires --output")
    cwd = Path.cwd()
    if output_path is not None:
        mode, grants = build_write_execution(
            input, output_path, dry_run=dry_run, cwd=cwd
        )
    else:
        mode, grants = Mode.INSPECT, build_read_grants((input,), cwd)
    _dispatch(
        "errors",
        {
            "input": input,
            "format": _format(log_format),
            "include_warnings": include_warnings,
            "unique": unique,
            "limit": limit,
            "output_path": output_path,
            "dry_run": dry_run,
        },
        output_format,
        mode=mode,
        grants=grants,
        cwd=cwd,
    )


@logs_app.command("filter")
def filter_command(
    input: Annotated[str, typer.Argument(..., metavar="INPUT")],
    log_format: Fmt = "auto",
    level: Annotated[list[str] | None, typer.Option("--level")] = None,
    contains: str | None = None,
    ignore_case: bool = False,
    since: str | None = None,
    until: str | None = None,
    invert: bool = False,
    limit: Annotated[
        int | None,
        typer.Option(
            "--limit",
            min=0,
            max=MAX_RESULTS,
            help=("Explicit entry limit (default: 100 preview, all on export)."),
        ),
    ] = None,
    output_path: Annotated[str | None, typer.Option("--output", "-o")] = None,
    dry_run: bool = False,
    output_format: OutFmt = "human",
) -> None:
    """Filter log entries by severity, literal text, and timestamps."""
    if dry_run and not output_path:
        raise typer.BadParameter("--dry-run requires --output")
    try:
        levels = normalize_levels(level or ()) if level else ()
        validate_boundaries(since, until)
    except LogUsageError as exc:
        raise typer.BadParameter(str(exc)) from None
    if not levels and not contains and not since and not until:
        raise typer.BadParameter(
            "Provide at least one predicate (--level, --contains, --since, --until)."
        )
    cwd = Path.cwd()
    if output_path is not None:
        mode, grants = build_write_execution(
            input, output_path, dry_run=dry_run, cwd=cwd
        )
    else:
        mode, grants = Mode.INSPECT, build_read_grants((input,), cwd)
    _dispatch(
        "filter",
        {
            "input": input,
            "format": _format(log_format),
            "levels": levels,
            "contains": contains,
            "ignore_case": ignore_case,
            "since": since,
            "until": until,
            "invert": invert,
            "limit": limit,
            "output_path": output_path,
            "dry_run": dry_run,
        },
        output_format,
        mode=mode,
        grants=grants,
        cwd=cwd,
    )


@logs_app.command("stats")
def stats(
    input: Annotated[str, typer.Argument(..., metavar="INPUT")],
    log_format: Fmt = "auto",
    group_by: str | None = typer.Option(None, "--group-by"),
    output_format: OutFmt = "human",
) -> None:
    """Calculate structured log statistics read-only."""
    if group_by not in {None, "hour", "day"}:
        raise typer.BadParameter("group-by must be hour or day")
    cwd = Path.cwd()
    _dispatch(
        "stats",
        {"input": input, "format": _format(log_format), "group_by": group_by},
        output_format,
        mode=Mode.INSPECT,
        grants=build_read_grants((input,), cwd),
        cwd=cwd,
    )


@logs_app.command("search")
def search(
    input: Annotated[str, typer.Argument(..., metavar="INPUT")],
    query: Annotated[str, typer.Argument(..., metavar="QUERY")],
    log_format: Fmt = "auto",
    ignore_case: bool = False,
    context: int = typer.Option(0, min=0, max=MAX_SEARCH_CONTEXT),
    limit: int = typer.Option(DEFAULT_PREVIEW_LIMIT, min=0, max=MAX_RESULTS),
    level: Annotated[list[str] | None, typer.Option("--level")] = None,
    output_format: OutFmt = "human",
) -> None:
    """Search original decoded log lines literally with optional context."""
    try:
        levels = normalize_levels(level or ()) if level else ()
    except LogUsageError as exc:
        raise typer.BadParameter(str(exc)) from None
    cwd = Path.cwd()
    _dispatch(
        "search",
        {
            "input": input,
            "query": query,
            "format": _format(log_format),
            "ignore_case": ignore_case,
            "context": context,
            "limit": limit,
            "levels": levels,
        },
        output_format,
        mode=Mode.INSPECT,
        grants=build_read_grants((input,), cwd),
        cwd=cwd,
    )


__all__ = ["LOG_DESCRIPTORS", "logs_app"]
