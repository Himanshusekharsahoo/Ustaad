"""Structural JSON comparison utility engine (ordered and multiset arrays)."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal, cast

from ustaad.core.contracts import CommandResult, ExecutionContext, Outcome
from ustaad.core.limits import Budget
from ustaad.core.protection import sanitize_terminal_text
from ustaad.exit_codes import ExitCode
from ustaad.utilities.json._common import (
    MAX_DIFF_OPS,
    JsonValidationError,
    Refused,
    TextCommandFailure,
    canonical_decimal,
    decode_strict_utf8,
    error_result,
    format_json_path,
    json_type_name,
    map_refused,
    numbers_equal,
    parse_json_strict,
    read_input_safe,
    resolve_finding_budget,
    safe_value_preview,
    validate_input_path,
    validation_error_result,
)

CanonicalKey = tuple[int, object]


@dataclass(frozen=True)
class JsonDiffRequest:
    """Validated request shape for ``json.diff``."""

    old_path: str
    new_path: str
    unordered_arrays: bool = False


@dataclass(frozen=True)
class JsonDiffEntry:
    """One structural difference between two JSON documents."""

    kind: Literal["added", "removed", "changed", "type_changed"]
    path: str
    old_preview: str | None = None
    new_preview: str | None = None
    detail: str | None = None


@dataclass(frozen=True)
class JsonDiffReport:
    """Complete structural diff counts paired with bounded visible entries."""

    equal: bool
    unordered_arrays: bool
    added_count: int
    removed_count: int
    changed_count: int
    total_differences: int
    entries: tuple[JsonDiffEntry, ...]
    truncated: bool


def ensure_json_diff_request(data: object) -> JsonDiffRequest:
    """Validate incoming request object for ``json.diff``."""
    if not isinstance(data, JsonDiffRequest):
        raise ValueError("json diff request")
    return data


def _tick_work(work: list[int], max_ops: int, budget: Budget | None) -> None:
    work[0] += 1
    if work[0] > max_ops:
        raise TextCommandFailure(
            ExitCode.SAFETY_REFUSAL,
            "limit-exceeded",
            f"JSON structural comparison exceeds work limit ({max_ops} operations).",
        )
    if budget is not None and work[0] % 1024 == 0:
        budget.checkpoint()


def _canonical_unordered(
    root: object, *, work: list[int], max_ops: int, budget: Budget | None
) -> CanonicalKey:
    """Build deterministic hashable multiset key iteratively."""
    # Post-order stack: ("visit", value) or ("build_list", n) or ("build_dict", keys)
    work_stack: list[tuple[str, object]] = [("visit", root)]
    out_stack: list[CanonicalKey] = []

    while work_stack:
        op, payload = work_stack.pop()
        if op == "visit":
            _tick_work(work, max_ops, budget)
            if payload is None:
                out_stack.append((0, None))
            elif type(payload) is bool:
                out_stack.append((1, payload))
            elif type(payload) is int or isinstance(payload, Decimal):
                out_stack.append((2, canonical_decimal(payload)))
            elif isinstance(payload, str):
                out_stack.append((3, payload))
            elif isinstance(payload, list):
                seq = cast(list[object], payload)
                work_stack.append(("build_list", len(seq)))
                for item in reversed(seq):
                    work_stack.append(("visit", item))
            elif isinstance(payload, dict):
                mapping = cast(dict[str, object], payload)
                sorted_keys = sorted(mapping.keys())
                work_stack.append(("build_dict", sorted_keys))
                for k in reversed(sorted_keys):
                    work_stack.append(("visit", mapping[k]))
            else:  # pragma: no cover
                out_stack.append((6, str(payload)))
        elif op == "build_list":
            count = cast(int, payload)
            items = out_stack[len(out_stack) - count :]
            del out_stack[len(out_stack) - count :]
            out_stack.append((4, tuple(sorted(items))))
        else:  # build_dict
            keys = cast(list[str], payload)
            count = len(keys)
            vals = out_stack[len(out_stack) - count :]
            del out_stack[len(out_stack) - count :]
            out_stack.append((5, tuple(zip(keys, vals, strict=True))))

    return out_stack[0]


def compare_json_values(
    old_val: object,
    new_val: object,
    *,
    unordered_arrays: bool = False,
    max_ops: int = MAX_DIFF_OPS,
    max_entries: int = 200,
    budget: Budget | None = None,
) -> JsonDiffReport:
    """Compare two parsed JSON trees deterministically within resource bounds."""
    work = [0]
    added = 0
    removed = 0
    changed = 0
    entries: list[JsonDiffEntry] = []

    def _record(entry: JsonDiffEntry) -> None:
        if len(entries) < max_entries:
            entries.append(entry)

    # Explicit traversal stack holding (path, old_node, new_node)
    stack: list[tuple[str, object, object]] = [("$", old_val, new_val)]
    while stack:
        path, a, b = stack.pop()
        _tick_work(work, max_ops, budget)

        a_type = json_type_name(a)
        b_type = json_type_name(b)
        if a_type != b_type:
            changed += 1
            _record(
                JsonDiffEntry(
                    kind="type_changed",
                    path=path,
                    old_preview=f"({a_type}) {safe_value_preview(a)}",
                    new_preview=f"({b_type}) {safe_value_preview(b)}",
                )
            )
            continue

        if a is None or type(a) is bool or isinstance(a, str):
            if a != b:
                changed += 1
                _record(
                    JsonDiffEntry(
                        kind="changed",
                        path=path,
                        old_preview=safe_value_preview(a),
                        new_preview=safe_value_preview(b),
                    )
                )
            continue

        if type(a) is int or isinstance(a, Decimal):
            assert type(b) is int or isinstance(b, Decimal)
            if not numbers_equal(a, b):
                changed += 1
                _record(
                    JsonDiffEntry(
                        kind="changed",
                        path=path,
                        old_preview=safe_value_preview(a),
                        new_preview=safe_value_preview(b),
                    )
                )
            continue

        if isinstance(a, dict) and isinstance(b, dict):
            map_a = cast(dict[str, object], a)
            map_b = cast(dict[str, object], b)
            all_keys = sorted(set(map_a) | set(map_b))
            pending: list[tuple[str, object, object]] = []
            for key in all_keys:
                _tick_work(work, max_ops, budget)
                child_path = format_json_path(path, key)
                in_a = key in map_a
                in_b = key in map_b
                if in_a and not in_b:
                    removed += 1
                    _record(
                        JsonDiffEntry(
                            kind="removed",
                            path=child_path,
                            old_preview=safe_value_preview(map_a[key]),
                        )
                    )
                elif in_b and not in_a:
                    added += 1
                    _record(
                        JsonDiffEntry(
                            kind="added",
                            path=child_path,
                            new_preview=safe_value_preview(map_b[key]),
                        )
                    )
                else:
                    pending.append((child_path, map_a[key], map_b[key]))
            for item in reversed(pending):
                stack.append(item)
            continue

        if isinstance(a, list) and isinstance(b, list):
            seq_a = cast(list[object], a)
            seq_b = cast(list[object], b)
            if not unordered_arrays:
                common = min(len(seq_a), len(seq_b))
                pending_arr = [
                    (f"{path}[{idx}]", seq_a[idx], seq_b[idx]) for idx in range(common)
                ]
                for idx in range(common, len(seq_a)):
                    _tick_work(work, max_ops, budget)
                    removed += 1
                    _record(
                        JsonDiffEntry(
                            kind="removed",
                            path=f"{path}[{idx}]",
                            old_preview=safe_value_preview(seq_a[idx]),
                        )
                    )
                for idx in range(common, len(seq_b)):
                    _tick_work(work, max_ops, budget)
                    added += 1
                    _record(
                        JsonDiffEntry(
                            kind="added",
                            path=f"{path}[{idx}]",
                            new_preview=safe_value_preview(seq_b[idx]),
                        )
                    )
                for item in reversed(pending_arr):
                    stack.append(item)
                continue

            # Unordered multiset comparison via canonical structural keys (O(n log n))
            keys_a: list[CanonicalKey] = []
            sample_a: dict[CanonicalKey, object] = {}
            for elem in seq_a:
                ck = _canonical_unordered(
                    elem, work=work, max_ops=max_ops, budget=budget
                )
                keys_a.append(ck)
                sample_a.setdefault(ck, elem)

            keys_b: list[CanonicalKey] = []
            sample_b: dict[CanonicalKey, object] = {}
            for elem in seq_b:
                ck = _canonical_unordered(
                    elem, work=work, max_ops=max_ops, budget=budget
                )
                keys_b.append(ck)
                sample_b.setdefault(ck, elem)

            counts_a = Counter(keys_a)
            counts_b = Counter(keys_b)
            for ck in sorted(set(counts_a) | set(counts_b)):
                diff_n = counts_a[ck] - counts_b[ck]
                if diff_n > 0:
                    removed += diff_n
                    preview = safe_value_preview(sample_a[ck])
                    for _ in range(diff_n):
                        if len(entries) >= max_entries:
                            break
                        _record(
                            JsonDiffEntry(
                                kind="removed",
                                path=path,
                                old_preview=preview,
                                detail="unordered array element removed",
                            )
                        )
                elif diff_n < 0:
                    add_n = -diff_n
                    added += add_n
                    preview = safe_value_preview(sample_b[ck])
                    for _ in range(add_n):
                        if len(entries) >= max_entries:
                            break
                        _record(
                            JsonDiffEntry(
                                kind="added",
                                path=path,
                                new_preview=preview,
                                detail="unordered array element added",
                            )
                        )

    total = added + removed + changed
    return JsonDiffReport(
        equal=total == 0,
        unordered_arrays=unordered_arrays,
        added_count=added,
        removed_count=removed,
        changed_count=changed,
        total_differences=total,
        entries=tuple(entries),
        truncated=total > len(entries),
    )


def _format_entry_line(entry: JsonDiffEntry) -> str:
    safe_path = sanitize_terminal_text(entry.path)
    if entry.kind == "added":
        suffix = f" ({entry.detail})" if entry.detail else ""
        return f"+ {safe_path}: {entry.new_preview}{suffix}"
    if entry.kind == "removed":
        suffix = f" ({entry.detail})" if entry.detail else ""
        return f"- {safe_path}: {entry.old_preview}{suffix}"
    tag = "~ [type]" if entry.kind == "type_changed" else "~"
    return f"{tag} {safe_path}: {entry.old_preview} -> {entry.new_preview}"


def run_json_diff(data: object, ctx: ExecutionContext) -> CommandResult:
    """Compare two JSON documents structurally and read-only."""
    request = ensure_json_diff_request(data)
    try:
        old_facts = validate_input_path(request.old_path, ctx, label="Old JSON file")
        old_bytes = read_input_safe(old_facts, ctx, label="old json file")
        new_facts = validate_input_path(request.new_path, ctx, label="New JSON file")
        new_bytes = read_input_safe(new_facts, ctx, label="new json file")

        old_text, old_bom = decode_strict_utf8(old_bytes, label="Old JSON file")
        try:
            old_parsed = parse_json_strict(
                old_text,
                raw_bytes=old_bytes,
                has_bom=old_bom,
                max_depth=ctx.budget.limits.depth,
            )
        except JsonValidationError as err:
            return validation_error_result(
                ctx,
                err,
                file_label="old",
                source_path=str(old_facts.path),
                file_size_bytes=len(old_bytes),
            )

        new_text, new_bom = decode_strict_utf8(new_bytes, label="New JSON file")
        try:
            new_parsed = parse_json_strict(
                new_text,
                raw_bytes=new_bytes,
                has_bom=new_bom,
                max_depth=ctx.budget.limits.depth,
            )
        except JsonValidationError as err:
            return validation_error_result(
                ctx,
                err,
                file_label="new",
                source_path=str(new_facts.path),
                file_size_bytes=len(new_bytes),
            )

        cap = resolve_finding_budget(ctx)
        report = compare_json_values(
            old_parsed.value,
            new_parsed.value,
            unordered_arrays=request.unordered_arrays,
            max_ops=MAX_DIFF_OPS,
            max_entries=cap,
            budget=ctx.budget,
        )

        sections: tuple[tuple[str, tuple[str, ...]], ...] = ()
        if report.entries:
            sections = (
                (
                    "DIFFERENCES",
                    tuple(_format_entry_line(e) for e in report.entries),
                ),
            )
        warnings: tuple[str, ...] = (
            ("Difference listing truncated at configured findings limit.",)
            if report.truncated
            else ()
        )
        array_mode = "Unordered multiset" if report.unordered_arrays else "Ordered"
        summary = (
            ("Comparison", "Equal" if report.equal else "Different"),
            ("Array mode", array_mode),
            ("Total differences", str(report.total_differences)),
            ("Added", str(report.added_count)),
            ("Removed", str(report.removed_count)),
            ("Changed", str(report.changed_count)),
            ("Returned", str(len(report.entries))),
            ("Truncated", "Yes" if report.truncated else "No"),
        )
        note = (
            "Input files inspected read-only (multiset array mode)."
            if report.unordered_arrays
            else "Input files inspected read-only (positional array comparison)."
        )
        json_data: tuple[tuple[str, object], ...] = (
            ("old_file", str(old_facts.path)),
            ("new_file", str(new_facts.path)),
            ("equal", report.equal),
            ("unordered_arrays", report.unordered_arrays),
            ("total_differences", report.total_differences),
            ("added_count", report.added_count),
            ("removed_count", report.removed_count),
            ("changed_count", report.changed_count),
            ("returned_count", len(report.entries)),
            ("truncated", report.truncated),
            (
                "differences",
                [
                    {
                        "kind": e.kind,
                        "path": sanitize_terminal_text(e.path),
                        **({"old": e.old_preview} if e.old_preview is not None else {}),
                        **({"new": e.new_preview} if e.new_preview is not None else {}),
                        **({"detail": e.detail} if e.detail is not None else {}),
                    }
                    for e in report.entries
                ],
            ),
        )
        msg = (
            "JSON documents are structurally equal."
            if report.equal
            else f"JSON documents differ ({report.total_differences} difference(s))."
        )
        return CommandResult(
            ctx.command_id,
            results=(
                Outcome(0, "old", "read"),
                Outcome(1, "new", "read"),
            ),
            warnings=warnings,
            message=msg,
            summary_items=summary,
            sections=sections,
            notes=(note,),
            data=json_data,
        )
    except TextCommandFailure as failure:
        return error_result(ctx, failure)
    except Refused as exc:
        return error_result(ctx, map_refused(exc))
