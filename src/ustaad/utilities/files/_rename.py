"""Batch 06C safe, deterministic, journaled batch file renaming utility."""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from ustaad.core.contracts import Cause, CommandResult, ExecutionContext
from ustaad.core.paths import directory, local
from ustaad.core.protection import RedactionPolicy, sanitize_diagnostic_text
from ustaad.core.transactions import (
    PlannedOperation,
    TransactionFailure,
    TransactionJournalStore,
    TransactionPlan,
    execute_transaction_plan,
    make_transaction_id,
    validate_safe_filename_segment,
)
from ustaad.core.traversal import TraversalFailure, TraversalResult
from ustaad.exit_codes import ExitCode

if TYPE_CHECKING:
    from ustaad.utilities.files.inventory import Entry, InventoryOptions


def _safe(value: str, policy: RedactionPolicy) -> str:
    return sanitize_diagnostic_text(value, policy)


def _fail(
    ctx: ExecutionContext,
    code: ExitCode,
    kind: str,
    message: str,
    note: str | None = None,
) -> CommandResult:
    notes = (_safe(note, ctx.diagnostics),) if note else ()
    return CommandResult(
        ctx.command_id,
        errors=(Cause(0, 0, code, kind),),
        message=_safe(message, ctx.diagnostics),
        notes=notes,
    )


def _norm_key(path: Path) -> str:
    txt = str(path)
    return txt.casefold() if os.name == "nt" else txt


def _resolve_dir_target(raw: str, cwd: Path) -> Path:
    if not raw or not raw.strip() or "\x00" in raw:
        raise TransactionFailure(
            ExitCode.USAGE_ERROR, "invalid-path", "Directory path cannot be empty."
        )
    p = Path(raw)
    if not p.is_absolute() and p.anchor:
        raise TransactionFailure(
            ExitCode.SAFETY_REFUSAL,
            "unsafe-path",
            "Ambiguous drive-relative or rooted path is not allowed.",
        )
    resolved = p if p.is_absolute() else cwd / p
    local(resolved)
    return resolved


def _validate_literal_fragment(value: str, *, label: str) -> None:
    if "\x00" in value or any(ord(ch) < 32 for ch in value):
        raise TransactionFailure(
            ExitCode.SAFETY_REFUSAL,
            "unsafe-name",
            f"{label} contains unsafe control characters.",
        )
    if "/" in value or "\\" in value:
        raise TransactionFailure(
            ExitCode.SAFETY_REFUSAL,
            "unsafe-name",
            f"{label} cannot contain path separators.",
        )
    if any(ch in '<>"|?*:' for ch in value):
        raise TransactionFailure(
            ExitCode.SAFETY_REFUSAL,
            "unsafe-name",
            f"{label} contains reserved filename characters.",
        )


def run_rename_command(
    ctx: ExecutionContext | None,
    target: str,
    options: InventoryOptions,
    *,
    prefix: str | None = None,
    suffix: str | None = None,
    find_text: str | None = None,
    replace_text: str | None = None,
    lowercase: bool = False,
    uppercase: bool = False,
    remove_spaces: bool = False,
    replace_spaces: str | None = None,
    number: bool = False,
    start: int = 1,
    pad: int = 3,
    new_ext: str | None = None,
    journal_store: TransactionJournalStore | None = None,
    traverse_fn: Callable[
        [str | Path, InventoryOptions, ExecutionContext | None],
        tuple[TraversalResult, tuple[Entry, ...], tuple[tuple[str, str], ...]],
    ],
) -> CommandResult:
    """Plan, preview, or execute safe deterministic batch renaming."""
    if ctx is None:
        raise PermissionError("filesystem execution context is required")

    policy = ctx.diagnostics
    try:
        has_replace = find_text is not None or replace_text is not None
        if has_replace:
            if find_text is None or replace_text is None:
                raise TransactionFailure(
                    ExitCode.USAGE_ERROR,
                    "invalid-option",
                    "Literal rename replacement requires both --find and --replace.",
                )
            if find_text == "":
                raise TransactionFailure(
                    ExitCode.USAGE_ERROR,
                    "empty-find",
                    "--find search string cannot be empty.",
                )
        if lowercase and uppercase:
            raise TransactionFailure(
                ExitCode.USAGE_ERROR,
                "conflicting-options",
                "Cannot combine --lowercase and --uppercase.",
            )
        if remove_spaces and replace_spaces is not None:
            raise TransactionFailure(
                ExitCode.USAGE_ERROR,
                "conflicting-options",
                "Cannot combine --remove-spaces and --replace-spaces.",
            )
        if start < 0 or pad < 1 or pad > 12:
            raise TransactionFailure(
                ExitCode.USAGE_ERROR,
                "invalid-option",
                "--start must be non-negative and --pad must be between 1 and 12.",
            )

        has_operation = any(
            (
                prefix is not None,
                suffix is not None,
                find_text is not None,
                lowercase,
                uppercase,
                remove_spaces,
                replace_spaces is not None,
                number,
                new_ext is not None,
            )
        )
        if not has_operation:
            raise TransactionFailure(
                ExitCode.USAGE_ERROR,
                "missing-operation",
                "Specify at least one rename operation (--prefix, --suffix, "
                "--find/--replace, --lowercase, --uppercase, --remove-spaces, "
                "--replace-spaces, --number, or --ext).",
            )

        if prefix is not None:
            _validate_literal_fragment(prefix, label="--prefix")
        if suffix is not None:
            _validate_literal_fragment(suffix, label="--suffix")
        if replace_text is not None:
            _validate_literal_fragment(replace_text, label="--replace")
        if replace_spaces is not None:
            _validate_literal_fragment(replace_spaces, label="--replace-spaces")

        clean_new_ext: str | None = None
        if new_ext is not None:
            stripped_ext = new_ext.strip().lstrip(".")
            if not stripped_ext:
                raise TransactionFailure(
                    ExitCode.USAGE_ERROR,
                    "invalid-extension",
                    "--ext target extension cannot be empty.",
                )
            _validate_literal_fragment(stripped_ext, label="--ext")
            clean_new_ext = stripped_ext

        src_root = _resolve_dir_target(target, ctx.cwd)
        directory(src_root)
    except TransactionFailure as exc:
        return _fail(ctx, exc.code, exc.kind, exc.message, exc.note)
    except FileNotFoundError:
        return _fail(
            ctx,
            ExitCode.INPUT_ERROR,
            "missing-input",
            "Target directory does not exist.",
        )
    except OSError as exc:
        return _fail(
            ctx,
            ExitCode.INPUT_ERROR,
            "io-error",
            f"Unable to access target directory ({type(exc).__name__}).",
        )
    except Exception as exc:
        return _fail(
            ctx,
            ExitCode.SAFETY_REFUSAL,
            "unsafe-path",
            f"Target validation refused ({exc}).",
        )

    try:
        traversal, entries, _ = traverse_fn(src_root, options, ctx)
    except TraversalFailure as exc:
        return _fail(ctx, exc.code, exc.kind, exc.message, exc.note)
    except ValueError as exc:
        return _fail(ctx, ExitCode.USAGE_ERROR, "invalid-option", str(exc))

    if traversal.is_file_target:
        return _fail(
            ctx,
            ExitCode.USAGE_ERROR,
            "directory-required",
            "Batch rename requires a directory target.",
        )
    if not traversal.complete:
        return _fail(
            ctx,
            traversal.incomplete_code or ExitCode.SAFETY_REFUSAL,
            traversal.incomplete_kind or "incomplete-discovery",
            traversal.incomplete_reason
            or "Refusing to rename after incomplete directory scan.",
        )

    allowed_rels = {e.path for e in entries if e.kind == "file"}
    candidates = sorted(
        (
            te
            for te in traversal.entries
            if not te.is_dir and te.rel_path in allowed_rels
        ),
        key=lambda x: x.rel_path,
    )

    proposed: list[tuple[int, str, Path, bool]] = []
    # Tuple fields: (index_in_candidates, new_name, new_path, is_noop)
    for idx, te in enumerate(candidates):
        orig_p = Path(te.name)
        stem = orig_p.stem
        dot_ext = orig_p.suffix

        if find_text is not None and replace_text is not None:
            stem = stem.replace(find_text, replace_text)
        if remove_spaces:
            stem = stem.replace(" ", "")
        elif replace_spaces is not None:
            stem = stem.replace(" ", replace_spaces)
        if prefix:
            stem = f"{prefix}{stem}"
        if suffix:
            stem = f"{stem}{suffix}"
        if number:
            seq_val = start + idx
            stem = f"{stem}_{seq_val:0{pad}d}"
        if clean_new_ext is not None:
            dot_ext = f".{clean_new_ext}"

        candidate_name = f"{stem}{dot_ext}"
        if lowercase:
            candidate_name = candidate_name.lower()
        elif uppercase:
            candidate_name = candidate_name.upper()

        try:
            validate_safe_filename_segment(
                candidate_name,
                label="Resulting filename",
                usage_error_on_empty=False,
            )
        except TransactionFailure as exc:
            return _fail(ctx, exc.code, exc.kind, exc.message)

        new_path = te.path.with_name(candidate_name)
        is_noop = candidate_name == te.name
        proposed.append((idx, candidate_name, new_path, is_noop))

    # Collision preflight supporting chains, cycles, and safe Windows case-only renames.
    unmodified_keys: set[str] = set()
    moving_src_keys: set[str] = set()
    for idx, _, _new_path, is_noop in proposed:
        k = _norm_key(candidates[idx].path)
        if is_noop:
            unmodified_keys.add(k)
        else:
            moving_src_keys.add(k)

    seen_dest_keys: dict[str, str] = {}
    planned_ops: list[PlannedOperation] = []
    already_satisfied = 0

    for idx, new_name, new_path, is_noop in proposed:
        te = candidates[idx]
        if is_noop:
            already_satisfied += 1
            continue

        same_case_only = (
            os.name == "nt"
            and te.name.casefold() == new_name.casefold()
            and te.name != new_name
        )
        dst_key = _norm_key(new_path)
        if dst_key in seen_dest_keys:
            return _fail(
                ctx,
                ExitCode.SAFETY_REFUSAL,
                "collision",
                f"Ambiguous collision: '{_safe(te.rel_path, policy)}' and "
                f"'{_safe(seen_dest_keys[dst_key], policy)}' map to the same name.",
            )
        seen_dest_keys[dst_key] = te.rel_path

        if not same_case_only:
            if dst_key in unmodified_keys:
                return _fail(
                    ctx,
                    ExitCode.SAFETY_REFUSAL,
                    "collision",
                    (
                        f"Target filename for '{_safe(te.rel_path, policy)}' "
                        "collides with an existing file."
                    ),
                )
            if dst_key not in moving_src_keys:
                try:
                    new_path.lstat()
                except FileNotFoundError:
                    pass
                else:
                    return _fail(
                        ctx,
                        ExitCode.SAFETY_REFUSAL,
                        "collision",
                        f"Target '{_safe(new_name, policy)}' already exists on disk.",
                    )

        dst_rel = (
            new_path.relative_to(src_root).as_posix()
            if new_path.is_relative_to(src_root)
            else new_path.name
        )
        planned_ops.append(
            PlannedOperation(
                op_id=f"op_{len(planned_ops) + 1:04d}",
                op_type="rename",
                src=te.path,
                dst=new_path,
                src_rel=te.rel_path,
                dst_rel=dst_rel,
                expected_src_id=te.object_id,
                src_size=te.size,
                src_mtime_ns=te.mtime_ns,
                same_file_case_rename=same_case_only,
                expected_dst_id=te.object_id if same_case_only else None,
            )
        )

    limitations = list(traversal.limitations)
    if clean_new_ext is not None:
        limitations.append(
            "Extension renaming changes filename suffixes only; it does not convert "
            "or transcode underlying file content or formats."
        )

    tx_plan = TransactionPlan(
        transaction_id=make_transaction_id(),
        command_id=ctx.command_id,
        operation_kind="rename",
        root_path=src_root,
        dest_root=None,
        recursive=options.recursive,
        created_dirs=(),
        operations=tuple(planned_ops),
        already_satisfied=already_satisfied,
        skipped_conflicts=tuple((s.rel_path, s.reason) for s in traversal.skipped),
        warnings=traversal.warnings,
        limitations=tuple(limitations),
    )
    return execute_transaction_plan(ctx, tx_plan, journal_store=journal_store)
