"""Reusable, framework-independent unified text diff utility."""

from __future__ import annotations

from dataclasses import dataclass
from difflib import SequenceMatcher

from ustaad.core.contracts import CommandResult, ExecutionContext, Outcome
from ustaad.core.limits import Budget, Refused
from ustaad.exit_codes import ExitCode
from ustaad.utilities.text._common import (
    TextCommandFailure,
    decode_strict_utf8,
    error_result,
    map_refused,
    read_input_safe,
    split_lines,
    validate_input_path,
)


@dataclass(frozen=True)
class DiffRequest:
    """Request parameters for comparing two text files."""

    left_path: str
    right_path: str
    context: int = 3
    ignore_whitespace: bool = False


@dataclass(frozen=True)
class DiffResult:
    """Deterministic unified diff lines and comparison statistics."""

    identical: bool
    added_lines: int
    removed_lines: int
    diff_lines: tuple[str, ...]
    truncated: bool
    bom_differs: bool


def ensure_diff_request(data: object) -> DiffRequest:
    """Verify request object type for registry descriptor validation."""
    if not isinstance(data, DiffRequest):
        raise ValueError("diff request")
    return data


def validate_diff_request(data: object) -> DiffRequest:
    """Validate context-line count and request structure."""
    request = ensure_diff_request(data)
    if request.context < 0:
        raise TextCommandFailure(
            ExitCode.USAGE_ERROR,
            "invalid-context",
            "Context line count must be zero or greater.",
        )
    return request


def _format_display_line(content: str, eol: str, *, show_eol: bool) -> str:
    if not show_eol:
        return content
    tag = {"\r\n": " [CRLF]", "\n": " [LF]", "\r": " [CR]", "": " [NO-EOF-NL]"}[eol]
    return f"{content}{tag}"


def compute_text_diff(
    left_raw: bytes,
    right_raw: bytes,
    *,
    left_label: str = "left",
    right_label: str = "right",
    context: int = 3,
    ignore_whitespace: bool = False,
    max_lines: int = 1000,
    budget: Budget | None = None,
) -> DiffResult:
    """Compute a deterministic unified diff between two strict UTF-8 byte payloads."""
    left_text, left_bom = decode_strict_utf8(left_raw, label="Left file")
    right_text, right_bom = decode_strict_utf8(right_raw, label="Right file")
    left_pairs = split_lines(left_text)
    right_pairs = split_lines(right_text)

    if ignore_whitespace:
        left_keys = [" ".join(c.split()) for c, _ in left_pairs]
        right_keys = [" ".join(c.split()) for c, _ in right_pairs]
        bom_differs = False
    else:
        left_keys = [c + e for c, e in left_pairs]
        right_keys = [c + e for c, e in right_pairs]
        bom_differs = left_bom != right_bom

    if left_keys == right_keys:
        return DiffResult(
            identical=not bom_differs,
            added_lines=0,
            removed_lines=0,
            diff_lines=(),
            truncated=False,
            bom_differs=bom_differs,
        )

    matcher = SequenceMatcher(None, left_keys, right_keys, autojunk=False)
    diff_lines: list[str] = [f"--- {left_label}", f"+++ {right_label}"]
    added_lines = 0
    removed_lines = 0
    truncated = False

    def _emit(line: str) -> None:
        nonlocal truncated
        if len(diff_lines) < max_lines:
            diff_lines.append(line)
        else:
            truncated = True

    for group in matcher.get_grouped_opcodes(context):
        if budget is not None:
            budget.checkpoint()
        first, last = group[0], group[-1]
        l_start = first[1] + 1 if first[2] > first[1] else first[1]
        r_start = first[3] + 1 if first[4] > first[3] else first[3]
        l_len = last[2] - first[1]
        r_len = last[4] - first[3]
        _emit(f"@@ -{l_start},{l_len} +{r_start},{r_len} @@")
        for tag, i1, i2, j1, j2 in group:
            if tag == "equal":
                for idx in range(i1, i2):
                    _emit(f" {left_pairs[idx][0]}")
                continue
            if tag in {"replace", "delete"}:
                for idx in range(i1, i2):
                    removed_lines += 1
                    c, e = left_pairs[idx]
                    show_eol = (
                        not ignore_whitespace
                        and tag == "replace"
                        and (j2 - j1) == (i2 - i1)
                        and c == right_pairs[j1 + (idx - i1)][0]
                    )
                    _emit(f"-{_format_display_line(c, e, show_eol=show_eol)}")
                    if not ignore_whitespace and e == "":
                        _emit("\\ No newline at end of file")
            if tag in {"replace", "insert"}:
                for idx in range(j1, j2):
                    added_lines += 1
                    c, e = right_pairs[idx]
                    show_eol = (
                        not ignore_whitespace
                        and tag == "replace"
                        and (i2 - i1) == (j2 - j1)
                        and c == left_pairs[i1 + (idx - j1)][0]
                    )
                    _emit(f"+{_format_display_line(c, e, show_eol=show_eol)}")
                    if not ignore_whitespace and e == "":
                        _emit("\\ No newline at end of file")

    return DiffResult(
        identical=False,
        added_lines=added_lines,
        removed_lines=removed_lines,
        diff_lines=tuple(diff_lines),
        truncated=truncated,
        bom_differs=bom_differs,
    )


def run_diff(data: object, ctx: ExecutionContext) -> CommandResult:
    """Shared command handler for ``text.diff`` across CLI and interactive mode."""
    try:
        request = validate_diff_request(data)
        left_facts = validate_input_path(request.left_path, ctx, label="Left file")
        right_facts = validate_input_path(request.right_path, ctx, label="Right file")
        left_raw = read_input_safe(left_facts, ctx, label="left file")
        right_raw = read_input_safe(right_facts, ctx, label="right file")
        diff_res = compute_text_diff(
            left_raw,
            right_raw,
            left_label=str(left_facts.path),
            right_label=str(right_facts.path),
            context=request.context,
            ignore_whitespace=request.ignore_whitespace,
            max_lines=ctx.budget.limits.findings,
            budget=ctx.budget,
        )

        summary = (
            ("Identical", "Yes" if diff_res.identical else "No"),
            ("Added lines", str(diff_res.added_lines)),
            ("Removed lines", str(diff_res.removed_lines)),
            ("Context lines", str(request.context)),
            (
                "Whitespace",
                "Ignored" if request.ignore_whitespace else "Exact",
            ),
        )
        warnings: tuple[str, ...] = (
            ("Diff output truncated at configured findings limit.",)
            if diff_res.truncated
            else ()
        )
        notes: list[str] = ["Input files inspected read-only."]
        if diff_res.bom_differs:
            notes.append("Files differ in UTF-8 BOM presence.")

        sections: tuple[tuple[str, tuple[str, ...]], ...] = (
            (("DIFF", diff_res.diff_lines),) if diff_res.diff_lines else ()
        )
        message = (
            "Files are identical."
            if diff_res.identical
            else (
                "Files differ only in UTF-8 BOM."
                if diff_res.bom_differs and not diff_res.diff_lines
                else "Files differ."
            )
        )
        json_data: tuple[tuple[str, object], ...] = (
            ("left", str(left_facts.path)),
            ("right", str(right_facts.path)),
            ("identical", diff_res.identical),
            ("added_lines", diff_res.added_lines),
            ("removed_lines", diff_res.removed_lines),
            ("context", request.context),
            ("ignore_whitespace", request.ignore_whitespace),
            ("bom_differs", diff_res.bom_differs),
            ("truncated", diff_res.truncated),
            ("diff", list(diff_res.diff_lines)),
        )
        return CommandResult(
            ctx.command_id,
            results=(Outcome(0, "left", "read"), Outcome(1, "right", "read")),
            warnings=warnings,
            message=message,
            summary_items=summary,
            sections=sections,
            notes=tuple(notes),
            data=json_data,
        )
    except TextCommandFailure as failure:
        return error_result(ctx, failure)
    except Refused as exc:
        return error_result(ctx, map_refused(exc))


__all__ = [
    "DiffRequest",
    "DiffResult",
    "compute_text_diff",
    "ensure_diff_request",
    "run_diff",
    "validate_diff_request",
]
