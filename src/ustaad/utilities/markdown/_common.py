"""Shared Markdown parsing, safety bounds, front matter, heading, and link helpers."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast

from markdown_it import MarkdownIt
from markdown_it.common.utils import normalizeReference
from markdown_it.token import Token

from ustaad.core.contracts import ExecutionContext
from ustaad.core.limits import Refused
from ustaad.core.paths import PathFacts, inspect_path
from ustaad.exit_codes import ExitCode
from ustaad.utilities.text._common import (
    UTF8_BOM,
    TextCommandFailure,
    build_read_grants,
    build_targets,
    build_write_execution,
    clean_interactive_path,
    decode_strict_utf8,
    encode_utf8_with_bom,
    error_result,
    execute_safe_write,
    format_byte_size,
    map_refused,
    preflight_input_path,
    preflight_output_path,
    read_input_safe,
    resolve_user_path,
    split_lines,
    validate_input_path,
    validate_output_path,
)

MAX_MD_TOKENS = 200_000
MAX_MD_NESTING = 64
DEFAULT_MAX_FINDINGS = 200

_YAML_KEY_RE = re.compile(r"""^\s*(?:[A-Za-z0-9_.-]+|"[^"]+"|'[^']+')\s*:(?:\s.*)?$""")
_YAML_SEQ_RE = re.compile(r"^\s*-(?:\s.*)?$")
_SCHEME_RE = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]{1,}):")
_FENCE_CLOSE_RE = re.compile(r"^\s*(?:>\s*)*(?:(`{3,})|(~{3,}))\s*$")
_UNRESOLVED_REF_RE = re.compile(
    r"(?P<bang>!)?\[(?P<text>[^\[\]\n]+?)\]\[(?P<ref>[^\[\]\n]*)\]"
)


@dataclass(frozen=True)
class FrontMatterInfo:
    """Leading YAML front matter boundary and validation state."""

    present: bool
    closed: bool
    start_line: int
    end_line: int | None
    body_start_line: int
    malformed_reason: str | None = None


@dataclass(frozen=True)
class MarkdownHeading:
    """Extracted heading with 1-based line number and GitHub-style slug."""

    level: int
    text: str
    base_slug: str
    anchor: str
    line: int
    style: Literal["atx", "setext"]


@dataclass(frozen=True)
class MarkdownLink:
    """Extracted link or image reference in document order."""

    kind: Literal["inline", "reference", "autolink", "image"]
    text: str
    destination: str
    category: Literal["external", "internal", "anchor", "other"]
    line: int
    scheme: str | None = None


@dataclass(frozen=True)
class UnresolvedReference:
    """Reference-style link/image whose label has no matching definition."""

    label: str
    ref_key: str
    text: str
    line: int
    is_image: bool


@dataclass(frozen=True)
class ParsedMarkdown:
    """Parsed CommonMark + GFM-table document with line-mapped metadata."""

    raw_bytes: bytes
    text: str
    has_bom: bool
    has_final_newline: bool
    lines: tuple[tuple[str, str], ...]
    front_matter: FrontMatterInfo
    tokens: tuple[Token, ...]
    references: dict[str, dict[str, object]]
    protected_lines: frozenset[int]
    hardbreak_lines: frozenset[int]
    unclosed_fences: tuple[int, ...]
    headings: tuple[MarkdownHeading, ...]
    links: tuple[MarkdownLink, ...]
    unresolved_refs: tuple[UnresolvedReference, ...]


def create_markdown_parser(*, max_nesting: int = MAX_MD_NESTING) -> MarkdownIt:
    """Create a CommonMark parser with GFM pipe tables and bounded nesting."""
    # Allow max_nesting + 1 internally so parse_markdown detects overflow cleanly.
    return MarkdownIt("commonmark", {"maxNesting": max_nesting + 1}).enable("table")


def _balanced_inline_quotes_and_brackets(text: str) -> bool:
    quote: str | None = None
    stack: list[str] = []
    i = 0
    while i < len(text):
        ch = text[i]
        if quote is not None:
            if quote == '"' and ch == "\\":
                i += 2
                continue
            if ch == quote:
                if quote == "'" and i + 1 < len(text) and text[i + 1] == "'":
                    i += 2
                    continue
                quote = None
            i += 1
            continue
        if ch == "#" and (i == 0 or text[i - 1].isspace()):
            break
        if ch in {'"', "'"}:
            quote = ch
        elif ch in {"[", "{"}:
            stack.append("]" if ch == "[" else "}")
        elif ch in {"]", "}"}:
            if not stack or stack[-1] != ch:
                return False
            stack.pop()
        i += 1
    return quote is None and not stack


def _inspect_yaml_interior(interior: list[str]) -> tuple[bool, str | None]:
    has_mapping_or_seq = False
    block_scalar_indent: int | None = None
    for line in interior:
        if "\t" in line[: len(line) - len(line.lstrip())]:
            return (
                has_mapping_or_seq,
                "Tab indentation is invalid in YAML front matter.",
            )
        stripped = line.strip()
        if not stripped:
            continue
        indent = len(line) - len(line.lstrip(" "))
        if block_scalar_indent is not None:
            if indent > block_scalar_indent:
                continue
            block_scalar_indent = None
        if stripped.startswith("#"):
            continue
        if _YAML_KEY_RE.match(line):
            has_mapping_or_seq = True
            _, _, rhs = line.partition(":")
            rhs_clean = rhs.strip()
            if rhs_clean in {"|", ">", "|-", ">-", "|+", ">+"}:
                block_scalar_indent = indent
                continue
            if not _balanced_inline_quotes_and_brackets(rhs_clean):
                return True, "Unclosed quote or bracket in YAML front matter."
            continue
        if _YAML_SEQ_RE.match(line):
            has_mapping_or_seq = True
            item_val = stripped[1:].strip()
            if item_val and not _balanced_inline_quotes_and_brackets(item_val):
                return True, "Unclosed quote or bracket in YAML front matter list."
            continue
        if indent == 0:
            return has_mapping_or_seq, (
                "Invalid top-level YAML front matter syntax (missing ':' key)."
            )
    return has_mapping_or_seq, None


def extract_front_matter(lines: list[tuple[str, str]]) -> FrontMatterInfo:
    """Conservatively recognize leading opaque YAML front matter boundaries."""
    if not lines:
        return FrontMatterInfo(False, False, 0, None, 0)
    first = lines[0][0]
    if first.rstrip(" \t") != "---":
        return FrontMatterInfo(False, False, 0, None, 0)

    close_idx: int | None = None
    for idx in range(1, len(lines)):
        candidate = lines[idx][0]
        if candidate.startswith((" ", "\t")):
            continue
        if candidate.rstrip(" \t") in {"---", "..."}:
            close_idx = idx
            break

    if close_idx is not None:
        interior = [content for content, _ in lines[1:close_idx]]
        has_yaml, malformed = _inspect_yaml_interior(interior)
        if not interior:
            return FrontMatterInfo(True, True, 0, close_idx, close_idx + 1)
        if not has_yaml and (
            lines[1][0].strip() == "" or lines[1][0].lstrip().startswith(("#", ">"))
        ):
            # Avoid misclassifying ordinary horizontal rules around headings/prose.
            return FrontMatterInfo(False, False, 0, None, 0)
        if has_yaml or malformed is not None:
            return FrontMatterInfo(True, True, 0, close_idx, close_idx + 1, malformed)
        return FrontMatterInfo(False, False, 0, None, 0)

    # No closing delimiter found: recognize only if line 1 clearly begins YAML metadata.
    if len(lines) >= 2 and (
        _YAML_KEY_RE.match(lines[1][0]) or _YAML_SEQ_RE.match(lines[1][0])
    ):
        return FrontMatterInfo(
            True,
            False,
            0,
            None,
            len(lines),
            "Unclosed YAML front matter block starting at line 1.",
        )
    return FrontMatterInfo(False, False, 0, None, 0)


def slugify_heading(text: str) -> str:
    """Generate a deterministic GitHub-style anchor slug from heading text."""
    out: list[str] = []
    for ch in text.lower():
        if ch in {"-", "_"}:
            out.append(ch)
        elif ch == " ":
            out.append("-")
        else:
            cat = unicodedata.category(ch)
            if cat[0] in {"L", "M", "N"}:
                out.append(ch)
    slug = "".join(out)
    return slug if slug else "section"


def classify_destination(
    destination: str,
) -> tuple[Literal["external", "internal", "anchor", "other"], str | None]:
    """Classify a destination URL/path conservatively without network access."""
    dest = destination.strip()
    if dest.startswith("#"):
        return "anchor", None
    match = _SCHEME_RE.match(dest)
    if match:
        scheme = match.group(1).lower()
        if scheme in {"http", "https"}:
            return "external", scheme
        return "other", scheme
    return "internal", None


def _image_alt_text(tok: Token) -> str:
    if tok.children:
        parts: list[str] = []
        for child in tok.children:
            if child.type in {"text", "code_inline"}:
                parts.append(child.content)
            elif child.type in {"softbreak", "hardbreak"}:
                parts.append(" ")
        text = "".join(parts).strip()
        if text:
            return text
    return tok.content.strip()


def _inline_child_text(children: list[Token]) -> str:
    parts: list[str] = []
    for child in children:
        if child.type in {"text", "code_inline"}:
            parts.append(child.content)
        elif child.type == "image":
            alt = _image_alt_text(child)
            if alt:
                parts.append(alt)
        elif child.type in {"softbreak", "hardbreak"}:
            parts.append(" ")
    return "".join(parts).strip()


def _link_kind(
    open_tok: Token, inline_raw: str, label_text: str, destination: str
) -> Literal["inline", "reference", "autolink"]:
    if open_tok.info == "auto" or open_tok.markup == "autolink":
        return "autolink"
    if f"]({destination}" in inline_raw or f"](<{destination}>" in inline_raw:
        return "inline"
    if label_text and f"[{label_text}](" in inline_raw:
        return "inline"
    return "reference"


def _is_fence_closed(
    tok: Token, lines: list[tuple[str, str]], body_offset: int
) -> bool:
    if tok.map is None or not tok.markup:
        return True
    start = tok.map[0] + body_offset
    end = tok.map[1] + body_offset
    if end - 1 <= start or end - 1 >= len(lines):
        return False
    closing_line = lines[end - 1][0]
    match = _FENCE_CLOSE_RE.match(closing_line)
    if match is None:
        return False
    fence_str = match.group(1) or match.group(2) or ""
    return fence_str.startswith(tok.markup[0]) and len(fence_str) >= len(tok.markup)


def parse_markdown(
    raw_bytes: bytes,
    *,
    label: str = "Input file",
    max_nesting: int = MAX_MD_NESTING,
    max_tokens: int = MAX_MD_TOKENS,
) -> ParsedMarkdown:
    """Decode strict UTF-8 and parse CommonMark + GFM pipe tables safely."""
    text, has_bom = decode_strict_utf8(raw_bytes, label=label)
    lines = split_lines(text)
    has_final_newline = bool(lines and lines[-1][1] != "")
    front_matter = extract_front_matter(lines)

    body_offset = front_matter.body_start_line
    protected: set[int] = set()
    if front_matter.present:
        end_fm = (
            front_matter.end_line
            if front_matter.closed and front_matter.end_line is not None
            else len(lines) - 1
        )
        protected.update(range(front_matter.start_line, end_fm + 1))

    if body_offset >= len(lines):
        return ParsedMarkdown(
            raw_bytes=raw_bytes,
            text=text,
            has_bom=has_bom,
            has_final_newline=has_final_newline,
            lines=tuple(lines),
            front_matter=front_matter,
            tokens=(),
            references={},
            protected_lines=frozenset(protected),
            hardbreak_lines=frozenset(),
            unclosed_fences=(),
            headings=(),
            links=(),
            unresolved_refs=(),
        )

    body_src = "\n".join(content for content, _ in lines[body_offset:])
    if lines[-1][1]:
        body_src += "\n"
    parser = create_markdown_parser(max_nesting=max_nesting)
    env: dict[str, object] = {}
    tokens = parser.parse(body_src, env)
    if len(tokens) > max_tokens:
        raise TextCommandFailure(
            ExitCode.SAFETY_REFUSAL,
            "limit-exceeded",
            "Markdown token count exceeds configured resource limit.",
        )
    max_level = max((tok.level for tok in tokens), default=0)
    if max_level >= max_nesting:
        raise TextCommandFailure(
            ExitCode.SAFETY_REFUSAL,
            "limit-exceeded",
            "Markdown nesting depth exceeds configured resource limit.",
        )

    references = cast(dict[str, dict[str, object]], env.get("references") or {})
    hardbreaks: set[int] = set()
    unclosed_fences: list[int] = []
    headings: list[MarkdownHeading] = []
    links: list[MarkdownLink] = []
    unresolved: list[UnresolvedReference] = []
    seen_slugs: dict[str, int] = {}
    seen_anchors: set[str] = set()

    idx = 0
    n_tokens = len(tokens)
    while idx < n_tokens:
        tok = tokens[idx]
        if tok.type in {"fence", "code_block", "html_block"} and tok.map is not None:
            protected.update(range(tok.map[0] + body_offset, tok.map[1] + body_offset))
            if tok.type == "fence" and not _is_fence_closed(tok, lines, body_offset):
                unclosed_fences.append(tok.map[0] + body_offset + 1)
        elif tok.type == "table_open" and tok.map is not None:
            protected.update(range(tok.map[0] + body_offset, tok.map[1] + body_offset))
        elif tok.type == "heading_open" and tok.map is not None:
            level = int(tok.tag[1:])
            style: Literal["atx", "setext"] = (
                "setext" if tok.markup and tok.markup[0] in {"=", "-"} else "atx"
            )
            heading_line = tok.map[0] + body_offset + 1
            heading_text = ""
            if idx + 1 < n_tokens and tokens[idx + 1].type == "inline":
                heading_text = _inline_child_text(tokens[idx + 1].children or [])
            base_slug = slugify_heading(heading_text)
            if base_slug not in seen_anchors:
                anchor = base_slug
                seen_slugs[base_slug] = 0
            else:
                suffix = seen_slugs.get(base_slug, 0) + 1
                while f"{base_slug}-{suffix}" in seen_anchors:
                    suffix += 1
                seen_slugs[base_slug] = suffix
                anchor = f"{base_slug}-{suffix}"
            seen_anchors.add(anchor)
            headings.append(
                MarkdownHeading(
                    level=level,
                    text=heading_text,
                    base_slug=base_slug,
                    anchor=anchor,
                    line=heading_line,
                    style=style,
                )
            )
        elif tok.type == "inline" and tok.map is not None and tok.children:
            cur_line = tok.map[0] + body_offset
            max_line = max(cur_line, tok.map[1] - 1 + body_offset)
            children = tok.children
            c_idx = 0
            link_stack: list[tuple[Token, int, list[Token]]] = []
            while c_idx < len(children):
                child = children[c_idx]
                if child.type == "hardbreak":
                    hardbreaks.add(cur_line)
                    cur_line = min(cur_line + 1, max_line)
                elif child.type == "softbreak":
                    cur_line = min(cur_line + 1, max_line)
                elif child.type in {"code_inline", "html_inline"}:
                    cur_line = min(cur_line + child.content.count("\n"), max_line)
                elif child.type == "link_open":
                    link_stack.append((child, cur_line + 1, []))
                elif child.type == "link_close" and link_stack:
                    open_tok, start_line, inner = link_stack.pop()
                    href = str(open_tok.attrGet("href") or "")
                    label_text = _inline_child_text(inner)
                    kind = _link_kind(open_tok, tok.content, label_text, href)
                    cat, scheme = classify_destination(href)
                    links.append(
                        MarkdownLink(
                            kind=kind,
                            text=label_text or href,
                            destination=href,
                            category=cat,
                            line=start_line,
                            scheme=scheme,
                        )
                    )
                else:
                    if link_stack:
                        link_stack[-1][2].append(child)
                    if child.type == "image":
                        src = str(child.attrGet("src") or "")
                        alt = _image_alt_text(child)
                        cat, scheme = classify_destination(src)
                        links.append(
                            MarkdownLink(
                                kind="image",
                                text=alt or src,
                                destination=src,
                                category=cat,
                                line=cur_line + 1,
                                scheme=scheme,
                            )
                        )
                    elif (
                        child.type == "text"
                        and child.info != "escape"
                        and not link_stack
                        and "[" in child.content
                    ):
                        for m in _UNRESOLVED_REF_RE.finditer(child.content):
                            ref_raw = m.group("ref") or m.group("text")
                            norm_key = normalizeReference(ref_raw)
                            if norm_key not in references:
                                unresolved.append(
                                    UnresolvedReference(
                                        label=m.group("text"),
                                        ref_key=ref_raw,
                                        text=m.group(0),
                                        line=cur_line + 1,
                                        is_image=bool(m.group("bang")),
                                    )
                                )
                c_idx += 1
        idx += 1

    return ParsedMarkdown(
        raw_bytes=raw_bytes,
        text=text,
        has_bom=has_bom,
        has_final_newline=has_final_newline,
        lines=tuple(lines),
        front_matter=front_matter,
        tokens=tuple(tokens),
        references=references,
        protected_lines=frozenset(protected),
        hardbreak_lines=frozenset(hardbreaks),
        unclosed_fences=tuple(unclosed_fences),
        headings=tuple(headings),
        links=tuple(links),
        unresolved_refs=tuple(unresolved),
    )


def verify_local_path_safety(
    target: Path,
    base_dir: Path,
    ctx: ExecutionContext,
) -> PathFacts | None:
    """Validate an internal relative destination via shared path-safety rules."""
    resolved = base_dir / target
    return inspect_path(base_dir, resolved, ctx.budget, missing=True, content=False)


def resolve_finding_budget(ctx: ExecutionContext) -> int:
    """Return bounded finding limit honoring both policy ceiling and user config."""
    return max(1, min(ctx.budget.limits.findings, DEFAULT_MAX_FINDINGS))


__all__ = [
    "DEFAULT_MAX_FINDINGS",
    "MAX_MD_NESTING",
    "MAX_MD_TOKENS",
    "UTF8_BOM",
    "FrontMatterInfo",
    "MarkdownHeading",
    "MarkdownLink",
    "ParsedMarkdown",
    "Refused",
    "TextCommandFailure",
    "UnresolvedReference",
    "build_read_grants",
    "build_targets",
    "build_write_execution",
    "classify_destination",
    "clean_interactive_path",
    "create_markdown_parser",
    "decode_strict_utf8",
    "encode_utf8_with_bom",
    "error_result",
    "execute_safe_write",
    "extract_front_matter",
    "format_byte_size",
    "map_refused",
    "parse_markdown",
    "preflight_input_path",
    "preflight_output_path",
    "read_input_safe",
    "resolve_finding_budget",
    "resolve_user_path",
    "slugify_heading",
    "split_lines",
    "validate_input_path",
    "validate_output_path",
    "verify_local_path_safety",
]
