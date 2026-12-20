"""Deterministic, read-only Markdown validation and lint checking engine."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from ustaad.core.contracts import CommandResult, ExecutionContext, Finding, Outcome
from ustaad.core.protection import terminal_text
from ustaad.exit_codes import ExitCode
from ustaad.utilities.markdown._common import (
    ParsedMarkdown,
    Refused,
    TextCommandFailure,
    error_result,
    map_refused,
    parse_markdown,
    read_input_safe,
    resolve_finding_budget,
    validate_input_path,
)


@dataclass(frozen=True)
class MarkdownCheckRequest:
    """Validated request shape for ``md.check``."""

    input_path: str
    strict: bool = False


@dataclass(frozen=True)
class CheckIssue:
    """One deterministic Markdown lint or structural validation finding."""

    rule_id: str
    severity: Literal["error", "warning"]
    line: int
    kind: str
    message: str
    suggestion: str


def ensure_markdown_check_request(data: object) -> MarkdownCheckRequest:
    """Validate incoming request object for ``md.check``."""
    if not isinstance(data, MarkdownCheckRequest):
        raise ValueError("markdown check request")
    return data


def _record_blank_run(
    issues: list[CheckIssue], start: int | None, length: int
) -> tuple[int | None, int]:
    if length >= 2 and start is not None:
        issues.append(
            CheckIssue(
                rule_id="MD006",
                severity="warning",
                line=start + 1,
                kind="excessive-blank-lines",
                message=(
                    f"Excessive consecutive blank lines ({length}) "
                    f"starting at line {start + 1}."
                ),
                suggestion="Collapse consecutive blank lines to a single blank line.",
            )
        )
    return None, 0


def inspect_markdown_issues(parsed: ParsedMarkdown) -> list[CheckIssue]:
    """Collect structural and style findings deterministically from parsed AST/lines."""
    issues: list[CheckIssue] = []

    # MD001: Unclosed fenced code blocks.
    for fence_line in parsed.unclosed_fences:
        issues.append(
            CheckIssue(
                rule_id="MD001",
                severity="error",
                line=fence_line,
                kind="unclosed-fence",
                message=f"Unclosed fenced code block opened at line {fence_line}.",
                suggestion="Add a matching closing code fence delimiter.",
            )
        )

    # MD002: Malformed or unclosed recognized YAML front matter.
    if parsed.front_matter.present and parsed.front_matter.malformed_reason:
        issues.append(
            CheckIssue(
                rule_id="MD002",
                severity="error",
                line=1,
                kind="malformed-front-matter",
                message=parsed.front_matter.malformed_reason,
                suggestion=(
                    "Close front matter with '---' or '...' and verify "
                    "YAML mapping syntax."
                ),
            )
        )

    # MD003: Unresolved reference-style links or images.
    for ref in parsed.unresolved_refs:
        issues.append(
            CheckIssue(
                rule_id="MD003",
                severity="error",
                line=ref.line,
                kind="unresolved-reference-link",
                message=(
                    f"Unresolved reference '{terminal_text(ref.ref_key)}' "
                    f"at line {ref.line}."
                ),
                suggestion=(
                    "Define the reference destination or convert to an inline link."
                ),
            )
        )

    # MD004: Skipped heading levels & MD005: Duplicate heading base anchors.
    prev_level: int | None = None
    seen_base_slugs: dict[str, int] = {}
    for heading in parsed.headings:
        if prev_level is not None and heading.level > prev_level + 1:
            issues.append(
                CheckIssue(
                    rule_id="MD004",
                    severity="warning",
                    line=heading.line,
                    kind="skipped-heading-level",
                    message=(
                        f"Heading level jumped from h{prev_level} to h{heading.level} "
                        f"at line {heading.line}."
                    ),
                    suggestion=(
                        "Increase heading levels by at most one level at a time."
                    ),
                )
            )
        prev_level = heading.level
        first_line = seen_base_slugs.get(heading.base_slug)
        if first_line is not None:
            issues.append(
                CheckIssue(
                    rule_id="MD005",
                    severity="warning",
                    line=heading.line,
                    kind="duplicate-heading-anchor",
                    message=(
                        f"Duplicate heading anchor "
                        f"'#{terminal_text(heading.base_slug)}' "
                        f"(first defined at line {first_line})."
                    ),
                    suggestion=(
                        "Rename duplicate headings or disambiguate section titles."
                    ),
                )
            )
        else:
            seen_base_slugs[heading.base_slug] = heading.line

    # MD006 & MD007: Blank line runs and trailing whitespace outside protected contexts.
    blank_run_start: int | None = None
    blank_run_len = 0
    for idx, (content, _) in enumerate(parsed.lines):
        if idx in parsed.protected_lines:
            blank_run_start, blank_run_len = _record_blank_run(
                issues, blank_run_start, blank_run_len
            )
            continue

        if content.strip(" \t") == "":
            if blank_run_len == 0:
                blank_run_start = idx
            blank_run_len += 1
        else:
            blank_run_start, blank_run_len = _record_blank_run(
                issues, blank_run_start, blank_run_len
            )

        if idx not in parsed.hardbreak_lines and content.rstrip(" \t") != content:
            issues.append(
                CheckIssue(
                    rule_id="MD007",
                    severity="warning",
                    line=idx + 1,
                    kind="trailing-whitespace",
                    message=f"Unnecessary trailing whitespace at line {idx + 1}.",
                    suggestion=(
                        "Trim trailing spaces and tabs outside hard line breaks."
                    ),
                )
            )

    _record_blank_run(issues, blank_run_start, blank_run_len)

    issues.sort(key=lambda i: (i.line, 0 if i.severity == "error" else 1, i.rule_id))
    return issues


def run_markdown_check(data: object, ctx: ExecutionContext) -> CommandResult:
    """Execute ``md.check`` read-only against a Markdown file."""
    request = ensure_markdown_check_request(data)
    try:
        input_facts = validate_input_path(request.input_path, ctx)
        raw_bytes = read_input_safe(input_facts, ctx)
        parsed = parse_markdown(raw_bytes)
        all_issues = inspect_markdown_issues(parsed)

        error_count = sum(1 for item in all_issues if item.severity == "error")
        warning_count = len(all_issues) - error_count
        cap = resolve_finding_budget(ctx)

        if len(all_issues) > cap and not request.strict and error_count > 0:
            # Preserve error findings within cap so failure code 1 stays intact.
            error_items = [i for i in all_issues if i.severity == "error"]
            warn_items = [i for i in all_issues if i.severity != "error"]
            kept = (error_items + warn_items)[:cap]
            kept.sort(
                key=lambda i: (i.line, 0 if i.severity == "error" else 1, i.rule_id)
            )
            truncated = True
        else:
            kept = all_issues[:cap]
            truncated = len(all_issues) > cap

        core_findings = tuple(
            Finding(
                kind=item.kind,
                severity=item.severity,
                item=f"line:{item.line}",
                code=(
                    ExitCode.VALIDATION_FAILURE
                    if (item.severity == "error" or request.strict)
                    else None
                ),
            )
            for item in kept
        )

        sections: tuple[tuple[str, tuple[str, ...]], ...] = ()
        if kept:
            sections = (
                (
                    "FINDINGS",
                    tuple(
                        f"{i.rule_id} [{i.severity}] line {i.line}: "
                        f"{terminal_text(i.message)} -> {terminal_text(i.suggestion)}"
                        for i in kept
                    ),
                ),
            )

        warnings: tuple[str, ...] = (
            ("Check findings truncated at configured limit.",) if truncated else ()
        )
        failed = error_count > 0 or (request.strict and warning_count > 0)
        if not all_issues:
            message = "No Markdown issues found."
        elif failed:
            message = (
                f"Validation failed with {error_count} error(s) "
                f"and {warning_count} warning(s)."
            )
        else:
            message = (
                f"Check passed with {warning_count} warning(s); "
                "run --strict to fail on warnings."
            )

        summary = (
            ("Mode", "Strict" if request.strict else "Default"),
            ("Total findings", str(len(all_issues))),
            ("Errors", str(error_count)),
            ("Warnings", str(warning_count)),
            ("Returned findings", str(len(kept))),
            ("Truncated", "Yes" if truncated else "No"),
        )
        json_data: tuple[tuple[str, object], ...] = (
            ("file", str(input_facts.path)),
            ("strict", request.strict),
            ("total_findings", len(all_issues)),
            ("error_count", error_count),
            ("warning_count", warning_count),
            ("returned_count", len(kept)),
            ("truncated", truncated),
            (
                "findings_detail",
                [
                    {
                        "rule_id": i.rule_id,
                        "severity": i.severity,
                        "line": i.line,
                        "kind": i.kind,
                        "message": terminal_text(i.message),
                        "suggestion": terminal_text(i.suggestion),
                    }
                    for i in kept
                ],
            ),
        )
        return CommandResult(
            ctx.command_id,
            results=(Outcome(0, "input", "read"),),
            findings=core_findings,
            warnings=warnings,
            message=message,
            summary_items=summary,
            sections=sections,
            notes=("Input file inspected read-only.",),
            data=json_data,
        )
    except TextCommandFailure as failure:
        return error_result(ctx, failure)
    except Refused as exc:
        return error_result(ctx, map_refused(exc))
