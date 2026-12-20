"""Interactive guided workflow and navigation tests for Code Toolkit."""

from __future__ import annotations

import hashlib
import io
import json
import subprocess
from pathlib import Path

from tests._cli_helpers import python_executable

from ustaad.exit_codes import ExitCode
from ustaad.presentation.interactive import run_interactive


class _TTY(io.StringIO):
    def isatty(self) -> bool:
        return True


class _FrameTTY(io.StringIO):
    def __init__(self) -> None:
        super().__init__()
        self.frames: list[str] = []

    def isatty(self) -> bool:
        return True

    def write(self, s: str) -> int:
        if s.strip():
            self.frames.append(s)
        return super().write(s)


def _run(
    tmp_path: Path,
    keys: tuple[str, ...],
    lines: tuple[str, ...],
    *,
    terminal_size: tuple[int, int] | None = (90, 28),
) -> tuple[ExitCode, list[str]]:
    k_iter = iter(keys)
    l_iter = iter(lines)
    out = _FrameTTY()
    code = run_interactive(
        input_stream=_TTY(),
        output_stream=out,
        key_reader=lambda: next(k_iter),
        line_reader=lambda _: next(l_iter),
        cwd=tmp_path,
        terminal_size=terminal_size,
    )
    return code, out.frames


def _snapshot(root: Path) -> dict[str, str]:
    return {
        p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def test_interactive_code_toolkit_all_five_workflows_and_navigation(
    tmp_path: Path,
) -> None:
    proj = tmp_path / "very_long_code_project_directory_for_wrapping_check"
    proj.mkdir()
    sub = proj / "pkg"
    sub.mkdir()
    (sub / "alpha.py").write_text(
        "# TODO: first task\n# FIXME: second task\ndef a():\n    return 1\n",
        encoding="utf-8",
    )
    (sub / "beta.js").write_text(
        "// TODO: js task\nconsole.log('hi');\n", encoding="utf-8"
    )
    (sub / "extra.py").write_text("x = 1\n" * 15, encoding="utf-8")

    before = _snapshot(proj)

    # 1. Code Statistics (index 0) + repeat + Back to Code Toolkit + Main Menu
    c_stats, f_stats = _run(
        tmp_path,
        (
            "down",
            "down",
            "down",
            "down",
            "enter",  # Code Toolkit (index 4)
            "enter",  # Code Statistics (index 0)
            "down",
            "down",
            "down",
            "down",
            "enter",  # Scan filter Continue (index 4)
            "page_down",  # Scroll long output cleanly
            "down",
            "enter",  # Back to Code Toolkit
            "end",
            "enter",  # Back to Main Menu
            "q",
        ),
        (proj.name,),
        terminal_size=(70, 16),
    )
    assert c_stats == ExitCode.SUCCESS
    stats_res_frames = [f for f in f_stats if "USTAAD / CODE STATS" in f]
    assert stats_res_frames
    assert any("PgUp/PgDn Scroll" in f for f in stats_res_frames)
    assert any("Back to Code Toolkit" in f for f in stats_res_frames)
    assert any("USTAAD / CODE TOOLKIT" in f for f in f_stats)
    assert any("SELECT A TOOLKIT" in f for f in f_stats)

    # 2. Language Distribution (index 1) + Repeat + Esc to toolkit
    c_lang, f_lang = _run(
        tmp_path,
        (
            "down",
            "down",
            "down",
            "down",
            "enter",  # Code Toolkit
            "down",
            "enter",  # Language Distribution (index 1)
            "down",
            "enter",  # Metric: File count (index 1)
            "down",
            "down",
            "down",
            "down",
            "enter",  # Filter Continue (index 4)
            "enter",  # Repeat: Inspect languages again
            "q",
        ),
        (proj.name, "\x1b"),
    )
    assert c_lang == ExitCode.SUCCESS
    assert any("USTAAD / CODE LANGUAGES" in f for f in f_lang)

    # 3. Largest Files (index 2) with validator check + optional filters enabled
    c_big, f_big = _run(
        tmp_path,
        (
            "down",
            "down",
            "down",
            "down",
            "enter",  # Code Toolkit
            "down",
            "down",
            "enter",  # Largest Files (index 2)
            "enter",  # Rank by Physical lines (index 0)
            "down",
            "down",
            "down",
            "space",  # Toggle filter by language/glob (index 3)
            "down",
            "enter",  # Continue (index 4)
            "page_down",
            "q",
        ),
        # Trigger top=999 validation rejection, then valid values and filters.
        (proj.name, "999", "2", "0", "python", "", ""),
    )
    assert c_big == ExitCode.SUCCESS
    assert any("Top count must be between 0 and 100" in f for f in f_big)
    assert any("extra.py" in f for f in f_big)
    assert any("beta.js" not in f for f in f_big if "LARGEST FILES" in f)

    # 4. Directory Tree (index 3) — rejects file first, then toggles options
    c_tree, f_tree = _run(
        tmp_path,
        (
            "down",
            "down",
            "down",
            "down",
            "enter",  # Code Toolkit
            "down",
            "down",
            "down",
            "enter",  # Directory Tree (index 3)
            "down",
            "down",
            "space",  # Show physical lines (index 2)
            "down",
            "space",  # Use ASCII branches (index 3)
            "down",
            "space",  # Recognized code only (index 4)
            "end",
            "up",
            "enter",  # Continue (index 8)
            "esc",  # Result Esc -> back to Code Toolkit
            "q",
        ),
        (str(sub / "alpha.py"), "missing_dir", proj.name, "3"),
    )
    assert c_tree == ExitCode.SUCCESS
    assert any("Please enter an existing directory path." in f for f in f_tree)
    assert any("USTAAD / CODE TREE" in f for f in f_tree)

    # 5. Find TODOs (index 4) with CLI equivalence check & Ctrl+C interruption
    c_todo, f_todo = _run(
        tmp_path,
        (
            "down",
            "down",
            "down",
            "down",
            "enter",  # Code Toolkit
            "down",
            "down",
            "down",
            "down",
            "enter",  # Find TODOs (index 4)
            "down",
            "down",
            "down",
            "down",
            "enter",  # Continue (index 4)
            "page_down",
            "q",
        ),
        (proj.name, "TODO", "50"),
    )
    assert c_todo == ExitCode.SUCCESS
    assert any("USTAAD / CODE TODOS" in f for f in f_todo)
    assert any("pkg/alpha.py:1 [TODO]" in f for f in f_todo)

    # Verify CLI JSON matches interactive summary count
    cli_todo = subprocess.run(
        [
            python_executable(),
            "-m",
            "ustaad",
            "code",
            "todos",
            proj.name,
            "--tag",
            "TODO",
            "--limit",
            "50",
            "--format",
            "json",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=30,
    )
    assert cli_todo.returncode == int(ExitCode.SUCCESS)
    cli_matched = json.loads(cli_todo.stdout)["data"]["matched"]
    assert any(f"Matched TODOs                 {cli_matched}" in f for f in f_todo)

    # Interruption exits 130
    c_int, _ = _run(
        tmp_path,
        ("down", "down", "down", "down", "enter", "interrupt"),
        (),
    )
    assert c_int == ExitCode.USER_INTERRUPTED

    assert _snapshot(proj) == before


def test_interactive_code_workflows_validation_back_and_cancellation(
    tmp_path: Path,
) -> None:
    proj = tmp_path / "nav_proj"
    proj.mkdir()
    (proj / "a.py").write_text("# TODO: hello\nx = 1\n", encoding="utf-8")

    # Code Tree negative depth validation + option toggles + Back -> Q
    code_tree_back, frames = _run(
        tmp_path,
        (
            "down",
            "down",
            "down",
            "down",
            "enter",  # Code Toolkit
            "down",
            "down",
            "down",
            "enter",  # Code Tree
            "space",  # Dirs only (0)
            "down",
            "space",  # Show size (1)
            "down",
            "down",
            "down",
            "down",
            "space",  # Toggle default excludes (5)
            "down",
            "space",  # Toggle gitignore (6)
            "down",
            "space",  # Toggle hidden (7)
            "down",
            "down",
            "enter",  # Back (9) -> returns to TARGET DIRECTORY & DEPTH prompt
            "q",
        ),
        (proj.name, "-1", "2", "\x1b"),
    )
    assert code_tree_back == ExitCode.SUCCESS
    assert any("Max depth must be between 0 and 32" in f for f in frames)

    # Test Todos tag validator + interrupt during filters
    code_todo_err, tframes = _run(
        tmp_path,
        (
            "down",
            "down",
            "down",
            "down",
            "enter",  # Code Toolkit
            "down",
            "down",
            "down",
            "down",
            "enter",  # Find TODOs
            "down",
            "down",
            "down",
            "space",  # toggle filter by language/glob (3)
            "down",
            "enter",  # Continue (4)
            "q",
        ),
        (
            proj.name,
            "bad!tag",
            "TODO",
            "-5",
            "10",
            "invalid_lang",
            "python",
            "*.py",
            "",
        ),
    )
    assert code_todo_err == ExitCode.SUCCESS
    assert any("Invalid TODO tag" in f for f in tframes)
    assert any("Unsupported language filter" in f for f in tframes)
    assert any("Limit must be between 0 and 1000" in f for f in tframes)


def test_interactive_code_largest_preserves_skipped_path_and_warning(
    tmp_path: Path,
) -> None:
    proj = tmp_path / "diag_int"
    src = proj / "src"
    src.mkdir(parents=True)
    (proj / ".gitignore").write_text("*.gen.py\n", encoding="utf-8")
    (src / "skip.gen.py").write_text("ignored = True\n", encoding="utf-8")
    for idx in range(4):
        (src / f"f{idx}.py").write_text("x = 1\n" * (idx + 2), encoding="utf-8")

    code_res, frames = _run(
        tmp_path,
        (
            "down",
            "down",
            "down",
            "down",
            "enter",  # Code Toolkit (index 4)
            "down",
            "down",
            "enter",  # Largest Files (index 2)
            "enter",  # Rank by Physical lines (index 0)
            "down",
            "down",
            "down",
            "down",
            "enter",  # Continue (index 4)
            "page_down",
            "q",
        ),
        (proj.name, "2", "0"),
    )
    assert code_res == ExitCode.SUCCESS
    joined = "\n".join(frames)
    assert "src/skip.gen.py: gitignore" in joined
    assert "Displayed top 2 of 4 qualifying files." in joined
    assert "WARNINGS\n  [redacted]" not in joined
