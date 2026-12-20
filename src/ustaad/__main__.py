"""Module entry point for ``python -m ustaad``."""

from __future__ import annotations

from ustaad.cli import app


def main() -> None:
    """Invoke the Ustaad CLI application."""
    app(prog_name="ustaad")


if __name__ == "__main__":
    main()
