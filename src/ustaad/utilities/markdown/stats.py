"""Markdown document and structural statistics utility engine."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ustaad.core.contracts import CommandResult, ExecutionContext, Outcome
from ustaad.utilities.markdown._common import (
    ParsedMarkdown,
    Refused,
    TextCommandFailure,
    error_result,
    format_byte_size,
    map_refused,
    parse_markdown,
    read_input_safe,
    validate_input_path,
)

READING_WPM = 200


@dataclass(frozen=True)
class MarkdownStatsRequest:
    """Validated request shape for ``md.stats``."""

    input_path: str


@dataclass(frozen=True)
class MarkdownStats:
    """Comprehensive document, structural, and prose statistics."""

    file_size_bytes: int
    total_lines: int
    non_empty_lines: int
    blank_lines: int
    character_count: int
    has_bom: bool
    has_final_newline: bool
    lf_lines: int
    crlf_lines: int
    cr_lines: int
    total_headings: int
    heading_counts: tuple[tuple[str, int], ...]
    paragraph_count: int
    ordered_list_count: int
    unordered_list_count: int
    list_item_count: int
    blockquote_count: int
    fenced_code_block_count: int
    indented_code_block_count: int
    inline_code_count: int
    table_count: int
    link_count: int
    image_count: int
    horizontal_rule_count: int
    front_matter_present: bool
    prose_word_count: int
    reading_time_minutes: float
    code_languages: tuple[tuple[str, int], ...]


def ensure_markdown_stats_request(data: object) -> MarkdownStatsRequest:
    """Validate incoming request object for ``md.stats``."""
    if not isinstance(data, MarkdownStatsRequest):
        raise ValueError("markdown stats request")
    return data


def _count_prose_words(parsed: ParsedMarkdown) -> tuple[int, int]:
    """Return ``(prose_word_count, inline_code_count)`` without double counting."""
    words = 0
    inline_code = 0
    for tok in parsed.tokens:
        if tok.type != "inline" or not tok.children:
            continue
        for child in tok.children:
            if child.type == "code_inline":
                inline_code += 1
            elif child.type == "text":
                for piece in child.content.split():
                    if any(ch.isalnum() for ch in piece):
                        words += 1
    return words, inline_code


def compute_markdown_stats(raw_bytes: bytes) -> MarkdownStats:
    """Calculate deterministic Markdown document, structural, and content statistics."""
    parsed = parse_markdown(raw_bytes)
    lines = parsed.lines
    total_lines = len(lines)
    non_empty = sum(1 for content, _ in lines if content.strip(" \t") != "")
    blank = total_lines - non_empty

    lf_count = sum(1 for _, eol in lines if eol == "\n")
    crlf_count = sum(1 for _, eol in lines if eol == "\r\n")
    cr_count = sum(1 for _, eol in lines if eol == "\r")

    heading_map: dict[str, int] = {f"h{i}": 0 for i in range(1, 7)}
    for h in parsed.headings:
        heading_map[f"h{h.level}"] += 1

    paragraphs = 0
    ordered_lists = 0
    unordered_lists = 0
    list_items = 0
    blockquotes = 0
    fenced_blocks = 0
    indented_blocks = 0
    tables = 0
    hrs = 0
    lang_counts: dict[str, int] = {}

    for tok in parsed.tokens:
        ttype = tok.type
        if ttype == "paragraph_open" and not tok.hidden:
            paragraphs += 1
        elif ttype == "ordered_list_open":
            ordered_lists += 1
        elif ttype == "bullet_list_open":
            unordered_lists += 1
        elif ttype == "list_item_open":
            list_items += 1
        elif ttype == "blockquote_open":
            blockquotes += 1
        elif ttype == "fence":
            fenced_blocks += 1
            lang = tok.info.strip().split()[0].lower() if tok.info.strip() else ""
            key = lang if lang else "(unspecified)"
            lang_counts[key] = lang_counts.get(key, 0) + 1
        elif ttype == "code_block":
            indented_blocks += 1
        elif ttype == "table_open":
            tables += 1
        elif ttype == "hr":
            hrs += 1

    prose_words, inline_code = _count_prose_words(parsed)
    link_count = sum(1 for item in parsed.links if item.kind != "image")
    image_count = sum(1 for item in parsed.links if item.kind == "image")
    reading_minutes = 0.0 if prose_words == 0 else round(prose_words / READING_WPM, 2)

    return MarkdownStats(
        file_size_bytes=len(raw_bytes),
        total_lines=total_lines,
        non_empty_lines=non_empty,
        blank_lines=blank,
        character_count=len(parsed.text),
        has_bom=parsed.has_bom,
        has_final_newline=parsed.has_final_newline,
        lf_lines=lf_count,
        crlf_lines=crlf_count,
        cr_lines=cr_count,
        total_headings=len(parsed.headings),
        heading_counts=tuple(heading_map.items()),
        paragraph_count=paragraphs,
        ordered_list_count=ordered_lists,
        unordered_list_count=unordered_lists,
        list_item_count=list_items,
        blockquote_count=blockquotes,
        fenced_code_block_count=fenced_blocks,
        indented_code_block_count=indented_blocks,
        inline_code_count=inline_code,
        table_count=tables,
        link_count=link_count,
        image_count=image_count,
        horizontal_rule_count=hrs,
        front_matter_present=parsed.front_matter.present,
        prose_word_count=prose_words,
        reading_time_minutes=reading_minutes,
        code_languages=tuple(sorted(lang_counts.items())),
    )


def _format_reading_time(words: int) -> str:
    if words == 0:
        return "0 min"
    if words < READING_WPM:
        return "< 1 min"
    return f"{round(words / READING_WPM)} min"


def run_markdown_stats(data: object, ctx: ExecutionContext) -> CommandResult:
    """Execute ``md.stats`` read-only against a Markdown file."""
    request = ensure_markdown_stats_request(data)
    try:
        input_facts = validate_input_path(request.input_path, ctx)
        raw_bytes = read_input_safe(input_facts, ctx)
        stats = compute_markdown_stats(raw_bytes)
        display_path = str(Path(input_facts.path))
        heading_breakdown = ", ".join(f"{k}:{v}" for k, v in stats.heading_counts if v)
        sections: list[tuple[str, tuple[str, ...]]] = []
        if heading_breakdown:
            sections.append(("HEADINGS BY LEVEL", (heading_breakdown,)))
        if stats.code_languages:
            sections.append(
                (
                    "CODE LANGUAGES",
                    tuple(f"{lang}: {count}" for lang, count in stats.code_languages),
                )
            )
        summary = (
            ("File size", format_byte_size(stats.file_size_bytes)),
            ("Total lines", str(stats.total_lines)),
            ("Non-empty lines", str(stats.non_empty_lines)),
            ("Blank lines", str(stats.blank_lines)),
            ("Prose words", str(stats.prose_word_count)),
            ("Reading time (200wpm)", _format_reading_time(stats.prose_word_count)),
            ("Characters", str(stats.character_count)),
            ("Headings", str(stats.total_headings)),
            ("Paragraphs", str(stats.paragraph_count)),
            ("Ordered lists", str(stats.ordered_list_count)),
            ("Unordered lists", str(stats.unordered_list_count)),
            ("List items", str(stats.list_item_count)),
            ("Blockquotes", str(stats.blockquote_count)),
            ("Fenced code blocks", str(stats.fenced_code_block_count)),
            ("Indented code blocks", str(stats.indented_code_block_count)),
            ("Inline code spans", str(stats.inline_code_count)),
            ("Tables", str(stats.table_count)),
            ("Links", str(stats.link_count)),
            ("Images", str(stats.image_count)),
            ("Horizontal rules", str(stats.horizontal_rule_count)),
            ("Front matter", "Yes" if stats.front_matter_present else "No"),
            ("UTF-8 BOM", "Yes" if stats.has_bom else "No"),
            ("Final newline", "Yes" if stats.has_final_newline else "No"),
            (
                "Line endings",
                f"LF:{stats.lf_lines} CRLF:{stats.crlf_lines} CR:{stats.cr_lines}",
            ),
        )
        json_data: tuple[tuple[str, object], ...] = (
            ("file", display_path),
            ("file_size_bytes", stats.file_size_bytes),
            ("total_lines", stats.total_lines),
            ("non_empty_lines", stats.non_empty_lines),
            ("blank_lines", stats.blank_lines),
            ("character_count", stats.character_count),
            ("has_bom", stats.has_bom),
            ("has_final_newline", stats.has_final_newline),
            ("lf_lines", stats.lf_lines),
            ("crlf_lines", stats.crlf_lines),
            ("cr_lines", stats.cr_lines),
            ("front_matter_present", stats.front_matter_present),
            ("total_headings", stats.total_headings),
            ("heading_counts", dict(stats.heading_counts)),
            ("paragraph_count", stats.paragraph_count),
            ("ordered_list_count", stats.ordered_list_count),
            ("unordered_list_count", stats.unordered_list_count),
            ("list_item_count", stats.list_item_count),
            ("blockquote_count", stats.blockquote_count),
            ("fenced_code_block_count", stats.fenced_code_block_count),
            ("indented_code_block_count", stats.indented_code_block_count),
            ("inline_code_count", stats.inline_code_count),
            ("table_count", stats.table_count),
            ("link_count", stats.link_count),
            ("image_count", stats.image_count),
            ("horizontal_rule_count", stats.horizontal_rule_count),
            ("prose_word_count", stats.prose_word_count),
            ("reading_time_wpm", READING_WPM),
            ("reading_time_minutes", stats.reading_time_minutes),
            ("code_languages", dict(stats.code_languages)),
        )
        return CommandResult(
            ctx.command_id,
            results=(Outcome(0, "input", "read"),),
            message="Markdown statistics collected.",
            summary_items=summary,
            sections=tuple(sections),
            notes=("Input file inspected read-only.",),
            data=json_data,
        )
    except TextCommandFailure as failure:
        return error_result(ctx, failure)
    except Refused as exc:
        return error_result(ctx, map_refused(exc))
