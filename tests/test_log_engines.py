"""Comprehensive behavioral verification tests for Batch 04 Log Toolkit engines."""

from __future__ import annotations

from datetime import UTC
from pathlib import Path
from typing import cast

import pytest

from ustaad.utilities.logs import (
    CANONICAL_SEVERITIES,
    DEFAULT_PREVIEW_LIMIT,
    MAX_RESULTS,
    MAX_SEARCH_CONTEXT,
    MAX_TOP_PATTERNS,
    LogEntry,
    LogFormat,
    LogInputError,
    LogLimitError,
    LogUsageError,
    SearchLine,
    analyze_log,
    detect_format,
    extract_errors,
    filter_log,
    normalize_levels,
    normalize_severity,
    read_entries,
    search_log,
    statistics_log,
    validate_boundaries,
)


def test_input_reading_encodings_bom_line_endings_and_detection_bounds(
    tmp_path: Path,
) -> None:
    empty = tmp_path / "empty.log"
    empty.write_bytes(b"")
    entries, fmt, pairs, meta = read_entries(empty)
    assert entries == []
    assert pairs == []
    assert fmt == LogFormat.PLAIN
    assert meta["file_size"] == 0
    assert meta["physical_lines"] == 0
    assert meta["has_bom"] is False

    # UTF-8 BOM + mixed LF/CRLF endings + no final newline + multibyte Unicode
    mixed = tmp_path / "bom_mixed.log"
    raw_text = "2026-12-15T10:00:00Z INFO αβγ 🚀\r\n2026-12-15T10:01:00Z WARN café"
    mixed.write_bytes(b"\xef\xbb\xbf" + raw_text.encode("utf-8"))
    entries, fmt, pairs, meta = read_entries(mixed)
    assert fmt == LogFormat.TIMESTAMPED
    assert meta["has_bom"] is True
    assert meta["encoding"] == "utf-8-bom"
    assert meta["physical_lines"] == 2
    assert len(entries) == 2
    assert entries[0].raw.endswith("\r\n")
    assert not entries[1].raw.endswith(("\n", "\r"))
    assert entries[0].message == "αβγ 🚀"

    # Invalid UTF-8 rejected with LogInputError
    bad_utf8 = tmp_path / "invalid.log"
    bad_utf8.write_bytes(b"INFO ok\n\xff\xfe\xfd\n")
    with pytest.raises(LogInputError, match="UTF-8"):
        read_entries(bad_utf8)

    # Binary NUL byte rejected with LogInputError
    binary = tmp_path / "binary.log"
    binary.write_bytes(b"INFO head\x00tail\n")
    with pytest.raises(LogInputError, match="Binary"):
        read_entries(binary)

    # More than 200 lines: verify all lines preserved cleanly with auto detection
    large = tmp_path / "large.log"
    large.write_text(
        "\n".join(f"2026-12-15T10:00:{i % 60:02d}Z INFO Line {i}" for i in range(250))
        + "\n",
        encoding="utf-8",
    )
    entries_large, fmt_large, pairs_large, meta_large = read_entries(large)
    assert fmt_large == LogFormat.TIMESTAMPED
    assert len(entries_large) == 250
    assert len(pairs_large) == 250
    assert meta_large["physical_lines"] == 250


def test_all_six_formats_explicit_auto_malformed_and_mixed(tmp_path: Path) -> None:
    plain_p = tmp_path / "plain.log"
    plain_p.write_text("[WARN] low disk\njust plain line\n", encoding="utf-8")
    p_entries, p_fmt, _, _ = read_entries(plain_p, LogFormat.AUTO)
    assert p_fmt == LogFormat.PLAIN
    assert p_entries[0].level == "WARN" and p_entries[0].recognized is True
    assert p_entries[1].level == "UNKNOWN" and p_entries[1].recognized is False

    ts_p = tmp_path / "ts.log"
    ts_p.write_text(
        "2026-12-15 10:00:00,123 ERROR Boom\n"
        "2026-12-15T10:01:00Z unprefixed msg\n"
        "garbage line\n",
        encoding="utf-8",
    )
    t_entries, t_fmt, _, _ = read_entries(ts_p, LogFormat.TIMESTAMPED)
    assert t_fmt == LogFormat.TIMESTAMPED
    assert t_entries[0].level == "ERROR" and t_entries[0].timestamp is not None
    assert t_entries[1].level == "UNKNOWN" and t_entries[1].recognized is True
    assert t_entries[2].recognized is False

    py_p = tmp_path / "py.log"
    py_p.write_text(
        "2026-12-15 10:00:00,500 - api.auth - CRITICAL - Lockout\n",
        encoding="utf-8",
    )
    py_entries, py_fmt, _, _ = read_entries(py_p, LogFormat.AUTO)
    assert py_fmt == LogFormat.PYTHON
    assert py_entries[0].logger == "api.auth"
    assert py_entries[0].level == "FATAL"

    acc_p = tmp_path / "access.log"
    acc_p.write_text(
        '127.0.0.1 - alice [15/Dec/2026:10:00:00 +0000] "GET /ok HTTP/1.1" 500 512\n'
        '127.0.0.1 - - [99/Bad/2026:10:00:00] "GET /bad HTTP/1.1" 200 -\n',
        encoding="utf-8",
    )
    a_entries, a_fmt, _, a_meta = read_entries(acc_p, LogFormat.AUTO)
    assert a_fmt == LogFormat.ACCESS
    assert a_entries[0].http_status == 500
    # HTTP 500 does NOT automatically override severity level
    assert a_entries[0].level == "UNKNOWN"
    assert a_entries[1].http_status == 200
    assert a_meta["invalid_timestamps"] == 1

    sys_p = tmp_path / "syslog.log"
    sys_p.write_text(
        "Dec 15 10:00:00 host1 sshd[12]: Failed password\n",
        encoding="utf-8",
    )
    s_entries, s_fmt, _, _ = read_entries(sys_p, LogFormat.AUTO)
    assert s_fmt == LogFormat.SYSLOG
    assert s_entries[0].logger == "host1"
    assert s_entries[0].timestamp is None  # yearless timestamp left unparsed

    # Deterministic tie-breaking in detect_format
    tied = detect_format(
        [
            '127.0.0.1 - - [15/Dec/2026:10:00:00 +0000] "GET / HTTP/1.1" 200 1',
            "2026-12-15 10:00:00,000 - mod - INFO - ok",
        ]
    )
    assert tied in {LogFormat.ACCESS, LogFormat.PYTHON}
    assert (
        detect_format(
            [
                '127.0.0.1 - - [15/Dec/2026:10:00:00 +0000] "GET / HTTP/1.1" 200 1',
                "2026-12-15 10:00:00,000 - mod - INFO - ok",
            ]
        )
        == tied
    )


def test_jsonl_strict_parsing_aliases_and_safety_rejections(tmp_path: Path) -> None:
    nested = '{"a":' * 70 + "1" + "}" * 70
    jsonl = tmp_path / "app.jsonl"
    jsonl.write_text(
        "\n".join(
            [
                # Alias precedence: timestamp/time, level/severity, message/msg
                '{"timestamp":"2026-12-15T10:00:00Z","time":"1999-01-01T00:00:00Z","level":"warning","severity":"ERROR","message":"primary","msg":"fallback","logger":"main","name":"alt"}',
                # Duplicate keys rejected as malformed even with escaped key names
                '{"level":"INFO","\\u006cevel":"ERROR","message":"dup"}',
                # Nonstandard number NaN rejected
                '{"level":"INFO","message":"nan","val":NaN}',
                # JSON array rejected as non-object JSONL record
                '["not", "an", "object"]',
                # Invalid field type (int message) marked malformed
                '{"level":"INFO","message":123}',
                # Excessive nesting rejected cleanly as malformed
                nested,
                # Valid record following malformed ones still parses cleanly
                '{"@timestamp":"2026-12-15T10:05:00Z","levelname":"err","msg":"recovered","source":"worker"}',
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    entries, fmt, _, _ = read_entries(jsonl, LogFormat.JSONL)
    assert fmt == LogFormat.JSONL
    assert len(entries) == 7
    assert entries[0].level == "WARN"
    assert entries[0].message == "primary"
    assert entries[0].logger == "main"
    assert entries[0].timestamp_raw == "2026-12-15T10:00:00Z"

    # Malformed records stay isolated
    for idx in (1, 2, 3, 4, 5):
        assert entries[idx].malformed is True
        assert entries[idx].level == "UNKNOWN"

    assert entries[6].malformed is False
    assert entries[6].level == "ERROR"
    assert entries[6].message == "recovered"
    assert entries[6].logger == "worker"


def test_severity_normalization_aliases_and_message_words(tmp_path: Path) -> None:
    assert set(CANONICAL_SEVERITIES) == {
        "TRACE",
        "DEBUG",
        "INFO",
        "WARN",
        "ERROR",
        "FATAL",
        "UNKNOWN",
    }
    assert normalize_severity("warning") == "WARN"
    assert normalize_severity("err") == "ERROR"
    assert normalize_severity("critical") == "FATAL"
    assert normalize_severity("panic") == "FATAL"
    assert normalize_severity("notice") == "INFO"
    assert normalize_severity("unknown") == "UNKNOWN"
    assert normalize_levels(["warn", "WARNING", "unknown"]) == ("WARN", "UNKNOWN")
    with pytest.raises(LogUsageError):
        normalize_severity("BOGUS_LEVEL")

    p = tmp_path / "sev.log"
    p.write_text(
        "2026-12-15T10:00:00Z INFO This contains ERROR and FATAL words in text\n",
        encoding="utf-8",
    )
    entries, _, _, _ = read_entries(p)
    assert entries[0].level == "INFO"


def test_multiline_grouping_and_crlf_preservation(tmp_path: Path) -> None:
    p = tmp_path / "multi.log"
    content = (
        "2026-12-15T10:00:00Z ERROR Request crashed\r\n"
        "Traceback (most recent call last):\r\n"
        '  File "app.py", line 10, in handle\r\n'
        "    raise RuntimeError('boom')\r\n"
        "RuntimeError: boom\r\n"
        "2026-12-15T10:00:05Z WARN Retry trace\r\n"
        "\tat com.example.Worker.run(Worker.java:12)\r\n"
        "Caused by: java.io.IOException: closed\r\n"
        "... 5 more\r\n"
    )
    p.write_bytes(content.encode("utf-8"))
    entries, _, _, meta = read_entries(p, LogFormat.TIMESTAMPED)
    assert meta["physical_lines"] == 9
    assert meta["continuation_lines"] == 7
    assert len(entries) == 2
    assert entries[0].start_line == 1 and entries[0].end_line == 5
    assert entries[0].continuation is True
    assert entries[0].level == "ERROR"
    assert "Traceback" in entries[0].raw
    assert "\r\n" in entries[0].raw
    assert entries[1].start_line == 6 and entries[1].end_line == 9
    assert entries[1].continuation is True


def test_timestamp_parsing_mixed_timezones_and_boundaries(tmp_path: Path) -> None:
    start, end = validate_boundaries("2026-12-15T10:00:00Z", "2026-12-15T12:00:00Z")
    assert start is not None and start.tzinfo == UTC
    assert end is not None and end > start

    with pytest.raises(LogUsageError, match="later than until"):
        validate_boundaries("2026-12-15T13:00:00Z", "2026-12-15T12:00:00Z")
    with pytest.raises(LogUsageError, match="timezone offsets"):
        validate_boundaries("2026-12-15T10:00:00Z", "2026-12-15T12:00:00")
    with pytest.raises(LogUsageError, match="Invalid timestamp boundary"):
        validate_boundaries("not-a-date", None)

    mixed = tmp_path / "mixed_tz.log"
    mixed.write_text(
        "2026-12-15T10:00:00Z INFO Aware line\n"
        "2026-12-15 11:00:00 Naive line\n"
        "plain line without timestamp\n",
        encoding="utf-8",
    )
    st = statistics_log(mixed)
    assert st["aware_timestamps"] == 1
    assert st["naive_timestamps"] == 1
    assert st["missing_timestamps"] == 1
    assert st["comparable_timestamp_group"] == "mixed"
    assert st["first_timestamp"] is None
    assert st["last_timestamp"] is None
    assert st["duration_seconds"] is None


def test_analyze_patterns_http_stats_and_bounds(tmp_path: Path) -> None:
    p = tmp_path / "analyze.log"
    p.write_text(
        "2026-12-15T10:00:00Z ERROR DB timeout user 42\n"
        "  at db.pool.connect(pool.py:18)\n"
        "2026-12-15T10:01:00Z ERROR DB timeout user 99\n"
        "2026-12-15T10:02:00Z ERROR DB timeout user 99\n"
        "2026-12-15T10:03:00Z ERROR Err id 0xdeadbeef req abc-123\n"
        "2026-12-15T10:04:00Z FATAL OutOfMemoryError: heap full\n"
        "2026-12-15T10:05:00Z INFO GET /home 200 ok\n",
        encoding="utf-8",
    )
    res = analyze_log(p, top=5)
    assert res["logical_entries"] == 6
    assert res["error_count"] == 5
    assert res["recognized_exception_count"] == 1
    top_errors = cast(tuple[tuple[str, int], ...], res["top_errors"])
    assert top_errors == (
        ("DB timeout user 99", 2),
        ("DB timeout user 42", 1),
        ("Err id 0xdeadbeef req abc-123", 1),
        ("OutOfMemoryError: heap full", 1),
    )
    assert res["top_errors"] == top_errors

    # Identical repeated multiline traceback entries still group deterministically
    tb_log = tmp_path / "tb.log"
    tb_log.write_text(
        "2026-12-15T10:00:00Z ERROR Traceback (most recent call last):\n"
        "  File app.py, line 1\n"
        "ValueError: bad\n"
        "2026-12-15T10:01:00Z ERROR Traceback (most recent call last):\n"
        "  File app.py, line 1\n"
        "ValueError: bad\n",
        encoding="utf-8",
    )
    tb_res = analyze_log(tb_log, top=5)
    assert tb_res["top_errors"] == (("Traceback (most recent call last):", 2),)

    # top = 0 returns 0 patterns cleanly
    res_zero = analyze_log(p, top=0)
    assert res_zero["top_errors"] == ()

    # Validation limits on top parameter
    with pytest.raises(LogUsageError):
        analyze_log(p, top=MAX_TOP_PATTERNS + 1)
    with pytest.raises(LogUsageError):
        analyze_log(p, top=-1)


def test_extract_errors_and_filter_preview_vs_export_and_predicates(
    tmp_path: Path,
) -> None:
    p = tmp_path / "many.log"
    lines = [
        f"2026-12-15T10:{i // 60:02d}:{i % 60:02d}Z ERROR DB timeout #{i % 5}"
        for i in range(130)
    ]
    lines.append("2026-12-15T10:30:00Z WARN Disk slow")
    lines.append("2026-12-15T10:31:00Z INFO ValueError: invalid token")
    lines.append("2026-12-15T10:32:00Z INFO Straße")
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")

    # Preview defaults to 100 entries while counting all 131 matches
    prev_err = extract_errors(p, is_export=False)
    assert prev_err["matched"] == 131
    assert prev_err["returned"] == DEFAULT_PREVIEW_LIMIT
    assert prev_err["truncated"] is True
    assert prev_err["explicit_limit"] is False

    # Export defaults to all entries without 100 clipping while preview caps at 100
    exp_err = extract_errors(p, include_warnings=True, is_export=True)
    assert exp_err["matched"] == 132
    assert exp_err["exported"] == 132
    assert exp_err["returned"] == DEFAULT_PREVIEW_LIMIT
    assert exp_err["truncated"] is False

    # Explicit limit=0 counts matches cleanly and returns 0 items
    zero_err = extract_errors(p, limit=0, is_export=True)
    assert zero_err["matched"] == 131
    assert zero_err["returned"] == 0
    assert zero_err["truncated"] is True
    assert zero_err["explicit_limit"] is True

    # Unique deduplication preserves first-seen order and counts occurrences
    uniq_err = extract_errors(p, unique=True, is_export=True)
    assert uniq_err["returned"] == 6  # 5 distinct ERROR hashes + ValueError
    occ = cast(dict[str, int], uniq_err["unique_occurrences"])
    assert occ["DB timeout #0"] == 26

    # Filter requires at least one meaningful predicate
    with pytest.raises(LogUsageError, match="At least one filter predicate"):
        filter_log(p)

    # Filter preview vs export limit over >100 items
    prev_flt = filter_log(p, levels=("ERROR",), is_export=False)
    assert prev_flt["matched"] == 130
    assert prev_flt["returned"] == DEFAULT_PREVIEW_LIMIT
    assert prev_flt["truncated"] is True

    exp_flt = filter_log(p, levels=("ERROR",), is_export=True)
    assert exp_flt["matched"] == 130
    assert exp_flt["exported"] == 130
    assert exp_flt["returned"] == DEFAULT_PREVIEW_LIMIT
    assert exp_flt["truncated"] is False

    # Unicode casefold filter matching ("strasse" matches "Straße")
    fold_flt = filter_log(p, contains="strasse", ignore_case=True)
    assert fold_flt["matched"] == 1
    fold_entries = cast(tuple[LogEntry, ...], fold_flt["entries"])
    assert fold_entries[0].message == "Straße"

    # Invert + time bounds excludes matching subset inside the window
    inv_flt = filter_log(
        p,
        levels=("ERROR",),
        since="2026-12-15T10:00:00Z",
        until="2026-12-15T10:00:09Z",
        invert=True,
    )
    assert inv_flt["matched"] == 133 - 10


def test_statistics_empty_and_populated_with_http_and_time_buckets(
    tmp_path: Path,
) -> None:
    empty = tmp_path / "empty_stats.log"
    empty.write_text("", encoding="utf-8")
    empty_st = statistics_log(empty)
    assert empty_st["logical_entries"] == 0
    assert empty_st["average_message_length"] is None
    assert empty_st["max_message_length"] is None
    assert empty_st["duration_seconds"] is None
    assert empty_st["comparable_timestamp_group"] == "none"

    acc = tmp_path / "web.log"
    acc.write_text(
        '127.0.0.1 - - [15/Dec/2026:10:00:00 +0000] "GET /a HTTP/1.1" 200 10\n'
        '127.0.0.1 - - [15/Dec/2026:10:15:00 +0000] "GET /b HTTP/1.1" 404 10\n'
        '127.0.0.1 - - [15/Dec/2026:11:05:00 +0000] "POST /c HTTP/1.1" 503 10\n',
        encoding="utf-8",
    )
    st = statistics_log(acc, group_by="hour")
    assert st["logical_entries"] == 3
    assert st["unknown_count"] == 3
    assert st["buckets"] == {"2026-12-15 10:00": 2, "2026-12-15 11:00": 1}
    assert st["http_status_counts"] == {"200": 1, "404": 1, "503": 1}
    assert st["http_status_classes"] == {"2xx": 1, "4xx": 1, "5xx": 1}

    with pytest.raises(LogUsageError):
        statistics_log(acc, group_by="minute")


def test_search_physical_lines_context_overlapping_and_constraints(
    tmp_path: Path,
) -> None:
    p = tmp_path / "search.log"
    p.write_text(
        "INFO Application started\n"
        "INFO Opening database\n"
        "ERROR Connection refused\n"
        "WARN Retrying Straße\n"
        "INFO Retry scheduled\n"
        "  Traceback detail ERROR inner line\n"
        '{"broken": \n',
        encoding="utf-8",
    )
    # Example from specification: ERROR with context=1 -> lines 2(:), 3(>), 4(:)
    res = search_log(p, "ERROR", context=1, levels=("ERROR", "WARN"))
    # Severity filter ("ERROR", "WARN") evaluates matching lines,
    # while context=1 still includes line 2 (INFO) and line 4 (WARN).
    # Line 6 is a continuation of line 5 (INFO), so excluded by severity filter.
    lines = cast(tuple[SearchLine, ...], res["matches"])
    assert [(x.line_number, x.is_match) for x in lines] == [
        (2, False),
        (3, True),
        (4, False),
    ]
    assert res["matched"] == 1
    assert res["context_lines_returned"] == 2

    # Case-insensitive Unicode casefold + overlapping context don't inflate matches
    overlap = search_log(p, "r", ignore_case=True, context=2)
    ov_lines = cast(tuple[SearchLine, ...], overlap["matches"])
    line_nums = [x.line_number for x in ov_lines]
    assert line_nums == sorted(set(line_nums))
    assert overlap["matched"] == sum(1 for x in ov_lines if x.is_match)

    # Search inside malformed JSONL and continuation without severity restriction
    any_err = search_log(p, "broken", fmt=LogFormat.JSONL, context=1)
    any_lines = cast(tuple[SearchLine, ...], any_err["matches"])
    assert any_lines[-1].line_number == 7 and any_lines[-1].is_match is True

    # Context=0 returns matching lines only
    c0 = search_log(p, "ERROR", context=0)
    assert c0["matched"] == 2  # line 3 + continuation line 6
    assert c0["context_lines_returned"] == 0

    # Validation limits
    with pytest.raises(LogUsageError):
        search_log(p, "")
    with pytest.raises(LogUsageError):
        search_log(p, "ERROR", context=MAX_SEARCH_CONTEXT + 1)
    with pytest.raises(LogUsageError):
        search_log(p, "ERROR", limit=MAX_RESULTS + 1)
    with pytest.raises(LogLimitError, match="length limit"):
        search_log(p, "x" * 4097)


def test_resource_limits_enforced_with_bounded_parameters(tmp_path: Path) -> None:
    small = tmp_path / "bounded.log"
    small.write_text(
        "ERROR alpha 1\nERROR beta 2\nERROR gamma 3\n",
        encoding="utf-8",
    )

    with pytest.raises(LogLimitError, match="size limit"):
        read_entries(small, max_input_bytes=10)

    with pytest.raises(LogLimitError, match="line byte limit"):
        read_entries(small, max_line_bytes=5)

    with pytest.raises(LogLimitError, match="entry count exceeds"):
        read_entries(small, max_entries=2)

    with pytest.raises(LogLimitError, match="Distinct error signature"):
        analyze_log(small, max_signatures=2)

    with pytest.raises(LogLimitError, match="length limit"):
        search_log(small, "alpha", max_query_len=4)
