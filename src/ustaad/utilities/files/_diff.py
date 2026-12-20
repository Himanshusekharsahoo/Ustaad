"""Batch 06A.4 safe read-only file and directory comparison engine."""

from __future__ import annotations

from datetime import UTC, datetime

from ustaad.core.contracts import (
    Cause,
    CommandResult,
    ExecutionContext,
    Outcome,
)
from ustaad.core.hashing import (
    DEFAULT_HASH_ALGORITHM,
    StreamingHasher,
    algorithm_limitations,
    canonicalize_algorithm,
    hash_traversed_file,
    map_hash_exception,
)
from ustaad.core.limits import Refused
from ustaad.core.protection import RedactionPolicy, sanitize_diagnostic_text
from ustaad.core.traversal import (
    STREAM_CHUNK_BYTES,
    SkippedEntry,
    TraversalEntry,
    TraversalFailure,
    TraversalOptions,
    TraversalResult,
    compare_traversed_files_streaming,
    inspect_target_entry,
    traverse_read_only,
)
from ustaad.exit_codes import ExitCode

_DIFF_MODES = frozenset({"metadata", "content", "checksum"})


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


def _is_unsafe_skip(skip: SkippedEntry) -> bool:
    return skip.reason != "mandatory-excluded" and skip.category in {
        "link",
        "policy",
        "unsupported",
        "error",
    }


def _has_ancestor(rel_path: str, paths: set[str]) -> bool:
    if rel_path in paths:
        return True
    prefix_check = rel_path.split("/")
    cur = ""
    for part in prefix_check[:-1]:
        cur = f"{cur}/{part}" if cur else part
        if cur in paths:
            return True
    return False


def _index_entries(
    trav: TraversalResult,
) -> tuple[dict[str, TraversalEntry], set[str]]:
    mapped: dict[str, TraversalEntry] = {}
    dups: set[str] = set()
    for entry in trav.entries:
        if entry.rel_path in mapped:
            dups.add(entry.rel_path)
        else:
            mapped[entry.rel_path] = entry
    for dup in dups:
        mapped.pop(dup, None)
    return mapped, dups


def run_diff_command(
    ctx: ExecutionContext,
    left: str,
    right: str,
    by: str = "metadata",
    *,
    recursive: bool = False,
    depth: int | None = None,
    include: tuple[str, ...] = (),
    exclude: tuple[str, ...] = (),
    include_hidden: bool = False,
    use_gitignore: bool = True,
    default_excludes: bool = True,
    limit: int = 100,
    algorithm: str | None = None,
) -> CommandResult:
    """Compare two regular files or two directories under one shared budget."""
    canon_alg: str | None = None
    try:
        mode = by.casefold()
        if mode not in _DIFF_MODES:
            raise ValueError(
                f"Unsupported comparison mode '{by}'. "
                "Expected: metadata, content, or checksum."
            )
        if mode != "checksum" and algorithm is not None:
            raise ValueError("--algorithm requires --by checksum.")
        if mode == "checksum":
            canon_alg = canonicalize_algorithm(
                algorithm if algorithm is not None else DEFAULT_HASH_ALGORITHM
            )
            StreamingHasher(canon_alg)
        if limit < 0:
            raise ValueError("limit cannot be negative")
        if depth is not None and depth < 0:
            raise ValueError("depth cannot be negative")
        left_root = inspect_target_entry(left, ctx)
        right_root = inspect_target_entry(right, ctx)
    except ValueError as exc:
        return _fail(ctx, ExitCode.USAGE_ERROR, "invalid-option", str(exc))
    except Exception as exc:
        if isinstance(exc, TraversalFailure):
            return _fail(ctx, exc.code, exc.kind, exc.message, exc.note)
        code, kind, msg = map_hash_exception(exc, label="diff target")
        return _fail(ctx, code, kind, msg)

    if left_root.is_dir != right_root.is_dir:
        return _fail(
            ctx,
            ExitCode.USAGE_ERROR,
            "type-mismatch",
            "Cannot compare a regular file with a directory.",
        )

    filters_dict: dict[str, object] = {
        "recursive": recursive,
        "depth": depth,
        "include": list(include),
        "exclude": list(exclude),
        "include_hidden": include_hidden,
        "use_gitignore": use_gitignore,
        "default_excludes": default_excludes,
        "limit": limit,
        "algorithm": canon_alg,
    }

    if not left_root.is_dir:
        return _compare_single_files(
            ctx,
            left_root,
            right_root,
            mode=mode,
            limit=limit,
            filters_dict=filters_dict,
            algorithm=canon_alg,
        )

    return _compare_directories(
        ctx,
        left_root,
        right_root,
        mode=mode,
        recursive=recursive,
        depth=depth,
        include=include,
        exclude=exclude,
        include_hidden=include_hidden,
        use_gitignore=use_gitignore,
        default_excludes=default_excludes,
        limit=limit,
        filters_dict=filters_dict,
        algorithm=canon_alg,
    )


def _compare_single_files(
    ctx: ExecutionContext,
    left_root: TraversalEntry,
    right_root: TraversalEntry,
    *,
    mode: str,
    limit: int,
    filters_dict: dict[str, object],
    algorithm: str | None = None,
) -> CommandResult:
    safe_l = _safe(str(left_root.path), ctx.diagnostics)
    safe_r = _safe(str(right_root.path), ctx.diagnostics)

    if mode == "metadata":
        if left_root.mtime_ns <= 0 or right_root.mtime_ns <= 0:
            detail_item = {
                "path": ".",
                "classification": "indeterminate",
                "reason": "unavailable-timestamp",
            }
            data: tuple[tuple[str, object], ...] = (
                ("left_target", safe_l),
                ("right_target", safe_r),
                ("left_type", "file"),
                ("right_type", "file"),
                ("mode", mode),
                ("filters", filters_dict),
                ("recursive", False),
                ("depth", None),
                ("left_discovered", 1),
                ("right_discovered", 1),
                ("left_complete", True),
                ("right_complete", True),
                ("added_count", 0),
                ("removed_count", 0),
                ("changed_count", 0),
                ("unchanged_count", 0),
                ("type_conflict_count", 0),
                ("indeterminate_count", 1),
                ("total_details", 1),
                ("returned_details", 1 if limit > 0 else 0),
                ("omitted_details", 0 if limit > 0 else 1),
                ("truncated", limit == 0),
                ("metadata_only", True),
                ("verified_byte_equal", False),
                ("complete", False),
                ("items", [detail_item] if limit > 0 else []),
            )
            return CommandResult(
                ctx.command_id,
                results=(Outcome(0, "diff", "read", ("inspected",)),),
                warnings=(
                    "Modification timestamp unavailable for reliable comparison.",
                ),
                message="File metadata comparison incomplete.",
                summary_items=(
                    ("Differences", "0"),
                    ("Mode", "metadata"),
                    ("Status", "indeterminate"),
                    ("Left", safe_l),
                    ("Right", safe_r),
                    ("Complete", "False"),
                ),
                data=data,
            )

        reasons: list[str] = []
        if left_root.size != right_root.size:
            reasons.append("size")
        if left_root.mtime_ns != right_root.mtime_ns:
            reasons.append("modified")
        different = bool(reasons)
        status_label = "CHANGED" if different else "UNCHANGED"
        item_list = (
            [
                {
                    "path": ".",
                    "classification": "changed",
                    "evidence": reasons,
                    "left_size": left_root.size,
                    "right_size": right_root.size,
                    "left_modified": datetime.fromtimestamp(
                        left_root.mtime_ns / 1_000_000_000, UTC
                    ).isoformat(),
                    "right_modified": datetime.fromtimestamp(
                        right_root.mtime_ns / 1_000_000_000, UTC
                    ).isoformat(),
                }
            ]
            if different and limit > 0
            else []
        )
        total_det = 1 if different else 0
        returned_det = len(item_list)
        omitted_det = total_det - returned_det
        limitations = (
            "Metadata comparison checks logical size and modification timestamp only; "
            "it does not verify identical byte contents.",
        )
        data = (
            ("left_target", safe_l),
            ("right_target", safe_r),
            ("left_type", "file"),
            ("right_type", "file"),
            ("mode", mode),
            ("filters", filters_dict),
            ("recursive", False),
            ("depth", None),
            ("left_discovered", 1),
            ("right_discovered", 1),
            ("left_complete", True),
            ("right_complete", True),
            ("added_count", 0),
            ("removed_count", 0),
            ("changed_count", 1 if different else 0),
            ("unchanged_count", 0 if different else 1),
            ("type_conflict_count", 0),
            ("indeterminate_count", 0),
            ("total_details", total_det),
            ("returned_details", returned_det),
            ("omitted_details", omitted_det),
            ("truncated", omitted_det > 0),
            ("metadata_only", True),
            ("verified_byte_equal", False),
            ("complete", True),
            (
                "evidence",
                {
                    "reasons": reasons,
                    "left_size": left_root.size,
                    "right_size": right_root.size,
                    "left_mtime_ns": left_root.mtime_ns,
                    "right_mtime_ns": right_root.mtime_ns,
                },
            ),
            ("items", item_list),
        )
        return CommandResult(
            ctx.command_id,
            results=(Outcome(0, "diff", "read", ("inspected",)),),
            limitations=limitations,
            message="File metadata comparison complete.",
            summary_items=(
                ("Differences", str(int(different))),
                ("Mode", "metadata"),
                ("Status", status_label),
                ("Left", safe_l),
                ("Right", safe_r),
                ("Left Size", str(left_root.size)),
                ("Right Size", str(right_root.size)),
                ("Complete", "True"),
            ),
            sections=(
                (
                    "DIFF",
                    (f"{status_label} ({', '.join(reasons) or 'metadata-match'})",),
                ),
            )
            if limit > 0
            else (),
            data=data,
        )

    if mode == "checksum":
        canon_alg = algorithm or DEFAULT_HASH_ALGORITHM
        left_digest: str | None = None
        right_digest: str | None = None
        if left_root.size != right_root.size:
            different = True
            ev_reason = "size"
            checksum_equal: bool | None = False
            verified_byte_eq: bool | None = False
        else:
            try:
                lh = hash_traversed_file(left_root, ctx, canon_alg)
                rh = hash_traversed_file(right_root, ctx, canon_alg)
            except Exception as exc:
                code, kind, err_msg = map_hash_exception(exc, label="input file")
                return _fail(ctx, code, kind, err_msg)
            left_digest = lh.digest
            right_digest = rh.digest
            checksum_equal = left_digest == right_digest
            different = not checksum_equal
            ev_reason = "checksum" if different else "checksum-match"
            verified_byte_eq = False if different else None

        status_label_cs = "CHANGED" if different else "UNCHANGED"
        item_list_cs = (
            [
                {
                    "path": ".",
                    "classification": "changed",
                    "evidence": [ev_reason],
                    "left_size": left_root.size,
                    "right_size": right_root.size,
                    "left_checksum": left_digest,
                    "right_checksum": right_digest,
                }
            ]
            if different and limit > 0
            else []
        )
        total_det_cs = 1 if different else 0
        returned_det_cs = len(item_list_cs)
        omitted_det_cs = total_det_cs - returned_det_cs
        data_cs = (
            ("left_target", safe_l),
            ("right_target", safe_r),
            ("left_type", "file"),
            ("right_type", "file"),
            ("mode", mode),
            ("algorithm", canon_alg),
            ("filters", filters_dict),
            ("recursive", False),
            ("depth", None),
            ("left_discovered", 1),
            ("right_discovered", 1),
            ("left_complete", True),
            ("right_complete", True),
            ("added_count", 0),
            ("removed_count", 0),
            ("changed_count", 1 if different else 0),
            ("unchanged_count", 0 if different else 1),
            ("type_conflict_count", 0),
            ("indeterminate_count", 0),
            ("total_details", total_det_cs),
            ("returned_details", returned_det_cs),
            ("omitted_details", omitted_det_cs),
            ("truncated", omitted_det_cs > 0),
            ("metadata_only", False),
            ("checksum_equal", checksum_equal),
            ("verified_byte_equal", verified_byte_eq),
            ("complete", True),
            (
                "evidence",
                {
                    "reason": ev_reason,
                    "algorithm": canon_alg,
                    "left_size": left_root.size,
                    "right_size": right_root.size,
                    "left_checksum": left_digest,
                    "right_checksum": right_digest,
                },
            ),
            ("items", item_list_cs),
        )
        return CommandResult(
            ctx.command_id,
            results=(Outcome(0, "diff", "read", ("inspected",)),),
            limitations=algorithm_limitations(canon_alg),
            message="File checksum comparison complete.",
            summary_items=(
                ("Differences", str(int(different))),
                ("Mode", "checksum"),
                ("Algorithm", canon_alg),
                ("Status", status_label_cs),
                ("Left", safe_l),
                ("Right", safe_r),
                ("Left Size", str(left_root.size)),
                ("Right Size", str(right_root.size)),
                ("Complete", "True"),
            ),
            sections=(("DIFF", (f"{status_label_cs} ({ev_reason})",)),)
            if limit > 0
            else (),
            data=data_cs,
        )

    # Content mode
    try:
        different = compare_traversed_files_streaming(
            left_root, right_root, ctx, chunk_size=STREAM_CHUNK_BYTES
        )
    except Refused as exc:
        reason = str(exc)
        msg = (
            "Input file identity or metadata changed during comparison; aborted safely."
            if reason == "changed"
            else f"Content comparison exceeded resource limit ({reason})."
        )
        return _fail(ctx, ExitCode.SAFETY_REFUSAL, reason, msg)
    except TraversalFailure as exc:
        return _fail(ctx, exc.code, exc.kind, exc.message, exc.note)
    except OSError:
        return _fail(
            ctx,
            ExitCode.INPUT_ERROR,
            "io-error",
            "Unable to stream file contents for comparison.",
        )

    status_label = "CHANGED" if different else "UNCHANGED"
    item_list = (
        [
            {
                "path": ".",
                "classification": "changed",
                "evidence": [
                    "byte-difference" if left_root.size == right_root.size else "size"
                ],
                "left_size": left_root.size,
                "right_size": right_root.size,
            }
        ]
        if different and limit > 0
        else []
    )
    total_det = 1 if different else 0
    returned_det = len(item_list)
    omitted_det = total_det - returned_det
    data = (
        ("left_target", safe_l),
        ("right_target", safe_r),
        ("left_type", "file"),
        ("right_type", "file"),
        ("mode", mode),
        ("filters", filters_dict),
        ("recursive", False),
        ("depth", None),
        ("left_discovered", 1),
        ("right_discovered", 1),
        ("left_complete", True),
        ("right_complete", True),
        ("added_count", 0),
        ("removed_count", 0),
        ("changed_count", 1 if different else 0),
        ("unchanged_count", 0 if different else 1),
        ("type_conflict_count", 0),
        ("indeterminate_count", 0),
        ("total_details", total_det),
        ("returned_details", returned_det),
        ("omitted_details", omitted_det),
        ("truncated", omitted_det > 0),
        ("metadata_only", False),
        ("verified_byte_equal", not different),
        ("stream_chunk_bytes", STREAM_CHUNK_BYTES),
        ("complete", True),
        (
            "evidence",
            {
                "left_size": left_root.size,
                "right_size": right_root.size,
                "streaming_bytes_verified": not different,
            },
        ),
        ("items", item_list),
    )
    return CommandResult(
        ctx.command_id,
        results=(Outcome(0, "diff", "read", ("inspected",)),),
        message="File content comparison complete.",
        summary_items=(
            ("Differences", str(int(different))),
            ("Mode", "content"),
            ("Status", status_label),
            ("Left", safe_l),
            ("Right", safe_r),
            ("Left Size", str(left_root.size)),
            ("Right Size", str(right_root.size)),
            ("Complete", "True"),
        ),
        sections=(("DIFF", (status_label,)),) if limit > 0 else (),
        data=data,
    )


def _compare_directories(
    ctx: ExecutionContext,
    left_root: TraversalEntry,
    right_root: TraversalEntry,
    *,
    mode: str,
    recursive: bool,
    depth: int | None,
    include: tuple[str, ...],
    exclude: tuple[str, ...],
    include_hidden: bool,
    use_gitignore: bool,
    default_excludes: bool,
    limit: int,
    filters_dict: dict[str, object],
    algorithm: str | None = None,
) -> CommandResult:
    opts = TraversalOptions(
        include=include,
        exclude=exclude,
        use_default_excludes=default_excludes,
        use_gitignore=use_gitignore,
        include_hidden=include_hidden,
        max_depth=1 if not recursive else depth,
    )
    try:
        left_trav = traverse_read_only(str(left_root.path), ctx, opts)
        right_trav = traverse_read_only(str(right_root.path), ctx, opts)
    except TraversalFailure as exc:
        return _fail(ctx, exc.code, exc.kind, exc.message, exc.note)

    am, am_dups = _index_entries(left_trav)
    bm, bm_dups = _index_entries(right_trav)

    left_unsafe = {s.rel_path for s in left_trav.skipped if _is_unsafe_skip(s)}
    right_unsafe = {s.rel_path for s in right_trav.skipped if _is_unsafe_skip(s)}
    left_gitignored = {s.rel_path for s in left_trav.skipped if s.reason == "gitignore"}
    right_gitignored = {
        s.rel_path for s in right_trav.skipped if s.reason == "gitignore"
    }

    all_paths = sorted(
        set(am) | set(bm) | am_dups | bm_dups | left_unsafe | right_unsafe
    )

    added_count = 0
    removed_count = 0
    changed_count = 0
    unchanged_count = 0
    type_conflict_count = 0
    indeterminate_count = 0
    matched_dir_count = 0
    details: list[dict[str, object]] = []
    content_exhausted = False
    comparison_error: tuple[ExitCode, str] | None = None

    for rel_path in all_paths:
        safe_rel = _safe(rel_path, ctx.diagnostics)
        if rel_path in am_dups or rel_path in bm_dups:
            indeterminate_count += 1
            details.append(
                {
                    "path": safe_rel,
                    "classification": "indeterminate",
                    "reason": "ambiguous-relative-path",
                }
            )
            continue

        if (
            rel_path in left_unsafe
            or rel_path in right_unsafe
            or _has_ancestor(rel_path, left_unsafe)
            or _has_ancestor(rel_path, right_unsafe)
        ):
            indeterminate_count += 1
            details.append(
                {
                    "path": safe_rel,
                    "classification": "indeterminate",
                    "reason": "unsafe-or-unreadable-entry",
                }
            )
            continue

        in_left = rel_path in am
        in_right = rel_path in bm
        if in_left and not in_right:
            if not right_trav.complete:
                indeterminate_count += 1
                details.append(
                    {
                        "path": safe_rel,
                        "classification": "indeterminate",
                        "reason": "absence-unverified-right-incomplete",
                    }
                )
            elif _has_ancestor(rel_path, right_gitignored):
                indeterminate_count += 1
                details.append(
                    {
                        "path": safe_rel,
                        "classification": "indeterminate",
                        "reason": "asymmetric-gitignore-exclusion",
                    }
                )
            else:
                removed_count += 1
                details.append({"path": safe_rel, "classification": "removed"})
            continue

        if in_right and not in_left:
            if not left_trav.complete:
                indeterminate_count += 1
                details.append(
                    {
                        "path": safe_rel,
                        "classification": "indeterminate",
                        "reason": "absence-unverified-left-incomplete",
                    }
                )
            elif _has_ancestor(rel_path, left_gitignored):
                indeterminate_count += 1
                details.append(
                    {
                        "path": safe_rel,
                        "classification": "indeterminate",
                        "reason": "asymmetric-gitignore-exclusion",
                    }
                )
            else:
                added_count += 1
                details.append({"path": safe_rel, "classification": "added"})
            continue

        l_ent = am[rel_path]
        r_ent = bm[rel_path]
        if l_ent.is_dir != r_ent.is_dir:
            type_conflict_count += 1
            details.append(
                {
                    "path": safe_rel,
                    "classification": "type_conflict",
                    "left_type": "directory" if l_ent.is_dir else "file",
                    "right_type": "directory" if r_ent.is_dir else "file",
                }
            )
            continue

        if l_ent.is_dir and r_ent.is_dir:
            matched_dir_count += 1
            unchanged_count += 1
            continue

        # Regular file on both sides
        if mode == "metadata":
            if l_ent.mtime_ns <= 0 or r_ent.mtime_ns <= 0:
                indeterminate_count += 1
                details.append(
                    {
                        "path": safe_rel,
                        "classification": "indeterminate",
                        "reason": "unavailable-timestamp",
                    }
                )
                continue
            reasons: list[str] = []
            if l_ent.size != r_ent.size:
                reasons.append("size")
            if l_ent.mtime_ns != r_ent.mtime_ns:
                reasons.append("modified")
            if reasons:
                changed_count += 1
                details.append(
                    {
                        "path": safe_rel,
                        "classification": "changed",
                        "evidence": reasons,
                        "left_size": l_ent.size,
                        "right_size": r_ent.size,
                    }
                )
            else:
                unchanged_count += 1
            continue

        # Checksum or exact streaming content comparison sharing ctx.budget
        if content_exhausted:
            indeterminate_count += 1
            details.append(
                {
                    "path": safe_rel,
                    "classification": "indeterminate",
                    "reason": "skipped-after-budget-exhaustion",
                }
            )
            continue
        if mode == "checksum":
            canon_alg = algorithm or DEFAULT_HASH_ALGORITHM
            if l_ent.size != r_ent.size:
                changed_count += 1
                details.append(
                    {
                        "path": safe_rel,
                        "classification": "changed",
                        "evidence": ["size"],
                        "left_size": l_ent.size,
                        "right_size": r_ent.size,
                        "left_checksum": None,
                        "right_checksum": None,
                    }
                )
                continue
            try:
                lh = hash_traversed_file(l_ent, ctx, canon_alg)
                rh = hash_traversed_file(r_ent, ctx, canon_alg)
            except Refused as exc:
                reason = str(exc)
                indeterminate_count += 1
                details.append(
                    {
                        "path": safe_rel,
                        "classification": "indeterminate",
                        "reason": "identity-changed" if reason == "changed" else reason,
                    }
                )
                comparison_error = (ExitCode.SAFETY_REFUSAL, reason)
                if reason in {"input_bytes", "deadline"}:
                    content_exhausted = True
                continue
            except (OSError, TraversalFailure):
                indeterminate_count += 1
                details.append(
                    {
                        "path": safe_rel,
                        "classification": "indeterminate",
                        "reason": "io-error",
                    }
                )
                if comparison_error is None:
                    comparison_error = (ExitCode.INPUT_ERROR, "io-error")
                continue

            if lh.digest != rh.digest:
                changed_count += 1
                details.append(
                    {
                        "path": safe_rel,
                        "classification": "changed",
                        "evidence": ["checksum"],
                        "left_size": l_ent.size,
                        "right_size": r_ent.size,
                        "left_checksum": lh.digest,
                        "right_checksum": rh.digest,
                    }
                )
            else:
                unchanged_count += 1
            continue

        try:
            different = compare_traversed_files_streaming(
                l_ent, r_ent, ctx, chunk_size=STREAM_CHUNK_BYTES
            )
        except Refused as exc:
            reason = str(exc)
            indeterminate_count += 1
            details.append(
                {
                    "path": safe_rel,
                    "classification": "indeterminate",
                    "reason": "identity-changed" if reason == "changed" else reason,
                }
            )
            comparison_error = (ExitCode.SAFETY_REFUSAL, reason)
            if reason in {"input_bytes", "deadline"}:
                content_exhausted = True
            continue
        except (OSError, TraversalFailure):
            indeterminate_count += 1
            details.append(
                {
                    "path": safe_rel,
                    "classification": "indeterminate",
                    "reason": "io-error",
                }
            )
            if comparison_error is None:
                comparison_error = (ExitCode.INPUT_ERROR, "io-error")
            continue

        if different:
            changed_count += 1
            details.append(
                {
                    "path": safe_rel,
                    "classification": "changed",
                    "evidence": [
                        "byte-difference" if l_ent.size == r_ent.size else "size"
                    ],
                    "left_size": l_ent.size,
                    "right_size": r_ent.size,
                }
            )
        else:
            unchanged_count += 1

    differences = added_count + removed_count + changed_count + type_conflict_count
    shown = details[:limit]
    total_details = len(details)
    returned_details = len(shown)
    omitted_details = total_details - returned_details
    truncated = omitted_details > 0
    both_complete = left_trav.complete and right_trav.complete
    overall_complete = (
        both_complete and comparison_error is None and indeterminate_count == 0
    )

    warnings: list[str] = [*left_trav.warnings, *right_trav.warnings]
    limitations: list[str] = [*left_trav.limitations, *right_trav.limitations]
    if truncated:
        warnings.append(
            f"Displayed {returned_details} of {total_details} "
            "difference/indeterminate entries."
        )
    if mode == "metadata":
        limitations.append(
            "Metadata comparison verifies size and modification timestamp only, "
            "not identical byte contents."
        )
    elif mode == "checksum":
        canon_alg_dir = algorithm or DEFAULT_HASH_ALGORITHM
        limitations.append(
            "Unchanged entries represent matching digests under "
            f"{canon_alg_dir}, not verified byte-for-byte equality."
        )
        limitations.extend(algorithm_limitations(canon_alg_dir))
    if matched_dir_count > 0:
        limitations.append(
            "Matching directory entries indicate path presence only, "
            "not recursive subtree equality."
        )
    if indeterminate_count > 0:
        limitations.append(
            f"{indeterminate_count} entry/entries could not be verified conclusively "
            "and were classified as indeterminate."
        )
    if not left_trav.complete and left_trav.incomplete_reason:
        limitations.append(f"Left inventory incomplete: {left_trav.incomplete_reason}")
    if not right_trav.complete and right_trav.incomplete_reason:
        limitations.append(
            f"Right inventory incomplete: {right_trav.incomplete_reason}"
        )

    errors: tuple[Cause, ...] = ()
    if comparison_error is not None:
        errors = (Cause(1, 0, comparison_error[0], comparison_error[1]),)
    elif not both_complete:
        inc_code = (
            left_trav.incomplete_code
            or right_trav.incomplete_code
            or ExitCode.INPUT_ERROR
        )
        inc_kind = (
            left_trav.incomplete_kind or right_trav.incomplete_kind or "incomplete-scan"
        )
        errors = (Cause(1, 0, inc_code, inc_kind),)

    skipped_merged = tuple(
        sorted(
            {(s.rel_path, s.reason) for s in (*left_trav.skipped, *right_trav.skipped)}
        )
    )[:25]
    safe_l = _safe(str(left_trav.root), ctx.diagnostics)
    safe_r = _safe(str(right_trav.root), ctx.diagnostics)

    section_lines = tuple(
        f"{str(d['classification']).upper():<13} {d['path']}" for d in shown
    )
    sections: tuple[tuple[str, tuple[str, ...]], ...] = (
        (("DIFF", section_lines),) if section_lines else ()
    )

    data: tuple[tuple[str, object], ...] = (
        ("left_target", safe_l),
        ("right_target", safe_r),
        ("left_type", "directory"),
        ("right_type", "directory"),
        ("mode", mode),
        ("algorithm", algorithm if mode == "checksum" else None),
        ("filters", filters_dict),
        ("recursive", recursive),
        ("depth", depth),
        ("left_discovered", len(left_trav.entries)),
        ("right_discovered", len(right_trav.entries)),
        ("left_complete", left_trav.complete),
        ("right_complete", right_trav.complete),
        ("added_count", added_count),
        ("removed_count", removed_count),
        ("changed_count", changed_count),
        ("unchanged_count", unchanged_count),
        ("type_conflict_count", type_conflict_count),
        ("indeterminate_count", indeterminate_count),
        ("total_details", total_details),
        ("returned_details", returned_details),
        ("omitted_details", omitted_details),
        ("truncated", truncated),
        ("metadata_only", mode == "metadata"),
        ("complete", overall_complete),
        ("items", shown),
    )
    return CommandResult(
        ctx.command_id,
        results=(
            Outcome(
                0,
                "diff",
                "read",
                ("inspected",) if overall_complete and not errors else ("partial",),
            ),
        ),
        errors=errors,
        warnings=tuple(warnings),
        skipped=skipped_merged,
        limitations=tuple(limitations),
        message=(
            "Filesystem comparison complete."
            if overall_complete
            else "Filesystem comparison incomplete."
        ),
        summary_items=(
            ("Differences", str(differences)),
            ("Left", safe_l),
            ("Right", safe_r),
            ("Mode", mode),
            ("Recursive", str(recursive)),
            ("Added", str(added_count)),
            ("Removed", str(removed_count)),
            ("Changed", str(changed_count)),
            ("Unchanged", str(unchanged_count)),
            ("Type conflicts", str(type_conflict_count)),
            ("Indeterminate", str(indeterminate_count)),
            ("Returned", str(returned_details)),
            ("Omitted", str(omitted_details)),
            ("Truncated", str(truncated)),
            ("Complete", str(overall_complete)),
        ),
        sections=sections,
        data=data,
    )
