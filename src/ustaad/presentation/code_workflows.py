"""Guided interactive workflows for Code Toolkit utilities."""

from __future__ import annotations

from collections.abc import Callable

from ustaad.commands import (
    build_code_languages_execution,
    build_code_largest_execution,
    build_code_stats_execution,
    build_code_todos_execution,
    build_code_tree_execution,
)
from ustaad.exit_codes import ExitCode
from ustaad.presentation.text_workflows import (
    FieldPrompt,
    WorkflowHost,
    WorkflowReturn,
    execute_and_show,
    run_options_loop,
)
from ustaad.utilities.code import (
    DEFAULT_TODO_LIMIT,
    DEFAULT_TOP_FILES,
    DEFAULT_TREE_DEPTH,
    MAX_TODO_LIMIT,
    MAX_TOP_FILES,
    MAX_TREE_DEPTH,
    CodeScanFilters,
    CodeTreeOptions,
    CodeUsageError,
    normalize_todo_tags,
    preflight_code_target,
    resolve_language_filters,
)
from ustaad.utilities.text import clean_interactive_path


def _split_csv(value: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in value.split(",") if part.strip())


def _validate_target(
    host: WorkflowHost, *, require_directory: bool = False
) -> Callable[[str, list[str]], str | None]:
    def _check(value: str, _prior: list[str]) -> str | None:
        _, err = preflight_code_target(
            clean_interactive_path(value),
            host.cwd,
            require_directory=require_directory,
        )
        return err

    return _check


def _validate_languages_csv(value: str, _prior: list[str]) -> str | None:
    items = _split_csv(value)
    if not items:
        return None
    try:
        resolve_language_filters(items)
    except CodeUsageError as exc:
        return str(exc)
    return None


def _validate_tags_csv(value: str, _prior: list[str]) -> str | None:
    items = _split_csv(value)
    if not items:
        return None
    try:
        normalize_todo_tags(items)
    except CodeUsageError as exc:
        return str(exc)
    return None


def _validate_int_range(
    label: str, min_val: int, max_val: int | None
) -> Callable[[str, list[str]], str | None]:
    def _check(value: str, _prior: list[str]) -> str | None:
        stripped = value.strip()
        if not stripped:
            return None
        try:
            num = int(stripped)
        except ValueError:
            return f"{label} must be an integer."
        if num < min_val or (max_val is not None and num > max_val):
            bound = (
                f"between {min_val} and {max_val}"
                if max_val is not None
                else f">= {min_val}"
            )
            return f"{label} must be {bound}."
        return None

    return _check


def _prompt_filters_with_optional_text(
    host: WorkflowHost, header: str
) -> tuple[CodeScanFilters | None, ExitCode | None]:
    use_default_excludes = True
    use_gitignore = True
    include_hidden = False
    add_text_filters = False

    def _toggle(idx: int) -> None:
        nonlocal use_default_excludes, use_gitignore, include_hidden, add_text_filters
        if idx == 0:
            use_default_excludes = not use_default_excludes
        elif idx == 1:
            use_gitignore = not use_gitignore
        elif idx == 2:
            include_hidden = not include_hidden
        else:
            add_text_filters = not add_text_filters

    def _rows() -> list[tuple[int | None, str, str | None]]:
        return [
            (
                0,
                f"[{'x' if use_default_excludes else ' '}] Use default exclusions",
                None,
            ),
            (
                1,
                f"[{'x' if use_gitignore else ' '}] Apply nested .gitignore rules",
                None,
            ),
            (
                2,
                f"[{'x' if include_hidden else ' '}] Include hidden entries",
                None,
            ),
            (
                3,
                f"[{'x' if add_text_filters else ' '}] Filter by language / glob",
                None,
            ),
            (None, "", ""),
            (4, "Continue", None),
            (5, "Back", None),
        ]

    action, exit_code = run_options_loop(
        host, header, "SCAN FILTER OPTIONS", _rows, 6, 4, _toggle
    )
    if action == "exit":
        return None, exit_code
    if action == "back":
        return None, None

    languages: tuple[str, ...] = ()
    include: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()
    if add_text_filters:
        vals, f_exit = host.prompt_fields(
            header,
            "OPTIONAL FILTERS (COMMA-SEPARATED, BLANK FOR ALL)",
            (
                FieldPrompt(
                    "Languages (e.g. python, typescript):",
                    is_path=False,
                    validate=_validate_languages_csv,
                ),
                FieldPrompt("Include globs (e.g. *.py, src/**):", is_path=False),
                FieldPrompt("Exclude globs (e.g. *_test.py):", is_path=False),
            ),
        )
        if f_exit is not None:
            return None, f_exit
        if vals is None:
            return None, None
        languages = _split_csv(vals[0])
        include = _split_csv(vals[1])
        exclude = _split_csv(vals[2])

    return (
        CodeScanFilters(
            languages=languages,
            include=include,
            exclude=exclude,
            use_default_excludes=use_default_excludes,
            use_gitignore=use_gitignore,
            include_hidden=include_hidden,
        ),
        None,
    )


def run_code_stats_workflow(host: WorkflowHost) -> WorkflowReturn:
    """Guided workflow for Code Statistics."""
    header = "USTAAD / CODE STATISTICS"
    while True:
        vals, exit_code = host.prompt_fields(
            header,
            "TARGET DIRECTORY OR FILE",
            (
                FieldPrompt(
                    "Directory or file path:",
                    validate=_validate_target(host, require_directory=False),
                ),
            ),
            initial=(".",),
        )
        if exit_code is not None:
            return None, exit_code
        if vals is None:
            return "toolkit", None
        target = clean_interactive_path(vals[0])

        filters, f_exit = _prompt_filters_with_optional_text(host, header)
        if f_exit is not None:
            return None, f_exit
        if filters is None:
            continue

        request, mode, grants = build_code_stats_execution(
            target, filters=filters, cwd=host.cwd
        )
        nav, r_exit = execute_and_show(
            host,
            "code.stats",
            (request, mode, grants),
            "Analyze another project",
        )
        if r_exit is not None:
            return None, r_exit
        if nav == "toolkit":
            return "toolkit", None
        if nav == "root":
            return "root", None


def run_code_languages_workflow(host: WorkflowHost) -> WorkflowReturn:
    """Guided workflow for Language Distribution."""
    header = "USTAAD / CODE LANGUAGES"
    while True:
        vals, exit_code = host.prompt_fields(
            header,
            "TARGET DIRECTORY OR FILE",
            (
                FieldPrompt(
                    "Directory or file path:",
                    validate=_validate_target(host, require_directory=False),
                ),
            ),
            initial=(".",),
        )
        if exit_code is not None:
            return None, exit_code
        if vals is None:
            return "toolkit", None
        target = clean_interactive_path(vals[0])

        metric_idx, m_exit = host.run_menu(
            header,
            "RANK LANGUAGES BY",
            ("Code / content lines (default)", "File count", "Source bytes"),
        )
        if m_exit is not None:
            return None, m_exit
        if metric_idx is None:
            continue
        by = ("lines", "files", "size")[metric_idx]

        filters, f_exit = _prompt_filters_with_optional_text(host, header)
        if f_exit is not None:
            return None, f_exit
        if filters is None:
            continue

        request, mode, grants = build_code_languages_execution(
            target, by=by, filters=filters, cwd=host.cwd
        )
        nav, r_exit = execute_and_show(
            host,
            "code.languages",
            (request, mode, grants),
            "Inspect languages again",
        )
        if r_exit is not None:
            return None, r_exit
        if nav == "toolkit":
            return "toolkit", None
        if nav == "root":
            return "root", None


def run_code_largest_workflow(host: WorkflowHost) -> WorkflowReturn:
    """Guided workflow for Largest Files."""
    header = "USTAAD / CODE LARGEST"
    while True:
        vals, exit_code = host.prompt_fields(
            header,
            "TARGET & LIMITS",
            (
                FieldPrompt(
                    "Directory or file path:",
                    validate=_validate_target(host, require_directory=False),
                ),
                FieldPrompt(
                    f"Top file count (0-{MAX_TOP_FILES}, default {DEFAULT_TOP_FILES}):",
                    is_path=False,
                    validate=_validate_int_range("Top count", 0, MAX_TOP_FILES),
                ),
                FieldPrompt(
                    "Minimum physical lines (default 0):",
                    is_path=False,
                    validate=_validate_int_range("Minimum lines", 0, None),
                ),
            ),
            initial=(".", str(DEFAULT_TOP_FILES), "0"),
        )
        if exit_code is not None:
            return None, exit_code
        if vals is None:
            return "toolkit", None
        target = clean_interactive_path(vals[0])
        top = int(vals[1].strip()) if vals[1].strip() else DEFAULT_TOP_FILES
        min_lines = int(vals[2].strip()) if vals[2].strip() else 0

        metric_idx, m_exit = host.run_menu(
            header,
            "RANK FILES BY",
            ("Physical lines (default)", "Code / content lines", "File size in bytes"),
        )
        if m_exit is not None:
            return None, m_exit
        if metric_idx is None:
            continue
        by = ("lines", "code", "size")[metric_idx]

        filters, f_exit = _prompt_filters_with_optional_text(host, header)
        if f_exit is not None:
            return None, f_exit
        if filters is None:
            continue

        request, mode, grants = build_code_largest_execution(
            target,
            by=by,
            top=top,
            min_lines=min_lines,
            filters=filters,
            cwd=host.cwd,
        )
        nav, r_exit = execute_and_show(
            host,
            "code.largest",
            (request, mode, grants),
            "Find largest files again",
        )
        if r_exit is not None:
            return None, r_exit
        if nav == "toolkit":
            return "toolkit", None
        if nav == "root":
            return "root", None


def _prompt_tree_options(
    host: WorkflowHost, header: str
) -> tuple[tuple[CodeTreeOptions, CodeScanFilters] | None, ExitCode | None]:
    dirs_only = False
    show_size = False
    show_lines = False
    ascii_tree = False
    code_only = False
    use_default_excludes = True
    use_gitignore = True
    include_hidden = False

    def _toggle(idx: int) -> None:
        nonlocal dirs_only, show_size, show_lines, ascii_tree
        nonlocal code_only, use_default_excludes, use_gitignore, include_hidden
        if idx == 0:
            dirs_only = not dirs_only
        elif idx == 1:
            show_size = not show_size
        elif idx == 2:
            show_lines = not show_lines
        elif idx == 3:
            ascii_tree = not ascii_tree
        elif idx == 4:
            code_only = not code_only
        elif idx == 5:
            use_default_excludes = not use_default_excludes
        elif idx == 6:
            use_gitignore = not use_gitignore
        else:
            include_hidden = not include_hidden

    def _rows() -> list[tuple[int | None, str, str | None]]:
        return [
            (0, f"[{'x' if dirs_only else ' '}] Directories only", None),
            (1, f"[{'x' if show_size else ' '}] Show file sizes", None),
            (2, f"[{'x' if show_lines else ' '}] Show physical line counts", None),
            (3, f"[{'x' if ascii_tree else ' '}] Use ASCII branches", None),
            (
                4,
                f"[{'x' if code_only else ' '}] Recognized source files only",
                None,
            ),
            (
                5,
                f"[{'x' if use_default_excludes else ' '}] Use default exclusions",
                None,
            ),
            (
                6,
                f"[{'x' if use_gitignore else ' '}] Apply nested .gitignore rules",
                None,
            ),
            (7, f"[{'x' if include_hidden else ' '}] Include hidden entries", None),
            (None, "", ""),
            (8, "Continue", None),
            (9, "Back", None),
        ]

    action, opt_exit = run_options_loop(
        host, header, "TREE OPTIONS", _rows, 10, 8, _toggle
    )
    if action == "exit":
        return None, opt_exit
    if action == "back":
        return None, None
    return (
        (
            CodeTreeOptions(
                depth=DEFAULT_TREE_DEPTH,
                dirs_only=dirs_only,
                show_size=show_size,
                show_lines=show_lines,
                ascii_tree=ascii_tree,
                code_only=code_only,
            ),
            CodeScanFilters(
                use_default_excludes=use_default_excludes,
                use_gitignore=use_gitignore,
                include_hidden=include_hidden,
            ),
        ),
        None,
    )


def run_code_tree_workflow(host: WorkflowHost) -> WorkflowReturn:
    """Guided workflow for Directory Tree."""
    header = "USTAAD / CODE TREE"
    while True:
        vals, exit_code = host.prompt_fields(
            header,
            "TARGET DIRECTORY & DEPTH",
            (
                FieldPrompt(
                    "Directory path:",
                    validate=_validate_target(host, require_directory=True),
                ),
                FieldPrompt(
                    f"Max depth (0-{MAX_TREE_DEPTH}, default {DEFAULT_TREE_DEPTH}):",
                    is_path=False,
                    validate=_validate_int_range("Max depth", 0, MAX_TREE_DEPTH),
                ),
            ),
            initial=(".", str(DEFAULT_TREE_DEPTH)),
        )
        if exit_code is not None:
            return None, exit_code
        if vals is None:
            return "toolkit", None
        target = clean_interactive_path(vals[0])
        depth = int(vals[1].strip()) if vals[1].strip() else DEFAULT_TREE_DEPTH

        picked, opt_exit = _prompt_tree_options(host, header)
        if opt_exit is not None:
            return None, opt_exit
        if picked is None:
            continue
        base_opts, filters = picked
        tree_opts = CodeTreeOptions(
            depth=depth,
            dirs_only=base_opts.dirs_only,
            show_size=base_opts.show_size,
            show_lines=base_opts.show_lines,
            ascii_tree=base_opts.ascii_tree,
            code_only=base_opts.code_only,
        )
        request, mode, grants = build_code_tree_execution(
            target, options=tree_opts, filters=filters, cwd=host.cwd
        )
        nav, r_exit = execute_and_show(
            host,
            "code.tree",
            (request, mode, grants),
            "Inspect another directory tree",
        )
        if r_exit is not None:
            return None, r_exit
        if nav == "toolkit":
            return "toolkit", None
        if nav == "root":
            return "root", None


def run_code_todos_workflow(host: WorkflowHost) -> WorkflowReturn:
    """Guided workflow for Find TODOs."""
    header = "USTAAD / CODE TODOS"
    while True:
        vals, exit_code = host.prompt_fields(
            header,
            "TARGET, TAGS & LIMIT",
            (
                FieldPrompt(
                    "Directory or file path:",
                    validate=_validate_target(host, require_directory=False),
                ),
                FieldPrompt(
                    "Tags (comma-separated, blank for default tags):",
                    is_path=False,
                    validate=_validate_tags_csv,
                ),
                FieldPrompt(
                    f"Max matches (0-{MAX_TODO_LIMIT}, default {DEFAULT_TODO_LIMIT}):",
                    is_path=False,
                    validate=_validate_int_range("Limit", 0, MAX_TODO_LIMIT),
                ),
            ),
            initial=(".", "", str(DEFAULT_TODO_LIMIT)),
        )
        if exit_code is not None:
            return None, exit_code
        if vals is None:
            return "toolkit", None
        target = clean_interactive_path(vals[0])
        tags = _split_csv(vals[1])
        limit = int(vals[2].strip()) if vals[2].strip() else DEFAULT_TODO_LIMIT

        filters, f_exit = _prompt_filters_with_optional_text(host, header)
        if f_exit is not None:
            return None, f_exit
        if filters is None:
            continue

        request, mode, grants = build_code_todos_execution(
            target, tags=tags, limit=limit, filters=filters, cwd=host.cwd
        )
        nav, r_exit = execute_and_show(
            host,
            "code.todos",
            (request, mode, grants),
            "Search TODOs again",
        )
        if r_exit is not None:
            return None, r_exit
        if nav == "toolkit":
            return "toolkit", None
        if nav == "root":
            return "root", None


CODE_WORKFLOW_DISPATCH: dict[str, Callable[[WorkflowHost], WorkflowReturn]] = {
    "command:code.stats": run_code_stats_workflow,
    "command:code.languages": run_code_languages_workflow,
    "command:code.largest": run_code_largest_workflow,
    "command:code.tree": run_code_tree_workflow,
    "command:code.todos": run_code_todos_workflow,
}

__all__ = [
    "CODE_WORKFLOW_DISPATCH",
    "run_code_languages_workflow",
    "run_code_largest_workflow",
    "run_code_stats_workflow",
    "run_code_todos_workflow",
    "run_code_tree_workflow",
]
