"""Bounded, incremental log parsing, analysis, filtering, statistics, and search."""

from __future__ import annotations

import hashlib
import itertools
import os
import re
from collections import Counter, deque
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import BinaryIO, NoReturn, cast

from ustaad.core.limits import Budget
from ustaad.core.paths import identity, linked
from ustaad.exit_codes import ExitCode
from ustaad.utilities.json._common import JsonValidationError, parse_json_strict
from ustaad.utilities.text._common import (
    UTF8_BOM,
    TextCommandFailure,
    stream_utf8_lines,
)

MAX_INPUT = 52_428_800  # 50 MiB
MAX_LINE = 262_144  # 256 KiB
MAX_DETECT_SAMPLE_LINES = 200
MAX_DETECT_SAMPLE_BYTES = 262_144  # 256 KiB
MAX_ENTRY_BYTES = 1_048_576  # 1 MiB
MAX_ENTRY_LINES = 1_000
DEFAULT_PREVIEW_LIMIT = 100
MAX_RESULTS = 10_000
MAX_AGGREGATED_SIGNATURES = 10_000
MAX_TIME_BUCKETS = 10_000
MAX_RETAINED_SIGNATURE_BYTES = 1_048_576  # 1 MiB
MAX_RETAINED_BUCKET_BYTES = 262_144  # 256 KiB
MAX_SIGNATURE_LABEL_CHARS = 512
MAX_RETAINED_PREVIEW_BYTES = 1_048_576  # 1 MiB
MAX_QUERY_LENGTH = 4_096
MAX_SEARCH_CONTEXT = 20
DEFAULT_TOP_PATTERNS = 10
MAX_TOP_PATTERNS = 100
MAX_LOG_ENTRIES = 200_000
MAX_JSONL_DEPTH = 32


class LogUsageError(ValueError):
    """Invalid user option, level, query, or timestamp boundary (ExitCode 2)."""


class LogInputError(ValueError):
    """Unreadable, binary, or invalidly encoded log input (ExitCode 3)."""


class LogLimitError(ValueError):
    """Configured size, entry, query, or aggregation bound exceeded (ExitCode 4)."""


class LogFormat(StrEnum):
    AUTO = "auto"
    PLAIN = "plain"
    TIMESTAMPED = "timestamped"
    PYTHON = "python"
    JSONL = "jsonl"
    ACCESS = "access"
    SYSLOG = "syslog"


CANONICAL_SEVERITIES: tuple[str, ...] = (
    "TRACE",
    "DEBUG",
    "INFO",
    "WARN",
    "ERROR",
    "FATAL",
    "UNKNOWN",
)

_LEVELS: dict[str, str] = {
    "TRACE": "TRACE",
    "DEBUG": "DEBUG",
    "INFO": "INFO",
    "INFORMATION": "INFO",
    "NOTICE": "INFO",
    "WARN": "WARN",
    "WARNING": "WARN",
    "ERROR": "ERROR",
    "ERR": "ERROR",
    "FATAL": "FATAL",
    "CRITICAL": "FATAL",
    "CRIT": "FATAL",
    "ALERT": "FATAL",
    "EMERG": "FATAL",
    "PANIC": "FATAL",
    "UNKNOWN": "UNKNOWN",
}

_SEV = (
    r"TRACE|DEBUG|INFO|INFORMATION|NOTICE|WARN|WARNING|ERROR|ERR|FATAL|"
    r"CRITICAL|CRIT|ALERT|EMERG|PANIC|UNKNOWN"
)
_TS = (
    r"(?P<timestamp>\d{4}[-/]\d{2}[-/]\d{2}"
    r"[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?)"
)
_TIMESTAMPED = re.compile(rf"^{_TS}\s+(?P<level>{_SEV})\b\s*(?P<message>.*)$", re.I)
_TIMESTAMPED_NOTEXT_LEVEL = re.compile(rf"^{_TS}\s+(?P<message>.*)$")
_PYTHON = re.compile(
    rf"^{_TS}\s+-\s+(?P<logger>[^-]+?)\s+-\s+(?P<level>{_SEV})\s+-\s+(?P<message>.*)$",
    re.I,
)
_ACCESS = re.compile(
    r"^\S+ \S+ \S+ \[(?P<timestamp>[^]]+)\] "
    r'"(?P<request>[^"]*)" (?P<status>\d{3}) (?P<size>\S+)(?P<tail>.*)$'
)
_SYSLOG = re.compile(
    r"^(?P<timestamp>[A-Z][a-z]{2}\s+\d{1,2}\s+\d{2}:\d{2}:\d{2})\s+"
    r"(?P<source>\S+)\s+(?P<message>.*)$"
)
_PLAIN_LEVEL_TOKEN = re.compile(
    rf"^(?:\[(?P<bracket>{_SEV})\]|(?P<bare>{_SEV})(?::|\s|$))\s*(?P<rest>.*)$",
    re.I,
)
_EXCEPTION_RE = re.compile(
    r"(?:Traceback \(most recent call last\):|\b[A-Za-z_]\w*(?:Error|Exception)\b:|"
    r"\bUnhandledPromiseRejection\b|\bCaused by:)"
)
_CONT_PREFIXES = (
    "Traceback (most recent call last):",
    "  File ",
    "Caused by:",
    "at ",
    "ConnectionError",
    "Error:",
)
_MORE_STACK_RE = re.compile(r"^\.\.\.\s+\d+\s+more$")


@dataclass(frozen=True)
class LogEntry:
    """One parsed logical log entry spanning one or more physical lines."""

    start_line: int
    end_line: int
    message: str
    raw: str
    level: str = "UNKNOWN"
    timestamp: datetime | None = None
    timestamp_raw: str | None = None
    logger: str | None = None
    http_status: int | None = None
    malformed: bool = False
    continuation: bool = False
    recognized: bool = False
    raw_lines: tuple[tuple[int, str], ...] = ()


@dataclass(frozen=True)
class SearchLine:
    """One physical line returned in a log search context window."""

    line_number: int
    text: str
    is_match: bool


def normalize_severity(raw: str) -> str:
    """Normalize a canonical severity or approved alias, else raise LogUsageError."""
    normalized = _LEVELS.get(raw.strip().upper())
    if normalized is None:
        raise LogUsageError(
            f"Unsupported severity '{raw}'. Expected one of: "
            + ", ".join(CANONICAL_SEVERITIES)
        )
    return normalized


def normalize_levels(levels: tuple[str, ...] | list[str]) -> tuple[str, ...]:
    """Validate and deduplicate severity level filters cleanly."""
    seen: list[str] = []
    for raw in levels:
        norm = normalize_severity(raw)
        if norm not in seen:
            seen.append(norm)
    return tuple(seen)


def _parse_log_timestamp(value: str | None) -> tuple[datetime | None, bool]:
    """Parse supported timestamps without inventing a year or timezone."""
    if not value or not value.strip():
        return None, False
    candidate = value.strip()
    iso_cand = candidate.replace("/", "-", 2).replace(",", ".")
    if iso_cand.endswith("Z"):
        iso_cand = iso_cand[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(iso_cand), False
    except ValueError:
        pass
    for fmt in ("%d/%b/%Y:%H:%M:%S %z", "%d/%b/%Y:%H:%M:%S"):
        try:
            return datetime.strptime(candidate, fmt), False
        except ValueError:
            continue
    return None, True


def parse_boundary(value: str | None) -> datetime | None:
    """Parse an explicit ISO-8601 filter boundary without timezone inference."""
    if value is None:
        return None
    stripped = value.strip()
    if not stripped:
        return None
    dt, invalid = _parse_log_timestamp(stripped)
    if dt is None or invalid:
        raise LogUsageError(f"Invalid timestamp boundary: {value}")
    return dt


def validate_boundaries(
    since: str | None, until: str | None
) -> tuple[datetime | None, datetime | None]:
    """Parse and compare optional time boundaries consistently."""
    start = parse_boundary(since)
    end = parse_boundary(until)
    if start is not None and end is not None:
        try:
            if start > end:
                raise LogUsageError("Since boundary must not be later than until.")
        except TypeError:
            raise LogUsageError(
                "Since and until boundaries must both include timezone offsets "
                "or both be naive."
            ) from None
    return start, end


def _detect_score_jsonl(line: str, *, max_depth: int) -> bool:
    if not line.lstrip().startswith("{"):
        return False
    try:
        parsed = parse_json_strict(line, max_depth=max_depth)
    except (JsonValidationError, TextCommandFailure):
        return False
    return isinstance(parsed.value, dict)


def detect_format(
    lines: Iterable[str],
    *,
    max_sample: int = MAX_DETECT_SAMPLE_LINES,
    max_sample_bytes: int = MAX_DETECT_SAMPLE_BYTES,
) -> LogFormat:
    """Deterministically detect log format within line and byte sample bounds."""
    scores: Counter[LogFormat] = Counter()
    seen_lines = 0
    seen_bytes = 0
    for line in lines:
        if seen_lines >= max_sample or seen_bytes >= max_sample_bytes:
            break
        line_bytes = len(line.encode("utf-8"))
        seen_lines += 1
        seen_bytes += line_bytes
        if not line.strip():
            continue
        if _ACCESS.match(line):
            scores[LogFormat.ACCESS] += 3
        if _PYTHON.match(line):
            scores[LogFormat.PYTHON] += 3
        if _detect_score_jsonl(line, max_depth=MAX_JSONL_DEPTH):
            scores[LogFormat.JSONL] += 3
        if _TIMESTAMPED.match(line):
            scores[LogFormat.TIMESTAMPED] += 2
        if _SYSLOG.match(line):
            scores[LogFormat.SYSLOG] += 1
    if not scores:
        return LogFormat.PLAIN
    order = {f: i for i, f in enumerate(LogFormat)}
    return max(scores.items(), key=lambda item: (item[1], -order[item[0]]))[0]


def _pick_json_str(
    obj: dict[str, object], keys: tuple[str, ...]
) -> tuple[str | None, bool]:
    for key in keys:
        if key in obj:
            val = obj[key]
            if isinstance(val, str):
                return val, False
            return None, True
    return None, False


def _parse_jsonl_line(
    line: str, raw_with_eol: str, number: int, *, max_depth: int
) -> tuple[LogEntry, bool]:
    try:
        parsed = parse_json_strict(line, max_depth=max_depth)
    except (JsonValidationError, TextCommandFailure):
        return (
            LogEntry(
                number,
                number,
                line,
                raw_with_eol,
                malformed=True,
                raw_lines=((number, line),),
            ),
            False,
        )
    raw_value: object = parsed.value
    if not isinstance(raw_value, dict):
        return (
            LogEntry(
                number,
                number,
                line,
                raw_with_eol,
                malformed=True,
                raw_lines=((number, line),),
            ),
            False,
        )
    obj = cast("dict[str, object]", raw_value)
    ts_raw, bad_ts = _pick_json_str(obj, ("timestamp", "time", "@timestamp"))
    lvl_raw, bad_lvl = _pick_json_str(obj, ("level", "severity", "levelname"))
    msg_raw, bad_msg = _pick_json_str(obj, ("message", "msg"))
    logger_raw, bad_logger = _pick_json_str(obj, ("logger", "name", "source"))
    if bad_ts or bad_lvl or bad_msg or bad_logger:
        return (
            LogEntry(
                number,
                number,
                line,
                raw_with_eol,
                malformed=True,
                raw_lines=((number, line),),
            ),
            False,
        )
    ts_dt, invalid_ts = _parse_log_timestamp(ts_raw)
    level = _LEVELS.get((lvl_raw or "").upper(), "UNKNOWN")
    msg = msg_raw if msg_raw is not None else line
    return (
        LogEntry(
            number,
            number,
            msg,
            raw_with_eol,
            level,
            ts_dt,
            ts_raw,
            logger_raw,
            malformed=invalid_ts,
            recognized=not invalid_ts,
            raw_lines=((number, line),),
        ),
        invalid_ts,
    )


def _parse_line(
    line: str, raw_with_eol: str, number: int, fmt: LogFormat
) -> tuple[LogEntry, bool]:
    if fmt is LogFormat.JSONL:
        return _parse_jsonl_line(line, raw_with_eol, number, max_depth=MAX_JSONL_DEPTH)

    m = (
        _ACCESS.match(line)
        if fmt is LogFormat.ACCESS
        else _PYTHON.match(line)
        if fmt is LogFormat.PYTHON
        else _TIMESTAMPED.match(line)
        if fmt is LogFormat.TIMESTAMPED
        else _SYSLOG.match(line)
        if fmt is LogFormat.SYSLOG
        else None
    )
    if m:
        gd = m.groupdict()
        level = _LEVELS.get((gd.get("level") or "").upper(), "UNKNOWN")
        status = int(gd["status"]) if gd.get("status") else None
        msg = gd.get("message") or gd.get("request") or line
        ts_raw = gd.get("timestamp")
        ts_dt, invalid_ts = (
            (None, False) if fmt is LogFormat.SYSLOG else _parse_log_timestamp(ts_raw)
        )
        return (
            LogEntry(
                number,
                number,
                msg,
                raw_with_eol,
                level,
                ts_dt,
                ts_raw,
                gd.get("logger") or gd.get("source"),
                status,
                recognized=True,
                raw_lines=((number, line),),
            ),
            invalid_ts,
        )

    if fmt is LogFormat.TIMESTAMPED:
        m_ts_only = _TIMESTAMPED_NOTEXT_LEVEL.match(line)
        if m_ts_only:
            ts_raw = m_ts_only.group("timestamp")
            ts_dt, invalid_ts = _parse_log_timestamp(ts_raw)
            return (
                LogEntry(
                    number,
                    number,
                    m_ts_only.group("message"),
                    raw_with_eol,
                    "UNKNOWN",
                    ts_dt,
                    ts_raw,
                    recognized=True,
                    raw_lines=((number, line),),
                ),
                invalid_ts,
            )

    if fmt is LogFormat.PLAIN:
        m_plain = _PLAIN_LEVEL_TOKEN.match(line)
        if m_plain:
            tok = m_plain.group("bracket") or m_plain.group("bare") or ""
            level = _LEVELS.get(tok.upper(), "UNKNOWN")
            rest = m_plain.group("rest")
            return (
                LogEntry(
                    number,
                    number,
                    rest if rest else line,
                    raw_with_eol,
                    level,
                    recognized=True,
                    raw_lines=((number, line),),
                ),
                False,
            )

    is_malformed = fmt in {LogFormat.PYTHON, LogFormat.ACCESS} and bool(line.strip())
    return (
        LogEntry(
            number,
            number,
            line,
            raw_with_eol,
            "UNKNOWN",
            malformed=is_malformed,
            recognized=False,
            raw_lines=((number, line),),
        ),
        False,
    )


def _is_continuation(
    line: str, *, recognized: bool, malformed: bool, level: str
) -> bool:
    if not line.strip():
        return False
    if recognized or malformed:
        stripped = line.lstrip()
        if line.startswith((" ", "\t")):
            return True
        if line.startswith(_CONT_PREFIXES) or bool(_MORE_STACK_RE.match(stripped)):
            return True
        if _EXCEPTION_RE.match(line) and level in {"ERROR", "FATAL"}:
            return True
    return False


def _raise_mapped_failure(
    exc: TextCommandFailure, *, preserve_safety: bool
) -> NoReturn:
    if preserve_safety:
        raise exc
    if exc.code == ExitCode.USAGE_ERROR:
        raise LogUsageError(exc.message) from None
    if exc.kind == "limit-exceeded":
        raise LogLimitError(exc.message) from None
    if exc.code == ExitCode.SAFETY_REFUSAL:
        raise LogLimitError(exc.message) from None
    raise LogInputError(exc.message) from None


def _stream_source_lines(
    path: str | Path,
    *,
    line_source: Iterable[tuple[str, str]] | None,
    stream: BinaryIO | None,
    max_input_bytes: int,
    max_line_bytes: int,
    budget: Budget | None,
    meta: dict[str, object],
    preserve_safety: bool,
) -> Iterator[tuple[str, str]]:
    if line_source is not None:
        try:
            yield from line_source
        except TextCommandFailure as exc:
            _raise_mapped_failure(exc, preserve_safety=preserve_safety)
        return

    effective_max = (
        min(max_input_bytes, budget.limits.input_bytes)
        if budget is not None
        else max_input_bytes
    )
    if stream is not None:
        try:
            yield from stream_utf8_lines(
                stream,
                max_input_bytes=effective_max,
                max_line_bytes=max_line_bytes,
                budget=budget,
                meta_out=meta,
            )
        except TextCommandFailure as exc:
            _raise_mapped_failure(exc, preserve_safety=preserve_safety)
        return

    p = Path(path)
    try:
        st = p.lstat()
    except OSError as exc:
        raise LogInputError(f"Unable to read log file: {exc}") from None
    if st.st_size > effective_max:
        raise LogLimitError(
            f"Input exceeds maximum file size limit ({effective_max} bytes)."
        )
    try:
        with p.open("rb") as handle:
            if identity(os.fstat(handle.fileno())) != identity(st):
                raise LogLimitError("Input file identity changed before reading.")
            yield from stream_utf8_lines(
                handle,
                max_input_bytes=effective_max,
                max_line_bytes=max_line_bytes,
                budget=budget,
                meta_out=meta,
            )
        after = p.lstat()
    except TextCommandFailure as exc:
        _raise_mapped_failure(exc, preserve_safety=preserve_safety)
    except OSError as exc:
        raise LogInputError(f"Unable to read log file: {exc}") from None

    if (
        identity(after) != identity(st)
        or after.st_mtime_ns != st.st_mtime_ns
        or after.st_size != st.st_size
        or linked(after)
    ):
        raise LogLimitError("Input file changed during reading.")


def _iter_stream_prepared(
    raw_lines: Iterable[tuple[str, str]],
    fmt: LogFormat,
    *,
    max_detect_lines: int,
    max_detect_bytes: int,
    meta: dict[str, object],
    budget: Budget | None,
) -> Iterator[tuple[int, str, str]]:
    """Resolve AUTO format using bounded prefix once and yield all lines in order."""
    it = iter(raw_lines)
    if fmt is not LogFormat.AUTO:
        meta["selected_format"] = fmt
        for ln, (line, eol) in enumerate(it, 1):
            if budget is not None and ln % 256 == 0:
                budget.checkpoint()
            yield ln, line, eol
        return

    sample: list[tuple[str, str]] = []
    extra_prefix: list[tuple[str, str]] = []
    sample_bytes = 0
    for pair in it:
        pair_bytes = len((pair[0] + pair[1]).encode("utf-8"))
        if sample and sample_bytes + pair_bytes > max_detect_bytes:
            extra_prefix.append(pair)
            break
        sample.append(pair)
        sample_bytes += pair_bytes
        if len(sample) >= max_detect_lines or sample_bytes >= max_detect_bytes:
            break
    selected = detect_format(
        (pair[0] for pair in sample),
        max_sample=max_detect_lines,
        max_sample_bytes=max_detect_bytes,
    )
    meta["selected_format"] = selected
    for ln, (line, eol) in enumerate(itertools.chain(sample, extra_prefix, it), 1):
        if budget is not None and ln % 256 == 0:
            budget.checkpoint()
        yield ln, line, eol


def _iter_logical_entries(
    lines_source: Iterable[tuple[str, str]],
    fmt: LogFormat,
    *,
    max_entries: int,
    max_entry_bytes: int,
    max_entry_lines: int,
    max_detect_lines: int,
    max_detect_bytes: int,
    meta: dict[str, object],
    budget: Budget | None,
) -> Iterator[LogEntry]:
    """Assemble and yield bounded logical entries incrementally."""
    physical_count = 0
    continuation_lines = 0
    invalid_ts_count = 0
    entry_count = 0
    active: LogEntry | None = None
    cur_entry_bytes = 0
    cur_entry_lines = 0

    stream_iter = _iter_stream_prepared(
        lines_source,
        fmt,
        max_detect_lines=max_detect_lines,
        max_detect_bytes=max_detect_bytes,
        meta=meta,
        budget=budget,
    )
    for ln, line, eol in stream_iter:
        physical_count = ln
        raw_with_eol = line + eol
        line_bytes = len(raw_with_eol.encode("utf-8"))
        if active is not None and _is_continuation(
            line,
            recognized=active.recognized,
            malformed=active.malformed,
            level=active.level,
        ):
            cur_entry_lines += 1
            cur_entry_bytes += line_bytes
            if cur_entry_lines > max_entry_lines:
                raise LogLimitError(
                    "Logical multiline entry exceeds maximum physical line bound "
                    f"({max_entry_lines} lines)."
                )
            if cur_entry_bytes > max_entry_bytes:
                raise LogLimitError(
                    "Logical multiline entry exceeds maximum byte limit "
                    f"({max_entry_bytes} bytes)."
                )
            continuation_lines += 1
            active = LogEntry(
                active.start_line,
                ln,
                active.message + "\n" + line,
                active.raw + raw_with_eol,
                active.level,
                active.timestamp,
                active.timestamp_raw,
                active.logger,
                active.http_status,
                active.malformed,
                True,
                active.recognized,
                (),
            )
            continue

        if active is not None:
            yield active

        entry_count += 1
        if entry_count > max_entries:
            raise LogLimitError(
                f"Log entry count exceeds maximum bound ({max_entries} entries)."
            )
        if line_bytes > max_entry_bytes:
            raise LogLimitError(
                f"Logical entry exceeds maximum byte limit ({max_entry_bytes} bytes)."
            )
        selected = cast(LogFormat, meta["selected_format"])
        parsed_entry, bad_ts = _parse_line(line, raw_with_eol, ln, selected)
        if bad_ts:
            invalid_ts_count += 1
        active = parsed_entry
        cur_entry_lines = 1
        cur_entry_bytes = line_bytes

    if active is not None:
        yield active

    meta["physical_lines"] = physical_count
    meta["continuation_lines"] = continuation_lines
    meta["invalid_timestamps"] = invalid_ts_count


def _default_meta() -> dict[str, object]:
    return {
        "file_size": 0,
        "encoding": "utf-8",
        "has_bom": False,
        "physical_lines": 0,
        "continuation_lines": 0,
        "invalid_timestamps": 0,
        "selected_format": LogFormat.PLAIN,
    }


def read_entries(
    path: str | Path,
    fmt: LogFormat = LogFormat.AUTO,
    *,
    max_input_bytes: int = MAX_INPUT,
    max_line_bytes: int = MAX_LINE,
    max_entries: int = MAX_LOG_ENTRIES,
    max_entry_bytes: int = MAX_ENTRY_BYTES,
    max_entry_lines: int = MAX_ENTRY_LINES,
    max_detect_lines: int = MAX_DETECT_SAMPLE_LINES,
    max_detect_bytes: int = MAX_DETECT_SAMPLE_BYTES,
    stream: BinaryIO | None = None,
    budget: Budget | None = None,
) -> tuple[list[LogEntry], LogFormat, list[tuple[str, str]], dict[str, object]]:
    """Decode bounded UTF-8/BOM log entries incrementally for callers/tests."""
    meta = _default_meta()
    raw_lines: list[tuple[str, str]] = []

    def _capture() -> Iterator[tuple[str, str]]:
        for pair in _stream_source_lines(
            path,
            line_source=None,
            stream=stream,
            max_input_bytes=max_input_bytes,
            max_line_bytes=max_line_bytes,
            budget=budget,
            meta=meta,
            preserve_safety=False,
        ):
            raw_lines.append(pair)
            yield pair

    entries = list(
        _iter_logical_entries(
            _capture(),
            fmt,
            max_entries=max_entries,
            max_entry_bytes=max_entry_bytes,
            max_entry_lines=max_entry_lines,
            max_detect_lines=max_detect_lines,
            max_detect_bytes=max_detect_bytes,
            meta=meta,
            budget=budget,
        )
    )
    selected = cast(LogFormat, meta["selected_format"])
    return entries, selected, raw_lines, meta


def _is_recognized_exception(entry: LogEntry) -> bool:
    return bool(_EXCEPTION_RE.search(entry.message))


def _bound_label(text: str) -> str:
    if len(text) <= MAX_SIGNATURE_LABEL_CHARS:
        return text
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
    return f"{text[: MAX_SIGNATURE_LABEL_CHARS - 22]}...[{digest}]"


def _normalize_error_signature(message: str) -> str:
    """Conservatively derive a signature from the stripped first line."""
    first_line = message.splitlines()[0].strip() if message.strip() else ""
    return _bound_label(first_line) if first_line else "<empty>"


class _TimestampStats:
    """Bounded-memory timestamp accumulator handling mixed aware/naive inputs."""

    def __init__(
        self,
        *,
        max_buckets: int = MAX_TIME_BUCKETS,
        max_bucket_bytes: int = MAX_RETAINED_BUCKET_BYTES,
    ) -> None:
        self.aware_count = 0
        self.naive_count = 0
        self.missing_count = 0
        self.aware_min: datetime | None = None
        self.aware_max: datetime | None = None
        self.naive_min: datetime | None = None
        self.naive_max: datetime | None = None
        self.max_buckets = max_buckets
        self.max_bucket_bytes = max_bucket_bytes
        self.aware_buckets: dict[str, int] = {}
        self.aware_bucket_bytes = 0
        self.naive_buckets: dict[str, int] = {}
        self.naive_bucket_bytes = 0

    def observe(self, ts: datetime | None, group_by: str | None = None) -> None:
        if ts is None:
            self.missing_count += 1
            return
        is_aware = ts.tzinfo is not None
        if is_aware:
            self.aware_count += 1
            self.aware_min = (
                ts if self.aware_min is None or ts < self.aware_min else self.aware_min
            )
            self.aware_max = (
                ts if self.aware_max is None or ts > self.aware_max else self.aware_max
            )
            bucket_map = self.aware_buckets
        else:
            self.naive_count += 1
            self.naive_min = (
                ts if self.naive_min is None or ts < self.naive_min else self.naive_min
            )
            self.naive_max = (
                ts if self.naive_max is None or ts > self.naive_max else self.naive_max
            )
            bucket_map = self.naive_buckets
        if group_by is not None:
            key = (
                ts.strftime("%Y-%m-%d %H:00")
                if group_by == "hour"
                else ts.strftime("%Y-%m-%d")
            )
            if key in bucket_map:
                bucket_map[key] += 1
            else:
                if len(bucket_map) >= self.max_buckets:
                    raise LogLimitError(
                        "Time bucket count exceeds maximum bound "
                        f"({self.max_buckets} buckets)."
                    )
                key_bytes = len(key.encode("utf-8"))
                cur_bytes = (
                    self.aware_bucket_bytes if is_aware else self.naive_bucket_bytes
                )
                if cur_bytes + key_bytes > self.max_bucket_bytes:
                    raise LogLimitError(
                        "Retained time bucket storage exceeds maximum byte limit "
                        f"({self.max_bucket_bytes} bytes)."
                    )
                bucket_map[key] = 1
                if is_aware:
                    self.aware_bucket_bytes += key_bytes
                else:
                    self.naive_bucket_bytes += key_bytes

    def finalize(self, *, invalid_count: int) -> dict[str, object]:
        if self.aware_count and self.naive_count:
            group = "mixed"
            t_min, t_max = None, None
            buckets: dict[str, int] = {}
        elif self.aware_count:
            group = "aware"
            t_min, t_max = self.aware_min, self.aware_max
            buckets = dict(sorted(self.aware_buckets.items()))
        elif self.naive_count:
            group = "naive"
            t_min, t_max = self.naive_min, self.naive_max
            buckets = dict(sorted(self.naive_buckets.items()))
        else:
            group = "none"
            t_min, t_max = None, None
            buckets = {}
        duration = (
            (t_max - t_min).total_seconds()
            if t_min is not None and t_max is not None
            else None
        )
        return {
            "timestamps": self.aware_count + self.naive_count,
            "aware_timestamps": self.aware_count,
            "naive_timestamps": self.naive_count,
            "missing_timestamps": self.missing_count,
            "invalid_timestamps": invalid_count,
            "comparable_timestamp_group": group,
            "first_timestamp": t_min.isoformat() if t_min else None,
            "last_timestamp": t_max.isoformat() if t_max else None,
            "duration_seconds": duration
            if (self.aware_count + self.naive_count) >= 2 and group != "mixed"
            else None,
            "buckets": buckets,
        }


def analyze_log(
    path: str | Path,
    fmt: LogFormat = LogFormat.AUTO,
    top: int = DEFAULT_TOP_PATTERNS,
    *,
    max_input_bytes: int = MAX_INPUT,
    max_line_bytes: int = MAX_LINE,
    max_entries: int = MAX_LOG_ENTRIES,
    max_entry_bytes: int = MAX_ENTRY_BYTES,
    max_entry_lines: int = MAX_ENTRY_LINES,
    max_signatures: int = MAX_AGGREGATED_SIGNATURES,
    max_signature_bytes: int = MAX_RETAINED_SIGNATURE_BYTES,
    max_detect_lines: int = MAX_DETECT_SAMPLE_LINES,
    max_detect_bytes: int = MAX_DETECT_SAMPLE_BYTES,
    line_source: Iterable[tuple[str, str]] | None = None,
    stream: BinaryIO | None = None,
    budget: Budget | None = None,
    meta_out: dict[str, object] | None = None,
    preserve_safety: bool = False,
) -> dict[str, object]:
    """Streamingly analyze log structure, severities, HTTP stats, and patterns."""
    if isinstance(top, bool) or not (0 <= top <= MAX_TOP_PATTERNS):
        raise LogUsageError(
            f"Top pattern limit must be between 0 and {MAX_TOP_PATTERNS}."
        )
    meta = meta_out if meta_out is not None else _default_meta()
    src = _stream_source_lines(
        path,
        line_source=line_source,
        stream=stream,
        max_input_bytes=max_input_bytes,
        max_line_bytes=max_line_bytes,
        budget=budget,
        meta=meta,
        preserve_safety=preserve_safety,
    )
    total = 0
    parsed_entries = 0
    unrecognized = 0
    malformed = 0
    multiline_entries = 0
    counts: Counter[str] = Counter()
    exception_count = 0
    sig_counts: Counter[str] = Counter()
    retained_sig_bytes = 0
    status_counts: Counter[int] = Counter()
    class_counts: Counter[str] = Counter()
    ts_acc = _TimestampStats()

    for entry in _iter_logical_entries(
        src,
        fmt,
        max_entries=max_entries,
        max_entry_bytes=max_entry_bytes,
        max_entry_lines=max_entry_lines,
        max_detect_lines=max_detect_lines,
        max_detect_bytes=max_detect_bytes,
        meta=meta,
        budget=budget,
    ):
        total += 1
        counts[entry.level] += 1
        if entry.malformed:
            malformed += 1
        elif entry.recognized:
            parsed_entries += 1
        else:
            unrecognized += 1
        if entry.continuation:
            multiline_entries += 1
        if entry.http_status is not None:
            status_counts[entry.http_status] += 1
            class_counts[f"{entry.http_status // 100}xx"] += 1
        ts_acc.observe(entry.timestamp)
        is_exc = _is_recognized_exception(entry)
        if is_exc:
            exception_count += 1
        if entry.level in {"ERROR", "FATAL"} or is_exc:
            sig = _normalize_error_signature(entry.message)
            if sig not in sig_counts:
                if len(sig_counts) >= max_signatures:
                    raise LogLimitError(
                        "Distinct error signature count exceeds maximum bound "
                        f"({max_signatures} signatures)."
                    )
                sig_bytes = len(sig.encode("utf-8"))
                if retained_sig_bytes + sig_bytes > max_signature_bytes:
                    raise LogLimitError(
                        "Retained error signature storage exceeds maximum byte limit "
                        f"({max_signature_bytes} bytes)."
                    )
                retained_sig_bytes += sig_bytes
            sig_counts[sig] += 1

    selected = cast(LogFormat, meta["selected_format"])
    percentages = (
        {k: round(100.0 * v / total, 2) for k, v in sorted(counts.items())}
        if total
        else {}
    )
    ordered_sigs = sorted(sig_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    top_errors = tuple(ordered_sigs[:top]) if top > 0 else ()
    ts_info = ts_acc.finalize(invalid_count=cast(int, meta["invalid_timestamps"]))

    findings: list[str] = []
    err_total = counts["ERROR"] + counts["FATAL"]
    if err_total:
        findings.append(f"Observed {err_total} ERROR/FATAL entries.")
    if exception_count:
        findings.append(f"Observed {exception_count} recognized exception entries.")
    if malformed:
        findings.append(f"Observed {malformed} malformed records.")
    if unrecognized and selected is not LogFormat.PLAIN:
        findings.append(f"Observed {unrecognized} unrecognized records.")
    if ts_info["comparable_timestamp_group"] == "mixed":
        findings.append("Mixed timezone-aware and naive timestamps detected.")

    return {
        "format": selected.value,
        "file_size": meta["file_size"],
        "encoding": meta["encoding"],
        "has_bom": meta["has_bom"],
        "physical_lines": meta["physical_lines"],
        "logical_entries": total,
        "parsed_entries": parsed_entries,
        "unrecognized_entries": unrecognized,
        "malformed_entries": malformed,
        "severity": dict(sorted(counts.items())),
        "severity_percentages": percentages,
        "error_count": err_total,
        "fatal_count": counts["FATAL"],
        "recognized_exception_count": exception_count,
        "multiline_entries": multiline_entries,
        "continuation_lines": meta["continuation_lines"],
        "timestamps": ts_info["timestamps"],
        "comparable_timestamp_group": ts_info["comparable_timestamp_group"],
        "first_timestamp": ts_info["first_timestamp"],
        "last_timestamp": ts_info["last_timestamp"],
        "http_status_counts": {str(k): v for k, v in sorted(status_counts.items())},
        "http_status_classes": dict(sorted(class_counts.items())),
        "top_errors": top_errors,
        "findings": tuple(findings),
    }


def _resolve_preview_limit(limit: int | None) -> tuple[int, bool]:
    if limit is None:
        return DEFAULT_PREVIEW_LIMIT, False
    if isinstance(limit, bool) or not (0 <= limit <= MAX_RESULTS):
        raise LogUsageError(f"Selection limit must be between 0 and {MAX_RESULTS}.")
    return limit, True


def _resolve_export_limit(limit: int | None) -> tuple[int | None, bool]:
    if limit is None:
        return None, False
    if isinstance(limit, bool) or not (0 <= limit <= MAX_RESULTS):
        raise LogUsageError(f"Selection limit must be between 0 and {MAX_RESULTS}.")
    return limit, True


def extract_errors(
    path: str | Path,
    fmt: LogFormat = LogFormat.AUTO,
    include_warnings: bool = False,
    unique: bool = False,
    limit: int | None = None,
    *,
    is_export: bool = False,
    max_input_bytes: int = MAX_INPUT,
    max_line_bytes: int = MAX_LINE,
    max_entries: int = MAX_LOG_ENTRIES,
    max_entry_bytes: int = MAX_ENTRY_BYTES,
    max_entry_lines: int = MAX_ENTRY_LINES,
    max_signatures: int = MAX_AGGREGATED_SIGNATURES,
    max_signature_bytes: int = MAX_RETAINED_SIGNATURE_BYTES,
    max_preview_bytes: int = MAX_RETAINED_PREVIEW_BYTES,
    max_detect_lines: int = MAX_DETECT_SAMPLE_LINES,
    max_detect_bytes: int = MAX_DETECT_SAMPLE_BYTES,
    line_source: Iterable[tuple[str, str]] | None = None,
    stream: BinaryIO | None = None,
    budget: Budget | None = None,
    meta_out: dict[str, object] | None = None,
    preserve_safety: bool = False,
    on_export_chunk: Callable[[bytes], None] | None = None,
) -> dict[str, object]:
    """Streamingly extract ERROR, FATAL, optional WARN, and exception entries."""
    if is_export:
        export_cap, explicit = _resolve_export_limit(limit)
        preview_cap = (
            min(export_cap, DEFAULT_PREVIEW_LIMIT)
            if export_cap is not None
            else DEFAULT_PREVIEW_LIMIT
        )
    else:
        preview_cap, explicit = _resolve_preview_limit(limit)
        export_cap = None

    meta = meta_out if meta_out is not None else _default_meta()
    src = _stream_source_lines(
        path,
        line_source=line_source,
        stream=stream,
        max_input_bytes=max_input_bytes,
        max_line_bytes=max_line_bytes,
        budget=budget,
        meta=meta,
        preserve_safety=preserve_safety,
    )
    wanted: set[str] = (
        {"ERROR", "FATAL", "WARN"} if include_warnings else {"ERROR", "FATAL"}
    )
    seen_sigs: dict[str, int] = {}
    unique_order: list[str] = []
    retained_sig_bytes = 0
    preview_entries: list[LogEntry] = []
    retained_bytes = 0
    preview_bytes_capped = False
    total_matched = 0
    exported_count = 0
    export_bytes = 0
    bom_emitted = False

    def _emit_export(entry: LogEntry) -> None:
        nonlocal exported_count, export_bytes, bom_emitted
        if not is_export:
            return
        if export_cap is not None and exported_count >= export_cap:
            return
        if not bom_emitted and bool(meta.get("has_bom")):
            bom_emitted = True
            export_bytes += len(UTF8_BOM)
            if on_export_chunk is not None:
                on_export_chunk(UTF8_BOM)
        chunk = entry.raw.encode("utf-8")
        exported_count += 1
        export_bytes += len(chunk)
        if on_export_chunk is not None:
            on_export_chunk(chunk)

    for entry in _iter_logical_entries(
        src,
        fmt,
        max_entries=max_entries,
        max_entry_bytes=max_entry_bytes,
        max_entry_lines=max_entry_lines,
        max_detect_lines=max_detect_lines,
        max_detect_bytes=max_detect_bytes,
        meta=meta,
        budget=budget,
    ):
        if entry.level not in wanted and not _is_recognized_exception(entry):
            continue
        if unique:
            sig = _bound_label(entry.message)
            if sig in seen_sigs:
                seen_sigs[sig] += 1
                continue
            if len(seen_sigs) >= max_signatures:
                raise LogLimitError(
                    "Unique error signatures exceed maximum aggregation bound "
                    f"({max_signatures})."
                )
            sig_bytes = len(sig.encode("utf-8"))
            if retained_sig_bytes + sig_bytes > max_signature_bytes:
                raise LogLimitError(
                    "Retained unique error signatures exceed maximum byte limit "
                    f"({max_signature_bytes} bytes)."
                )
            retained_sig_bytes += sig_bytes
            seen_sigs[sig] = 1
            unique_order.append(sig)
            if len(preview_entries) < preview_cap:
                msg_bytes = len(entry.message.encode("utf-8"))
                if (
                    not preview_entries
                    or retained_bytes + msg_bytes <= max_preview_bytes
                ):
                    preview_entries.append(entry)
                    retained_bytes += msg_bytes
                else:
                    preview_bytes_capped = True
            _emit_export(entry)
            total_matched += 1
        else:
            total_matched += 1
            if len(preview_entries) < preview_cap and not preview_bytes_capped:
                msg_bytes = len(entry.message.encode("utf-8"))
                if (
                    not preview_entries
                    or retained_bytes + msg_bytes <= max_preview_bytes
                ):
                    preview_entries.append(entry)
                    retained_bytes += msg_bytes
                else:
                    preview_bytes_capped = True
            _emit_export(entry)

    selected = cast(LogFormat, meta["selected_format"])
    unique_occ = {sig: seen_sigs[sig] for sig in unique_order} if unique else {}
    returned_entries = tuple(preview_entries)
    if is_export:
        truncated = export_cap is not None and total_matched > exported_count
        sel_limit: object = export_cap if export_cap is not None else "all"
    else:
        truncated = total_matched > len(returned_entries)
        sel_limit = preview_cap
    return {
        "format": selected.value,
        "file_size": meta["file_size"],
        "has_bom": meta["has_bom"],
        "matched": total_matched,
        "returned": len(returned_entries),
        "exported": exported_count if is_export else None,
        "export_bytes": export_bytes if is_export else None,
        "truncated": truncated,
        "preview_bytes_truncated": preview_bytes_capped,
        "explicit_limit": explicit,
        "selection_limit": sel_limit,
        "unique_occurrences": unique_occ,
        "entries": returned_entries,
    }


def _matches_predicate(
    entry: LogEntry,
    levels: tuple[str, ...],
    contains: str | None,
    ignore_case: bool,
) -> bool:
    if levels and entry.level not in levels:
        return False
    if contains is not None:
        haystack = entry.message.casefold() if ignore_case else entry.message
        needle = contains.casefold() if ignore_case else contains
        if needle not in haystack:
            return False
    return True


def filter_log(
    path: str | Path,
    fmt: LogFormat = LogFormat.AUTO,
    levels: tuple[str, ...] = (),
    contains: str | None = None,
    ignore_case: bool = False,
    limit: int | None = None,
    since: str | None = None,
    until: str | None = None,
    invert: bool = False,
    *,
    is_export: bool = False,
    max_input_bytes: int = MAX_INPUT,
    max_line_bytes: int = MAX_LINE,
    max_entries: int = MAX_LOG_ENTRIES,
    max_entry_bytes: int = MAX_ENTRY_BYTES,
    max_entry_lines: int = MAX_ENTRY_LINES,
    max_preview_bytes: int = MAX_RETAINED_PREVIEW_BYTES,
    max_detect_lines: int = MAX_DETECT_SAMPLE_LINES,
    max_detect_bytes: int = MAX_DETECT_SAMPLE_BYTES,
    line_source: Iterable[tuple[str, str]] | None = None,
    stream: BinaryIO | None = None,
    budget: Budget | None = None,
    meta_out: dict[str, object] | None = None,
    preserve_safety: bool = False,
    on_export_chunk: Callable[[bytes], None] | None = None,
) -> dict[str, object]:
    """Streamingly filter log entries by severity, literal text, and time bounds."""
    norm_levels = normalize_levels(levels) if levels else ()
    if not norm_levels and not contains and not since and not until:
        raise LogUsageError(
            "At least one filter predicate (--level, --contains, --since, or --until) "
            "is required."
        )
    start, end = validate_boundaries(since, until)
    if is_export:
        export_cap, explicit = _resolve_export_limit(limit)
        preview_cap = (
            min(export_cap, DEFAULT_PREVIEW_LIMIT)
            if export_cap is not None
            else DEFAULT_PREVIEW_LIMIT
        )
    else:
        preview_cap, explicit = _resolve_preview_limit(limit)
        export_cap = None

    meta = meta_out if meta_out is not None else _default_meta()
    src = _stream_source_lines(
        path,
        line_source=line_source,
        stream=stream,
        max_input_bytes=max_input_bytes,
        max_line_bytes=max_line_bytes,
        budget=budget,
        meta=meta,
        preserve_safety=preserve_safety,
    )
    excluded = 0
    total_matched = 0
    exported_count = 0
    export_bytes = 0
    bom_emitted = False
    preview_entries: list[LogEntry] = []
    retained_bytes = 0
    preview_bytes_capped = False

    def _emit_export(entry: LogEntry) -> None:
        nonlocal exported_count, export_bytes, bom_emitted
        if not is_export:
            return
        if export_cap is not None and exported_count >= export_cap:
            return
        if not bom_emitted and bool(meta.get("has_bom")):
            bom_emitted = True
            export_bytes += len(UTF8_BOM)
            if on_export_chunk is not None:
                on_export_chunk(UTF8_BOM)
        chunk = entry.raw.encode("utf-8")
        exported_count += 1
        export_bytes += len(chunk)
        if on_export_chunk is not None:
            on_export_chunk(chunk)

    for entry in _iter_logical_entries(
        src,
        fmt,
        max_entries=max_entries,
        max_entry_bytes=max_entry_bytes,
        max_entry_lines=max_entry_lines,
        max_detect_lines=max_detect_lines,
        max_detect_bytes=max_detect_bytes,
        meta=meta,
        budget=budget,
    ):
        in_range = True
        if start is not None or end is not None:
            if entry.timestamp is None:
                excluded += 1
                continue
            try:
                if start is not None and entry.timestamp < start:
                    in_range = False
                if end is not None and entry.timestamp > end:
                    in_range = False
            except TypeError:
                excluded += 1
                continue
        matched = in_range and _matches_predicate(
            entry, norm_levels, contains, ignore_case
        )
        if invert:
            matched = not matched
        if not matched:
            continue
        total_matched += 1
        if len(preview_entries) < preview_cap and not preview_bytes_capped:
            msg_bytes = len(entry.message.encode("utf-8"))
            if not preview_entries or retained_bytes + msg_bytes <= max_preview_bytes:
                preview_entries.append(entry)
                retained_bytes += msg_bytes
            else:
                preview_bytes_capped = True
        _emit_export(entry)

    selected = cast(LogFormat, meta["selected_format"])
    returned_entries = tuple(preview_entries)
    if is_export:
        truncated = export_cap is not None and total_matched > exported_count
        sel_limit: object = export_cap if export_cap is not None else "all"
    else:
        truncated = total_matched > len(returned_entries)
        sel_limit = preview_cap
    return {
        "format": selected.value,
        "file_size": meta["file_size"],
        "has_bom": meta["has_bom"],
        "invert": invert,
        "matched": total_matched,
        "returned": len(returned_entries),
        "exported": exported_count if is_export else None,
        "export_bytes": export_bytes if is_export else None,
        "truncated": truncated,
        "preview_bytes_truncated": preview_bytes_capped,
        "explicit_limit": explicit,
        "selection_limit": sel_limit,
        "entries": returned_entries,
        "timestamp_excluded": excluded,
    }


def statistics_log(
    path: str | Path,
    fmt: LogFormat = LogFormat.AUTO,
    group_by: str | None = None,
    *,
    max_input_bytes: int = MAX_INPUT,
    max_line_bytes: int = MAX_LINE,
    max_entries: int = MAX_LOG_ENTRIES,
    max_entry_bytes: int = MAX_ENTRY_BYTES,
    max_entry_lines: int = MAX_ENTRY_LINES,
    max_buckets: int = MAX_TIME_BUCKETS,
    max_bucket_bytes: int = MAX_RETAINED_BUCKET_BYTES,
    max_detect_lines: int = MAX_DETECT_SAMPLE_LINES,
    max_detect_bytes: int = MAX_DETECT_SAMPLE_BYTES,
    line_source: Iterable[tuple[str, str]] | None = None,
    stream: BinaryIO | None = None,
    budget: Budget | None = None,
    meta_out: dict[str, object] | None = None,
    preserve_safety: bool = False,
) -> dict[str, object]:
    """Streamingly compute structural, severity, timestamp, and HTTP status stats."""
    if group_by not in {None, "hour", "day"}:
        raise LogUsageError("Group-by option must be 'hour' or 'day'.")
    meta = meta_out if meta_out is not None else _default_meta()
    src = _stream_source_lines(
        path,
        line_source=line_source,
        stream=stream,
        max_input_bytes=max_input_bytes,
        max_line_bytes=max_line_bytes,
        budget=budget,
        meta=meta,
        preserve_safety=preserve_safety,
    )
    total = 0
    parsed_entries = 0
    unrecognized = 0
    malformed = 0
    multiline_entries = 0
    length_sum = 0
    length_max = 0
    counts: Counter[str] = Counter()
    status_counts: Counter[int] = Counter()
    class_counts: Counter[str] = Counter()
    ts_acc = _TimestampStats(max_buckets=max_buckets, max_bucket_bytes=max_bucket_bytes)

    for entry in _iter_logical_entries(
        src,
        fmt,
        max_entries=max_entries,
        max_entry_bytes=max_entry_bytes,
        max_entry_lines=max_entry_lines,
        max_detect_lines=max_detect_lines,
        max_detect_bytes=max_detect_bytes,
        meta=meta,
        budget=budget,
    ):
        total += 1
        counts[entry.level] += 1
        mlen = len(entry.message)
        length_sum += mlen
        if mlen > length_max:
            length_max = mlen
        if entry.malformed:
            malformed += 1
        elif entry.recognized:
            parsed_entries += 1
        else:
            unrecognized += 1
        if entry.continuation:
            multiline_entries += 1
        if entry.http_status is not None:
            status_counts[entry.http_status] += 1
            class_counts[f"{entry.http_status // 100}xx"] += 1
        ts_acc.observe(entry.timestamp, group_by)

    selected = cast(LogFormat, meta["selected_format"])
    percentages = (
        {k: round(100.0 * v / total, 2) for k, v in sorted(counts.items())}
        if total
        else {}
    )
    ts_info = ts_acc.finalize(invalid_count=cast(int, meta["invalid_timestamps"]))
    return {
        "format": selected.value,
        "file_size": meta["file_size"],
        "encoding": meta["encoding"],
        "has_bom": meta["has_bom"],
        "physical_lines": meta["physical_lines"],
        "logical_entries": total,
        "parsed_entries": parsed_entries,
        "unrecognized_entries": unrecognized,
        "malformed_entries": malformed,
        "multiline_entries": multiline_entries,
        "continuation_lines": meta["continuation_lines"],
        "severity": dict(sorted(counts.items())),
        "severity_percentages": percentages,
        "unknown_count": counts["UNKNOWN"],
        "average_message_length": (length_sum / total if total else None),
        "max_message_length": length_max if total else None,
        "timestamps": ts_info["timestamps"],
        "aware_timestamps": ts_info["aware_timestamps"],
        "naive_timestamps": ts_info["naive_timestamps"],
        "missing_timestamps": ts_info["missing_timestamps"],
        "invalid_timestamps": ts_info["invalid_timestamps"],
        "comparable_timestamp_group": ts_info["comparable_timestamp_group"],
        "first_timestamp": ts_info["first_timestamp"],
        "last_timestamp": ts_info["last_timestamp"],
        "duration_seconds": ts_info["duration_seconds"],
        "buckets": ts_info["buckets"],
        "http_status_counts": {str(k): v for k, v in sorted(status_counts.items())},
        "http_status_classes": dict(sorted(class_counts.items())),
    }


def search_log(
    path: str | Path,
    query: str,
    fmt: LogFormat = LogFormat.AUTO,
    ignore_case: bool = False,
    context: int = 0,
    limit: int = DEFAULT_PREVIEW_LIMIT,
    levels: tuple[str, ...] = (),
    *,
    max_input_bytes: int = MAX_INPUT,
    max_line_bytes: int = MAX_LINE,
    max_entries: int = MAX_LOG_ENTRIES,
    max_entry_bytes: int = MAX_ENTRY_BYTES,
    max_entry_lines: int = MAX_ENTRY_LINES,
    max_query_len: int = MAX_QUERY_LENGTH,
    max_preview_bytes: int = MAX_RETAINED_PREVIEW_BYTES,
    max_detect_lines: int = MAX_DETECT_SAMPLE_LINES,
    max_detect_bytes: int = MAX_DETECT_SAMPLE_BYTES,
    line_source: Iterable[tuple[str, str]] | None = None,
    stream: BinaryIO | None = None,
    budget: Budget | None = None,
    meta_out: dict[str, object] | None = None,
    preserve_safety: bool = False,
) -> dict[str, object]:
    """Streamingly search physical lines literally with bounded context windows."""
    if not query:
        raise LogUsageError("Search query cannot be empty.")
    if len(query) > max_query_len:
        raise LogLimitError(
            f"Search query exceeds maximum length limit ({max_query_len} chars)."
        )
    if isinstance(context, bool) or not (0 <= context <= MAX_SEARCH_CONTEXT):
        raise LogUsageError(
            f"Search context must be between 0 and {MAX_SEARCH_CONTEXT} lines."
        )
    if isinstance(limit, bool) or not (0 <= limit <= MAX_RESULTS):
        raise LogUsageError(f"Result limit must be between 0 and {MAX_RESULTS}.")
    norm_levels = normalize_levels(levels) if levels else ()

    meta = meta_out if meta_out is not None else _default_meta()
    src = _stream_source_lines(
        path,
        line_source=line_source,
        stream=stream,
        max_input_bytes=max_input_bytes,
        max_line_bytes=max_line_bytes,
        budget=budget,
        meta=meta,
        preserve_safety=preserve_safety,
    )
    needle = query.casefold() if ignore_case else query
    before_ring: deque[tuple[int, str]] = deque(maxlen=context)
    pending_after = 0
    last_emitted_ln = 0
    result_lines: list[SearchLine] = []
    retained_bytes = 0
    bytes_capped = False
    total_matches = 0
    retained_match_count = 0

    entry_count = 0
    cur_level = "UNKNOWN"
    cur_recognized = False
    cur_malformed = False
    cur_entry_lines = 0
    cur_entry_bytes = 0

    for ln, line, eol in _iter_stream_prepared(
        src,
        fmt,
        max_detect_lines=max_detect_lines,
        max_detect_bytes=max_detect_bytes,
        meta=meta,
        budget=budget,
    ):
        line_bytes = len((line + eol).encode("utf-8"))
        if entry_count > 0 and _is_continuation(
            line,
            recognized=cur_recognized,
            malformed=cur_malformed,
            level=cur_level,
        ):
            cur_entry_lines += 1
            cur_entry_bytes += line_bytes
            if cur_entry_lines > max_entry_lines:
                raise LogLimitError(
                    "Logical multiline entry exceeds maximum physical line bound "
                    f"({max_entry_lines} lines)."
                )
            if cur_entry_bytes > max_entry_bytes:
                raise LogLimitError(
                    "Logical multiline entry exceeds maximum byte limit "
                    f"({max_entry_bytes} bytes)."
                )
        else:
            entry_count += 1
            if entry_count > max_entries:
                raise LogLimitError(
                    f"Log entry count exceeds maximum bound ({max_entries} entries)."
                )
            if line_bytes > max_entry_bytes:
                raise LogLimitError(
                    "Logical entry exceeds maximum byte limit "
                    f"({max_entry_bytes} bytes)."
                )
            selected = cast(LogFormat, meta["selected_format"])
            parsed_entry, _ = _parse_line(line, line + eol, ln, selected)
            cur_level = parsed_entry.level
            cur_recognized = parsed_entry.recognized
            cur_malformed = parsed_entry.malformed
            cur_entry_lines = 1
            cur_entry_bytes = line_bytes

        allowed_level = not norm_levels or cur_level in norm_levels
        haystack = line.casefold() if ignore_case else line
        is_hit = allowed_level and (needle in haystack)

        if is_hit:
            total_matches += 1
            if retained_match_count < limit and not bytes_capped:
                for b_ln, b_text in before_ring:
                    if b_ln <= last_emitted_ln:
                        continue
                    cost = len(b_text.encode("utf-8"))
                    if result_lines and retained_bytes + cost > max_preview_bytes:
                        bytes_capped = True
                        break
                    result_lines.append(SearchLine(b_ln, b_text, is_match=False))
                    retained_bytes += cost
                    last_emitted_ln = b_ln
                if not bytes_capped:
                    cost = len(line.encode("utf-8"))
                    if result_lines and retained_bytes + cost > max_preview_bytes:
                        bytes_capped = True
                    else:
                        result_lines.append(SearchLine(ln, line, is_match=True))
                        retained_bytes += cost
                        last_emitted_ln = ln
                        retained_match_count += 1
                        pending_after = context
        elif pending_after > 0 and not bytes_capped:
            cost = len(line.encode("utf-8"))
            if result_lines and retained_bytes + cost > max_preview_bytes:
                bytes_capped = True
            else:
                result_lines.append(SearchLine(ln, line, is_match=False))
                retained_bytes += cost
                last_emitted_ln = ln
                pending_after -= 1

        if context > 0:
            before_ring.append((ln, line))

    selected_fmt = cast(LogFormat, meta["selected_format"])
    context_count = sum(1 for item in result_lines if not item.is_match)
    return {
        "format": selected_fmt.value,
        "file_size": meta["file_size"],
        "matched": total_matches,
        "returned": retained_match_count,
        "truncated": total_matches > retained_match_count,
        "preview_bytes_truncated": bytes_capped,
        "context": context,
        "context_lines_returned": context_count,
        "matches": tuple(result_lines),
    }
