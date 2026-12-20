"""Offline developer debugging helpers with bounded, redacted diagnostics."""

# Dynamic payloads are deliberately JSON-shaped and all untrusted text is bounded.
# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false, reportArgumentType=false, reportUnknownMemberType=false, reportAttributeAccessIssue=false, reportGeneralTypeIssues=false
from __future__ import annotations

import base64
import json
import multiprocessing
import re
import time
import urllib.parse
from collections import Counter
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ustaad.core.contracts import CommandResult, ExecutionContext, Finding
from ustaad.core.protection import sanitize_diagnostic_text
from ustaad.utilities.files._report import validate_new_output
from ustaad.utilities.text._common import (
    execute_safe_write,
    read_input_safe,
    validate_input_path,
    validate_output_path,
)

MAX_INPUT = 1_048_576
MAX_MATCHES = 1_000
SENSITIVE = re.compile(
    r"(?i)(token|secret|password|passwd|authorization|cookie|api[_-]?key|private[_-]?key|access[_-]?token)"
)


def _fail(
    ctx: ExecutionContext, kind: str, message: str, *, finding: bool = False
) -> CommandResult:
    return _result(
        ctx, message, {"complete": False}, (Finding(kind, "error"),) if finding else ()
    )


def _result(
    ctx: ExecutionContext,
    message: str,
    data: dict[str, object],
    findings: tuple[Finding, ...] = (),
) -> CommandResult:
    return CommandResult(
        ctx.command_id,
        message=message,
        data=tuple(data.items()),
        findings=findings,
        summary_items=tuple(
            (k, str(v)) for k, v in data.items() if isinstance(v, (str, int, bool))
        ),
    )


def _source(
    ctx: ExecutionContext,
    value: str | None,
    input_path: str | None,
    stdin_text: str | None,
    label: str = "input",
) -> tuple[str, str]:
    if stdin_text is not None:
        if len(stdin_text.encode()) > min(MAX_INPUT, ctx.budget.limits.input_bytes):
            raise ValueError("input limit exceeded")
        return stdin_text, "stdin"
    if value is not None:
        if len(value.encode()) > MAX_INPUT:
            raise ValueError("input limit exceeded")
        return value, "argument"
    if input_path:
        facts = validate_input_path(input_path, ctx, label=label)
        raw = read_input_safe(facts, ctx, label=label)
        return raw.decode("utf-8-sig"), str(facts.path)
    raise ValueError("an argument, input file, or stdin is required")


def _safe_value(value: object, name: str = "") -> object:
    if SENSITIVE.search(name):
        return "[redacted]"
    if isinstance(value, str):
        return sanitize_diagnostic_text(value, max_chars=256)
    return value


def run_jwt(
    ctx: ExecutionContext,
    target: str = "",
    token: str | None = None,
    input_path: str | None = None,
    stdin_text: str | None = None,
    **_: object,
) -> CommandResult:
    try:
        raw, source = _source(
            ctx,
            token or (target if target else None),
            input_path,
            stdin_text,
            "JWT input",
        )
        parts = raw.strip().split(".")
        if len(parts) != 3:
            return _fail(
                ctx,
                "malformed-jwt",
                "JWT must contain three compact segments.",
                finding=True,
            )

        def decode(segment: str) -> object:
            if not re.fullmatch(r"[A-Za-z0-9_-]+", segment):
                raise ValueError("invalid base64url segment")
            return json.loads(
                base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))
            )

        header, claims = decode(parts[0]), decode(parts[1])
        if not isinstance(header, dict) or not isinstance(claims, dict):
            raise ValueError("JWT header and claims must be objects")
        safe_claims = {str(k): _safe_value(v, str(k)) for k, v in claims.items()}
        return _result(
            ctx,
            "JWT structure inspected; claims are unverified.",
            {
                "source": source,
                "segments": 3,
                "header": {str(k): _safe_value(v, str(k)) for k, v in header.items()},
                "algorithm": header.get("alg"),
                "claims_unverified": safe_claims,
                "issuer": _safe_value(claims.get("iss"), "iss"),
                "audience": _safe_value(claims.get("aud"), "aud"),
                "expiration": claims.get("exp"),
                "issued_at": claims.get("iat"),
                "not_before": claims.get("nbf"),
                "signature_present": bool(parts[2]),
                "signature_verified": False,
            },
        )
    except Exception:
        return _fail(
            ctx, "malformed-jwt", "JWT could not be decoded safely.", finding=True
        )


def _regex_worker(
    pattern: str, text: str, flags: int, replacement: str | None, queue: Any
) -> None:
    try:
        compiled = re.compile(pattern, flags)
        matches = []
        for match in compiled.finditer(text):
            if len(matches) >= MAX_MATCHES:
                break
            matches.append(
                {
                    "start": match.start(),
                    "end": match.end(),
                    "groups": [
                        {"start": match.start(i), "end": match.end(i)}
                        for i in range(1, compiled.groups + 1)
                    ],
                }
            )
        replacement_preview = (
            compiled.sub(replacement, text, count=MAX_MATCHES)
            if replacement is not None
            else None
        )
        queue.put(
            {
                "matches": matches,
                "groups": compiled.groups,
                "replacement": replacement_preview,
            }
        )
    except Exception as exc:
        queue.put({"error": type(exc).__name__})


def run_regex(
    ctx: ExecutionContext,
    target: str = "",
    pattern: str = "",
    text: str | None = None,
    input_path: str | None = None,
    stdin_text: str | None = None,
    flags: str = "",
    replacement: str | None = None,
    timeout_ms: int = 2_000,
    **_: object,
) -> CommandResult:
    try:
        subject, source = _source(
            ctx,
            text or (target if target else None),
            input_path,
            stdin_text,
            "regex input",
        )
        if len(pattern) > 16_384 or len(subject) > MAX_INPUT:
            raise ValueError("regex input limit exceeded")
        flag_value = 0
        for flag in flags.lower().split(",") if flags else ():
            flag_value |= {"i": re.I, "m": re.M, "s": re.S, "x": re.X, "a": re.A}.get(
                flag.strip(), 0
            )
        if timeout_ms < 1 or timeout_ms > min(5_000, ctx.budget.limits.deadline_ms):
            raise ValueError("invalid regex timeout")
        worker_ctx = multiprocessing.get_context("spawn")
        queue = worker_ctx.Queue()
        process = worker_ctx.Process(
            target=_regex_worker,
            args=(pattern, subject, flag_value, replacement, queue),
        )
        process.start()
        startup_deadline = time.monotonic() + 2
        while not process.is_alive() and time.monotonic() < startup_deadline:
            time.sleep(0.005)
        process.join(timeout_ms / 1000)
        if process.is_alive():
            process.terminate()
            process.join(1)
            return _fail(
                ctx,
                "regex-timeout",
                "Regex execution timed out and was terminated.",
                finding=True,
            )
        if queue.empty():
            return _fail(
                ctx,
                "regex-failed",
                "Regex worker failed without a result.",
                finding=True,
            )
        result = queue.get()
        if "error" in result:
            return _fail(
                ctx, "invalid-regex", "Regex pattern is invalid.", finding=True
            )
        return _result(
            ctx,
            "Regex inspected.",
            {
                "source": source,
                "matches": result["matches"],
                "match_count": len(result["matches"]),
                "capture_groups": result["groups"],
                "replacement_preview": sanitize_diagnostic_text(result["replacement"])
                if result["replacement"] is not None
                else None,
                "timed_out": False,
            },
        )
    except Exception:
        return _fail(
            ctx,
            "regex-failed",
            "Regex inspection could not be completed.",
            finding=True,
        )


def run_url(
    ctx: ExecutionContext,
    target: str = "",
    url: str | None = None,
    input_path: str | None = None,
    stdin_text: str | None = None,
    **_: object,
) -> CommandResult:
    try:
        raw, source = _source(
            ctx,
            url or (target if target else None),
            input_path,
            stdin_text,
            "URL input",
        )
        if any(ord(ch) < 32 for ch in raw):
            raise ValueError("control character")
        parsed = urllib.parse.urlsplit(raw.strip())
        if not parsed.scheme and not parsed.path:
            raise ValueError("empty URL")
        pairs = urllib.parse.parse_qsl(
            parsed.query, keep_blank_values=True, strict_parsing=False
        )
        safe_query = [
            (
                key,
                "[redacted]"
                if SENSITIVE.search(key)
                else urllib.parse.unquote_plus(value),
            )
            for key, value in pairs
        ]
        return _result(
            ctx,
            "URL parsed offline.",
            {
                "source": source,
                "scheme": parsed.scheme,
                "username": "[redacted]" if parsed.username else None,
                "hostname": parsed.hostname,
                "port": parsed.port,
                "path": parsed.path,
                "query_parameters": safe_query,
                "fragment_present": bool(parsed.fragment),
                "percent_encoding": "%" in raw,
            },
        )
    except Exception:
        return _fail(
            ctx, "malformed-url", "URL could not be parsed safely.", finding=True
        )


def _parse_time(value: str, unit: str, timezone_name: str | None) -> datetime:
    if unit in {"seconds", "milliseconds"} or (
        unit == "auto" and re.fullmatch(r"-?\d+(?:\.\d+)?", value.strip())
    ):
        number = float(value)
        seconds = (
            number / 1000
            if unit == "milliseconds"
            or (unit == "auto" and abs(number) > 10_000_000_000)
            else number
        )
        return datetime.fromtimestamp(seconds, UTC)
    text = value.strip().replace("Z", "+00:00")
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        if not timezone_name:
            raise ValueError("naive timestamp requires timezone")
        parsed = parsed.replace(tzinfo=ZoneInfo(timezone_name))
    return parsed.astimezone(UTC)


def run_timestamp(
    ctx: ExecutionContext,
    target: str = "",
    value: str | None = None,
    unit: str = "auto",
    timezone_name: str | None = None,
    other: str | None = None,
    relative: bool = False,
    **_: object,
) -> CommandResult:
    try:
        raw = value or target
        if not raw:
            raise ValueError("timestamp required")
        parsed = _parse_time(raw, unit, timezone_name)
        data: dict[str, object] = {
            "input": "[redacted]" if False else raw[:64],
            "utc": parsed.isoformat(),
            "unix_seconds": parsed.timestamp(),
            "timezone": timezone_name or "UTC",
            "ambiguous_unit": unit == "auto"
            and raw.lstrip("-").isdigit()
            and abs(float(raw)) <= 10_000_000_000,
        }
        if other:
            other_dt = _parse_time(other, unit, timezone_name)
            data["difference_seconds"] = parsed.timestamp() - other_dt.timestamp()
        if relative:
            data["relative_seconds"] = (
                datetime.now(UTC).timestamp() - parsed.timestamp()
            )
        return _result(ctx, "Timestamp converted offline.", data)
    except ZoneInfoNotFoundError:
        return _fail(
            ctx,
            "timezone-unavailable",
            "Requested timezone data is unavailable.",
            finding=True,
        )
    except Exception:
        return _fail(
            ctx,
            "invalid-timestamp",
            "Timestamp could not be interpreted safely.",
            finding=True,
        )


def _decode_encoding(value: str, encoding: str, strict: bool) -> bytes:
    if encoding == "base64":
        return base64.b64decode(value, validate=strict)
    if encoding == "base64url":
        return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    if encoding == "hex":
        return bytes.fromhex(value)
    if encoding == "url":
        return urllib.parse.unquote_to_bytes(value)
    raise ValueError("unsupported encoding")


def _encode_bytes(raw: bytes, encoding: str) -> str:
    if encoding == "base64":
        return base64.b64encode(raw).decode()
    if encoding == "base64url":
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")
    if encoding == "hex":
        return raw.hex()
    if encoding == "url":
        return urllib.parse.quote_from_bytes(raw, safe="")
    raise ValueError("unsupported encoding")


def run_encode(
    ctx: ExecutionContext,
    target: str = "",
    value: str | None = None,
    input_path: str | None = None,
    stdin_text: str | None = None,
    encoding: str = "base64",
    operation: str = "encode",
    output: str | None = None,
    preview: bool = False,
    strict: bool = True,
    **_: object,
) -> CommandResult:
    try:
        rendered = b""
        if operation == "encode" and input_path:
            facts = validate_input_path(input_path, ctx, label="encoding input")
            raw = read_input_safe(facts, ctx, label="encoding input")
            source = str(facts.path)
        elif operation == "encode":
            text, source = _source(
                ctx,
                value or (target if target else None),
                None,
                stdin_text,
                "encoding input",
            )
            raw = text.encode()
            rendered = _encode_bytes(raw, encoding).encode()
        else:
            text, source = _source(
                ctx,
                value or (target if target else None),
                input_path,
                stdin_text,
                "encoding input",
            )
            rendered = _decode_encoding(text.strip(), encoding, strict)
        if output:
            if input_path:
                facts = validate_output_path(
                    output,
                    ctx,
                    validate_input_path(input_path, ctx, label="encoding input"),
                )
            else:
                facts = validate_new_output(output, ".", ctx)
            return execute_safe_write(
                ctx,
                facts,
                rendered,
                dry_run=preview,
                summary_items=(("Bytes", str(len(rendered))),),
                message_dry_run="Encoding preview complete.",
                message_success="Encoding output written.",
                data=(
                    ("encoding", encoding),
                    ("operation", operation),
                    ("bytes", len(rendered)),
                    ("source", source),
                ),
            )
        return _result(
            ctx,
            "Encoding operation complete.",
            {
                "encoding": encoding,
                "operation": operation,
                "source": source,
                "bytes": len(rendered),
                "text": rendered.decode(errors="replace")[:512]
                if operation == "encode" and source == "argument"
                else None,
                "binary_output": "use --output for binary-safe output"
                if operation == "decode"
                else None,
            },
        )
    except Exception:
        return _fail(
            ctx, "invalid-encoding", "Encoding operation failed safely.", finding=True
        )


def run_headers(
    ctx: ExecutionContext,
    target: str = "",
    value: str | None = None,
    input_path: str | None = None,
    stdin_text: str | None = None,
    **_: object,
) -> CommandResult:
    try:
        text, source = _source(
            ctx,
            value or (target if target else None),
            input_path,
            stdin_text,
            "headers input",
        )
        fields: list[tuple[str, str]] = []
        malformed: list[str] = []
        for line in text.replace("\r\n", "\n").split("\n"):
            if not line or (
                not fields
                and (
                    line.startswith("HTTP/") or re.match(r"^[A-Z]+\s+\S+\s+HTTP/", line)
                )
            ):
                continue
            if ":" not in line:
                malformed.append("malformed header line")
                continue
            name, field_value = line.split(":", 1)
            name = name.strip()
            field_value = field_value.strip()
            if not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", name):
                malformed.append("invalid header name")
                continue
            fields.append(
                (name, "[redacted]" if SENSITIVE.search(name) else field_value[:256])
            )
        counts = Counter(name.casefold() for name, _ in fields)
        duplicates = sorted(name for name, count in counts.items() if count > 1)
        names = {name.casefold() for name, _ in fields}
        security = {
            header: header in names
            for header in (
                "strict-transport-security",
                "content-security-policy",
                "x-content-type-options",
                "x-frame-options",
                "referrer-policy",
            )
        }
        return _result(
            ctx,
            "HTTP headers inspected offline.",
            {
                "source": source,
                "fields": fields,
                "duplicates": duplicates,
                "malformed": malformed,
                "content_type": next(
                    (v for n, v in fields if n.casefold() == "content-type"), None
                ),
                "cache_control": next(
                    (v for n, v in fields if n.casefold() == "cache-control"), None
                ),
                "cors": {
                    n: v
                    for n, v in fields
                    if n.casefold().startswith("access-control-")
                },
                "security_headers": security,
                "security_scope": (
                    "contextual diagnostics only; not comprehensive security validation"
                ),
            },
        )
    except Exception:
        return _fail(
            ctx,
            "malformed-headers",
            "HTTP headers could not be parsed safely.",
            finding=True,
        )
