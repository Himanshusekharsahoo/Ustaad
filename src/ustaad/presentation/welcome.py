"""Branded, capability-aware welcome screen."""

from __future__ import annotations

import os
import sys
from typing import TextIO

from rich.console import Console
from rich.text import Text

FULL_LOGO = (
    "██╗   ██╗███████╗████████╗ █████╗  █████╗ ██████╗",
    "██║   ██║██╔════╝╚══██╔══╝██╔══██╗██╔══██╗██╔══██╗",
    "██║   ██║███████╗   ██║   ███████║███████║██║  ██║",
    "██║   ██║╚════██║   ██║   ██╔══██║██╔══██║██║  ██║",
    "╚██████╔╝███████║   ██║   ██║  ██║██║  ██║██████╔╝",
    " ╚═════╝ ╚══════╝   ╚═╝   ╚═╝  ╚═╝╚═╝  ╚═╝╚═════╝",
)
ASCII_LOGO = ("USTAAD",)
SEPARATOR = "─" * 56
ASCII_SEPARATOR = "-" * 56


def _unicode_supported(stream: TextIO) -> bool:
    encoding = getattr(stream, "encoding", None) or getattr(
        sys.stdout, "encoding", None
    )
    if not encoding:
        return True
    try:
        "".join(FULL_LOGO).encode(encoding)
    except (LookupError, UnicodeEncodeError):
        return False
    return True


def _plain_lines(version: str, width: int, unicode_ok: bool) -> list[str]:
    full = unicode_ok and width >= 60
    logo = FULL_LOGO if full else ASCII_LOGO
    separator = SEPARATOR if unicode_ok else ASCII_SEPARATOR
    lines = [*logo, "", "Your Everyday Developer Companion.", f"v{version}", ""]
    if width >= 42:
        lines.extend(
            [
                separator,
                "",
                "QUICK START",
                "",
                "  ustaad interactive  Launch interactive mode",
                "  ustaad --help       Explore available commands",
                "  ustaad --version    Show installed version",
                "",
                separator,
            ]
        )
    else:
        lines.extend(
            [
                "QUICK START",
                "  ustaad interactive",
                "    Launch interactive mode",
                "  ustaad --help",
                "    Explore available commands",
                "  ustaad --version",
                "    Show installed version",
            ]
        )
    lines.extend(
        [
            "",
            "Offline-first · Cross-platform"
            if unicode_ok and width >= 42
            else "Offline-first | Cross-platform",
            "",
            "Built for developers. Designed for everyday use.",
        ]
    )
    return lines


def render_welcome(
    version: str,
    *,
    stream: TextIO | None = None,
    width: int | None = None,
) -> None:
    """Render the welcome screen without I/O beyond the supplied terminal."""
    target = stream if stream is not None else sys.stdout
    terminal = Console(file=target, highlight=False, soft_wrap=True)
    terminal_width = width or terminal.width
    unicode_ok = _unicode_supported(target)
    lines = _plain_lines(version, terminal_width, unicode_ok)
    use_color = os.environ.get("NO_COLOR") is None and bool(
        getattr(target, "isatty", lambda: False)()
    )
    if not use_color:
        target.write("\n".join(lines))
        return
    console = Console(file=target, no_color=False, highlight=False, soft_wrap=True)
    for line in lines:
        if line in FULL_LOGO or line == "QUICK START":
            console.print(Text(line, style="bold #22D3EE"))
        elif line in {SEPARATOR, ASCII_SEPARATOR} or line.startswith("v"):
            console.print(
                Text(line, style="dim" if line.startswith("v") else "#64748B")
            )
        elif line.startswith("  ustaad "):
            command, separator, description = line.partition("       ")
            if separator:
                console.print(
                    Text(command, style="#22D3EE") + Text(separator + description)
                )
            else:
                console.print(Text(line, style="#22D3EE"))
        elif line.startswith("Offline-first"):
            console.print(Text(line, style="#22D3EE"))
        elif line == "Built for developers. Designed for everyday use.":
            console.print(Text(line, style="dim"))
        else:
            console.print(line)
