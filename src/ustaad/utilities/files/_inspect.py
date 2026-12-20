"""Batch 06A.4 safe read-only file and directory inspection engine."""

from __future__ import annotations

import codecs
import stat
from dataclasses import dataclass
from datetime import UTC, datetime

from ustaad.core.contracts import (
    Cause,
    CommandResult,
    ExecutionContext,
    Outcome,
)
from ustaad.core.hashing import (
    DEFAULT_HASH_ALGORITHM,
    StreamingHasher,
    algorithm_limitations,
    canonicalize_algorithm,
    hash_traversed_file,
    map_hash_exception,
)
from ustaad.core.limits import Refused
from ustaad.core.protection import RedactionPolicy, sanitize_diagnostic_text
from ustaad.core.traversal import (
    STREAM_CHUNK_BYTES,
    TraversalEntry,
    TraversalFailure,
    inspect_target_entry,
    read_traversed_file_prefix,
)
from ustaad.exit_codes import ExitCode
from ustaad.utilities.text._common import format_byte_size
from ustaad.utilities.text.encoding import inspect_encoding_bytes

DEFAULT_HEX_PREVIEW_BYTES = 256
MAX_HEX_PREVIEW_BYTES = 4096
DEFAULT_INSPECT_SAMPLE_BYTES = 512

_BINARY_SIGS = frozenset(
    {
        "png",
        "jpeg",
        "gif",
        "webp",
        "pdf",
        "zip",
        "gzip",
        "bzip2",
        "xz",
        "7z",
        "rar",
        "sqlite",
        "elf",
        "pe",
    }
)
_TEXT_EXTS = frozenset(
    {
        ".txt",
        ".md",
        ".markdown",
        ".rst",
        ".py",
        ".js",
        ".ts",
        ".json",
        ".yaml",
        ".yml",
        ".toml",
        ".xml",
        ".csv",
        ".html",
        ".css",
        ".ini",
    }
)
_EXPECTED_SIGS_BY_EXT: dict[str, frozenset[str]] = {
    ".png": frozenset({"png"}),
    ".jpg": frozenset({"jpeg"}),
    ".jpeg": frozenset({"jpeg"}),
    ".gif": frozenset({"gif"}),
    ".webp": frozenset({"webp"}),
    ".pdf": frozenset({"pdf"}),
    ".zip": frozenset({"zip"}),
    ".docx": frozenset({"zip"}),
    ".xlsx": frozenset({"zip"}),
    ".pptx": frozenset({"zip"}),
    ".odt": frozenset({"zip"}),
    ".jar": frozenset({"zip"}),
    ".whl": frozenset({"zip"}),
    ".apk": frozenset({"zip"}),
    ".gz": frozenset({"gzip"}),
    ".tgz": frozenset({"gzip"}),
    ".bz2": frozenset({"bzip2"}),
    ".xz": frozenset({"xz"}),
    ".7z": frozenset({"7z"}),
    ".rar": frozenset({"rar"}),
    ".sqlite": frozenset({"sqlite"}),
    ".sqlite3": frozenset({"sqlite"}),
    ".db": frozenset({"sqlite"}),
    ".exe": frozenset({"pe"}),
    ".dll": frozenset({"pe"}),
}

_WIN_ATTR_FLAGS: tuple[tuple[int, str], ...] = (
    (0x1, "READONLY"),
    (0x2, "HIDDEN"),
    (0x4, "SYSTEM"),
    (0x10, "DIRECTORY"),
    (0x20, "ARCHIVE"),
    (0x80, "NORMAL"),
    (0x400, "REPARSE_POINT"),
)


@dataclass(frozen=True)
class SignatureAssessment:
    signature_id: str
    label: str
    evidence: str
    mismatch: bool
    mismatch_detail: str | None


@dataclass(frozen=True)
class EncodingAssessment:
    detected_encoding: str | None
    bom: str
    confidence: str
    classification: str
    evidence: str
    sample_bytes: int
    sample_truncated: bool
    sample_based: bool
    incomplete_boundary_sequence: bool


def _safe(value: str, policy: RedactionPolicy) -> str:
    return sanitize_diagnostic_text(value, policy)


def _fail(
    ctx: ExecutionContext,
    code: ExitCode,
    kind: str,
    message: str,
    note: str | None = None,
) -> CommandResult:
    notes = (_safe(note, ctx.diagnostics),) if note else ()
    return CommandResult(
        ctx.command_id,
        errors=(Cause(0, 0, code, kind),),
        message=_safe(message, ctx.diagnostics),
        notes=notes,
    )


def _ts_iso(ns: int | None) -> str | None:
    if ns is None or ns <= 0:
        return None
    return datetime.fromtimestamp(ns / 1_000_000_000, UTC).isoformat()


def _format_attributes(attrs: int | None) -> list[str] | None:
    if attrs is None:
        return None
    flags = [name for bit, name in _WIN_ATTR_FLAGS if attrs & bit]
    return flags or ["NONE"]


def detect_signature(sample: bytes, ext: str) -> SignatureAssessment:
    """Identify bounded file signatures without claiming full format validity."""
    sig_id = "unknown"
    label = "Unknown"
    evidence = (
        "Empty sample; no signature bytes present."
        if not sample
        else "No recognized magic signature found in bounded prefix."
    )

    if sample.startswith(b"\xff\xfe\x00\x00"):
        sig_id, label = "utf32-le", "UTF-32 LE BOM"
        evidence = "Matched 4-byte UTF-32 LE byte-order mark in bounded prefix."
    elif sample.startswith(b"\x00\x00\xfe\xff"):
        sig_id, label = "utf32-be", "UTF-32 BE BOM"
        evidence = "Matched 4-byte UTF-32 BE byte-order mark in bounded prefix."
    elif sample.startswith(b"\xef\xbb\xbf"):
        sig_id, label = "utf8-bom", "UTF-8 BOM"
        evidence = "Matched 3-byte UTF-8 byte-order mark in bounded prefix."
    elif sample.startswith(b"\xff\xfe"):
        sig_id, label = "utf16-le", "UTF-16 LE BOM"
        evidence = "Matched 2-byte UTF-16 LE byte-order mark in bounded prefix."
    elif sample.startswith(b"\xfe\xff"):
        sig_id, label = "utf16-be", "UTF-16 BE BOM"
        evidence = "Matched 2-byte UTF-16 BE byte-order mark in bounded prefix."
    elif sample.startswith(b"\x89PNG\r\n\x1a\n"):
        sig_id, label = "png", "PNG image"
        evidence = "Matched 8-byte PNG signature in bounded prefix."
    elif sample.startswith(b"\xff\xd8\xff"):
        sig_id, label = "jpeg", "JPEG image"
        evidence = "Matched 3-byte JPEG SOI/marker signature in bounded prefix."
    elif sample.startswith((b"GIF87a", b"GIF89a")):
        sig_id, label = "gif", "GIF image"
        evidence = "Matched 6-byte GIF header in bounded prefix."
    elif len(sample) >= 12 and sample[:4] == b"RIFF" and sample[8:12] == b"WEBP":
        sig_id, label = "webp", "WebP image"
        evidence = "Matched RIFF/WEBP header in bounded prefix."
    elif sample.startswith(b"%PDF-"):
        sig_id, label = "pdf", "PDF document"
        evidence = "Matched %PDF- header in bounded prefix."
    elif sample[:4] in {b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"}:
        sig_id, label = "zip", "ZIP container"
        evidence = (
            "Matched PK ZIP container header in bounded prefix; "
            "archive contents were not extracted or parsed."
        )
    elif sample.startswith(b"\x1f\x8b\x08"):
        sig_id, label = "gzip", "GZIP archive"
        evidence = "Matched GZIP deflate header in bounded prefix."
    elif (
        sample.startswith(b"BZh")
        and len(sample) >= 4
        and chr(sample[3:4][0]) in "123456789"
    ):
        sig_id, label = "bzip2", "BZIP2 archive"
        evidence = "Matched BZIP2 header in bounded prefix."
    elif sample.startswith(b"\xfd7zXZ\x00"):
        sig_id, label = "xz", "XZ archive"
        evidence = "Matched 6-byte XZ stream header in bounded prefix."
    elif sample.startswith(b"7z\xbc\xaf\x27\x1c"):
        sig_id, label = "7z", "7-Zip archive"
        evidence = "Matched 6-byte 7-Zip header in bounded prefix."
    elif sample.startswith((b"Rar!\x1a\x07\x01\x00", b"Rar!\x1a\x07\x00")):
        sig_id, label = "rar", "RAR archive"
        evidence = "Matched RAR header in bounded prefix."
    elif sample.startswith(b"SQLite format 3\x00"):
        sig_id, label = "sqlite", "SQLite 3 database"
        evidence = "Matched 16-byte SQLite 3 header in bounded prefix."
    elif sample.startswith(b"\x7fELF"):
        sig_id, label = "elf", "ELF binary"
        evidence = "Matched 4-byte ELF magic header in bounded prefix."
    elif len(sample) >= 64 and sample[:2] == b"MZ":
        pe_off = int.from_bytes(sample[60:64], "little")
        if (
            0 <= pe_off <= len(sample) - 4
            and sample[pe_off : pe_off + 4] == b"PE\x00\x00"
        ):
            sig_id, label = "pe", "PE executable/library"
            evidence = "Matched MZ/PE header within bounded prefix."
        else:
            evidence = "Incomplete MZ header or PE offset outside bounded prefix."
    elif sample and any(
        hdr.startswith(sample) and len(sample) < len(hdr)
        for hdr in (
            b"\x89PNG\r\n\x1a\n",
            b"%PDF-",
            b"GIF89a",
            b"SQLite format 3\x00",
            b"\xfd7zXZ\x00",
            b"7z\xbc\xaf\x27\x1c",
        )
    ):
        evidence = "Prefix is shorter than a full magic signature (truncated header)."

    ext_cf = ext.casefold()
    mismatch = False
    mismatch_detail: str | None = None
    expected = _EXPECTED_SIGS_BY_EXT.get(ext_cf)
    if expected is not None and sig_id != "unknown" and sig_id not in expected:
        mismatch = True
        mismatch_detail = (
            f"Extension '{ext_cf}' conflicts with signature '{label}' ({sig_id})."
        )
    elif ext_cf in _TEXT_EXTS and sig_id in _BINARY_SIGS:
        mismatch = True
        mismatch_detail = (
            f"Text extension '{ext_cf}' conflicts with binary signature "
            f"'{label}' ({sig_id})."
        )

    return SignatureAssessment(sig_id, label, evidence, mismatch, mismatch_detail)


def assess_encoding(sample: bytes, *, total_size: int) -> EncodingAssessment:
    """Reuse Text Toolkit byte inspection with boundary-truncation tolerance."""
    sample_truncated = total_size > len(sample)
    base = inspect_encoding_bytes(sample)

    if (
        sample_truncated
        and base.bom in {"None", "UTF-8 BOM"}
        and not base.utf8_valid
        and not base.contains_nul
    ):
        payload = sample[3:] if base.bom == "UTF-8 BOM" else sample
        decoder = codecs.getincrementaldecoder("utf-8")(errors="strict")
        try:
            decoder.decode(payload, final=False)
            pending = decoder.getstate()[0]
            if pending and len(pending) <= 3:
                enc = "utf-8-bom" if base.bom == "UTF-8 BOM" else "utf-8"
                return EncodingAssessment(
                    detected_encoding=enc,
                    bom=base.bom,
                    confidence="Likely",
                    classification="text-like",
                    evidence=(
                        "Valid UTF-8 prefix ending in an incomplete multibyte sequence "
                        "at the bounded sample boundary."
                    ),
                    sample_bytes=len(sample),
                    sample_truncated=True,
                    sample_based=True,
                    incomplete_boundary_sequence=True,
                )
        except UnicodeDecodeError:
            pass

    detected: str | None = None
    classification = "unknown"
    if base.bom != "None" and base.confidence == "Confirmed":
        detected = base.bom.lower().replace(" ", "-")
        classification = "text-like"
    elif base.contains_nul:
        classification = "binary"
    elif base.utf8_valid and sample == b"":
        classification = "empty-text-compatible"
    elif base.utf8_valid and sample.isascii():
        detected = "ascii-compatible"
        classification = "text-like"
    elif base.utf8_valid:
        detected = "utf-8"
        classification = "text-like"
    elif base.bom == "None":
        classification = "binary-or-legacy"

    return EncodingAssessment(
        detected_encoding=detected,
        bom=base.bom,
        confidence=base.confidence,
        classification=classification,
        evidence=base.assessment,
        sample_bytes=len(sample),
        sample_truncated=sample_truncated,
        sample_based=True,
        incomplete_boundary_sequence=False,
    )


def format_hex_preview(data: bytes) -> tuple[str, ...]:
    """Render bounded offset/hex/ASCII lines without raw control characters."""
    lines: list[str] = []
    for offset in range(0, len(data), 16):
        chunk = data[offset : offset + 16]
        left_hex = " ".join(f"{b:02x}" for b in chunk[:8])
        right_hex = " ".join(f"{b:02x}" for b in chunk[8:])
        hex_col = f"{left_hex:<23}  {right_hex:<23}".rstrip()
        ascii_col = "".join(chr(b) if 0x20 <= b <= 0x7E else "." for b in chunk)
        lines.append(f"{offset:08x}  {hex_col:<48}  |{ascii_col}|")
    return tuple(lines)


def run_inspect_command(
    ctx: ExecutionContext,
    target: str,
    *,
    category_fn: object,
    hex_preview: bool | None = None,
    hex_bytes: int | None = None,
    checksum: bool = False,
    algorithm: str | None = None,
) -> CommandResult:
    """Execute read-only bounded inspection for a regular file or directory."""
    from collections.abc import Callable
    from typing import cast

    categorize = cast(Callable[[str], str], category_fn)
    canon_alg: str | None = None
    try:
        if not checksum and algorithm is not None:
            raise ValueError("--algorithm requires --checksum.")
        if checksum:
            canon_alg = canonicalize_algorithm(
                algorithm if algorithm is not None else DEFAULT_HASH_ALGORITHM
            )
            StreamingHasher(canon_alg)
        if hex_preview is False and hex_bytes is not None:
            raise ValueError("--bytes requires --hex.")
        if hex_bytes is not None and (
            isinstance(hex_bytes, bool)
            or hex_bytes < 0
            or hex_bytes > MAX_HEX_PREVIEW_BYTES
        ):
            raise ValueError(
                f"Hex preview byte count must be between 0 and {MAX_HEX_PREVIEW_BYTES}."
            )
        preview_enabled = (
            hex_preview
            if hex_preview is not None
            else (hex_bytes is not None and hex_bytes > 0)
        )
        requested_preview = (
            (DEFAULT_HEX_PREVIEW_BYTES if hex_bytes is None else hex_bytes)
            if preview_enabled
            else 0
        )
        if preview_enabled and requested_preview > ctx.budget.limits.input_bytes:
            return _fail(
                ctx,
                ExitCode.SAFETY_REFUSAL,
                "limit-exceeded",
                "Requested hexadecimal preview exceeds input byte budget.",
            )
        entry: TraversalEntry = inspect_target_entry(target, ctx)
    except ValueError as exc:
        return _fail(ctx, ExitCode.USAGE_ERROR, "invalid-option", str(exc))
    except Exception as exc:
        if isinstance(exc, TraversalFailure):
            return _fail(ctx, exc.code, exc.kind, exc.message, exc.note)
        code, kind, msg = map_hash_exception(exc, label="inspect target")
        return _fail(ctx, code, kind, msg)

    if entry.is_dir:
        if preview_enabled:
            return _fail(
                ctx,
                ExitCode.USAGE_ERROR,
                "invalid-option",
                "Hexadecimal preview is only supported for regular files.",
            )
        if checksum:
            return _fail(
                ctx,
                ExitCode.USAGE_ERROR,
                "invalid-option",
                "Checksum calculation is only supported for regular files.",
            )
        attrs = _format_attributes(entry.file_attributes)
        perm_mode = f"{stat.S_IMODE(entry.mode):04o}" if entry.mode else None
        perm_sym = stat.filemode(entry.mode) if entry.mode else None
        created_iso = _ts_iso(entry.created_ns)
        accessed_iso = _ts_iso(entry.atime_ns)
        modified_iso = (
            _ts_iso(entry.mtime_ns) or datetime.fromtimestamp(0, UTC).isoformat()
        )
        data_items: tuple[tuple[str, object], ...] = (
            ("target", _safe(str(entry.path), ctx.diagnostics)),
            ("name", _safe(entry.name, ctx.diagnostics)),
            ("extension", None),
            ("type", "directory"),
            ("category", "directory"),
            ("logical_size_bytes", 0),
            ("human_size", "0 B (directory metadata)"),
            ("allocated_size_bytes", entry.allocated_bytes),
            ("modified", modified_iso),
            ("created", created_iso),
            ("accessed", accessed_iso),
            ("permissions_mode", perm_mode),
            ("permissions_symbolic", perm_sym),
            ("file_attributes", attrs),
            ("is_link", False),
            ("hardlink_count", entry.nlink),
            ("is_empty", entry.is_empty),
            ("identity", list(entry.object_id)),
            ("sample_bytes", 0),
            ("sample_based", False),
            ("signature", None),
            ("encoding", None),
            ("complete", True),
        )
        summary = (
            ("Target", _safe(str(entry.path), ctx.diagnostics)),
            ("Type", "directory"),
            ("Logical Size", "0 bytes (directory metadata)"),
            (
                "Allocated Size",
                f"{entry.allocated_bytes} bytes"
                if entry.allocated_bytes is not None
                else "Unavailable",
            ),
            ("Modified", modified_iso),
            ("Created", created_iso or "Unavailable"),
            ("Accessed", accessed_iso or "Unavailable"),
            ("Permissions", f"{perm_sym} ({perm_mode})" if perm_sym else "Unavailable"),
            ("Attributes", ", ".join(attrs) if attrs else "Unavailable"),
            ("Empty", str(entry.is_empty) if entry.is_empty is not None else "Unknown"),
            ("Identity", str(entry.object_id)),
            ("Complete", "True"),
        )
        return CommandResult(
            ctx.command_id,
            results=(Outcome(0, "inspect", "read", ("inspected",)),),
            limitations=(
                "Directory inspection reads target metadata only without "
                "recursive enumeration.",
            ),
            message="Directory inspection complete.",
            summary_items=summary,
            data=data_items,
        )

    # Regular file inspection: read one bounded prefix, or stream once with checksum.
    sample_cap = min(
        MAX_HEX_PREVIEW_BYTES,
        max(DEFAULT_INSPECT_SAMPLE_BYTES, requested_preview),
        ctx.budget.limits.input_bytes,
    )
    read_len = min(entry.size, sample_cap)
    checksum_data: dict[str, object] | None = None
    attrs = _format_attributes(entry.file_attributes)
    perm_mode = f"{stat.S_IMODE(entry.mode):04o}" if entry.mode else None
    perm_sym = stat.filemode(entry.mode) if entry.mode else None
    created_iso = _ts_iso(entry.created_ns)
    accessed_iso = _ts_iso(entry.atime_ns)
    modified_iso = _ts_iso(entry.mtime_ns) or datetime.fromtimestamp(0, UTC).isoformat()
    human_sz = format_byte_size(entry.size)
    ext = entry.path.suffix.casefold()
    ext_cat = categorize(entry.name)

    if checksum and canon_alg is not None:
        try:
            hres = hash_traversed_file(entry, ctx, canon_alg, sample_cap=read_len)
            sample = hres.sample_prefix
            checksum_data = {
                "requested": True,
                "algorithm": canon_alg,
                "digest": hres.digest,
                "bytes_processed": hres.bytes_processed,
                "status": "completed",
            }
        except KeyboardInterrupt:
            partial_pairs: list[tuple[str, object]] = [
                ("target", _safe(str(entry.path), ctx.diagnostics)),
                ("name", _safe(entry.name, ctx.diagnostics)),
                ("extension", ext or None),
                ("type", "file"),
                ("category", ext_cat),
                ("logical_size_bytes", entry.size),
                ("human_size", human_sz),
                ("allocated_size_bytes", entry.allocated_bytes),
                ("modified", modified_iso),
                ("created", created_iso),
                ("accessed", accessed_iso),
                ("permissions_mode", perm_mode),
                ("permissions_symbolic", perm_sym),
                ("file_attributes", attrs),
                ("is_link", False),
                ("hardlink_count", entry.nlink),
                ("identity", list(entry.object_id)),
                ("sample_bytes", 0),
                ("sample_based", False),
                (
                    "checksum",
                    {
                        "requested": True,
                        "algorithm": canon_alg,
                        "digest": None,
                        "bytes_processed": 0,
                        "status": "interrupted",
                    },
                ),
                ("complete", False),
            ]
            return CommandResult(
                ctx.command_id,
                results=(Outcome(0, "inspect", "read", ("partial",)),),
                interrupted=True,
                limitations=algorithm_limitations(canon_alg),
                message="File checksum calculation interrupted; metadata preserved.",
                summary_items=(
                    ("Target", _safe(str(entry.path), ctx.diagnostics)),
                    ("Type", "file"),
                    ("Logical Size", f"{entry.size} bytes ({human_sz})"),
                    ("Checksum", f"Interrupted ({canon_alg})"),
                    ("Complete", "False"),
                ),
                data=tuple(partial_pairs),
            )
        except Exception as exc:
            code, kind, err_msg = map_hash_exception(exc, label="input file")
            partial_err_pairs: list[tuple[str, object]] = [
                ("target", _safe(str(entry.path), ctx.diagnostics)),
                ("name", _safe(entry.name, ctx.diagnostics)),
                ("extension", ext or None),
                ("type", "file"),
                ("category", ext_cat),
                ("logical_size_bytes", entry.size),
                ("human_size", human_sz),
                ("allocated_size_bytes", entry.allocated_bytes),
                ("modified", modified_iso),
                ("created", created_iso),
                ("accessed", accessed_iso),
                ("permissions_mode", perm_mode),
                ("permissions_symbolic", perm_sym),
                ("file_attributes", attrs),
                ("is_link", False),
                ("hardlink_count", entry.nlink),
                ("identity", list(entry.object_id)),
                ("sample_bytes", 0),
                ("sample_based", False),
                (
                    "checksum",
                    {
                        "requested": True,
                        "algorithm": canon_alg,
                        "digest": None,
                        "bytes_processed": 0,
                        "status": "unavailable",
                    },
                ),
                ("complete", False),
            ]
            return CommandResult(
                ctx.command_id,
                results=(Outcome(0, "inspect", "read", ("partial",)),),
                errors=(Cause(1, 0, code, kind),),
                limitations=algorithm_limitations(canon_alg),
                message=_safe(err_msg, ctx.diagnostics),
                summary_items=(
                    ("Target", _safe(str(entry.path), ctx.diagnostics)),
                    ("Type", "file"),
                    ("Logical Size", f"{entry.size} bytes ({human_sz})"),
                    ("Checksum", f"Unavailable ({canon_alg})"),
                    ("Complete", "False"),
                ),
                data=tuple(partial_err_pairs),
            )
    else:
        try:
            sample = read_traversed_file_prefix(entry, ctx, max_bytes=read_len)
        except Refused as exc:
            code = ExitCode.SAFETY_REFUSAL
            msg = (
                "File identity or metadata changed during inspection; aborted safely."
                if str(exc) == "changed"
                else f"Content inspection refused by safety budget ({exc})."
            )
            return _fail(ctx, code, str(exc), msg)
        except TraversalFailure as exc:
            return _fail(ctx, exc.code, exc.kind, exc.message, exc.note)
        except OSError:
            return _fail(
                ctx,
                ExitCode.INPUT_ERROR,
                "io-error",
                "Unable to read bounded inspection sample.",
            )

    sig = detect_signature(sample, ext)
    enc = assess_encoding(sample, total_size=entry.size)

    warnings: list[str] = []
    limitations: list[str] = []
    if sig.mismatch and sig.mismatch_detail:
        warnings.append(sig.mismatch_detail)
    if enc.sample_truncated:
        limitations.append(
            f"Signature and encoding assessments inspected only a {len(sample)}-byte "
            f"bounded prefix of a {entry.size}-byte file."
        )
    else:
        limitations.append(
            "Signature and encoding checks report bounded byte evidence rather than "
            "complete format validation."
        )
    if preview_enabled:
        warnings.append(
            "Hexadecimal preview displays file byte contents and may expose "
            "sensitive information."
        )
    if canon_alg is not None:
        limitations.extend(algorithm_limitations(canon_alg))

    hex_slice = sample[:requested_preview] if preview_enabled else b""
    hex_lines = format_hex_preview(hex_slice) if preview_enabled else ()
    sections: list[tuple[str, tuple[str, ...]]] = []
    if preview_enabled:
        if hex_lines:
            sections.append(("HEX PREVIEW", hex_lines))
        else:
            sections.append(
                (
                    "HEX PREVIEW",
                    (f"0 bytes previewed (requested={requested_preview}).",),
                )
            )

    data_pairs: list[tuple[str, object]] = [
        ("target", _safe(str(entry.path), ctx.diagnostics)),
        ("name", _safe(entry.name, ctx.diagnostics)),
        ("extension", ext or None),
        ("type", "file"),
        ("category", ext_cat),
        ("logical_size_bytes", entry.size),
        ("human_size", human_sz),
        ("allocated_size_bytes", entry.allocated_bytes),
        ("modified", modified_iso),
        ("created", created_iso),
        ("accessed", accessed_iso),
        ("permissions_mode", perm_mode),
        ("permissions_symbolic", perm_sym),
        ("file_attributes", attrs),
        ("is_link", False),
        ("hardlink_count", entry.nlink),
        ("identity", list(entry.object_id)),
        ("sample_bytes", len(sample)),
        ("sample_truncated", enc.sample_truncated),
        ("sample_based", enc.sample_based),
        ("stream_chunk_bytes", STREAM_CHUNK_BYTES),
        (
            "signature",
            {
                "id": sig.signature_id,
                "label": sig.label,
                "evidence": sig.evidence,
                "extension_mismatch": sig.mismatch,
                "mismatch_detail": sig.mismatch_detail,
            },
        ),
        (
            "encoding",
            {
                "detected": enc.detected_encoding,
                "bom": enc.bom,
                "confidence": enc.confidence,
                "classification": enc.classification,
                "evidence": enc.evidence,
                "incomplete_boundary_sequence": enc.incomplete_boundary_sequence,
            },
        ),
        ("complete", True),
    ]
    if checksum_data is not None:
        data_pairs.append(("checksum", checksum_data))
    if preview_enabled:
        data_pairs.append(
            (
                "hex_preview",
                {
                    "requested_bytes": requested_preview,
                    "returned_bytes": len(hex_slice),
                    "hex": hex_slice.hex(" "),
                    "lines": list(hex_lines),
                },
            )
        )

    summary_list: list[tuple[str, str]] = [
        ("Target", _safe(str(entry.path), ctx.diagnostics)),
        ("Type", "file"),
        ("Category", ext_cat),
        ("Extension", ext or "[none]"),
        ("Logical Size", f"{entry.size} bytes ({human_sz})"),
        (
            "Allocated Size",
            f"{entry.allocated_bytes} bytes"
            if entry.allocated_bytes is not None
            else "Unavailable",
        ),
        ("Modified", modified_iso),
        ("Created", created_iso or "Unavailable"),
        ("Accessed", accessed_iso or "Unavailable"),
        ("Permissions", f"{perm_sym} ({perm_mode})" if perm_sym else "Unavailable"),
        ("Attributes", ", ".join(attrs) if attrs else "Unavailable"),
        ("Hardlinks", str(entry.nlink)),
        ("Signature", f"{sig.label} ({sig.signature_id})"),
        ("Encoding", f"{enc.confidence}: {enc.classification} (BOM: {enc.bom})"),
        ("Sample Bytes", str(len(sample))),
    ]
    if checksum_data is not None:
        summary_list.append(
            (
                "Checksum",
                f"{checksum_data['algorithm']}:{checksum_data['digest']}",
            )
        )
    summary_list.append(("Complete", "True"))
    summary = tuple(summary_list)
    return CommandResult(
        ctx.command_id,
        results=(Outcome(0, "inspect", "read", ("inspected",)),),
        warnings=tuple(warnings),
        limitations=tuple(limitations),
        message="Filesystem inspection complete.",
        summary_items=summary,
        sections=tuple(sections),
        data=tuple(data_pairs),
    )
