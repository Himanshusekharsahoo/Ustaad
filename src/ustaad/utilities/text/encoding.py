"""Reusable, framework-independent encoding inspection and conversion utility."""

from __future__ import annotations

from dataclasses import dataclass

from ustaad.core import Mode
from ustaad.core.contracts import CommandResult, ExecutionContext, Outcome
from ustaad.core.limits import Refused
from ustaad.exit_codes import ExitCode
from ustaad.utilities.text._common import (
    UTF8_BOM,
    TextCommandFailure,
    error_result,
    execute_safe_write,
    format_byte_size,
    map_refused,
    read_input_safe,
    validate_input_path,
    validate_output_path,
)

SUPPORTED_ENCODINGS = ("utf-8", "utf-8-bom", "utf-16-le", "utf-16-be", "latin-1")

_ENCODING_ALIASES = {
    "utf-8": "utf-8",
    "utf8": "utf-8",
    "utf-8-bom": "utf-8-bom",
    "utf8-bom": "utf-8-bom",
    "utf-8-sig": "utf-8-bom",
    "utf8-sig": "utf-8-bom",
    "utf-16-le": "utf-16-le",
    "utf16-le": "utf-16-le",
    "utf16le": "utf-16-le",
    "utf-16-be": "utf-16-be",
    "utf16-be": "utf-16-be",
    "utf16be": "utf-16-be",
    "latin-1": "latin-1",
    "latin1": "latin-1",
    "iso-8859-1": "latin-1",
    "iso8859-1": "latin-1",
}

_UTF32_LE_BOM = b"\xff\xfe\x00\x00"
_UTF32_BE_BOM = b"\x00\x00\xfe\xff"
_UTF16_LE_BOM = b"\xff\xfe"
_UTF16_BE_BOM = b"\xfe\xff"


@dataclass(frozen=True)
class EncodingRequest:
    """Request parameters for encoding inspection or explicit conversion."""

    input_path: str
    source_encoding: str | None = None
    target_encoding: str | None = None
    output_path: str | None = None
    dry_run: bool = False

    @property
    def is_conversion(self) -> bool:
        return (
            any(
                v is not None
                for v in (self.source_encoding, self.target_encoding, self.output_path)
            )
            or self.dry_run
        )


@dataclass(frozen=True)
class EncodingInspection:
    """Deterministic byte-evidence inspection summary."""

    file_size_bytes: int
    bom: str
    utf8_valid: bool
    contains_nul: bool
    confidence: str
    assessment: str


def ensure_encoding_request(data: object) -> EncodingRequest:
    """Verify request object type for registry descriptor validation."""
    if not isinstance(data, EncodingRequest):
        raise ValueError("encoding request")
    return data


def canonicalize_encoding(name: str) -> str:
    """Normalize supported encoding names or reject unsupported ones."""
    key = name.strip().lower()
    canonical = _ENCODING_ALIASES.get(key)
    if canonical is None:
        raise TextCommandFailure(
            ExitCode.USAGE_ERROR,
            "unsupported-encoding",
            f"Unsupported encoding: {name}.",
            "Supported encodings: utf-8, utf-8-bom, utf-16-le, utf-16-be, latin-1.",
        )
    return canonical


def validate_encoding_request(data: object) -> EncodingRequest:
    """Validate inspection vs conversion parameter completeness and encoding names."""
    request = ensure_encoding_request(data)
    if request.is_conversion:
        if not (
            request.source_encoding
            and request.target_encoding
            and request.output_path is not None
        ):
            raise TextCommandFailure(
                ExitCode.USAGE_ERROR,
                "incomplete-conversion",
                "Encoding conversion requires --from, --to, and -o/--output.",
                "Omit --from/--to/-o/--dry-run to inspect encoding read-only.",
            )
        canonicalize_encoding(request.source_encoding)
        canonicalize_encoding(request.target_encoding)
    return request


def _detect_bom(raw: bytes) -> str:
    if raw.startswith(_UTF32_LE_BOM):
        return "UTF-32 LE"
    if raw.startswith(_UTF32_BE_BOM):
        return "UTF-32 BE"
    if raw.startswith(UTF8_BOM):
        return "UTF-8 BOM"
    if raw.startswith(_UTF16_LE_BOM):
        return "UTF-16 LE"
    if raw.startswith(_UTF16_BE_BOM):
        return "UTF-16 BE"
    return "None"


def inspect_encoding_bytes(raw: bytes) -> EncodingInspection:
    """Inspect byte evidence conservatively without guessing ambiguous encodings."""
    bom = _detect_bom(raw)
    contains_nul = b"\x00" in raw

    if bom == "UTF-8 BOM":
        payload = raw[len(UTF8_BOM) :]
        if b"\x00" in payload:
            return EncodingInspection(
                len(raw),
                bom,
                False,
                True,
                "Invalid",
                "UTF-8 BOM present, but payload contains NUL bytes.",
            )
        try:
            payload.decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            return EncodingInspection(
                len(raw),
                bom,
                False,
                False,
                "Invalid",
                "UTF-8 BOM present, but payload is not valid UTF-8.",
            )
        return EncodingInspection(
            len(raw),
            bom,
            True,
            False,
            "Confirmed",
            "Confirmed UTF-8 with BOM.",
        )

    if bom in {"UTF-16 LE", "UTF-16 BE"}:
        codec = "utf-16-le" if bom == "UTF-16 LE" else "utf-16-be"
        try:
            raw[2:].decode(codec, errors="strict")
        except UnicodeDecodeError:
            return EncodingInspection(
                len(raw),
                bom,
                False,
                contains_nul,
                "Invalid",
                f"{bom} BOM present, but payload is invalid {bom}.",
            )
        return EncodingInspection(
            len(raw),
            bom,
            False,
            contains_nul,
            "Confirmed",
            f"Confirmed {bom} with BOM.",
        )

    if bom in {"UTF-32 LE", "UTF-32 BE"}:
        codec = "utf-32-le" if bom == "UTF-32 LE" else "utf-32-be"
        try:
            raw[4:].decode(codec, errors="strict")
        except UnicodeDecodeError:
            return EncodingInspection(
                len(raw),
                bom,
                False,
                contains_nul,
                "Invalid",
                f"{bom} BOM present, but payload is invalid {bom}.",
            )
        return EncodingInspection(
            len(raw),
            bom,
            False,
            contains_nul,
            "Confirmed",
            f"Confirmed {bom} with BOM.",
        )

    if contains_nul:
        return EncodingInspection(
            len(raw),
            bom,
            False,
            True,
            "Uncertain",
            "Contains NUL bytes without BOM (binary or multi-byte encoding).",
        )

    if raw == b"":
        return EncodingInspection(
            0,
            bom,
            True,
            False,
            "Ambiguous",
            "Empty file (compatible with ASCII, UTF-8, and Latin-1).",
        )

    try:
        raw.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        return EncodingInspection(
            len(raw),
            bom,
            False,
            False,
            "Uncertain",
            "Not valid UTF-8 (could be legacy 8-bit encoding or binary).",
        )

    if raw.isascii():
        return EncodingInspection(
            len(raw),
            bom,
            True,
            False,
            "Ambiguous",
            "ASCII-only bytes (compatible with ASCII, UTF-8, and Latin-1; no BOM).",
        )

    return EncodingInspection(
        len(raw),
        bom,
        True,
        False,
        "Likely",
        "Valid multi-byte UTF-8 without BOM.",
    )


def _decode_for_conversion(raw: bytes, source: str) -> str:
    bom = _detect_bom(raw)
    if source == "utf-8":
        if bom in {"UTF-16 LE", "UTF-16 BE", "UTF-32 LE", "UTF-32 BE"}:
            raise TextCommandFailure(
                ExitCode.INPUT_ERROR,
                "bom-mismatch",
                f"Input has {bom} BOM, incompatible with --from utf-8.",
            )
        payload = raw[len(UTF8_BOM) :] if bom == "UTF-8 BOM" else raw
        if b"\x00" in payload:
            raise TextCommandFailure(
                ExitCode.INPUT_ERROR,
                "binary-input",
                "Binary input cannot be decoded as utf-8.",
            )
        try:
            return payload.decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            raise TextCommandFailure(
                ExitCode.INPUT_ERROR,
                "invalid-encoding",
                "Input file is not valid utf-8.",
            ) from None

    if source == "utf-8-bom":
        if bom != "UTF-8 BOM":
            raise TextCommandFailure(
                ExitCode.INPUT_ERROR,
                "missing-bom",
                "Input file does not start with a UTF-8 BOM.",
            )
        payload = raw[len(UTF8_BOM) :]
        if b"\x00" in payload:
            raise TextCommandFailure(
                ExitCode.INPUT_ERROR,
                "binary-input",
                "Binary input cannot be decoded as utf-8-bom.",
            )
        try:
            return payload.decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            raise TextCommandFailure(
                ExitCode.INPUT_ERROR,
                "invalid-encoding",
                "Input file is not valid utf-8 after BOM.",
            ) from None

    if source in {"utf-16-le", "utf-16-be"}:
        expected_bom = "UTF-16 LE" if source == "utf-16-le" else "UTF-16 BE"
        if bom != "None" and bom != expected_bom:
            raise TextCommandFailure(
                ExitCode.INPUT_ERROR,
                "bom-mismatch",
                f"Input has {bom} BOM, incompatible with --from {source}.",
            )
        payload = raw[2:] if bom == expected_bom else raw
        try:
            return payload.decode(source, errors="strict")
        except UnicodeDecodeError:
            raise TextCommandFailure(
                ExitCode.INPUT_ERROR,
                "invalid-encoding",
                f"Input file is not valid {source}.",
            ) from None

    # latin-1: guard against treating arbitrary binary data as text.
    if bom != "None":
        raise TextCommandFailure(
            ExitCode.INPUT_ERROR,
            "bom-mismatch",
            f"Input has {bom} BOM, incompatible with --from latin-1.",
        )
    if any((b < 32 and b not in (9, 10, 11, 12, 13)) or b == 127 for b in raw):
        raise TextCommandFailure(
            ExitCode.INPUT_ERROR,
            "binary-input",
            "Binary or non-text control bytes cannot be interpreted as latin-1.",
        )
    return raw.decode("latin-1", errors="strict")


def _encode_for_conversion(text: str, target: str) -> tuple[bytes, bool]:
    if target == "utf-8":
        return text.encode("utf-8", errors="strict"), False
    if target == "utf-8-bom":
        return UTF8_BOM + text.encode("utf-8", errors="strict"), True
    if target == "utf-16-le":
        return _UTF16_LE_BOM + text.encode("utf-16-le", errors="strict"), True
    if target == "utf-16-be":
        return _UTF16_BE_BOM + text.encode("utf-16-be", errors="strict"), True
    try:
        return text.encode("latin-1", errors="strict"), False
    except UnicodeEncodeError:
        raise TextCommandFailure(
            ExitCode.INPUT_ERROR,
            "lossy-conversion",
            "Input contains characters that cannot be represented in latin-1.",
        ) from None


def convert_encoding_bytes(
    raw: bytes, source_encoding: str, target_encoding: str
) -> tuple[bytes, str, str, bool]:
    """Convert strict bytes between supported encodings without lossy replacement."""
    src = canonicalize_encoding(source_encoding)
    dst = canonicalize_encoding(target_encoding)
    text = _decode_for_conversion(raw, src)
    output_bytes, bom_written = _encode_for_conversion(text, dst)
    return output_bytes, src, dst, bom_written


def run_encoding(data: object, ctx: ExecutionContext) -> CommandResult:
    """Shared command handler for ``text.encoding`` across CLI and interactive mode."""
    try:
        request = validate_encoding_request(data)
        input_facts = validate_input_path(request.input_path, ctx)

        if not request.is_conversion:
            raw = read_input_safe(input_facts, ctx)
            info = inspect_encoding_bytes(raw)
            summary = (
                ("File size", format_byte_size(info.file_size_bytes)),
                ("Detected BOM", info.bom),
                ("Valid UTF-8", "Yes" if info.utf8_valid else "No"),
                ("Contains NUL", "Yes" if info.contains_nul else "No"),
                ("Confidence", info.confidence),
            )
            json_data: tuple[tuple[str, object], ...] = (
                ("file", str(input_facts.path)),
                ("mode", "inspect"),
                ("file_size_bytes", info.file_size_bytes),
                ("bom", info.bom),
                ("utf8_valid", info.utf8_valid),
                ("contains_nul", info.contains_nul),
                ("confidence", info.confidence),
                ("assessment", info.assessment),
            )
            return CommandResult(
                ctx.command_id,
                results=(Outcome(0, "input", "read"),),
                message=info.assessment,
                summary_items=summary,
                notes=("Input file inspected read-only.",),
                data=json_data,
            )

        assert (
            request.source_encoding is not None
            and request.target_encoding is not None
            and request.output_path is not None
        )
        output_facts = validate_output_path(request.output_path, ctx, input_facts)
        raw = read_input_safe(input_facts, ctx)
        output_bytes, src, dst, bom_written = convert_encoding_bytes(
            raw, request.source_encoding, request.target_encoding
        )
        dry_run = request.dry_run or ctx.mode == Mode.PREVIEW
        summary = (
            ("Source encoding", src),
            ("Target encoding", dst),
            ("BOM written", "Yes" if bom_written else "No"),
            ("Original size", format_byte_size(len(raw))),
            ("Output size", format_byte_size(len(output_bytes))),
        )
        json_data = (
            ("input", str(input_facts.path)),
            ("output", str(output_facts.path)),
            ("mode", "convert"),
            ("source_encoding", src),
            ("target_encoding", dst),
            ("bom_written", bom_written),
            ("original_bytes", len(raw)),
            ("output_bytes", len(output_bytes)),
            ("dry_run", dry_run),
        )
        return execute_safe_write(
            ctx,
            output_facts,
            output_bytes,
            dry_run=dry_run,
            summary_items=summary,
            message_dry_run="Preview completed.",
            message_success=f"Converted encoding from {src} to {dst}.",
            data=json_data,
        )
    except TextCommandFailure as failure:
        return error_result(ctx, failure)
    except Refused as exc:
        return error_result(ctx, map_refused(exc))


__all__ = [
    "SUPPORTED_ENCODINGS",
    "EncodingInspection",
    "EncodingRequest",
    "canonicalize_encoding",
    "convert_encoding_bytes",
    "ensure_encoding_request",
    "inspect_encoding_bytes",
    "run_encoding",
    "validate_encoding_request",
]
