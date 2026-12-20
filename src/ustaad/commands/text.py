"""Text Toolkit CLI commands wired to the shared text utility engines."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Annotated

import typer

from ustaad.core import Effect, Mode
from ustaad.core.contracts import Grants
from ustaad.core.registry import CommandDescriptor
from ustaad.utilities.text import (
    DedupeRequest,
    DiffRequest,
    EncodingRequest,
    LineEnding,
    NormalizeOptions,
    NormalizeRequest,
    ReplaceRequest,
    SearchRequest,
    StatsRequest,
    build_read_grants,
    build_write_execution,
    ensure_dedupe_request,
    ensure_diff_request,
    ensure_encoding_request,
    ensure_normalize_request,
    ensure_replace_request,
    ensure_search_request,
    ensure_stats_request,
    run_dedupe,
    run_diff,
    run_encoding,
    run_normalize,
    run_replace,
    run_search,
    run_stats,
)


def build_normalize_execution(
    input_path: str,
    output_path: str,
    options: NormalizeOptions,
    *,
    cwd: Path,
) -> tuple[NormalizeRequest, Mode, Grants]:
    """Build request, execution mode, and least-privilege grants for normalization."""
    request = NormalizeRequest(
        input_path=input_path,
        output_path=output_path,
        options=options,
    )
    mode, grants = build_write_execution(
        input_path, output_path, dry_run=options.dry_run, cwd=cwd
    )
    return request, mode, grants


def build_diff_execution(
    left_path: str,
    right_path: str,
    *,
    context: int = 3,
    ignore_whitespace: bool = False,
    cwd: Path,
) -> tuple[DiffRequest, Mode, Grants]:
    """Build request, mode, and read grants for text diff."""
    request = DiffRequest(
        left_path=left_path,
        right_path=right_path,
        context=context,
        ignore_whitespace=ignore_whitespace,
    )
    return request, Mode.INSPECT, build_read_grants((left_path, right_path), cwd)


def build_replace_execution(
    input_path: str,
    output_path: str,
    *,
    find: str,
    replace: str,
    ignore_case: bool = False,
    dry_run: bool = False,
    cwd: Path,
) -> tuple[ReplaceRequest, Mode, Grants]:
    """Build request, mode, and grants for literal text replacement."""
    request = ReplaceRequest(
        input_path=input_path,
        output_path=output_path,
        find=find,
        replace=replace,
        ignore_case=ignore_case,
        dry_run=dry_run,
    )
    mode, grants = build_write_execution(
        input_path, output_path, dry_run=dry_run, cwd=cwd
    )
    return request, mode, grants


def build_encoding_execution(
    input_path: str,
    *,
    source_encoding: str | None = None,
    target_encoding: str | None = None,
    output_path: str | None = None,
    dry_run: bool = False,
    cwd: Path,
) -> tuple[EncodingRequest, Mode, Grants]:
    """Build request, mode, and grants for encoding inspection or conversion."""
    request = EncodingRequest(
        input_path=input_path,
        source_encoding=source_encoding,
        target_encoding=target_encoding,
        output_path=output_path,
        dry_run=dry_run,
    )
    if request.is_conversion and output_path is not None:
        mode, grants = build_write_execution(
            input_path, output_path, dry_run=dry_run, cwd=cwd
        )
        return request, mode, grants
    mode = Mode.PREVIEW if dry_run else Mode.INSPECT
    return request, mode, build_read_grants((input_path,), cwd)


def build_dedupe_execution(
    input_path: str,
    output_path: str,
    *,
    ignore_case: bool = False,
    dry_run: bool = False,
    cwd: Path,
) -> tuple[DedupeRequest, Mode, Grants]:
    """Build request, mode, and grants for line deduplication."""
    request = DedupeRequest(
        input_path=input_path,
        output_path=output_path,
        ignore_case=ignore_case,
        dry_run=dry_run,
    )
    mode, grants = build_write_execution(
        input_path, output_path, dry_run=dry_run, cwd=cwd
    )
    return request, mode, grants


def build_search_execution(
    input_path: str,
    *,
    query: str,
    ignore_case: bool = False,
    count_only: bool = False,
    cwd: Path,
) -> tuple[SearchRequest, Mode, Grants]:
    """Build request, mode, and read grants for literal text search."""
    request = SearchRequest(
        input_path=input_path,
        query=query,
        ignore_case=ignore_case,
        count_only=count_only,
    )
    return request, Mode.INSPECT, build_read_grants((input_path,), cwd)


def build_stats_execution(
    input_path: str, *, cwd: Path
) -> tuple[StatsRequest, Mode, Grants]:
    """Build request, mode, and read grants for text statistics."""
    return (
        StatsRequest(input_path=input_path),
        Mode.INSPECT,
        build_read_grants((input_path,), cwd),
    )


TEXT_NORMALIZE_DESCRIPTOR = CommandDescriptor(
    group="text",
    name="normalize",
    description="Normalize a text file safely.",
    validate=ensure_normalize_request,
    handler=run_normalize,
    capabilities=Grants(effects=frozenset({Effect.READ, Effect.CREATE})),
    formats=("human",),
)

TEXT_DIFF_DESCRIPTOR = CommandDescriptor(
    group="text",
    name="diff",
    description="Compare two text files and show a unified diff.",
    validate=ensure_diff_request,
    handler=run_diff,
    capabilities=Grants(effects=frozenset({Effect.READ})),
    formats=("human", "json"),
)

TEXT_REPLACE_DESCRIPTOR = CommandDescriptor(
    group="text",
    name="replace",
    description="Replace literal text safely into a new output file.",
    validate=ensure_replace_request,
    handler=run_replace,
    capabilities=Grants(effects=frozenset({Effect.READ, Effect.CREATE})),
    formats=("human",),
)

TEXT_ENCODING_DESCRIPTOR = CommandDescriptor(
    group="text",
    name="encoding",
    description="Inspect text encoding or convert between supported encodings.",
    validate=ensure_encoding_request,
    handler=run_encoding,
    capabilities=Grants(effects=frozenset({Effect.READ, Effect.CREATE})),
    formats=("human", "json"),
)

TEXT_DEDUPE_DESCRIPTOR = CommandDescriptor(
    group="text",
    name="dedupe",
    description="Remove duplicate lines while preserving original order.",
    validate=ensure_dedupe_request,
    handler=run_dedupe,
    capabilities=Grants(effects=frozenset({Effect.READ, Effect.CREATE})),
    formats=("human",),
)

TEXT_SEARCH_DESCRIPTOR = CommandDescriptor(
    group="text",
    name="search",
    description="Search for literal text within a file.",
    validate=ensure_search_request,
    handler=run_search,
    capabilities=Grants(effects=frozenset({Effect.READ})),
    formats=("human", "json"),
)

TEXT_STATS_DESCRIPTOR = CommandDescriptor(
    group="text",
    name="stats",
    description="Report line, word, character, and line-ending statistics.",
    validate=ensure_stats_request,
    handler=run_stats,
    capabilities=Grants(effects=frozenset({Effect.READ})),
    formats=("human", "json"),
)

TEXT_DESCRIPTORS: tuple[CommandDescriptor, ...] = (
    TEXT_NORMALIZE_DESCRIPTOR,
    TEXT_DIFF_DESCRIPTOR,
    TEXT_REPLACE_DESCRIPTOR,
    TEXT_ENCODING_DESCRIPTOR,
    TEXT_DEDUPE_DESCRIPTOR,
    TEXT_SEARCH_DESCRIPTOR,
    TEXT_STATS_DESCRIPTOR,
)

text_app = typer.Typer(
    name="text",
    help="Text processing utilities.",
    no_args_is_help=True,
    add_completion=False,
    context_settings={"help_option_names": ["--help"]},
    rich_markup_mode=None,
)


def _dispatch_text(
    command_id: str,
    request: object,
    mode: Mode,
    grants: Grants,
    *,
    cwd: Path,
    output_format: str | None = None,
) -> None:
    from ustaad.cli import compose, dispatch

    options: dict[str, object] | None = (
        {"format": output_format} if output_format is not None else None
    )
    code = dispatch(
        compose(),
        command_id,
        request,
        cwd=cwd,
        root=cwd,
        output=sys.stdout.buffer,
        diagnostic=sys.stderr.buffer,
        mode=mode,
        grants=grants,
        options=options,
    )
    raise typer.Exit(code=int(code))


@text_app.command(
    "normalize",
    help="Normalize line endings, trailing whitespace, and blank lines.",
    context_settings={"help_option_names": ["--help"]},
)
def normalize_command(
    input: Annotated[
        str,
        typer.Argument(..., metavar="INPUT", help="Required source text file."),
    ],
    output_path: Annotated[
        str,
        typer.Option(
            "--output",
            "-o",
            metavar="OUTPUT",
            help="Required destination file (must not already exist).",
        ),
    ],
    remove_blank_lines: Annotated[
        bool,
        typer.Option(
            "--remove-blank-lines",
            help="Remove empty and whitespace-only lines.",
        ),
    ] = False,
    trim_trailing_whitespace: Annotated[
        bool,
        typer.Option(
            "--trim-trailing-whitespace",
            help="Remove trailing spaces and tabs.",
        ),
    ] = False,
    line_ending: Annotated[
        str,
        typer.Option(
            "--line-ending",
            metavar="[preserve|lf|crlf]",
            help="Line ending mode: preserve, lf, or crlf.",
        ),
    ] = "preserve",
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            help="Preview without creating or modifying files.",
        ),
    ] = False,
) -> None:
    """Normalize a text file without modifying the original input."""
    cwd = Path.cwd()
    # Preserve literal string; engine validates line_ending to return usage exit code 2.
    options = NormalizeOptions(
        remove_blank_lines=remove_blank_lines,
        trim_trailing_whitespace=trim_trailing_whitespace,
        line_ending=line_ending,  # type: ignore[arg-type]
        dry_run=dry_run,
    )
    request, mode, grants = build_normalize_execution(
        input, output_path, options, cwd=cwd
    )
    _dispatch_text(TEXT_NORMALIZE_DESCRIPTOR.id, request, mode, grants, cwd=cwd)


@text_app.command(
    "diff",
    help="Compare two text files and display a unified diff.",
    context_settings={"help_option_names": ["--help"]},
)
def diff_command(
    left: Annotated[
        str,
        typer.Argument(..., metavar="LEFT", help="First text file to compare."),
    ],
    right: Annotated[
        str,
        typer.Argument(..., metavar="RIGHT", help="Second text file to compare."),
    ],
    context: Annotated[
        int,
        typer.Option(
            "--context",
            help="Number of context lines around differences.",
        ),
    ] = 3,
    ignore_whitespace: Annotated[
        bool,
        typer.Option(
            "--ignore-whitespace",
            help="Ignore inline whitespace and line-ending differences.",
        ),
    ] = False,
    output_format: Annotated[
        str,
        typer.Option(
            "--format",
            metavar="[human|json]",
            help="Output format: human or json.",
        ),
    ] = "human",
) -> None:
    """Compare two text files read-only."""
    cwd = Path.cwd()
    request, mode, grants = build_diff_execution(
        left,
        right,
        context=context,
        ignore_whitespace=ignore_whitespace,
        cwd=cwd,
    )
    _dispatch_text(
        TEXT_DIFF_DESCRIPTOR.id,
        request,
        mode,
        grants,
        cwd=cwd,
        output_format=output_format,
    )


@text_app.command(
    "replace",
    help="Replace literal text into a new output file.",
    context_settings={"help_option_names": ["--help"]},
)
def replace_command(
    input: Annotated[
        str,
        typer.Argument(..., metavar="INPUT", help="Required source text file."),
    ],
    find: Annotated[
        str,
        typer.Option("--find", help="Required literal text to find."),
    ],
    replace: Annotated[
        str,
        typer.Option("--replace", help="Literal replacement text (may be empty)."),
    ],
    output_path: Annotated[
        str,
        typer.Option(
            "--output",
            "-o",
            metavar="OUTPUT",
            help="Required destination file (must not already exist).",
        ),
    ],
    ignore_case: Annotated[
        bool,
        typer.Option("--ignore-case", help="Perform case-insensitive matching."),
    ] = False,
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            help="Preview without creating or modifying files.",
        ),
    ] = False,
) -> None:
    """Replace literal text safely into a new output file."""
    cwd = Path.cwd()
    request, mode, grants = build_replace_execution(
        input,
        output_path,
        find=find,
        replace=replace,
        ignore_case=ignore_case,
        dry_run=dry_run,
        cwd=cwd,
    )
    _dispatch_text(TEXT_REPLACE_DESCRIPTOR.id, request, mode, grants, cwd=cwd)


@text_app.command(
    "encoding",
    help="Inspect text encoding or convert between supported encodings.",
    context_settings={"help_option_names": ["--help"]},
)
def encoding_command(
    input: Annotated[
        str,
        typer.Argument(..., metavar="INPUT", help="Required source text file."),
    ],
    source_encoding: Annotated[
        str | None,
        typer.Option(
            "--from",
            help="Source encoding (utf-8, utf-8-bom, utf-16-le, utf-16-be, latin-1).",
        ),
    ] = None,
    target_encoding: Annotated[
        str | None,
        typer.Option(
            "--to",
            help="Target encoding (utf-8, utf-8-bom, utf-16-le, utf-16-be, latin-1).",
        ),
    ] = None,
    output_path: Annotated[
        str | None,
        typer.Option(
            "--output",
            "-o",
            metavar="OUTPUT",
            help="Destination file for encoding conversion.",
        ),
    ] = None,
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            help="Preview conversion without creating or modifying files.",
        ),
    ] = False,
    output_format: Annotated[
        str,
        typer.Option(
            "--format",
            metavar="[human|json]",
            help="Output format: human or json.",
        ),
    ] = "human",
) -> None:
    """Inspect encoding evidence or convert text between supported encodings."""
    cwd = Path.cwd()
    request, mode, grants = build_encoding_execution(
        input,
        source_encoding=source_encoding,
        target_encoding=target_encoding,
        output_path=output_path,
        dry_run=dry_run,
        cwd=cwd,
    )
    _dispatch_text(
        TEXT_ENCODING_DESCRIPTOR.id,
        request,
        mode,
        grants,
        cwd=cwd,
        output_format=output_format,
    )


@text_app.command(
    "dedupe",
    help="Remove duplicate lines into a new output file.",
    context_settings={"help_option_names": ["--help"]},
)
def dedupe_command(
    input: Annotated[
        str,
        typer.Argument(..., metavar="INPUT", help="Required source text file."),
    ],
    output_path: Annotated[
        str,
        typer.Option(
            "--output",
            "-o",
            metavar="OUTPUT",
            help="Required destination file (must not already exist).",
        ),
    ],
    ignore_case: Annotated[
        bool,
        typer.Option("--ignore-case", help="Compare lines case-insensitively."),
    ] = False,
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            help="Preview without creating or modifying files.",
        ),
    ] = False,
) -> None:
    """Remove duplicate lines while preserving first occurrences and order."""
    cwd = Path.cwd()
    request, mode, grants = build_dedupe_execution(
        input,
        output_path,
        ignore_case=ignore_case,
        dry_run=dry_run,
        cwd=cwd,
    )
    _dispatch_text(TEXT_DEDUPE_DESCRIPTOR.id, request, mode, grants, cwd=cwd)


@text_app.command(
    "search",
    help="Search for literal text within a file.",
    context_settings={"help_option_names": ["--help"]},
)
def search_command(
    input: Annotated[
        str,
        typer.Argument(..., metavar="INPUT", help="Required source text file."),
    ],
    query: Annotated[
        str,
        typer.Option("--query", help="Required literal search text."),
    ],
    ignore_case: Annotated[
        bool,
        typer.Option("--ignore-case", help="Perform case-insensitive search."),
    ] = False,
    count: Annotated[
        bool,
        typer.Option(
            "--count", help="Display matching line and occurrence counts only."
        ),
    ] = False,
    output_format: Annotated[
        str,
        typer.Option(
            "--format",
            metavar="[human|json]",
            help="Output format: human or json.",
        ),
    ] = "human",
) -> None:
    """Search for literal text within a single file read-only."""
    cwd = Path.cwd()
    request, mode, grants = build_search_execution(
        input,
        query=query,
        ignore_case=ignore_case,
        count_only=count,
        cwd=cwd,
    )
    _dispatch_text(
        TEXT_SEARCH_DESCRIPTOR.id,
        request,
        mode,
        grants,
        cwd=cwd,
        output_format=output_format,
    )


@text_app.command(
    "stats",
    help="Display line, word, character, and line-ending statistics.",
    context_settings={"help_option_names": ["--help"]},
)
def stats_command(
    input: Annotated[
        str,
        typer.Argument(..., metavar="INPUT", help="Required source text file."),
    ],
    output_format: Annotated[
        str,
        typer.Option(
            "--format",
            metavar="[human|json]",
            help="Output format: human or json.",
        ),
    ] = "human",
) -> None:
    """Inspect text statistics read-only."""
    cwd = Path.cwd()
    request, mode, grants = build_stats_execution(input, cwd=cwd)
    _dispatch_text(
        TEXT_STATS_DESCRIPTOR.id,
        request,
        mode,
        grants,
        cwd=cwd,
        output_format=output_format,
    )


__all__ = [
    "TEXT_DEDUPE_DESCRIPTOR",
    "TEXT_DESCRIPTORS",
    "TEXT_DIFF_DESCRIPTOR",
    "TEXT_ENCODING_DESCRIPTOR",
    "TEXT_NORMALIZE_DESCRIPTOR",
    "TEXT_REPLACE_DESCRIPTOR",
    "TEXT_SEARCH_DESCRIPTOR",
    "TEXT_STATS_DESCRIPTOR",
    "LineEnding",
    "build_dedupe_execution",
    "build_diff_execution",
    "build_encoding_execution",
    "build_normalize_execution",
    "build_replace_execution",
    "build_search_execution",
    "build_stats_execution",
    "dedupe_command",
    "diff_command",
    "encoding_command",
    "normalize_command",
    "replace_command",
    "search_command",
    "stats_command",
    "text_app",
]
