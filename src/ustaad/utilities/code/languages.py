"""Centralized language detection registry for offline code analysis."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal


class CodeUsageError(ValueError):
    """Invalid user option, language filter, or CLI argument for Code Toolkit."""


@dataclass(frozen=True)
class LanguageSpec:
    """Canonical definition and documented file mappings for a language."""

    canonical_id: str
    display_name: str
    category: Literal["primary", "config_build"]
    content_semantics: Literal["code", "markup_or_config"]
    extensions: tuple[str, ...] = ()
    filenames: tuple[str, ...] = ()
    filename_prefixes: tuple[str, ...] = ()
    syntax_family: str = "c_like"
    comment_note: str = ""


PRIMARY_LANGUAGES: tuple[LanguageSpec, ...] = (
    LanguageSpec(
        canonical_id="python",
        display_name="Python",
        category="primary",
        content_semantics="code",
        extensions=(".py", ".pyw", ".pyi"),
        syntax_family="python",
        comment_note="# line comments (stdlib tokenize)",
    ),
    LanguageSpec(
        canonical_id="javascript",
        display_name="JavaScript",
        category="primary",
        content_semantics="code",
        extensions=(".js", ".mjs", ".cjs"),
        syntax_family="js_ts",
        comment_note="// line, /* */ block, backtick template strings",
    ),
    LanguageSpec(
        canonical_id="typescript",
        display_name="TypeScript",
        category="primary",
        content_semantics="code",
        extensions=(".ts", ".mts", ".cts"),
        syntax_family="js_ts",
        comment_note="// line, /* */ block, backtick template strings",
    ),
    LanguageSpec(
        canonical_id="jsx",
        display_name="JSX",
        category="primary",
        content_semantics="code",
        extensions=(".jsx",),
        syntax_family="js_ts",
        comment_note="// line, /* */ block, backtick template strings",
    ),
    LanguageSpec(
        canonical_id="tsx",
        display_name="TSX",
        category="primary",
        content_semantics="code",
        extensions=(".tsx",),
        syntax_family="js_ts",
        comment_note="// line, /* */ block, backtick template strings",
    ),
    LanguageSpec(
        canonical_id="java",
        display_name="Java",
        category="primary",
        content_semantics="code",
        extensions=(".java",),
        syntax_family="c_triple",
        comment_note="// line, /* */ block",
    ),
    LanguageSpec(
        canonical_id="c",
        display_name="C",
        category="primary",
        content_semantics="code",
        extensions=(".c", ".h"),
        syntax_family="c_like",
        comment_note="// line, /* */ block (.h mapped deterministically to C)",
    ),
    LanguageSpec(
        canonical_id="cpp",
        display_name="C++",
        category="primary",
        content_semantics="code",
        extensions=(".cpp", ".cc", ".cxx", ".hpp", ".hh", ".hxx"),
        syntax_family="c_like",
        comment_note="// line, /* */ block",
    ),
    LanguageSpec(
        canonical_id="csharp",
        display_name="C#",
        category="primary",
        content_semantics="code",
        extensions=(".cs",),
        syntax_family="csharp",
        comment_note="// line, /* */ block",
    ),
    LanguageSpec(
        canonical_id="go",
        display_name="Go",
        category="primary",
        content_semantics="code",
        extensions=(".go",),
        syntax_family="go",
        comment_note="// line, /* */ block, raw backtick strings",
    ),
    LanguageSpec(
        canonical_id="rust",
        display_name="Rust",
        category="primary",
        content_semantics="code",
        extensions=(".rs",),
        syntax_family="rust",
        comment_note="// line, nested /* */ block",
    ),
    LanguageSpec(
        canonical_id="kotlin",
        display_name="Kotlin",
        category="primary",
        content_semantics="code",
        extensions=(".kt", ".kts"),
        syntax_family="c_nested_triple",
        comment_note="// line, nested /* */ block",
    ),
    LanguageSpec(
        canonical_id="swift",
        display_name="Swift",
        category="primary",
        content_semantics="code",
        extensions=(".swift",),
        syntax_family="c_nested_triple",
        comment_note="// line, nested /* */ block",
    ),
    LanguageSpec(
        canonical_id="php",
        display_name="PHP",
        category="primary",
        content_semantics="code",
        extensions=(".php", ".phtml"),
        syntax_family="php",
        comment_note="// and # line, /* */ block",
    ),
    LanguageSpec(
        canonical_id="ruby",
        display_name="Ruby",
        category="primary",
        content_semantics="code",
        extensions=(".rb", ".rake", ".gemspec"),
        filenames=("rakefile", "gemfile"),
        syntax_family="ruby",
        comment_note="# line, =begin/=end block",
    ),
    LanguageSpec(
        canonical_id="dart",
        display_name="Dart",
        category="primary",
        content_semantics="code",
        extensions=(".dart",),
        syntax_family="c_triple",
        comment_note="// line, /* */ block, triple-quoted strings",
    ),
    LanguageSpec(
        canonical_id="lua",
        display_name="Lua",
        category="primary",
        content_semantics="code",
        extensions=(".lua",),
        syntax_family="lua",
        comment_note="-- line, --[[ ]] block",
    ),
    LanguageSpec(
        canonical_id="shell",
        display_name="Shell",
        category="primary",
        content_semantics="code",
        extensions=(".sh", ".bash", ".zsh", ".ksh"),
        syntax_family="shell",
        comment_note="# line comments",
    ),
    LanguageSpec(
        canonical_id="powershell",
        display_name="PowerShell",
        category="primary",
        content_semantics="code",
        extensions=(".ps1", ".psm1", ".psd1"),
        syntax_family="powershell",
        comment_note="# line, <# #> block, backtick escape",
    ),
    LanguageSpec(
        canonical_id="sql",
        display_name="SQL",
        category="primary",
        content_semantics="code",
        extensions=(".sql",),
        syntax_family="sql",
        comment_note="-- line, /* */ block, single-quote literals",
    ),
    LanguageSpec(
        canonical_id="html",
        display_name="HTML",
        category="primary",
        content_semantics="markup_or_config",
        extensions=(".html", ".htm"),
        syntax_family="markup",
        comment_note="<!-- --> block; non-comment non-blank lines count as content",
    ),
    LanguageSpec(
        canonical_id="css",
        display_name="CSS",
        category="primary",
        content_semantics="markup_or_config",
        extensions=(".css",),
        syntax_family="css",
        comment_note="/* */ block; non-comment non-blank lines count as content",
    ),
    LanguageSpec(
        canonical_id="scss",
        display_name="SCSS",
        category="primary",
        content_semantics="markup_or_config",
        extensions=(".scss",),
        syntax_family="c_like",
        comment_note="// line, /* */ block; non-comment lines count as content",
    ),
    LanguageSpec(
        canonical_id="xml",
        display_name="XML",
        category="primary",
        content_semantics="markup_or_config",
        extensions=(".xml", ".xsd", ".xsl"),
        syntax_family="markup",
        comment_note="<!-- --> block; non-comment non-blank lines count as content",
    ),
    LanguageSpec(
        canonical_id="markdown",
        display_name="Markdown",
        category="primary",
        content_semantics="markup_or_config",
        extensions=(".md", ".markdown"),
        syntax_family="markdown",
        comment_note=(
            "<!-- --> outside fenced blocks; non-comment lines count as content"
        ),
    ),
)

CONFIG_BUILD_LANGUAGES: tuple[LanguageSpec, ...] = (
    LanguageSpec(
        canonical_id="json",
        display_name="JSON",
        category="config_build",
        content_semantics="markup_or_config",
        extensions=(".json",),
        syntax_family="json",
        comment_note="No standard comments; non-blank lines count as content",
    ),
    LanguageSpec(
        canonical_id="yaml",
        display_name="YAML",
        category="config_build",
        content_semantics="markup_or_config",
        extensions=(".yaml", ".yml"),
        syntax_family="yaml",
        comment_note="# line comments; non-comment lines count as content",
    ),
    LanguageSpec(
        canonical_id="toml",
        display_name="TOML",
        category="config_build",
        content_semantics="markup_or_config",
        extensions=(".toml",),
        syntax_family="toml",
        comment_note="# line comments; non-comment lines count as content",
    ),
    LanguageSpec(
        canonical_id="dockerfile",
        display_name="Dockerfile",
        category="config_build",
        content_semantics="markup_or_config",
        extensions=(".dockerfile",),
        filenames=("dockerfile", "containerfile"),
        filename_prefixes=("dockerfile.", "containerfile."),
        syntax_family="hash",
        comment_note="# line comments; non-comment lines count as content",
    ),
    LanguageSpec(
        canonical_id="makefile",
        display_name="Makefile",
        category="config_build",
        content_semantics="markup_or_config",
        extensions=(".mk", ".mak"),
        filenames=("makefile", "gnumakefile"),
        filename_prefixes=("makefile.", "gnumakefile."),
        syntax_family="shell",
        comment_note="# line comments; non-comment lines count as content",
    ),
)

ALL_LANGUAGES: tuple[LanguageSpec, ...] = (
    *PRIMARY_LANGUAGES,
    *CONFIG_BUILD_LANGUAGES,
)

LANGUAGES_BY_ID: dict[str, LanguageSpec] = {
    spec.canonical_id: spec for spec in ALL_LANGUAGES
}

_EXT_MAP: dict[str, LanguageSpec] = {
    ext: spec for spec in ALL_LANGUAGES for ext in spec.extensions
}
_FILENAME_MAP: dict[str, LanguageSpec] = {
    name: spec for spec in ALL_LANGUAGES for name in spec.filenames
}
_PREFIX_LIST: tuple[tuple[str, LanguageSpec], ...] = tuple(
    (prefix, spec) for spec in ALL_LANGUAGES for prefix in spec.filename_prefixes
)
_FILTER_ALIASES: dict[str, str] = {}
for _spec in ALL_LANGUAGES:
    _FILTER_ALIASES[_spec.canonical_id.casefold()] = _spec.canonical_id
    _FILTER_ALIASES[_spec.display_name.casefold()] = _spec.canonical_id


def detect_language(path: Path) -> LanguageSpec | None:
    """Detect language from exact filename, filename prefix, or file extension."""
    name_cf = path.name.casefold()
    by_name = _FILENAME_MAP.get(name_cf)
    if by_name is not None:
        return by_name
    for prefix, spec in _PREFIX_LIST:
        if name_cf.startswith(prefix):
            return spec
    suffix_cf = path.suffix.casefold()
    if suffix_cf:
        return _EXT_MAP.get(suffix_cf)
    return None


def resolve_language_filters(values: Sequence[str]) -> frozenset[str]:
    """Validate and resolve case-insensitive language filter strings."""
    resolved: set[str] = set()
    for raw in values:
        cleaned = raw.strip().casefold()
        if not cleaned:
            raise CodeUsageError("Language filter value cannot be empty.")
        canonical = _FILTER_ALIASES.get(cleaned)
        if canonical is None:
            raise CodeUsageError(
                f"Unsupported language filter: '{raw}'. "
                "Use canonical IDs or names such as python, typescript, cpp, csharp."
            )
        resolved.add(canonical)
    return frozenset(resolved)
