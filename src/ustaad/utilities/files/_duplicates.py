"""Batch 06B read-only streaming byte-verified duplicate file detector."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from ustaad.core.contracts import (
    Cause,
    CommandResult,
    ExecutionContext,
    Outcome,
)
from ustaad.core.hashing import (
    DEFAULT_HASH_ALGORITHM,
    hash_traversed_file,
    hash_traversed_file_prefix,
    map_hash_exception,
)
from ustaad.core.paths import identity, linked
from ustaad.core.protection import RedactionPolicy, sanitize_diagnostic_text
from ustaad.core.traversal import (
    STREAM_CHUNK_BYTES,
    TraversalEntry,
    TraversalFailure,
    TraversalResult,
    compare_traversed_files_streaming,
)
from ustaad.exit_codes import ExitCode

if TYPE_CHECKING:
    from ustaad.utilities.files.inventory import Entry, InventoryOptions

DEFAULT_DUPLICATES_MIN_SIZE = 0
DEFAULT_DUPLICATES_TOP = 20
PARTIAL_FINGERPRINT_BYTES = 4096
MAX_DUPLICATE_CANDIDATE_GROUPS = 50_000
MAX_DUPLICATE_MEMBERS_SHOWN = 100
MAX_DIGEST_CACHE_ENTRIES = 50_000


@dataclass(frozen=True)
class _ConfirmedGroup:
    size_bytes: int
    sha256: str
    members: tuple[TraversalEntry, ...]

    @property
    def member_count(self) -> int:
        return len(self.members)

    @property
    def total_logical_bytes(self) -> int:
        return len(self.members) * self.size_bytes

    @property
    def redundant_copies(self) -> int:
        return len(self.members) - 1

    @property
    def estimated_wasted_bytes(self) -> int:
        return (len(self.members) - 1) * self.size_bytes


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


def _is_entry_still_valid(entry: TraversalEntry) -> bool:
    try:
        st = entry.path.lstat()
        return (
            identity(st) == entry.object_id
            and st.st_mtime_ns == entry.mtime_ns
            and st.st_size == entry.size
            and not linked(st)
            and st.st_nlink == 1
        )
    except Exception:
        return False


def run_duplicates_command(
    ctx: ExecutionContext | None,
    target: str,
    options: InventoryOptions,
    *,
    min_size: int = DEFAULT_DUPLICATES_MIN_SIZE,
    top: int = DEFAULT_DUPLICATES_TOP,
    traverse_fn: Callable[
        [str | Path, InventoryOptions, ExecutionContext | None],
        tuple[TraversalResult, tuple[Entry, ...], tuple[tuple[str, str], ...]],
    ],
) -> CommandResult:
    """Detect groups of byte-verified identical regular files cleanly read-only."""
    if ctx is None:
        raise PermissionError("filesystem execution context is required")

    try:
        if min_size < 0:
            raise ValueError("min_size cannot be negative")
        if top < 0:
            raise ValueError("top cannot be negative")
        traversal, entries, skipped = traverse_fn(target, options, ctx)
    except KeyboardInterrupt:
        return CommandResult(
            ctx.command_id,
            interrupted=True,
            message="Duplicate detection interrupted by user.",
        )
    except ValueError as exc:
        return _fail(ctx, ExitCode.USAGE_ERROR, "invalid-option", str(exc))
    except TraversalFailure as exc:
        return _fail(ctx, exc.code, exc.kind, exc.message, exc.note)

    if traversal.is_file_target:
        return _fail(
            ctx,
            ExitCode.USAGE_ERROR,
            "directory-required",
            "Duplicate detection requires a directory path.",
        )

    policy = ctx.diagnostics
    allowed_rel = {e.path for e in entries if e.kind == "file" and e.size >= min_size}
    eligible_entries = sorted(
        (
            te
            for te in traversal.entries
            if not te.is_dir and te.rel_path in allowed_rel
        ),
        key=lambda x: x.rel_path,
    )
    eligible_count = len(eligible_entries)

    warnings = list(traversal.warnings)
    limitations = list(traversal.limitations)
    limitations.extend(
        [
            "Duplicate results represent verified observations during this invocation, "
            "not an atomic snapshot.",
            "Estimated wasted logical bytes may exceed actual reclaimable disk space "
            "due to compression, sparse files, allocation units, or CoW storage.",
            "Confirmed duplicate groups require passing exact streaming byte-for-byte "
            "comparison after SHA-256 matching; hardlinked and symbolic-linked entries "
            "are excluded per link safety policy.",
        ]
    )

    indeterminate: list[dict[str, str]] = []
    dup_errors: list[Cause] = []
    state_truncated = False
    budget_exhausted = False
    interrupted = False

    # 1 & 2. Size grouping (bounded state)
    by_size: dict[int, list[TraversalEntry]] = {}
    for te in eligible_entries:
        grp = by_size.get(te.size)
        if grp is None:
            if len(by_size) >= MAX_DUPLICATE_CANDIDATE_GROUPS:
                state_truncated = True
                indeterminate.append(
                    {
                        "path": _safe(te.rel_path, policy),
                        "reason": "candidate-group-limit",
                    }
                )
                continue
            by_size[te.size] = [te]
        else:
            grp.append(te)

    size_cand_groups = [
        (sz, grp) for sz, grp in sorted(by_size.items()) if len(grp) >= 2
    ]
    size_candidate_count = sum(len(grp) for _, grp in size_cand_groups)

    # 3 & 4. Bounded partial fingerprinting + invocation-local digest cache
    digest_cache: dict[tuple[tuple[int, int], int, int], str] = {}
    partial_groups: dict[tuple[int, str], list[TraversalEntry]] = {}
    partial_candidates = 0
    full_hashes_completed = 0
    comparisons_performed = 0

    for sz, members in size_cand_groups:
        if interrupted:
            break
        if budget_exhausted:
            for te in members:
                indeterminate.append(
                    {
                        "path": _safe(te.rel_path, policy),
                        "reason": "skipped-after-budget-exhaustion",
                    }
                )
            continue
        for te in members:
            if interrupted:
                break
            if budget_exhausted:
                indeterminate.append(
                    {
                        "path": _safe(te.rel_path, policy),
                        "reason": "skipped-after-budget-exhaustion",
                    }
                )
                continue
            try:
                ctx.budget.checkpoint()
                pres = hash_traversed_file_prefix(
                    te,
                    ctx,
                    max_bytes=PARTIAL_FINGERPRINT_BYTES,
                    algorithm=DEFAULT_HASH_ALGORITHM,
                )
            except KeyboardInterrupt:
                interrupted = True
                break
            except Exception as exc:
                code, kind, _ = map_hash_exception(exc, label=te.rel_path)
                dup_errors.append(Cause(1, len(dup_errors), code, kind))
                indeterminate.append(
                    {"path": _safe(te.rel_path, policy), "reason": kind}
                )
                if kind in {"input_bytes", "deadline"}:
                    budget_exhausted = True
                continue

            partial_candidates += 1
            if pres.covers_entire_file:
                full_hashes_completed += 1
                if len(digest_cache) < MAX_DIGEST_CACHE_ENTRIES:
                    digest_cache[(te.object_id, te.size, te.mtime_ns)] = pres.digest
            partial_groups.setdefault((sz, pres.digest), []).append(te)

    non_singleton_partials = [
        (key, grp) for key, grp in sorted(partial_groups.items()) if len(grp) >= 2
    ]

    # 5 & 6. Full SHA-256 digest grouping
    full_groups: dict[tuple[int, str], list[TraversalEntry]] = {}
    for (sz, _), members in non_singleton_partials:
        if interrupted:
            break
        if budget_exhausted:
            for te in members:
                indeterminate.append(
                    {
                        "path": _safe(te.rel_path, policy),
                        "reason": "skipped-after-budget-exhaustion",
                    }
                )
            continue
        for te in members:
            if interrupted:
                break
            if budget_exhausted:
                indeterminate.append(
                    {
                        "path": _safe(te.rel_path, policy),
                        "reason": "skipped-after-budget-exhaustion",
                    }
                )
                continue

            cache_key = (te.object_id, te.size, te.mtime_ns)
            cached = digest_cache.get(cache_key)
            if cached is not None and _is_entry_still_valid(te):
                full_digest = cached
            else:
                try:
                    ctx.budget.checkpoint()
                    fres = hash_traversed_file(
                        te, ctx, algorithm=DEFAULT_HASH_ALGORITHM
                    )
                except KeyboardInterrupt:
                    interrupted = True
                    break
                except Exception as exc:
                    code, kind, _ = map_hash_exception(exc, label=te.rel_path)
                    dup_errors.append(Cause(1, len(dup_errors), code, kind))
                    indeterminate.append(
                        {"path": _safe(te.rel_path, policy), "reason": kind}
                    )
                    if kind in {"input_bytes", "deadline"}:
                        budget_exhausted = True
                    continue
                full_hashes_completed += 1
                full_digest = fres.digest
                if len(digest_cache) < MAX_DIGEST_CACHE_ENTRIES:
                    digest_cache[cache_key] = full_digest
            full_groups.setdefault((sz, full_digest), []).append(te)

    # 7 & 8. Streaming exact byte confirmation + final identity revalidation
    confirmed_groups: list[_ConfirmedGroup] = []
    candidate_hash_buckets = [
        (key, grp) for key, grp in sorted(full_groups.items()) if len(grp) >= 2
    ]

    for (sz, full_digest), members in candidate_hash_buckets:
        if interrupted:
            break
        clusters: list[list[TraversalEntry]] = []
        for idx, cand in enumerate(members):
            if interrupted:
                break
            if budget_exhausted:
                indeterminate.append(
                    {
                        "path": _safe(cand.rel_path, policy),
                        "reason": "skipped-after-budget-exhaustion",
                    }
                )
                continue
            if not clusters:
                clusters.append([cand])
                continue
            matched_cluster: list[TraversalEntry] | None = None
            cand_failed = False
            c_idx = 0
            while c_idx < len(clusters):
                cluster = clusters[c_idx]
                rep = cluster[0]
                try:
                    ctx.budget.checkpoint()
                    comparisons_performed += 1
                    different = compare_traversed_files_streaming(
                        rep, cand, ctx, chunk_size=STREAM_CHUNK_BYTES
                    )
                except KeyboardInterrupt:
                    interrupted = True
                    cand_failed = True
                    break
                except Exception as exc:
                    code, kind, _ = map_hash_exception(exc, label=cand.rel_path)
                    dup_errors.append(Cause(1, idx, code, kind))
                    if kind in {"input_bytes", "deadline"}:
                        budget_exhausted = True
                        indeterminate.append(
                            {"path": _safe(cand.rel_path, policy), "reason": kind}
                        )
                        cand_failed = True
                        break
                    # Check whether representative became invalid; isolate safely
                    if not _is_entry_still_valid(rep):
                        indeterminate.append(
                            {
                                "path": _safe(rep.rel_path, policy),
                                "reason": "representative-changed",
                            }
                        )
                        for extra in cluster[1:]:
                            indeterminate.append(
                                {
                                    "path": _safe(extra.rel_path, policy),
                                    "reason": "representative-invalidated",
                                }
                            )
                        clusters.pop(c_idx)
                        continue
                    indeterminate.append(
                        {"path": _safe(cand.rel_path, policy), "reason": kind}
                    )
                    cand_failed = True
                    break

                if not different:
                    matched_cluster = cluster
                    break
                c_idx += 1

            if interrupted:
                break
            if cand_failed:
                continue
            if matched_cluster is not None:
                matched_cluster.append(cand)
            else:
                clusters.append([cand])

        # Revalidate member identities before publishing any confirmed group
        for cluster in clusters:
            valid_members: list[TraversalEntry] = []
            for m_ent in cluster:
                if _is_entry_still_valid(m_ent):
                    valid_members.append(m_ent)
                else:
                    indeterminate.append(
                        {
                            "path": _safe(m_ent.rel_path, policy),
                            "reason": "identity-changed-before-finalize",
                        }
                    )
                    dup_errors.append(
                        Cause(1, len(dup_errors), ExitCode.SAFETY_REFUSAL, "changed")
                    )
            if len(valid_members) >= 2:
                sorted_m = tuple(sorted(valid_members, key=lambda x: x.rel_path))
                confirmed_groups.append(
                    _ConfirmedGroup(size_bytes=sz, sha256=full_digest, members=sorted_m)
                )

    confirmed_groups.sort(
        key=lambda g: (-g.estimated_wasted_bytes, -g.size_bytes, g.members[0].rel_path)
    )

    confirmed_group_count = len(confirmed_groups)
    confirmed_file_count = sum(g.member_count for g in confirmed_groups)
    redundant_copies = sum(g.redundant_copies for g in confirmed_groups)
    total_dup_bytes = sum(g.total_logical_bytes for g in confirmed_groups)
    estimated_wasted = sum(g.estimated_wasted_bytes for g in confirmed_groups)

    shown_groups = confirmed_groups[:top]
    omitted_groups = confirmed_group_count - len(shown_groups)
    group_truncated = omitted_groups > 0
    if group_truncated:
        warnings.append(
            f"Displayed {len(shown_groups)} of {confirmed_group_count} "
            "duplicate groups."
        )

    bytes_processed = ctx.budget.used("input_bytes")
    overall_complete = (
        traversal.complete
        and not state_truncated
        and not budget_exhausted
        and not interrupted
        and len(dup_errors) == 0
        and len(indeterminate) == 0
    )
    if state_truncated:
        warnings.append(
            f"Candidate size-group count reached limit "
            f"({MAX_DUPLICATE_CANDIDATE_GROUPS}); analysis is incomplete."
        )
        limitations.append(
            "Analysis hit candidate size-group tracking bound before completion."
        )
    if not traversal.complete and traversal.incomplete_reason:
        limitations.append(traversal.incomplete_reason)
    if not overall_complete:
        limitations.append(
            "Duplicate analysis is incomplete; global counts reflect only "
            "verified groups established before interruption or failure."
        )

    group_dicts: list[dict[str, object]] = []
    group_lines: list[str] = []
    for g in shown_groups:
        shown_m = g.members[:MAX_DUPLICATE_MEMBERS_SHOWN]
        members_truncated = len(shown_m) < g.member_count
        member_list = [
            {
                "path": _safe(m.rel_path, policy),
                "size_bytes": m.size,
            }
            for m in shown_m
        ]
        group_dicts.append(
            {
                "size_bytes": g.size_bytes,
                "sha256": g.sha256,
                "member_count": g.member_count,
                "returned_members": len(member_list),
                "members_truncated": members_truncated,
                "total_logical_bytes": g.total_logical_bytes,
                "redundant_copies": g.redundant_copies,
                "estimated_wasted_bytes": g.estimated_wasted_bytes,
                "members": member_list,
            }
        )
        group_lines.append(
            f"{g.member_count}x {g.size_bytes} bytes "
            f"(wasted: {g.estimated_wasted_bytes} bytes): "
            + ", ".join(_safe(m.rel_path, policy) for m in shown_m[:5])
            + (" ..." if g.member_count > 5 else "")
        )

    causes: list[Cause] = []
    if not traversal.complete:
        causes.append(
            Cause(
                1,
                0,
                traversal.incomplete_code or ExitCode.INPUT_ERROR,
                traversal.incomplete_kind or "incomplete-scan",
            )
        )
    if state_truncated:
        causes.append(Cause(1, len(causes), ExitCode.SAFETY_REFUSAL, "limit-exceeded"))
    causes.extend(dup_errors)

    has_progress = (
        eligible_count > 0
        or traversal.directories_visited > 0
        or len(confirmed_groups) > 0
    )
    outcomes: tuple[Outcome, ...] = (
        (
            Outcome(
                0,
                "duplicates",
                "read",
                ("inspected",) if overall_complete else ("partial",),
            ),
        )
        if overall_complete
        or (
            has_progress
            and not (
                causes
                and confirmed_group_count == 0
                and comparisons_performed == 0
                and partial_candidates == 0
            )
        )
        else ()
    )

    msg = "Duplicate detection complete."
    if interrupted:
        msg = "Duplicate detection interrupted by user."
    elif not overall_complete:
        msg = "Duplicate detection incomplete."

    return CommandResult(
        ctx.command_id,
        results=outcomes,
        errors=tuple(causes),
        warnings=tuple(_safe(w, policy) for w in warnings),
        skipped=tuple((_safe(p, policy), r) for p, r in skipped[:25]),
        limitations=tuple(_safe(lim, policy) for lim in limitations),
        interrupted=interrupted,
        message=msg,
        summary_items=(
            ("Target", _safe(str(traversal.root), policy)),
            ("Eligible files", str(eligible_count)),
            ("Duplicate groups", str(confirmed_group_count)),
            ("Duplicate files", str(confirmed_file_count)),
            ("Redundant copies", str(redundant_copies)),
            ("Estimated wasted bytes", str(estimated_wasted)),
            ("Exact comparisons", str(comparisons_performed)),
            ("Complete", str(overall_complete)),
        ),
        sections=(("DUPLICATE GROUPS", tuple(group_lines)),) if group_lines else (),
        data=(
            ("target", _safe(str(traversal.root), policy)),
            ("min_size_bytes", min_size),
            ("top", top),
            ("eligible_files", eligible_count),
            ("size_candidates", size_candidate_count),
            ("partial_candidates", partial_candidates),
            ("full_hashes_completed", full_hashes_completed),
            ("exact_comparisons_performed", comparisons_performed),
            ("duplicate_groups_count", confirmed_group_count),
            ("duplicate_files_count", confirmed_file_count),
            ("redundant_copies_count", redundant_copies),
            ("total_duplicate_logical_bytes", total_dup_bytes),
            ("estimated_wasted_bytes", estimated_wasted),
            ("bytes_processed", bytes_processed),
            ("returned_groups", len(group_dicts)),
            ("omitted_groups", omitted_groups),
            ("truncated", group_truncated),
            ("skipped_count", len(skipped)),
            ("indeterminate_count", len(indeterminate)),
            ("indeterminate", indeterminate[:100]),
            ("complete", overall_complete),
            ("groups", group_dicts),
        ),
    )
