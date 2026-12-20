"""Offline source physical line counting and comment/code classification."""

from __future__ import annotations

import tokenize
from dataclasses import dataclass
from typing import Literal

from ustaad.utilities.code.languages import LanguageSpec
from ustaad.utilities.text._common import UTF8_BOM, split_lines

MAX_SOURCE_FILE_BYTES = 16 * 1024 * 1024
MAX_SOURCE_LINE_BYTES = 262_144

LineKind = Literal["code", "comment", "blank"]


@dataclass(frozen=True)
class SourceClassification:
    """Line metrics and extracted comment segments for a single analyzed source file."""

    language: LanguageSpec
    file_bytes: int
    has_bom: bool
    physical_lines: int
    code_lines: int
    comment_lines: int
    blank_lines: int
    inline_comment_lines: int
    classification_method: str
    fallback_used: bool
    comment_segments_by_line: dict[int, tuple[str, ...]]


class SkippedSourceError(Exception):
    """Non-fatal per-file skip condition (binary, invalid UTF-8, line limit)."""

    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(detail)
        self.reason = reason
        self.detail = detail


def decode_source_bytes(
    raw: bytes, *, max_line_bytes: int = MAX_SOURCE_LINE_BYTES
) -> tuple[str, bool, list[tuple[str, str]]]:
    """Decode strict UTF-8 (strip optional BOM) and check line byte bounds."""
    has_bom = raw.startswith(UTF8_BOM)
    payload = raw[len(UTF8_BOM) :] if has_bom else raw
    if b"\x00" in payload:
        raise SkippedSourceError("binary", "Contains NUL byte (binary content).")
    try:
        text = payload.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        raise SkippedSourceError("invalid_encoding", "Not valid UTF-8 text.") from None
    pairs = split_lines(text)
    for idx, (content, _) in enumerate(pairs, start=1):
        if len(content.encode("utf-8")) > max_line_bytes:
            raise SkippedSourceError(
                "line_too_long",
                f"Physical line {idx} exceeds max line bytes ({max_line_bytes}).",
            )
    return text, has_bom, pairs


def _classify_python_tokenize(
    text: str,
    pairs: list[tuple[str, str]],
    lang: LanguageSpec,
    file_bytes: int,
    has_bom: bool,
) -> SourceClassification:
    code_lines_set: set[int] = set()
    comment_lines_set: set[int] = set()
    comment_texts: dict[int, list[str]] = {}
    trivia = {
        tokenize.COMMENT,
        tokenize.NL,
        tokenize.NEWLINE,
        tokenize.INDENT,
        tokenize.DEDENT,
        tokenize.ENCODING,
        tokenize.ENDMARKER,
    }
    it = (f"{content}\n" for content, _ in pairs)

    def _readline() -> str:
        return next(it, "")

    try:
        for tok in tokenize.generate_tokens(_readline):
            srow, _ = tok.start
            erow, _ = tok.end
            if tok.type == tokenize.COMMENT:
                comment_lines_set.add(srow)
                comment_texts.setdefault(srow, []).append(tok.string)
            elif tok.type not in trivia:
                for ln in range(srow, erow + 1):
                    code_lines_set.add(ln)
    except (tokenize.TokenError, IndentationError):
        return _classify_python_fallback(pairs, lang, file_bytes, has_bom)

    return _build_classification(
        pairs=pairs,
        lang=lang,
        file_bytes=file_bytes,
        has_bom=has_bom,
        code_lines_set=code_lines_set,
        comment_lines_set=comment_lines_set,
        comment_texts=comment_texts,
        method="python-tokenize",
        fallback_used=False,
    )


def _classify_python_fallback(
    pairs: list[tuple[str, str]], lang: LanguageSpec, file_bytes: int, has_bom: bool
) -> SourceClassification:
    """Explicit conservative fallback used only when Python tokenizer fails."""
    code_lines_set: set[int] = set()
    comment_lines_set: set[int] = set()
    comment_texts: dict[int, list[str]] = {}
    for idx, (line, _) in enumerate(pairs, start=1):
        stripped = line.lstrip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            comment_lines_set.add(idx)
            comment_texts.setdefault(idx, []).append(stripped)
        else:
            code_lines_set.add(idx)
    return _build_classification(
        pairs=pairs,
        lang=lang,
        file_bytes=file_bytes,
        has_bom=has_bom,
        code_lines_set=code_lines_set,
        comment_lines_set=comment_lines_set,
        comment_texts=comment_texts,
        method="python-fallback-heuristic",
        fallback_used=True,
    )


def _build_classification(
    *,
    pairs: list[tuple[str, str]],
    lang: LanguageSpec,
    file_bytes: int,
    has_bom: bool,
    code_lines_set: set[int],
    comment_lines_set: set[int],
    comment_texts: dict[int, list[str]],
    method: str,
    fallback_used: bool,
) -> SourceClassification:
    code_cnt = 0
    comment_cnt = 0
    blank_cnt = 0
    inline_cnt = 0
    for idx, (content, _) in enumerate(pairs, start=1):
        if not content.strip():
            blank_cnt += 1
        elif idx in code_lines_set:
            code_cnt += 1
            if idx in comment_lines_set:
                inline_cnt += 1
        elif idx in comment_lines_set:
            comment_cnt += 1
        else:
            code_cnt += 1

    frozen_comments = {ln: tuple(parts) for ln, parts in comment_texts.items() if parts}
    return SourceClassification(
        language=lang,
        file_bytes=file_bytes,
        has_bom=has_bom,
        physical_lines=len(pairs),
        code_lines=code_cnt,
        comment_lines=comment_cnt,
        blank_lines=blank_cnt,
        inline_comment_lines=inline_cnt,
        classification_method=method,
        fallback_used=fallback_used,
        comment_segments_by_line=frozen_comments,
    )


def _classify_lexical(
    pairs: list[tuple[str, str]], lang: LanguageSpec, file_bytes: int, has_bom: bool
) -> SourceClassification:
    family = lang.syntax_family
    if family == "json":
        code_set = {i for i, (line, _) in enumerate(pairs, start=1) if line.strip()}
        return _build_classification(
            pairs=pairs,
            lang=lang,
            file_bytes=file_bytes,
            has_bom=has_bom,
            code_lines_set=code_set,
            comment_lines_set=set(),
            comment_texts={},
            method="lexical-heuristic",
            fallback_used=False,
        )

    code_lines_set: set[int] = set()
    comment_lines_set: set[int] = set()
    comment_texts: dict[int, list[str]] = {}

    line_markers: tuple[str, ...]
    block_open = ""
    block_close = ""
    nested_blocks = False
    allow_backtick = False
    multiline_triple = False
    escaped_backslash = True
    is_powershell = family == "powershell"
    is_rust = family == "rust"
    is_ruby = family == "ruby"
    is_lua = family == "lua"
    is_sql = family == "sql"
    is_markup = family == "markup"
    is_markdown = family == "markdown"
    hash_boundary = family == "yaml"
    hash_shell_guard = family == "shell"
    allow_single_quotes = family not in {"css", "markup", "markdown"}

    if family in {
        "c_like",
        "js_ts",
        "csharp",
        "go",
        "rust",
        "c_triple",
        "c_nested_triple",
    }:
        line_markers = ("//",)
        block_open, block_close = "/*", "*/"
        nested_blocks = family in {"rust", "c_nested_triple"}
        allow_backtick = family in {"js_ts", "go"}
        multiline_triple = family in {"c_triple", "c_nested_triple"}
    elif family == "php":
        line_markers = ("//", "#")
        block_open, block_close = "/*", "*/"
    elif family in {"shell", "hash", "yaml", "toml"}:
        line_markers = ("#",)
        multiline_triple = family == "toml"
    elif family == "powershell":
        line_markers = ("#",)
        block_open, block_close = "<#", "#>"
        escaped_backslash = False
    elif family == "ruby":
        line_markers = ("#",)
    elif family == "lua":
        line_markers = ("--",)
        block_open, block_close = "--[[", "]]"
    elif family == "sql":
        line_markers = ("--",)
        block_open, block_close = "/*", "*/"
        escaped_backslash = False
    elif family == "css":
        line_markers = ()
        block_open, block_close = "/*", "*/"
    elif family in {"markup", "markdown"}:
        line_markers = ()
        block_open, block_close = "<!--", "-->"
    else:
        line_markers = ()

    block_depth = 0
    in_multiline_str: str | None = None
    in_ruby_doc = False
    in_md_fence: tuple[str, int] | None = None
    in_html_tag = False

    for line_no, (line, _) in enumerate(pairs, start=1):
        if not line.strip():
            # Keep multiline comment/string state; blank line counts as blank.
            continue

        stripped = line.lstrip()
        if is_markdown:
            if in_md_fence is None:
                for ch in ("`", "~"):
                    if stripped.startswith(ch * 3):
                        run = 0
                        while run < len(stripped) and stripped[run] == ch:
                            run += 1
                        in_md_fence = (ch, run)
                        code_lines_set.add(line_no)
                        break
                if in_md_fence is not None:
                    continue
            else:
                f_ch, f_len = in_md_fence
                run = 0
                while run < len(stripped) and stripped[run] == f_ch:
                    run += 1
                if run >= f_len and not stripped[run:].strip():
                    in_md_fence = None
                code_lines_set.add(line_no)
                continue

        if is_ruby:
            if in_ruby_doc:
                comment_lines_set.add(line_no)
                if line.startswith("=end") and (len(line) == 4 or line[4].isspace()):
                    in_ruby_doc = False
                else:
                    comment_texts.setdefault(line_no, []).append(line)
                continue
            if line.startswith("=begin") and (len(line) == 6 or line[6].isspace()):
                in_ruby_doc = True
                comment_lines_set.add(line_no)
                continue

        n = len(line)
        i = 0
        line_quote: str | None = None
        comment_buf: list[str] = []

        while i < n:
            ch = line[i]

            if block_depth > 0:
                if nested_blocks and block_open and line.startswith(block_open, i):
                    block_depth += 1
                    comment_buf.append(block_open)
                    i += len(block_open)
                    continue
                if block_close and line.startswith(block_close, i):
                    block_depth -= 1
                    comment_lines_set.add(line_no)
                    i += len(block_close)
                    continue
                comment_lines_set.add(line_no)
                comment_buf.append(ch)
                i += 1
                continue

            if in_multiline_str is not None:
                code_lines_set.add(line_no)
                delim = in_multiline_str
                if escaped_backslash and delim != "`" and ch == "\\":
                    i += 2
                    continue
                if is_powershell and ch == "`" and delim == '"':
                    i += 2
                    continue
                if line.startswith(delim, i):
                    in_multiline_str = None
                    i += len(delim)
                    continue
                i += 1
                continue

            if line_quote is not None:
                code_lines_set.add(line_no)
                if is_sql and line_quote == "'" and ch == "'":
                    if i + 1 < n and line[i + 1] == "'":
                        i += 2
                        continue
                    line_quote = None
                    i += 1
                    continue
                if is_powershell:
                    if line_quote == '"' and ch == "`":
                        i += 2
                        continue
                    if (
                        line_quote == "'"
                        and ch == "'"
                        and i + 1 < n
                        and line[i + 1] == "'"
                    ):
                        i += 2
                        continue
                if escaped_backslash and ch == "\\":
                    i += 2
                    continue
                if ch == line_quote:
                    line_quote = None
                i += 1
                continue

            if ch.isspace():
                i += 1
                continue

            # Block comment start
            if block_open and line.startswith(block_open, i):
                block_depth = 1
                comment_lines_set.add(line_no)
                i += len(block_open)
                continue

            # Single-line comment start
            matched_lm = None
            for lm in line_markers:
                if line.startswith(lm, i):
                    if (
                        lm == "#"
                        and hash_boundary
                        and i > 0
                        and not line[i - 1].isspace()
                    ):
                        continue
                    if (
                        lm == "#"
                        and hash_shell_guard
                        and i > 0
                        and line[i - 1] in {"$", "{", "\\"}
                    ):
                        continue
                    matched_lm = lm
                    break
            if matched_lm is not None:
                comment_lines_set.add(line_no)
                comment_buf.append(line[i + len(matched_lm) :])
                break

            # HTML/XML tag tracking so apostrophes in prose text don't open quotes
            if is_markup:
                if ch == "<":
                    in_html_tag = True
                elif ch == ">":
                    in_html_tag = False
                if not in_html_tag:
                    code_lines_set.add(line_no)
                    i += 1
                    continue

            # Multiline triple quotes / backtick raw strings / Lua long strings
            if multiline_triple and (
                line.startswith('"""', i) or line.startswith("'''", i)
            ):
                code_lines_set.add(line_no)
                in_multiline_str = line[i : i + 3]
                i += 3
                continue
            if allow_backtick and ch == "`":
                code_lines_set.add(line_no)
                in_multiline_str = "`"
                i += 1
                continue
            if is_lua and line.startswith("[[", i):
                code_lines_set.add(line_no)
                in_multiline_str = "]]"
                i += 2
                continue

            # Standard quotes
            if ch == '"':
                code_lines_set.add(line_no)
                line_quote = '"'
                i += 1
                continue
            if ch == "'" and allow_single_quotes:
                if is_rust:
                    # Distinguish Rust char literal from lifetimes.
                    code_lines_set.add(line_no)
                    if i + 2 < n and line[i + 1] != "\\" and line[i + 2] == "'":
                        i += 3
                    elif i + 3 < n and line[i + 1] == "\\" and line[i + 3] == "'":
                        i += 4
                    else:
                        i += 1
                    continue
                code_lines_set.add(line_no)
                line_quote = "'"
                i += 1
                continue

            code_lines_set.add(line_no)
            i += 1

        if comment_buf:
            comment_texts.setdefault(line_no, []).append("".join(comment_buf))

    return _build_classification(
        pairs=pairs,
        lang=lang,
        file_bytes=file_bytes,
        has_bom=has_bom,
        code_lines_set=code_lines_set,
        comment_lines_set=comment_lines_set,
        comment_texts=comment_texts,
        method="lexical-heuristic",
        fallback_used=False,
    )


def classify_source_bytes(
    raw: bytes,
    lang: LanguageSpec,
    *,
    max_line_bytes: int = MAX_SOURCE_LINE_BYTES,
) -> SourceClassification:
    """Analyze bytes of a recognized source file into metrics and comments."""
    text, has_bom, pairs = decode_source_bytes(raw, max_line_bytes=max_line_bytes)
    if lang.syntax_family == "python":
        return _classify_python_tokenize(text, pairs, lang, len(raw), has_bom)
    return _classify_lexical(pairs, lang, len(raw), has_bom)
