"""Guided interactive workflows for JSON Toolkit utilities."""

from __future__ import annotations

from collections.abc import Callable
from typing import cast

from ustaad.commands import (
    build_json_diff_execution,
    build_json_format_execution,
    build_json_minify_execution,
    build_json_query_execution,
    build_json_stats_execution,
    build_json_validate_execution,
)
from ustaad.exit_codes import ExitCode
from ustaad.presentation.text_workflows import (
    FieldPrompt,
    WorkflowHost,
    WorkflowReturn,
    execute_and_show,
    run_options_loop,
    run_write_review,
    validate_input_cb,
    validate_output_cb,
)
from ustaad.utilities.json import (
    DEFAULT_INDENT,
    JsonFormatOptions,
    JsonMinifyOptions,
    clean_interactive_path,
    parse_query_path,
)
from ustaad.utilities.text._common import TextCommandFailure


def _prompt_format_options(
    host: WorkflowHost,
) -> tuple[JsonFormatOptions | None, ExitCode | None]:
    indent = DEFAULT_INDENT
    sort_keys = False
    ensure_ascii = False
    dry_run = False

    def _toggle(idx: int) -> None:
        nonlocal indent, sort_keys, ensure_ascii, dry_run
        if idx in {0, 1, 2}:
            indent = {0: 2, 1: 4, 2: 8}[idx]
        elif idx == 3:
            sort_keys = not sort_keys
        elif idx == 4:
            ensure_ascii = not ensure_ascii
        else:
            dry_run = not dry_run

    def _rows() -> list[tuple[int | None, str, str | None]]:
        return [
            (None, "", "INDENTATION"),
            (None, "", ""),
            (0, f"({'*' if indent == 2 else ' '}) 2 spaces", None),
            (1, f"({'*' if indent == 4 else ' '}) 4 spaces", None),
            (2, f"({'*' if indent == 8 else ' '}) 8 spaces", None),
            (None, "", ""),
            (3, f"[{'x' if sort_keys else ' '}] Sort object keys", None),
            (
                4,
                f"[{'x' if ensure_ascii else ' '}] Escape non-ASCII (ASCII only)",
                None,
            ),
            (5, f"[{'x' if dry_run else ' '}] Dry run", None),
            (None, "", ""),
            (6, "Continue", None),
            (7, "Back", None),
        ]

    action, exit_code = run_options_loop(
        host, "USTAAD / JSON FORMAT", "FORMATTING OPTIONS", _rows, 8, 6, _toggle
    )
    if action == "exit":
        return None, exit_code
    if action == "back":
        return None, None
    return (
        JsonFormatOptions(
            indent=indent,
            sort_keys=sort_keys,
            ensure_ascii=ensure_ascii,
            dry_run=dry_run,
        ),
        None,
    )


def _prompt_minify_options(
    host: WorkflowHost,
) -> tuple[JsonMinifyOptions | None, ExitCode | None]:
    sort_keys = False
    ensure_ascii = False
    dry_run = False

    def _toggle(idx: int) -> None:
        nonlocal sort_keys, ensure_ascii, dry_run
        if idx == 0:
            sort_keys = not sort_keys
        elif idx == 1:
            ensure_ascii = not ensure_ascii
        else:
            dry_run = not dry_run

    def _rows() -> list[tuple[int | None, str, str | None]]:
        return [
            (0, f"[{'x' if sort_keys else ' '}] Sort object keys", None),
            (
                1,
                f"[{'x' if ensure_ascii else ' '}] Escape non-ASCII (ASCII only)",
                None,
            ),
            (2, f"[{'x' if dry_run else ' '}] Dry run", None),
            (None, "", ""),
            (3, "Continue", None),
            (4, "Back", None),
        ]

    action, exit_code = run_options_loop(
        host, "USTAAD / JSON MINIFY", "MINIFY OPTIONS", _rows, 5, 3, _toggle
    )
    if action == "exit":
        return None, exit_code
    if action == "back":
        return None, None
    return (
        JsonMinifyOptions(
            sort_keys=sort_keys,
            ensure_ascii=ensure_ascii,
            dry_run=dry_run,
        ),
        None,
    )


def _prompt_diff_options(
    host: WorkflowHost,
) -> tuple[bool | None, ExitCode | None]:
    unordered = False

    def _toggle(_idx: int) -> None:
        nonlocal unordered
        unordered = not unordered

    def _rows() -> list[tuple[int | None, str, str | None]]:
        return [
            (0, f"[{'x' if unordered else ' '}] Unordered array comparison", None),
            (None, "", ""),
            (1, "Compare", None),
            (2, "Back", None),
        ]

    action, exit_code = run_options_loop(
        host, "USTAAD / JSON DIFF", "COMPARISON OPTIONS", _rows, 3, 1, _toggle
    )
    if action == "exit":
        return None, exit_code
    if action == "back":
        return None, None
    return unordered, None


def _validate_query_cb(value: str, _prior: list[str]) -> str | None:
    try:
        parse_query_path(value)
    except TextCommandFailure as failure:
        return failure.message
    return None


def run_json_format_workflow(host: WorkflowHost) -> WorkflowReturn:
    """Guided workflow for ``json.format``."""
    fields = (
        FieldPrompt(
            "Input JSON path:",
            validate=validate_input_cb(host, "json.format"),
        ),
        FieldPrompt(
            "Output JSON path:",
            validate=validate_output_cb(host, "json.format"),
        ),
    )
    saved: tuple[str, ...] = ()
    while True:
        values, exit_code = host.prompt_fields(
            "USTAAD / JSON FORMAT",
            "FORMAT JSON / INPUT & OUTPUT",
            fields,
            initial=saved,
        )
        if exit_code is not None:
            return None, exit_code
        if values is None:
            return "toolkit", None
        saved = tuple(values)

        while True:
            opts, exit_code = _prompt_format_options(host)
            if exit_code is not None:
                return None, exit_code
            if opts is None:
                break
            in_path = clean_interactive_path(values[0])
            out_path = clean_interactive_path(values[1])
            nav, exit_code = run_write_review(
                host,
                header="USTAAD / JSON FORMAT",
                execute_label="Execute formatting",
                review_entries=(
                    ("Input", in_path),
                    ("Output", out_path),
                    ("Indentation", f"{opts.indent} spaces"),
                    ("Sort keys", "Yes" if opts.sort_keys else "No"),
                    ("Ensure ASCII", "Yes" if opts.ensure_ascii else "No"),
                    ("Dry run", "Yes" if opts.dry_run else "No"),
                ),
                dry_run=opts.dry_run,
                command_id="json.format",
                execution=build_json_format_execution(
                    in_path, out_path, opts, cwd=host.cwd
                ),
                repeat_label="Format another file",
            )
            if exit_code is not None:
                return None, exit_code
            if nav is None:
                continue
            if nav == "repeat":
                saved = ()
                break
            return nav, None


def run_json_validate_workflow(host: WorkflowHost) -> WorkflowReturn:
    """Guided workflow for ``json.validate`` (read-only)."""
    fields = (
        FieldPrompt(
            "Input JSON path:",
            validate=validate_input_cb(host, "json.validate"),
        ),
    )
    while True:
        values, exit_code = host.prompt_fields(
            "USTAAD / JSON VALIDATE",
            "VALIDATE JSON / INPUT",
            fields,
        )
        if exit_code is not None:
            return None, exit_code
        if values is None:
            return "toolkit", None
        in_path = clean_interactive_path(values[0])
        nav, exit_code = execute_and_show(
            host,
            "json.validate",
            build_json_validate_execution(in_path, cwd=host.cwd),
            "Validate another file",
        )
        if exit_code is not None:
            return None, exit_code
        if nav != "repeat":
            return nav, None


def run_json_minify_workflow(host: WorkflowHost) -> WorkflowReturn:
    """Guided workflow for ``json.minify``."""
    fields = (
        FieldPrompt(
            "Input JSON path:",
            validate=validate_input_cb(host, "json.minify"),
        ),
        FieldPrompt(
            "Output JSON path:",
            validate=validate_output_cb(host, "json.minify"),
        ),
    )
    saved: tuple[str, ...] = ()
    while True:
        values, exit_code = host.prompt_fields(
            "USTAAD / JSON MINIFY",
            "MINIFY JSON / INPUT & OUTPUT",
            fields,
            initial=saved,
        )
        if exit_code is not None:
            return None, exit_code
        if values is None:
            return "toolkit", None
        saved = tuple(values)

        while True:
            opts, exit_code = _prompt_minify_options(host)
            if exit_code is not None:
                return None, exit_code
            if opts is None:
                break
            in_path = clean_interactive_path(values[0])
            out_path = clean_interactive_path(values[1])
            nav, exit_code = run_write_review(
                host,
                header="USTAAD / JSON MINIFY",
                execute_label="Execute minification",
                review_entries=(
                    ("Input", in_path),
                    ("Output", out_path),
                    ("Sort keys", "Yes" if opts.sort_keys else "No"),
                    ("Ensure ASCII", "Yes" if opts.ensure_ascii else "No"),
                    ("Dry run", "Yes" if opts.dry_run else "No"),
                ),
                dry_run=opts.dry_run,
                command_id="json.minify",
                execution=build_json_minify_execution(
                    in_path, out_path, opts, cwd=host.cwd
                ),
                repeat_label="Minify another file",
            )
            if exit_code is not None:
                return None, exit_code
            if nav is None:
                continue
            if nav == "repeat":
                saved = ()
                break
            return nav, None


def run_json_diff_workflow(host: WorkflowHost) -> WorkflowReturn:
    """Guided workflow for ``json.diff`` (read-only)."""
    fields = (
        FieldPrompt(
            "First JSON file path:",
            validate=validate_input_cb(host, "json.diff", label="First JSON file"),
        ),
        FieldPrompt(
            "Second JSON file path:",
            validate=validate_input_cb(host, "json.diff", label="Second JSON file"),
        ),
    )
    saved: tuple[str, ...] = ()
    while True:
        values, exit_code = host.prompt_fields(
            "USTAAD / JSON DIFF",
            "COMPARE JSON DOCUMENTS / INPUT FILES",
            fields,
            initial=saved,
        )
        if exit_code is not None:
            return None, exit_code
        if values is None:
            return "toolkit", None
        saved = tuple(values)

        unordered, exit_code = _prompt_diff_options(host)
        if exit_code is not None:
            return None, exit_code
        if unordered is None:
            continue
        nav, exit_code = execute_and_show(
            host,
            "json.diff",
            build_json_diff_execution(
                clean_interactive_path(values[0]),
                clean_interactive_path(values[1]),
                unordered_arrays=unordered,
                cwd=host.cwd,
            ),
            "Compare other documents",
        )
        if exit_code is not None:
            return None, exit_code
        if nav == "repeat":
            saved = ()
            continue
        return nav, None


def run_json_query_workflow(host: WorkflowHost) -> WorkflowReturn:
    """Guided workflow for ``json.query`` (read-only)."""
    fields = (
        FieldPrompt(
            "Input JSON path:",
            validate=validate_input_cb(host, "json.query"),
        ),
        FieldPrompt(
            'Query path (e.g. $, users[0].name, ["app.version"]):',
            is_path=False,
            validate=_validate_query_cb,
        ),
    )
    while True:
        values, exit_code = host.prompt_fields(
            "USTAAD / JSON QUERY",
            "QUERY JSON / INPUT & PATH",
            fields,
        )
        if exit_code is not None:
            return None, exit_code
        if values is None:
            return "toolkit", None
        nav, exit_code = execute_and_show(
            host,
            "json.query",
            build_json_query_execution(
                clean_interactive_path(values[0]),
                query=values[1],
                cwd=host.cwd,
            ),
            "Run another query",
        )
        if exit_code is not None:
            return None, exit_code
        if nav != "repeat":
            return nav, None


def run_json_stats_workflow(host: WorkflowHost) -> WorkflowReturn:
    """Guided workflow for ``json.stats`` (read-only)."""
    fields = (
        FieldPrompt(
            "Input JSON path:",
            validate=validate_input_cb(host, "json.stats"),
        ),
    )
    while True:
        values, exit_code = host.prompt_fields(
            "USTAAD / JSON STATS",
            "JSON STATISTICS / INPUT",
            fields,
        )
        if exit_code is not None:
            return None, exit_code
        if values is None:
            return "toolkit", None
        nav, exit_code = execute_and_show(
            host,
            "json.stats",
            build_json_stats_execution(clean_interactive_path(values[0]), cwd=host.cwd),
            "Analyze another file",
        )
        if exit_code is not None:
            return None, exit_code
        if nav != "repeat":
            return nav, None


JSON_WORKFLOW_DISPATCH: dict[
    str,
    Callable[[WorkflowHost], WorkflowReturn],
] = cast(
    dict[str, Callable[[WorkflowHost], WorkflowReturn]],
    {
        "command:json.format": run_json_format_workflow,
        "command:json.validate": run_json_validate_workflow,
        "command:json.minify": run_json_minify_workflow,
        "command:json.diff": run_json_diff_workflow,
        "command:json.query": run_json_query_workflow,
        "command:json.stats": run_json_stats_workflow,
    },
)
