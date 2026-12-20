"""Batch 06C safe, deterministic, journaled file organization utility."""

from __future__ import annotations

import os
import stat
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from ustaad.core.contracts import Cause, CommandResult, ExecutionContext
from ustaad.core.paths import directory, linked, local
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

ORGANIZE_RULES = ("extension", "category", "date", "size", "custom")
ORGANIZE_DATE_FORMATS = ("day", "month", "year")
ORGANIZE_CONFLICTS = ("abort", "skip", "rename")

_SIZE_BUCKET_SLUGS = {
    "Empty": "empty",
    "Tiny": "tiny",
    "Small": "small",
    "Medium": "medium",
    "Large": "large",
    "Very large": "very_large",
    "Huge": "huge",
}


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


def _parse_custom_mappings(raw_maps: Sequence[str]) -> dict[str, str]:
    mappings: dict[str, str] = {}
    for item in raw_maps:
        if "=" not in item:
            raise TransactionFailure(
                ExitCode.USAGE_ERROR,
                "invalid-mapping",
                f"Custom mapping '{item}' must use EXT=FOLDER syntax.",
            )
        raw_ext, raw_folder = item.split("=", 1)
        ext_norm = raw_ext.strip().lstrip(".").casefold()
        if not ext_norm:
            ext_norm = "no_extension"
        else:
            if any(ch in ext_norm for ch in ("/", "\\", "\x00", " ")):
                raise TransactionFailure(
                    ExitCode.USAGE_ERROR,
                    "invalid-mapping",
                    (
                        f"Custom mapping extension '{raw_ext}' contains invalid "
                        "characters."
                    ),
                )
        folder_clean = validate_safe_filename_segment(
            raw_folder.strip(), label="Custom destination folder"
        )
        mappings[ext_norm] = folder_clean
    return mappings


def _compute_bucket(
    *,
    filename: str,
    size: int,
    mtime_ns: int,
    by: str,
    date_format: str,
    custom_map: dict[str, str],
) -> str:
    from ustaad.utilities.files.inventory import (
        _bucket_name,  # pyright: ignore[reportPrivateUsage]
        _category,  # pyright: ignore[reportPrivateUsage]
    )

    if by == "extension":
        suffix = Path(filename).suffix.lstrip(".").casefold()
        if not suffix:
            return "no_extension"
        return validate_safe_filename_segment(suffix, label="Extension folder")
    if by == "category":
        return _category(filename)
    if by == "size":
        return _SIZE_BUCKET_SLUGS.get(_bucket_name(size), "other")
    if by == "date":
        dt = datetime.fromtimestamp(mtime_ns / 1_000_000_000, UTC)
        if date_format == "day":
            return f"{dt.year:04d}-{dt.month:02d}-{dt.day:02d}"
        if date_format == "month":
            return f"{dt.year:04d}-{dt.month:02d}"
        return f"{dt.year:04d}"
    suffix = Path(filename).suffix.lstrip(".").casefold() or "no_extension"
    return custom_map.get(suffix, "other")


def run_organize_command(
    ctx: ExecutionContext | None,
    target: str,
    options: InventoryOptions,
    *,
    by: str,
    dest: str | None = None,
    custom_maps: Sequence[str] = (),
    date_format: str = "day",
    on_conflict: str = "abort",
    journal_store: TransactionJournalStore | None = None,
    traverse_fn: Callable[
        [str | Path, InventoryOptions, ExecutionContext | None],
        tuple[TraversalResult, tuple[Entry, ...], tuple[tuple[str, str], ...]],
    ],
) -> CommandResult:
    """Plan, preview, or execute safe journaled file organization."""
    if ctx is None:
        raise PermissionError("filesystem execution context is required")

    policy = ctx.diagnostics
    try:
        rule = by.strip().casefold()
        if rule not in ORGANIZE_RULES:
            raise TransactionFailure(
                ExitCode.USAGE_ERROR,
                "invalid-option",
                f"--by must be one of: {', '.join(ORGANIZE_RULES)}.",
            )
        dfmt = date_format.strip().casefold()
        if dfmt not in ORGANIZE_DATE_FORMATS:
            raise TransactionFailure(
                ExitCode.USAGE_ERROR,
                "invalid-option",
                f"--date-format must be one of: {', '.join(ORGANIZE_DATE_FORMATS)}.",
            )
        conflict_mode = on_conflict.strip().casefold()
        if conflict_mode not in ORGANIZE_CONFLICTS:
            raise TransactionFailure(
                ExitCode.USAGE_ERROR,
                "invalid-option",
                (
                    f"--on-conflict must be one of: {', '.join(ORGANIZE_CONFLICTS)} "
                    "(overwrite is never permitted)."
                ),
            )
        if rule != "custom" and custom_maps:
            raise TransactionFailure(
                ExitCode.USAGE_ERROR,
                "invalid-option",
                "--map can only be specified with --by custom.",
            )
        parsed_map: dict[str, str] = {}
        if rule == "custom":
            if not custom_maps:
                raise TransactionFailure(
                    ExitCode.USAGE_ERROR,
                    "missing-mapping",
                    "--by custom requires at least one --map EXT=FOLDER option.",
                )
            parsed_map = _parse_custom_mappings(custom_maps)

        src_root = _resolve_dir_target(target, ctx.cwd)
        dest_root = _resolve_dir_target(dest, ctx.cwd) if dest is not None else src_root
        src_dir_ids = directory(src_root)
    except TransactionFailure as exc:
        return _fail(ctx, exc.code, exc.kind, exc.message, exc.note)
    except FileNotFoundError:
        return _fail(
            ctx,
            ExitCode.INPUT_ERROR,
            "missing-input",
            "Source directory does not exist.",
        )
    except OSError as exc:
        return _fail(
            ctx,
            ExitCode.INPUT_ERROR,
            "io-error",
            f"Unable to access directory ({type(exc).__name__}).",
        )
    except Exception as exc:
        return _fail(
            ctx,
            ExitCode.SAFETY_REFUSAL,
            "unsafe-path",
            f"Path validation refused ({exc}).",
        )

    # Validate destination root (existing safe dir or creatable dir on same device).
    planned_dest_dirs: list[Path] = []
    try:
        try:
            dest_stat = dest_root.lstat()
        except FileNotFoundError:
            parent_ids = directory(dest_root.parent)
            if parent_ids[-1][0] != src_dir_ids[-1][0]:
                return _fail(
                    ctx,
                    ExitCode.SAFETY_REFUSAL,
                    "cross-device-refused",
                    "Destination resides on a different filesystem from source.",
                )
            planned_dest_dirs.append(dest_root)
        else:
            if linked(dest_stat) or not stat.S_ISDIR(dest_stat.st_mode):
                return _fail(
                    ctx,
                    ExitCode.SAFETY_REFUSAL,
                    "unsafe-destination",
                    "Destination path must be a non-linked directory.",
                )
            dest_ids = directory(dest_root)
            if dest_ids[-1][0] != src_dir_ids[-1][0]:
                return _fail(
                    ctx,
                    ExitCode.SAFETY_REFUSAL,
                    "cross-device-refused",
                    "Destination resides on a different filesystem from source.",
                )
    except FileNotFoundError:
        return _fail(
            ctx,
            ExitCode.INPUT_ERROR,
            "missing-destination-parent",
            "Destination parent directory does not exist.",
        )
    except Exception as exc:
        return _fail(
            ctx,
            ExitCode.SAFETY_REFUSAL,
            "unsafe-destination",
            f"Destination directory refused ({exc}).",
        )

    # Exclude dest subtree from source discovery when inside src to avoid rediscovery.
    effective_opts = options
    if dest_root != src_root and dest_root.is_relative_to(src_root):
        dest_rel = dest_root.relative_to(src_root).as_posix()
        from dataclasses import replace as _dc_replace

        effective_opts = _dc_replace(
            options,
            exclude=(*options.exclude, dest_rel, f"{dest_rel}/**"),
        )

    try:
        traversal, entries, _ = traverse_fn(src_root, effective_opts, ctx)
    except TraversalFailure as exc:
        return _fail(ctx, exc.code, exc.kind, exc.message, exc.note)
    except ValueError as exc:
        return _fail(ctx, ExitCode.USAGE_ERROR, "invalid-option", str(exc))

    if traversal.is_file_target:
        return _fail(
            ctx,
            ExitCode.USAGE_ERROR,
            "directory-required",
            "Organize requires a directory source target.",
        )

    if not traversal.complete:
        return _fail(
            ctx,
            traversal.incomplete_code or ExitCode.SAFETY_REFUSAL,
            traversal.incomplete_kind or "incomplete-discovery",
            traversal.incomplete_reason
            or "Refusing to organize after incomplete directory scan.",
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

    reserved_dst_keys: set[str] = {_norm_key(te.path) for te in candidates}
    planned_ops: list[PlannedOperation] = []
    skipped_conflicts: list[tuple[str, str]] = list(
        (s.rel_path, s.reason) for s in traversal.skipped
    )
    already_satisfied = 0
    needed_buckets: dict[str, Path] = {}

    for te in candidates:
        if dest_root != src_root and te.path.is_relative_to(dest_root):
            continue
        try:
            bucket = _compute_bucket(
                filename=te.name,
                size=te.size,
                mtime_ns=te.mtime_ns,
                by=rule,
                date_format=dfmt,
                custom_map=parsed_map,
            )
            validate_safe_filename_segment(bucket, label="Bucket folder")
            validate_safe_filename_segment(te.name, label="Filename")
        except TransactionFailure as exc:
            return _fail(ctx, exc.code, exc.kind, exc.message)

        bucket_dir = dest_root / bucket
        # Ensure bucket_dir doesn't conflict with an existing regular file or link.
        if dest_root not in planned_dest_dirs:
            try:
                b_stat = bucket_dir.lstat()
            except FileNotFoundError:
                needed_buckets.setdefault(_norm_key(bucket_dir), bucket_dir)
            else:
                if linked(b_stat) or not stat.S_ISDIR(b_stat.st_mode):
                    return _fail(
                        ctx,
                        ExitCode.SAFETY_REFUSAL,
                        "destination-dir-conflict",
                        (
                            f"Destination folder '{_safe(bucket, policy)}' "
                            "conflicts with an existing non-directory entry."
                        ),
                    )
        else:
            needed_buckets.setdefault(_norm_key(bucket_dir), bucket_dir)

        candidate_dst = bucket_dir / te.name
        if _norm_key(candidate_dst) == _norm_key(te.path):
            already_satisfied += 1
            continue

        # Check collisions against live filesystem and earlier planned destinations.
        def _is_taken(path_obj: Path) -> bool:
            key = _norm_key(path_obj)
            if key in reserved_dst_keys:
                return True
            try:
                path_obj.lstat()
                return True
            except FileNotFoundError:
                return False

        final_dst = candidate_dst
        if _is_taken(final_dst):
            if conflict_mode == "abort":
                return _fail(
                    ctx,
                    ExitCode.SAFETY_REFUSAL,
                    "collision",
                    (
                        f"Destination collision for '{_safe(te.rel_path, policy)}' "
                        f"-> '{_safe(bucket + '/' + te.name, policy)}'."
                    ),
                )
            if conflict_mode == "skip":
                skipped_conflicts.append((te.rel_path, "destination-collision"))
                continue
            # collision-safe rename (<stem> (1)<suffix>)
            src_p = Path(te.name)
            suffix_n = 1
            while True:
                alt_name = f"{src_p.stem} ({suffix_n}){src_p.suffix}"
                alt_dst = bucket_dir / alt_name
                if not _is_taken(alt_dst):
                    final_dst = alt_dst
                    break
                suffix_n += 1

        reserved_dst_keys.add(_norm_key(final_dst))
        dst_rel = (
            final_dst.relative_to(dest_root).as_posix()
            if final_dst.is_relative_to(dest_root)
            else final_dst.name
        )
        planned_ops.append(
            PlannedOperation(
                op_id=f"op_{len(planned_ops) + 1:04d}",
                op_type="move",
                src=te.path,
                dst=final_dst,
                src_rel=te.rel_path,
                dst_rel=dst_rel,
                expected_src_id=te.object_id,
                src_size=te.size,
                src_mtime_ns=te.mtime_ns,
            )
        )

    # Order directories parent-before-child deterministically.
    for _, b_dir in sorted(needed_buckets.items(), key=lambda kv: str(kv[1])):
        planned_dest_dirs.append(b_dir)

    limitations = list(traversal.limitations)
    limitations.append(
        "Source subdirectories emptied by file moves are preserved intentionally and "
        "not automatically deleted."
    )

    tx_plan = TransactionPlan(
        transaction_id=make_transaction_id(),
        command_id=ctx.command_id,
        operation_kind="organize",
        root_path=src_root,
        dest_root=dest_root if dest_root != src_root else None,
        recursive=options.recursive,
        created_dirs=tuple(planned_dest_dirs) if planned_ops else (),
        operations=tuple(planned_ops),
        already_satisfied=already_satisfied,
        skipped_conflicts=tuple(skipped_conflicts),
        warnings=traversal.warnings,
        limitations=tuple(limitations),
    )
    return execute_transaction_plan(ctx, tx_plan, journal_store=journal_store)
