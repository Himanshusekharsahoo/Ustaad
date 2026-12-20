"""JSON Toolkit CLI commands wired to the shared JSON utility engines."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Annotated

import typer

from ustaad.core import Effect, Mode
from ustaad.core.contracts import Grants
from ustaad.core.registry import CommandDescriptor
from ustaad.utilities.json import (
    DEFAULT_INDENT,
    JsonDiffRequest,
    JsonFormatOptions,
    JsonFormatRequest,
    JsonMinifyOptions,
    JsonMinifyRequest,
    JsonQueryRequest,
    JsonStatsRequest,
    JsonValidateRequest,
    build_read_grants,
    build_write_execution,
    ensure_json_diff_request,
    ensure_json_format_request,
    ensure_json_minify_request,
    ensure_json_query_request,
    ensure_json_stats_request,
    ensure_json_validate_request,
    run_json_diff,
    run_json_format,
    run_json_minify,
    run_json_query,
    run_json_stats,
    run_json_validate,
)


def build_json_format_execution(
    input_path: str,
    output_path: str,
    options: JsonFormatOptions,
    *,
    cwd: Path,
) -> tuple[JsonFormatRequest, Mode, Grants]:
    """Build request, mode, and grants for JSON formatting."""
    request = JsonFormatRequest(
        input_path=input_path,
        output_path=output_path,
        options=options,
    )
    mode, grants = build_write_execution(
        input_path, output_path, dry_run=options.dry_run, cwd=cwd
    )
    return request, mode, grants


def build_json_validate_execution(
    input_path: str, *, cwd: Path
) -> tuple[JsonValidateRequest, Mode, Grants]:
    """Build request, mode, and read grants for JSON validation."""
    return (
        JsonValidateRequest(input_path=input_path),
        Mode.INSPECT,
        build_read_grants((input_path,), cwd),
    )


def build_json_minify_execution(
    input_path: str,
    output_path: str,
    options: JsonMinifyOptions,
    *,
    cwd: Path,
) -> tuple[JsonMinifyRequest, Mode, Grants]:
    """Build request, mode, and grants for JSON minification."""
    request = JsonMinifyRequest(
        input_path=input_path,
        output_path=output_path,
        options=options,
    )
    mode, grants = build_write_execution(
        input_path, output_path, dry_run=options.dry_run, cwd=cwd
    )
    return request, mode, grants


def build_json_diff_execution(
    old_path: str,
    new_path: str,
    *,
    unordered_arrays: bool = False,
    cwd: Path,
) -> tuple[JsonDiffRequest, Mode, Grants]:
    """Build request, mode, and read grants for structural JSON comparison."""
    return (
        JsonDiffRequest(
            old_path=old_path,
            new_path=new_path,
            unordered_arrays=unordered_arrays,
        ),
        Mode.INSPECT,
        build_read_grants((old_path, new_path), cwd),
    )


def build_json_query_execution(
    input_path: str, *, query: str, cwd: Path
) -> tuple[JsonQueryRequest, Mode, Grants]:
    """Build request, mode, and read grants for JSON path extraction."""
    return (
        JsonQueryRequest(input_path=input_path, query=query),
        Mode.INSPECT,
        build_read_grants((input_path,), cwd),
    )


def build_json_stats_execution(
    input_path: str, *, cwd: Path
) -> tuple[JsonStatsRequest, Mode, Grants]:
    """Build request, mode, and read grants for JSON structure statistics."""
    return (
        JsonStatsRequest(input_path=input_path),
        Mode.INSPECT,
        build_read_grants((input_path,), cwd),
    )


JSON_FORMAT_DESCRIPTOR = CommandDescriptor(
    group="json",
    name="format",
    description="Pretty-print JSON documents safely into a new file.",
    validate=ensure_json_format_request,
    handler=run_json_format,
    capabilities=Grants(effects=frozenset({Effect.READ, Effect.CREATE})),
    formats=("human", "json"),
)

JSON_VALIDATE_DESCRIPTOR = CommandDescriptor(
    group="json",
    name="validate",
    description="Validate strict RFC 8259 JSON syntax and duplicate keys.",
    validate=ensure_json_validate_request,
    handler=run_json_validate,
    capabilities=Grants(effects=frozenset({Effect.READ})),
    formats=("human", "json"),
)

JSON_MINIFY_DESCRIPTOR = CommandDescriptor(
    group="json",
    name="minify",
    description="Remove unnecessary whitespace from JSON safely into a new file.",
    validate=ensure_json_minify_request,
    handler=run_json_minify,
    capabilities=Grants(effects=frozenset({Effect.READ, Effect.CREATE})),
    formats=("human", "json"),
)

JSON_DIFF_DESCRIPTOR = CommandDescriptor(
    group="json",
    name="diff",
    description="Compare two JSON documents structurally.",
    validate=ensure_json_diff_request,
    handler=run_json_diff,
    capabilities=Grants(effects=frozenset({Effect.READ})),
    formats=("human", "json"),
)

JSON_QUERY_DESCRIPTOR = CommandDescriptor(
    group="json",
    name="query",
    description="Extract values using deterministic dotted/bracket query paths.",
    validate=ensure_json_query_request,
    handler=run_json_query,
    capabilities=Grants(effects=frozenset({Effect.READ})),
    formats=("human", "json"),
)

JSON_STATS_DESCRIPTOR = CommandDescriptor(
    group="json",
    name="stats",
    description="Analyze JSON structural nodes, depth, and value type counts.",
    validate=ensure_json_stats_request,
    handler=run_json_stats,
    capabilities=Grants(effects=frozenset({Effect.READ})),
    formats=("human", "json"),
)

JSON_DESCRIPTORS: tuple[CommandDescriptor, ...] = (
    JSON_FORMAT_DESCRIPTOR,
    JSON_VALIDATE_DESCRIPTOR,
    JSON_MINIFY_DESCRIPTOR,
    JSON_DIFF_DESCRIPTOR,
    JSON_QUERY_DESCRIPTOR,
    JSON_STATS_DESCRIPTOR,
)

json_app = typer.Typer(
    name="json",
    help="JSON utilities.",
    no_args_is_help=True,
    add_completion=False,
    context_settings={"help_option_names": ["--help"]},
    rich_markup_mode=None,
)


def _normalize_format(fmt: str | None) -> str | None:
    if fmt == "plain":
        return "human"
    return fmt


def _dispatch_json(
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


@json_app.command(
    "format",
    help="Pretty-print a JSON file safely into a new output file.",
    context_settings={"help_option_names": ["--help"]},
)
def json_format_command(
    input: Annotated[
        str,
        typer.Argument(..., metavar="INPUT", help="Required source JSON file."),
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
    indent: Annotated[
        int,
        typer.Option(
            "--indent",
            help="Indentation width in spaces (1-8).",
        ),
    ] = DEFAULT_INDENT,
    sort_keys: Annotated[
        bool,
        typer.Option(
            "--sort-keys",
            help="Sort object members lexicographically by key.",
        ),
    ] = False,
    ensure_ascii: Annotated[
        bool,
        typer.Option(
            "--ensure-ascii",
            help="Escape non-ASCII characters using \\uXXXX sequences.",
        ),
    ] = False,
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            help="Preview without creating or modifying files.",
        ),
    ] = False,
    output_format: Annotated[
        str,
        typer.Option(
            "--format",
            metavar="[plain|human|json]",
            help="Result output format: plain, human, or json.",
        ),
    ] = "human",
) -> None:
    """Format JSON safely into a new output file."""
    cwd = Path.cwd()
    options = JsonFormatOptions(
        indent=indent,
        sort_keys=sort_keys,
        ensure_ascii=ensure_ascii,
        dry_run=dry_run,
    )
    request, mode, grants = build_json_format_execution(
        input, output_path, options, cwd=cwd
    )
    _dispatch_json(
        JSON_FORMAT_DESCRIPTOR.id,
        request,
        mode,
        grants,
        cwd=cwd,
        output_format=output_format,
    )


@json_app.command(
    "validate",
    help="Validate JSON syntax and strict duplicate-key rules read-only.",
    context_settings={"help_option_names": ["--help"]},
)
def json_validate_command(
    input: Annotated[
        str,
        typer.Argument(..., metavar="INPUT", help="Required source JSON file."),
    ],
    output_format: Annotated[
        str,
        typer.Option(
            "--format",
            metavar="[plain|human|json]",
            help="Result output format: plain, human, or json.",
        ),
    ] = "human",
) -> None:
    """Validate a JSON document read-only."""
    cwd = Path.cwd()
    request, mode, grants = build_json_validate_execution(input, cwd=cwd)
    _dispatch_json(
        JSON_VALIDATE_DESCRIPTOR.id,
        request,
        mode,
        grants,
        cwd=cwd,
        output_format=output_format,
    )


@json_app.command(
    "minify",
    help="Minify JSON by removing unnecessary whitespace safely into a new file.",
    context_settings={"help_option_names": ["--help"]},
)
def json_minify_command(
    input: Annotated[
        str,
        typer.Argument(..., metavar="INPUT", help="Required source JSON file."),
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
    sort_keys: Annotated[
        bool,
        typer.Option(
            "--sort-keys",
            help="Sort object members lexicographically by key.",
        ),
    ] = False,
    ensure_ascii: Annotated[
        bool,
        typer.Option(
            "--ensure-ascii",
            help="Escape non-ASCII characters using \\uXXXX sequences.",
        ),
    ] = False,
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            help="Preview without creating or modifying files.",
        ),
    ] = False,
    output_format: Annotated[
        str,
        typer.Option(
            "--format",
            metavar="[plain|human|json]",
            help="Result output format: plain, human, or json.",
        ),
    ] = "human",
) -> None:
    """Minify JSON safely into a new output file."""
    cwd = Path.cwd()
    options = JsonMinifyOptions(
        sort_keys=sort_keys,
        ensure_ascii=ensure_ascii,
        dry_run=dry_run,
    )
    request, mode, grants = build_json_minify_execution(
        input, output_path, options, cwd=cwd
    )
    _dispatch_json(
        JSON_MINIFY_DESCRIPTOR.id,
        request,
        mode,
        grants,
        cwd=cwd,
        output_format=output_format,
    )


@json_app.command(
    "diff",
    help="Compare two JSON documents structurally and read-only.",
    context_settings={"help_option_names": ["--help"]},
)
def json_diff_command(
    old_json: Annotated[
        str,
        typer.Argument(..., metavar="OLD_JSON", help="First JSON file to compare."),
    ],
    new_json: Annotated[
        str,
        typer.Argument(..., metavar="NEW_JSON", help="Second JSON file to compare."),
    ],
    unordered_arrays: Annotated[
        bool,
        typer.Option(
            "--unordered-arrays",
            help="Compare arrays using multiset element semantics instead of order.",
        ),
    ] = False,
    output_format: Annotated[
        str,
        typer.Option(
            "--format",
            metavar="[plain|human|json]",
            help="Result output format: plain, human, or json.",
        ),
    ] = "human",
) -> None:
    """Compare two JSON documents structurally."""
    cwd = Path.cwd()
    request, mode, grants = build_json_diff_execution(
        old_json, new_json, unordered_arrays=unordered_arrays, cwd=cwd
    )
    _dispatch_json(
        JSON_DIFF_DESCRIPTOR.id,
        request,
        mode,
        grants,
        cwd=cwd,
        output_format=output_format,
    )


@json_app.command(
    "query",
    help="Extract values from JSON using dotted and bracket query paths.",
    context_settings={"help_option_names": ["--help"]},
)
def json_query_command(
    input: Annotated[
        str,
        typer.Argument(..., metavar="INPUT", help="Required source JSON file."),
    ],
    query_path: Annotated[
        str,
        typer.Argument(
            ...,
            metavar="QUERY_PATH",
            help='Query path (e.g. $, users[0].name, ["app.version"]).',
        ),
    ],
    output_format: Annotated[
        str,
        typer.Option(
            "--format",
            metavar="[plain|human|json]",
            help="Result output format: plain, human, or json.",
        ),
    ] = "human",
) -> None:
    """Query a JSON document read-only."""
    cwd = Path.cwd()
    request, mode, grants = build_json_query_execution(input, query=query_path, cwd=cwd)
    _dispatch_json(
        JSON_QUERY_DESCRIPTOR.id,
        request,
        mode,
        grants,
        cwd=cwd,
        output_format=output_format,
    )


@json_app.command(
    "stats",
    help="Analyze JSON nodes, nesting depth, and value-type statistics read-only.",
    context_settings={"help_option_names": ["--help"]},
)
def json_stats_command(
    input: Annotated[
        str,
        typer.Argument(..., metavar="INPUT", help="Required source JSON file."),
    ],
    output_format: Annotated[
        str,
        typer.Option(
            "--format",
            metavar="[plain|human|json]",
            help="Result output format: plain, human, or json.",
        ),
    ] = "human",
) -> None:
    """Analyze JSON statistics read-only."""
    cwd = Path.cwd()
    request, mode, grants = build_json_stats_execution(input, cwd=cwd)
    _dispatch_json(
        JSON_STATS_DESCRIPTOR.id,
        request,
        mode,
        grants,
        cwd=cwd,
        output_format=output_format,
    )


__all__ = [
    "JSON_DESCRIPTORS",
    "JSON_DIFF_DESCRIPTOR",
    "JSON_FORMAT_DESCRIPTOR",
    "JSON_MINIFY_DESCRIPTOR",
    "JSON_QUERY_DESCRIPTOR",
    "JSON_STATS_DESCRIPTOR",
    "JSON_VALIDATE_DESCRIPTOR",
    "build_json_diff_execution",
    "build_json_format_execution",
    "build_json_minify_execution",
    "build_json_query_execution",
    "build_json_stats_execution",
    "build_json_validate_execution",
    "json_app",
]
