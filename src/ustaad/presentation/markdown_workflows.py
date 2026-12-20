"""Guided interactive workflows for Markdown Toolkit utilities."""

from __future__ import annotations

from collections.abc import Callable
from typing import cast

from ustaad.commands import (
    build_md_check_execution,
    build_md_clean_execution,
    build_md_links_execution,
    build_md_stats_execution,
    build_md_toc_execution,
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
from ustaad.utilities.markdown import (
    LineEnding,
    MarkdownCleanOptions,
    clean_interactive_path,
    preflight_output_path,
)


def _prompt_clean_options(
    host: WorkflowHost,
) -> tuple[MarkdownCleanOptions | None, ExitCode | None]:
    trim_ws = True
    collapse_blanks = False
    line_ending: LineEnding = "preserve"
    dry_run = False

    def _toggle(idx: int) -> None:
        nonlocal trim_ws, collapse_blanks, line_ending, dry_run
        if idx == 0:
            trim_ws = not trim_ws
        elif idx == 1:
            collapse_blanks = not collapse_blanks
        elif idx == 2:
            line_ending = "preserve"
        elif idx == 3:
            line_ending = "lf"
        elif idx == 4:
            line_ending = "crlf"
        else:
            dry_run = not dry_run

    def _rows() -> list[tuple[int | None, str, str | None]]:
        return [
            (0, f"[{'x' if trim_ws else ' '}] Trim trailing whitespace", None),
            (1, f"[{'x' if collapse_blanks else ' '}] Collapse blank lines", None),
            (None, "", ""),
            (None, "", "LINE ENDINGS"),
            (None, "", ""),
            (
                2,
                f"({'*' if line_ending == 'preserve' else ' '}) Preserve original",
                None,
            ),
            (3, f"({'*' if line_ending == 'lf' else ' '}) LF", None),
            (4, f"({'*' if line_ending == 'crlf' else ' '}) CRLF", None),
            (None, "", ""),
            (5, f"[{'x' if dry_run else ' '}] Dry run", None),
            (None, "", ""),
            (6, "Continue", None),
            (7, "Back", None),
        ]

    def _validate() -> str | None:
        opts = MarkdownCleanOptions(
            trim_trailing_whitespace=trim_ws,
            collapse_blank_lines=collapse_blanks,
            line_ending=line_ending,
            dry_run=dry_run,
        )
        if not opts.has_effective_operation():
            return "Select at least one cleanup option or target line ending."
        return None

    action, exit_code = run_options_loop(
        host,
        "USTAAD / MD CLEAN",
        "CLEANUP OPTIONS",
        _rows,
        8,
        6,
        _toggle,
        validate_action=_validate,
    )
    if action == "exit":
        return None, exit_code
    if action == "back":
        return None, None
    return (
        MarkdownCleanOptions(
            trim_trailing_whitespace=trim_ws,
            collapse_blank_lines=collapse_blanks,
            line_ending=line_ending,
            dry_run=dry_run,
        ),
        None,
    )


def _prompt_check_options(
    host: WorkflowHost,
) -> tuple[bool | None, ExitCode | None]:
    strict = False

    def _toggle(_idx: int) -> None:
        nonlocal strict
        strict = not strict

    def _rows() -> list[tuple[int | None, str, str | None]]:
        return [
            (0, f"[{'x' if strict else ' '}] Strict mode (fail on warnings)", None),
            (None, "", ""),
            (1, "Check", None),
            (2, "Back", None),
        ]

    action, exit_code = run_options_loop(
        host, "USTAAD / MD CHECK", "CHECK OPTIONS", _rows, 3, 1, _toggle
    )
    if action == "exit":
        return None, exit_code
    if action == "back":
        return None, None
    return strict, None


def _prompt_links_options(
    host: WorkflowHost,
) -> tuple[tuple[str, bool] | None, ExitCode | None]:
    types = ("all", "external", "internal", "anchor", "image")
    labels = (
        "All links",
        "External URLs",
        "Internal local paths",
        "Document anchors",
        "Images",
    )
    type_idx = 0
    check_local = False

    def _toggle(idx: int) -> None:
        nonlocal type_idx, check_local
        if idx < 5:
            type_idx = idx
        else:
            check_local = not check_local

    def _rows() -> list[tuple[int | None, str, str | None]]:
        rows: list[tuple[int | None, str, str | None]] = [
            (None, "", "LINK FILTER"),
            (None, "", ""),
        ]
        for i, label in enumerate(labels):
            rows.append((i, f"({'*' if type_idx == i else ' '}) {label}", None))
        rows.extend(
            [
                (None, "", ""),
                (
                    5,
                    f"[{'x' if check_local else ' '}] Verify local paths & anchors",
                    None,
                ),
                (None, "", ""),
                (6, "Inspect", None),
                (7, "Back", None),
            ]
        )
        return rows

    action, exit_code = run_options_loop(
        host, "USTAAD / MD LINKS", "LINK INSPECTION OPTIONS", _rows, 8, 6, _toggle
    )
    if action == "exit":
        return None, exit_code
    if action == "back":
        return None, None
    return (types[type_idx], check_local), None


def _prompt_dry_run_export(
    host: WorkflowHost,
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
        host, "USTAAD / MD TOC", "EXPORT OPTIONS", _rows, 3, 1, _toggle
    )
    if action == "exit":
        return None, exit_code
    if action == "back":
        return None, None
    return dry_run, None


def _validate_min_level(value: str, _prior: list[str]) -> str | None:
    try:
        num = int(value.strip())
    except ValueError:
        return "Minimum level must be an integer from 1 to 6."
    if not (1 <= num <= 6):
        return "Minimum level must be between 1 and 6."
    return None


def _validate_max_level(value: str, prior: list[str]) -> str | None:
    try:
        num = int(value.strip())
    except ValueError:
        return "Maximum level must be an integer from 1 to 6."
    if not (1 <= num <= 6):
        return "Maximum level must be between 1 and 6."
    min_num = int(prior[0].strip())
    if num < min_num:
        return "Maximum level must be greater than or equal to minimum level."
    return None


def _validate_toc_output_cb(
    host: WorkflowHost, src_path: str
) -> Callable[[str, list[str]], str | None]:
    def _check(value: str, _prior: list[str]) -> str | None:
        _, err = preflight_output_path(
            clean_interactive_path(value),
            src_path,
            host.cwd,
            command_id="md.toc",
        )
        return err

    return _check


def run_md_clean_workflow(host: WorkflowHost) -> WorkflowReturn:
    """Guided workflow for ``md.clean``."""
    fields = (
        FieldPrompt(
            "Input Markdown path:",
            validate=validate_input_cb(host, "md.clean"),
        ),
        FieldPrompt(
            "Output Markdown path:",
            validate=validate_output_cb(host, "md.clean"),
        ),
    )
    saved: tuple[str, ...] = ()
    while True:
        values, exit_code = host.prompt_fields(
            "USTAAD / MD CLEAN",
            "CLEAN MARKDOWN / INPUT & OUTPUT",
            fields,
            initial=saved,
        )
        if exit_code is not None:
            return None, exit_code
        if values is None:
            return "toolkit", None
        saved = tuple(values)

        while True:
            opts, exit_code = _prompt_clean_options(host)
            if exit_code is not None:
                return None, exit_code
            if opts is None:
                break
            in_path = clean_interactive_path(values[0])
            out_path = clean_interactive_path(values[1])
            eol_label = {"preserve": "Preserve", "lf": "LF", "crlf": "CRLF"}[
                opts.line_ending
            ]
            nav, exit_code = run_write_review(
                host,
                header="USTAAD / MD CLEAN",
                execute_label="Execute cleanup",
                review_entries=(
                    ("Input", in_path),
                    ("Output", out_path),
                    (
                        "Trim trailing whitespace",
                        "Yes" if opts.trim_trailing_whitespace else "No",
                    ),
                    (
                        "Collapse blank lines",
                        "Yes" if opts.collapse_blank_lines else "No",
                    ),
                    ("Line endings", eol_label),
                    ("Dry run", "Yes" if opts.dry_run else "No"),
                ),
                dry_run=opts.dry_run,
                command_id="md.clean",
                execution=build_md_clean_execution(
                    in_path, out_path, opts, cwd=host.cwd
                ),
                repeat_label="Clean another file",
            )
            if exit_code is not None:
                return None, exit_code
            if nav is None:
                continue
            if nav == "repeat":
                saved = ()
                break
            return nav, None


def run_md_check_workflow(host: WorkflowHost) -> WorkflowReturn:
    """Guided workflow for ``md.check`` (read-only)."""
    fields = (
        FieldPrompt(
            "Input Markdown path:",
            validate=validate_input_cb(host, "md.check"),
        ),
    )
    saved: tuple[str, ...] = ()
    while True:
        values, exit_code = host.prompt_fields(
            "USTAAD / MD CHECK",
            "CHECK MARKDOWN / INPUT",
            fields,
            initial=saved,
        )
        if exit_code is not None:
            return None, exit_code
        if values is None:
            return "toolkit", None
        saved = tuple(values)

        strict, exit_code = _prompt_check_options(host)
        if exit_code is not None:
            return None, exit_code
        if strict is None:
            continue
        in_path = clean_interactive_path(values[0])
        nav, exit_code = execute_and_show(
            host,
            "md.check",
            build_md_check_execution(in_path, strict=strict, cwd=host.cwd),
            "Check another file",
        )
        if exit_code is not None:
            return None, exit_code
        if nav == "repeat":
            saved = ()
            continue
        return nav, None


def run_md_toc_workflow(host: WorkflowHost) -> WorkflowReturn:
    """Guided workflow for ``md.toc`` (display or optional export)."""
    input_field = (
        FieldPrompt(
            "Input Markdown path:",
            validate=validate_input_cb(host, "md.toc"),
        ),
    )
    level_fields = (
        FieldPrompt(
            "Minimum heading level (1-6):",
            is_path=False,
            validate=_validate_min_level,
        ),
        FieldPrompt(
            "Maximum heading level (1-6):",
            is_path=False,
            validate=_validate_max_level,
        ),
    )
    saved_in: tuple[str, ...] = ()
    saved_levels: tuple[str, ...] = ("1", "6")
    while True:
        in_vals, exit_code = host.prompt_fields(
            "USTAAD / MD TOC",
            "TABLE OF CONTENTS / INPUT",
            input_field,
            initial=saved_in,
        )
        if exit_code is not None:
            return None, exit_code
        if in_vals is None:
            return "toolkit", None
        saved_in = tuple(in_vals)
        in_path = clean_interactive_path(in_vals[0])

        repeat_outer = False
        while not repeat_outer:
            lvl_vals, exit_code = host.prompt_fields(
                "USTAAD / MD TOC",
                "TABLE OF CONTENTS / HEADING LEVELS",
                level_fields,
                initial=saved_levels,
            )
            if exit_code is not None:
                return None, exit_code
            if lvl_vals is None:
                break
            saved_levels = (lvl_vals[0].strip(), lvl_vals[1].strip())
            min_level = int(saved_levels[0])
            max_level = int(saved_levels[1])

            while not repeat_outer:
                mode_choice, exit_code = host.run_menu(
                    "USTAAD / MD TOC",
                    "OUTPUT MODE",
                    (
                        "Display TOC (read-only)",
                        "Export TOC to Markdown file",
                        "Back",
                    ),
                )
                if exit_code is not None:
                    return None, exit_code
                if mode_choice is None or mode_choice == 2:
                    break
                if mode_choice == 0:
                    nav, exit_code = execute_and_show(
                        host,
                        "md.toc",
                        build_md_toc_execution(
                            in_path,
                            min_level=min_level,
                            max_level=max_level,
                            cwd=host.cwd,
                        ),
                        "Generate another TOC",
                    )
                    if exit_code is not None:
                        return None, exit_code
                    if nav == "repeat":
                        saved_in = ()
                        saved_levels = ("1", "6")
                        repeat_outer = True
                        break
                    return nav, None

                saved_out: tuple[str, ...] = ()
                out_field = (
                    FieldPrompt(
                        "Output Markdown path:",
                        validate=_validate_toc_output_cb(host, in_path),
                    ),
                )
                while not repeat_outer:
                    out_vals, exit_code = host.prompt_fields(
                        "USTAAD / MD TOC",
                        "EXPORT TOC / OUTPUT FILE",
                        out_field,
                        initial=saved_out,
                    )
                    if exit_code is not None:
                        return None, exit_code
                    if out_vals is None:
                        break
                    saved_out = tuple(out_vals)
                    out_path = clean_interactive_path(out_vals[0])

                    while not repeat_outer:
                        dry_run, exit_code = _prompt_dry_run_export(host)
                        if exit_code is not None:
                            return None, exit_code
                        if dry_run is None:
                            break
                        nav, exit_code = run_write_review(
                            host,
                            header="USTAAD / MD TOC",
                            execute_label="Execute TOC export",
                            review_entries=(
                                ("Input", in_path),
                                ("Output", out_path),
                                ("Heading levels", f"{min_level}..{max_level}"),
                                ("Dry run", "Yes" if dry_run else "No"),
                            ),
                            dry_run=dry_run,
                            command_id="md.toc",
                            execution=build_md_toc_execution(
                                in_path,
                                min_level=min_level,
                                max_level=max_level,
                                output_path=out_path,
                                dry_run=dry_run,
                                cwd=host.cwd,
                            ),
                            repeat_label="Generate another TOC",
                        )
                        if exit_code is not None:
                            return None, exit_code
                        if nav is None:
                            continue
                        if nav == "repeat":
                            saved_in = ()
                            saved_levels = ("1", "6")
                            repeat_outer = True
                            break
                        return nav, None


def run_md_links_workflow(host: WorkflowHost) -> WorkflowReturn:
    """Guided workflow for ``md.links`` (read-only)."""
    fields = (
        FieldPrompt(
            "Input Markdown path:",
            validate=validate_input_cb(host, "md.links"),
        ),
    )
    saved: tuple[str, ...] = ()
    while True:
        values, exit_code = host.prompt_fields(
            "USTAAD / MD LINKS",
            "INSPECT LINKS / INPUT",
            fields,
            initial=saved,
        )
        if exit_code is not None:
            return None, exit_code
        if values is None:
            return "toolkit", None
        saved = tuple(values)

        opts, exit_code = _prompt_links_options(host)
        if exit_code is not None:
            return None, exit_code
        if opts is None:
            continue
        link_type, check_local = opts
        in_path = clean_interactive_path(values[0])
        nav, exit_code = execute_and_show(
            host,
            "md.links",
            build_md_links_execution(
                in_path, link_type=link_type, check_local=check_local, cwd=host.cwd
            ),
            "Inspect another file",
        )
        if exit_code is not None:
            return None, exit_code
        if nav == "repeat":
            saved = ()
            continue
        return nav, None


def run_md_stats_workflow(host: WorkflowHost) -> WorkflowReturn:
    """Guided workflow for ``md.stats`` (read-only)."""
    while True:
        values, exit_code = host.prompt_fields(
            "USTAAD / MD STATS",
            "MARKDOWN STATISTICS / INPUT",
            (
                FieldPrompt(
                    "Input Markdown path:",
                    validate=validate_input_cb(host, "md.stats"),
                ),
            ),
        )
        if exit_code is not None:
            return None, exit_code
        if values is None:
            return "toolkit", None
        in_path = clean_interactive_path(values[0])
        nav, exit_code = execute_and_show(
            host,
            "md.stats",
            build_md_stats_execution(in_path, cwd=host.cwd),
            "Analyze another file",
        )
        if exit_code is not None:
            return None, exit_code
        if nav != "repeat":
            return nav, None


MARKDOWN_WORKFLOW_DISPATCH: dict[
    str,
    Callable[[WorkflowHost], WorkflowReturn],
] = cast(
    dict[str, Callable[[WorkflowHost], WorkflowReturn]],
    {
        "command:md.clean": run_md_clean_workflow,
        "command:md.check": run_md_check_workflow,
        "command:md.toc": run_md_toc_workflow,
        "command:md.links": run_md_links_workflow,
        "command:md.stats": run_md_stats_workflow,
    },
)
