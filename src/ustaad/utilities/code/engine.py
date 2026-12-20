"""Core read-only analysis engines for all five Code Toolkit commands."""

from __future__ import annotations

import heapq
import re
import stat
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from ustaad.core import Effect
from ustaad.core.contracts import (
    Cause,
    CommandResult,
    ExecutionContext,
    Grants,
    Outcome,
)
from ustaad.core.limits import Refused
from ustaad.core.protection import RedactionPolicy, sanitize_terminal_text
from ustaad.core.traversal import (
    DEFAULT_EXCLUDED_DIRS,
    MANDATORY_EXCLUDED_DIRS,
    MAX_DIR_ENTRIES,
    TraversalEntry,
    TraversalFailure,
    TraversalOptions,
    TraversalResult,
    read_traversed_file_bounded,
    traverse_read_only,
)
from ustaad.exit_codes import ExitCode
from ustaad.utilities.code.classification import (
    MAX_SOURCE_FILE_BYTES,
    MAX_SOURCE_LINE_BYTES,
    SkippedSourceError,
    SourceClassification,
    classify_source_bytes,
)
from ustaad.utilities.code.languages import (
    LANGUAGES_BY_ID,
    CodeUsageError,
    LanguageSpec,
    detect_language,
    resolve_language_filters,
)
from ustaad.utilities.text._common import format_byte_size

DEFAULT_TOP_FILES = 10
MAX_TOP_FILES = 100
DEFAULT_TREE_DEPTH = 3
MAX_TREE_DEPTH = 32
MAX_TREE_DISPLAY_NODES = 2_000
DEFAULT_TODO_TAGS: tuple[str, ...] = ("TODO", "FIXME", "HACK", "XXX", "BUG")
DEFAULT_TODO_LIMIT = 100
MAX_TODO_LIMIT = 1_000
MAX_TODO_EXCERPT_CHARS = 160

_TAG_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,31}$")
_BEARER_RE = re.compile(r"(?i)(Bearer\s+)\S+")
_KV_SECRET_RE = re.compile(
    r"(?i)\b(password|passwd|secret|api[_-]?key|token)\s*([:=])\s*\S+"
)
_URL_CRED_RE = re.compile(r"(https?://)[^/\s:@]+:[^/\s@]+@")


def _redact_and_sanitize(text: str, policy: RedactionPolicy) -> str:
    """Redact credentials/secrets conservatively and sanitize terminal control chars."""
    cleaned = text
    for secret in policy.secrets:
        if secret:
            cleaned = cleaned.replace(secret, "[redacted]")
    cleaned = _BEARER_RE.sub(r"\1[redacted]", cleaned)
    cleaned = _KV_SECRET_RE.sub(r"\1\2[redacted]", cleaned)
    cleaned = _URL_CRED_RE.sub(r"\1[redacted]@", cleaned)
    return sanitize_terminal_text(cleaned)


def format_code_summary_value(value: object) -> str:
    """Format floats to <= 2 decimals in human summaries, keeping ints exact."""
    if isinstance(value, float):
        rounded = round(value, 2)
        if rounded == 0:
            return "0"
        return f"{rounded:.2f}".rstrip("0").rstrip(".")
    return str(value)


def normalize_todo_tags(tags: tuple[str, ...] | list[str]) -> tuple[str, ...]:
    """Validate and deduplicate requested TODO marker tags deterministically."""
    if not tags:
        return DEFAULT_TODO_TAGS
    seen: list[str] = []
    for raw in tags:
        cleaned = raw.strip().upper()
        if not cleaned or not _TAG_NAME_RE.fullmatch(cleaned):
            raise CodeUsageError(
                f"Invalid TODO tag '{raw}'. Tags must start with a letter and use "
                "alphanumeric, '-' or '_' characters (max 32)."
            )
        if cleaned not in seen:
            seen.append(cleaned)
    return tuple(seen)


@dataclass(frozen=True)
class CodeScanFilters:
    """Shared path and language filters across Code Toolkit commands."""

    languages: tuple[str, ...] = ()
    include: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()
    use_default_excludes: bool = True
    use_gitignore: bool = True
    include_hidden: bool = False

    def resolved_languages(self) -> frozenset[str]:
        return (
            resolve_language_filters(self.languages) if self.languages else frozenset()
        )

    def traversal_options(
        self,
        *,
        max_depth: int | None = None,
        dirs_only: bool = False,
    ) -> TraversalOptions:
        return TraversalOptions(
            include=self.include,
            exclude=self.exclude,
            use_default_excludes=self.use_default_excludes,
            use_gitignore=self.use_gitignore,
            include_hidden=self.include_hidden,
            max_depth=max_depth,
            dirs_only=dirs_only,
        )


@dataclass
class _LanguageAccumulator:
    spec: LanguageSpec
    files: int = 0
    physical_lines: int = 0
    code_lines: int = 0
    comment_lines: int = 0
    blank_lines: int = 0
    inline_comment_lines: int = 0
    source_bytes: int = 0


@dataclass(frozen=True)
class AnalyzedFileRecord:
    """Line metrics and language identity for a single analyzed source file."""

    rel_path: str
    language_id: str
    language_name: str
    physical_lines: int
    code_lines: int
    comment_lines: int
    blank_lines: int
    file_bytes: int


@dataclass
class _LargestHeapItem:
    metric: int
    rel_path: str
    record: AnalyzedFileRecord

    def __lt__(self, other: _LargestHeapItem) -> bool:
        # Min-heap evicts lowest metric; on ties evicts lexicographically larger path.
        if self.metric != other.metric:
            return self.metric < other.metric
        return self.rel_path > other.rel_path


@dataclass(frozen=True)
class TodoMatch:
    """Bounded, redacted task marker match extracted from a source comment."""

    rel_path: str
    line: int
    column: int
    language_id: str
    tag: str
    excerpt: str


@dataclass
class _ScannedAnalysis:
    traversal: TraversalResult
    lang_filter: frozenset[str]
    analyzed_files: int = 0
    empty_files: int = 0
    unknown_files: int = 0
    filtered_out_files: int = 0
    total_bytes: int = 0
    physical_lines: int = 0
    code_lines: int = 0
    comment_lines: int = 0
    blank_lines: int = 0
    inline_comment_lines: int = 0
    largest_file: AnalyzedFileRecord | None = None
    per_language: dict[str, _LanguageAccumulator] = field(
        default_factory=dict[str, _LanguageAccumulator]
    )
    skipped_categories: dict[str, int] = field(default_factory=dict[str, int])
    classification_methods: dict[str, int] = field(default_factory=dict[str, int])
    fallback_files: list[str] = field(default_factory=list[str])
    markup_config_present: bool = False
    incomplete: bool = False
    incomplete_code: ExitCode | None = None
    incomplete_kind: str | None = None
    incomplete_reason: str | None = None


def _bump(counts: dict[str, int], key: str) -> None:
    counts[key] = counts.get(key, 0) + 1


def _failure_result(
    ctx: ExecutionContext,
    code: ExitCode,
    kind: str,
    message: str,
    note: str | None = None,
) -> CommandResult:
    notes = (_redact_and_sanitize(note, ctx.diagnostics),) if note else ()
    return CommandResult(
        ctx.command_id,
        errors=(Cause(0, 0, code, kind),),
        message=_redact_and_sanitize(message, ctx.diagnostics),
        notes=notes,
    )


def _merge_traversal_skipped(
    scan: _ScannedAnalysis,
    policy: RedactionPolicy,
) -> tuple[dict[str, int], tuple[tuple[str, str], ...]]:
    """Separate excluded/skipped counts from analyzed counts."""
    counts: dict[str, int] = dict(scan.skipped_categories)
    if scan.unknown_files:
        counts["unknown"] = scan.unknown_files
    for k, v in scan.traversal.excluded_counts.items():
        counts[k] = counts.get(k, 0) + v
    for k, v in scan.traversal.error_counts.items():
        counts[k] = counts.get(k, 0) + v

    skipped_items: list[tuple[str, str]] = []
    for sk in scan.traversal.skipped[:25]:
        skipped_items.append((_redact_and_sanitize(sk.rel_path, policy), sk.reason))
    return dict(sorted(counts.items())), tuple(skipped_items)


def _build_limitations(scan: _ScannedAnalysis) -> list[str]:
    lims: list[str] = list(scan.traversal.limitations)
    if scan.fallback_files:
        lims.append(
            f"Python tokenizer could not parse {len(scan.fallback_files)} file(s); "
            "explicit conservative heuristic fallback applied."
        )
    if scan.markup_config_present:
        lims.append(
            "For markup and configuration languages, code_lines represents non-blank, "
            "non-comment content lines rather than executable statements."
        )
    if scan.incomplete and scan.incomplete_reason:
        lims.append(scan.incomplete_reason)
    return lims


def _scan_and_classify_sources(
    target: str,
    filters: CodeScanFilters,
    ctx: ExecutionContext,
    *,
    on_classified: object | None = None,
    largest_heap: list[_LargestHeapItem] | None = None,
    largest_metric: str = "lines",
    largest_top: int = 0,
    largest_min_lines: int = 0,
    qualifying_counter: list[int] | None = None,
    todo_tags: tuple[str, ...] = (),
    todo_limit: int = 0,
    todos_out: list[TodoMatch] | None = None,
    todo_tag_counts: dict[str, int] | None = None,
    todo_files_set: set[str] | None = None,
    todo_matched_counter: list[int] | None = None,
) -> _ScannedAnalysis:
    _ = on_classified
    lang_filter = filters.resolved_languages()
    traversal = traverse_read_only(
        target, ctx, filters.traversal_options(), require_directory=False
    )
    scan = _ScannedAnalysis(
        traversal=traversal,
        lang_filter=lang_filter,
        incomplete=not traversal.complete,
        incomplete_code=traversal.incomplete_code,
        incomplete_kind=traversal.incomplete_kind,
        incomplete_reason=traversal.incomplete_reason,
    )

    tag_re: re.Pattern[str] | None = None
    if todo_tags and todos_out is not None:
        alts = "|".join(re.escape(tag) for tag in todo_tags)
        tag_re = re.compile(
            rf"(?<![A-Za-z0-9_])({alts})(?:\s*\([^)\r\n]{{0,40}}\))?(?=\s*(?::|-|\s|$))"
        )

    for entry in traversal.entries:
        if entry.is_dir:
            continue
        try:
            ctx.budget.checkpoint()
        except Refused as exc:
            if traversal.is_file_target or scan.analyzed_files == 0:
                code = ExitCode.SAFETY_REFUSAL
                kind = "limit-exceeded"
                raise TraversalFailure(
                    code, kind, f"Scan stopped by resource limit ({exc})."
                ) from None
            scan.incomplete = True
            scan.incomplete_code = ExitCode.SAFETY_REFUSAL
            scan.incomplete_kind = "limit-exceeded"
            scan.incomplete_reason = f"Scan stopped early after reaching limit ({exc})."
            break
        lang = detect_language(entry.path)
        if lang is None:
            if traversal.is_file_target and lang_filter:
                scan.filtered_out_files += 1
            else:
                scan.unknown_files += 1
            continue
        if lang_filter and lang.canonical_id not in lang_filter:
            scan.filtered_out_files += 1
            continue

        try:
            raw = read_traversed_file_bounded(
                entry,
                ctx,
                max_file_bytes=MAX_SOURCE_FILE_BYTES,
            )
            classified = classify_source_bytes(
                raw, lang, max_line_bytes=MAX_SOURCE_LINE_BYTES
            )
        except TraversalFailure as exc:
            if traversal.is_file_target:
                raise
            if (
                exc.kind == "limit-exceeded"
                and entry.size > ctx.budget.limits.input_bytes
            ):
                scan.incomplete = True
                scan.incomplete_code = exc.code
                scan.incomplete_kind = exc.kind
                scan.incomplete_reason = exc.message
                break
            _bump(scan.skipped_categories, "size_limit")
            continue
        except Refused as exc:
            if traversal.is_file_target or (
                scan.analyzed_files == 0 and traversal.directories_visited <= 1
            ):
                reason = str(exc)
                kind = (
                    "limit-exceeded"
                    if reason in {"input_bytes", "files", "depth", "deadline"}
                    else "unsafe-path"
                )
                raise TraversalFailure(
                    ExitCode.SAFETY_REFUSAL,
                    kind,
                    f"Scan stopped by safety or resource limit ({reason}).",
                ) from None
            scan.incomplete = True
            reason = str(exc)
            scan.incomplete_code = ExitCode.SAFETY_REFUSAL
            scan.incomplete_kind = (
                "limit-exceeded"
                if reason in {"input_bytes", "files", "depth", "deadline"}
                else "unsafe-path"
            )
            scan.incomplete_reason = (
                f"Scan stopped early after reaching limit ({reason})."
            )
            break
        except (FileNotFoundError, PermissionError, OSError):
            if traversal.is_file_target:
                raise TraversalFailure(
                    ExitCode.INPUT_ERROR,
                    "permission-denied",
                    f"Unable to read source file '{entry.rel_path}'.",
                ) from None
            _bump(scan.skipped_categories, "unreadable")
            scan.incomplete = True
            if scan.incomplete_code is None:
                scan.incomplete_code = ExitCode.INPUT_ERROR
                scan.incomplete_kind = "unreadable"
                scan.incomplete_reason = (
                    f"Failed reading '{entry.rel_path}' during scan."
                )
            continue
        except SkippedSourceError as exc:
            if traversal.is_file_target:
                code = (
                    ExitCode.SAFETY_REFUSAL
                    if exc.reason == "line_too_long"
                    else ExitCode.INPUT_ERROR
                )
                raise TraversalFailure(code, exc.reason, exc.detail) from None
            _bump(scan.skipped_categories, exc.reason)
            continue

        scan.analyzed_files += 1
        if classified.file_bytes == 0 or classified.physical_lines == 0:
            scan.empty_files += 1
        scan.total_bytes += classified.file_bytes
        scan.physical_lines += classified.physical_lines
        scan.code_lines += classified.code_lines
        scan.comment_lines += classified.comment_lines
        scan.blank_lines += classified.blank_lines
        scan.inline_comment_lines += classified.inline_comment_lines
        _bump(scan.classification_methods, classified.classification_method)
        if classified.fallback_used:
            scan.fallback_files.append(entry.rel_path)
        if lang.content_semantics == "markup_or_config":
            scan.markup_config_present = True

        acc = scan.per_language.get(lang.canonical_id)
        if acc is None:
            acc = _LanguageAccumulator(spec=lang)
            scan.per_language[lang.canonical_id] = acc
        acc.files += 1
        acc.physical_lines += classified.physical_lines
        acc.code_lines += classified.code_lines
        acc.comment_lines += classified.comment_lines
        acc.blank_lines += classified.blank_lines
        acc.inline_comment_lines += classified.inline_comment_lines
        acc.source_bytes += classified.file_bytes

        rec = AnalyzedFileRecord(
            rel_path=entry.rel_path,
            language_id=lang.canonical_id,
            language_name=lang.display_name,
            physical_lines=classified.physical_lines,
            code_lines=classified.code_lines,
            comment_lines=classified.comment_lines,
            blank_lines=classified.blank_lines,
            file_bytes=classified.file_bytes,
        )
        if (
            scan.largest_file is None
            or rec.physical_lines > scan.largest_file.physical_lines
            or (
                rec.physical_lines == scan.largest_file.physical_lines
                and rec.file_bytes > scan.largest_file.file_bytes
            )
            or (
                rec.physical_lines == scan.largest_file.physical_lines
                and rec.file_bytes == scan.largest_file.file_bytes
                and rec.rel_path < scan.largest_file.rel_path
            )
        ):
            scan.largest_file = rec

        if largest_heap is not None and rec.physical_lines >= largest_min_lines:
            assert qualifying_counter is not None
            qualifying_counter[0] += 1
            if largest_top > 0:
                metric_val = {
                    "lines": rec.physical_lines,
                    "code": rec.code_lines,
                    "size": rec.file_bytes,
                }[largest_metric]
                item = _LargestHeapItem(metric_val, rec.rel_path, rec)
                if len(largest_heap) < largest_top:
                    heapq.heappush(largest_heap, item)
                elif item > largest_heap[0]:
                    heapq.heapreplace(largest_heap, item)

        if tag_re is not None and todos_out is not None:
            assert todo_tag_counts is not None
            assert todo_files_set is not None
            assert todo_matched_counter is not None
            _collect_file_todos(
                classified=classified,
                rel_path=entry.rel_path,
                lang=lang,
                tag_re=tag_re,
                limit=todo_limit,
                policy=ctx.diagnostics,
                todos_out=todos_out,
                tag_counts=todo_tag_counts,
                files_set=todo_files_set,
                matched_counter=todo_matched_counter,
            )

    return scan


def _collect_file_todos(
    *,
    classified: SourceClassification,
    rel_path: str,
    lang: LanguageSpec,
    tag_re: re.Pattern[str],
    limit: int,
    policy: RedactionPolicy,
    todos_out: list[TodoMatch],
    tag_counts: dict[str, int],
    files_set: set[str],
    matched_counter: list[int],
) -> None:
    for line_no in sorted(classified.comment_segments_by_line):
        for seg in classified.comment_segments_by_line[line_no]:
            for match in tag_re.finditer(seg):
                tag = match.group(1).upper()
                matched_counter[0] += 1
                tag_counts[tag] = tag_counts.get(tag, 0) + 1
                files_set.add(rel_path)
                if len(todos_out) < limit:
                    raw_excerpt = seg[match.start() :].strip()
                    redacted = _redact_and_sanitize(raw_excerpt, policy)
                    if len(redacted) > MAX_TODO_EXCERPT_CHARS:
                        redacted = redacted[: MAX_TODO_EXCERPT_CHARS - 3] + "..."
                    todos_out.append(
                        TodoMatch(
                            rel_path=rel_path,
                            line=line_no,
                            column=match.start() + 1,
                            language_id=lang.canonical_id,
                            tag=tag,
                            excerpt=redacted,
                        )
                    )


def _scan_outcome_and_errors(
    scan: _ScannedAnalysis,
) -> tuple[tuple[Outcome, ...], tuple[Cause, ...]]:
    has_progress = (
        scan.analyzed_files > 0
        or scan.unknown_files > 0
        or scan.traversal.directories_visited > 0
    )
    if scan.incomplete:
        code = scan.incomplete_code or ExitCode.INPUT_ERROR
        kind = scan.incomplete_kind or "incomplete-scan"
        return (
            (Outcome(0, "scan", "read", ("partial",)),) if has_progress else (),
            (Cause(1, 0, code, kind),),
        )
    return ((Outcome(0, "scan", "read", ("inspected",)),), ())


def run_code_stats(
    target: str, filters: CodeScanFilters, ctx: ExecutionContext
) -> CommandResult:
    """Compute repository-wide and per-language source code statistics."""
    started = time.monotonic()
    try:
        scan = _scan_and_classify_sources(target, filters, ctx)
    except CodeUsageError as exc:
        return _failure_result(ctx, ExitCode.USAGE_ERROR, "invalid-option", str(exc))
    except TraversalFailure as exc:
        return _failure_result(ctx, exc.code, exc.kind, exc.message, exc.note)

    duration_s = max(0.0, time.monotonic() - started)
    comment_density = (
        scan.comment_lines / scan.physical_lines if scan.physical_lines > 0 else 0.0
    )
    avg_lines = (
        scan.physical_lines / scan.analyzed_files if scan.analyzed_files > 0 else 0.0
    )
    skipped_counts, skipped_items = _merge_traversal_skipped(scan, ctx.diagnostics)
    total_skipped = sum(skipped_counts.values())

    lang_rows = sorted(
        scan.per_language.values(),
        key=lambda r: (-r.code_lines, -r.physical_lines, r.spec.canonical_id),
    )

    sections: list[tuple[str, tuple[str, ...]]] = []
    if lang_rows:
        lang_lines = [
            (
                f"{row.spec.display_name:<12} "
                f"files={row.files:<4} "
                f"code={row.code_lines:<6} "
                f"comments={row.comment_lines:<5} "
                f"blank={row.blank_lines:<5} "
                f"total={row.physical_lines:<6} "
                f"bytes={row.source_bytes}"
            )
            for row in lang_rows
        ]
        sections.append(("LANGUAGES", tuple(lang_lines)))
    if skipped_counts:
        sections.append(
            (
                "SKIPPED CATEGORIES",
                tuple(f"{k}: {v}" for k, v in skipped_counts.items()),
            )
        )

    largest_label = (
        f"{_redact_and_sanitize(scan.largest_file.rel_path, ctx.diagnostics)} "
        f"({scan.largest_file.physical_lines} lines)"
        if scan.largest_file
        else "None"
    )
    summary_items = (
        ("Target", _redact_and_sanitize(str(scan.traversal.root), ctx.diagnostics)),
        ("Analyzed Files", str(scan.analyzed_files)),
        ("Directories Visited", str(scan.traversal.directories_visited)),
        ("Unknown Files", str(scan.unknown_files)),
        ("Skipped Files", str(total_skipped)),
        ("Empty Source Files", str(scan.empty_files)),
        ("Total Source Bytes", str(scan.total_bytes)),
        ("Physical Lines", str(scan.physical_lines)),
        ("Code Lines", str(scan.code_lines)),
        ("Comment Lines", str(scan.comment_lines)),
        ("Blank Lines", str(scan.blank_lines)),
        ("Inline Comment Lines", str(scan.inline_comment_lines)),
        ("Comment Density Pct", format_code_summary_value(comment_density * 100.0)),
        ("Avg Lines Per File", format_code_summary_value(avg_lines)),
        ("Largest File", largest_label),
        ("Scan Duration Seconds", format_code_summary_value(duration_s)),
        ("Scan Complete", str(not scan.incomplete)),
    )

    data: tuple[tuple[str, object], ...] = (
        ("target", _redact_and_sanitize(str(scan.traversal.root), ctx.diagnostics)),
        ("analyzed_files", scan.analyzed_files),
        ("directories_visited", scan.traversal.directories_visited),
        ("unknown_files", scan.unknown_files),
        ("filtered_out_files", scan.filtered_out_files),
        ("empty_files", scan.empty_files),
        ("total_bytes", scan.total_bytes),
        ("physical_lines", scan.physical_lines),
        ("code_lines", scan.code_lines),
        ("comment_lines", scan.comment_lines),
        ("blank_lines", scan.blank_lines),
        ("inline_comment_lines", scan.inline_comment_lines),
        ("comment_density", comment_density),
        ("comment_density_percent", comment_density * 100.0),
        ("average_lines_per_file", avg_lines),
        (
            "largest_file",
            {
                "path": _redact_and_sanitize(
                    scan.largest_file.rel_path, ctx.diagnostics
                ),
                "language": scan.largest_file.language_id,
                "physical_lines": scan.largest_file.physical_lines,
                "code_lines": scan.largest_file.code_lines,
                "comment_lines": scan.largest_file.comment_lines,
                "blank_lines": scan.largest_file.blank_lines,
                "bytes": scan.largest_file.file_bytes,
            }
            if scan.largest_file
            else None,
        ),
        (
            "languages",
            [
                {
                    "id": r.spec.canonical_id,
                    "name": r.spec.display_name,
                    "category": r.spec.category,
                    "files": r.files,
                    "physical_lines": r.physical_lines,
                    "code_lines": r.code_lines,
                    "comment_lines": r.comment_lines,
                    "blank_lines": r.blank_lines,
                    "bytes": r.source_bytes,
                }
                for r in lang_rows
            ],
        ),
        ("skipped_counts", skipped_counts),
        ("classification_methods", dict(sorted(scan.classification_methods.items()))),
        ("default_exclusions", sorted(DEFAULT_EXCLUDED_DIRS)),
        ("mandatory_exclusions", sorted(MANDATORY_EXCLUDED_DIRS)),
        ("max_dir_entries_per_directory", MAX_DIR_ENTRIES),
        ("unsupported_ignore_rules", scan.traversal.unsupported_ignore_rules),
        ("ignore_rules_complete", scan.traversal.unsupported_ignore_rules == 0),
        ("scan_duration_seconds", duration_s),
        ("complete", not scan.incomplete),
    )

    outcomes, errors = _scan_outcome_and_errors(scan)
    return CommandResult(
        ctx.command_id,
        results=outcomes,
        errors=errors,
        warnings=scan.traversal.warnings,
        skipped=skipped_items,
        limitations=tuple(_build_limitations(scan)),
        message=(
            "Code statistics analysis incomplete."
            if scan.incomplete
            else "Code statistics analysis complete."
        ),
        summary_items=summary_items,
        notes=("Target inspected read-only.",),
        sections=tuple(sections),
        data=data,
    )


def run_code_languages(
    target: str,
    by: Literal["lines", "files", "size"],
    filters: CodeScanFilters,
    ctx: ExecutionContext,
) -> CommandResult:
    """Rank recognized programming and config languages deterministically."""
    if by not in {"lines", "files", "size"}:
        return _failure_result(
            ctx,
            ExitCode.USAGE_ERROR,
            "invalid-option",
            "Ranking metric must be 'lines', 'files', or 'size'.",
        )
    try:
        scan = _scan_and_classify_sources(target, filters, ctx)
    except CodeUsageError as exc:
        return _failure_result(ctx, ExitCode.USAGE_ERROR, "invalid-option", str(exc))
    except TraversalFailure as exc:
        return _failure_result(ctx, exc.code, exc.kind, exc.message, exc.note)

    def _metric_of(acc: _LanguageAccumulator) -> int:
        if by == "lines":
            return acc.code_lines
        if by == "files":
            return acc.files
        return acc.source_bytes

    rows = sorted(
        scan.per_language.values(),
        key=lambda r: (-_metric_of(r), r.spec.canonical_id),
    )
    denominator = sum(_metric_of(r) for r in rows)
    skipped_counts, skipped_items = _merge_traversal_skipped(scan, ctx.diagnostics)

    breakdown_lines: list[str] = []
    json_rows: list[dict[str, object]] = []
    for r in rows:
        metric_val = _metric_of(r)
        if denominator > 0:
            pct: float | None = (metric_val * 100.0) / denominator
            filled = min(10, max(0, round((metric_val * 10) / denominator)))
            pct_str = f"{pct:5.1f}%"
            bar = "[" + ("#" * filled) + ("." * (10 - filled)) + "]"
        else:
            pct = None
            pct_str = "  N/A "
            bar = "[..........]"
        breakdown_lines.append(
            f"{r.spec.display_name:<12} {bar} {pct_str} "
            f"code={r.code_lines:<6} files={r.files:<4} "
            f"phys={r.physical_lines:<6} size={r.source_bytes}"
        )
        json_rows.append(
            {
                "id": r.spec.canonical_id,
                "name": r.spec.display_name,
                "category": r.spec.category,
                "files": r.files,
                "physical_lines": r.physical_lines,
                "code_lines": r.code_lines,
                "comment_lines": r.comment_lines,
                "blank_lines": r.blank_lines,
                "bytes": r.source_bytes,
                "metric": by,
                "metric_value": metric_val,
                "percentage": pct,
            }
        )

    sections: list[tuple[str, tuple[str, ...]]] = []
    if breakdown_lines:
        sections.append(("LANGUAGE BREAKDOWN", tuple(breakdown_lines)))
    if denominator == 0 and rows:
        sections.append(
            (
                "DENOMINATOR NOTE",
                ("Selected ranking denominator is zero; percentages are omitted.",),
            )
        )

    summary_items = (
        ("Target", _redact_and_sanitize(str(scan.traversal.root), ctx.diagnostics)),
        ("Ranking Metric", "code_lines" if by == "lines" else by),
        ("Recognized Languages", str(len(rows))),
        ("Analyzed Files", str(scan.analyzed_files)),
        ("Unknown Files", str(scan.unknown_files)),
        ("Total Code Lines", str(scan.code_lines)),
        ("Total Source Bytes", str(scan.total_bytes)),
        ("Scan Complete", str(not scan.incomplete)),
    )
    data: tuple[tuple[str, object], ...] = (
        ("target", _redact_and_sanitize(str(scan.traversal.root), ctx.diagnostics)),
        ("rank_by", by),
        ("rank_metric_meaning", "code_lines" if by == "lines" else by),
        ("denominator", denominator),
        ("denominator_zero", denominator == 0),
        ("recognized_languages", len(rows)),
        ("analyzed_files", scan.analyzed_files),
        ("unknown_files", scan.unknown_files),
        ("languages", json_rows),
        ("skipped_counts", skipped_counts),
        ("classification_methods", dict(sorted(scan.classification_methods.items()))),
        ("complete", not scan.incomplete),
    )

    outcomes, errors = _scan_outcome_and_errors(scan)
    return CommandResult(
        ctx.command_id,
        results=outcomes,
        errors=errors,
        warnings=scan.traversal.warnings,
        skipped=skipped_items,
        limitations=tuple(_build_limitations(scan)),
        message=(
            "Language distribution scan incomplete."
            if scan.incomplete
            else "Language distribution analysis complete."
        ),
        summary_items=summary_items,
        notes=("Unknown files are excluded from recognized-language totals.",),
        sections=tuple(sections),
        data=data,
    )


def run_code_largest(
    target: str,
    by: Literal["lines", "code", "size"],
    top: int,
    min_lines: int,
    filters: CodeScanFilters,
    ctx: ExecutionContext,
) -> CommandResult:
    """Identify largest source files using bounded top-N retention."""
    if by not in {"lines", "code", "size"}:
        return _failure_result(
            ctx,
            ExitCode.USAGE_ERROR,
            "invalid-option",
            "Ranking metric must be 'lines', 'code', or 'size'.",
        )
    if not (0 <= top <= MAX_TOP_FILES):
        return _failure_result(
            ctx,
            ExitCode.USAGE_ERROR,
            "invalid-option",
            f"--top must be between 0 and {MAX_TOP_FILES}.",
        )
    if min_lines < 0:
        return _failure_result(
            ctx,
            ExitCode.USAGE_ERROR,
            "invalid-option",
            "--min-lines must be 0 or greater.",
        )

    heap: list[_LargestHeapItem] = []
    qualifying_counter = [0]
    try:
        scan = _scan_and_classify_sources(
            target,
            filters,
            ctx,
            largest_heap=heap,
            largest_metric=by,
            largest_top=top,
            largest_min_lines=min_lines,
            qualifying_counter=qualifying_counter,
        )
    except CodeUsageError as exc:
        return _failure_result(ctx, ExitCode.USAGE_ERROR, "invalid-option", str(exc))
    except TraversalFailure as exc:
        return _failure_result(ctx, exc.code, exc.kind, exc.message, exc.note)

    ranked = sorted(
        (item.record for item in heap),
        key=lambda r: (
            -(
                r.physical_lines
                if by == "lines"
                else (r.code_lines if by == "code" else r.file_bytes)
            ),
            r.rel_path,
        ),
    )
    qualifying = qualifying_counter[0]
    returned = len(ranked)
    truncated = qualifying > returned
    skipped_counts, skipped_items = _merge_traversal_skipped(scan, ctx.diagnostics)

    sections: list[tuple[str, tuple[str, ...]]] = []
    if ranked:
        lines = [
            (
                f"{idx}. {_redact_and_sanitize(r.rel_path, ctx.diagnostics)} "
                f"[{r.language_name}] "
                f"lines={r.physical_lines} code={r.code_lines} "
                f"comments={r.comment_lines} blank={r.blank_lines} "
                f"size={format_byte_size(r.file_bytes)}"
            )
            for idx, r in enumerate(ranked, start=1)
        ]
        sections.append(("LARGEST FILES", tuple(lines)))

    warnings = list(scan.traversal.warnings)
    if truncated:
        warnings.append(f"Displayed top {returned} of {qualifying} qualifying files.")

    summary_items = (
        ("Target", _redact_and_sanitize(str(scan.traversal.root), ctx.diagnostics)),
        ("Rank By", "physical_lines" if by == "lines" else by),
        ("Top Limit", str(top)),
        ("Min Lines", str(min_lines)),
        ("Analyzed Files", str(scan.analyzed_files)),
        ("Qualifying Files", str(qualifying)),
        ("Returned Files", str(returned)),
        ("Truncated", str(truncated)),
        ("Scan Complete", str(not scan.incomplete)),
    )
    data: tuple[tuple[str, object], ...] = (
        ("target", _redact_and_sanitize(str(scan.traversal.root), ctx.diagnostics)),
        ("rank_by", by),
        ("top", top),
        ("min_lines", min_lines),
        ("analyzed_files", scan.analyzed_files),
        ("qualifying_files", qualifying),
        ("returned_files", returned),
        ("truncated", truncated),
        (
            "files",
            [
                {
                    "path": _redact_and_sanitize(r.rel_path, ctx.diagnostics),
                    "language": r.language_id,
                    "language_name": r.language_name,
                    "physical_lines": r.physical_lines,
                    "code_lines": r.code_lines,
                    "comment_lines": r.comment_lines,
                    "blank_lines": r.blank_lines,
                    "bytes": r.file_bytes,
                }
                for r in ranked
            ],
        ),
        ("skipped_counts", skipped_counts),
        ("complete", not scan.incomplete),
    )

    outcomes, errors = _scan_outcome_and_errors(scan)
    return CommandResult(
        ctx.command_id,
        results=outcomes,
        errors=errors,
        warnings=tuple(warnings),
        skipped=skipped_items,
        limitations=tuple(_build_limitations(scan)),
        message=(
            "Largest files scan incomplete."
            if scan.incomplete
            else (
                "Largest files analysis complete."
                if ranked
                else "No qualifying source files matched the selection."
            )
        ),
        summary_items=summary_items,
        notes=("Large files are ranked objectively without quality judgments.",),
        sections=tuple(sections),
        data=data,
    )


@dataclass(frozen=True)
class CodeTreeOptions:
    """Display and metric options for `code tree`."""

    depth: int = DEFAULT_TREE_DEPTH
    dirs_only: bool = False
    show_size: bool = False
    show_lines: bool = False
    ascii_tree: bool = False
    code_only: bool = False


@dataclass
class _TreeNode:
    name: str
    rel_path: str
    is_dir: bool
    depth: int
    size: int = 0
    language_id: str | None = None
    physical_lines: int | None = None
    line_status: str | None = None
    depth_limited: bool = False
    children: list[_TreeNode] = field(default_factory=list["_TreeNode"])


def run_code_tree(
    directory_path: str,
    options: CodeTreeOptions,
    filters: CodeScanFilters,
    ctx: ExecutionContext,
) -> CommandResult:
    """Render a deterministic bounded directory tree without unintended file reads."""
    if not (0 <= options.depth <= MAX_TREE_DEPTH):
        return _failure_result(
            ctx,
            ExitCode.USAGE_ERROR,
            "invalid-option",
            f"--depth must be between 0 and {MAX_TREE_DEPTH}.",
        )

    try:
        lang_filter = filters.resolved_languages()
        traversal = traverse_read_only(
            directory_path,
            ctx,
            filters.traversal_options(
                max_depth=options.depth,
                dirs_only=options.dirs_only and not options.code_only,
            ),
            require_directory=True,
        )
    except CodeUsageError as exc:
        return _failure_result(ctx, ExitCode.USAGE_ERROR, "invalid-option", str(exc))
    except TraversalFailure as exc:
        return _failure_result(ctx, exc.code, exc.kind, exc.message, exc.note)

    # Identify qualifying recognized files first when --code-only or --lang is used.
    filter_code = options.code_only or bool(lang_filter)
    file_langs: dict[str, LanguageSpec | None] = {}
    kept_ancestors: set[str] = set()
    kept_entries: list[TraversalEntry] = []

    for entry in traversal.entries:
        if entry.is_dir:
            continue
        lang = detect_language(entry.path)
        file_langs[entry.rel_path] = lang
        if filter_code:
            if lang is None:
                continue
            if lang_filter and lang.canonical_id not in lang_filter:
                continue
        parts = entry.rel_path.split("/")
        for i in range(1, len(parts)):
            kept_ancestors.add("/".join(parts[:i]))

    for entry in traversal.entries:
        if entry.is_dir:
            if (
                filter_code
                and entry.rel_path not in kept_ancestors
                and not entry.has_unvisited_children
            ):
                continue
            kept_entries.append(entry)
        elif not options.dirs_only:
            if filter_code:
                lang = file_langs.get(entry.rel_path)
                if lang is None or (
                    lang_filter and lang.canonical_id not in lang_filter
                ):
                    continue
            kept_entries.append(entry)

    root_node = _TreeNode(
        name=_redact_and_sanitize(
            traversal.root.name or str(traversal.root), ctx.diagnostics
        ),
        rel_path=".",
        is_dir=True,
        depth=0,
        depth_limited=(options.depth == 0 and traversal.depth_truncated),
    )
    dir_map: dict[str, _TreeNode] = {"": root_node}

    entries_truncated = False
    incomplete = not traversal.complete
    incomplete_code = traversal.incomplete_code
    incomplete_kind = traversal.incomplete_kind
    incomplete_reason = traversal.incomplete_reason
    unreadable_lines = 0
    total_nodes = 0

    for entry in kept_entries:
        ctx.budget.checkpoint()
        if total_nodes >= MAX_TREE_DISPLAY_NODES:
            entries_truncated = True
            break

        parent_rel = entry.rel_path.rsplit("/", 1)[0] if "/" in entry.rel_path else ""
        parent_node = dir_map.get(parent_rel)
        if parent_node is None:  # pragma: no cover
            continue

        if entry.is_dir:
            node = _TreeNode(
                name=_redact_and_sanitize(entry.name, ctx.diagnostics),
                rel_path=_redact_and_sanitize(entry.rel_path, ctx.diagnostics),
                is_dir=True,
                depth=entry.depth,
                depth_limited=entry.has_unvisited_children,
            )
            parent_node.children.append(node)
            dir_map[entry.rel_path] = node
            total_nodes += 1
            continue

        lang = file_langs.get(entry.rel_path)
        phys_lines: int | None = None
        line_status: str | None = None
        if options.show_lines:
            if lang is None:
                line_status = "unknown"
            else:
                try:
                    raw = read_traversed_file_bounded(
                        entry,
                        ctx,
                        max_file_bytes=MAX_SOURCE_FILE_BYTES,
                    )
                    cls_res = classify_source_bytes(
                        raw, lang, max_line_bytes=MAX_SOURCE_LINE_BYTES
                    )
                    phys_lines = cls_res.physical_lines
                except SkippedSourceError as exc:
                    line_status = exc.reason
                except (TraversalFailure, Refused):
                    line_status = "limit"
                    incomplete = True
                    incomplete_code = ExitCode.SAFETY_REFUSAL
                    incomplete_kind = "limit-exceeded"
                    incomplete_reason = "Line counting stopped by resource budget."
                except OSError:
                    line_status = "unreadable"
                    unreadable_lines += 1
                    incomplete = True
                    if incomplete_code is None:
                        incomplete_code = ExitCode.INPUT_ERROR
                        incomplete_kind = "unreadable"
                        incomplete_reason = f"Failed reading '{entry.rel_path}'."

        node = _TreeNode(
            name=_redact_and_sanitize(entry.name, ctx.diagnostics),
            rel_path=_redact_and_sanitize(entry.rel_path, ctx.diagnostics),
            is_dir=False,
            depth=entry.depth,
            size=entry.size,
            language_id=lang.canonical_id if lang else None,
            physical_lines=phys_lines,
            line_status=line_status,
        )
        parent_node.children.append(node)
        total_nodes += 1

    # Enforce strict directories-first, alphabetical ordering recursively.
    displayed_dirs = 0
    displayed_files = 0

    def _sort_and_count(node: _TreeNode) -> None:
        nonlocal displayed_dirs, displayed_files
        node.children.sort(key=lambda c: (not c.is_dir, c.name, c.name.casefold()))
        for child in node.children:
            if child.is_dir:
                displayed_dirs += 1
                _sort_and_count(child)
            else:
                displayed_files += 1

    _sort_and_count(root_node)

    branch_mid = "|-- " if options.ascii_tree else "├── "
    branch_end = "`-- " if options.ascii_tree else "└── "
    vert_pipe = "|   " if options.ascii_tree else "│   "
    blank_pad = "    "

    rendered_lines: list[str] = [f"{root_node.name}/"]

    def _render_children(node: _TreeNode, prefix: str) -> None:
        count = len(node.children)
        for idx, child in enumerate(node.children):
            is_last = idx == count - 1
            connector = branch_end if is_last else branch_mid
            suffix_parts: list[str] = []
            if child.is_dir:
                label = f"{child.name}/"
                if child.depth_limited:
                    suffix_parts.append("[depth limit]")
            else:
                label = child.name
                if options.show_size:
                    suffix_parts.append(format_byte_size(child.size))
                if options.show_lines:
                    if child.physical_lines is not None:
                        suffix_parts.append(f"{child.physical_lines} lines")
                    elif child.line_status:
                        suffix_parts.append(f"[{child.line_status}]")
            meta = f" ({', '.join(suffix_parts)})" if suffix_parts else ""
            rendered_lines.append(f"{prefix}{connector}{label}{meta}")
            if child.is_dir and child.children:
                _render_children(child, prefix + (blank_pad if is_last else vert_pipe))

    if root_node.depth_limited and options.depth == 0:
        rendered_lines.append(f"{branch_end}[depth limit]")
    else:
        _render_children(root_node, "")

    def _node_to_json(node: _TreeNode) -> dict[str, object]:
        payload: dict[str, object] = {
            "name": node.name,
            "path": node.rel_path,
            "kind": "dir" if node.is_dir else "file",
            "depth": node.depth,
        }
        if not node.is_dir:
            payload["language"] = node.language_id
            if options.show_size:
                payload["size_bytes"] = node.size
            if options.show_lines:
                payload["physical_lines"] = node.physical_lines
                if node.line_status:
                    payload["line_status"] = node.line_status
        else:
            payload["truncated_children"] = node.depth_limited
            payload["children"] = [_node_to_json(c) for c in node.children]
        return payload

    warnings = list(traversal.warnings)
    if traversal.depth_truncated:
        warnings.append(
            f"Tree visibility limited to depth {options.depth}; deeper dirs exist."
        )
    if entries_truncated:
        warnings.append(f"Tree display capped at {MAX_TREE_DISPLAY_NODES} entries.")

    skipped_counts: dict[str, int] = dict(traversal.excluded_counts)
    for k, v in traversal.error_counts.items():
        skipped_counts[k] = skipped_counts.get(k, 0) + v
    if unreadable_lines:
        skipped_counts["unreadable"] = (
            skipped_counts.get("unreadable", 0) + unreadable_lines
        )

    limitations = list(traversal.limitations)
    if not options.show_lines:
        limitations.append(
            "File contents were not read because --show-lines was not enabled."
        )
    if incomplete and incomplete_reason:
        limitations.append(incomplete_reason)

    summary_items = (
        ("Directory", _redact_and_sanitize(str(traversal.root), ctx.diagnostics)),
        ("Max Depth", str(options.depth)),
        ("Displayed Directories", str(displayed_dirs)),
        ("Displayed Files", str(displayed_files)),
        ("Depth Truncated", str(traversal.depth_truncated)),
        ("Entries Truncated", str(entries_truncated)),
        ("Scan Complete", str(not incomplete)),
    )
    data: tuple[tuple[str, object], ...] = (
        ("target", _redact_and_sanitize(str(traversal.root), ctx.diagnostics)),
        ("depth", options.depth),
        ("dirs_only", options.dirs_only),
        ("code_only", options.code_only),
        ("show_size", options.show_size),
        ("show_lines", options.show_lines),
        ("ascii", options.ascii_tree),
        ("displayed_directories", displayed_dirs),
        ("displayed_files", displayed_files),
        ("depth_truncated", traversal.depth_truncated),
        ("entries_truncated", entries_truncated),
        ("tree", _node_to_json(root_node)),
        ("skipped_counts", dict(sorted(skipped_counts.items()))),
        ("complete", not incomplete),
    )

    outcomes: tuple[Outcome, ...] = (
        Outcome(0, "tree", "read", ("partial" if incomplete else "inspected",)),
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
        if incomplete
        else ()
    )

    return CommandResult(
        ctx.command_id,
        results=outcomes,
        errors=errors,
        warnings=tuple(warnings),
        limitations=tuple(limitations),
        message=(
            "Directory tree scan incomplete."
            if incomplete
            else "Directory tree generated successfully."
        ),
        summary_items=summary_items,
        notes=("File sizes reflect individual files, not recursive directory totals.",),
        sections=(("TREE", tuple(rendered_lines)),),
        data=data,
    )


def run_code_todos(
    target: str,
    tags: tuple[str, ...],
    limit: int,
    filters: CodeScanFilters,
    ctx: ExecutionContext,
) -> CommandResult:
    """Find TODO/FIXME/HACK/XXX/BUG markers inside actual source comments."""
    effective_cap = min(MAX_TODO_LIMIT, ctx.budget.limits.findings)
    if not (0 <= limit <= MAX_TODO_LIMIT):
        return _failure_result(
            ctx,
            ExitCode.USAGE_ERROR,
            "invalid-option",
            f"--limit must be between 0 and {MAX_TODO_LIMIT}.",
        )
    if limit > ctx.budget.limits.findings:
        return _failure_result(
            ctx,
            ExitCode.SAFETY_REFUSAL,
            "limit-exceeded",
            f"Requested limit ({limit}) exceeds configured findings budget "
            f"({ctx.budget.limits.findings}).",
        )

    try:
        active_tags = normalize_todo_tags(tags)
    except CodeUsageError as exc:
        return _failure_result(ctx, ExitCode.USAGE_ERROR, "invalid-option", str(exc))

    todos: list[TodoMatch] = []
    tag_counts: dict[str, int] = {}
    files_with_todos: set[str] = set()
    matched_counter = [0]

    try:
        scan = _scan_and_classify_sources(
            target,
            filters,
            ctx,
            todo_tags=active_tags,
            todo_limit=min(limit, effective_cap),
            todos_out=todos,
            todo_tag_counts=tag_counts,
            todo_files_set=files_with_todos,
            todo_matched_counter=matched_counter,
        )
    except CodeUsageError as exc:
        return _failure_result(ctx, ExitCode.USAGE_ERROR, "invalid-option", str(exc))
    except TraversalFailure as exc:
        return _failure_result(ctx, exc.code, exc.kind, exc.message, exc.note)

    matched = matched_counter[0]
    returned = len(todos)
    truncated = matched > returned
    skipped_counts, skipped_items = _merge_traversal_skipped(scan, ctx.diagnostics)

    sections: list[tuple[str, tuple[str, ...]]] = []
    if tag_counts:
        sections.append(
            (
                "TAG COUNTS",
                tuple(f"{t}: {tag_counts[t]}" for t in sorted(tag_counts)),
            )
        )
    if todos:
        sections.append(
            (
                "TODOS",
                tuple(
                    f"{_redact_and_sanitize(m.rel_path, ctx.diagnostics)}:{m.line} "
                    f"[{m.tag}] {m.excerpt}"
                    for m in todos
                ),
            )
        )

    warnings = list(scan.traversal.warnings)
    if truncated:
        warnings.append(f"Displayed {returned} of {matched} markers (limit: {limit}).")

    summary_items = (
        ("Target", _redact_and_sanitize(str(scan.traversal.root), ctx.diagnostics)),
        ("Analyzed Files", str(scan.analyzed_files)),
        ("Matched TODOs", str(matched)),
        ("Returned TODOs", str(returned)),
        ("Files With TODOs", str(len(files_with_todos))),
        ("Truncated", str(truncated)),
        ("Scan Complete", str(not scan.incomplete)),
    )
    data: tuple[tuple[str, object], ...] = (
        ("target", _redact_and_sanitize(str(scan.traversal.root), ctx.diagnostics)),
        ("tags", list(active_tags)),
        ("limit", limit),
        ("analyzed_files", scan.analyzed_files),
        ("matched", matched),
        ("returned", returned),
        ("files_with_todos", len(files_with_todos)),
        ("truncated", truncated),
        ("counts_by_tag", dict(sorted(tag_counts.items()))),
        (
            "items",
            [
                {
                    "path": _redact_and_sanitize(m.rel_path, ctx.diagnostics),
                    "line": m.line,
                    "column": m.column,
                    "language": m.language_id,
                    "tag": m.tag,
                    "text": m.excerpt,
                }
                for m in todos
            ],
        ),
        ("skipped_counts", skipped_counts),
        ("classification_methods", dict(sorted(scan.classification_methods.items()))),
        ("complete", not scan.incomplete),
    )

    outcomes, errors = _scan_outcome_and_errors(scan)
    return CommandResult(
        ctx.command_id,
        results=outcomes,
        errors=errors,
        warnings=tuple(warnings),
        skipped=skipped_items,
        limitations=tuple(_build_limitations(scan)),
        message=(
            "TODO scan incomplete."
            if scan.incomplete
            else (
                f"Found {matched} comment marker(s)."
                if matched
                else "No matching comment markers found."
            )
        ),
        summary_items=summary_items,
        notes=("String literals and identifiers are excluded from TODO matching.",),
        sections=tuple(sections),
        data=data,
    )


def build_code_read_grants(target: str, cwd: Path, *, recursive: bool = True) -> Grants:
    """Construct least-privilege read grants for a file or directory root."""
    from ustaad.utilities.text._common import build_targets

    return Grants(
        effects=frozenset({Effect.READ}),
        targets=build_targets((target,), cwd),
        recursive=recursive,
    )


def preflight_code_target(
    raw: str,
    cwd: Path,
    *,
    require_directory: bool = False,
) -> tuple[Path | None, str | None]:
    """Validate an interactive code target path without recursive scanning."""
    from ustaad.core.paths import directory, is_protected_path, linked, local

    cleaned = raw.strip()
    if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in {'"', "'"}:
        cleaned = cleaned[1:-1]
    if not cleaned:
        return None, "Target path cannot be empty."
    if "\x00" in cleaned:
        return None, "Path contains unsafe control characters."
    candidate = Path(cleaned)
    if not candidate.is_absolute() and candidate.anchor:
        return None, "Ambiguous drive-relative or rooted path is not allowed."
    resolved = candidate if candidate.is_absolute() else cwd / candidate
    try:
        local(resolved)
    except Refused:
        return None, "Path spelling is unsafe or uses a reserved system name."
    if (
        resolved == resolved.parent
        or resolved == Path.home()
        or is_protected_path(resolved)
    ):
        return None, "Refusing a protected, home, or volume root location."
    try:
        st = resolved.lstat()
    except FileNotFoundError:
        return None, "Target path does not exist."
    except PermissionError:
        return None, "Permission denied accessing target path."
    except OSError:
        return None, "Unable to inspect target path."
    if linked(st):
        return (
            None,
            "Target path cannot be a symbolic link, junction, or reparse point.",
        )
    is_dir = stat.S_ISDIR(st.st_mode)
    is_reg = stat.S_ISREG(st.st_mode)
    if require_directory and not is_dir:
        return None, "Please enter an existing directory path."
    if not (is_dir or is_reg):
        return None, "Target path must be a regular file or directory."
    if is_reg and st.st_nlink != 1:
        return None, "Target file has multiple hard links or unsupported link count."
    try:
        directory(resolved if is_dir else resolved.parent)
    except Refused:
        return None, "Path crosses a protected boundary or unsupported link."
    except OSError:
        return None, "Unable to verify target directory safety."
    return resolved, None


def supported_language_ids() -> tuple[str, ...]:
    """Return sorted canonical language IDs for help and validation."""
    return tuple(sorted(LANGUAGES_BY_ID))
