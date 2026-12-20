"""Focused tests for unified human result rendering."""

from __future__ import annotations

import io
import os
from typing import cast
from unittest.mock import patch

from rich.console import Console

from ustaad.core.contracts import Cause, CommandResult, Finding, Outcome
from ustaad.core.protection import RedactionPolicy
from ustaad.core.reporting import envelope, render_plain
from ustaad.exit_codes import ExitCode
from ustaad.presentation.results import render_result, render_result_text


def _result() -> CommandResult:
    return CommandResult(
        "demo",
        results=(Outcome(0, "input.txt", "committed", ("write",)),),
        findings=(Finding("destination", "warning", "output.txt"),),
        warnings=("Destination already exists",),
        skipped=(("other.txt", "unchanged"),),
    )


def test_success_and_summary_are_deterministic_and_reused_by_reporting() -> None:
    result = _result()
    rendered = render_result_text(result)
    assert "USTAAD / DEMO" in rendered
    assert "[SUCCESS] Completed with warnings." in rendered
    assert "Committed" in rendered
    assert "WARNINGS" in rendered
    assert "Destination already exists" in rendered
    assert "other.txt: unchanged" in rendered
    assert "Exit code: 0" in rendered
    assert rendered + "\n" == render_plain(result)


def test_warning_dry_run_and_partial_statuses() -> None:
    warning = CommandResult("scan", findings=(Finding("missing", "warning"),))
    assert "[SUCCESS] Completed with warnings." in render_result_text(warning)
    preview = CommandResult(
        "preview", preview=True, results=(Outcome(0, "x", "planned"),)
    )
    assert "DRY RUN" in render_result_text(preview)
    partial = CommandResult(
        "copy",
        results=(Outcome(0, "x", "committed"),),
        errors=(Cause(0, 0, ExitCode.INPUT_ERROR, "read"),),
        delivered=True,
    )
    output = render_result_text(partial)
    assert "PARTIAL SUCCESS" in output and "Exit code: 6" in output


def test_error_and_info_are_sanitized_and_plain() -> None:
    result = CommandResult(
        "bad\ncommand",
        errors=(Cause(0, 0, ExitCode.USAGE_ERROR, "bad\nvalue"),),
    )
    output = render_result_text(result)
    assert "[redacted]" in output
    assert "ERRORS" in output
    stream = io.StringIO()
    with patch.dict(os.environ, {"NO_COLOR": "1"}):
        render_result(result, stream=stream)
    assert "\x1b[" not in stream.getvalue()


def test_color_result_uses_semantic_styles_in_controlled_terminal() -> None:
    class Stream(io.StringIO):
        encoding = "utf-8"

        def isatty(self) -> bool:
            return True

    stream = Stream()

    def color_console(**kwargs: object) -> Console:
        return Console(
            file=cast(io.StringIO, kwargs["file"]),
            force_terminal=True,
            color_system="truecolor",
            highlight=False,
            soft_wrap=True,
        )

    with patch.dict(os.environ, {}, clear=False):
        os.environ.pop("NO_COLOR", None)
        with patch("ustaad.presentation.results.Console", side_effect=color_console):
            render_result(_result(), stream=stream)
    assert "\x1b[" in stream.getvalue()


def test_long_summary_labels_preserve_separation_and_alignment() -> None:
    result = CommandResult(
        "logs.stats",
        message="Log statistics complete.",
        summary_items=(
            ("Format", "timestamped"),
            ("Recognized Exception Count", "0"),
            ("Comparable Timestamp Group", "aware"),
            ("Average Message Length", "29.57"),
        ),
    )
    rendered = render_result_text(result)
    lines_map = {
        line.strip().split("  ")[0]: line
        for line in rendered.splitlines()
        if line.startswith("  ") and any(k in line for k, _ in result.summary_items)
    }
    assert "Average Message Length          29.57" in rendered
    assert "Comparable Timestamp Group      aware" in rendered
    assert "Recognized Exception Count          0" in rendered
    # Value column starts/ends stay consistently aligned across short & long labels
    assert len(lines_map["Recognized Exception Count"]) == len(
        lines_map["Comparable Timestamp Group"]
    )
    assert len(lines_map["Average Message Length"]) == len(
        lines_map["Comparable Timestamp Group"]
    )


def test_diagnostic_text_redaction_and_path_preservation() -> None:
    policy = RedactionPolicy(secrets=("CUSTOM_TOKEN_ABC",))
    result = CommandResult(
        "code.largest",
        skipped=(
            ("src/skip.gen.py", "gitignore"),
            (r"C:\Users\Alice\proj\secret.py", "policy"),
            ("/home/bob/.ssh/id_rsa", "policy"),
            ("config/.env.production", "hidden"),
            ("bad\nrel\x1b[31m.py", "ignored"),
        ),
        warnings=(
            "Displayed top 2 of 4 qualifying files.",
            "Skipped 1 file containing [literal] CUSTOM_TOKEN_ABC",
            "Auth failed Bearer sk_live_999 token=secret42 https://u:pw@host/p",
            "Basic metrics only: line\u202ealert\x00",
        ),
        limitations=(
            "Markup line count is non-blank non-comment content.",
            r"Path C:\Users\Alice\.ssh\id_ed25519 refused.",
        ),
    )
    rendered = render_result_text(result, policy=policy)
    env = envelope(result, policy)

    # Ordinary relative paths and benign warnings are preserved cleanly
    assert "Skipped             src/skip.gen.py: gitignore" in rendered
    assert "Displayed top 2 of 4 qualifying files." in rendered
    assert "Markup line count is non-blank non-comment content." in str(
        env["limitations"]
    )
    assert {"item": "src/skip.gen.py", "reason": "gitignore"} in cast(
        list[dict[str, str]], env["skipped"]
    )

    # Literal brackets preserved (not \u005b), while control chars escaped
    assert "[literal]" in rendered
    assert r"\u005b" not in rendered
    assert "\x1b" not in rendered
    assert "\x00" not in rendered
    assert r"bad\u000arel\u001b[31m.py" in rendered
    assert r"line\u202ealert\u0000" in rendered

    # Genuine secrets, credentials, and sensitive path segments stay redacted
    for leaked in (
        "CUSTOM_TOKEN_ABC",
        "sk_live_999",
        "secret42",
        "u:pw",
        "Alice",
        "bob",
        ".ssh",
        "id_rsa",
        "id_ed25519",
        ".env.production",
    ):
        assert leaked not in rendered
        assert leaked not in str(env)
    # Benign phrase "Basic metrics only" must not trigger credential false positive
    assert "Basic metrics only:" in rendered

    # Non-string items/warnings still degrade safely to [redacted] without str(exc)
    unsafe_obj = CommandResult(
        "demo",
        warnings=(cast(str, ValueError("LEAK_EXC")),),
        skipped=((cast(str, ValueError("LEAK_ITEM")), "error"),),
    )
    unsafe_rendered = render_result_text(unsafe_obj)
    assert "LEAK_EXC" not in unsafe_rendered
    assert "LEAK_ITEM" not in unsafe_rendered
    assert "[redacted]" in unsafe_rendered
