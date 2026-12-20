"""Batch 06A.5 comprehensive filesystem report and safe JSON export engine."""

from __future__ import annotations

import heapq
import json
import os
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from ustaad.core import Effect, Mode
from ustaad.core.contracts import Cause, CommandResult, ExecutionContext, Outcome
from ustaad.core.files import create_new
from ustaad.core.limits import Refused
from ustaad.core.paths import PathFacts, directory, inspect_path
from ustaad.core.policy import Plan, authorize, check_effect
from ustaad.core.protection import RedactionPolicy, sanitize_diagnostic_text
from ustaad.core.reporting import resolve_exit
from ustaad.core.traversal import TraversalFailure, TraversalResult, is_protected_path
from ustaad.exit_codes import ExitCode
from ustaad.utilities.text._common import (
    TextCommandFailure,
    format_byte_size,
    map_refused,
    resolve_user_path,
    scope_root,
)

if TYPE_CHECKING:
    from ustaad.utilities.files.inventory import Entry, InventoryOptions

DEFAULT_REPORT_TOP = 20
_SIZE_BUCKET_ORDER = (
    "Empty",
    "Tiny",
    "Small",
    "Medium",
    "Large",
    "Very large",
    "Huge",
)
_MODIFIED_BUCKET_ORDER = (
    "last_24h",
    "last_7d",
    "last_30d",
    "last_365d",
    "older",
    "future",
    "unavailable",
)
_MAX_SKIPPED_JSON = 100
_MAX_INDETERMINATE_JSON = 100


@dataclass(frozen=True)
class _RankedFile:
    size: int
    path: str
    entry: Entry

    def __lt__(self, other: _RankedFile) -> bool:
        if self.size != other.size:
            return self.size < other.size
        return self.path > other.path


def _safe(value: str, policy: RedactionPolicy) -> str:
    return sanitize_diagnostic_text(value, policy)


def _failure(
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


def _failure_from_text_err(
    ctx: ExecutionContext, exc: TextCommandFailure
) -> CommandResult:
    return _failure(ctx, exc.code, exc.kind, exc.message, exc.note)


def _resolve_raw_target(raw: str, cwd: Path) -> Path | None:
    if not raw or not raw.strip() or "\x00" in raw:
        return None
    p = Path(raw)
    if not p.is_absolute() and p.anchor:
        return None
    return p if p.is_absolute() else cwd / p


def validate_new_output(
    raw_output: str,
    raw_target: str,
    ctx: ExecutionContext,
    *,
    same_msg: str = "Report output path must be different from target directory.",
) -> PathFacts:
    """Validate and pre-authorize an export destination without creating any files."""
    if not raw_output or not raw_output.strip():
        raise TextCommandFailure(
            ExitCode.USAGE_ERROR,
            "missing-output",
            "Output file path cannot be empty.",
        )
    candidate = resolve_user_path(raw_output, ctx.cwd)
    target_path = _resolve_raw_target(raw_target, ctx.cwd)
    if target_path is not None and os.path.normcase(str(candidate)) == os.path.normcase(
        str(target_path)
    ):
        raise TextCommandFailure(
            ExitCode.SAFETY_REFUSAL,
            "same-input-output",
            same_msg,
        )
    if (
        candidate == candidate.parent
        or candidate == Path.home()
        or any(candidate.is_relative_to(path) for path in ctx.protected)
        or is_protected_path(candidate)
    ):
        raise TextCommandFailure(
            ExitCode.SAFETY_REFUSAL,
            "unsafe-path",
            "Output path targets a protected or restricted filesystem location.",
        )

    root = scope_root(ctx, candidate)
    try:
        facts = inspect_path(root, candidate, ctx.budget, missing=True, content=False)
    except FileNotFoundError:
        raise TextCommandFailure(
            ExitCode.INPUT_ERROR,
            "missing-output-parent",
            "Output parent directory does not exist.",
        ) from None
    except PermissionError:
        raise TextCommandFailure(
            ExitCode.INPUT_ERROR,
            "permission-denied",
            "Permission denied accessing output destination.",
        ) from None
    except OSError:
        raise TextCommandFailure(
            ExitCode.INPUT_ERROR,
            "io-error",
            "Unable to inspect output destination.",
        ) from None
    except Refused as exc:
        raise map_refused(exc) from None

    if facts.object_id is not None:
        raise TextCommandFailure(
            ExitCode.SAFETY_REFUSAL,
            "output-exists",
            "Output file already exists. Refusing to overwrite.",
        )
    if not os.access(candidate.parent, os.W_OK | os.X_OK):
        raise TextCommandFailure(
            ExitCode.INPUT_ERROR,
            "permission-denied",
            "Output parent directory is not writable.",
        )
    if ctx.mode != Mode.PREVIEW:
        out_ctx = replace(ctx, root=scope_root(ctx, facts.path))
        try:
            check_effect(out_ctx, Plan(Effect.CREATE, facts.path))
        except Refused as exc:
            raise map_refused(exc) from None
    return facts


def _age_bucket(modified: float, ref_ts: float) -> str:
    if modified <= 0:
        return "unavailable"
    age = ref_ts - modified
    if age < 0:
        return "future"
    if age <= 86_400:
        return "last_24h"
    if age <= 7 * 86_400:
        return "last_7d"
    if age <= 30 * 86_400:
        return "last_30d"
    if age <= 365 * 86_400:
        return "last_365d"
    return "older"


def _dist_list(
    buckets: list[tuple[str, int, int]],
    total_bytes: int,
    policy: RedactionPolicy,
) -> list[dict[str, object]]:
    return [
        {
            "name": _safe(name, policy),
            "files": fcount,
            "bytes": btotal,
            "percentage": (btotal * 100.0) / total_bytes if total_bytes > 0 else None,
        }
        for name, fcount, btotal in buckets
    ]


def run_report_command(
    ctx: ExecutionContext | None,
    target: str,
    options: InventoryOptions,
    top: int = DEFAULT_REPORT_TOP,
    *,
    output: str | None = None,
    reference_time: datetime | None = None,
    traverse_fn: Callable[
        [str | Path, InventoryOptions, ExecutionContext | None],
        tuple[TraversalResult, tuple[Entry, ...], tuple[tuple[str, str], ...]],
    ],
    bucket_fn: Callable[[int], str],
    max_groups: int,
) -> CommandResult:
    """Execute single-pass filesystem reporting and optional safe JSON export."""
    if ctx is None:
        raise PermissionError("filesystem execution context is required")

    try:
        if top < 0:
            raise ValueError("top cannot be negative")
        if max_groups < 1:
            raise ValueError("max_groups must be at least 1")
        output_facts = (
            validate_new_output(output, target, ctx) if output is not None else None
        )
        ref_dt = (
            reference_time.astimezone(UTC)
            if reference_time is not None
            else datetime.now(UTC)
        )
        traversal, entries, skipped = traverse_fn(target, options, ctx)
    except ValueError as exc:
        return _failure(ctx, ExitCode.USAGE_ERROR, "invalid-option", str(exc))
    except TextCommandFailure as exc:
        return _failure_from_text_err(ctx, exc)
    except TraversalFailure as exc:
        return _failure(ctx, exc.code, exc.kind, exc.message, exc.note)

    if traversal.is_file_target:
        return _failure(
            ctx,
            ExitCode.USAGE_ERROR,
            "directory-required",
            "This command requires a directory path.",
        )

    if output_facts is not None:
        out_norm = os.path.normcase(str(output_facts.path))
        entries = tuple(
            e for e in entries if os.path.normcase(str(e.absolute)) != out_norm
        )

    policy = ctx.diagnostics
    ref_ts = ref_dt.timestamp()
    discovered_entries = len(traversal.entries)
    eligible_entries = len(entries)

    files: list[Entry] = []
    dirs: list[Entry] = []
    total_bytes = 0
    largest_entry: Entry | None = None
    largest_heap: list[_RankedFile] = []

    ext_groups: dict[str, list[int]] = {}
    ext_groups_truncated = False
    untracked_ext_files = 0
    cat_groups: dict[str, list[int]] = {}
    size_buckets: dict[str, list[int]] = {}
    mtime_buckets: dict[str, list[int]] = {}

    empty_files_all: list[Entry] = []
    unavailable_mtime_files: list[Entry] = []

    for e in entries:
        if e.kind != "file":
            dirs.append(e)
            continue

        files.append(e)
        total_bytes += e.size

        if e.size == 0:
            empty_files_all.append(e)
        if e.modified <= 0:
            unavailable_mtime_files.append(e)

        if (
            largest_entry is None
            or e.size > largest_entry.size
            or (e.size == largest_entry.size and e.path < largest_entry.path)
        ):
            largest_entry = e
        if top > 0:
            ranked_item = _RankedFile(e.size, e.path, e)
            if len(largest_heap) < top:
                heapq.heappush(largest_heap, ranked_item)
            elif ranked_item > largest_heap[0]:
                heapq.heapreplace(largest_heap, ranked_item)

        ext_key = e.extension.casefold() if e.extension else "[none]"
        agg_ext = ext_groups.get(ext_key)
        if agg_ext is None:
            if len(ext_groups) >= max_groups:
                ext_groups_truncated = True
                untracked_ext_files += 1
            else:
                ext_groups[ext_key] = [1, e.size]
        else:
            agg_ext[0] += 1
            agg_ext[1] += e.size

        agg_cat = cat_groups.setdefault(e.category, [0, 0])
        agg_cat[0] += 1
        agg_cat[1] += e.size

        sb_key = bucket_fn(e.size)
        agg_sb = size_buckets.setdefault(sb_key, [0, 0])
        agg_sb[0] += 1
        agg_sb[1] += e.size

        mb_key = _age_bucket(e.modified, ref_ts)
        agg_mb = mtime_buckets.setdefault(mb_key, [0, 0])
        agg_mb[0] += 1
        agg_mb[1] += e.size

    sorted_ext = sorted(ext_groups.items(), key=lambda x: (-x[1][1], -x[1][0], x[0]))
    shown_ext = sorted_ext[:top]
    ext_omitted = len(sorted_ext) - len(shown_ext)

    sorted_cat = sorted(cat_groups.items(), key=lambda x: (-x[1][1], -x[1][0], x[0]))
    shown_cat = sorted_cat[:top]
    cat_omitted = len(sorted_cat) - len(shown_cat)

    ordered_sb = [
        (name, size_buckets[name][0], size_buckets[name][1])
        for name in _SIZE_BUCKET_ORDER
        if name in size_buckets
    ]
    ordered_mb = [
        (name, mtime_buckets[name][0], mtime_buckets[name][1])
        for name in _MODIFIED_BUCKET_ORDER
        if name in mtime_buckets
    ]

    largest_sorted = [
        item.entry for item in sorted(largest_heap, key=lambda h: (-h.size, h.path))
    ]
    largest_omitted = len(files) - len(largest_sorted)

    empty_files_sorted = sorted(empty_files_all, key=lambda e: e.path)
    shown_empty_files = empty_files_sorted[:top]
    empty_files_omitted = len(empty_files_sorted) - len(shown_empty_files)

    confirmed_empty_dirs = sorted(
        (d for d in dirs if d.empty is True), key=lambda d: d.path
    )
    shown_empty_dirs = confirmed_empty_dirs[:top]
    empty_dirs_omitted = len(confirmed_empty_dirs) - len(shown_empty_dirs)

    unknown_empty_dirs = sorted(
        (d for d in dirs if d.empty is None), key=lambda d: d.path
    )

    indeterminate_all: list[dict[str, str]] = [
        {"path": _safe(d.path, policy), "reason": "unknown-emptiness"}
        for d in unknown_empty_dirs
    ]
    indeterminate_all.extend(
        {"path": _safe(f.path, policy), "reason": "unavailable-modified-time"}
        for f in sorted(unavailable_mtime_files, key=lambda x: x.path)
    )
    indeterminate_shown = indeterminate_all[:_MAX_INDETERMINATE_JSON]

    skipped_sorted = tuple(sorted(skipped))
    skipped_json = [
        {"item": _safe(item, policy), "reason": reason}
        for item, reason in skipped_sorted[:_MAX_SKIPPED_JSON]
    ]
    skipped_counts = dict(sorted(traversal.excluded_counts.items()))
    for k, v in traversal.error_counts.items():
        skipped_counts[k] = skipped_counts.get(k, 0) + v

    overall_complete = traversal.complete and not ext_groups_truncated
    truncated = (
        ext_omitted > 0
        or cat_omitted > 0
        or largest_omitted > 0
        or empty_files_omitted > 0
        or empty_dirs_omitted > 0
        or ext_groups_truncated
        or len(skipped_sorted) > len(skipped_json)
        or len(indeterminate_all) > len(indeterminate_shown)
    )

    warnings = list(traversal.warnings)
    limitations = list(traversal.limitations)
    if ext_groups_truncated:
        msg_ext = (
            f"Extension group count reached bounded aggregation limit ({max_groups}); "
            f"{untracked_ext_files} file(s) fell outside tracked extension groups."
        )
        warnings.append(msg_ext)
        limitations.append(msg_ext)
    if (
        ext_omitted > 0
        or cat_omitted > 0
        or largest_omitted > 0
        or empty_files_omitted > 0
        or empty_dirs_omitted > 0
    ):
        warnings.append(
            f"Displayed report details truncated to top {top} entries per section."
        )
    if unknown_empty_dirs:
        msg_emp = (
            f"Directory emptiness could not be verified for "
            f"{len(unknown_empty_dirs)} directory/directories."
        )
        limitations.append(msg_emp)
    if unavailable_mtime_files:
        limitations.append(
            f"Modification timestamp was unavailable for "
            f"{len(unavailable_mtime_files)} file(s)."
        )
    if not traversal.complete and traversal.incomplete_reason:
        limitations.append(traversal.incomplete_reason)

    safe_root = _safe(str(traversal.root), policy)
    safe_root_name = _safe(traversal.root.name or str(traversal.root), policy)

    def _file_item(e: Entry) -> dict[str, object]:
        return {
            "path": _safe(e.path, policy),
            "size": e.size,
            "human_size": format_byte_size(e.size),
            "modified": (
                datetime.fromtimestamp(e.modified, UTC).isoformat()
                if e.modified > 0
                else None
            ),
            "extension": e.extension.casefold() if e.extension else None,
            "category": e.category,
        }

    ext_dist = _dist_list([(k, v[0], v[1]) for k, v in shown_ext], total_bytes, policy)
    cat_dist = _dist_list([(k, v[0], v[1]) for k, v in shown_cat], total_bytes, policy)
    sb_dist = _dist_list(ordered_sb, total_bytes, policy)
    mb_dist = _dist_list(ordered_mb, total_bytes, policy)

    filters_dict: dict[str, object] = {
        "recursive": options.recursive,
        "depth": options.depth,
        "top": top,
        "include": list(options.include),
        "exclude": list(options.exclude),
        "include_hidden": options.include_hidden,
        "use_gitignore": options.use_gitignore,
        "default_excludes": options.default_excludes,
    }
    report_data_pairs: list[tuple[str, object]] = [
        (
            "target",
            {
                "path": safe_root,
                "name": safe_root_name,
                "type": "directory",
                "recursive": options.recursive,
                "depth": options.depth,
            },
        ),
        ("reference_time", ref_dt.isoformat()),
        ("filters", filters_dict),
        ("top", top),
        ("discovered_entries", discovered_entries),
        ("eligible_entries", eligible_entries),
        ("files", len(files)),
        ("directories", len(dirs)),
        ("total_bytes", total_bytes),
        ("human_total_size", format_byte_size(total_bytes)),
        ("denominator_zero", total_bytes == 0),
        (
            "largest_file",
            _file_item(largest_entry) if largest_entry is not None else None,
        ),
        (
            "largest_files",
            {
                "total": len(files),
                "returned": len(largest_sorted),
                "omitted": largest_omitted,
                "items": [_file_item(e) for e in largest_sorted],
            },
        ),
        (
            "extensions",
            {
                "total_groups": None if ext_groups_truncated else len(sorted_ext),
                "tracked_groups": len(sorted_ext),
                "returned": len(shown_ext),
                "omitted": ext_omitted,
                "groups_truncated": ext_groups_truncated,
                "untracked_files": untracked_ext_files,
                "items": ext_dist,
            },
        ),
        (
            "categories",
            {
                "total_groups": len(sorted_cat),
                "returned": len(shown_cat),
                "omitted": cat_omitted,
                "items": cat_dist,
            },
        ),
        ("size_buckets", sb_dist),
        ("modified_distribution", mb_dist),
        (
            "empty_files",
            {
                "total": len(empty_files_sorted),
                "returned": len(shown_empty_files),
                "omitted": empty_files_omitted,
                "items": [_file_item(e) for e in shown_empty_files],
            },
        ),
        (
            "empty_directories",
            {
                "confirmed_total": len(confirmed_empty_dirs),
                "unknown_emptiness_total": len(unknown_empty_dirs),
                "returned": len(shown_empty_dirs),
                "omitted": empty_dirs_omitted,
                "items": [
                    {
                        "path": _safe(d.path, policy),
                        "modified": (
                            datetime.fromtimestamp(d.modified, UTC).isoformat()
                            if d.modified > 0
                            else None
                        ),
                    }
                    for d in shown_empty_dirs
                ],
            },
        ),
        ("skipped_count", len(skipped_sorted)),
        ("skipped_counts", skipped_counts),
        ("skipped", skipped_json),
        ("indeterminate_count", len(indeterminate_all)),
        ("indeterminate", indeterminate_shown),
        ("depth_truncated", traversal.depth_truncated),
        ("truncated", truncated),
        ("metadata_only", True),
        ("complete", overall_complete),
    ]

    summary_dict: dict[str, object] = {
        "Target": safe_root,
        "Files": len(files),
        "Directories": len(dirs),
        "Total bytes": f"{total_bytes} ({format_byte_size(total_bytes)})",
        "Extensions": (
            f"{len(sorted_ext)}+" if ext_groups_truncated else len(sorted_ext)
        ),
        "Categories": len(sorted_cat),
        "Empty files": len(empty_files_sorted),
        "Confirmed empty dirs": len(confirmed_empty_dirs),
        "Unknown emptiness": len(unknown_empty_dirs),
        "Skipped": len(skipped_sorted),
        "Indeterminate": len(indeterminate_all),
        "Truncated": truncated,
        "Complete": overall_complete,
    }

    sections_list: list[tuple[str, tuple[str, ...]]] = []
    if ext_dist:
        sections_list.append(
            (
                "EXTENSIONS",
                tuple(
                    f"{row['name']}: {row['bytes']} bytes ({row['files']} files"
                    + (
                        f", {row['percentage']:.1f}%)"
                        if isinstance(row["percentage"], float)
                        else ", N/A)"
                    )
                    for row in ext_dist
                ),
            )
        )
    if cat_dist:
        sections_list.append(
            (
                "CATEGORIES",
                tuple(
                    f"{row['name']}: {row['bytes']} bytes ({row['files']} files"
                    + (
                        f", {row['percentage']:.1f}%)"
                        if isinstance(row["percentage"], float)
                        else ", N/A)"
                    )
                    for row in cat_dist
                ),
            )
        )
    if sb_dist:
        sections_list.append(
            (
                "SIZE BUCKETS",
                tuple(
                    f"{row['name']}: {row['bytes']} bytes ({row['files']} files)"
                    for row in sb_dist
                ),
            )
        )
    if mb_dist:
        sections_list.append(
            (
                "MODIFIED DISTRIBUTION",
                tuple(
                    f"{row['name']}: {row['files']} files ({row['bytes']} bytes)"
                    for row in mb_dist
                ),
            )
        )
    if largest_sorted:
        sections_list.append(
            (
                "LARGEST FILES",
                tuple(
                    f"{e.size} bytes  {_safe(e.path, policy)}" for e in largest_sorted
                ),
            )
        )
    if shown_empty_files:
        sections_list.append(
            (
                "EMPTY FILES",
                tuple(_safe(e.path, policy) for e in shown_empty_files),
            )
        )
    if shown_empty_dirs:
        sections_list.append(
            (
                "EMPTY DIRECTORIES",
                tuple(_safe(d.path, policy) for d in shown_empty_dirs),
            )
        )

    incomplete_code: ExitCode | None = (
        traversal.incomplete_code
        if not traversal.complete
        else (ExitCode.SAFETY_REFUSAL if ext_groups_truncated else None)
    )
    incomplete_kind: str | None = (
        traversal.incomplete_kind
        if not traversal.complete
        else ("limit-exceeded" if ext_groups_truncated else None)
    )

    exported = False
    preview_export = False
    outputs: tuple[str, ...] = ()
    notes: list[str] = []

    if output_facts is not None:
        safe_out = _safe(str(output_facts.path), policy)
        export_doc: dict[str, object] = {
            "schema_version": "1.0",
            "report_type": "filesystem-inventory-report",
            "command_id": ctx.command_id,
            "complete": overall_complete,
            "status": "complete" if overall_complete else "incomplete",
            "warnings": [_safe(w, policy) for w in sorted(set(warnings))],
            "limitations": [_safe(lim, policy) for lim in sorted(set(limitations))],
            "skipped": skipped_json,
            "report": dict(report_data_pairs),
        }
        payload_bytes = (
            json.dumps(export_doc, ensure_ascii=False, indent=2) + "\n"
        ).encode("utf-8")

        if ctx.mode == Mode.PREVIEW:
            try:
                ctx.budget.charge("output_bytes", len(payload_bytes))
                if directory(output_facts.path.parent) != output_facts.parents:
                    raise Refused("parent changed")
                if output_facts.path.exists() or output_facts.path.is_symlink():
                    raise Refused("collision")
            except Refused as exc:
                return _failure_from_text_err(ctx, map_refused(exc))
            preview_export = True
            outputs = (safe_out,)
            notes.append("Dry-run preview only. No file was created.")
        else:
            out_ctx = replace(ctx, root=scope_root(ctx, output_facts.path))
            try:
                permit = authorize(out_ctx, Plan(Effect.CREATE, output_facts.path))
            except Refused as exc:
                return _failure_from_text_err(ctx, map_refused(exc))
            if permit is None:
                return _failure(
                    ctx,
                    ExitCode.SAFETY_REFUSAL,
                    "unsafe-path",
                    "Output creation is not authorized in current mode.",
                )
            create_res = create_new(
                permit, output_facts, payload_bytes, private=True, conflict="abort"
            )
            create_code = resolve_exit(create_res)
            if create_res.interrupted or create_code == ExitCode.USER_INTERRUPTED:
                return replace(
                    create_res,
                    command_id=ctx.command_id,
                    message="Report export interrupted by user.",
                )
            if create_code != ExitCode.SUCCESS:
                err_msg = (
                    "Report export exceeded output byte budget or failed safety checks."
                    if create_code == ExitCode.SAFETY_REFUSAL
                    else "Failed to write JSON report output file."
                )
                return CommandResult(
                    ctx.command_id,
                    results=create_res.results,
                    errors=create_res.errors,
                    warnings=tuple(_safe(w, policy) for w in warnings),
                    skipped=skipped_sorted[:25],
                    limitations=tuple(_safe(lim, policy) for lim in limitations),
                    message=err_msg,
                )
            exported = True
            outputs = (safe_out,)
            report_data_pairs.extend(
                [
                    ("output", safe_out),
                    ("exported", True),
                    ("export_bytes", len(payload_bytes)),
                ]
            )
            summary_dict["Output"] = safe_out
            summary_dict["Export bytes"] = len(payload_bytes)
            notes.append("Target filesystem contents were not modified.")

    outcomes_list: list[Outcome] = [
        Outcome(
            0,
            "inventory",
            "read",
            ("inspected",) if overall_complete else ("partial",),
        )
    ]
    if preview_export:
        outcomes_list.append(Outcome(1, "output", "planned"))
    elif exported:
        outcomes_list.append(Outcome(1, "output", "committed", ("created",)))

    errors: tuple[Cause, ...] = (
        (
            Cause(
                1,
                0,
                incomplete_code or ExitCode.INPUT_ERROR,
                incomplete_kind or "incomplete-scan",
            ),
        )
        if not overall_complete and incomplete_code is not None
        else ()
    )
    msg = (
        "Filesystem report complete."
        if overall_complete
        else "Filesystem report incomplete."
    )
    if exported:
        msg = (
            "Filesystem report exported."
            if overall_complete
            else "Incomplete filesystem report exported."
        )
    elif preview_export:
        msg = "Filesystem report export preview complete."

    return CommandResult(
        ctx.command_id,
        results=tuple(outcomes_list),
        errors=errors,
        warnings=tuple(_safe(w, policy) for w in warnings),
        skipped=tuple((_safe(k, policy), r) for k, r in skipped_sorted[:25]),
        limitations=tuple(_safe(lim, policy) for lim in limitations),
        outputs=outputs,
        notes=tuple(notes),
        message=msg,
        summary_items=tuple((k, str(v)) for k, v in summary_dict.items()),
        sections=tuple(sections_list),
        data=tuple(report_data_pairs),
        preview=preview_export,
    )
