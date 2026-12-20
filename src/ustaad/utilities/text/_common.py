"""Shared, framework-independent text utility helpers and safety wrappers."""

from __future__ import annotations

import codecs
import os
import re
from collections.abc import Callable, Iterator, Sequence
from dataclasses import replace
from pathlib import Path
from typing import BinaryIO

from ustaad.core import Effect, Mode
from ustaad.core.contracts import (
    Cause,
    CommandResult,
    ExecutionContext,
    Grants,
    Outcome,
)
from ustaad.core.files import create_new, create_new_stream
from ustaad.core.limits import Budget, Refused
from ustaad.core.paths import (
    PathFacts,
    directory,
    identity,
    inspect_path,
    linked,
    local,
    matches_target,
)
from ustaad.core.policy import Plan, authorize
from ustaad.core.reporting import resolve_exit
from ustaad.exit_codes import ExitCode

UTF8_BOM = b"\xef\xbb\xbf"
_LINE_RE = re.compile(r"([^\r\n]*)(\r\n|\n|\r|$)")
_EOL_BYTES_RE = re.compile(rb"\r\n|[\r\n]")


class TextCommandFailure(Exception):
    """Domain failure mapped to an approved Ustaad exit code."""

    def __init__(
        self,
        code: ExitCode,
        kind: str,
        message: str,
        note: str | None = None,
    ) -> None:
        super().__init__(kind)
        self.code = code
        self.kind = kind
        self.message = message
        self.note = note


def format_byte_size(num_bytes: int) -> str:
    """Format byte counts concisely for terminal summary tables."""
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes / (1024 * 1024):.1f} MB"


def clean_interactive_path(raw: str) -> str:
    """Strip outer whitespace and matching Explorer quotation marks."""
    cleaned = raw.strip()
    if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in {'"', "'"}:
        return cleaned[1:-1]
    return cleaned


def split_lines(text: str) -> list[tuple[str, str]]:
    """Split text into ``(content, line_ending)`` pairs without altering newlines."""
    lines: list[tuple[str, str]] = []
    length = len(text)
    for match in _LINE_RE.finditer(text):
        if match.start() == length:
            break
        lines.append((match.group(1), match.group(2)))
        if match.end() == length:
            break
    return lines


def decode_strict_utf8(raw: bytes, *, label: str = "Input file") -> tuple[str, bool]:
    """Decode strict UTF-8 (preserving optional BOM) and reject binary NUL bytes."""
    has_bom = raw.startswith(UTF8_BOM)
    payload = raw[len(UTF8_BOM) :] if has_bom else raw
    if b"\x00" in payload:
        raise TextCommandFailure(
            ExitCode.INPUT_ERROR,
            "binary-input",
            f"Binary input is not supported ({label}).",
        )
    try:
        return payload.decode("utf-8", errors="strict"), has_bom
    except UnicodeDecodeError:
        raise TextCommandFailure(
            ExitCode.INPUT_ERROR,
            "invalid-encoding",
            f"{label} is not valid UTF-8 text.",
        ) from None


def encode_utf8_with_bom(text: str, has_bom: bool) -> bytes:
    """Encode text as UTF-8, re-attaching the UTF-8 BOM when ``has_bom`` is True."""
    return (UTF8_BOM if has_bom else b"") + text.encode("utf-8")


def resolve_user_path(raw: str, cwd: Path) -> Path:
    """Resolve a user-supplied path relative to ``cwd`` and validate its spelling."""
    if not raw or not raw.strip():
        raise TextCommandFailure(
            ExitCode.USAGE_ERROR,
            "missing-path",
            "File path cannot be empty.",
        )
    if "\x00" in raw:
        raise TextCommandFailure(
            ExitCode.SAFETY_REFUSAL,
            "unsafe-path",
            "Path contains unsafe control characters.",
        )
    candidate = Path(raw)
    if not candidate.is_absolute() and candidate.anchor:
        raise TextCommandFailure(
            ExitCode.SAFETY_REFUSAL,
            "unsafe-path",
            "Ambiguous drive-relative or rooted path is not allowed.",
        )
    resolved = candidate if candidate.is_absolute() else cwd / candidate
    try:
        local(resolved)
    except Refused:
        raise TextCommandFailure(
            ExitCode.SAFETY_REFUSAL,
            "unsafe-path",
            "Path spelling is unsafe or uses a reserved system name.",
        ) from None
    return resolved


def scope_root(ctx: ExecutionContext, target: Path) -> Path:
    """Return authorized scope root for ``target`` without widening root/home."""
    if (
        ctx.root != ctx.root.parent
        and ctx.root != Path.home()
        and target.is_relative_to(ctx.root)
    ):
        return ctx.root
    return target.parent


def map_refused(exc: Refused) -> TextCommandFailure:
    """Convert a core ``Refused`` exception into a structured command failure."""
    reason = str(exc)
    if reason in {
        "input_bytes",
        "output_bytes",
        "temporary_bytes",
        "files",
        "findings",
        "deadline",
    }:
        return TextCommandFailure(
            ExitCode.SAFETY_REFUSAL,
            "limit-exceeded",
            "Resource limit exceeded while processing file.",
        )
    return TextCommandFailure(
        ExitCode.SAFETY_REFUSAL,
        "unsafe-path",
        "Path is protected or uses an unsupported link or filesystem object.",
    )


def validate_input_path(
    raw: str, ctx: ExecutionContext, *, label: str = "Input file"
) -> PathFacts:
    """Inspect and verify an existing, safe regular input file."""
    candidate = resolve_user_path(raw, ctx.cwd)
    root = scope_root(ctx, candidate)
    lower_label = label.lower()
    try:
        return inspect_path(root, candidate, ctx.budget, missing=False, content=False)
    except FileNotFoundError:
        raise TextCommandFailure(
            ExitCode.INPUT_ERROR,
            "missing-input",
            f"{label} does not exist.",
        ) from None
    except PermissionError:
        raise TextCommandFailure(
            ExitCode.INPUT_ERROR,
            "permission-denied",
            f"Permission denied reading {lower_label}.",
        ) from None
    except OSError:
        raise TextCommandFailure(
            ExitCode.INPUT_ERROR,
            "io-error",
            f"Unable to inspect {lower_label}.",
        ) from None
    except Refused as exc:
        raise map_refused(exc) from None


def validate_output_path(
    raw: str, ctx: ExecutionContext, input_facts: PathFacts
) -> PathFacts:
    """Inspect and verify a non-existing, writable, safe output destination."""
    candidate = resolve_user_path(raw, ctx.cwd)
    if os.path.normcase(str(candidate)) == os.path.normcase(str(input_facts.path)):
        raise TextCommandFailure(
            ExitCode.SAFETY_REFUSAL,
            "same-input-output",
            "Input and output paths must be different.",
        )
    if any(candidate.is_relative_to(path) for path in ctx.protected):
        raise TextCommandFailure(
            ExitCode.SAFETY_REFUSAL,
            "unsafe-path",
            "Output path targets a protected configuration or state location.",
        )
    root = scope_root(ctx, candidate)
    try:
        facts = inspect_path(root, candidate, ctx.budget, missing=True, content=False)
    except FileNotFoundError:
        raise TextCommandFailure(
            ExitCode.INPUT_ERROR,
            "missing-output-parent",
            "Output parent directory does not exist.",
        ) from None
    except PermissionError:
        raise TextCommandFailure(
            ExitCode.INPUT_ERROR,
            "permission-denied",
            "Permission denied accessing output destination.",
        ) from None
    except OSError:
        raise TextCommandFailure(
            ExitCode.INPUT_ERROR,
            "io-error",
            "Unable to inspect output destination.",
        ) from None
    except Refused as exc:
        raise map_refused(exc) from None

    if facts.object_id is not None:
        if facts.object_id == input_facts.object_id:
            raise TextCommandFailure(
                ExitCode.SAFETY_REFUSAL,
                "same-input-output",
                "Input and output refer to the same file.",
            )
        raise TextCommandFailure(
            ExitCode.SAFETY_REFUSAL,
            "output-exists",
            "Output file already exists. Refusing to overwrite.",
        )
    if not os.access(candidate.parent, os.W_OK | os.X_OK):
        raise TextCommandFailure(
            ExitCode.INPUT_ERROR,
            "permission-denied",
            "Output parent directory is not writable.",
        )
    return facts


def preflight_input_path(
    raw: str,
    cwd: Path,
    *,
    command_id: str = "text.normalize",
    label: str = "Input file",
) -> tuple[Path | None, str | None]:
    """Validate an interactive input path without mutating anything."""
    ctx = ExecutionContext(command_id, cwd, cwd, Mode.INSPECT)
    try:
        facts = validate_input_path(raw, ctx, label=label)
    except TextCommandFailure as failure:
        return None, failure.message
    return facts.path, None


def preflight_output_path(
    raw: str,
    input_raw: str,
    cwd: Path,
    *,
    command_id: str = "text.normalize",
) -> tuple[Path | None, str | None]:
    """Validate an interactive output path against the selected input path."""
    ctx = ExecutionContext(command_id, cwd, cwd, Mode.INSPECT)
    try:
        input_facts = validate_input_path(input_raw, ctx)
        output_facts = validate_output_path(raw, ctx, input_facts)
    except TextCommandFailure as failure:
        return None, failure.message
    return output_facts.path, None


def stream_utf8_lines(
    stream: BinaryIO,
    *,
    max_input_bytes: int | None = None,
    max_line_bytes: int = 262_144,
    chunk_size: int = 65_536,
    budget: Budget | None = None,
    label: str = "Input file",
    meta_out: dict[str, object] | None = None,
) -> Iterator[tuple[str, str]]:
    """Incrementally decode strict UTF-8 physical lines in bounded binary chunks."""
    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive")
    decoder = codecs.getincrementaldecoder("utf-8")(errors="strict")
    total_bytes = 0
    bom_buf = bytearray()
    bom_resolved = False
    has_bom = False
    cur_line_bytes = 0
    line_num = 1
    prev_cr = False
    text_buf = ""

    def _emit_ready(buf: str, *, at_eof: bool) -> tuple[list[tuple[str, str]], str]:
        emitted: list[tuple[str, str]] = []
        scan = 0
        n = len(buf)
        while scan < n:
            cr = buf.find("\r", scan)
            lf = buf.find("\n", scan)
            if cr == -1 and lf == -1:
                break
            idx = cr if (lf == -1 or (cr != -1 and cr < lf)) else lf
            if buf[idx] == "\r":
                if idx + 1 >= n:
                    if not at_eof:
                        break
                    emitted.append((buf[scan:idx], "\r"))
                    scan = idx + 1
                elif buf[idx + 1] == "\n":
                    emitted.append((buf[scan:idx], "\r\n"))
                    scan = idx + 2
                else:
                    emitted.append((buf[scan:idx], "\r"))
                    scan = idx + 1
            else:
                emitted.append((buf[scan:idx], "\n"))
                scan = idx + 1
        return emitted, buf[scan:] if scan else buf

    def _feed_payload(data: bytes) -> str:
        nonlocal cur_line_bytes, line_num, prev_cr
        if not data:
            return ""
        pos = 0
        if prev_cr and data.startswith(b"\n"):
            pos = 1
            prev_cr = False
        for m in _EOL_BYTES_RE.finditer(data, pos):
            cur_line_bytes += m.start() - pos
            if cur_line_bytes > max_line_bytes:
                raise TextCommandFailure(
                    ExitCode.SAFETY_REFUSAL,
                    "limit-exceeded",
                    f"Physical line {line_num} exceeds line byte limit "
                    f"({max_line_bytes} bytes).",
                )
            cur_line_bytes = 0
            line_num += 1
            pos = m.end()
        cur_line_bytes += len(data) - pos
        if cur_line_bytes > max_line_bytes:
            raise TextCommandFailure(
                ExitCode.SAFETY_REFUSAL,
                "limit-exceeded",
                f"Physical line {line_num} exceeds line byte limit "
                f"({max_line_bytes} bytes).",
            )
        prev_cr = data.endswith(b"\r")
        try:
            return decoder.decode(data, final=False)
        except UnicodeDecodeError:
            raise TextCommandFailure(
                ExitCode.INPUT_ERROR,
                "invalid-encoding",
                f"{label} is not valid UTF-8 text.",
            ) from None

    while True:
        if budget is not None:
            budget.checkpoint()
        chunk = stream.read(chunk_size)
        if not chunk:
            break
        total_bytes += len(chunk)
        if max_input_bytes is not None and total_bytes > max_input_bytes:
            raise TextCommandFailure(
                ExitCode.SAFETY_REFUSAL,
                "limit-exceeded",
                f"{label} exceeds maximum file size limit ({max_input_bytes} bytes).",
            )
        if budget is not None:
            budget.charge("input_bytes", len(chunk))
        if b"\x00" in chunk:
            raise TextCommandFailure(
                ExitCode.INPUT_ERROR,
                "binary-input",
                f"Binary input is not supported ({label}).",
            )
        payload: bytes
        if not bom_resolved:
            bom_buf.extend(chunk)
            if len(bom_buf) < len(UTF8_BOM):
                continue
            bom_resolved = True
            has_bom = bytes(bom_buf[: len(UTF8_BOM)]) == UTF8_BOM
            if meta_out is not None:
                meta_out["has_bom"] = has_bom
                meta_out["encoding"] = "utf-8-bom" if has_bom else "utf-8"
            payload = bytes(bom_buf[len(UTF8_BOM) :]) if has_bom else bytes(bom_buf)
            bom_buf.clear()
        else:
            payload = chunk
        text_buf += _feed_payload(payload)
        ready, text_buf = _emit_ready(text_buf, at_eof=False)
        for pair in ready:
            if budget is not None:
                budget.checkpoint()
            yield pair

    if not bom_resolved:
        has_bom = False
        if meta_out is not None:
            meta_out["has_bom"] = False
            meta_out["encoding"] = "utf-8"
        if bom_buf:
            text_buf += _feed_payload(bytes(bom_buf))
            bom_buf.clear()
    try:
        text_buf += decoder.decode(b"", final=True)
    except UnicodeDecodeError:
        raise TextCommandFailure(
            ExitCode.INPUT_ERROR,
            "invalid-encoding",
            f"{label} is not valid UTF-8 text.",
        ) from None
    ready, tail = _emit_ready(text_buf, at_eof=True)
    if meta_out is not None:
        meta_out["file_size"] = total_bytes
        meta_out["has_bom"] = has_bom
        meta_out["encoding"] = "utf-8-bom" if has_bom else "utf-8"
    for pair in ready:
        yield pair
    if tail:
        yield (tail, "")


def iter_input_lines_safe(
    input_facts: PathFacts,
    ctx: ExecutionContext,
    *,
    max_input_bytes: int,
    max_line_bytes: int = 262_144,
    chunk_size: int = 65_536,
    label: str = "input file",
    meta_out: dict[str, object] | None = None,
) -> Iterator[tuple[str, str]]:
    """Stream validated regular file lines with budget, auth, and TOCTOU checks."""
    ctx.budget.checkpoint()
    effective_limit = min(max_input_bytes, ctx.budget.limits.input_bytes)
    if input_facts.size > effective_limit:
        raise TextCommandFailure(
            ExitCode.SAFETY_REFUSAL,
            "limit-exceeded",
            f"{label.capitalize()} exceeds maximum file size limit "
            f"({effective_limit} bytes).",
        )
    if ctx.mode == Mode.EXECUTE:
        read_ctx = replace(ctx, root=scope_root(ctx, input_facts.path))
        authorize(read_ctx, Plan(Effect.READ, input_facts.path))
    elif Effect.READ not in ctx.grants.effects or not any(
        matches_target(input_facts.path, p) for p in ctx.grants.targets
    ):
        raise Refused("grant")

    cap_label = label.capitalize()
    try:
        with input_facts.path.open("rb") as stream:
            if identity(os.fstat(stream.fileno())) != input_facts.object_id:
                raise Refused("changed")
            yield from stream_utf8_lines(
                stream,
                max_input_bytes=effective_limit,
                max_line_bytes=max_line_bytes,
                chunk_size=chunk_size,
                budget=ctx.budget,
                label=cap_label,
                meta_out=meta_out,
            )
        after = input_facts.path.lstat()
    except PermissionError:
        raise TextCommandFailure(
            ExitCode.INPUT_ERROR,
            "permission-denied",
            f"Permission denied reading {label}.",
        ) from None
    except OSError:
        raise TextCommandFailure(
            ExitCode.INPUT_ERROR,
            "io-error",
            f"Failed while reading {label}.",
        ) from None
    except Refused as exc:
        raise map_refused(exc) from None

    if (
        identity(after) != input_facts.object_id
        or after.st_mtime_ns != input_facts.mtime
        or after.st_size != input_facts.size
        or linked(after)
        or after.st_nlink != 1
    ):
        raise TextCommandFailure(
            ExitCode.SAFETY_REFUSAL,
            "unsafe-path",
            f"{cap_label} changed during reading.",
        )


def read_input_safe(
    input_facts: PathFacts, ctx: ExecutionContext, *, label: str = "input file"
) -> bytes:
    """Read an inspected regular file with budget charges and TOCTOU checks."""
    ctx.budget.checkpoint()
    if input_facts.size > ctx.budget.limits.input_bytes:
        raise TextCommandFailure(
            ExitCode.SAFETY_REFUSAL,
            "limit-exceeded",
            f"{label.capitalize()} exceeds the configured input byte limit.",
        )
    if ctx.mode == Mode.EXECUTE:
        read_ctx = replace(ctx, root=scope_root(ctx, input_facts.path))
        authorize(read_ctx, Plan(Effect.READ, input_facts.path))
    elif Effect.READ not in ctx.grants.effects or not any(
        matches_target(input_facts.path, p) for p in ctx.grants.targets
    ):
        raise Refused("grant")

    chunks = bytearray()
    try:
        with input_facts.path.open("rb") as stream:
            if identity(os.fstat(stream.fileno())) != input_facts.object_id:
                raise Refused("changed")
            while chunk := stream.read(65536):
                ctx.budget.charge("input_bytes", len(chunk))
                chunks.extend(chunk)
        after = input_facts.path.lstat()
    except PermissionError:
        raise TextCommandFailure(
            ExitCode.INPUT_ERROR,
            "permission-denied",
            f"Permission denied reading {label}.",
        ) from None
    except OSError:
        raise TextCommandFailure(
            ExitCode.INPUT_ERROR,
            "io-error",
            f"Failed while reading {label}.",
        ) from None
    except Refused as exc:
        raise map_refused(exc) from None

    if (
        identity(after) != input_facts.object_id
        or after.st_mtime_ns != input_facts.mtime
        or after.st_size != input_facts.size
        or linked(after)
        or after.st_nlink != 1
    ):
        raise TextCommandFailure(
            ExitCode.SAFETY_REFUSAL,
            "unsafe-path",
            f"{label.capitalize()} changed during reading.",
        )
    return bytes(chunks)


def error_result(ctx: ExecutionContext, failure: TextCommandFailure) -> CommandResult:
    """Build a structured failure ``CommandResult`` from ``failure``."""
    notes = (failure.note,) if failure.note else ()
    return CommandResult(
        ctx.command_id,
        errors=(Cause(0, 0, failure.code, failure.kind),),
        message=failure.message,
        notes=notes,
    )


def execute_safe_write(
    ctx: ExecutionContext,
    output_facts: PathFacts,
    output_bytes: bytes,
    *,
    dry_run: bool,
    summary_items: tuple[tuple[str, str], ...],
    message_dry_run: str,
    message_success: str,
    notes: tuple[str, ...] = ("Original input file preserved.",),
    sections: tuple[tuple[str, tuple[str, ...]], ...] = (),
    data: tuple[tuple[str, object], ...] = (),
) -> CommandResult:
    """Perform either zero-write preview validation or exclusive output creation."""
    if dry_run or ctx.mode == Mode.PREVIEW:
        try:
            ctx.budget.charge("output_bytes", len(output_bytes))
            if directory(output_facts.path.parent) != output_facts.parents:
                raise Refused("parent changed")
            if output_facts.path.exists():
                raise Refused("collision")
        except Refused as exc:
            raise map_refused(exc) from None
        return CommandResult(
            ctx.command_id,
            results=(Outcome(0, "output", "planned"),),
            preview=True,
            message=message_dry_run,
            summary_items=summary_items,
            sections=sections,
            outputs=(str(output_facts.path),),
            notes=notes,
            data=data,
        )

    out_ctx = replace(ctx, root=scope_root(ctx, output_facts.path))
    permit = authorize(out_ctx, Plan(Effect.CREATE, output_facts.path))
    if permit is None:
        raise TextCommandFailure(
            ExitCode.SAFETY_REFUSAL,
            "unsafe-path",
            "Output creation is not authorized in current mode.",
        )
    create_res = create_new(
        permit, output_facts, output_bytes, private=True, conflict="abort"
    )
    return finalize_safe_write(
        ctx,
        output_facts,
        create_res,
        summary_items=summary_items,
        message_success=message_success,
        notes=notes,
        sections=sections,
        data=data,
    )


def finalize_safe_write(
    ctx: ExecutionContext,
    output_facts: PathFacts,
    create_res: CommandResult,
    *,
    summary_items: tuple[tuple[str, str], ...],
    message_success: str,
    notes: tuple[str, ...],
    sections: tuple[tuple[str, tuple[str, ...]], ...] = (),
    data: tuple[tuple[str, object], ...] = (),
) -> CommandResult:
    """Normalize ``create_new``/``create_new_stream`` outcomes for command results."""
    create_code = resolve_exit(create_res)
    if create_res.interrupted or create_code == ExitCode.USER_INTERRUPTED:
        return replace(
            create_res,
            command_id=ctx.command_id,
            message="Operation interrupted by user.",
        )
    if create_code != ExitCode.SUCCESS:
        msg = (
            "Safety check refused output file creation."
            if create_code == ExitCode.SAFETY_REFUSAL
            else "Failed to write output file."
        )
        return replace(create_res, command_id=ctx.command_id, message=msg)

    return CommandResult(
        ctx.command_id,
        results=(Outcome(0, "output", "committed", ("created",)),),
        message=message_success,
        summary_items=summary_items,
        sections=sections,
        outputs=(str(output_facts.path),),
        notes=notes,
        data=data,
    )


def execute_safe_write_stream(
    ctx: ExecutionContext,
    output_facts: PathFacts,
    writer: Callable[[BinaryIO], bytes],
    *,
    summary_items_fn: Callable[[], tuple[tuple[str, str], ...]],
    message_success: str,
    notes: tuple[str, ...] = ("Original input file preserved.",),
    sections_fn: Callable[[], tuple[tuple[str, tuple[str, ...]], ...]] | None = None,
    data_fn: Callable[[], tuple[tuple[str, object], ...]] | None = None,
) -> CommandResult:
    """Execute exclusive streaming output creation via shared ``create_new_stream``."""
    out_ctx = replace(ctx, root=scope_root(ctx, output_facts.path))
    permit = authorize(out_ctx, Plan(Effect.CREATE, output_facts.path))
    if permit is None:
        raise TextCommandFailure(
            ExitCode.SAFETY_REFUSAL,
            "unsafe-path",
            "Output creation is not authorized in current mode.",
        )
    create_res = create_new_stream(
        permit, output_facts, writer, private=True, conflict="abort"
    )
    create_code = resolve_exit(create_res)
    if create_code != ExitCode.SUCCESS:
        return finalize_safe_write(
            ctx,
            output_facts,
            create_res,
            summary_items=(),
            message_success=message_success,
            notes=notes,
        )
    return finalize_safe_write(
        ctx,
        output_facts,
        create_res,
        summary_items=summary_items_fn(),
        message_success=message_success,
        notes=notes,
        sections=sections_fn() if sections_fn else (),
        data=data_fn() if data_fn else (),
    )


def build_targets(paths: Sequence[str], cwd: Path) -> frozenset[Path]:
    """Collect valid absolute paths from user strings for least-privilege grants."""
    targets: set[Path] = set()
    for raw in paths:
        if raw and raw.strip() and "\x00" not in raw:
            candidate = Path(raw)
            if candidate.is_absolute():
                targets.add(candidate)
            elif not candidate.anchor:
                targets.add(cwd / candidate)
    return frozenset(targets)


def build_read_grants(paths: Sequence[str], cwd: Path) -> Grants:
    """Build read-only ``Grants`` for one or more user-supplied file paths."""
    return Grants(
        effects=frozenset({Effect.READ}),
        targets=build_targets(paths, cwd),
    )


def build_write_execution(
    input_path: str,
    output_path: str,
    *,
    dry_run: bool,
    cwd: Path,
) -> tuple[Mode, Grants]:
    """Build ``(Mode, Grants)`` for input-to-output text utility commands."""
    mode = Mode.PREVIEW if dry_run else Mode.EXECUTE
    effects = (
        frozenset({Effect.READ})
        if mode == Mode.PREVIEW
        else frozenset({Effect.READ, Effect.CREATE})
    )
    return mode, Grants(
        effects=effects,
        targets=build_targets((input_path, output_path), cwd),
    )
