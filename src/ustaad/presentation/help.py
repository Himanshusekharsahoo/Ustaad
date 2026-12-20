"""Compact custom CLI and interactive help rendering."""

from __future__ import annotations

import os
import sys
from collections.abc import Iterable
from typing import TextIO

from rich.console import Console
from rich.text import Text

from ustaad import __version__
from ustaad.commands import discover_toolkits, registered_descriptors
from ustaad.core.registry import Registry


def _color_enabled(stream: TextIO) -> bool:
    return os.environ.get("NO_COLOR") is None and bool(
        getattr(stream, "isatty", lambda: False)()
    )


def _unicode_supported(stream: TextIO) -> bool:
    encoding = getattr(stream, "encoding", None) or "utf-8"
    try:
        "─·".encode(encoding)
    except (LookupError, UnicodeEncodeError):
        return False
    return True


def render_root_help(
    *,
    stream: TextIO | None = None,
    width: int | None = None,
    commands: Iterable[tuple[str, str]] = (),
) -> None:
    """Render root help from the currently implemented CLI surface."""
    target = stream if stream is not None else sys.stdout
    console = Console(file=target, highlight=False, soft_wrap=True)
    terminal_width = width or console.width
    color = _color_enabled(target)
    unicode_ok = _unicode_supported(target)
    separator = ("─" if unicode_ok else "-") * min(56, max(20, terminal_width))
    command_lines = [f"  {name:<16}{description}" for name, description in commands]
    if not command_lines:
        command_lines = ["  No utility commands available in this development version."]
    lines = [
        f"USTAAD  v{__version__}",
        "Your Everyday Developer Companion.",
        "",
        separator,
        "",
        "USAGE",
        "  ustaad [OPTIONS] COMMAND [ARGS]...",
        "",
        "GLOBAL OPTIONS",
        "  -V, --version    Show installed Ustaad version",
        "  --help           Display help information",
        "",
        "AVAILABLE COMMANDS",
        *command_lines,
        "",
        separator,
        "",
        "Offline-first · Cross-platform"
        if unicode_ok
        else "Offline-first | Cross-platform",
    ]
    if not color:
        target.write("\n".join(lines))
        return
    for line in lines:
        if line in {
            "USTAAD  v" + __version__,
            "USAGE",
            "GLOBAL OPTIONS",
            "AVAILABLE COMMANDS",
        }:
            console.print(Text(line, style="bold #22D3EE"))
        elif line.startswith("  -V") or line.startswith("  --help"):
            option, _, description = line.partition("    ")
            console.print(Text(option, style="#22D3EE") + Text("    " + description))
        elif line in {
            "Offline-first · Cross-platform",
            "Offline-first | Cross-platform",
        }:
            console.print(Text(line, style="#22D3EE"))
        elif line == separator:
            console.print(Text(line, style="#64748B"))
        elif line.startswith("USTAAD"):
            console.print(Text(line, style="bold #22D3EE"))
        else:
            console.print(line)


def interactive_help_renderable(
    *,
    color: bool = False,
    width: int = 80,
    registry: Registry | None = None,
) -> Text:
    """Build the beginner-oriented guide used inside interactive mode."""
    active_registry = (
        registry if registry is not None else Registry(registered_descriptors())
    )
    toolkits = discover_toolkits(active_registry)
    separator = "-" * min(56, max(20, width))

    toolkit_lines: list[str] = []
    cli_command_lines: list[str] = []
    if toolkits:
        for toolkit in toolkits:
            toolkit_lines.append(f"  {toolkit.title:<18}{toolkit.description}")
            for cmd in toolkit.commands:
                toolkit_lines.append(f"    - {cmd.label}")
                cli_name = f"ustaad {cmd.id.replace('.', ' ')}"
                cli_command_lines.append(f"  {cli_name:<24}{cmd.description}")
    else:
        toolkit_lines = [
            "  No utility toolkits are available in this",
            "  development version.",
        ]
    cli_command_lines.extend(
        [
            "  ustaad interactive      Launch interactive mode",
            "  ustaad --help           Explore available commands",
            "  ustaad --version        Show installed version",
        ]
    )

    lines = [
        "USTAAD / HELP",
        "Learn how to use Ustaad.",
        "",
        separator,
        "",
        "GETTING STARTED",
        "",
        "Ustaad supports two ways of working:",
        "",
        "  Interactive Mode",
        "  Navigate available tools using your keyboard.",
        "",
        "  Direct CLI",
        "  Execute supported commands directly from your terminal.",
        "",
        "KEYBOARD CONTROLS",
        "",
        "  Up / Down    Navigate between options",
        "  Enter        Select or open an option",
        "  Space        Toggle checkboxes or radio options",
        "  Home / End   Jump to the first or last option",
        "  Esc          Return to the previous menu",
        "  Q            Quit interactive mode",
        "  Ctrl+C       Interrupt the current session",
        "",
        "AVAILABLE TOOLKITS",
        "",
        *toolkit_lines,
        "",
        "DIRECT CLI COMMANDS",
        "",
        *cli_command_lines,
        "",
        separator,
        "",
        "> Back to Main Menu",
        "",
        "Enter Select | Esc Back | Q Quit",
    ]
    output = Text()
    headings = {
        "USTAAD / HELP",
        "GETTING STARTED",
        "KEYBOARD CONTROLS",
        "AVAILABLE TOOLKITS",
        "DIRECT CLI COMMANDS",
        "> Back to Main Menu",
    }
    for index, line in enumerate(lines):
        if index:
            output.append("\n")
        if color and line in headings:
            output.append(line, style="bold #22D3EE")
        elif color and line.startswith(
            ("  Up /", "  Enter", "  Space", "  Home", "  Esc", "  Q ", "  Ctrl+C")
        ):
            output.append(line, style="#22D3EE")
        elif color and line.startswith("  ustaad "):
            parts = line.split("  ", 2)
            if len(parts) == 3:
                cmd_part = "  " + parts[1]
                rest = line[len(cmd_part) :]
                output.append(cmd_part, style="#22D3EE")
                output.append(rest)
            else:
                output.append(line)
        elif color and line == separator:
            output.append(line, style="#64748B")
        else:
            output.append(line)
    return output
