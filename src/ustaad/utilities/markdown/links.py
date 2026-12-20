"""Markdown link extraction, classification, and local verification engine."""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import unquote

from ustaad.core.contracts import CommandResult, ExecutionContext, Outcome
from ustaad.core.paths import PathFacts, inspect_path, linked, local
from ustaad.core.protection import terminal_text
from ustaad.exit_codes import ExitCode
from ustaad.utilities.markdown._common import (
    MarkdownLink,
    ParsedMarkdown,
    Refused,
    TextCommandFailure,
    UnresolvedReference,
    error_result,
    map_refused,
    parse_markdown,
    read_input_safe,
    resolve_finding_budget,
    validate_input_path,
)

LinkFilter = Literal["all", "external", "internal", "anchor", "image"]
_VALID_FILTERS = frozenset({"all", "external", "internal", "anchor", "image"})


@dataclass(frozen=True)
class MarkdownLinksRequest:
    """Validated request shape for ``md.links``."""

    input_path: str
    link_type: str = "all"
    check_local: bool = False


@dataclass(frozen=True)
class LinkInspectionItem:
    """Extracted link or image paired with optional local check status."""

    link: MarkdownLink
    local_status: str | None = None


@dataclass(frozen=True)
class MarkdownLinksReport:
    """Bounded Markdown links analysis payload."""

    total_links: int
    total_matching: int
    external_count: int
    internal_count: int
    anchor_count: int
    other_count: int
    image_count: int
    duplicate_destinations: tuple[tuple[str, int], ...]
    unresolved_references: tuple[UnresolvedReference, ...]
    items: tuple[LinkInspectionItem, ...]
    truncated: bool
    broken_local_count: int


def ensure_markdown_links_request(data: object) -> MarkdownLinksRequest:
    """Validate incoming request object for ``md.links``."""
    if not isinstance(data, MarkdownLinksRequest):
        raise ValueError("markdown links request")
    return data


def _strip_query_and_fragment(destination: str) -> str:
    head = destination.split("#", 1)[0]
    return head.split("?", 1)[0].strip()


def _check_local_target(
    link: MarkdownLink,
    *,
    source_path: Path,
    base_anchors: frozenset[str],
    ctx: ExecutionContext,
    base_root: Path,
) -> str:
    if link.category == "external":
        return "unverified-external"
    if link.category == "other":
        return f"unverified-scheme ({link.scheme or 'other'})"
    if link.category == "anchor":
        raw_frag = link.destination.strip()[1:]
        if not raw_frag:
            return "invalid-anchor"
        if raw_frag in base_anchors or unquote(raw_frag) in base_anchors:
            return "ok"
        return "missing-anchor"

    raw_rel = _strip_query_and_fragment(link.destination)
    if not raw_rel:
        return "unverifiable"
    if "\x00" in raw_rel or any(ord(ch) < 32 for ch in raw_rel):
        return "unsafe"
    unquoted = unquote(raw_rel)
    if "\x00" in unquoted or any(ord(ch) < 32 for ch in unquoted):
        return "unsafe"
    rel_path = Path(unquoted)
    if rel_path.is_absolute() or rel_path.anchor or unquoted.startswith(("/", "\\")):
        return "unsafe"

    candidate = Path(os.path.normpath(source_path.parent / rel_path))
    try:
        local(candidate)
    except Refused:
        return "unsafe"
    if any(candidate.is_relative_to(prot) for prot in ctx.protected):
        return "unsafe"
    try:
        facts: PathFacts = inspect_path(
            base_root, candidate, ctx.budget, missing=True, content=False
        )
    except Refused as exc:
        if str(exc) != "protected":
            try:
                st = candidate.lstat()
                if not linked(st) and stat.S_ISDIR(st.st_mode):
                    return "directory"
            except OSError:
                pass
        return "unsafe"
    except OSError:
        return "unverifiable"
    if facts.object_id is None:
        return "missing"
    return "ok"


def analyze_markdown_links(
    parsed: ParsedMarkdown,
    *,
    link_type: str = "all",
    check_local: bool = False,
    source_path: Path | None = None,
    ctx: ExecutionContext | None = None,
    max_items: int = 200,
) -> MarkdownLinksReport:
    """Analyze extracted links and optionally verify safe relative local targets."""
    if link_type not in _VALID_FILTERS:
        raise TextCommandFailure(
            ExitCode.USAGE_ERROR,
            "invalid-link-type",
            f"Unsupported link filter '{link_type}'. "
            "Use all, external, internal, anchor, or image.",
        )

    all_links = parsed.links
    dest_counts: dict[str, int] = {}
    for item in all_links:
        dest_counts[item.destination] = dest_counts.get(item.destination, 0) + 1
    duplicates = tuple(
        sorted((dest, cnt) for dest, cnt in dest_counts.items() if cnt > 1)
    )

    if link_type == "all":
        filtered = list(all_links)
    elif link_type == "image":
        filtered = [item for item in all_links if item.kind == "image"]
    else:
        filtered = [item for item in all_links if item.category == link_type]

    anchors = frozenset(h.anchor for h in parsed.headings)
    base_root = (
        source_path.parent
        if source_path is not None
        and (
            ctx is None
            or ctx.root == ctx.root.parent
            or ctx.root == Path.home()
            or not source_path.is_relative_to(ctx.root)
        )
        else (ctx.root if ctx is not None else Path.cwd())
    )

    inspected: list[LinkInspectionItem] = []
    broken_local = 0
    truncated = len(filtered) > max_items
    for idx, item in enumerate(filtered):
        status: str | None = None
        if check_local and source_path is not None and ctx is not None:
            status = _check_local_target(
                item,
                source_path=source_path,
                base_anchors=anchors,
                ctx=ctx,
                base_root=base_root,
            )
            if status in {"missing", "missing-anchor", "invalid-anchor", "unsafe"}:
                broken_local += 1
        if idx < max_items:
            inspected.append(LinkInspectionItem(link=item, local_status=status))

    return MarkdownLinksReport(
        total_links=len(all_links),
        total_matching=len(filtered),
        external_count=sum(1 for i in all_links if i.category == "external"),
        internal_count=sum(1 for i in all_links if i.category == "internal"),
        anchor_count=sum(1 for i in all_links if i.category == "anchor"),
        other_count=sum(1 for i in all_links if i.category == "other"),
        image_count=sum(1 for i in all_links if i.kind == "image"),
        duplicate_destinations=duplicates,
        unresolved_references=parsed.unresolved_refs,
        items=tuple(inspected),
        truncated=truncated,
        broken_local_count=broken_local,
    )


def run_markdown_links(data: object, ctx: ExecutionContext) -> CommandResult:
    """Execute ``md.links`` read-only against a Markdown file."""
    request = ensure_markdown_links_request(data)
    try:
        if request.link_type not in _VALID_FILTERS:
            raise TextCommandFailure(
                ExitCode.USAGE_ERROR,
                "invalid-link-type",
                f"Unsupported link filter '{request.link_type}'. "
                "Use all, external, internal, anchor, or image.",
            )
        input_facts = validate_input_path(request.input_path, ctx)
        raw_bytes = read_input_safe(input_facts, ctx)
        parsed = parse_markdown(raw_bytes)
        max_items = resolve_finding_budget(ctx)
        report = analyze_markdown_links(
            parsed,
            link_type=request.link_type,
            check_local=request.check_local,
            source_path=input_facts.path,
            ctx=ctx,
            max_items=max_items,
        )

        sections: list[tuple[str, tuple[str, ...]]] = []
        if report.items:
            link_lines: list[str] = []
            for entry in report.items:
                lnk = entry.link
                tag = f"{lnk.kind}/{lnk.category}"
                suffix = f" -> [{entry.local_status}]" if entry.local_status else ""
                link_lines.append(
                    f"line {lnk.line} [{tag}]: {terminal_text(lnk.text)} "
                    f"-> {terminal_text(lnk.destination)}{suffix}"
                )
            sections.append(("LINKS", tuple(link_lines)))
        if report.unresolved_references:
            sections.append(
                (
                    "UNRESOLVED REFERENCES",
                    tuple(
                        f"line {ref.line}: {terminal_text(ref.text)}"
                        for ref in report.unresolved_references[:max_items]
                    ),
                )
            )
        if report.duplicate_destinations:
            sections.append(
                (
                    "DUPLICATE DESTINATIONS",
                    tuple(
                        f"{count}x {terminal_text(dest)}"
                        for dest, count in report.duplicate_destinations[:max_items]
                    ),
                )
            )

        warnings: tuple[str, ...] = (
            ("Link listing truncated at configured findings limit.",)
            if report.truncated
            else ()
        )
        summary = [
            ("Total links", str(report.total_links)),
            ("Matching filter", str(report.total_matching)),
            ("External URLs", str(report.external_count)),
            ("Internal paths", str(report.internal_count)),
            ("Document anchors", str(report.anchor_count)),
            ("Other schemes", str(report.other_count)),
            ("Images", str(report.image_count)),
            ("Duplicates", str(len(report.duplicate_destinations))),
            ("Unresolved refs", str(len(report.unresolved_references))),
        ]
        if request.check_local:
            summary.append(("Broken/unsafe local", str(report.broken_local_count)))

        json_links = [
            {
                "line": entry.link.line,
                "kind": entry.link.kind,
                "category": entry.link.category,
                "scheme": entry.link.scheme,
                "text": terminal_text(entry.link.text),
                "destination": terminal_text(entry.link.destination),
                **(
                    {"local_status": entry.local_status}
                    if entry.local_status is not None
                    else {}
                ),
            }
            for entry in report.items
        ]
        json_data: tuple[tuple[str, object], ...] = (
            ("file", str(input_facts.path)),
            ("filter", request.link_type),
            ("check_local", request.check_local),
            ("total_links", report.total_links),
            ("matching_count", report.total_matching),
            ("returned_count", len(report.items)),
            ("truncated", report.truncated),
            ("external_count", report.external_count),
            ("internal_count", report.internal_count),
            ("anchor_count", report.anchor_count),
            ("other_count", report.other_count),
            ("image_count", report.image_count),
            ("broken_local_count", report.broken_local_count),
            (
                "duplicate_destinations",
                [
                    {"destination": terminal_text(dest), "count": count}
                    for dest, count in report.duplicate_destinations
                ],
            ),
            (
                "unresolved_references",
                [
                    {
                        "line": ref.line,
                        "label": terminal_text(ref.label),
                        "reference": terminal_text(ref.ref_key),
                        "is_image": ref.is_image,
                    }
                    for ref in report.unresolved_references
                ],
            ),
            ("links", json_links),
        )
        msg = (
            "No links found."
            if report.total_matching == 0
            else f"Extracted {report.total_matching} link(s)."
        )
        return CommandResult(
            ctx.command_id,
            results=(Outcome(0, "input", "read"),),
            warnings=warnings,
            message=msg,
            summary_items=tuple(summary),
            sections=tuple(sections),
            notes=("Input file inspected read-only; no network requests made.",),
            data=json_data,
        )
    except TextCommandFailure as failure:
        return error_result(ctx, failure)
    except Refused as exc:
        return error_result(ctx, map_refused(exc))
