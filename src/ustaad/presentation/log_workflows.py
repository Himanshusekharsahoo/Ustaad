"""Guided interactive workflows for Log Toolkit utilities."""

from __future__ import annotations

from collections.abc import Callable
from typing import cast

from ustaad.core import Mode
from ustaad.exit_codes import ExitCode
from ustaad.presentation.text_workflows import (
    FieldPrompt,
    WorkflowHost,
    WorkflowNav,
    WorkflowReturn,
    execute_and_show,
    run_options_loop,
    run_write_review,
    validate_input_cb,
)
from ustaad.utilities.logs import (
    MAX_QUERY_LENGTH,
    MAX_RESULTS,
    LogFormat,
    LogUsageError,
    parse_boundary,
    validate_boundaries,
)
from ustaad.utilities.text import (
    build_read_grants,
    build_write_execution,
    clean_interactive_path,
    preflight_output_path,
)

_FORMAT_CHOICES: tuple[tuple[LogFormat, str], ...] = (
    (LogFormat.AUTO, "Auto-detect"),
    (LogFormat.PLAIN, "Plain text"),
    (LogFormat.TIMESTAMPED, "Timestamped"),
    (LogFormat.PYTHON, "Python logging"),
    (LogFormat.JSONL, "JSON Lines"),
    (LogFormat.ACCESS, "Access logs"),
    (LogFormat.SYSLOG, "Syslog"),
)

_SEVERITIES: tuple[str, ...] = (
    "TRACE",
    "DEBUG",
    "INFO",
    "WARN",
    "ERROR",
    "FATAL",
    "UNKNOWN",
)

_SENSITIVE_EXPORT_WARNING = (
    "Warning: Raw exported logs may contain sensitive information."
)


def _int_validator(
    label: str, min_val: int, max_val: int, *, allow_empty: bool = False
) -> Callable[[str, list[str]], str | None]:
    def _check(value: str, _prior: list[str]) -> str | None:
        stripped = value.strip()
        if not stripped:
            return None if allow_empty else f"{label} cannot be empty."
        try:
            num = int(stripped)
        except ValueError:
            return f"{label} must be an integer between {min_val} and {max_val}."
        if not (min_val <= num <= max_val):
            return f"{label} must be between {min_val} and {max_val}."
        return None

    return _check


def _validate_non_empty_literal(value: str, _prior: list[str]) -> str | None:
    if value == "":
        return "Search query cannot be empty."
    if len(value) > MAX_QUERY_LENGTH:
        return f"Search query exceeds maximum length of {MAX_QUERY_LENGTH} characters."
    return None


def _validate_optional_timestamp(value: str, _prior: list[str]) -> str | None:
    stripped = value.strip()
    if not stripped:
        return None
    try:
        parse_boundary(stripped)
    except (LogUsageError, ValueError) as exc:
        return str(exc)
    return None


def _until_predicate_validator(
    levels: tuple[str, ...],
) -> Callable[[str, list[str]], str | None]:
    def _check(value: str, prior: list[str]) -> str | None:
        err = _validate_optional_timestamp(value, prior)
        if err is not None:
            return err
        contains_val = prior[0]
        since_val = prior[1].strip()
        until_val = value.strip()
        if since_val and until_val:
            try:
                validate_boundaries(since_val, until_val)
            except (LogUsageError, ValueError) as exc:
                return str(exc)
        if not levels and not contains_val and not since_val and not until_val:
            return (
                "Provide at least one severity level, contains text, "
                "since timestamp, or until timestamp."
            )
        return None

    return _check


def _validate_log_output_cb(
    host: WorkflowHost, src_path: str, command_id: str
) -> Callable[[str, list[str]], str | None]:
    def _check(value: str, _prior: list[str]) -> str | None:
        _, err = preflight_output_path(
            clean_interactive_path(value),
            src_path,
            host.cwd,
            command_id=command_id,
        )
        return err

    return _check


def _prompt_input_path(
    host: WorkflowHost, header: str, subheading: str, command_id: str
) -> tuple[str | None, ExitCode | None]:
    values, exit_code = host.prompt_fields(
        header,
        subheading,
        (
            FieldPrompt(
                "Input log file path:",
                validate=validate_input_cb(host, command_id),
            ),
        ),
    )
    if exit_code is not None:
        return None, exit_code
    if values is None:
        return None, None
    return clean_interactive_path(values[0]), None


def _prompt_log_format(
    host: WorkflowHost, header: str
) -> tuple[LogFormat | None, ExitCode | None]:
    selected_idx = 0

    def _toggle(idx: int) -> None:
        nonlocal selected_idx
        if 0 <= idx < len(_FORMAT_CHOICES):
            selected_idx = idx

    def _rows() -> list[tuple[int | None, str, str | None]]:
        rows: list[tuple[int | None, str, str | None]] = []
        for idx, (_, label) in enumerate(_FORMAT_CHOICES):
            mark = "*" if idx == selected_idx else " "
            rows.append((idx, f"({mark}) {label}", None))
        rows.extend([(None, "", ""), (7, "Continue", None), (8, "Back", None)])
        return rows

    action, exit_code = run_options_loop(
        host, header, "LOG FORMAT", _rows, 9, 7, _toggle
    )
    if action == "exit":
        return None, exit_code
    if action == "back":
        return None, None
    return _FORMAT_CHOICES[selected_idx][0], None


def _prompt_export_dry_run(
    host: WorkflowHost, header: str
) -> tuple[bool | None, ExitCode | None]:
    dry_run = False

    def _toggle(_idx: int) -> None:
        nonlocal dry_run
        dry_run = not dry_run

    def _rows() -> list[tuple[int | None, str, str | None]]:
        return [
            (0, f"[{'x' if dry_run else ' '}] Dry run", None),
            (None, "", ""),
            (1, "Continue", None),
            (2, "Back", None),
        ]

    action, exit_code = run_options_loop(
        host, header, "EXPORT OPTIONS", _rows, 3, 1, _toggle
    )
    if action == "exit":
        return None, exit_code
    if action == "back":
        return None, None
    return dry_run, None


def _run_preview_or_export(
    host: WorkflowHost,
    *,
    header: str,
    src_path: str,
    command_id: str,
    base_payload: dict[str, object],
    build_review_entries: Callable[[str, bool], tuple[tuple[str, str], ...]],
    repeat_label: str,
) -> tuple[WorkflowNav | None, ExitCode | None]:
    """Prompt Preview vs Export, optional Output + Dry Run, Review, and Execute."""
    while True:
        choice, exit_code = host.run_menu(
            header,
            "OUTPUT DESTINATION",
            ("Preview results (read-only)", "Export entries to file", "Back"),
        )
        if exit_code is not None:
            return None, exit_code
        if choice is None or choice == 2:
            return None, None
        if choice == 0:
            return execute_and_show(
                host,
                command_id,
                (
                    dict(base_payload),
                    Mode.INSPECT,
                    build_read_grants((src_path,), host.cwd),
                ),
                repeat_label,
            )

        out_values, exit_code = host.prompt_fields(
            header,
            "EXPORT DESTINATION",
            (
                FieldPrompt(
                    "Output file path:",
                    validate=_validate_log_output_cb(host, src_path, command_id),
                ),
            ),
        )
        if exit_code is not None:
            return None, exit_code
        if out_values is None:
            continue
        out_path = clean_interactive_path(out_values[0])

        while True:
            dry_run, exit_code = _prompt_export_dry_run(host, header)
            if exit_code is not None:
                return None, exit_code
            if dry_run is None:
                break
            payload = dict(base_payload)
            payload["output_path"] = out_path
            payload["dry_run"] = dry_run
            exp_mode, exp_grants = build_write_execution(
                src_path, out_path, dry_run=dry_run, cwd=host.cwd
            )
            nav, exit_code = run_write_review(
                host,
                header=header,
                execute_label="Execute export",
                review_entries=build_review_entries(out_path, dry_run),
                dry_run=dry_run,
                command_id=command_id,
                execution=(payload, exp_mode, exp_grants),
                repeat_label=repeat_label,
                extra_notes=(_SENSITIVE_EXPORT_WARNING,),
            )
            if exit_code is not None:
                return None, exit_code
            if nav is None:
                continue
            return nav, None


def run_logs_analyze_workflow(host: WorkflowHost) -> WorkflowReturn:
    """Guided workflow for ``logs.analyze``."""
    header = "USTAAD / LOGS ANALYZE"
    while True:
        in_path, exit_code = _prompt_input_path(
            host, header, "ANALYZE LOGS / INPUT", "logs.analyze"
        )
        if exit_code is not None:
            return None, exit_code
        if in_path is None:
            return "toolkit", None

        while True:
            fmt, exit_code = _prompt_log_format(host, header)
            if exit_code is not None:
                return None, exit_code
            if fmt is None:
                break

            top_vals, exit_code = host.prompt_fields(
                header,
                "ANALYZE LOGS / PATTERN LIMIT",
                (
                    FieldPrompt(
                        "Top error patterns limit (0-100, default 10):",
                        is_path=False,
                        validate=_int_validator("Top pattern limit", 0, 100),
                    ),
                ),
                initial=("10",),
            )
            if exit_code is not None:
                return None, exit_code
            if top_vals is None:
                continue

            nav, exit_code = execute_and_show(
                host,
                "logs.analyze",
                (
                    {"input": in_path, "format": fmt, "top": int(top_vals[0].strip())},
                    Mode.INSPECT,
                    build_read_grants((in_path,), host.cwd),
                ),
                "Analyze another file",
            )
            if exit_code is not None:
                return None, exit_code
            if nav == "repeat":
                break
            return ("root" if nav == "root" else "toolkit"), None


def _prompt_errors_options(
    host: WorkflowHost,
) -> tuple[tuple[bool, bool] | None, ExitCode | None]:
    include_warnings = False
    unique = False

    def _toggle(idx: int) -> None:
        nonlocal include_warnings, unique
        if idx == 0:
            include_warnings = not include_warnings
        else:
            unique = not unique

    def _rows() -> list[tuple[int | None, str, str | None]]:
        return [
            (0, f"[{'x' if include_warnings else ' '}] Include warnings", None),
            (1, f"[{'x' if unique else ' '}] Unique errors only", None),
            (None, "", ""),
            (2, "Continue", None),
            (3, "Back", None),
        ]

    action, exit_code = run_options_loop(
        host, "USTAAD / LOGS ERRORS", "EXTRACTION OPTIONS", _rows, 4, 2, _toggle
    )
    if action == "exit":
        return None, exit_code
    if action == "back":
        return None, None
    return (include_warnings, unique), None


def _errors_review_builder(
    in_path: str,
    fmt: LogFormat,
    include_warnings: bool,
    unique: bool,
    limit: int | None,
) -> Callable[[str, bool], tuple[tuple[str, str], ...]]:
    def _build(out_p: str, dry: bool) -> tuple[tuple[str, str], ...]:
        lim_label = (
            f"{limit} (explicit limit)"
            if limit is not None
            else "All matching entries (within output budget)"
        )
        return (
            ("Input", in_path),
            ("Output", out_p),
            ("Log format", fmt.value),
            ("Include warnings", "Yes" if include_warnings else "No"),
            ("Unique errors", "Yes" if unique else "No"),
            ("Selection limit", lim_label),
            ("Dry run", "Yes" if dry else "No"),
        )

    return _build


def _run_errors_for_input(
    host: WorkflowHost, header: str, in_path: str
) -> tuple[WorkflowNav | None, ExitCode | None]:
    while True:
        fmt, exit_code = _prompt_log_format(host, header)
        if exit_code is not None:
            return None, exit_code
        if fmt is None:
            return None, None

        while True:
            opts, exit_code = _prompt_errors_options(host)
            if exit_code is not None:
                return None, exit_code
            if opts is None:
                break
            include_warnings, unique = opts

            lim_vals, exit_code = host.prompt_fields(
                header,
                "EXTRACT ERRORS / LIMIT",
                (
                    FieldPrompt(
                        "Selection limit (0-10000, blank = 100 preview / all export):",
                        is_path=False,
                        validate=_int_validator(
                            "Selection limit", 0, MAX_RESULTS, allow_empty=True
                        ),
                    ),
                ),
                initial=("",),
            )
            if exit_code is not None:
                return None, exit_code
            if lim_vals is None:
                continue
            lim_raw = lim_vals[0].strip()
            limit = int(lim_raw) if lim_raw else None

            nav, exit_code = _run_preview_or_export(
                host,
                header=header,
                src_path=in_path,
                command_id="logs.errors",
                base_payload={
                    "input": in_path,
                    "format": fmt,
                    "include_warnings": include_warnings,
                    "unique": unique,
                    "limit": limit,
                },
                build_review_entries=_errors_review_builder(
                    in_path, fmt, include_warnings, unique, limit
                ),
                repeat_label="Extract errors again",
            )
            if exit_code is not None:
                return None, exit_code
            if nav is None:
                continue
            return nav, None


def run_logs_errors_workflow(host: WorkflowHost) -> WorkflowReturn:
    """Guided workflow for ``logs.errors`` (preview or export)."""
    header = "USTAAD / LOGS ERRORS"
    while True:
        in_path, exit_code = _prompt_input_path(
            host, header, "EXTRACT ERRORS / INPUT", "logs.errors"
        )
        if exit_code is not None:
            return None, exit_code
        if in_path is None:
            return "toolkit", None

        nav, exit_code = _run_errors_for_input(host, header, in_path)
        if exit_code is not None:
            return None, exit_code
        if nav is None or nav == "repeat":
            continue
        return nav, None


def _prompt_filter_flags(
    host: WorkflowHost,
) -> tuple[tuple[tuple[str, ...], bool, bool] | None, ExitCode | None]:
    selected = [False] * len(_SEVERITIES)
    ignore_case = False
    invert = False

    def _toggle(idx: int) -> None:
        nonlocal ignore_case, invert
        if 0 <= idx < len(_SEVERITIES):
            selected[idx] = not selected[idx]
        elif idx == len(_SEVERITIES):
            ignore_case = not ignore_case
        else:
            invert = not invert

    def _rows() -> list[tuple[int | None, str, str | None]]:
        rows: list[tuple[int | None, str, str | None]] = [
            (None, "", "SEVERITY LEVELS"),
            (None, "", ""),
        ]
        for idx, sev in enumerate(_SEVERITIES):
            rows.append((idx, f"[{'x' if selected[idx] else ' '}] {sev}", None))
        rows.extend(
            [
                (None, "", ""),
                (7, f"[{'x' if ignore_case else ' '}] Ignore case", None),
                (8, f"[{'x' if invert else ' '}] Invert matching", None),
                (None, "", ""),
                (9, "Continue", None),
                (10, "Back", None),
            ]
        )
        return rows

    action, exit_code = run_options_loop(
        host, "USTAAD / LOGS FILTER", "FILTER OPTIONS", _rows, 11, 9, _toggle
    )
    if action == "exit":
        return None, exit_code
    if action == "back":
        return None, None
    levels = tuple(sev for flag, sev in zip(selected, _SEVERITIES, strict=True) if flag)
    return (levels, ignore_case, invert), None


def _filter_review_builder(
    in_path: str,
    fmt: LogFormat,
    levels: tuple[str, ...],
    contains: str | None,
    ignore_case: bool,
    since: str | None,
    until: str | None,
    invert: bool,
    limit: int | None,
) -> Callable[[str, bool], tuple[tuple[str, str], ...]]:
    def _build(out_p: str, dry: bool) -> tuple[tuple[str, str], ...]:
        lim_label = (
            f"{limit} (explicit limit)"
            if limit is not None
            else "All matching entries (within output budget)"
        )
        return (
            ("Input", in_path),
            ("Output", out_p),
            ("Log format", fmt.value),
            ("Severity levels", ", ".join(levels) if levels else "Any"),
            ("Contains text", contains if contains is not None else "None"),
            ("Ignore case", "Yes" if ignore_case else "No"),
            ("Since timestamp", since or "None"),
            ("Until timestamp", until or "None"),
            ("Invert matching", "Yes" if invert else "No"),
            ("Selection limit", lim_label),
            ("Dry run", "Yes" if dry else "No"),
        )

    return _build


def _run_filter_for_input(
    host: WorkflowHost, header: str, in_path: str
) -> tuple[WorkflowNav | None, ExitCode | None]:
    while True:
        fmt, exit_code = _prompt_log_format(host, header)
        if exit_code is not None:
            return None, exit_code
        if fmt is None:
            return None, None

        while True:
            flags, exit_code = _prompt_filter_flags(host)
            if exit_code is not None:
                return None, exit_code
            if flags is None:
                break
            levels, ignore_case, invert = flags

            criteria_vals, exit_code = host.prompt_fields(
                header,
                "FILTER LOGS / PREDICATES & LIMIT",
                (
                    FieldPrompt("Contains literal text (optional):", is_path=False),
                    FieldPrompt(
                        "Since timestamp ISO-8601 (optional):",
                        is_path=False,
                        validate=_validate_optional_timestamp,
                    ),
                    FieldPrompt(
                        "Until timestamp ISO-8601 (optional):",
                        is_path=False,
                        validate=_until_predicate_validator(levels),
                    ),
                    FieldPrompt(
                        "Selection limit (0-10000, blank = 100 preview / all export):",
                        is_path=False,
                        validate=_int_validator(
                            "Selection limit", 0, MAX_RESULTS, allow_empty=True
                        ),
                    ),
                ),
                initial=("", "", "", ""),
            )
            if exit_code is not None:
                return None, exit_code
            if criteria_vals is None:
                continue

            contains = criteria_vals[0] or None
            since = criteria_vals[1].strip() or None
            until = criteria_vals[2].strip() or None
            lim_raw = criteria_vals[3].strip()
            limit = int(lim_raw) if lim_raw else None

            nav, exit_code = _run_preview_or_export(
                host,
                header=header,
                src_path=in_path,
                command_id="logs.filter",
                base_payload={
                    "input": in_path,
                    "format": fmt,
                    "levels": levels,
                    "contains": contains,
                    "ignore_case": ignore_case,
                    "since": since,
                    "until": until,
                    "invert": invert,
                    "limit": limit,
                },
                build_review_entries=_filter_review_builder(
                    in_path,
                    fmt,
                    levels,
                    contains,
                    ignore_case,
                    since,
                    until,
                    invert,
                    limit,
                ),
                repeat_label="Filter another file",
            )
            if exit_code is not None:
                return None, exit_code
            if nav is None:
                continue
            return nav, None


def run_logs_filter_workflow(host: WorkflowHost) -> WorkflowReturn:
    """Guided workflow for ``logs.filter`` (preview or export)."""
    header = "USTAAD / LOGS FILTER"
    while True:
        in_path, exit_code = _prompt_input_path(
            host, header, "FILTER LOGS / INPUT", "logs.filter"
        )
        if exit_code is not None:
            return None, exit_code
        if in_path is None:
            return "toolkit", None

        nav, exit_code = _run_filter_for_input(host, header, in_path)
        if exit_code is not None:
            return None, exit_code
        if nav is None or nav == "repeat":
            continue
        return nav, None


def _prompt_grouping(
    host: WorkflowHost,
) -> tuple[str | None, bool, ExitCode | None]:
    choices: tuple[tuple[str | None, str], ...] = (
        (None, "No time grouping"),
        ("hour", "Group by hour"),
        ("day", "Group by day"),
    )
    selected_idx = 0

    def _toggle(idx: int) -> None:
        nonlocal selected_idx
        if 0 <= idx < len(choices):
            selected_idx = idx

    def _rows() -> list[tuple[int | None, str, str | None]]:
        return [
            (0, f"({'*' if selected_idx == 0 else ' '}) {choices[0][1]}", None),
            (1, f"({'*' if selected_idx == 1 else ' '}) {choices[1][1]}", None),
            (2, f"({'*' if selected_idx == 2 else ' '}) {choices[2][1]}", None),
            (None, "", ""),
            (3, "Continue", None),
            (4, "Back", None),
        ]

    action, exit_code = run_options_loop(
        host, "USTAAD / LOGS STATS", "TIME GROUPING", _rows, 5, 3, _toggle
    )
    if action == "exit":
        return None, False, exit_code
    if action == "back":
        return None, False, None
    return choices[selected_idx][0], True, None


def run_logs_stats_workflow(host: WorkflowHost) -> WorkflowReturn:
    """Guided workflow for ``logs.stats``."""
    header = "USTAAD / LOGS STATS"
    while True:
        in_path, exit_code = _prompt_input_path(
            host, header, "LOG STATISTICS / INPUT", "logs.stats"
        )
        if exit_code is not None:
            return None, exit_code
        if in_path is None:
            return "toolkit", None

        while True:
            fmt, exit_code = _prompt_log_format(host, header)
            if exit_code is not None:
                return None, exit_code
            if fmt is None:
                break

            group_by, proceed, exit_code = _prompt_grouping(host)
            if exit_code is not None:
                return None, exit_code
            if not proceed:
                continue

            nav, exit_code = execute_and_show(
                host,
                "logs.stats",
                (
                    {"input": in_path, "format": fmt, "group_by": group_by},
                    Mode.INSPECT,
                    build_read_grants((in_path,), host.cwd),
                ),
                "Analyze another file",
            )
            if exit_code is not None:
                return None, exit_code
            if nav == "repeat":
                break
            return ("root" if nav == "root" else "toolkit"), None


def _prompt_search_options(
    host: WorkflowHost,
) -> tuple[tuple[bool, tuple[str, ...]] | None, ExitCode | None]:
    ignore_case = False
    selected = [False] * len(_SEVERITIES)

    def _toggle(idx: int) -> None:
        nonlocal ignore_case
        if idx == 0:
            ignore_case = not ignore_case
        elif 1 <= idx <= len(_SEVERITIES):
            selected[idx - 1] = not selected[idx - 1]

    def _rows() -> list[tuple[int | None, str, str | None]]:
        rows: list[tuple[int | None, str, str | None]] = [
            (0, f"[{'x' if ignore_case else ' '}] Ignore case", None),
            (None, "", ""),
            (None, "", "OPTIONAL SEVERITY FILTER"),
            (None, "", ""),
        ]
        for i, sev in enumerate(_SEVERITIES, start=1):
            rows.append((i, f"[{'x' if selected[i - 1] else ' '}] {sev}", None))
        rows.extend([(None, "", ""), (8, "Continue", None), (9, "Back", None)])
        return rows

    action, exit_code = run_options_loop(
        host, "USTAAD / LOGS SEARCH", "SEARCH OPTIONS", _rows, 10, 8, _toggle
    )
    if action == "exit":
        return None, exit_code
    if action == "back":
        return None, None
    levels = tuple(sev for flag, sev in zip(selected, _SEVERITIES, strict=True) if flag)
    return (ignore_case, levels), None


def _run_search_for_query(
    host: WorkflowHost, header: str, in_path: str, raw_query: str
) -> tuple[WorkflowNav | None, ExitCode | None]:
    while True:
        fmt, exit_code = _prompt_log_format(host, header)
        if exit_code is not None:
            return None, exit_code
        if fmt is None:
            return None, None

        while True:
            opts, exit_code = _prompt_search_options(host)
            if exit_code is not None:
                return None, exit_code
            if opts is None:
                break
            ignore_case, levels = opts

            bound_vals, exit_code = host.prompt_fields(
                header,
                "SEARCH LOGS / BOUNDS",
                (
                    FieldPrompt(
                        "Context lines (0-20, default 0):",
                        is_path=False,
                        validate=_int_validator("Context lines", 0, 20),
                    ),
                    FieldPrompt(
                        "Result limit (0-10000, default 100):",
                        is_path=False,
                        validate=_int_validator("Result limit", 0, 10000),
                    ),
                ),
                initial=("0", "100"),
            )
            if exit_code is not None:
                return None, exit_code
            if bound_vals is None:
                continue

            nav, exit_code = execute_and_show(
                host,
                "logs.search",
                (
                    {
                        "input": in_path,
                        "query": raw_query,
                        "format": fmt,
                        "ignore_case": ignore_case,
                        "context": int(bound_vals[0].strip()),
                        "limit": int(bound_vals[1].strip()),
                        "levels": levels,
                    },
                    Mode.INSPECT,
                    build_read_grants((in_path,), host.cwd),
                ),
                "Search another file",
            )
            if exit_code is not None:
                return None, exit_code
            return nav, None


def run_logs_search_workflow(host: WorkflowHost) -> WorkflowReturn:
    """Guided workflow for literal ``logs.search``."""
    header = "USTAAD / LOGS SEARCH"
    while True:
        in_path, exit_code = _prompt_input_path(
            host, header, "SEARCH LOGS / INPUT", "logs.search"
        )
        if exit_code is not None:
            return None, exit_code
        if in_path is None:
            return "toolkit", None

        while True:
            query_vals, exit_code = host.prompt_fields(
                header,
                "SEARCH LOGS / QUERY",
                (
                    FieldPrompt(
                        "Literal search query:",
                        is_path=False,
                        validate=_validate_non_empty_literal,
                    ),
                ),
            )
            if exit_code is not None:
                return None, exit_code
            if query_vals is None:
                break

            nav, exit_code = _run_search_for_query(host, header, in_path, query_vals[0])
            if exit_code is not None:
                return None, exit_code
            if nav is None:
                continue
            if nav == "repeat":
                break
            return nav, None


LOG_WORKFLOW_DISPATCH: dict[
    str,
    Callable[[WorkflowHost], WorkflowReturn],
] = cast(
    dict[str, Callable[[WorkflowHost], WorkflowReturn]],
    {
        "command:logs.analyze": run_logs_analyze_workflow,
        "command:logs.errors": run_logs_errors_workflow,
        "command:logs.filter": run_logs_filter_workflow,
        "command:logs.stats": run_logs_stats_workflow,
        "command:logs.search": run_logs_search_workflow,
    },
)
