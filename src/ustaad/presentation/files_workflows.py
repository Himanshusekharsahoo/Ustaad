"""Guided interactive workflows for all 13 Files Toolkit commands."""
# ruff: noqa
# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownMemberType=false, reportGeneralTypeIssues=false, reportReturnType=false, reportAttributeAccessIssue=false, reportUnnecessaryComparison=false, reportPrivateUsage=false, reportCallIssue=false, reportArgumentType=false

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import cast

from ustaad.commands import build_files_execution
from ustaad.core.hashing import SUPPORTED_HASH_ALGORITHMS
from ustaad.core.paths import is_protected_path, local
from ustaad.core.reporting import resolve_exit
from ustaad.exit_codes import ExitCode
from ustaad.presentation.text_workflows import (
    FieldPrompt,
    WorkflowHost,
    WorkflowReturn,
    execute_and_show,
    run_options_loop,
    run_write_review,
)
from ustaad.utilities.files import (
    DEFAULT_DUPLICATES_TOP,
    DEFAULT_LARGE_TOP,
    DEFAULT_REPORT_TOP,
    DEFAULT_SIZE_TOP,
    DEFAULT_VALIDATE_LIMIT,
    ORGANIZE_CONFLICTS,
    ORGANIZE_RULES,
    parse_size,
)
from ustaad.utilities.files._validate import _PROFILES as VALIDATION_PROFILES
from ustaad.utilities.text import clean_interactive_path, preflight_output_path


def _split_csv(value: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in value.split(",") if part.strip())


def _base_request(
    target: str,
    *,
    recursive: bool = False,
    depth: int | None = None,
    include: tuple[str, ...] = (),
    exclude: tuple[str, ...] = (),
    include_hidden: bool = False,
    no_gitignore: bool = False,
    no_default_excludes: bool = False,
    limit: int = 100,
) -> dict[str, object]:
    return {
        "target": target or ".",
        "recursive": recursive,
        "depth": depth,
        "include": include,
        "exclude": exclude,
        "include_hidden": include_hidden,
        "no_default_excludes": no_default_excludes,
        "no_gitignore": no_gitignore,
        "limit": limit,
    }


def _validate_nonempty(label: str) -> Callable[[str, list[str]], str | None]:
    def _check(value: str, _prior: list[str]) -> str | None:
        if not clean_interactive_path(value):
            return f"{label} cannot be empty."
        return None

    return _check


def _validate_target_path(
    host: WorkflowHost, *, label: str = "Target path", allow_empty: bool = False
) -> Callable[[str, list[str]], str | None]:
    def _check(value: str, _prior: list[str]) -> str | None:
        cleaned = clean_interactive_path(value)
        if not cleaned:
            return None if allow_empty else f"{label} cannot be empty."
        if "\x00" in cleaned:
            return f"{label} contains unsafe control characters."
        cand = Path(cleaned)
        if not cand.is_absolute() and cand.anchor:
            return f"{label} cannot be a drive-relative path."
        resolved = cand if cand.is_absolute() else host.cwd / cand
        try:
            local(resolved)
        except Exception:
            return f"{label} spelling is unsafe or uses a reserved name."
        if is_protected_path(resolved):
            return f"{label} points to a protected path."
        return None

    return _check


def _validate_optional_size(value: str, _prior: list[str]) -> str | None:
    stripped = value.strip()
    if not stripped:
        return None
    try:
        parse_size(stripped)
    except ValueError as exc:
        return str(exc)
    return None


def _validate_optional_int(
    label: str, min_val: int, max_val: int | None = None
) -> Callable[[str, list[str]], str | None]:
    def _check(value: str, _prior: list[str]) -> str | None:
        stripped = value.strip()
        if not stripped:
            return None
        try:
            parsed = int(stripped)
        except ValueError:
            return f"{label} must be an integer."
        if parsed < min_val or (max_val is not None and parsed > max_val):
            bound = (
                f"between {min_val} and {max_val}"
                if max_val is not None
                else f">= {min_val}"
            )
            return f"{label} must be {bound}."
        return None

    return _check


def _validate_export_json(
    host: WorkflowHost, command_id: str
) -> Callable[[str, list[str]], str | None]:
    def _check(value: str, prior: list[str]) -> str | None:
        src = clean_interactive_path(prior[0]) if prior else "."
        out = clean_interactive_path(value)
        _, err = preflight_output_path(
            out, src, host.cwd, command_id=command_id, label="Output file"
        )
        return err

    return _check


def _exec_direct(
    host: WorkflowHost,
    sub_name: str,
    data: dict[str, object],
    repeat_label: str,
) -> WorkflowReturn:
    req, mode, grants = build_files_execution(sub_name, data, cwd=host.cwd)
    nav, exit_code = execute_and_show(
        host, f"files.{sub_name}", (req, mode, grants), repeat_label
    )
    if exit_code is not None:
        return None, exit_code
    if nav == "repeat":
        return None, None
    return nav, None


def _preview_confirm_and_execute(
    host: WorkflowHost,
    *,
    sub_name: str,
    header: str,
    confirm_label: str,
    preview_data: dict[str, object],
    execute_data: dict[str, object],
    repeat_label: str,
) -> tuple[str | None, ExitCode | None]:
    """Run Mode.PREVIEW first, require explicit confirmation, then run Mode.EXECUTE."""
    cmd_id = f"files.{sub_name}"
    req_p, mode_p, grants_p = build_files_execution(
        sub_name, preview_data, cwd=host.cwd
    )
    preview_result = host.execute(cmd_id, req_p, mode_p, grants_p)

    if resolve_exit(preview_result) != ExitCode.SUCCESS:
        nav, r_exit = host.show_result(preview_result, repeat_label)
        return ("repeat" if nav == "repeat" else nav), r_exit

    planned_count = dict(preview_result.data).get("planned_count", 0)
    if planned_count == 0:
        nav, r_exit = host.show_result(preview_result, repeat_label)
        return ("repeat" if nav == "repeat" else nav), r_exit

    body_lines: list[str] = [f"{k}: {v}" for k, v in preview_result.summary_items]
    for sec_title, sec_lines in preview_result.sections:
        body_lines.extend(["", sec_title, *sec_lines[:20]])
    if preview_result.limitations:
        body_lines.extend(["", *preview_result.limitations[:3]])
    body_lines.extend(
        [
            "",
            "Dry-run preview complete. Confirm below to write journal & apply changes.",
        ]
    )

    choice, m_exit = host.run_menu(
        header,
        "PREVIEW & EXECUTION CONFIRMATION",
        (confirm_label, "Back", "Cancel (Keep dry-run only)"),
        body_lines=tuple(body_lines),
    )
    if m_exit is not None:
        return None, m_exit
    if choice is None or choice == 1:
        return "back", None
    if choice == 2:
        return "toolkit", None

    req_e, mode_e, grants_e = build_files_execution(
        sub_name, execute_data, cwd=host.cwd
    )
    exec_result = host.execute(cmd_id, req_e, mode_e, grants_e)
    nav, e_exit = host.show_result(exec_result, repeat_label)
    if e_exit is not None:
        return None, e_exit
    return nav, None


def _prompt_scan_flags(
    host: WorkflowHost, header: str, subheading: str = "SCAN OPTIONS"
) -> tuple[tuple[bool, bool, bool, bool] | None, ExitCode | None]:
    """Prompt (recursive, include_hidden, use_gitignore, add_more) flags."""
    recursive = False
    include_hidden = False
    use_gitignore = True
    more_filters = False

    def _toggle(idx: int) -> None:
        nonlocal recursive, include_hidden, use_gitignore, more_filters
        if idx == 0:
            recursive = not recursive
        elif idx == 1:
            include_hidden = not include_hidden
        elif idx == 2:
            use_gitignore = not use_gitignore
        else:
            more_filters = not more_filters

    def _rows() -> list[tuple[int | None, str, str | None]]:
        return [
            (
                0,
                f"[{'x' if recursive else ' '}] Search subdirectories recursively",
                None,
            ),
            (1, f"[{'x' if include_hidden else ' '}] Include hidden entries", None),
            (2, f"[{'x' if use_gitignore else ' '}] Respect .gitignore rules", None),
            (3, f"[{'x' if more_filters else ' '}] Configure advanced filters", None),
            (None, "", ""),
            (4, "Continue", None),
            (5, "Back", None),
        ]

    action, exit_code = run_options_loop(host, header, subheading, _rows, 6, 4, _toggle)
    if action == "exit":
        return None, exit_code
    if action == "back":
        return None, None
    return (recursive, include_hidden, use_gitignore, more_filters), None


def run_files_find_workflow(host: WorkflowHost) -> WorkflowReturn:
    """Guided workflow for ``files.find`` (read-only)."""
    header = "USTAAD / FILES FIND"
    while True:
        vals, e_code = host.prompt_fields(
            header,
            "TARGET DIRECTORY",
            (FieldPrompt("Target directory:", validate=_validate_target_path(host)),),
            initial=(".",),
        )
        if e_code is not None:
            return None, e_code
        if vals is None:
            return "toolkit", None
        target = clean_interactive_path(vals[0]) or "."

        kind_choice = 0
        recursive = False
        include_hidden = False
        empty_only = False
        extra = False
        kinds = ("any", "file", "directory")

        def _toggle(idx: int) -> None:
            nonlocal kind_choice, recursive, include_hidden, empty_only, extra
            if idx in {0, 1, 2}:
                kind_choice = idx
            elif idx == 3:
                recursive = not recursive
            elif idx == 4:
                include_hidden = not include_hidden
            elif idx == 5:
                empty_only = not empty_only
            else:
                extra = not extra

        def _rows() -> list[tuple[int | None, str, str | None]]:
            return [
                (None, "", "ENTRY TYPE"),
                (0, f"({'*' if kind_choice == 0 else ' '}) Any", None),
                (1, f"({'*' if kind_choice == 1 else ' '}) Files only", None),
                (2, f"({'*' if kind_choice == 2 else ' '}) Directories only", None),
                (None, "", ""),
                (3, f"[{'x' if recursive else ' '}] Recursive", None),
                (4, f"[{'x' if include_hidden else ' '}] Include hidden", None),
                (5, f"[{'x' if empty_only else ' '}] Empty entries only", None),
                (6, f"[{'x' if extra else ' '}] Name / extension / size filters", None),
                (None, "", ""),
                (7, "Search", None),
                (8, "Back", None),
            ]

        act, o_code = run_options_loop(
            host, header, "FIND OPTIONS", _rows, 9, 7, _toggle
        )
        if o_code is not None:
            return None, o_code
        if act == "back":
            continue

        names: tuple[str, ...] = ()
        exts: tuple[str, ...] = ()
        min_sz: str | None = None
        if extra:
            fvals, f_code = host.prompt_fields(
                header,
                "OPTIONAL FILTERS (LEAVE BLANK TO SKIP)",
                (
                    FieldPrompt("Name globs (comma-separated):", is_path=False),
                    FieldPrompt("Extensions (e.g. py, md):", is_path=False),
                    FieldPrompt(
                        "Minimum size (e.g. 1KB, 10MiB):",
                        is_path=False,
                        validate=_validate_optional_size,
                    ),
                ),
            )
            if f_code is not None:
                return None, f_code
            if fvals is None:
                continue
            names = _split_csv(fvals[0])
            exts = _split_csv(fvals[1])
            min_sz = fvals[2].strip() or None

        data = _base_request(target, recursive=recursive, include_hidden=include_hidden)
        data.update(
            {
                "names": names,
                "ext": exts,
                "type": kinds[kind_choice],
                "min_size": min_sz,
                "empty": empty_only,
            }
        )
        nav, r_code = _exec_direct(host, "find", data, "Find more files")
        if r_code is not None:
            return None, r_code
        if nav in {"toolkit", "root"}:
            return nav, None


def run_files_large_workflow(host: WorkflowHost) -> WorkflowReturn:
    """Guided workflow for ``files.large`` (read-only)."""
    header = "USTAAD / LARGE FILES"
    while True:
        vals, e_code = host.prompt_fields(
            header,
            "TARGET DIRECTORY",
            (FieldPrompt("Target directory:", validate=_validate_target_path(host)),),
            initial=(".",),
        )
        if e_code is not None:
            return None, e_code
        if vals is None:
            return "toolkit", None
        target = clean_interactive_path(vals[0]) or "."

        flags, f_code = _prompt_scan_flags(host, header, "LARGE FILE SCAN OPTIONS")
        if f_code is not None:
            return None, f_code
        if flags is None:
            continue
        recursive, include_hidden, use_gitignore, extra = flags

        min_size = "10MiB"
        top = DEFAULT_LARGE_TOP
        if extra:
            ov, o_code = host.prompt_fields(
                header,
                "THRESHOLD & LIMIT",
                (
                    FieldPrompt(
                        "Minimum size (default 10MiB):",
                        is_path=False,
                        validate=_validate_optional_size,
                    ),
                    FieldPrompt(
                        f"Top files to list (default {DEFAULT_LARGE_TOP}):",
                        is_path=False,
                        validate=_validate_optional_int("Top count", 0, 10_000),
                    ),
                ),
                initial=("10MiB", str(DEFAULT_LARGE_TOP)),
            )
            if o_code is not None:
                return None, o_code
            if ov is None:
                continue
            min_size = ov[0].strip() or "10MiB"
            top = int(ov[1].strip()) if ov[1].strip() else DEFAULT_LARGE_TOP

        data = _base_request(
            target,
            recursive=recursive,
            include_hidden=include_hidden,
            no_gitignore=not use_gitignore,
            limit=top,
        )
        data.update({"min_size": min_size, "top": top})
        nav, r_code = _exec_direct(host, "large", data, "Scan another directory")
        if r_code is not None:
            return None, r_code
        if nav in {"toolkit", "root"}:
            return nav, None


def run_files_size_workflow(host: WorkflowHost) -> WorkflowReturn:
    """Guided workflow for ``files.size`` (read-only)."""
    header = "USTAAD / FILES SIZE ANALYSIS"
    groups = ("directory", "extension", "category", "bucket")
    while True:
        vals, e_code = host.prompt_fields(
            header,
            "TARGET DIRECTORY",
            (FieldPrompt("Target directory:", validate=_validate_target_path(host)),),
            initial=(".",),
        )
        if e_code is not None:
            return None, e_code
        if vals is None:
            return "toolkit", None
        target = clean_interactive_path(vals[0]) or "."

        grp_idx = 0
        recursive = False
        include_hidden = False

        def _toggle(idx: int) -> None:
            nonlocal grp_idx, recursive, include_hidden
            if idx < 4:
                grp_idx = idx
            elif idx == 4:
                recursive = not recursive
            else:
                include_hidden = not include_hidden

        def _rows() -> list[tuple[int | None, str, str | None]]:
            return [
                (None, "", "GROUP BY"),
                (0, f"({'*' if grp_idx == 0 else ' '}) Directory", None),
                (1, f"({'*' if grp_idx == 1 else ' '}) Extension", None),
                (2, f"({'*' if grp_idx == 2 else ' '}) Category", None),
                (3, f"({'*' if grp_idx == 3 else ' '}) Size bucket", None),
                (None, "", ""),
                (4, f"[{'x' if recursive else ' '}] Recursive", None),
                (5, f"[{'x' if include_hidden else ' '}] Include hidden", None),
                (None, "", ""),
                (6, "Analyze size", None),
                (7, "Back", None),
            ]

        act, o_code = run_options_loop(
            host, header, "SIZE OPTIONS", _rows, 8, 6, _toggle
        )
        if o_code is not None:
            return None, o_code
        if act == "back":
            continue

        data = _base_request(
            target,
            recursive=recursive,
            include_hidden=include_hidden,
            limit=DEFAULT_SIZE_TOP,
        )
        data.update({"by": groups[grp_idx], "top": DEFAULT_SIZE_TOP})
        nav, r_code = _exec_direct(host, "size", data, "Analyze another directory")
        if r_code is not None:
            return None, r_code
        if nav in {"toolkit", "root"}:
            return nav, None


def run_files_inspect_workflow(host: WorkflowHost) -> WorkflowReturn:
    """Guided workflow for ``files.inspect`` (read-only)."""
    header = "USTAAD / INSPECT FILE OR DIRECTORY"
    algs = SUPPORTED_HASH_ALGORITHMS
    while True:
        vals, e_code = host.prompt_fields(
            header,
            "ENTRY TO INSPECT",
            (
                FieldPrompt(
                    "File or directory path:", validate=_validate_target_path(host)
                ),
            ),
        )
        if e_code is not None:
            return None, e_code
        if vals is None:
            return "toolkit", None
        target = clean_interactive_path(vals[0])

        hex_preview = False
        checksum = False
        alg_idx = 0

        def _toggle(idx: int) -> None:
            nonlocal hex_preview, checksum, alg_idx
            if idx == 0:
                hex_preview = not hex_preview
            elif idx == 1:
                checksum = not checksum
            else:
                alg_idx = idx - 2

        def _rows() -> list[tuple[int | None, str, str | None]]:
            rows: list[tuple[int | None, str, str | None]] = [
                (
                    0,
                    f"[{'x' if hex_preview else ' '}] Include bounded hex preview",
                    None,
                ),
                (1, f"[{'x' if checksum else ' '}] Compute file checksum", None),
                (None, "", ""),
                (None, "", "CHECKSUM ALGORITHM"),
            ]
            for i, alg in enumerate(algs):
                rows.append((2 + i, f"({'*' if alg_idx == i else ' '}) {alg}", None))
            rows.extend(
                [
                    (None, "", ""),
                    (2 + len(algs), "Inspect", None),
                    (3 + len(algs), "Back", None),
                ]
            )
            return rows

        act, o_code = run_options_loop(
            host,
            header,
            "INSPECTION OPTIONS",
            _rows,
            4 + len(algs),
            2 + len(algs),
            _toggle,
        )
        if o_code is not None:
            return None, o_code
        if act == "back":
            continue

        data = _base_request(target)
        data.update(
            {
                "hex": True if hex_preview else None,
                "checksum": checksum,
                "algorithm": algs[alg_idx] if checksum else None,
            }
        )
        nav, r_code = _exec_direct(host, "inspect", data, "Inspect another entry")
        if r_code is not None:
            return None, r_code
        if nav in {"toolkit", "root"}:
            return nav, None


def run_files_diff_workflow(host: WorkflowHost) -> WorkflowReturn:
    """Guided workflow for ``files.diff`` (read-only)."""
    header = "USTAAD / FILES DIFF"
    modes = ("metadata", "content", "checksum")
    while True:
        vals, e_code = host.prompt_fields(
            header,
            "PATHS TO COMPARE",
            (
                FieldPrompt(
                    "Left file or directory:",
                    validate=_validate_target_path(host, label="Left path"),
                ),
                FieldPrompt(
                    "Right file or directory:",
                    validate=_validate_target_path(host, label="Right path"),
                ),
            ),
        )
        if e_code is not None:
            return None, e_code
        if vals is None:
            return "toolkit", None
        left = clean_interactive_path(vals[0])
        right = clean_interactive_path(vals[1])

        mode_idx = 0
        recursive = False
        include_hidden = False

        def _toggle(idx: int) -> None:
            nonlocal mode_idx, recursive, include_hidden
            if idx < 3:
                mode_idx = idx
            elif idx == 3:
                recursive = not recursive
            else:
                include_hidden = not include_hidden

        def _rows() -> list[tuple[int | None, str, str | None]]:
            return [
                (None, "", "COMPARISON MODE"),
                (0, f"({'*' if mode_idx == 0 else ' '}) Metadata (size/mtime)", None),
                (1, f"({'*' if mode_idx == 1 else ' '}) Streaming byte content", None),
                (2, f"({'*' if mode_idx == 2 else ' '}) Checksum", None),
                (None, "", ""),
                (3, f"[{'x' if recursive else ' '}] Recursive directories", None),
                (4, f"[{'x' if include_hidden else ' '}] Include hidden", None),
                (None, "", ""),
                (5, "Compare", None),
                (6, "Back", None),
            ]

        act, o_code = run_options_loop(
            host, header, "DIFF OPTIONS", _rows, 7, 5, _toggle
        )
        if o_code is not None:
            return None, o_code
        if act == "back":
            continue

        data = _base_request(left, recursive=recursive, include_hidden=include_hidden)
        data.update({"left": left, "right": right, "by": modes[mode_idx]})
        nav, r_code = _exec_direct(host, "diff", data, "Compare more paths")
        if r_code is not None:
            return None, r_code
        if nav in {"toolkit", "root"}:
            return nav, None


def run_files_report_workflow(host: WorkflowHost) -> WorkflowReturn:
    """Guided workflow for ``files.report`` (read-only or explicit JSON export)."""
    header = "USTAAD / FILESYSTEM REPORT"
    while True:
        vals, e_code = host.prompt_fields(
            header,
            "TARGET DIRECTORY",
            (FieldPrompt("Target directory:", validate=_validate_target_path(host)),),
            initial=(".",),
        )
        if e_code is not None:
            return None, e_code
        if vals is None:
            return "toolkit", None
        target = clean_interactive_path(vals[0]) or "."

        recursive = False
        include_hidden = False
        export_json = False

        def _toggle(idx: int) -> None:
            nonlocal recursive, include_hidden, export_json
            if idx == 0:
                recursive = not recursive
            elif idx == 1:
                include_hidden = not include_hidden
            else:
                export_json = not export_json

        def _rows() -> list[tuple[int | None, str, str | None]]:
            return [
                (0, f"[{'x' if recursive else ' '}] Recursive subdirectories", None),
                (1, f"[{'x' if include_hidden else ' '}] Include hidden entries", None),
                (
                    2,
                    f"[{'x' if export_json else ' '}] Export JSON report to new file",
                    None,
                ),
                (None, "", ""),
                (3, "Continue", None),
                (4, "Back", None),
            ]

        act, o_code = run_options_loop(
            host, header, "REPORT OPTIONS", _rows, 5, 3, _toggle
        )
        if o_code is not None:
            return None, o_code
        if act == "back":
            continue

        data = _base_request(
            target,
            recursive=recursive,
            include_hidden=include_hidden,
            limit=DEFAULT_REPORT_TOP,
        )
        data["top"] = DEFAULT_REPORT_TOP
        if not export_json:
            nav, r_code = _exec_direct(host, "report", data, "Run another report")
            if r_code is not None:
                return None, r_code
            if nav in {"toolkit", "root"}:
                return nav, None
            continue

        ov, ov_code = host.prompt_fields(
            header,
            "REPORT EXPORT DESTINATION (NEW FILE)",
            (
                FieldPrompt(
                    "Output JSON path:",
                    validate=lambda v, _p: _validate_export_json(host, "files.report")(
                        v, [target]
                    ),
                ),
            ),
        )
        if ov_code is not None:
            return None, ov_code
        if ov is None:
            continue
        out_path = clean_interactive_path(ov[0])
        data["output"] = out_path
        nav, rev_code = run_write_review(
            host,
            header=header,
            execute_label="Generate & write JSON report",
            review_entries=(
                ("Target", target),
                ("Output", out_path),
                ("Recursive", "Yes" if recursive else "No"),
                ("Include hidden", "Yes" if include_hidden else "No"),
            ),
            dry_run=False,
            command_id="files.report",
            execution=build_files_execution("report", data, cwd=host.cwd),
            repeat_label="Generate another report",
        )
        if rev_code is not None:
            return None, rev_code
        if nav in {"toolkit", "root"}:
            return nav, None


def run_files_duplicates_workflow(host: WorkflowHost) -> WorkflowReturn:
    """Guided workflow for ``files.duplicates`` (read-only)."""
    header = "USTAAD / DUPLICATE FILE DETECTION"
    while True:
        vals, e_code = host.prompt_fields(
            header,
            "TARGET DIRECTORY",
            (FieldPrompt("Target directory:", validate=_validate_target_path(host)),),
            initial=(".",),
        )
        if e_code is not None:
            return None, e_code
        if vals is None:
            return "toolkit", None
        target = clean_interactive_path(vals[0]) or "."

        flags, f_code = _prompt_scan_flags(host, header, "DUPLICATES SCAN OPTIONS")
        if f_code is not None:
            return None, f_code
        if flags is None:
            continue
        recursive, include_hidden, use_gitignore, extra = flags

        min_size = "0"
        exts: tuple[str, ...] = ()
        if extra:
            fv, fv_code = host.prompt_fields(
                header,
                "OPTIONAL DUPLICATE FILTERS",
                (
                    FieldPrompt(
                        "Minimum size (default 0):",
                        is_path=False,
                        validate=_validate_optional_size,
                    ),
                    FieldPrompt("Extensions (comma-separated):", is_path=False),
                ),
                initial=("0", ""),
            )
            if fv_code is not None:
                return None, fv_code
            if fv is None:
                continue
            min_size = fv[0].strip() or "0"
            exts = _split_csv(fv[1])

        data = _base_request(
            target,
            recursive=recursive,
            include_hidden=include_hidden,
            no_gitignore=not use_gitignore,
            limit=DEFAULT_DUPLICATES_TOP,
        )
        data.update({"min_size": min_size, "ext": exts, "top": DEFAULT_DUPLICATES_TOP})
        nav, r_code = _exec_direct(host, "duplicates", data, "Scan another directory")
        if r_code is not None:
            return None, r_code
        if nav in {"toolkit", "root"}:
            return nav, None


def run_files_checksum_workflow(host: WorkflowHost) -> WorkflowReturn:
    """Guided workflow for ``files.checksum`` (read-only)."""
    header = "USTAAD / FILE CHECKSUM"
    algs = SUPPORTED_HASH_ALGORITHMS
    while True:
        vals, e_code = host.prompt_fields(
            header,
            "INPUT FILE(S)",
            (
                FieldPrompt(
                    "File path(s), comma-separated:",
                    validate=_validate_nonempty("Input file path"),
                ),
                FieldPrompt(
                    "Expected digest to verify (single file, optional):",
                    is_path=False,
                ),
            ),
        )
        if e_code is not None:
            return None, e_code
        if vals is None:
            return "toolkit", None
        targets = tuple(clean_interactive_path(part) for part in _split_csv(vals[0]))
        verify = vals[1].strip() or None

        alg_idx = 0

        def _toggle(idx: int) -> None:
            nonlocal alg_idx
            alg_idx = idx

        def _rows() -> list[tuple[int | None, str, str | None]]:
            rows: list[tuple[int | None, str, str | None]] = [
                (None, "", "HASH ALGORITHM"),
            ]
            for i, alg in enumerate(algs):
                rows.append((i, f"({'*' if alg_idx == i else ' '}) {alg}", None))
            rows.extend(
                [
                    (None, "", ""),
                    (len(algs), "Calculate checksum(s)", None),
                    (len(algs) + 1, "Back", None),
                ]
            )
            return rows

        act, o_code = run_options_loop(
            host,
            header,
            "CHECKSUM ALGORITHM",
            _rows,
            len(algs) + 2,
            len(algs),
            _toggle,
        )
        if o_code is not None:
            return None, o_code
        if act == "back":
            continue

        data: dict[str, object] = {
            "targets": targets,
            "algorithm": algs[alg_idx],
            "verify": verify,
        }
        nav, r_code = _exec_direct(host, "checksum", data, "Hash another file")
        if r_code is not None:
            return None, r_code
        if nav in {"toolkit", "root"}:
            return nav, None


def run_files_manifest_workflow(host: WorkflowHost) -> WorkflowReturn:
    """Guided workflow for ``files.manifest`` (verify read-only, create authorized)."""
    header = "USTAAD / INTEGRITY MANIFEST"
    algs = ("sha256", "sha512", "blake2b")
    while True:
        choice, m_exit = host.run_menu(
            header,
            "MANIFEST OPERATION",
            (
                "Create integrity manifest",
                "Verify tree against manifest",
                "Back",
            ),
        )
        if m_exit is not None:
            return None, m_exit
        if choice is None or choice == 2:
            return "toolkit", None

        if choice == 1:
            vals, v_code = host.prompt_fields(
                header,
                "VERIFY MANIFEST",
                (
                    FieldPrompt(
                        "Target directory:", validate=_validate_target_path(host)
                    ),
                    FieldPrompt(
                        "Manifest JSON file:",
                        validate=_validate_target_path(host, label="Manifest file"),
                    ),
                ),
                initial=(".", ""),
            )
            if v_code is not None:
                return None, v_code
            if vals is None:
                continue
            target = clean_interactive_path(vals[0]) or "."
            man_path = clean_interactive_path(vals[1])
            data = _base_request(target, recursive=True)
            data.update({"create": False, "verify": man_path, "output": None})
            nav, r_code = _exec_direct(
                host, "manifest", data, "Run another manifest task"
            )
            if r_code is not None:
                return None, r_code
            if nav in {"toolkit", "root"}:
                return nav, None
            continue

        vals, c_code = host.prompt_fields(
            header,
            "CREATE INTEGRITY MANIFEST",
            (
                FieldPrompt("Target directory:", validate=_validate_target_path(host)),
                FieldPrompt(
                    "Output manifest JSON path (new file):",
                    validate=_validate_export_json(host, "files.manifest"),
                ),
            ),
            initial=(".", ""),
        )
        if c_code is not None:
            return None, c_code
        if vals is None:
            continue
        target = clean_interactive_path(vals[0]) or "."
        out_path = clean_interactive_path(vals[1])

        alg_idx = 0
        recursive = True
        include_hidden = False

        def _toggle(idx: int) -> None:
            nonlocal alg_idx, recursive, include_hidden
            if idx < len(algs):
                alg_idx = idx
            elif idx == len(algs):
                recursive = not recursive
            else:
                include_hidden = not include_hidden

        def _rows() -> list[tuple[int | None, str, str | None]]:
            rows: list[tuple[int | None, str, str | None]] = [
                (None, "", "DIGEST ALGORITHM"),
            ]
            for i, alg in enumerate(algs):
                rows.append((i, f"({'*' if alg_idx == i else ' '}) {alg}", None))
            rows.extend(
                [
                    (None, "", ""),
                    (len(algs), f"[{'x' if recursive else ' '}] Recursive", None),
                    (
                        len(algs) + 1,
                        f"[{'x' if include_hidden else ' '}] Include hidden",
                        None,
                    ),
                    (None, "", ""),
                    (len(algs) + 2, "Review & confirm", None),
                    (len(algs) + 3, "Back", None),
                ]
            )
            return rows

        act, o_code = run_options_loop(
            host,
            header,
            "MANIFEST CREATION OPTIONS",
            _rows,
            len(algs) + 4,
            len(algs) + 2,
            _toggle,
        )
        if o_code is not None:
            return None, o_code
        if act == "back":
            continue

        data = _base_request(target, recursive=recursive, include_hidden=include_hidden)
        data.update(
            {
                "create": True,
                "verify": None,
                "output": out_path,
                "algorithm": algs[alg_idx],
            }
        )
        nav, rev_code = run_write_review(
            host,
            header=header,
            execute_label="Create manifest file",
            review_entries=(
                ("Target", target),
                ("Output", out_path),
                ("Algorithm", algs[alg_idx]),
                ("Recursive", "Yes" if recursive else "No"),
                ("Include hidden", "Yes" if include_hidden else "No"),
            ),
            dry_run=False,
            command_id="files.manifest",
            execution=build_files_execution("manifest", data, cwd=host.cwd),
            repeat_label="Run another manifest task",
        )
        if rev_code is not None:
            return None, rev_code
        if nav in {"toolkit", "root"}:
            return nav, None


def run_files_validate_workflow(host: WorkflowHost) -> WorkflowReturn:
    """Guided workflow for ``files.validate`` (read-only)."""
    header = "USTAAD / FILESYSTEM VALIDATION"
    profiles = VALIDATION_PROFILES
    while True:
        vals, e_code = host.prompt_fields(
            header,
            "TARGET DIRECTORY",
            (FieldPrompt("Target directory:", validate=_validate_target_path(host)),),
            initial=(".",),
        )
        if e_code is not None:
            return None, e_code
        if vals is None:
            return "toolkit", None
        target = clean_interactive_path(vals[0]) or "."

        prof_idx = 0
        recursive = False
        strict = False

        def _toggle(idx: int) -> None:
            nonlocal prof_idx, recursive, strict
            if idx < len(profiles):
                prof_idx = idx
            elif idx == len(profiles):
                recursive = not recursive
            else:
                strict = not strict

        def _rows() -> list[tuple[int | None, str, str | None]]:
            rows: list[tuple[int | None, str, str | None]] = [
                (None, "", "COMPATIBILITY PROFILE"),
            ]
            for i, prof in enumerate(profiles):
                rows.append((i, f"({'*' if prof_idx == i else ' '}) {prof}", None))
            rows.extend(
                [
                    (None, "", ""),
                    (len(profiles), f"[{'x' if recursive else ' '}] Recursive", None),
                    (
                        len(profiles) + 1,
                        f"[{'x' if strict else ' '}] Strict mode",
                        None,
                    ),
                    (None, "", ""),
                    (len(profiles) + 2, "Validate", None),
                    (len(profiles) + 3, "Back", None),
                ]
            )
            return rows

        act, o_code = run_options_loop(
            host,
            header,
            "VALIDATION OPTIONS",
            _rows,
            len(profiles) + 4,
            len(profiles) + 2,
            _toggle,
        )
        if o_code is not None:
            return None, o_code
        if act == "back":
            continue

        data = _base_request(
            target,
            recursive=recursive,
            include_hidden=True,
            limit=DEFAULT_VALIDATE_LIMIT,
        )
        data.update({"profile": profiles[prof_idx], "strict": strict})
        nav, r_code = _exec_direct(host, "validate", data, "Validate another directory")
        if r_code is not None:
            return None, r_code
        if nav in {"toolkit", "root"}:
            return nav, None


def run_files_organize_workflow(host: WorkflowHost) -> WorkflowReturn:
    """Guided workflow for ``files.organize`` (preview first -> explicit confirm)."""
    header = "USTAAD / ORGANIZE FILES"
    while True:
        vals, e_code = host.prompt_fields(
            header,
            "SOURCE & DESTINATION",
            (
                FieldPrompt(
                    "Source directory:",
                    validate=_validate_target_path(host, label="Source directory"),
                ),
                FieldPrompt(
                    "Destination directory (blank = inside source):",
                    validate=_validate_target_path(
                        host, label="Destination directory", allow_empty=True
                    ),
                ),
            ),
            initial=(".", ""),
        )
        if e_code is not None:
            return None, e_code
        if vals is None:
            return "toolkit", None
        target = clean_interactive_path(vals[0]) or "."
        dest = clean_interactive_path(vals[1]) or None

        rule_idx = 0
        conflict_idx = 0
        recursive = False
        include_hidden = False

        def _toggle(idx: int) -> None:
            nonlocal rule_idx, conflict_idx, recursive, include_hidden
            if idx < len(ORGANIZE_RULES):
                rule_idx = idx
            elif idx < len(ORGANIZE_RULES) + len(ORGANIZE_CONFLICTS):
                conflict_idx = idx - len(ORGANIZE_RULES)
            elif idx == len(ORGANIZE_RULES) + len(ORGANIZE_CONFLICTS):
                recursive = not recursive
            else:
                include_hidden = not include_hidden

        total_toggles = len(ORGANIZE_RULES) + len(ORGANIZE_CONFLICTS) + 2

        def _rows() -> list[tuple[int | None, str, str | None]]:
            rows: list[tuple[int | None, str, str | None]] = [
                (None, "", "ORGANIZATION RULE"),
            ]
            for i, r in enumerate(ORGANIZE_RULES):
                rows.append((i, f"({'*' if rule_idx == i else ' '}) {r}", None))
            rows.extend([(None, "", ""), (None, "", "ON COLLISION")])
            base = len(ORGANIZE_RULES)
            for i, c in enumerate(ORGANIZE_CONFLICTS):
                rows.append(
                    (base + i, f"({'*' if conflict_idx == i else ' '}) {c}", None)
                )
            rows.extend(
                [
                    (None, "", ""),
                    (
                        total_toggles - 2,
                        f"[{'x' if recursive else ' '}] Recursive subdirectories",
                        None,
                    ),
                    (
                        total_toggles - 1,
                        f"[{'x' if include_hidden else ' '}] Include hidden files",
                        None,
                    ),
                    (None, "", ""),
                    (total_toggles, "Preview plan", None),
                    (total_toggles + 1, "Back", None),
                ]
            )
            return rows

        act, o_code = run_options_loop(
            host,
            header,
            "ORGANIZATION OPTIONS",
            _rows,
            total_toggles + 2,
            total_toggles,
            _toggle,
        )
        if o_code is not None:
            return None, o_code
        if act == "back":
            continue

        chosen_rule = ORGANIZE_RULES[rule_idx]
        custom_maps: tuple[str, ...] = ()
        if chosen_rule == "custom":
            mv, m_code = host.prompt_fields(
                header,
                "CUSTOM EXTENSION MAPPINGS",
                (
                    FieldPrompt(
                        "Mappings (e.g. py=scripts,txt=notes):",
                        is_path=False,
                        validate=_validate_nonempty("Mappings"),
                    ),
                ),
            )
            if m_code is not None:
                return None, m_code
            if mv is None:
                continue
            custom_maps = _split_csv(mv[0])

        preview_data = _base_request(
            target, recursive=recursive, include_hidden=include_hidden
        )
        preview_data.update(
            {
                "by": chosen_rule,
                "dest": dest,
                "maps": custom_maps,
                "date_format": "day",
                "on_conflict": ORGANIZE_CONFLICTS[conflict_idx],
                "execute": False,
                "dry_run": True,
            }
        )
        execute_data = dict(preview_data)
        execute_data.update({"execute": True, "dry_run": False})

        nav, p_exit = _preview_confirm_and_execute(
            host,
            sub_name="organize",
            header=header,
            confirm_label="Execute planned organization",
            preview_data=preview_data,
            execute_data=execute_data,
            repeat_label="Organize another directory",
        )
        if p_exit is not None:
            return None, p_exit
        if nav in {"toolkit", "root"}:
            return cast(LiteralReturn, nav), None


LiteralReturn = WorkflowReturn


def run_files_rename_workflow(host: WorkflowHost) -> WorkflowReturn:
    """Guided workflow for ``files.rename`` (preview first -> explicit confirm)."""
    header = "USTAAD / BATCH RENAME FILES"
    while True:
        vals, e_code = host.prompt_fields(
            header,
            "TARGET DIRECTORY",
            (FieldPrompt("Target directory:", validate=_validate_target_path(host)),),
            initial=(".",),
        )
        if e_code is not None:
            return None, e_code
        if vals is None:
            return "toolkit", None
        target = clean_interactive_path(vals[0]) or "."

        lowercase = False
        uppercase = False
        remove_spaces = False
        number = False
        recursive = False
        add_text_rules = False

        def _toggle(idx: int) -> None:
            nonlocal lowercase, uppercase, remove_spaces, number, recursive
            nonlocal add_text_rules
            if idx == 0:
                lowercase = not lowercase
                if lowercase:
                    uppercase = False
            elif idx == 1:
                uppercase = not uppercase
                if uppercase:
                    lowercase = False
            elif idx == 2:
                remove_spaces = not remove_spaces
            elif idx == 3:
                number = not number
            elif idx == 4:
                recursive = not recursive
            else:
                add_text_rules = not add_text_rules

        def _rows() -> list[tuple[int | None, str, str | None]]:
            return [
                (0, f"[{'x' if lowercase else ' '}] Lowercase filenames", None),
                (1, f"[{'x' if uppercase else ' '}] Uppercase filenames", None),
                (2, f"[{'x' if remove_spaces else ' '}] Remove spaces", None),
                (3, f"[{'x' if number else ' '}] Sequential numbering", None),
                (4, f"[{'x' if recursive else ' '}] Recursive subdirectories", None),
                (
                    5,
                    f"[{'x' if add_text_rules else ' '}] Prefix / suffix / replace / extension",
                    None,
                ),
                (None, "", ""),
                (6, "Continue to preview", None),
                (7, "Back", None),
            ]

        act, o_code = run_options_loop(
            host,
            header,
            "RENAME TRANSFORMATIONS",
            _rows,
            8,
            6,
            _toggle,
            validate_action=lambda: (
                None
                if (lowercase or uppercase or remove_spaces or number or add_text_rules)
                else "Select at least one rename transformation."
            ),
        )
        if o_code is not None:
            return None, o_code
        if act == "back":
            continue

        prefix: str | None = None
        suffix: str | None = None
        find_text: str | None = None
        replace_text: str | None = None
        new_ext: str | None = None
        if add_text_rules:
            tv, tv_code = host.prompt_fields(
                header,
                "TEXT & EXTENSION RULES (BLANK TO SKIP)",
                (
                    FieldPrompt("Add prefix:", is_path=False),
                    FieldPrompt("Add suffix (before extension):", is_path=False),
                    FieldPrompt("Literal text to find in stem:", is_path=False),
                    FieldPrompt("Replacement text:", is_path=False),
                    FieldPrompt("New extension (e.g. md):", is_path=False),
                ),
            )
            if tv_code is not None:
                return None, tv_code
            if tv is None:
                continue
            prefix = tv[0] if tv[0] != "" else None
            suffix = tv[1] if tv[1] != "" else None
            find_text = tv[2] if tv[2] != "" else None
            replace_text = tv[3] if find_text is not None else None
            new_ext = tv[4].strip() or None

        preview_data = _base_request(target, recursive=recursive)
        preview_data.update(
            {
                "prefix": prefix,
                "suffix": suffix,
                "find": find_text,
                "replace": replace_text,
                "lowercase": lowercase,
                "uppercase": uppercase,
                "remove_spaces": remove_spaces,
                "replace_spaces": None,
                "number": number,
                "start": 1,
                "pad": 3,
                "new_ext": new_ext,
                "execute": False,
                "dry_run": True,
            }
        )
        execute_data = dict(preview_data)
        execute_data.update({"execute": True, "dry_run": False})

        nav, p_exit = _preview_confirm_and_execute(
            host,
            sub_name="rename",
            header=header,
            confirm_label="Execute planned renames",
            preview_data=preview_data,
            execute_data=execute_data,
            repeat_label="Rename another directory",
        )
        if p_exit is not None:
            return None, p_exit
        if nav in {"toolkit", "root"}:
            return nav, None


def run_files_undo_workflow(host: WorkflowHost) -> WorkflowReturn:
    """Guided workflow for ``files.undo`` (list / preview -> explicit confirm)."""
    header = "USTAAD / UNDO FILE OPERATIONS"
    while True:
        choice, m_exit = host.run_menu(
            header,
            "TRANSACTION RECOVERY",
            (
                "List recorded transactions",
                "Undo last eligible transaction",
                "Undo specific transaction by ID",
                "Back",
            ),
        )
        if m_exit is not None:
            return None, m_exit
        if choice is None or choice == 3:
            return "toolkit", None

        if choice == 0:
            nav, l_exit = _exec_direct(
                host,
                "undo",
                {
                    "list": True,
                    "id": None,
                    "last": False,
                    "target": None,
                    "execute": False,
                    "dry_run": False,
                },
                "List transactions again",
            )
            if l_exit is not None:
                return None, l_exit
            if nav in {"toolkit", "root"}:
                return nav, None
            continue

        tx_id: str | None = None
        scope_target: str | None = None
        use_last = choice == 1
        if choice == 2:
            vals, id_code = host.prompt_fields(
                header,
                "SELECT TRANSACTION TO UNDO",
                (
                    FieldPrompt(
                        "Transaction ID:",
                        is_path=False,
                        validate=_validate_nonempty("Transaction ID"),
                    ),
                    FieldPrompt(
                        "Restrict scope to directory (optional):",
                        validate=_validate_target_path(
                            host, label="Scope directory", allow_empty=True
                        ),
                    ),
                ),
            )
            if id_code is not None:
                return None, id_code
            if vals is None:
                continue
            tx_id = vals[0].strip()
            scope_target = clean_interactive_path(vals[1]) or None

        preview_data: dict[str, object] = {
            "list": False,
            "id": tx_id,
            "last": use_last,
            "target": scope_target,
            "execute": False,
            "dry_run": True,
        }
        execute_data = dict(preview_data)
        execute_data.update({"execute": True, "dry_run": False})

        nav, u_exit = _preview_confirm_and_execute(
            host,
            sub_name="undo",
            header=header,
            confirm_label="Execute undo reversal",
            preview_data=preview_data,
            execute_data=execute_data,
            repeat_label="Manage another transaction",
        )
        if u_exit is not None:
            return None, u_exit
        if nav in {"toolkit", "root"}:
            return nav, None


FILES_WORKFLOW_DISPATCH: dict[str, Callable[[WorkflowHost], WorkflowReturn]] = {
    "files.find": run_files_find_workflow,
    "files.large": run_files_large_workflow,
    "files.size": run_files_size_workflow,
    "files.inspect": run_files_inspect_workflow,
    "files.diff": run_files_diff_workflow,
    "files.report": run_files_report_workflow,
    "files.duplicates": run_files_duplicates_workflow,
    "files.checksum": run_files_checksum_workflow,
    "files.manifest": run_files_manifest_workflow,
    "files.validate": run_files_validate_workflow,
    "files.organize": run_files_organize_workflow,
    "files.rename": run_files_rename_workflow,
    "files.undo": run_files_undo_workflow,
}
