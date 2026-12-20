"""CLI composition root for Ustaad."""

from __future__ import annotations

import io
import os
import sys
from dataclasses import replace
from pathlib import Path
from typing import Annotated, Any, BinaryIO

import typer
from rich.console import Console
from typer.core import TyperGroup

from ustaad import __version__
from ustaad.commands import (
    api_app,
    cleanup_app,
    code_app,
    csv_app,
    debug_app,
    dependencies_app,
    discover_root_commands,
    env_app,
    files_app,
    git_app,
    json_app,
    logs_app,
    md_app,
    project_app,
    registered_descriptors,
    scaffold_app,
    secrets_app,
    snapshot_app,
    system_app,
    text_app,
    workflow_app,
)
from ustaad.config import locations, merge
from ustaad.core import Mode
from ustaad.core.contracts import Cause, CommandResult, ExecutionContext, Grants
from ustaad.core.limits import Budget, Limits, Refused
from ustaad.core.registry import Registry, resolve
from ustaad.core.reporting import deliver, encode, render_plain, resolve_exit
from ustaad.exit_codes import ExitCode
from ustaad.presentation import (
    render_root_help,
    render_usage_error,
    render_welcome,
    result_renderable,
    run_interactive,
)

_USAGE_ERROR_TYPES = frozenset(
    {
        "UsageError",
        "NoSuchOption",
        "NoSuchCommand",
        "MissingParameter",
        "BadParameter",
    }
)


class ResultTyperGroup(TyperGroup):
    """Keep Click parsing, replacing only expected usage diagnostics."""

    def _emit_usage_error(self, exc: Exception) -> None:
        message = str(exc)
        unknown = type(exc).__name__ == "NoSuchCommand" or "No such command" in message
        detail = (
            "Unknown command: " + message.split(": ", 1)[1]
            if unknown and ": " in message
            else message
        )
        render_usage_error(detail, unknown_command=unknown)
        raise typer.Exit(code=int(ExitCode.USAGE_ERROR)) from None

    def parse_args(self, ctx: Any, args: list[str]) -> list[str]:
        try:
            return super().parse_args(ctx, args)
        except Exception as exc:
            if type(exc).__name__ not in _USAGE_ERROR_TYPES:
                raise
            self._emit_usage_error(exc)
            raise  # pragma: no cover

    def invoke(self, ctx: Any) -> Any:
        try:
            return super().invoke(ctx)
        except Exception as exc:
            if type(exc).__name__ not in _USAGE_ERROR_TYPES:
                raise
            self._emit_usage_error(exc)
            raise  # pragma: no cover

    def get_command(self, ctx: Any, cmd_name: str) -> Any:
        command = super().get_command(ctx, cmd_name)
        if command is None:
            render_usage_error(f"Unknown command: {cmd_name}", unknown_command=True)
            raise typer.Exit(code=int(ExitCode.USAGE_ERROR))
        return command


app = typer.Typer(
    name="ustaad",
    cls=ResultTyperGroup,
    help="Ustaad — Your Everyday Developer Companion.",
    add_completion=False,
    no_args_is_help=False,
    context_settings={"help_option_names": []},
    rich_markup_mode=None,
)


def compose() -> Registry:
    """Construct a fresh catalog of currently implemented product commands."""
    return Registry(registered_descriptors())


def explicit_output(ctx: typer.Context) -> dict[str, object]:
    """Keep explicit false values. Parser defaults are not user choices."""
    options: dict[str, object] = {}
    for name in ("quiet", "format", "color"):
        source = ctx.get_parameter_source(name)
        if source is not None and source.name == "COMMANDLINE":
            options[name] = ctx.params[name]
    return options


NO_GRANTS = Grants()


def _invoke_command(
    registry: Registry,
    key: str,
    data: object,
    *,
    cwd: Path,
    root: Path,
    output_is_tty_capable: bool,
    mode: Mode = Mode.INSPECT,
    grants: Grants = NO_GRANTS,
    explicit: Path | None = None,
    options: dict[str, object] | None = None,
) -> tuple[CommandResult, Budget, bool, bool, ExitCode]:
    """Resolve configuration, build ExecutionContext, and invoke descriptor."""
    result = CommandResult(key)
    budget = Budget()
    machine = (options or {}).get("format") == "json"
    color_auto = False
    try:
        cmd = resolve(registry, key)
        user, state = locations()
        cfg = merge(
            cwd,
            user=user,
            explicit=explicit,
            cli={"output": options or {}},
            boundary=root,
        )
        values = dict(cfg.values)
        fmt = values["output.format"]
        machine = fmt == "json"
        if fmt not in cmd.formats:
            raise ValueError("format")
        limits = {
            k[7:]: v
            for k, v in cfg.values
            if k.startswith("limits.") and type(v) is int
        }
        budget = Budget(Limits(**limits))
        origins = tuple(
            (name, tuple((o.layer, o.source) for o in chain))
            for name, chain in cfg.origins
        )
        protected = {
            user,
            state,
            *[
                src
                for _, chain in origins
                for layer, src in chain
                if layer in {"project", "explicit"}
            ],
        }
        if explicit is not None:
            protected.add(cwd / explicit)
        color_auto = not machine and values["output.color"] == "auto"
        invocation = ExecutionContext(
            key,
            root,
            cwd,
            mode,
            grants,
            budget,
            format="json" if machine else "human",
            quiet=bool(values["output.quiet"]),
            color=color_auto and output_is_tty_capable,
            config=cfg.values,
            origins=origins,
            protected=tuple(sorted(protected)),
        )
        if not grants.effects <= cmd.capabilities.effects or (
            grants.recursive and not cmd.capabilities.recursive
        ):
            raise Refused("capabilities")
        result = replace(cmd.invoke(invocation, data), preview=mode == Mode.PREVIEW)
    except KeyboardInterrupt:
        result = replace(result, interrupted=True)
    except Exception as exc:
        if isinstance(exc, Refused):
            cause = ExitCode.SAFETY_REFUSAL
        elif isinstance(exc, ValueError):
            cause = ExitCode.USAGE_ERROR
        elif isinstance(exc, OSError):
            cause = ExitCode.INPUT_ERROR
        else:
            cause = ExitCode.EXTERNAL_FAILURE
        result = replace(result, errors=(Cause(0, 0, cause, "execution"),))
    code = resolve_exit(result)
    return result, budget, machine, color_auto, code


def execute_command(
    registry: Registry,
    key: str,
    data: object,
    *,
    cwd: Path,
    root: Path,
    mode: Mode = Mode.INSPECT,
    grants: Grants = NO_GRANTS,
    explicit: Path | None = None,
    options: dict[str, object] | None = None,
) -> tuple[CommandResult, ExitCode]:
    """Execute a registered command and return its structured result and exit code."""
    result, _, _, _, code = _invoke_command(
        registry,
        key,
        data,
        cwd=cwd,
        root=root,
        output_is_tty_capable=False,
        mode=mode,
        grants=grants,
        explicit=explicit,
        options=options,
    )
    return result, code


def _render_human_bytes(result: CommandResult, *, color: bool) -> bytes:
    if not color:
        return render_plain(result).encode()
    buffer = io.StringIO()
    console = Console(
        file=buffer,
        force_terminal=True,
        color_system="truecolor",
        highlight=False,
        soft_wrap=True,
    )
    console.print(result_renderable(result, color=True, width=console.width))
    return buffer.getvalue().encode("utf-8")


def dispatch(
    registry: Registry,
    key: str,
    data: object,
    *,
    cwd: Path,
    root: Path,
    output: BinaryIO,
    diagnostic: BinaryIO,
    mode: Mode = Mode.INSPECT,
    grants: Grants = NO_GRANTS,
    explicit: Path | None = None,
    options: dict[str, object] | None = None,
) -> ExitCode:
    """Resolve configuration only after a concrete descriptor has been selected."""
    result, budget, machine, color_auto, code = _invoke_command(
        registry,
        key,
        data,
        cwd=cwd,
        root=root,
        output_is_tty_capable=should_use_color(output),
        mode=mode,
        grants=grants,
        explicit=explicit,
        options=options,
    )
    validation_only = code == ExitCode.VALIDATION_FAILURE and not result.errors
    target = output if (machine or not code or validation_only) else diagnostic
    render_color = color_auto and should_use_color(target)
    delivered_result = False
    sink_failed = False
    sink = ExitCode.SUCCESS
    try:
        payload = (
            encode(result, budget)
            if machine
            else _render_human_bytes(result, color=render_color)
        )
        sink = deliver(
            payload,
            target,
            progress=any(
                i.effects or i.state in ("read", "committed", "uncertain")
                for i in result.results
            ),
        )
        sink_failed = bool(sink)
        delivered_result = not sink_failed
    except KeyboardInterrupt:
        deliver(b"ustaad: interrupted\n", diagnostic)
        return ExitCode.USER_INTERRUPTED
    except Refused:
        sink = ExitCode.SAFETY_REFUSAL
    except Exception:
        sink = ExitCode.EXTERNAL_FAILURE
    if (
        (sink_failed and target is not diagnostic)
        or (not delivered_result and not sink_failed)
        or (code and machine)
    ):
        deliver(b"ustaad: execution failed\n", diagnostic)
    if code == ExitCode.USER_INTERRUPTED or not sink:
        return code
    return ExitCode.PARTIAL_FAILURE if any(i.effects for i in result.results) else sink


def should_use_color(stream: object) -> bool:
    """Return True only when writing to an interactive TTY without NO_COLOR."""
    if os.environ.get("NO_COLOR") is not None:
        return False
    isatty = getattr(stream, "isatty", None)
    return bool(isatty and isatty())


def _build_console(*, stderr: bool = False) -> Console:
    """Create a Rich console that avoids ANSI escape codes when non-interactive."""
    target = sys.stderr if stderr else sys.stdout
    interactive = should_use_color(target)
    return Console(
        stderr=stderr,
        no_color=not interactive,
        highlight=False,
        soft_wrap=True,
    )


def _version_callback(value: bool) -> None:
    """Print the authoritative package version and exit cleanly."""
    if value:
        console = _build_console()
        console.print(f"ustaad {__version__}")
        raise typer.Exit(code=int(ExitCode.SUCCESS))


def _help_callback(value: bool) -> None:
    """Print compact custom help before Typer dispatches a command."""
    if value:
        render_root_help(commands=discover_root_commands(compose()))
        raise typer.Exit(code=int(ExitCode.SUCCESS))


@app.callback(invoke_without_command=True)
def main(
    ctx: typer.Context,
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            "-V",
            callback=_version_callback,
            is_eager=True,
            help="Show the installed Ustaad version and exit.",
        ),
    ] = False,
    help: Annotated[
        bool,
        typer.Option(
            "--help",
            callback=_help_callback,
            is_eager=True,
            help="Display help information.",
        ),
    ] = False,
) -> None:
    """Ustaad — Your Everyday Developer Companion."""
    _ = version, help
    if ctx.invoked_subcommand is None:
        render_welcome(__version__)
        raise typer.Exit(code=int(ExitCode.SUCCESS))


app.add_typer(
    text_app,
    name="text",
    cls=ResultTyperGroup,
    context_settings={"help_option_names": ["--help"]},
)
app.add_typer(
    md_app,
    name="md",
    cls=ResultTyperGroup,
    context_settings={"help_option_names": ["--help"]},
)
app.add_typer(
    json_app,
    name="json",
    cls=ResultTyperGroup,
    context_settings={"help_option_names": ["--help"]},
)
app.add_typer(
    logs_app,
    name="logs",
    cls=ResultTyperGroup,
    context_settings={"help_option_names": ["--help"]},
)
app.add_typer(
    code_app,
    name="code",
    cls=ResultTyperGroup,
    context_settings={"help_option_names": ["--help"]},
)
app.add_typer(
    files_app,
    name="files",
    cls=ResultTyperGroup,
    context_settings={"help_option_names": ["--help"]},
)
app.add_typer(
    git_app,
    name="git",
    cls=ResultTyperGroup,
    context_settings={"help_option_names": ["--help"]},
)
app.add_typer(
    project_app,
    name="project",
    cls=ResultTyperGroup,
    context_settings={"help_option_names": ["--help"]},
)
app.add_typer(
    env_app,
    name="env",
    cls=ResultTyperGroup,
    context_settings={"help_option_names": ["--help"]},
)
app.add_typer(
    snapshot_app,
    name="snapshot",
    cls=ResultTyperGroup,
    context_settings={"help_option_names": ["--help"]},
)
app.add_typer(
    csv_app,
    name="csv",
    cls=ResultTyperGroup,
    context_settings={"help_option_names": ["--help"]},
)
app.add_typer(
    debug_app,
    name="debug",
    cls=ResultTyperGroup,
    context_settings={"help_option_names": ["--help"]},
)
app.add_typer(
    system_app,
    name="system",
    cls=ResultTyperGroup,
    context_settings={"help_option_names": ["--help"]},
)
app.add_typer(
    cleanup_app,
    name="cleanup",
    cls=ResultTyperGroup,
    context_settings={"help_option_names": ["--help"]},
)
app.add_typer(
    secrets_app,
    name="secrets",
    cls=ResultTyperGroup,
    context_settings={"help_option_names": ["--help"]},
)
app.add_typer(
    dependencies_app,
    name="deps",
    cls=ResultTyperGroup,
    context_settings={"help_option_names": ["--help"]},
)
app.add_typer(
    api_app,
    name="api",
    cls=ResultTyperGroup,
    context_settings={"help_option_names": ["--help"]},
)
app.add_typer(
    scaffold_app,
    name="scaffold",
    cls=ResultTyperGroup,
    context_settings={"help_option_names": ["--help"]},
)
app.add_typer(
    workflow_app,
    name="workflow",
    cls=ResultTyperGroup,
    context_settings={"help_option_names": ["--help"]},
)


@app.command(
    "interactive",
    help="Launch interactive mode.",
    context_settings={"help_option_names": ["--help"]},
)
def interactive_command() -> None:
    """Launch the safe interactive menu."""
    raise typer.Exit(code=int(run_interactive()))


__all__ = [
    "app",
    "compose",
    "dispatch",
    "execute_command",
    "explicit_output",
    "main",
    "should_use_color",
]
