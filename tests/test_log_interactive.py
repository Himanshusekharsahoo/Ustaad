"""Focused interactive workflow, export safety, and navigation tests for Log Toolkit."""

from __future__ import annotations

import hashlib
import io
from pathlib import Path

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


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _run(
    tmp_path: Path,
    keys: tuple[str, ...],
    lines: tuple[str, ...],
    *,
    terminal_size: tuple[int, int] | None = None,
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


def test_log_toolkit_discovery_menu_order_analyze_and_stats_navigation(
    tmp_path: Path,
) -> None:
    log = tmp_path / "app [prod].log"
    lines_data = [
        "2026-12-15T10:00:00Z INFO Boot ok",
        "2026-12-15T10:05:00Z WARN High memory",
        "2026-12-15T10:15:00Z ERROR DB timeout",
        "2026-12-15T11:01:00Z ERROR DB timeout",
        "2026-12-15T12:02:00Z FATAL Crash [core]\x1b[31m\u202e [red]msg[/red]",
    ]
    for h in range(13, 23):
        lines_data.append(f"2026-12-15T{h:02d}:00:00Z INFO Heartbeat {h}")
    log.write_text("\n".join(lines_data) + "\n", encoding="utf-8")
    before_sha = _sha256(log)

    # 1. Log Toolkit menu order & Analyze Logs workflow + repeat & Back to toolkit
    c_ana, f_ana = _run(
        tmp_path,
        (
            "down",
            "down",
            "down",
            "enter",  # Log Toolkit (index 3)
            "enter",  # Analyze Logs (index 0)
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "enter",  # Format Continue (auto, index 7)
            "page_down",  # Scroll to TOP ERRORS section cleanly
            "enter",  # Repeat: Analyze another file (Esc -> Log Toolkit)
            "q",
        ),
        (log.name, "5", "\x1b"),
        terminal_size=(90, 35),
    )
    assert c_ana == ExitCode.SUCCESS
    assert _sha256(log) == before_sha
    toolkit_frames = [
        f
        for f in f_ana
        if "LOG TOOLKIT" in f and "Analyze Logs" in f and "Search Logs" in f
    ]
    assert toolkit_frames
    tf = toolkit_frames[0]
    assert (
        tf.index("Analyze Logs")
        < tf.index("Extract Errors")
        < tf.index("Filter Logs")
        < tf.index("Log Statistics")
        < tf.index("Search Logs")
        < tf.index("Back to Main Menu")
    )
    # Injection safety + literal brackets verified on analyze output
    assert any(
        "TOP ERRORS" in f
        and "DB timeout" in f
        and "\\u001b" in f
        and "\\u202e" in f
        and "[red]msg[/red]" in f
        and "\x1b[31m" not in f
        for f in f_ana
    )

    # 2. Back to Log Toolkit routing + constrained height Stats scrolling (80x14)
    c_stat, f_stat = _run(
        tmp_path,
        (
            "down",
            "down",
            "down",
            "enter",  # Log Toolkit
            "down",
            "down",
            "down",
            "enter",  # Log Statistics (index 3)
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "enter",  # Format Continue (auto, index 7)
            "down",
            "space",  # Group by hour (index 1)
            "down",
            "down",
            "enter",  # Continue (index 3)
            "page_down",
            "page_down",
            "page_down",
            "page_down",
            "page_down",
            "page_down",
            "page_down",
            "page_up",
            "down",
            "enter",  # Back to Log Toolkit (index 1)
            "q",
        ),
        (log.name,),
        terminal_size=(80, 14),
    )
    assert c_stat == ExitCode.SUCCESS
    assert _sha256(log) == before_sha
    stat_res_idx = [
        i
        for i, f in enumerate(f_stat)
        if "Exit code: 0" in f
        and "PgUp/PgDn Scroll" in f
        and "> Back to Log Toolkit" in f
    ]
    assert stat_res_idx
    assert "LOG TOOLKIT" in f_stat[stat_res_idx[-1] + 1]
    assert any("TIME BUCKETS" in f and "2026-12-15" in f for f in f_stat)

    # 3. Actual Back to Main Menu routing (index 2) from Log Statistics result
    c_root, f_root = _run(
        tmp_path,
        (
            "down",
            "down",
            "down",
            "enter",  # Log Toolkit
            "down",
            "down",
            "down",
            "enter",  # Log Statistics
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "enter",  # Format Continue
            "down",
            "down",
            "down",
            "enter",  # No grouping Continue
            "down",
            "down",
            "enter",  # Back to Main Menu (index 2)
            "q",
        ),
        (log.name,),
    )
    assert c_root == ExitCode.SUCCESS
    root_idx = [
        i
        for i, f in enumerate(f_root)
        if "Log statistics complete." in f and "> Back to Main Menu" in f
    ]
    assert root_idx
    assert "SELECT A TOOLKIT" in f_root[root_idx[-1] + 1]


def test_errors_preview_export_dry_run_cancel_and_collision(tmp_path: Path) -> None:
    deep = tmp_path / "nested [2026] ✨" / "very_long_folder_segment_for_wrapping"
    deep.mkdir(parents=True)
    log = deep / "application_events_very_long_name [v1].log"
    log.write_text(
        "2026-12-15T10:00:00Z INFO Start\n"
        "2026-12-15T10:01:00Z WARN Low disk\n"
        "2026-12-15T10:02:00Z ERROR Failed login\n"
        "2026-12-15T10:03:00Z ERROR Failed login\n"
        "2026-12-15T10:04:00Z FATAL System halt\n",
        encoding="utf-8",
    )
    before_sha = _sha256(log)

    # 1. Read-only preview with include_warnings + unique=True
    c_prev, f_prev = _run(
        tmp_path,
        (
            "down",
            "down",
            "down",
            "enter",  # Log Toolkit
            "down",
            "enter",  # Extract Errors
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "enter",  # Format Continue
            "space",  # Include warnings
            "down",
            "space",  # Unique errors only
            "down",
            "enter",  # Continue
            "enter",  # Preview results (read-only)
            "page_down",
            "down",
            "enter",  # Back to Log Toolkit
            "q",
        ),
        (str(log), "10"),
    )
    assert c_prev == ExitCode.SUCCESS
    assert _sha256(log) == before_sha
    assert any("Low disk" in f and "Failed login" in f for f in f_prev)

    # 2. Dry-run export at 40x12 writes NO file, wraps paths, keeps controls sticky
    dry_out = deep / "dry_errors_very_long_destination_name [2026].log"
    c_dry, f_dry = _run(
        tmp_path,
        (
            "down",
            "down",
            "down",
            "enter",  # Log Toolkit
            "down",
            "enter",  # Extract Errors
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "enter",  # Format Continue
            "down",
            "down",
            "enter",  # Options Continue
            "down",
            "enter",  # Export entries to file
            "space",  # Dry run
            "down",
            "enter",  # Dry run Continue
            "page_down",
            "page_down",
            "page_down",
            "page_down",
            "page_down",
            "page_down",
            "page_down",
            "page_down",
            "page_down",
            "page_down",
            "page_down",
            "page_up",
            "enter",  # Execute export (dry-run)
            "down",
            "enter",  # Back to Log Toolkit
            "q",
        ),
        (str(log), "50", str(dry_out)),
        terminal_size=(40, 12),
    )
    assert c_dry == ExitCode.SUCCESS
    assert not dry_out.exists()
    assert _sha256(log) == before_sha
    assert any(
        "REVIEW OPERATION" in f
        and "Execute export" in f
        and "Cancel" in f
        and "PgUp/Dn Scroll" in f
        for f in f_dry
    )
    collapsed_dry = "".join(line for f in f_dry for line in f.splitlines())
    spaced_dry = " ".join(line.strip() for f in f_dry for line in f.splitlines())
    assert "Raw exported logs may contain sensitive information." in spaced_dry
    assert "dry_errors_very_long_destination_name [2026].log" in collapsed_dry
    assert any("[DRY RUN]" in f and "Exit code: 0" in f for f in f_dry)

    # 3. Export cancellation creates NO output
    cancel_out = deep / "cancelled_errors.log"
    c_can, f_can = _run(
        tmp_path,
        (
            "down",
            "down",
            "down",
            "enter",  # Log Toolkit
            "down",
            "enter",  # Extract Errors
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "enter",  # Format Continue
            "down",
            "down",
            "enter",  # Options Continue
            "down",
            "enter",  # Export
            "down",
            "enter",  # Export Continue (dry_run=False)
            "page_down",
            "down",
            "down",
            "enter",  # Cancel (index 2)
            "q",
        ),
        (str(log), "50", str(cancel_out)),
    )
    assert c_can == ExitCode.SUCCESS
    assert not cancel_out.exists()
    assert any(
        "Raw exported logs may contain sensitive information." in f for f in f_can
    )

    # 4. Real export writes matched lines, then race collision refuses (exit 4)
    real_out = deep / "exported [errors].log"
    c_exp, _ = _run(
        tmp_path,
        (
            "down",
            "down",
            "down",
            "enter",  # Log Toolkit
            "down",
            "enter",  # Extract Errors
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "enter",  # Format Continue
            "down",
            "down",
            "enter",  # Options Continue
            "down",
            "enter",  # Export
            "down",
            "enter",  # Export Continue
            "enter",  # Execute export
            "down",
            "enter",  # Back to Log Toolkit
            "q",
        ),
        (str(log), "50", str(real_out)),
    )
    assert c_exp == ExitCode.SUCCESS
    assert real_out.exists()
    content = real_out.read_text(encoding="utf-8")
    assert "Failed login" in content and "System halt" in content
    assert "Low disk" not in content
    assert _sha256(log) == before_sha

    # Simulate race collision where file appears right after output validation passes
    race_out = tmp_path / "race_collision.log"

    def _race_lines(_label: str) -> str:
        val = next(race_iter)
        if val == str(race_out):
            # Create file AFTER preflight passes cleanly, right before Execute
            return str(race_out)
        return val

    race_iter = iter((str(log), "50", str(race_out)))
    race_seq = iter(
        (
            "down",
            "down",
            "down",
            "enter",  # Log Toolkit
            "down",
            "enter",  # Extract Errors
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "enter",  # Format Continue
            "down",
            "down",
            "enter",  # Options Continue
            "down",
            "enter",  # Export
            "down",
            "enter",  # Export Continue
        )
    )

    tail_iter = iter(("enter", "down", "enter", "q"))

    def _race_reader() -> str:
        try:
            return next(race_seq)
        except StopIteration:
            if not race_out.exists():
                race_out.write_text("KEEP-EXISTING\n", encoding="utf-8")
            return next(tail_iter)

    race_tty = _FrameTTY()
    c_race = run_interactive(
        input_stream=_TTY(),
        output_stream=race_tty,
        key_reader=_race_reader,
        line_reader=_race_lines,
        cwd=tmp_path,
    )
    assert c_race == ExitCode.SUCCESS
    assert race_out.read_text(encoding="utf-8") == "KEEP-EXISTING\n"
    assert any("Status: refused" in f and "Exit code: 4" in f for f in race_tty.frames)


def test_filter_and_search_workflows_predicates_timestamps_and_literals(
    tmp_path: Path,
) -> None:
    log = tmp_path / "filter_search.log"
    log.write_text(
        "2026-12-15T09:00:00Z TRACE Init\n"
        '2026-12-15T10:00:00Z INFO Request [id=42] "path\\sub" .*+? ✨\n'
        "2026-12-15T11:00:00Z ERROR Request timeout\n"
        "2026-12-15T12:00:00Z FATAL Kernel panic\n",
        encoding="utf-8",
    )
    before_sha = _sha256(log)

    # 1. Filter: recovers from invalid timestamp & selects ERROR+FATAL -> dry-run
    dry_filter = tmp_path / "filter_dry.log"
    c_fdry, f_fdry = _run(
        tmp_path,
        (
            "down",
            "down",
            "down",
            "enter",  # Log Toolkit
            "down",
            "down",
            "enter",  # Filter Logs (index 2)
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "enter",  # Format Continue (auto)
            "down",
            "down",
            "down",
            "down",
            "space",  # ERROR (index 4)
            "down",
            "space",  # FATAL (index 5)
            "down",
            "down",
            "space",  # Ignore case (index 7)
            "down",
            "down",
            "enter",  # Continue (index 9)
            "down",
            "enter",  # Export
            "space",  # Dry run
            "down",
            "enter",  # Dry run Continue
            "enter",  # Execute export (dry-run)
            "down",
            "enter",  # Back to Log Toolkit
            "q",
        ),
        (
            str(log),
            "request",  # contains
            "not-a-timestamp",  # rejected by parse_boundary validator!
            "2026-12-15T09:30:00Z",  # valid since
            "2026-12-15T12:30:00Z",  # valid until
            "20",  # limit
            str(dry_filter),
        ),
        terminal_size=(90, 35),
    )
    assert c_fdry == ExitCode.SUCCESS
    assert not dry_filter.exists()
    assert any("Invalid timestamp boundary" in f for f in f_fdry)
    assert any(
        "Severity levels:" in f and "ERROR, FATAL" in f and "Invert matching: No" in f
        for f in f_fdry
    )

    # Filter read-only with invert=True and predicate validation error when empty
    c_finv, f_finv = _run(
        tmp_path,
        (
            "down",
            "down",
            "down",
            "enter",  # Log Toolkit
            "down",
            "down",
            "enter",  # Filter Logs
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "enter",  # Format Continue
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "space",  # Invert matching (index 8)
            "down",
            "enter",  # Continue (index 9)
            "enter",  # Preview (read-only)
            "down",
            "enter",  # Back to Log Toolkit
            "q",
        ),
        (
            str(log),
            "",  # empty contains
            "",  # empty since
            "",  # empty until -> triggers predicate error!
            "2026-12-15T11:30:00Z",  # retry valid until timestamp
            "10",
        ),
    )
    assert c_finv == ExitCode.SUCCESS
    assert any("Provide at least one severity level" in f for f in f_finv)
    assert any("Filter" in f and "Exit code: 0" in f for f in f_finv)

    # Export real filter output
    exp_filter = tmp_path / "filtered_out.log"
    c_fexp, _ = _run(
        tmp_path,
        (
            "down",
            "down",
            "down",
            "enter",  # Log Toolkit
            "down",
            "down",
            "enter",  # Filter Logs
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "enter",  # Format Continue
            "down",
            "down",
            "down",
            "down",
            "space",  # ERROR (index 4)
            "down",
            "down",
            "down",
            "down",
            "down",
            "enter",  # Continue (index 9)
            "down",
            "enter",  # Export
            "down",
            "enter",  # Export Continue
            "enter",  # Execute export
            "down",
            "enter",  # Back to Log Toolkit
            "q",
        ),
        (str(log), "", "", "", "10", str(exp_filter)),
    )
    assert c_fexp == ExitCode.SUCCESS
    assert exp_filter.exists()
    assert "ERROR Request timeout" in exp_filter.read_text(encoding="utf-8")
    assert _sha256(log) == before_sha

    # 2. Search preserves literal brackets, quotes, backslashes, regex chars, Unicode
    literal_needle = '[id=42] "path\\sub" .*+? ✨'
    events: list[tuple[str, str]] = [
        *[("char", ch) for ch in log.name],
        ("enter", ""),
        *[("char", ch) for ch in literal_needle],
        ("enter", ""),
        ("backspace", ""),
        ("char", "2"),
        ("enter", ""),
        ("backspace", ""),
        ("backspace", ""),
        ("backspace", ""),
        ("char", "1"),
        ("char", "0"),
        ("enter", ""),
    ]
    ev_iter = iter(events)
    s_keys = iter(
        (
            "down",
            "down",
            "down",
            "enter",  # Log Toolkit
            "down",
            "down",
            "down",
            "down",
            "enter",  # Search Logs (index 4)
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "enter",  # Format Continue (auto)
            "space",  # Ignore case (index 0)
            "down",
            "down",
            "down",
            "space",  # INFO (index 3)
            "down",
            "down",
            "down",
            "down",
            "down",
            "enter",  # Continue (index 8)
            "page_down",
            "down",
            "enter",  # Back to Log Toolkit
            "q",
        )
    )
    out_search = _FrameTTY()
    c_srch = run_interactive(
        input_stream=_TTY(),
        output_stream=out_search,
        key_reader=lambda: next(s_keys),
        input_event_reader=lambda: next(ev_iter),
        cwd=tmp_path,
        clock=lambda: 0.0,
    )
    assert c_srch == ExitCode.SUCCESS
    assert _sha256(log) == before_sha
    assert any(f"> {literal_needle}" in f for f in out_search.frames)
    assert any(
        "MATCHES" in f
        and "[id=42]" in f
        and "2> " in f
        and "1: " in f
        and "3: " in f
        and "Exit code: 0" in f
        for f in out_search.frames
    )


def test_interactive_export_over_100_default_limit_and_unknown_severity(
    tmp_path: Path,
) -> None:
    """Default blank limit exports >100 entries cleanly and UNKNOWN works in filter."""
    big_log = tmp_path / "many.log"
    rows = [f"2026-12-15T10:00:{i % 60:02d}Z ERROR Fail {i}" for i in range(125)]
    rows.append("2026-12-15T10:05:00Z unmapped plain message")
    big_log.write_text("\n".join(rows) + "\n", encoding="utf-8")
    before_sha = _sha256(big_log)

    # 1. Extract Errors export leaving limit blank exports ALL 125 ERROR lines
    err_out = tmp_path / "all_errors.log"
    c_err, f_err = _run(
        tmp_path,
        (
            "down",
            "down",
            "down",
            "enter",  # Log Toolkit
            "down",
            "enter",  # Extract Errors
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "enter",  # Format Continue
            "down",
            "down",
            "enter",  # Options Continue
            "down",
            "enter",  # Export
            "down",
            "enter",  # Export Continue
            "enter",  # Execute export
            "down",
            "enter",  # Back to Log Toolkit
            "q",
        ),
        (big_log.name, "", str(err_out)),
    )
    assert c_err == ExitCode.SUCCESS
    assert err_out.exists()
    assert len(err_out.read_text(encoding="utf-8").splitlines()) == 125
    collapsed_err = "".join(line.strip() for f in f_err for line in f.splitlines())
    assert "Allmatchingentries(withinoutputbudget)" in collapsed_err.replace(" ", "")
    assert "max10000" not in collapsed_err.replace(" ", "")
    assert _sha256(big_log) == before_sha

    # 2. Filter export selecting UNKNOWN (index 6) + ERROR (index 4) with blank limit
    filt_out = tmp_path / "all_filtered.log"
    c_flt, _ = _run(
        tmp_path,
        (
            "down",
            "down",
            "down",
            "enter",  # Log Toolkit
            "down",
            "down",
            "enter",  # Filter Logs
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "enter",  # Format Continue
            "down",
            "down",
            "down",
            "down",
            "space",  # ERROR (index 4)
            "down",
            "down",
            "space",  # UNKNOWN (index 6)
            "down",
            "down",
            "down",
            "enter",  # Continue (index 9)
            "down",
            "enter",  # Export
            "down",
            "enter",  # Export Continue
            "enter",  # Execute export
            "down",
            "enter",  # Back to Log Toolkit
            "q",
        ),
        (big_log.name, "", "", "", "", str(filt_out)),
    )
    assert c_flt == ExitCode.SUCCESS
    assert filt_out.exists()
    assert len(filt_out.read_text(encoding="utf-8").splitlines()) == 126
    assert _sha256(big_log) == before_sha


def test_interactive_back_escape_quit_interrupt_and_validation_recovery(
    tmp_path: Path,
) -> None:
    """Exercise interactive Back, Esc, Q, Ctrl+C, and validator error recovery."""
    log = tmp_path / "nav.log"
    log.write_text("2026-12-15T10:00:00Z ERROR Event 1\n", encoding="utf-8")

    # 1. Analyze: Format Back -> returns to input prompt -> Esc -> Q
    c_ana, _f_ana = _run(
        tmp_path,
        (
            "down",
            "down",
            "down",
            "enter",  # Log Toolkit
            "enter",  # Analyze Logs
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "enter",  # Format Back (index 8) -> returns to input prompt
            "q",
        ),
        (log.name, "\x1b"),
    )
    assert c_ana == ExitCode.SUCCESS

    # Analyze invalid top boundary ("101") then recover ("2"), then Esc on result
    c_rec, f_rec = _run(
        tmp_path,
        (
            "down",
            "down",
            "down",
            "enter",  # Log Toolkit
            "enter",  # Analyze Logs
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "enter",  # Format Continue
            "esc",  # Result Esc -> Log Toolkit
            "q",
        ),
        (log.name, "101", "2"),
    )
    assert c_rec == ExitCode.SUCCESS
    assert any("between 0 and 100" in f for f in f_rec)

    # 2. Ctrl+C interruption on Log Toolkit menu returns USER_INTERRUPTED (130)
    c_int, _ = _run(
        tmp_path,
        ("down", "down", "down", "enter", "interrupt"),
        (),
    )
    assert c_int == ExitCode.USER_INTERRUPTED

    # 3. Stats Esc from grouping & Search Esc from query + query > 4096 rejection
    c_st_back, _ = _run(
        tmp_path,
        (
            "down",
            "down",
            "down",
            "enter",  # Log Toolkit
            "down",
            "down",
            "down",
            "enter",  # Log Statistics
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "enter",  # Format Continue
            "down",
            "down",
            "down",
            "down",
            "enter",  # Grouping Back (index 4)
            "q",
        ),
        (log.name,),
    )
    assert c_st_back == ExitCode.SUCCESS

    c_sr_rec, f_sr_rec = _run(
        tmp_path,
        (
            "down",
            "down",
            "down",
            "enter",  # Log Toolkit
            "down",
            "down",
            "down",
            "down",
            "enter",  # Search Logs
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "enter",  # Search Options Back (index 9)
            "q",
        ),
        (log.name, "", "x" * 4097, "Event"),
    )
    assert c_sr_rec == ExitCode.SUCCESS
    assert any("cannot be empty" in f for f in f_sr_rec)
    assert any("maximum length" in f for f in f_sr_rec)

    # 4. Filter: reversed boundaries recovery & Back from export options
    c_flt_rev, f_flt_rev = _run(
        tmp_path,
        (
            "down",
            "down",
            "down",
            "enter",  # Log Toolkit
            "down",
            "down",
            "enter",  # Filter Logs
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "down",
            "enter",  # Format Continue
            "down",
            "down",
            "down",
            "down",
            "space",  # ERROR
            "down",
            "down",
            "down",
            "down",
            "down",
            "enter",  # Continue
            "down",
            "enter",  # Export
            "down",
            "down",
            "enter",  # Export options Back (index 2)
            "down",
            "down",
            "enter",  # Destination Back (index 2)
            "down",
            "down",
            "down",
            "down",
            "enter",  # Should reach Back/quit cleanly
            "q",
        ),
        (
            log.name,
            "",
            "2026-12-15T12:00:00Z",  # since later than until!
            "2026-12-15T10:00:00Z",  # rejected by validate_boundaries!
            "2026-12-15T13:00:00Z",  # retry valid until
            "",  # blank limit
            str(tmp_path / "unused_out.log"),
        ),
    )
    assert c_flt_rev == ExitCode.SUCCESS
    assert any("later than until" in f for f in f_flt_rev)
