"""Reusable, framework-independent literal text search utility."""

from __future__ import annotations

import re
from dataclasses import dataclass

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
class SearchRequest:
    """Request parameters for literal text search."""

    input_path: str
    query: str
    ignore_case: bool = False
    count_only: bool = False


@dataclass(frozen=True)
class SearchMatch:
    """Single matching logical line with 1-based line number and occurrence count."""

    line_number: int
    occurrences: int
    text: str


@dataclass(frozen=True)
class SearchResult:
    """Bounded search output and exact line/occurrence counts."""

    matching_lines: int
    occurrences: int
    matches: tuple[SearchMatch, ...]
    truncated: bool


def ensure_search_request(data: object) -> SearchRequest:
    """Verify request object type for registry descriptor validation."""
    if not isinstance(data, SearchRequest):
        raise ValueError("search request")
    return data


def validate_search_request(data: object) -> SearchRequest:
    """Validate search query before reading the input file."""
    request = ensure_search_request(data)
    if request.query == "":
        raise TextCommandFailure(
            ExitCode.USAGE_ERROR,
            "empty-query",
            "Search query cannot be empty.",
            "Pass a non-empty literal search string with --query.",
        )
    return request


def search_text_bytes(
    raw: bytes,
    query: str,
    *,
    ignore_case: bool = False,
    max_matches: int = 1000,
    budget: Budget | None = None,
) -> SearchResult:
    """Decode strict UTF-8 and search for literal occurrences with bounded matches."""
    if query == "":
        raise TextCommandFailure(
            ExitCode.USAGE_ERROR,
            "empty-query",
            "Search query cannot be empty.",
            "Pass a non-empty literal search string with --query.",
        )
    text, _ = decode_strict_utf8(raw, label="Input file")
    lines = split_lines(text)
    pattern = re.compile(re.escape(query), re.IGNORECASE) if ignore_case else None

    matching_lines = 0
    total_occurrences = 0
    matches: list[SearchMatch] = []
    truncated = False

    for line_no, (content, _) in enumerate(lines, start=1):
        if budget is not None and line_no % 1000 == 0:
            budget.checkpoint()
        count = (
            len(pattern.findall(content))
            if pattern is not None
            else content.count(query)
        )
        if count > 0:
            matching_lines += 1
            total_occurrences += count
            if len(matches) < max_matches:
                matches.append(SearchMatch(line_no, count, content))
            else:
                truncated = True

    return SearchResult(
        matching_lines=matching_lines,
        occurrences=total_occurrences,
        matches=tuple(matches),
        truncated=truncated,
    )


def run_search(data: object, ctx: ExecutionContext) -> CommandResult:
    """Shared command handler for ``text.search`` across CLI and interactive mode."""
    try:
        request = validate_search_request(data)
        input_facts = validate_input_path(request.input_path, ctx)
        raw = read_input_safe(input_facts, ctx)
        search_res = search_text_bytes(
            raw,
            request.query,
            ignore_case=request.ignore_case,
            max_matches=ctx.budget.limits.findings,
            budget=ctx.budget,
        )
        returned_count = 0 if request.count_only else len(search_res.matches)
        truncated_display = search_res.truncated and not request.count_only

        summary: list[tuple[str, str]] = [
            ("Matching lines", str(search_res.matching_lines)),
            ("Occurrences", str(search_res.occurrences)),
        ]
        if not request.count_only:
            summary.append(("Returned lines", str(returned_count)))
            summary.append(("Truncated", "Yes" if truncated_display else "No"))

        sections: tuple[tuple[str, tuple[str, ...]], ...] = ()
        if not request.count_only and search_res.matches:
            match_lines = tuple(
                f"{m.line_number}: {m.text}" for m in search_res.matches
            )
            sections = (("MATCHES", match_lines),)

        warnings: tuple[str, ...] = (
            ("Match output truncated at configured findings limit.",)
            if truncated_display
            else ()
        )
        message = (
            "No matches found."
            if search_res.matching_lines == 0
            else (
                f"Found {search_res.occurrences} occurrence(s) "
                f"across {search_res.matching_lines} line(s)."
            )
        )
        json_matches = (
            []
            if request.count_only
            else [
                {"line": m.line_number, "occurrences": m.occurrences, "text": m.text}
                for m in search_res.matches
            ]
        )
        json_data: tuple[tuple[str, object], ...] = (
            ("file", str(input_facts.path)),
            ("query", request.query),
            ("ignore_case", request.ignore_case),
            ("count_only", request.count_only),
            ("matching_lines", search_res.matching_lines),
            ("occurrences", search_res.occurrences),
            ("returned_matches", returned_count),
            ("truncated", truncated_display),
            ("matches", json_matches),
        )
        return CommandResult(
            ctx.command_id,
            results=(Outcome(0, "input", "read"),),
            warnings=warnings,
            message=message,
            summary_items=tuple(summary),
            sections=sections,
            notes=("Input file inspected read-only.",),
            data=json_data,
        )
    except TextCommandFailure as failure:
        return error_result(ctx, failure)
    except Refused as exc:
        return error_result(ctx, map_refused(exc))


__all__ = [
    "SearchMatch",
    "SearchRequest",
    "SearchResult",
    "ensure_search_request",
    "run_search",
    "search_text_bytes",
    "validate_search_request",
]
