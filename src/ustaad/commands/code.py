"""Code Toolkit CLI commands, registry descriptors, and shared execution builders."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Annotated, Literal, cast

import typer

from ustaad.core import Effect, Mode
from ustaad.core.contracts import CommandResult, ExecutionContext, Grants
from ustaad.core.registry import CommandDescriptor
from ustaad.utilities.code import (
    DEFAULT_TODO_LIMIT,
    DEFAULT_TOP_FILES,
    DEFAULT_TREE_DEPTH,
    MAX_TODO_LIMIT,
    MAX_TOP_FILES,
    MAX_TREE_DEPTH,
    CodeScanFilters,
    CodeTreeOptions,
    CodeUsageError,
    build_code_read_grants,
    normalize_todo_tags,
    resolve_language_filters,
    run_code_languages,
    run_code_largest,
    run_code_stats,
    run_code_todos,
    run_code_tree,
)


def _request(data: object) -> dict[str, object]:
    if not isinstance(data, dict):
        raise ValueError("invalid code request")
    return cast(dict[str, object], data)


def _filters_from_request(req: dict[str, object]) -> CodeScanFilters:
    raw_langs = cast(tuple[str, ...] | list[str], req.get("languages", ()))
    raw_inc = cast(tuple[str, ...] | list[str], req.get("include", ()))
    raw_exc = cast(tuple[str, ...] | list[str], req.get("exclude", ()))
    return CodeScanFilters(
        languages=tuple(str(x) for x in raw_langs),
        include=tuple(str(x) for x in raw_inc),
        exclude=tuple(str(x) for x in raw_exc),
        use_default_excludes=bool(req.get("use_default_excludes", True)),
        use_gitignore=bool(req.get("use_gitignore", True)),
        include_hidden=bool(req.get("include_hidden", False)),
    )


def _handle_stats(data: object, ctx: ExecutionContext) -> CommandResult:
    req = _request(data)
    return run_code_stats(str(req["target"]), _filters_from_request(req), ctx)


def _handle_languages(data: object, ctx: ExecutionContext) -> CommandResult:
    req = _request(data)
    by = cast(Literal["lines", "files", "size"], str(req.get("by", "lines")))
    return run_code_languages(str(req["target"]), by, _filters_from_request(req), ctx)


def _handle_largest(data: object, ctx: ExecutionContext) -> CommandResult:
    req = _request(data)
    by = cast(Literal["lines", "code", "size"], str(req.get("by", "lines")))
    top = int(cast(int, req.get("top", DEFAULT_TOP_FILES)))
    min_lines = int(cast(int, req.get("min_lines", 0)))
    return run_code_largest(
        str(req["target"]), by, top, min_lines, _filters_from_request(req), ctx
    )


def _handle_tree(data: object, ctx: ExecutionContext) -> CommandResult:
    req = _request(data)
    opts = CodeTreeOptions(
        depth=int(cast(int, req.get("depth", DEFAULT_TREE_DEPTH))),
        dirs_only=bool(req.get("dirs_only", False)),
        show_size=bool(req.get("show_size", False)),
        show_lines=bool(req.get("show_lines", False)),
        ascii_tree=bool(req.get("ascii_tree", False)),
        code_only=bool(req.get("code_only", False)),
    )
    return run_code_tree(str(req["target"]), opts, _filters_from_request(req), ctx)


def _handle_todos(data: object, ctx: ExecutionContext) -> CommandResult:
    req = _request(data)
    raw_tags = cast(tuple[str, ...] | list[str], req.get("tags", ()))
    tags = tuple(str(x) for x in raw_tags)
    limit = int(cast(int, req.get("limit", DEFAULT_TODO_LIMIT)))
    return run_code_todos(
        str(req["target"]), tags, limit, _filters_from_request(req), ctx
    )


def build_code_stats_execution(
    target: str,
    *,
    filters: CodeScanFilters | None = None,
    cwd: Path,
) -> tuple[dict[str, object], Mode, Grants]:
    f = filters or CodeScanFilters()
    return (
        {
            "target": target,
            "languages": f.languages,
            "include": f.include,
            "exclude": f.exclude,
            "use_default_excludes": f.use_default_excludes,
            "use_gitignore": f.use_gitignore,
            "include_hidden": f.include_hidden,
        },
        Mode.INSPECT,
        build_code_read_grants(target, cwd),
    )


def build_code_languages_execution(
    target: str,
    *,
    by: str = "lines",
    filters: CodeScanFilters | None = None,
    cwd: Path,
) -> tuple[dict[str, object], Mode, Grants]:
    req, mode, grants = build_code_stats_execution(target, filters=filters, cwd=cwd)
    req["by"] = by
    return req, mode, grants


def build_code_largest_execution(
    target: str,
    *,
    by: str = "lines",
    top: int = DEFAULT_TOP_FILES,
    min_lines: int = 0,
    filters: CodeScanFilters | None = None,
    cwd: Path,
) -> tuple[dict[str, object], Mode, Grants]:
    req, mode, grants = build_code_stats_execution(target, filters=filters, cwd=cwd)
    req["by"] = by
    req["top"] = top
    req["min_lines"] = min_lines
    return req, mode, grants


def build_code_tree_execution(
    target: str,
    *,
    options: CodeTreeOptions | None = None,
    filters: CodeScanFilters | None = None,
    cwd: Path,
) -> tuple[dict[str, object], Mode, Grants]:
    opts = options or CodeTreeOptions()
    req, mode, grants = build_code_stats_execution(target, filters=filters, cwd=cwd)
    req["depth"] = opts.depth
    req["dirs_only"] = opts.dirs_only
    req["show_size"] = opts.show_size
    req["show_lines"] = opts.show_lines
    req["ascii_tree"] = opts.ascii_tree
    req["code_only"] = opts.code_only
    return req, mode, grants


def build_code_todos_execution(
    target: str,
    *,
    tags: tuple[str, ...] = (),
    limit: int = DEFAULT_TODO_LIMIT,
    filters: CodeScanFilters | None = None,
    cwd: Path,
) -> tuple[dict[str, object], Mode, Grants]:
    req, mode, grants = build_code_stats_execution(target, filters=filters, cwd=cwd)
    req["tags"] = tags
    req["limit"] = limit
    return req, mode, grants


_CODE_CAPS = Grants(effects=frozenset({Effect.READ}), recursive=True)

CODE_STATS = CommandDescriptor(
    "code",
    "stats",
    "Analyze source code counts and language composition.",
    _request,
    _handle_stats,
    capabilities=_CODE_CAPS,
    formats=("human", "json"),
)
CODE_LANGUAGES = CommandDescriptor(
    "code",
    "languages",
    "Rank programming languages by code lines, files, or size.",
    _request,
    _handle_languages,
    capabilities=_CODE_CAPS,
    formats=("human", "json"),
)
CODE_LARGEST = CommandDescriptor(
    "code",
    "largest",
    "Identify the largest source files by lines, code, or bytes.",
    _request,
    _handle_largest,
    capabilities=_CODE_CAPS,
    formats=("human", "json"),
)
CODE_TREE = CommandDescriptor(
    "code",
    "tree",
    "Display a safe, deterministic directory tree.",
    _request,
    _handle_tree,
    capabilities=_CODE_CAPS,
    formats=("human", "json"),
)
CODE_TODOS = CommandDescriptor(
    "code",
    "todos",
    "Find TODO/FIXME/HACK/XXX/BUG markers inside comments.",
    _request,
    _handle_todos,
    capabilities=_CODE_CAPS,
    formats=("human", "json"),
)

CODE_DESCRIPTORS = (
    CODE_STATS,
    CODE_LANGUAGES,
    CODE_LARGEST,
    CODE_TREE,
    CODE_TODOS,
)

code_app = typer.Typer(
    name="code",
    help="Offline, read-only source code analysis utilities.",
    no_args_is_help=True,
    add_completion=False,
    context_settings={"help_option_names": ["--help"]},
    rich_markup_mode=None,
)


def _normalize_output_format(value: str) -> str:
    return "human" if value == "plain" else value


def _validate_cli_languages(langs: list[str] | None) -> tuple[str, ...]:
    if not langs:
        return ()
    try:
        resolve_language_filters(langs)
    except CodeUsageError as exc:
        raise typer.BadParameter(str(exc)) from None
    return tuple(langs)


def _dispatch(
    name: str,
    data: dict[str, object],
    output_format: str,
    *,
    grants: Grants,
    cwd: Path,
) -> None:
    from ustaad.cli import compose, dispatch

    code = dispatch(
        compose(),
        "code." + name,
        data,
        cwd=cwd,
        root=cwd,
        output=sys.stdout.buffer,
        diagnostic=sys.stderr.buffer,
        mode=Mode.INSPECT,
        grants=grants,
        options={"format": _normalize_output_format(output_format)},
    )
    raise typer.Exit(code=int(code))


LangOpt = Annotated[
    list[str] | None,
    typer.Option(
        "--lang", "--language", help="Filter by canonical language ID or name."
    ),
]
IncOpt = Annotated[
    list[str] | None,
    typer.Option("--include", help="Include files matching glob pattern."),
]
ExcOpt = Annotated[
    list[str] | None,
    typer.Option("--exclude", help="Exclude paths matching glob pattern."),
]
HiddenOpt = Annotated[
    bool,
    typer.Option(
        "--include-hidden",
        "--hidden",
        help="Include hidden files and directories (except mandatory safety dirs).",
    ),
]
NoGitignoreOpt = Annotated[
    bool,
    typer.Option("--no-gitignore", help="Do not apply nested .gitignore rules."),
]
NoDefaultExcludesOpt = Annotated[
    bool,
    typer.Option(
        "--no-default-excludes",
        help="Disable ordinary dependency/build directory exclusions.",
    ),
]
OutFmt = Annotated[
    str,
    typer.Option(
        "--format",
        metavar="[plain|human|json]",
        help="Result output format: plain, human, or json.",
    ),
]


def _build_filters(
    lang: list[str] | None,
    include: list[str] | None,
    exclude: list[str] | None,
    hidden: bool,
    no_gitignore: bool,
    no_default_excludes: bool,
) -> CodeScanFilters:
    return CodeScanFilters(
        languages=_validate_cli_languages(lang),
        include=tuple(include or ()),
        exclude=tuple(exclude or ()),
        use_default_excludes=not no_default_excludes,
        use_gitignore=not no_gitignore,
        include_hidden=hidden,
    )


@code_app.command("stats")
def stats(
    path: Annotated[
        str, typer.Argument(metavar="PATH", help="Target directory or source file.")
    ] = ".",
    lang: LangOpt = None,
    include: IncOpt = None,
    exclude: ExcOpt = None,
    hidden: HiddenOpt = False,
    no_gitignore: NoGitignoreOpt = False,
    no_default_excludes: NoDefaultExcludesOpt = False,
    output_format: OutFmt = "human",
) -> None:
    """Summarize source code lines, comment density, and languages read-only."""
    cwd = Path.cwd()
    filters = _build_filters(
        lang, include, exclude, hidden, no_gitignore, no_default_excludes
    )
    req, _, grants = build_code_stats_execution(path, filters=filters, cwd=cwd)
    _dispatch("stats", req, output_format, grants=grants, cwd=cwd)


@code_app.command("languages")
def languages(
    path: Annotated[
        str, typer.Argument(metavar="PATH", help="Target directory or source file.")
    ] = ".",
    by: Annotated[
        str,
        typer.Option("--by", help="Rank by 'lines' (code lines), 'files', or 'size'."),
    ] = "lines",
    lang: LangOpt = None,
    include: IncOpt = None,
    exclude: ExcOpt = None,
    hidden: HiddenOpt = False,
    no_gitignore: NoGitignoreOpt = False,
    no_default_excludes: NoDefaultExcludesOpt = False,
    output_format: OutFmt = "human",
) -> None:
    """Rank detected programming languages deterministically."""
    if by not in {"lines", "files", "size"}:
        raise typer.BadParameter("--by must be 'lines', 'files', or 'size'")
    cwd = Path.cwd()
    filters = _build_filters(
        lang, include, exclude, hidden, no_gitignore, no_default_excludes
    )
    req, _, grants = build_code_languages_execution(
        path, by=by, filters=filters, cwd=cwd
    )
    _dispatch("languages", req, output_format, grants=grants, cwd=cwd)


@code_app.command("largest")
def largest(
    path: Annotated[
        str, typer.Argument(metavar="PATH", help="Target directory or source file.")
    ] = ".",
    by: Annotated[
        str,
        typer.Option("--by", help="Rank by 'lines' (physical), 'code', or 'size'."),
    ] = "lines",
    top: Annotated[
        int,
        typer.Option(
            "--top",
            min=0,
            max=MAX_TOP_FILES,
            help=f"Maximum files to return (0-{MAX_TOP_FILES}).",
        ),
    ] = DEFAULT_TOP_FILES,
    min_lines: Annotated[
        int,
        typer.Option("--min-lines", min=0, help="Minimum physical lines threshold."),
    ] = 0,
    lang: LangOpt = None,
    include: IncOpt = None,
    exclude: ExcOpt = None,
    hidden: HiddenOpt = False,
    no_gitignore: NoGitignoreOpt = False,
    no_default_excludes: NoDefaultExcludesOpt = False,
    output_format: OutFmt = "human",
) -> None:
    """List largest source files using bounded top-N retention."""
    if by not in {"lines", "code", "size"}:
        raise typer.BadParameter("--by must be 'lines', 'code', or 'size'")
    cwd = Path.cwd()
    filters = _build_filters(
        lang, include, exclude, hidden, no_gitignore, no_default_excludes
    )
    req, _, grants = build_code_largest_execution(
        path, by=by, top=top, min_lines=min_lines, filters=filters, cwd=cwd
    )
    _dispatch("largest", req, output_format, grants=grants, cwd=cwd)


@code_app.command("tree")
def tree(
    directory: Annotated[
        str, typer.Argument(metavar="DIRECTORY", help="Target project directory.")
    ] = ".",
    depth: Annotated[
        int,
        typer.Option(
            "--depth",
            min=0,
            max=MAX_TREE_DEPTH,
            help=f"Maximum displayed directory depth (0-{MAX_TREE_DEPTH}).",
        ),
    ] = DEFAULT_TREE_DEPTH,
    dirs_only: Annotated[
        bool, typer.Option("--dirs-only", help="Display directories only.")
    ] = False,
    show_size: Annotated[
        bool, typer.Option("--show-size", help="Display individual file sizes.")
    ] = False,
    show_lines: Annotated[
        bool,
        typer.Option(
            "--show-lines", help="Analyze and display physical source line counts."
        ),
    ] = False,
    ascii_tree: Annotated[
        bool, typer.Option("--ascii", help="Use ASCII connectors instead of Unicode.")
    ] = False,
    code_only: Annotated[
        bool,
        typer.Option(
            "--code-only",
            help="Show only recognized source files and their parent directories.",
        ),
    ] = False,
    lang: LangOpt = None,
    include: IncOpt = None,
    exclude: ExcOpt = None,
    hidden: HiddenOpt = False,
    no_gitignore: NoGitignoreOpt = False,
    no_default_excludes: NoDefaultExcludesOpt = False,
    output_format: OutFmt = "human",
) -> None:
    """Display a deterministic, safe project directory tree."""
    cwd = Path.cwd()
    filters = _build_filters(
        lang, include, exclude, hidden, no_gitignore, no_default_excludes
    )
    options = CodeTreeOptions(
        depth=depth,
        dirs_only=dirs_only,
        show_size=show_size,
        show_lines=show_lines,
        ascii_tree=ascii_tree,
        code_only=code_only,
    )
    req, _, grants = build_code_tree_execution(
        directory, options=options, filters=filters, cwd=cwd
    )
    _dispatch("tree", req, output_format, grants=grants, cwd=cwd)


@code_app.command("todos")
def todos(
    path: Annotated[
        str, typer.Argument(metavar="PATH", help="Target directory or source file.")
    ] = ".",
    tag: Annotated[
        list[str] | None,
        typer.Option(
            "--tag", help="Filter for specific marker tags (e.g. TODO, FIXME)."
        ),
    ] = None,
    limit: Annotated[
        int,
        typer.Option(
            "--limit",
            min=0,
            max=MAX_TODO_LIMIT,
            help=f"Maximum matches returned (0-{MAX_TODO_LIMIT}).",
        ),
    ] = DEFAULT_TODO_LIMIT,
    lang: LangOpt = None,
    include: IncOpt = None,
    exclude: ExcOpt = None,
    hidden: HiddenOpt = False,
    no_gitignore: NoGitignoreOpt = False,
    no_default_excludes: NoDefaultExcludesOpt = False,
    output_format: OutFmt = "human",
) -> None:
    """Extract TODO/FIXME/HACK/XXX/BUG markers from source comments read-only."""
    try:
        validated_tags = normalize_todo_tags(tag or ()) if tag else ()
    except CodeUsageError as exc:
        raise typer.BadParameter(str(exc)) from None
    cwd = Path.cwd()
    filters = _build_filters(
        lang, include, exclude, hidden, no_gitignore, no_default_excludes
    )
    req, _, grants = build_code_todos_execution(
        path, tags=validated_tags, limit=limit, filters=filters, cwd=cwd
    )
    _dispatch("todos", req, output_format, grants=grants, cwd=cwd)


__all__ = [
    "CODE_DESCRIPTORS",
    "build_code_languages_execution",
    "build_code_largest_execution",
    "build_code_stats_execution",
    "build_code_todos_execution",
    "build_code_tree_execution",
    "code_app",
]
