"""Read-only, deterministic filesystem inventory operations."""

from __future__ import annotations

import heapq
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from fnmatch import fnmatch, fnmatchcase
from pathlib import Path

from ustaad.core.contracts import (
    Cause,
    CommandResult,
    ExecutionContext,
    Outcome,
)
from ustaad.core.hashing import DEFAULT_HASH_ALGORITHM
from ustaad.core.protection import RedactionPolicy, sanitize_diagnostic_text
from ustaad.core.transactions import TransactionJournalStore, run_undo_command
from ustaad.core.traversal import (
    TraversalFailure,
    TraversalOptions,
    TraversalResult,
    traverse_read_only,
)
from ustaad.exit_codes import ExitCode
from ustaad.utilities.files._checksum import run_checksum_command
from ustaad.utilities.files._diff import run_diff_command
from ustaad.utilities.files._duplicates import (
    DEFAULT_DUPLICATES_MIN_SIZE,
    DEFAULT_DUPLICATES_TOP,
    run_duplicates_command,
)
from ustaad.utilities.files._inspect import run_inspect_command
from ustaad.utilities.files._manifest import run_manifest_command
from ustaad.utilities.files._organize import run_organize_command
from ustaad.utilities.files._rename import run_rename_command
from ustaad.utilities.files._report import DEFAULT_REPORT_TOP, run_report_command
from ustaad.utilities.files._validate import run_validate_command

MAX_ENTRIES = 100_000
MAX_SIZE_GROUPS = 10_000
DEFAULT_LARGE_MIN_BYTES = 10 * 1024 * 1024
DEFAULT_LARGE_TOP = 20
DEFAULT_SIZE_TOP = 100
DEFAULT_EXCLUDES = frozenset({".git", ".venv", "__pycache__", ".ustaad"})
_FIND_SORTS = frozenset({"path", "name", "size", "modified"})
_FIND_KINDS = {
    "any": "any",
    "file": "file",
    "directory": "directory",
    "dir": "directory",
}
_SIZE_GROUPS = frozenset({"directory", "extension", "category", "bucket"})


@dataclass(frozen=True)
class InventoryOptions:
    recursive: bool = False
    depth: int | None = None
    include: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()
    extensions: tuple[str, ...] = ()
    include_hidden: bool = False
    default_excludes: bool = True
    limit: int = 100
    names: tuple[str, ...] = ()
    case_sensitive: bool = False
    sort: str = "path"
    descending: bool = False
    modified_within: float | None = None
    modified_before: datetime | None = None
    modified_after: datetime | None = None
    created_within: float | None = None
    use_gitignore: bool = True


@dataclass(frozen=True)
class Entry:
    path: str
    absolute: Path
    kind: str
    size: int
    modified: float
    created: float | None
    extension: str
    category: str
    identity: tuple[int, int] | None
    link: bool = False
    empty: bool | None = None


@dataclass(frozen=True)
class _LargeHeapItem:
    size: int
    path: str
    entry: Entry

    def __lt__(self, other: _LargeHeapItem) -> bool:
        if self.size != other.size:
            return self.size < other.size
        return self.path > other.path


def parse_size(value: str) -> int:
    match = re.fullmatch(
        r"\s*(\d+(?:\.\d+)?)\s*(B|KB|MB|GB|TB|KiB|MiB|GiB|TiB)?\s*", value, re.I
    )
    if not match:
        raise ValueError("invalid size expression")
    try:
        number = Decimal(match.group(1))
    except InvalidOperation as exc:
        raise ValueError("invalid size expression") from exc
    unit = match.group(2) or "B"
    multiplier = (
        1024 ** ("b", "kib", "mib", "gib", "tib").index(unit.casefold())
        if unit.casefold() in {"b", "kib", "mib", "gib", "tib"}
        else 1000 ** ("b", "kb", "mb", "gb", "tb").index(unit.casefold())
    )
    result = number * multiplier
    if result != result.to_integral_value() or result < 0 or result > (1 << 63) - 1:
        raise ValueError("size is not an exact byte count")
    return int(result)


def parse_duration(value: str) -> float:
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([smhdw])\s*", value, re.I)
    if not match:
        raise ValueError("invalid duration; use s, m, h, d or w")
    amount = float(match.group(1))
    factor = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}[
        match.group(2).casefold()
    ]
    seconds = amount * factor
    if not 0 < seconds <= 3155760000:
        raise ValueError("duration is outside the supported range")
    return seconds


def parse_timestamp(value: str) -> datetime:
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(
            "timestamp must be ISO 8601 with an explicit timezone"
        ) from exc
    if result.tzinfo is None:
        raise ValueError("timestamp must include an explicit timezone")
    return result.astimezone(UTC)


def _category(path: str) -> str:
    ext = Path(path).suffix.casefold()
    if ext in {
        ".py",
        ".pyi",
        ".js",
        ".jsx",
        ".ts",
        ".tsx",
        ".java",
        ".kt",
        ".kts",
        ".swift",
        ".rs",
        ".go",
        ".c",
        ".h",
        ".cpp",
        ".hpp",
        ".cc",
        ".cs",
        ".rb",
        ".php",
        ".dart",
        ".lua",
        ".sh",
        ".bash",
        ".zsh",
        ".ps1",
        ".psm1",
        ".sql",
        ".html",
        ".htm",
        ".css",
        ".scss",
    }:
        return "source"
    if ext in {
        ".txt",
        ".md",
        ".markdown",
        ".rst",
        ".pdf",
        ".doc",
        ".docx",
        ".odt",
        ".rtf",
    }:
        return "document"
    if ext in {
        ".jpg",
        ".jpeg",
        ".png",
        ".gif",
        ".webp",
        ".svg",
        ".bmp",
        ".ico",
        ".tiff",
        ".tif",
        ".heic",
    }:
        return "image"
    if ext in {".mp3", ".wav", ".flac", ".aac", ".ogg", ".m4a", ".opus", ".wma"}:
        return "audio"
    if ext in {".mp4", ".mkv", ".avi", ".mov", ".webm", ".wmv", ".flv", ".m4v"}:
        return "video"
    if ext in {".zip", ".gz", ".bz2", ".xz", ".7z", ".tar", ".tgz", ".rar", ".zst"}:
        return "archive"
    if ext in {
        ".json",
        ".toml",
        ".yaml",
        ".yml",
        ".xml",
        ".ini",
        ".cfg",
        ".conf",
        ".env",
        ".csv",
        ".tsv",
        ".properties",
    }:
        return "data"
    if ext in {
        ".exe",
        ".dll",
        ".so",
        ".dylib",
        ".bin",
        ".msi",
        ".bat",
        ".cmd",
        ".com",
        ".appimage",
        ".whl",
    }:
        return "executable"
    return "other"


def _bucket_name(size: int) -> str:
    if size == 0:
        return "Empty"
    if size < 1024:
        return "Tiny"
    if size < 1024**2:
        return "Small"
    if size < 10 * 1024**2:
        return "Medium"
    if size < 100 * 1024**2:
        return "Large"
    if size < 1024**3:
        return "Very large"
    return "Huge"


def _safe_diag(value: str, policy: RedactionPolicy) -> str:
    return sanitize_diagnostic_text(value, policy)


def _failure_result(
    ctx: ExecutionContext,
    code: ExitCode,
    kind: str,
    message: str,
    note: str | None = None,
) -> CommandResult:
    notes = (_safe_diag(note, ctx.diagnostics),) if note else ()
    return CommandResult(
        ctx.command_id,
        errors=(Cause(0, 0, code, kind),),
        message=_safe_diag(message, ctx.diagnostics),
        notes=notes,
    )


def _traverse_inventory(
    target: str | Path,
    options: InventoryOptions = InventoryOptions(),
    ctx: ExecutionContext | None = None,
) -> tuple[TraversalResult, tuple[Entry, ...], tuple[tuple[str, str], ...]]:
    if ctx is None:
        raise PermissionError("filesystem execution context is required")
    if options.depth is not None and options.depth < 0:
        raise ValueError("depth cannot be negative")
    traversal = traverse_read_only(
        str(target),
        ctx,
        TraversalOptions(
            include=options.include,
            exclude=options.exclude,
            use_default_excludes=options.default_excludes,
            use_gitignore=options.use_gitignore,
            include_hidden=options.include_hidden,
            max_depth=1 if not options.recursive else options.depth,
        ),
    )
    ext = {
        x.casefold() if x.startswith(".") else "." + x.casefold()
        for x in options.extensions
    }
    safe_entries = tuple(
        Entry(
            item.rel_path,
            item.path,
            "directory" if item.is_dir else "file",
            item.size,
            item.mtime_ns / 1_000_000_000,
            (item.created_ns / 1_000_000_000) if item.created_ns is not None else None,
            item.path.suffix,
            _category(item.rel_path),
            item.object_id,
            empty=item.is_empty,
        )
        for item in traversal.entries
        if (not ext or item.is_dir or item.path.suffix.casefold() in ext)
        and (
            not options.names
            or any(
                (
                    fnmatchcase(item.name, pat)
                    if options.case_sensitive
                    else fnmatch(item.name.casefold(), pat.casefold())
                )
                for pat in options.names
            )
        )
    )
    return (
        traversal,
        safe_entries,
        tuple((item.rel_path, item.reason) for item in traversal.skipped),
    )


def build_inventory(
    target: str | Path,
    options: InventoryOptions = InventoryOptions(),
    ctx: ExecutionContext | None = None,
) -> tuple[tuple[Entry, ...], tuple[tuple[str, str], ...], bool]:
    traversal, safe_entries, skipped = _traverse_inventory(target, options, ctx)
    return safe_entries, skipped, traversal.complete


def _result(
    ctx: ExecutionContext,
    message: str,
    summary: dict[str, object],
    findings: tuple[tuple[str, tuple[str, ...]], ...] = (),
    *,
    data: tuple[tuple[str, object], ...] = (),
    skipped: tuple[tuple[str, str], ...] = (),
    warnings: tuple[str, ...] = (),
    limitations: tuple[str, ...] = (),
    complete: bool = True,
    has_progress: bool = True,
    incomplete_code: ExitCode | None = None,
    incomplete_kind: str | None = None,
) -> CommandResult:
    sections = tuple((name, tuple(values)) for name, values in findings)
    outcomes = (
        (Outcome(0, "inventory", "read", ("inspected",) if complete else ("partial",)),)
        if (complete or has_progress)
        else ()
    )
    errors: tuple[Cause, ...] = (
        (
            Cause(
                1,
                0,
                incomplete_code or ExitCode.INPUT_ERROR,
                incomplete_kind or "incomplete-scan",
            ),
        )
        if not complete and incomplete_code is not None
        else ()
    )
    return CommandResult(
        ctx.command_id,
        results=outcomes,
        errors=errors,
        warnings=warnings,
        skipped=skipped,
        limitations=limitations,
        message=message,
        summary_items=tuple((str(k), str(v)) for k, v in summary.items()),
        sections=sections,
        data=data,
    )


def run_find(
    ctx: ExecutionContext,
    target: str,
    options: InventoryOptions,
    *,
    kind: str = "any",
    min_size: int | None = None,
    max_size: int | None = None,
    empty: bool = False,
    reference_time: datetime | None = None,
) -> CommandResult:
    try:
        normalized_kind = _FIND_KINDS.get(kind.casefold())
        if normalized_kind is None:
            raise ValueError(
                f"Unsupported type filter '{kind}'. Expected: any, file, or directory."
            )
        if options.sort not in _FIND_SORTS:
            raise ValueError(
                f"Unsupported sort key '{options.sort}'. "
                "Expected: path, name, size, or modified."
            )
        if options.limit < 0:
            raise ValueError("limit cannot be negative")
        if min_size is not None and min_size < 0:
            raise ValueError("minimum size cannot be negative")
        if max_size is not None and max_size < 0:
            raise ValueError("maximum size cannot be negative")
        if min_size is not None and max_size is not None and min_size > max_size:
            raise ValueError("minimum size cannot exceed maximum size")
        if (
            options.modified_after is not None
            and options.modified_before is not None
            and options.modified_after > options.modified_before
        ):
            raise ValueError("modified_after cannot be later than modified_before")
        traversal, entries, skipped = _traverse_inventory(target, options, ctx)
    except ValueError as exc:
        return _failure_result(ctx, ExitCode.USAGE_ERROR, "invalid-option", str(exc))
    except TraversalFailure as exc:
        return _failure_result(ctx, exc.code, exc.kind, exc.message, exc.note)

    ref_dt = (
        reference_time.astimezone(UTC)
        if reference_time is not None
        else datetime.now(UTC)
    )
    reference = ref_dt.timestamp()
    after_ts = (
        options.modified_after.timestamp()
        if options.modified_after is not None
        else None
    )
    before_ts = (
        options.modified_before.timestamp()
        if options.modified_before is not None
        else None
    )

    matches_list: list[Entry] = []
    eligible_entries = 0
    indeterminate: list[tuple[str, str]] = []
    created_unavailable = 0
    unknown_emptiness = 0

    for e in entries:
        if normalized_kind != "any" and e.kind != normalized_kind:
            continue
        eligible_entries += 1
        if min_size is not None or max_size is not None:
            if e.kind != "file":
                continue
            if min_size is not None and e.size < min_size:
                continue
            if max_size is not None and e.size > max_size:
                continue
        if (
            options.modified_within is not None
            and e.modified < reference - options.modified_within
        ):
            continue
        if before_ts is not None and e.modified > before_ts:
            continue
        if after_ts is not None and e.modified < after_ts:
            continue
        if options.created_within is not None:
            if e.created is None:
                created_unavailable += 1
                indeterminate.append((e.path, "unavailable-creation-time"))
                continue
            if e.created < reference - options.created_within:
                continue
        if empty:
            if e.kind == "file":
                if e.size != 0:
                    continue
            else:
                if e.empty is None:
                    unknown_emptiness += 1
                    indeterminate.append((e.path, "unknown-emptiness"))
                    continue
                if not e.empty:
                    continue
        matches_list.append(e)

    def _sort_key(e: Entry) -> tuple[object, ...]:
        if options.sort == "name":
            return (Path(e.path).name.casefold(), e.path)
        if options.sort == "size":
            return (e.size, e.path)
        if options.sort == "modified":
            return (e.modified, e.path)
        return (e.path,)

    matches_all = sorted(matches_list, key=_sort_key, reverse=options.descending)
    matches = matches_all[: options.limit]
    total_matched_bytes = sum(e.size for e in matches_all if e.kind == "file")
    overall_complete = traversal.complete and unknown_emptiness == 0
    truncated = len(matches) < len(matches_all)

    warnings = list(traversal.warnings)
    limitations = list(traversal.limitations)
    if created_unavailable:
        msg_cr = (
            f"Creation time metadata was unavailable for {created_unavailable} "
            "entry/entries; excluded from --created-within matches."
        )
        warnings.append(msg_cr)
        limitations.append(msg_cr)
    if unknown_emptiness:
        msg_emp = (
            f"Directory emptiness could not be verified for {unknown_emptiness} "
            "directory/directories; excluded from --empty matches."
        )
        warnings.append(msg_emp)
        limitations.append(msg_emp)
    if not traversal.complete and traversal.incomplete_reason:
        limitations.append(traversal.incomplete_reason)

    skipped_counts = dict(sorted(traversal.excluded_counts.items()))
    for k, v in traversal.error_counts.items():
        skipped_counts[k] = skipped_counts.get(k, 0) + v

    item_dicts = [
        {
            "path": _safe_diag(e.path, ctx.diagnostics),
            "type": e.kind,
            "size": e.size,
            "modified": datetime.fromtimestamp(e.modified, UTC).isoformat(),
            "created": (
                datetime.fromtimestamp(e.created, UTC).isoformat()
                if e.created is not None
                else None
            ),
            "extension": e.extension or None,
            "category": e.category,
            **(
                {"empty": (e.size == 0 if e.kind == "file" else e.empty)}
                if empty
                else {}
            ),
        }
        for e in matches
    ]
    data: tuple[tuple[str, object], ...] = (
        ("target", _safe_diag(str(traversal.root), ctx.diagnostics)),
        ("reference_time", ref_dt.isoformat()),
        (
            "filters",
            {
                "recursive": options.recursive,
                "depth": options.depth,
                "type": normalized_kind,
                "extensions": list(options.extensions),
                "names": list(options.names),
                "case_sensitive": options.case_sensitive,
                "include": list(options.include),
                "exclude": list(options.exclude),
                "include_hidden": options.include_hidden,
                "default_excludes": options.default_excludes,
                "min_size": min_size,
                "max_size": max_size,
                "empty": empty,
                "modified_within_seconds": options.modified_within,
                "modified_before": (
                    options.modified_before.isoformat()
                    if options.modified_before is not None
                    else None
                ),
                "modified_after": (
                    options.modified_after.isoformat()
                    if options.modified_after is not None
                    else None
                ),
                "created_within_seconds": options.created_within,
                "limit": options.limit,
            },
        ),
        ("sort", options.sort),
        ("descending", options.descending),
        ("discovered_entries", len(entries)),
        ("eligible_entries", eligible_entries),
        ("matched_entries", len(matches_all)),
        ("returned_entries", len(matches)),
        ("omitted_entries", len(matches_all) - len(matches)),
        ("total_matched_bytes", total_matched_bytes),
        ("truncated", truncated),
        ("skipped_count", len(skipped)),
        ("indeterminate_count", len(indeterminate)),
        ("created_metadata_unavailable", created_unavailable),
        ("unknown_emptiness_count", unknown_emptiness),
        ("complete", overall_complete),
        ("items", item_dicts),
        (
            "indeterminate",
            [
                {"path": _safe_diag(p, ctx.diagnostics), "reason": r}
                for p, r in indeterminate[:100]
            ],
        ),
        ("skipped_counts", skipped_counts),
    )
    match_lines = tuple(
        f"{_safe_diag(e.path, ctx.diagnostics)} ({e.kind}, {e.size} bytes)"
        for e in matches
    )
    sections: tuple[tuple[str, tuple[str, ...]], ...] = (
        (("MATCHES", match_lines),) if match_lines else ()
    )
    return _result(
        ctx,
        "File search complete." if overall_complete else "File search incomplete.",
        {
            "Target": _safe_diag(str(traversal.root), ctx.diagnostics),
            "Discovered": len(entries),
            "Matched": len(matches_all),
            "Returned": len(matches),
            "Omitted": len(matches_all) - len(matches),
            "Truncated": truncated,
            "Skipped": len(skipped),
            "Indeterminate": len(indeterminate),
            "Complete": overall_complete,
        },
        sections,
        data=data,
        skipped=skipped[:25],
        warnings=tuple(warnings),
        limitations=tuple(limitations),
        complete=overall_complete,
        has_progress=len(entries) > 0 or traversal.directories_visited > 0,
        incomplete_code=traversal.incomplete_code if not traversal.complete else None,
        incomplete_kind=traversal.incomplete_kind if not traversal.complete else None,
    )


def run_large(
    ctx: ExecutionContext,
    target: str,
    options: InventoryOptions,
    minimum: int = DEFAULT_LARGE_MIN_BYTES,
    top: int = DEFAULT_LARGE_TOP,
) -> CommandResult:
    try:
        if minimum < 0:
            raise ValueError("minimum size cannot be negative")
        if top < 0:
            raise ValueError("top cannot be negative")
        traversal, entries, skipped = _traverse_inventory(target, options, ctx)
    except ValueError as exc:
        return _failure_result(ctx, ExitCode.USAGE_ERROR, "invalid-option", str(exc))
    except TraversalFailure as exc:
        return _failure_result(ctx, exc.code, exc.kind, exc.message, exc.note)

    analyzed_files = 0
    total_analyzed_bytes = 0
    qualifying_files = 0
    qualifying_bytes = 0
    largest: Entry | None = None
    heap: list[_LargeHeapItem] = []

    for e in entries:
        if e.kind != "file":
            continue
        analyzed_files += 1
        total_analyzed_bytes += e.size
        if e.size < minimum:
            continue
        qualifying_files += 1
        qualifying_bytes += e.size
        if (
            largest is None
            or e.size > largest.size
            or (e.size == largest.size and e.path < largest.path)
        ):
            largest = e
        if top > 0:
            item = _LargeHeapItem(e.size, e.path, e)
            if len(heap) < top:
                heapq.heappush(heap, item)
            elif item > heap[0]:
                heapq.heapreplace(heap, item)

    shown = [x.entry for x in sorted(heap, key=lambda h: (-h.size, h.path))]
    omitted_files = qualifying_files - len(shown)
    truncated = omitted_files > 0

    warnings = list(traversal.warnings)
    if truncated:
        warnings.append(
            f"Displayed top {len(shown)} of {qualifying_files} qualifying files."
        )
    limitations = list(traversal.limitations)
    if not traversal.complete and traversal.incomplete_reason:
        limitations.append(traversal.incomplete_reason)

    skipped_counts = dict(sorted(traversal.excluded_counts.items()))
    for k, v in traversal.error_counts.items():
        skipped_counts[k] = skipped_counts.get(k, 0) + v

    def _entry_dict(e: Entry) -> dict[str, object]:
        return {
            "path": _safe_diag(e.path, ctx.diagnostics),
            "size": e.size,
            "modified": datetime.fromtimestamp(e.modified, UTC).isoformat(),
            "extension": e.extension or None,
            "category": e.category,
        }

    largest_label = (
        f"{_safe_diag(largest.path, ctx.diagnostics)} ({largest.size} bytes)"
        if largest is not None
        else "None"
    )
    data: tuple[tuple[str, object], ...] = (
        ("target", _safe_diag(str(traversal.root), ctx.diagnostics)),
        (
            "filters",
            {
                "recursive": options.recursive,
                "depth": options.depth,
                "extensions": list(options.extensions),
                "include": list(options.include),
                "exclude": list(options.exclude),
                "include_hidden": options.include_hidden,
                "default_excludes": options.default_excludes,
                "min_size_bytes": minimum,
                "top": top,
            },
        ),
        ("min_size_bytes", minimum),
        ("top", top),
        ("analyzed_files", analyzed_files),
        ("total_analyzed_bytes", total_analyzed_bytes),
        ("qualifying_files", qualifying_files),
        ("returned_files", len(shown)),
        ("omitted_files", omitted_files),
        ("qualifying_bytes", qualifying_bytes),
        ("skipped_count", len(skipped)),
        ("truncated", truncated),
        ("complete", traversal.complete),
        ("largest_file", _entry_dict(largest) if largest is not None else None),
        ("files", [_entry_dict(e) for e in shown]),
        ("skipped_counts", skipped_counts),
    )
    file_lines = tuple(
        f"{e.size} bytes  {_safe_diag(e.path, ctx.diagnostics)}" for e in shown
    )
    sections: tuple[tuple[str, tuple[str, ...]], ...] = (
        (("FILES", file_lines),) if file_lines else ()
    )
    return _result(
        ctx,
        "Large-file scan complete."
        if traversal.complete
        else "Large-file scan incomplete.",
        {
            "Target": _safe_diag(str(traversal.root), ctx.diagnostics),
            "Analyzed files": analyzed_files,
            "Minimum bytes": minimum,
            "Top limit": top,
            "Qualifying files": qualifying_files,
            "Returned files": len(shown),
            "Omitted files": omitted_files,
            "Qualifying bytes": qualifying_bytes,
            "Largest file": largest_label,
            "Truncated": truncated,
            "Complete": traversal.complete,
        },
        sections,
        data=data,
        skipped=skipped[:25],
        warnings=tuple(warnings),
        limitations=tuple(limitations),
        complete=traversal.complete,
        has_progress=analyzed_files > 0 or traversal.directories_visited > 0,
        incomplete_code=traversal.incomplete_code,
        incomplete_kind=traversal.incomplete_kind,
    )


def run_size(
    ctx: ExecutionContext,
    target: str,
    options: InventoryOptions,
    group: str = "directory",
    top: int = DEFAULT_SIZE_TOP,
    *,
    max_groups: int = MAX_SIZE_GROUPS,
) -> CommandResult:
    try:
        group_key = group.casefold()
        if group_key not in _SIZE_GROUPS:
            raise ValueError(
                f"Unsupported grouping '{group}'. "
                "Expected: directory, extension, category, or bucket."
            )
        if top < 0:
            raise ValueError("top cannot be negative")
        if max_groups < 1:
            raise ValueError("max_groups must be at least 1")
        traversal, entries, skipped = _traverse_inventory(target, options, ctx)
    except ValueError as exc:
        return _failure_result(ctx, ExitCode.USAGE_ERROR, "invalid-option", str(exc))
    except TraversalFailure as exc:
        return _failure_result(ctx, exc.code, exc.kind, exc.message, exc.note)

    groups: dict[str, list[int]] = {}
    total_files = 0
    total_bytes = 0
    untracked_files = 0
    groups_truncated = False

    for e in entries:
        if e.kind != "file":
            continue
        total_files += 1
        total_bytes += e.size
        if group_key == "directory":
            key = e.path.rsplit("/", 1)[0] if "/" in e.path else "."
        elif group_key == "extension":
            key = e.extension.casefold() if e.extension else "[none]"
        elif group_key == "category":
            key = e.category
        else:
            key = _bucket_name(e.size)

        agg = groups.get(key)
        if agg is None:
            if len(groups) >= max_groups:
                groups_truncated = True
                untracked_files += 1
                continue
            groups[key] = [1, e.size]
        else:
            agg[0] += 1
            agg[1] += e.size

    aggregation_complete = not groups_truncated
    overall_complete = traversal.complete and aggregation_complete
    sorted_groups = sorted(groups.items(), key=lambda x: (-x[1][1], -x[1][0], x[0]))
    ranked = sorted_groups[:top]
    tracked_groups = len(sorted_groups)
    total_groups = None if groups_truncated else tracked_groups
    returned_groups = len(ranked)
    omitted_groups = tracked_groups - returned_groups
    display_truncated = omitted_groups > 0
    denominator_zero = total_bytes == 0

    warnings = list(traversal.warnings)
    limitations = list(traversal.limitations)
    if groups_truncated:
        msg_agg = (
            f"Group count reached bounded aggregation limit ({max_groups}); "
            f"{untracked_files} file(s) fell outside tracked groups and exact "
            "distinct-group total is unknown."
        )
        warnings.append(msg_agg)
        limitations.append(msg_agg)
    elif display_truncated:
        warnings.append(f"Displayed top {returned_groups} of {tracked_groups} groups.")
    if not traversal.complete and traversal.incomplete_reason:
        limitations.append(traversal.incomplete_reason)

    skipped_counts = dict(sorted(traversal.excluded_counts.items()))
    for k, v in traversal.error_counts.items():
        skipped_counts[k] = skipped_counts.get(k, 0) + v

    group_dicts: list[dict[str, object]] = []
    group_lines: list[str] = []
    for name, (fcount, btotal) in ranked:
        pct: float | None = (btotal * 100.0) / total_bytes if total_bytes > 0 else None
        pct_str = f"{pct:5.1f}%" if pct is not None else "N/A"
        safe_name = _safe_diag(name, ctx.diagnostics)
        group_dicts.append(
            {
                "name": safe_name,
                "files": fcount,
                "bytes": btotal,
                "percentage": pct,
            }
        )
        group_lines.append(f"{safe_name}: {btotal} bytes ({fcount} files, {pct_str})")

    data: tuple[tuple[str, object], ...] = (
        ("target", _safe_diag(str(traversal.root), ctx.diagnostics)),
        (
            "filters",
            {
                "recursive": options.recursive,
                "depth": options.depth,
                "include": list(options.include),
                "exclude": list(options.exclude),
                "include_hidden": options.include_hidden,
                "default_excludes": options.default_excludes,
                "group_by": group_key,
                "top": top,
            },
        ),
        ("group_by", group_key),
        ("top", top),
        ("files", total_files),
        ("total_bytes", total_bytes),
        ("denominator_zero", denominator_zero),
        ("total_groups", total_groups),
        ("tracked_groups", tracked_groups),
        ("returned_groups", returned_groups),
        ("omitted_groups", omitted_groups),
        ("truncated", display_truncated or groups_truncated),
        ("aggregation_complete", aggregation_complete),
        ("groups_truncated", groups_truncated),
        ("untracked_files", untracked_files),
        ("skipped_count", len(skipped)),
        ("complete", overall_complete),
        ("groups", group_dicts),
        ("skipped_counts", skipped_counts),
    )
    sections: tuple[tuple[str, tuple[str, ...]], ...] = (
        (("GROUPS", tuple(group_lines)),) if group_lines else ()
    )
    groups_summary = f"{tracked_groups}+" if groups_truncated else str(tracked_groups)
    return _result(
        ctx,
        "Size analysis complete." if overall_complete else "Size analysis incomplete.",
        {
            "Target": _safe_diag(str(traversal.root), ctx.diagnostics),
            "Group by": group_key,
            "Files": total_files,
            "Total bytes": total_bytes,
            "Groups": groups_summary,
            "Returned groups": returned_groups,
            "Omitted groups": omitted_groups,
            "Aggregation complete": aggregation_complete,
            "Complete": overall_complete,
        },
        sections,
        data=data,
        skipped=skipped[:25],
        warnings=tuple(warnings),
        limitations=tuple(limitations),
        complete=overall_complete,
        has_progress=total_files > 0 or traversal.directories_visited > 0,
        incomplete_code=(
            traversal.incomplete_code
            if not traversal.complete
            else (ExitCode.SAFETY_REFUSAL if groups_truncated else None)
        ),
        incomplete_kind=(
            traversal.incomplete_kind
            if not traversal.complete
            else ("limit-exceeded" if groups_truncated else None)
        ),
    )


def run_inspect(
    ctx: ExecutionContext,
    target: str,
    *,
    hex_preview: bool | None = None,
    hex_bytes: int | None = None,
    checksum: bool = False,
    algorithm: str | None = None,
) -> CommandResult:
    return run_inspect_command(
        ctx,
        target,
        category_fn=_category,
        hex_preview=hex_preview,
        hex_bytes=hex_bytes,
        checksum=checksum,
        algorithm=algorithm,
    )


def run_report(
    ctx: ExecutionContext,
    target: str,
    options: InventoryOptions = InventoryOptions(),
    top: int = DEFAULT_REPORT_TOP,
    *,
    output: str | None = None,
    reference_time: datetime | None = None,
    max_groups: int = MAX_SIZE_GROUPS,
) -> CommandResult:
    return run_report_command(
        ctx,
        target,
        options,
        top,
        output=output,
        reference_time=reference_time,
        traverse_fn=_traverse_inventory,
        bucket_fn=_bucket_name,
        max_groups=max_groups,
    )


def run_diff(
    ctx: ExecutionContext,
    left: str,
    right: str,
    by: str = "metadata",
    options: InventoryOptions = InventoryOptions(),
    *,
    algorithm: str | None = None,
) -> CommandResult:
    return run_diff_command(
        ctx,
        left,
        right,
        by,
        recursive=options.recursive,
        depth=options.depth,
        include=options.include,
        exclude=options.exclude,
        include_hidden=options.include_hidden,
        use_gitignore=options.use_gitignore,
        default_excludes=options.default_excludes,
        limit=options.limit,
        algorithm=algorithm,
    )


def run_checksum(
    ctx: ExecutionContext | None,
    targets: tuple[str, ...] | list[str],
    *,
    algorithm: str = DEFAULT_HASH_ALGORITHM,
    verify: str | None = None,
) -> CommandResult:
    return run_checksum_command(
        ctx,
        targets,
        algorithm=algorithm,
        verify=verify,
    )


def run_manifest(
    ctx: ExecutionContext | None,
    target: str,
    options: InventoryOptions = InventoryOptions(recursive=True),
    *,
    create: bool = False,
    verify: str | None = None,
    output: str | None = None,
    algorithm: str | None = None,
    scope_override_requested: bool = False,
) -> CommandResult:
    return run_manifest_command(
        ctx,
        target,
        options,
        create=create,
        verify=verify,
        output=output,
        algorithm=algorithm,
        scope_override_requested=scope_override_requested,
        traverse_fn=_traverse_inventory,
    )


def run_duplicates(
    ctx: ExecutionContext | None,
    target: str,
    options: InventoryOptions = InventoryOptions(),
    *,
    min_size: int = DEFAULT_DUPLICATES_MIN_SIZE,
    top: int = DEFAULT_DUPLICATES_TOP,
) -> CommandResult:
    return run_duplicates_command(
        ctx,
        target,
        options,
        min_size=min_size,
        top=top,
        traverse_fn=_traverse_inventory,
    )


def run_validate(
    ctx: ExecutionContext,
    target: str,
    options: InventoryOptions = InventoryOptions(),
    profile: str = "portable",
    strict: bool = False,
    max_name_length: int | None = None,
    max_path_length: int | None = None,
) -> CommandResult:
    return run_validate_command(
        ctx,
        target,
        options,
        profile=profile,
        strict=strict,
        max_name_length=max_name_length,
        max_path_length=max_path_length,
        traverse_fn=_traverse_inventory,
    )


def run_organize(
    ctx: ExecutionContext | None,
    target: str,
    options: InventoryOptions = InventoryOptions(),
    *,
    by: str,
    dest: str | None = None,
    custom_maps: tuple[str, ...] = (),
    date_format: str = "day",
    on_conflict: str = "abort",
    journal_store: TransactionJournalStore | None = None,
) -> CommandResult:
    return run_organize_command(
        ctx,
        target,
        options,
        by=by,
        dest=dest,
        custom_maps=custom_maps,
        date_format=date_format,
        on_conflict=on_conflict,
        journal_store=journal_store,
        traverse_fn=_traverse_inventory,
    )


def run_rename(
    ctx: ExecutionContext | None,
    target: str,
    options: InventoryOptions = InventoryOptions(),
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
) -> CommandResult:
    return run_rename_command(
        ctx,
        target,
        options,
        prefix=prefix,
        suffix=suffix,
        find_text=find_text,
        replace_text=replace_text,
        lowercase=lowercase,
        uppercase=uppercase,
        remove_spaces=remove_spaces,
        replace_spaces=replace_spaces,
        number=number,
        start=start,
        pad=pad,
        new_ext=new_ext,
        journal_store=journal_store,
        traverse_fn=_traverse_inventory,
    )


def run_undo(
    ctx: ExecutionContext | None,
    *,
    list_transactions: bool = False,
    tx_id: str | None = None,
    last: bool = False,
    journal_store: TransactionJournalStore | None = None,
) -> CommandResult:
    return run_undo_command(
        ctx,
        list_transactions=list_transactions,
        tx_id=tx_id,
        last=last,
        journal_store=journal_store,
    )
