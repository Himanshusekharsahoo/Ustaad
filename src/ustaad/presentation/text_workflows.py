"""Guided interactive workflows for Text Toolkit utilities."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

from rich.text import Text

from ustaad.commands import (
    build_dedupe_execution,
    build_diff_execution,
    build_encoding_execution,
    build_replace_execution,
    build_search_execution,
    build_stats_execution,
)
from ustaad.core import Mode
from ustaad.core.contracts import CommandResult, Grants
from ustaad.core.protection import sanitize_terminal_text
from ustaad.exit_codes import ExitCode
from ustaad.utilities.text import (
    SUPPORTED_ENCODINGS,
    clean_interactive_path,
    preflight_input_path,
    preflight_output_path,
)

WorkflowNav = Literal["repeat", "toolkit", "root"]
WorkflowReturn = tuple[Literal["toolkit", "root"] | None, ExitCode | None]


@dataclass(frozen=True)
class FieldPrompt:
    """Specification for one text input field in a multi-field prompt screen."""

    label: str
    is_path: bool = True
    validate: Callable[[str, list[str]], str | None] | None = None


class WorkflowHost(Protocol):
    """Host interface provided by ``run_interactive`` within its single Live loop."""

    @property
    def color(self) -> bool: ...

    @property
    def width(self) -> int: ...

    @property
    def cwd(self) -> Path: ...

    def display(self, renderable: Text) -> None: ...

    def read_menu_key(self) -> str: ...

    def prompt_fields(
        self,
        header: str,
        subheading: str,
        fields: tuple[FieldPrompt, ...],
        *,
        initial: tuple[str, ...] = (),
    ) -> tuple[list[str] | None, ExitCode | None]: ...

    def run_menu(
        self,
        header: str,
        subheading: str,
        options: tuple[str, ...],
        *,
        body_lines: tuple[str, ...] = (),
        footer: str = "Up/Down Navigate | Enter Select | Esc Back | Q Quit",
        allow_esc_back: bool = True,
    ) -> tuple[int | None, ExitCode | None]: ...

    def show_result(
        self, result: CommandResult, repeat_label: str
    ) -> tuple[WorkflowNav | None, ExitCode | None]: ...

    def execute(
        self,
        command_id: str,
        request: object,
        mode: Mode,
        grants: Grants,
    ) -> CommandResult: ...


def _separator(width: int) -> str:
    return "-" * min(56, max(20, width))


def _render_options_screen(
    header: str,
    subheading: str,
    rows: list[tuple[int | None, str, str | None]],
    cursor: int,
    *,
    color: bool,
    width: int,
    error: str | None = None,
    footer: str = "Up/Down Navigate | Space/Enter Toggle or Select | Esc Back | Q Quit",
) -> Text:
    sep = _separator(width)
    out = Text()
    out.append(header, style="bold #22D3EE" if color else None)
    out.append("\n")
    out.append(sep, style="#64748B" if color else None)
    out.append("\n\n")
    out.append(subheading, style="bold #22D3EE" if color else None)
    out.append("\n\n")
    for idx, label, section in rows:
        if idx is None:
            out.append(
                (section or label) + "\n",
                style="bold #22D3EE" if color and section else None,
            )
            continue
        focused = idx == cursor
        marker = ">" if focused else " "
        out.append(
            f"  {marker} {label}\n", style="#22D3EE" if color and focused else None
        )
    if error:
        out.append("\n")
        out.append(
            f"[ERROR] {sanitize_terminal_text(error)}\n",
            style="#F87171" if color else None,
        )
    out.append("\n")
    out.append(sep, style="#64748B" if color else None)
    out.append(f"\n\n{footer}")
    return out


def _render_review_lines(
    entries: tuple[tuple[str, str], ...], *, dry_run: bool
) -> tuple[str, ...]:
    lines: list[str] = []
    prev_multiline = False
    for k, v in entries:
        safe_v = sanitize_terminal_text(v)
        if k in {"Input", "Output"} or len(k) + 2 + len(safe_v) > 56:
            if lines and lines[-1] != "":
                lines.append("")
            lines.append(f"{k}:")
            lines.append(f"  {safe_v}")
            prev_multiline = True
        else:
            if prev_multiline:
                lines.append("")
            lines.append(f"{k}: {safe_v}")
            prev_multiline = False
    lines.append("")
    lines.append(
        "Dry-run preview only. No files will be created or modified."
        if dry_run
        else "Original input file will be preserved."
    )
    return tuple(lines)


def _validate_input_cb(
    host: WorkflowHost, command_id: str, *, label: str = "Input file"
) -> Callable[[str, list[str]], str | None]:
    def _check(value: str, _prior: list[str]) -> str | None:
        _, err = preflight_input_path(
            clean_interactive_path(value),
            host.cwd,
            command_id=command_id,
            label=label,
        )
        return err

    return _check


def _validate_output_cb(
    host: WorkflowHost, command_id: str
) -> Callable[[str, list[str]], str | None]:
    def _check(value: str, prior: list[str]) -> str | None:
        _, err = preflight_output_path(
            clean_interactive_path(value),
            clean_interactive_path(prior[0]),
            host.cwd,
            command_id=command_id,
        )
        return err

    return _check


def _validate_non_empty(label: str) -> Callable[[str, list[str]], str | None]:
    def _check(value: str, _prior: list[str]) -> str | None:
        if value == "":
            return f"{label} cannot be empty."
        return None

    return _check


def _run_options_loop(
    host: WorkflowHost,
    header: str,
    subheading: str,
    build_rows: Callable[[], list[tuple[int | None, str, str | None]]],
    item_count: int,
    action_idx: int,
    on_toggle: Callable[[int], None],
    validate_action: Callable[[], str | None] | None = None,
) -> tuple[Literal["go", "back", "exit"], ExitCode | None]:
    """Run one interactive toggle/radio options screen."""
    cursor = 0
    error: str | None = None
    while True:
        host.display(
            _render_options_screen(
                header,
                subheading,
                build_rows(),
                cursor,
                color=host.color,
                width=host.width,
                error=error,
            )
        )
        key = host.read_menu_key()
        if key == "interrupt":
            return "exit", ExitCode.USER_INTERRUPTED
        if key == "q":
            return "exit", ExitCode.SUCCESS
        if key == "esc":
            return "back", None
        if key in {"up", "home", "down", "end"}:
            error = None
            cursor = {
                "up": (cursor - 1) % item_count,
                "down": (cursor + 1) % item_count,
                "home": 0,
                "end": item_count - 1,
            }[key]
            continue
        if key not in {"enter", "space"}:
            continue
        error = None
        if cursor == action_idx:
            err = validate_action() if validate_action is not None else None
            if err is not None:
                error = err
                continue
            return "go", None
        if cursor == item_count - 1:
            return "back", None
        on_toggle(cursor)


def _execute_and_show(
    host: WorkflowHost,
    command_id: str,
    execution: tuple[object, Mode, Grants],
    repeat_label: str,
) -> tuple[WorkflowNav | None, ExitCode | None]:
    req, mode, grants = execution
    result = host.execute(command_id, req, mode, grants)
    return host.show_result(result, repeat_label)


def _run_write_review(
    host: WorkflowHost,
    *,
    header: str,
    execute_label: str,
    review_entries: tuple[tuple[str, str], ...],
    dry_run: bool,
    command_id: str,
    execution: tuple[object, Mode, Grants],
    repeat_label: str,
    extra_notes: tuple[str, ...] = (),
) -> tuple[WorkflowNav | None, ExitCode | None]:
    body = _render_review_lines(review_entries, dry_run=dry_run)
    if extra_notes:
        body = (*body, "", *extra_notes)
    choice, exit_code = host.run_menu(
        header,
        "REVIEW OPERATION",
        (execute_label, "Back", "Cancel"),
        body_lines=body,
    )
    if exit_code is not None:
        return None, exit_code
    if choice is None or choice == 1:
        return None, None
    if choice == 2:
        return "toolkit", None
    return _execute_and_show(host, command_id, execution, repeat_label)


def _prompt_two_toggles(
    host: WorkflowHost,
    header: str,
    subheading: str,
    labels: tuple[str, str, str],
) -> tuple[tuple[bool, bool] | None, ExitCode | None]:
    flags = [False, False]

    def _toggle(idx: int) -> None:
        flags[idx] = not flags[idx]

    def _rows() -> list[tuple[int | None, str, str | None]]:
        return [
            (0, f"[{'x' if flags[0] else ' '}] {labels[0]}", None),
            (1, f"[{'x' if flags[1] else ' '}] {labels[1]}", None),
            (None, "", ""),
            (2, labels[2], None),
            (3, "Back", None),
        ]

    action, exit_code = _run_options_loop(
        host, header, subheading, _rows, 4, 2, _toggle
    )
    if action == "exit":
        return None, exit_code
    if action == "back":
        return None, None
    return (flags[0], flags[1]), None


def _prompt_diff_options(
    host: WorkflowHost,
) -> tuple[tuple[bool, int] | None, ExitCode | None]:
    ignore_ws = False
    context = 3

    def _toggle(idx: int) -> None:
        nonlocal ignore_ws, context
        if idx == 0:
            ignore_ws = not ignore_ws
        else:
            context = {1: 0, 2: 3, 3: 5}[idx]

    def _rows() -> list[tuple[int | None, str, str | None]]:
        return [
            (0, f"[{'x' if ignore_ws else ' '}] Ignore whitespace", None),
            (None, "", ""),
            (None, "", "CONTEXT LINES"),
            (None, "", ""),
            (1, f"({'*' if context == 0 else ' '}) 0 lines", None),
            (2, f"({'*' if context == 3 else ' '}) 3 lines", None),
            (3, f"({'*' if context == 5 else ' '}) 5 lines", None),
            (None, "", ""),
            (4, "Compare", None),
            (5, "Back", None),
        ]

    action, exit_code = _run_options_loop(
        host, "USTAAD / TEXT DIFF", "DIFF OPTIONS", _rows, 6, 4, _toggle
    )
    if action == "exit":
        return None, exit_code
    if action == "back":
        return None, None
    return (ignore_ws, context), None


def _prompt_encoding_options(
    host: WorkflowHost,
) -> tuple[tuple[str, str, bool] | None, ExitCode | None]:
    src_idx = 0
    dst_idx = 0
    dry_run = False
    base_dst = len(SUPPORTED_ENCODINGS)
    dry_idx = base_dst * 2
    cont_idx = dry_idx + 1
    total_rows = dry_idx + 3

    def _toggle(idx: int) -> None:
        nonlocal src_idx, dst_idx, dry_run
        if idx < base_dst:
            src_idx = idx
        elif idx < dry_idx:
            dst_idx = idx - base_dst
        else:
            dry_run = not dry_run

    def _rows() -> list[tuple[int | None, str, str | None]]:
        rows: list[tuple[int | None, str, str | None]] = [
            (None, "", "SOURCE ENCODING"),
            (None, "", ""),
        ]
        for i, enc in enumerate(SUPPORTED_ENCODINGS):
            rows.append((i, f"({'*' if src_idx == i else ' '}) {enc}", None))
        rows.extend([(None, "", ""), (None, "", "TARGET ENCODING"), (None, "", "")])
        for i, enc in enumerate(SUPPORTED_ENCODINGS):
            rows.append((base_dst + i, f"({'*' if dst_idx == i else ' '}) {enc}", None))
        rows.extend(
            [
                (None, "", ""),
                (dry_idx, f"[{'x' if dry_run else ' '}] Dry run", None),
                (None, "", ""),
                (cont_idx, "Continue", None),
                (dry_idx + 2, "Back", None),
            ]
        )
        return rows

    action, exit_code = _run_options_loop(
        host,
        "USTAAD / TEXT ENCODING",
        "CONVERSION OPTIONS",
        _rows,
        total_rows,
        cont_idx,
        _toggle,
    )
    if action == "exit":
        return None, exit_code
    if action == "back":
        return None, None
    return (SUPPORTED_ENCODINGS[src_idx], SUPPORTED_ENCODINGS[dst_idx], dry_run), None


def run_stats_workflow(host: WorkflowHost) -> WorkflowReturn:
    """Guided workflow for ``text.stats`` (read-only)."""
    while True:
        values, exit_code = host.prompt_fields(
            "USTAAD / TEXT STATS",
            "TEXT STATISTICS / INPUT",
            (
                FieldPrompt(
                    "Input file path:",
                    validate=_validate_input_cb(host, "text.stats"),
                ),
            ),
        )
        if exit_code is not None:
            return None, exit_code
        if values is None:
            return "toolkit", None
        in_path = clean_interactive_path(values[0])
        nav, exit_code = _execute_and_show(
            host,
            "text.stats",
            build_stats_execution(in_path, cwd=host.cwd),
            "Analyze another file",
        )
        if exit_code is not None:
            return None, exit_code
        if nav != "repeat":
            return nav, None


def run_search_workflow(host: WorkflowHost) -> WorkflowReturn:
    """Guided workflow for ``text.search`` (read-only)."""
    fields = (
        FieldPrompt(
            "Input file path:",
            is_path=True,
            validate=_validate_input_cb(host, "text.search"),
        ),
        FieldPrompt(
            "Search query:",
            is_path=False,
            validate=_validate_non_empty("Search query"),
        ),
    )
    saved: tuple[str, ...] = ()
    while True:
        values, exit_code = host.prompt_fields(
            "USTAAD / TEXT SEARCH",
            "TEXT SEARCH / INPUT & QUERY",
            fields,
            initial=saved,
        )
        if exit_code is not None:
            return None, exit_code
        if values is None:
            return "toolkit", None
        saved = tuple(values)

        opts, exit_code = _prompt_two_toggles(
            host,
            "USTAAD / TEXT SEARCH",
            "SEARCH OPTIONS",
            ("Ignore case", "Count only", "Search"),
        )
        if exit_code is not None:
            return None, exit_code
        if opts is None:
            continue
        ignore_case, count_only = opts
        nav, exit_code = _execute_and_show(
            host,
            "text.search",
            build_search_execution(
                clean_interactive_path(values[0]),
                query=values[1],
                ignore_case=ignore_case,
                count_only=count_only,
                cwd=host.cwd,
            ),
            "Search another file",
        )
        if exit_code is not None:
            return None, exit_code
        if nav == "repeat":
            saved = ()
            continue
        return nav, None


def run_diff_workflow(host: WorkflowHost) -> WorkflowReturn:
    """Guided workflow for ``text.diff`` (read-only)."""
    fields = (
        FieldPrompt(
            "Left file path:",
            validate=_validate_input_cb(host, "text.diff", label="Left file"),
        ),
        FieldPrompt(
            "Right file path:",
            validate=_validate_input_cb(host, "text.diff", label="Right file"),
        ),
    )
    saved: tuple[str, ...] = ()
    while True:
        values, exit_code = host.prompt_fields(
            "USTAAD / TEXT DIFF",
            "TEXT DIFF / INPUT FILES",
            fields,
            initial=saved,
        )
        if exit_code is not None:
            return None, exit_code
        if values is None:
            return "toolkit", None
        saved = tuple(values)

        opts, exit_code = _prompt_diff_options(host)
        if exit_code is not None:
            return None, exit_code
        if opts is None:
            continue
        ignore_ws, context = opts
        nav, exit_code = _execute_and_show(
            host,
            "text.diff",
            build_diff_execution(
                clean_interactive_path(values[0]),
                clean_interactive_path(values[1]),
                context=context,
                ignore_whitespace=ignore_ws,
                cwd=host.cwd,
            ),
            "Compare other files",
        )
        if exit_code is not None:
            return None, exit_code
        if nav == "repeat":
            saved = ()
            continue
        return nav, None


def run_dedupe_workflow(host: WorkflowHost) -> WorkflowReturn:
    """Guided workflow for ``text.dedupe``."""
    fields = (
        FieldPrompt(
            "Input file path:",
            validate=_validate_input_cb(host, "text.dedupe"),
        ),
        FieldPrompt(
            "Output file path:",
            validate=_validate_output_cb(host, "text.dedupe"),
        ),
    )
    saved: tuple[str, ...] = ()
    while True:
        values, exit_code = host.prompt_fields(
            "USTAAD / TEXT DEDUPE",
            "TEXT DEDUPE / INPUT & OUTPUT",
            fields,
            initial=saved,
        )
        if exit_code is not None:
            return None, exit_code
        if values is None:
            return "toolkit", None
        saved = tuple(values)

        while True:
            opts, exit_code = _prompt_two_toggles(
                host,
                "USTAAD / TEXT DEDUPE",
                "DEDUPE OPTIONS",
                ("Ignore case", "Dry run", "Continue"),
            )
            if exit_code is not None:
                return None, exit_code
            if opts is None:
                break
            ignore_case, dry_run = opts
            in_path = clean_interactive_path(values[0])
            out_path = clean_interactive_path(values[1])
            nav, exit_code = _run_write_review(
                host,
                header="USTAAD / TEXT DEDUPE",
                execute_label="Execute deduplication",
                review_entries=(
                    ("Input", in_path),
                    ("Output", out_path),
                    ("Ignore case", "Yes" if ignore_case else "No"),
                    ("Dry run", "Yes" if dry_run else "No"),
                ),
                dry_run=dry_run,
                command_id="text.dedupe",
                execution=build_dedupe_execution(
                    in_path,
                    out_path,
                    ignore_case=ignore_case,
                    dry_run=dry_run,
                    cwd=host.cwd,
                ),
                repeat_label="Deduplicate another file",
            )
            if exit_code is not None:
                return None, exit_code
            if nav is None:
                continue
            if nav == "repeat":
                saved = ()
                break
            return nav, None


def run_replace_workflow(host: WorkflowHost) -> WorkflowReturn:
    """Guided workflow for ``text.replace``."""
    io_fields = (
        FieldPrompt(
            "Input file path:",
            validate=_validate_input_cb(host, "text.replace"),
        ),
        FieldPrompt(
            "Output file path:",
            validate=_validate_output_cb(host, "text.replace"),
        ),
    )
    text_fields = (
        FieldPrompt(
            "Find literal text:",
            is_path=False,
            validate=_validate_non_empty("Find text"),
        ),
        FieldPrompt("Replace with (may be empty):", is_path=False),
    )
    saved_io: tuple[str, ...] = ()
    saved_terms: tuple[str, ...] = ()
    while True:
        io_vals, exit_code = host.prompt_fields(
            "USTAAD / TEXT REPLACE",
            "TEXT REPLACE / INPUT & OUTPUT",
            io_fields,
            initial=saved_io,
        )
        if exit_code is not None:
            return None, exit_code
        if io_vals is None:
            return "toolkit", None
        saved_io = tuple(io_vals)

        repeat_flow = False
        while not repeat_flow:
            term_vals, exit_code = host.prompt_fields(
                "USTAAD / TEXT REPLACE",
                "TEXT REPLACE / FIND & REPLACE",
                text_fields,
                initial=saved_terms,
            )
            if exit_code is not None:
                return None, exit_code
            if term_vals is None:
                break
            saved_terms = tuple(term_vals)

            while True:
                opts, exit_code = _prompt_two_toggles(
                    host,
                    "USTAAD / TEXT REPLACE",
                    "REPLACE OPTIONS",
                    ("Ignore case", "Dry run", "Continue"),
                )
                if exit_code is not None:
                    return None, exit_code
                if opts is None:
                    break
                ignore_case, dry_run = opts
                in_path = clean_interactive_path(io_vals[0])
                out_path = clean_interactive_path(io_vals[1])
                nav, exit_code = _run_write_review(
                    host,
                    header="USTAAD / TEXT REPLACE",
                    execute_label="Execute replacement",
                    review_entries=(
                        ("Input", in_path),
                        ("Output", out_path),
                        ("Find", term_vals[0]),
                        ("Replace", term_vals[1]),
                        ("Ignore case", "Yes" if ignore_case else "No"),
                        ("Dry run", "Yes" if dry_run else "No"),
                    ),
                    dry_run=dry_run,
                    command_id="text.replace",
                    execution=build_replace_execution(
                        in_path,
                        out_path,
                        find=term_vals[0],
                        replace=term_vals[1],
                        ignore_case=ignore_case,
                        dry_run=dry_run,
                        cwd=host.cwd,
                    ),
                    repeat_label="Replace in another file",
                )
                if exit_code is not None:
                    return None, exit_code
                if nav is None:
                    continue
                if nav == "repeat":
                    saved_io = ()
                    saved_terms = ()
                    repeat_flow = True
                    break
                return nav, None


def run_encoding_workflow(host: WorkflowHost) -> WorkflowReturn:
    """Guided workflow for ``text.encoding`` (inspect or convert)."""
    while True:
        choice, exit_code = host.run_menu(
            "USTAAD / TEXT ENCODING",
            "SELECT MODE",
            ("Inspect file encoding", "Convert file encoding", "Back"),
        )
        if exit_code is not None:
            return None, exit_code
        if choice is None or choice == 2:
            return "toolkit", None

        if choice == 0:
            while True:
                values, exit_code = host.prompt_fields(
                    "USTAAD / TEXT ENCODING",
                    "INSPECT ENCODING / INPUT",
                    (
                        FieldPrompt(
                            "Input file path:",
                            validate=_validate_input_cb(host, "text.encoding"),
                        ),
                    ),
                )
                if exit_code is not None:
                    return None, exit_code
                if values is None:
                    break
                nav, exit_code = _execute_and_show(
                    host,
                    "text.encoding",
                    build_encoding_execution(
                        clean_interactive_path(values[0]), cwd=host.cwd
                    ),
                    "Inspect another file",
                )
                if exit_code is not None:
                    return None, exit_code
                if nav == "repeat":
                    continue
                return nav, None
            continue

        conv_fields = (
            FieldPrompt(
                "Input file path:",
                validate=_validate_input_cb(host, "text.encoding"),
            ),
            FieldPrompt(
                "Output file path:",
                validate=_validate_output_cb(host, "text.encoding"),
            ),
        )
        saved: tuple[str, ...] = ()
        while True:
            values, exit_code = host.prompt_fields(
                "USTAAD / TEXT ENCODING",
                "CONVERT ENCODING / INPUT & OUTPUT",
                conv_fields,
                initial=saved,
            )
            if exit_code is not None:
                return None, exit_code
            if values is None:
                break
            saved = tuple(values)

            while True:
                opts, exit_code = _prompt_encoding_options(host)
                if exit_code is not None:
                    return None, exit_code
                if opts is None:
                    break
                src_enc, dst_enc, dry_run = opts
                in_path = clean_interactive_path(values[0])
                out_path = clean_interactive_path(values[1])
                nav, exit_code = _run_write_review(
                    host,
                    header="USTAAD / TEXT ENCODING",
                    execute_label="Execute conversion",
                    review_entries=(
                        ("Input", in_path),
                        ("Output", out_path),
                        ("From", src_enc),
                        ("To", dst_enc),
                        ("Dry run", "Yes" if dry_run else "No"),
                    ),
                    dry_run=dry_run,
                    command_id="text.encoding",
                    execution=build_encoding_execution(
                        in_path,
                        source_encoding=src_enc,
                        target_encoding=dst_enc,
                        output_path=out_path,
                        dry_run=dry_run,
                        cwd=host.cwd,
                    ),
                    repeat_label="Convert another file",
                )
                if exit_code is not None:
                    return None, exit_code
                if nav is None:
                    continue
                if nav == "repeat":
                    saved = ()
                    break
                return nav, None


WORKFLOW_DISPATCH: dict[
    str,
    Callable[
        [WorkflowHost],
        WorkflowReturn,
    ],
] = {
    "command:text.stats": run_stats_workflow,
    "command:text.search": run_search_workflow,
    "command:text.diff": run_diff_workflow,
    "command:text.dedupe": run_dedupe_workflow,
    "command:text.replace": run_replace_workflow,
    "command:text.encoding": run_encoding_workflow,
}

execute_and_show = _execute_and_show
run_options_loop = _run_options_loop
run_write_review = _run_write_review
validate_input_cb = _validate_input_cb
validate_output_cb = _validate_output_cb
