"""Markdown Toolkit CLI commands wired to the shared Markdown utility engines."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Annotated

import typer

from ustaad.core import Effect, Mode
from ustaad.core.contracts import Grants
from ustaad.core.registry import CommandDescriptor
from ustaad.utilities.markdown import (
    LineEnding,
    MarkdownCheckRequest,
    MarkdownCleanOptions,
    MarkdownCleanRequest,
    MarkdownLinksRequest,
    MarkdownStatsRequest,
    MarkdownTocRequest,
    build_read_grants,
    build_write_execution,
    ensure_markdown_check_request,
    ensure_markdown_clean_request,
    ensure_markdown_links_request,
    ensure_markdown_stats_request,
    ensure_markdown_toc_request,
    run_markdown_check,
    run_markdown_clean,
    run_markdown_links,
    run_markdown_stats,
    run_markdown_toc,
)


def build_md_clean_execution(
    input_path: str,
    output_path: str,
    options: MarkdownCleanOptions,
    *,
    cwd: Path,
) -> tuple[MarkdownCleanRequest, Mode, Grants]:
    """Build request, mode, and grants for Markdown cleanup."""
    request = MarkdownCleanRequest(
        input_path=input_path,
        output_path=output_path,
        options=options,
    )
    mode, grants = build_write_execution(
        input_path, output_path, dry_run=options.dry_run, cwd=cwd
    )
    return request, mode, grants


def build_md_check_execution(
    input_path: str,
    *,
    strict: bool = False,
    cwd: Path,
) -> tuple[MarkdownCheckRequest, Mode, Grants]:
    """Build request, mode, and read grants for Markdown validation."""
    return (
        MarkdownCheckRequest(input_path=input_path, strict=strict),
        Mode.INSPECT,
        build_read_grants((input_path,), cwd),
    )


def build_md_toc_execution(
    input_path: str,
    *,
    min_level: int = 1,
    max_level: int = 6,
    output_path: str | None = None,
    dry_run: bool = False,
    cwd: Path,
) -> tuple[MarkdownTocRequest, Mode, Grants]:
    """Build request, mode, and grants for Markdown TOC display or export."""
    request = MarkdownTocRequest(
        input_path=input_path,
        min_level=min_level,
        max_level=max_level,
        output_path=output_path,
        dry_run=dry_run,
    )
    if output_path is not None:
        mode, grants = build_write_execution(
            input_path, output_path, dry_run=dry_run, cwd=cwd
        )
        return request, mode, grants
    mode = Mode.PREVIEW if dry_run else Mode.INSPECT
    return request, mode, build_read_grants((input_path,), cwd)


def build_md_links_execution(
    input_path: str,
    *,
    link_type: str = "all",
    check_local: bool = False,
    cwd: Path,
) -> tuple[MarkdownLinksRequest, Mode, Grants]:
    """Build request, mode, and read grants for Markdown link inspection."""
    return (
        MarkdownLinksRequest(
            input_path=input_path,
            link_type=link_type,
            check_local=check_local,
        ),
        Mode.INSPECT,
        build_read_grants((input_path,), cwd),
    )


def build_md_stats_execution(
    input_path: str, *, cwd: Path
) -> tuple[MarkdownStatsRequest, Mode, Grants]:
    """Build request, mode, and read grants for Markdown statistics."""
    return (
        MarkdownStatsRequest(input_path=input_path),
        Mode.INSPECT,
        build_read_grants((input_path,), cwd),
    )


MD_CLEAN_DESCRIPTOR = CommandDescriptor(
    group="md",
    name="clean",
    description="Clean trailing whitespace, blank lines, and line endings safely.",
    validate=ensure_markdown_clean_request,
    handler=run_markdown_clean,
    capabilities=Grants(effects=frozenset({Effect.READ, Effect.CREATE})),
    formats=("human",),
)

MD_CHECK_DESCRIPTOR = CommandDescriptor(
    group="md",
    name="check",
    description="Validate Markdown structure and formatting rules read-only.",
    validate=ensure_markdown_check_request,
    handler=run_markdown_check,
    capabilities=Grants(effects=frozenset({Effect.READ})),
    formats=("human", "json"),
)

MD_TOC_DESCRIPTOR = CommandDescriptor(
    group="md",
    name="toc",
    description="Generate a hierarchical table of contents from headings.",
    validate=ensure_markdown_toc_request,
    handler=run_markdown_toc,
    capabilities=Grants(effects=frozenset({Effect.READ, Effect.CREATE})),
    formats=("human", "json"),
)

MD_LINKS_DESCRIPTOR = CommandDescriptor(
    group="md",
    name="links",
    description="Extract, classify, and optionally check local Markdown links.",
    validate=ensure_markdown_links_request,
    handler=run_markdown_links,
    capabilities=Grants(effects=frozenset({Effect.READ})),
    formats=("human", "json"),
)

MD_STATS_DESCRIPTOR = CommandDescriptor(
    group="md",
    name="stats",
    description="Report Markdown document, structural, and prose statistics.",
    validate=ensure_markdown_stats_request,
    handler=run_markdown_stats,
    capabilities=Grants(effects=frozenset({Effect.READ})),
    formats=("human", "json"),
)

MARKDOWN_DESCRIPTORS: tuple[CommandDescriptor, ...] = (
    MD_CLEAN_DESCRIPTOR,
    MD_CHECK_DESCRIPTOR,
    MD_TOC_DESCRIPTOR,
    MD_LINKS_DESCRIPTOR,
    MD_STATS_DESCRIPTOR,
)

md_app = typer.Typer(
    name="md",
    help="Markdown utilities.",
    no_args_is_help=True,
    add_completion=False,
    context_settings={"help_option_names": ["--help"]},
    rich_markup_mode=None,
)


def _normalize_format(fmt: str | None) -> str | None:
    if fmt == "plain":
        return "human"
    return fmt


def _dispatch_md(
    command_id: str,
    request: object,
    mode: Mode,
    grants: Grants,
    *,
    cwd: Path,
    output_format: str | None = None,
) -> None:
    from ustaad.cli import compose, dispatch

    resolved_fmt = _normalize_format(output_format)
    options: dict[str, object] | None = (
        {"format": resolved_fmt} if resolved_fmt is not None else None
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


@md_app.command(
    "clean",
    help="Clean trailing whitespace, excessive blank lines, and line endings safely.",
    context_settings={"help_option_names": ["--help"]},
)
def md_clean_command(
    input: Annotated[
        str,
        typer.Argument(..., metavar="INPUT", help="Required source Markdown file."),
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
    trim_trailing_whitespace: Annotated[
        bool,
        typer.Option(
            "--trim-trailing-whitespace",
            help=(
                "Remove unnecessary trailing whitespace while keeping hard line breaks."
            ),
        ),
    ] = False,
    collapse_blank_lines: Annotated[
        bool,
        typer.Option(
            "--collapse-blank-lines",
            help="Collapse consecutive blank lines outside protected contexts.",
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
    """Clean a Markdown file conservatively into a new output file."""
    cwd = Path.cwd()
    options = MarkdownCleanOptions(
        trim_trailing_whitespace=trim_trailing_whitespace,
        collapse_blank_lines=collapse_blank_lines,
        line_ending=line_ending,  # type: ignore[arg-type]
        dry_run=dry_run,
    )
    request, mode, grants = build_md_clean_execution(
        input, output_path, options, cwd=cwd
    )
    _dispatch_md(MD_CLEAN_DESCRIPTOR.id, request, mode, grants, cwd=cwd)


@md_app.command(
    "check",
    help="Validate Markdown structural and formatting rules read-only.",
    context_settings={"help_option_names": ["--help"]},
)
def md_check_command(
    input: Annotated[
        str,
        typer.Argument(..., metavar="INPUT", help="Required source Markdown file."),
    ],
    strict: Annotated[
        bool,
        typer.Option(
            "--strict",
            help="Treat warning-severity findings as validation failures.",
        ),
    ] = False,
    output_format: Annotated[
        str,
        typer.Option(
            "--format",
            metavar="[plain|human|json]",
            help="Output format: plain, human, or json.",
        ),
    ] = "human",
) -> None:
    """Check Markdown structure and style conventions without modifying the file."""
    cwd = Path.cwd()
    request, mode, grants = build_md_check_execution(input, strict=strict, cwd=cwd)
    _dispatch_md(
        MD_CHECK_DESCRIPTOR.id,
        request,
        mode,
        grants,
        cwd=cwd,
        output_format=output_format,
    )


@md_app.command(
    "toc",
    help="Generate a Markdown table of contents and optionally export it.",
    context_settings={"help_option_names": ["--help"]},
)
def md_toc_command(
    input: Annotated[
        str,
        typer.Argument(..., metavar="INPUT", help="Required source Markdown file."),
    ],
    min_level: Annotated[
        int,
        typer.Option(
            "--min-level",
            help="Minimum heading level to include (1-6).",
        ),
    ] = 1,
    max_level: Annotated[
        int,
        typer.Option(
            "--max-level",
            help="Maximum heading level to include (1-6).",
        ),
    ] = 6,
    output_path: Annotated[
        str | None,
        typer.Option(
            "--output",
            "-o",
            metavar="OUTPUT",
            help="Optional destination file (must not already exist).",
        ),
    ] = None,
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            help="Preview export without creating or modifying files.",
        ),
    ] = False,
    output_format: Annotated[
        str,
        typer.Option(
            "--format",
            metavar="[plain|human|json]",
            help="Output format: plain, human, or json.",
        ),
    ] = "human",
) -> None:
    """Generate a hierarchical table of contents from Markdown headings."""
    cwd = Path.cwd()
    request, mode, grants = build_md_toc_execution(
        input,
        min_level=min_level,
        max_level=max_level,
        output_path=output_path,
        dry_run=dry_run,
        cwd=cwd,
    )
    _dispatch_md(
        MD_TOC_DESCRIPTOR.id,
        request,
        mode,
        grants,
        cwd=cwd,
        output_format=output_format,
    )


@md_app.command(
    "links",
    help="Extract, classify, and optionally check local links in Markdown.",
    context_settings={"help_option_names": ["--help"]},
)
def md_links_command(
    input: Annotated[
        str,
        typer.Argument(..., metavar="INPUT", help="Required source Markdown file."),
    ],
    link_type: Annotated[
        str,
        typer.Option(
            "--type",
            metavar="[all|external|internal|anchor|image]",
            help="Filter links by type: all, external, internal, anchor, or image.",
        ),
    ] = "all",
    check_local: Annotated[
        bool,
        typer.Option(
            "--check-local",
            help="Verify local relative targets and document anchors offline.",
        ),
    ] = False,
    output_format: Annotated[
        str,
        typer.Option(
            "--format",
            metavar="[plain|human|json]",
            help="Output format: plain, human, or json.",
        ),
    ] = "human",
) -> None:
    """Inspect Markdown links and images without network activity."""
    cwd = Path.cwd()
    request, mode, grants = build_md_links_execution(
        input,
        link_type=link_type,
        check_local=check_local,
        cwd=cwd,
    )
    _dispatch_md(
        MD_LINKS_DESCRIPTOR.id,
        request,
        mode,
        grants,
        cwd=cwd,
        output_format=output_format,
    )


@md_app.command(
    "stats",
    help="Report Markdown document, structural, and prose reading statistics.",
    context_settings={"help_option_names": ["--help"]},
)
def md_stats_command(
    input: Annotated[
        str,
        typer.Argument(..., metavar="INPUT", help="Required source Markdown file."),
    ],
    output_format: Annotated[
        str,
        typer.Option(
            "--format",
            metavar="[plain|human|json]",
            help="Output format: plain, human, or json.",
        ),
    ] = "human",
) -> None:
    """Report Markdown statistics read-only."""
    cwd = Path.cwd()
    request, mode, grants = build_md_stats_execution(input, cwd=cwd)
    _dispatch_md(
        MD_STATS_DESCRIPTOR.id,
        request,
        mode,
        grants,
        cwd=cwd,
        output_format=output_format,
    )


__all__ = [
    "MARKDOWN_DESCRIPTORS",
    "MD_CHECK_DESCRIPTOR",
    "MD_CLEAN_DESCRIPTOR",
    "MD_LINKS_DESCRIPTOR",
    "MD_STATS_DESCRIPTOR",
    "MD_TOC_DESCRIPTOR",
    "LineEnding",
    "build_md_check_execution",
    "build_md_clean_execution",
    "build_md_links_execution",
    "build_md_stats_execution",
    "build_md_toc_execution",
    "md_app",
]
