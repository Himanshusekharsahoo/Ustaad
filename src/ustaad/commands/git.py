"""Read-only Git Toolkit command registration."""
# pyright: reportUnknownParameterType=false, reportMissingParameterType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownMemberType=false, reportGeneralTypeIssues=false

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import typer

from ustaad.core import Effect, Mode
from ustaad.core.contracts import Cause, CommandResult, Grants
from ustaad.core.registry import CommandDescriptor
from ustaad.exit_codes import ExitCode
from ustaad.utilities import git as engine

_OPTIONS = {
    "status": "",
    "overview": "health",
    "history": "limit author path message revision blame since until",
    "branches": "compare stale stale_days",
    "staged": "review threshold",
    "large": "limit minimum extension history storage history_limit",
    "contributors": "limit author since until",
    "stats": "limit since until group",
}


def _handle(name, data, ctx):
    if name == "branches" and data.get("compare") and "..." not in data["compare"]:
        raise ValueError("Expected BASE...TARGET")
    if data.get("stale_days") is not None and (
        name != "branches" or not data.get("stale")
    ):
        raise ValueError("--stale-days requires git branches --stale")
    if data.get("history_limit") is not None and (
        name != "large" or not data.get("history")
    ):
        raise ValueError("--history-limit requires git large --history")
    try:
        result = _invoke(name, data, ctx)
    except (FileNotFoundError, NotADirectoryError, ValueError):
        return CommandResult(
            ctx.command_id,
            errors=(Cause(0, 0, ExitCode.INPUT_ERROR, "git-input"),),
            message="Check the repository root, revision and paths.",
        )
    except OSError:
        return CommandResult(
            ctx.command_id,
            errors=(Cause(0, 0, ExitCode.EXTERNAL_FAILURE, "git-execution"),),
            message="Git could not complete the inspection.",
        )
    ignored = tuple(
        "--" + k.replace("_", "-")
        for k, v in data.items()
        if k != "target"
        and k not in _OPTIONS[name].split()
        and v
        != {
            "limit": 20,
            "group": "day",
            "minimum": 10485760,
            "threshold": 10485760,
        }.get(k)
        and v is not False
    )
    return (
        replace(
            result, warnings=(*result.warnings, "Unused options: " + ", ".join(ignored))
        )
        if ignored
        else result
    )


def _invoke(name, data, ctx):
    target = str(data.get("target", "."))
    fn = getattr(engine, "run_" + name)
    if name == "branches":
        return fn(
            ctx,
            target,
            compare=data.get("compare"),
            stale=bool(data.get("stale")),
            stale_days=data.get("stale_days") or 90,
        )
    if name == "overview":
        return fn(ctx, target, health=bool(data.get("health")))
    if name == "history":
        return fn(
            ctx,
            target,
            int(data.get("limit", 20)),
            data.get("author"),
            data.get("path"),
            data.get("message"),
            data.get("revision"),
            data.get("blame"),
            data.get("since"),
            data.get("until"),
        )
    if name == "contributors":
        return fn(
            ctx,
            target,
            int(data.get("limit", 20)),
            data.get("author"),
            data.get("since"),
            data.get("until"),
        )
    if name == "stats":
        return fn(
            ctx,
            target,
            int(data.get("limit", 20)),
            data.get("since"),
            data.get("until"),
            data.get("group", "day"),
        )
    if name == "staged":
        return fn(
            ctx,
            target,
            bool(data.get("review")),
            int(data.get("threshold", 10 * 1024 * 1024)),
        )
    if name == "large":
        return fn(
            ctx,
            target,
            int(data.get("limit", 20)),
            int(data.get("minimum", 10 * 1024 * 1024)),
            data.get("extension"),
            bool(data.get("history")),
            bool(data.get("storage")),
            history_limit=data.get("history_limit") or 64,
        )
    return (
        fn(ctx, target, int(data.get("limit", 20)))
        if name in {"history", "large", "stats"}
        else fn(ctx, target)
    )


def _desc(name):
    return CommandDescriptor(
        "git",
        name,
        name.replace("_", " ").title(),
        lambda d: d,
        lambda d, c: _handle(name, d, c),
        capabilities=Grants(effects=frozenset({Effect.READ}), recursive=False),
        formats=("human", "json"),
    )


GIT_DESCRIPTORS = tuple(
    _desc(n)
    for n in (
        "status",
        "overview",
        "history",
        "branches",
        "staged",
        "large",
        "contributors",
        "stats",
    )
)
git_app = typer.Typer(
    name="git",
    help="Read-only Git repository inspection.",
    no_args_is_help=True,
    add_completion=False,
)


def _dispatch(
    name,
    target,
    limit,
    fmt,
    health=False,
    compare=None,
    stale=False,
    author=None,
    path=None,
    message=None,
    revision=None,
    blame=None,
    since=None,
    until=None,
    group="day",
    review=False,
    threshold=10 * 1024 * 1024,
    minimum=10 * 1024 * 1024,
    extension=None,
    history=False,
    stale_days=None,
    history_limit=None,
    storage=False,
):
    import sys

    from ustaad.cli import compose, dispatch
    from ustaad.core.contracts import Grants

    code = dispatch(
        compose(),
        f"git.{name}",
        {
            "target": target,
            "limit": limit,
            "health": health,
            "compare": compare,
            "stale": stale,
            "author": author,
            "path": path,
            "message": message,
            "revision": revision,
            "blame": blame,
            "since": since,
            "until": until,
            "group": group,
            "review": review,
            "threshold": threshold,
            "minimum": minimum,
            "extension": extension,
            "history": history,
            "stale_days": stale_days,
            "history_limit": history_limit,
            "storage": storage,
        },
        cwd=Path.cwd(),
        root=Path.cwd(),
        output=sys.stdout.buffer,
        diagnostic=sys.stderr.buffer,
        mode=Mode.INSPECT,
        grants=Grants(
            frozenset({Effect.READ}),
            frozenset(
                {
                    (
                        Path(target)
                        if Path(target).is_absolute()
                        else Path.cwd() / target
                    ).resolve()
                }
            ),
            False,
        ),
        options={"format": fmt},
    )
    raise typer.Exit(code=int(code))


def _command(name):
    def f(
        target: str = typer.Argument("."),
        limit: int = typer.Option(20, min=0, max=1000),
        output_format: str = typer.Option("human", "--format"),
        health: bool = typer.Option(False, "--health"),
        compare: str | None = typer.Option(None, "--compare"),
        stale: bool = typer.Option(False, "--stale"),
        author: str | None = typer.Option(None, "--author"),
        path: str | None = typer.Option(None, "--path"),
        message: str | None = typer.Option(None, "--message"),
        revision: str | None = typer.Option(None, "--revision"),
        blame: str | None = typer.Option(None, "--blame"),
        since: str | None = typer.Option(None, "--since"),
        until: str | None = typer.Option(None, "--until"),
        group: str = typer.Option("day", "--group"),
        review: bool = typer.Option(False, "--review"),
        threshold: int = typer.Option(10 * 1024 * 1024, "--threshold"),
        minimum: int = typer.Option(10 * 1024 * 1024, "--minimum"),
        extension: str | None = typer.Option(None, "--extension"),
        history: bool = typer.Option(False, "--history"),
        stale_days: int | None = typer.Option(
            None,
            "--stale-days",
            min=1,
            help="Complete days of inactivity (default 90). Requires --stale.",
        ),
        history_limit: int | None = typer.Option(
            None,
            "--history-limit",
            min=1,
            max=1000,
            help="HEAD commits to inspect (default 64). Requires --history.",
        ),
        storage: bool = typer.Option(False, "--storage"),
    ) -> None:
        if name == "stats" and group not in {"day", "month"}:
            raise typer.BadParameter("must be one of: day, month", param_hint="--group")
        _dispatch(
            name,
            target,
            limit,
            output_format,
            health,
            compare,
            stale,
            author,
            path,
            message,
            revision,
            blame,
            since,
            until,
            group,
            review,
            threshold,
            minimum,
            extension,
            history,
            stale_days,
            history_limit,
            storage,
        )

    f.__name__ = name
    git_app.command(
        name,
        help="Applicable options besides --format: "
        + (
            " ".join("--" + k.replace("_", "-") for k in _OPTIONS[name].split())
            or "none"
        )
        + ". Other shared options are ignored.",
    )(f)
    return f


for _name in (
    "status",
    "overview",
    "history",
    "branches",
    "staged",
    "large",
    "contributors",
    "stats",
):
    _command(_name)
