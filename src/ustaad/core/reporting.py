"""Lifecycle resolution and bounded rendering. Labels must be opaque identifiers."""

from decimal import Decimal
from typing import BinaryIO, cast

from ustaad.core.json_codec import iterencode_json
from ustaad.exit_codes import ExitCode as Code

from .contracts import Cause, CommandResult
from .limits import Budget, Refused
from .protection import (
    RedactionPolicy,
    Unavailable,
    redact,
    sanitize_diagnostic_text,
)

STATUS = (
    "success",
    "validation_failed",
    "usage_error",
    "input_error",
    "refused",
    "external_failure",
    "partial",
)


def order(c: Cause) -> tuple[int, int, int, str]:
    return c.stage, c.ordinal, (4, 2, 3, 5, 6, 1, 130).index(c.code), c.kind


def resolve_exit(r: CommandResult) -> Code:
    if r.interrupted or any(c.code == 130 for c in r.errors):
        return Code.USER_INTERRUPTED
    failures = [c for c in r.errors if c.code != 1]
    if failures:
        if r.delivered or any(
            i.effects or i.state in ("committed", "uncertain", "read")
            for i in r.results
        ):
            return Code.PARTIAL_FAILURE
        return min(failures, key=order).code
    if r.errors or any(f.code == 1 for f in r.findings):
        return Code.VALIDATION_FAILURE
    return Code.SUCCESS


def status(r: CommandResult) -> str:
    code = resolve_exit(r)
    if code == 130:
        return "interrupted"
    return "preview" if r.preview and not code else STATUS[code]


DEFAULT_POLICY = RedactionPolicy()


def _json_value(value: object) -> object:
    if value is None or isinstance(value, (bool, int, float, Decimal, str)):
        return value
    if isinstance(value, (tuple, list)):
        seq = cast(list[object] | tuple[object, ...], value)
        return [_json_value(item) for item in seq]
    if isinstance(value, dict):
        return {
            str(k): _json_value(v) for k, v in cast(dict[object, object], value).items()
        }
    return str(value)


def envelope(
    r: CommandResult, policy: RedactionPolicy = DEFAULT_POLICY
) -> dict[str, object]:
    def label(value: str) -> str:
        safe = redact("kind", value, policy)
        if isinstance(safe, Unavailable):
            raise RuntimeError("diagnostic-unavailable")
        return safe

    def diagnostic_text(value: str) -> str:
        safe = sanitize_diagnostic_text(value, policy)
        if isinstance(safe, Unavailable):
            raise RuntimeError("diagnostic-unavailable")
        return safe

    payload: dict[str, object] = dict(
        schema_version="1.0",
        command_id=label(r.command_id) if r.command_id else None,
        status=status(r),
        exit_code=int(resolve_exit(r)),
        summary=status(r).replace("_", " "),
        results=[
            dict(
                item=label(i.item),
                state=i.state,
                effects=[label(e) for e in i.effects],
            )
            for i in sorted(r.results, key=lambda x: x.ordinal)
        ],
        findings=[
            dict(
                severity=f.severity,
                kind=label(f.kind),
                item=label(f.item) if f.item else None,
                code=f.code,
            )
            for f in sorted(
                r.findings,
                key=lambda x: (x.item or "", x.kind, x.severity, x.code or 0),
            )
        ],
        warnings=[diagnostic_text(w) for w in sorted(r.warnings)],
        errors=[
            dict(code=c.code, kind=label(c.kind), stage=c.stage, item=c.ordinal)
            for c in sorted(r.errors, key=order)
        ],
        skipped=[
            dict(item=diagnostic_text(item), reason=label(reason))
            for item, reason in sorted(r.skipped)
        ],
        limitations=[diagnostic_text(w) for w in sorted(r.limitations)],
    )
    if r.data:
        payload["data"] = {str(k): _json_value(v) for k, v in r.data}
    return payload


def encode(
    r: CommandResult, budget: Budget, policy: RedactionPolicy = DEFAULT_POLICY
) -> bytes:
    budget.charge("findings", len(r.findings) + len(r.errors))
    data = bytearray()
    for chunk in iterencode_json(envelope(r, policy)):
        b = chunk.encode()
        budget.charge("output_bytes", len(b))
        data.extend(b)
    budget.charge("output_bytes", 1)
    return bytes(data) + b"\n"


def render_plain(r: CommandResult) -> str:
    from ustaad.presentation.results import render_result_text

    return render_result_text(r) + "\n"


def deliver(
    data: bytes,
    sink: BinaryIO,
    *,
    raw: bool = False,
    progress: bool = False,
    file: bool = False,
) -> Code:
    if raw and sink.isatty():
        raise Refused("raw terminal")
    pos = 0
    try:
        while pos < len(data):
            count = sink.write(data[pos:])
            if not count:
                raise OSError
            pos += count
        sink.flush()
    except OSError:
        if pos or progress:
            return Code.PARTIAL_FAILURE
        return Code.INPUT_ERROR if file else Code.EXTERNAL_FAILURE
    return Code.SUCCESS
