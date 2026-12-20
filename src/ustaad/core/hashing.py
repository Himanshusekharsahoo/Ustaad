"""Authoritative shared streaming hashing infrastructure."""

from __future__ import annotations

import hashlib
import zlib
from dataclasses import dataclass
from typing import Literal

from ustaad.core.contracts import ExecutionContext
from ustaad.core.limits import Refused
from ustaad.core.traversal import (
    STREAM_CHUNK_BYTES,
    TraversalEntry,
    TraversalFailure,
    inspect_target_entry,
    stream_traversed_file_chunks,
)
from ustaad.exit_codes import ExitCode

CanonicalAlgorithm = Literal[
    "sha256",
    "sha512",
    "sha1",
    "md5",
    "blake2b",
    "crc32",
]

DEFAULT_HASH_ALGORITHM: CanonicalAlgorithm = "sha256"
SUPPORTED_HASH_ALGORITHMS: tuple[CanonicalAlgorithm, ...] = (
    "sha256",
    "sha512",
    "sha1",
    "md5",
    "blake2b",
    "crc32",
)
DIGEST_HEX_LENGTHS: dict[str, int] = {
    "sha256": 64,
    "sha512": 128,
    "sha1": 40,
    "md5": 32,
    "blake2b": 128,
    "crc32": 8,
}
_HEX_CHARS = frozenset("0123456789abcdefABCDEF")


class HashUsageError(ValueError):
    """Invalid algorithm or malformed expected digest."""


class HashUnavailableError(RuntimeError):
    """Requested hash algorithm unavailable in current runtime."""


@dataclass(frozen=True)
class HashResult:
    """Completed full-file cryptographic or CRC32 digest result."""

    algorithm: str
    digest: str
    logical_size: int
    bytes_processed: int
    sample_prefix: bytes = b""
    complete: bool = True


@dataclass(frozen=True)
class PartialFingerprint:
    """Bounded prefix fingerprint distinct from a completed full-file checksum."""

    algorithm: str
    digest: str
    sampled_bytes: int
    logical_size: int
    covers_entire_file: bool
    truncated: bool


class StreamingHasher:
    """Pure incremental hasher separating digest calculation from filesystem I/O."""

    def __init__(self, algorithm: str = DEFAULT_HASH_ALGORITHM) -> None:
        self.algorithm = canonicalize_algorithm(algorithm)
        self._crc_state = 0
        self._hasher = None
        if self.algorithm == "crc32":
            return
        try:
            self._hasher = hashlib.new(self.algorithm)
        except ValueError as exc:
            raise HashUnavailableError(
                f"Algorithm '{self.algorithm}' is unavailable in this Python runtime."
            ) from exc

    def update(self, chunk: bytes) -> None:
        if self.algorithm == "crc32":
            self._crc_state = zlib.crc32(chunk, self._crc_state) & 0xFFFFFFFF
        elif self._hasher is not None:  # pragma: no branch
            self._hasher.update(chunk)

    def hexdigest(self) -> str:
        if self.algorithm == "crc32":
            return f"{self._crc_state:08x}"
        assert self._hasher is not None
        return self._hasher.hexdigest().lower()


def canonicalize_algorithm(raw: str) -> CanonicalAlgorithm:
    """Validate and return the canonical lowercase algorithm name."""
    if not raw.strip():
        raise HashUsageError("Algorithm cannot be empty.")
    norm = raw.strip().casefold()
    if norm not in DIGEST_HEX_LENGTHS:
        raise HashUsageError(
            f"Unsupported algorithm '{raw}'. "
            "Supported: sha256, sha512, sha1, md5, blake2b, crc32."
        )
    return norm  # type: ignore[return-value]


def normalize_expected_digest(raw: str, algorithm: str) -> str:
    """Validate an expected hexadecimal digest strictly for ``algorithm``."""
    canon = canonicalize_algorithm(algorithm)
    expected_len = DIGEST_HEX_LENGTHS[canon]
    if not raw:
        raise HashUsageError("Expected digest cannot be empty.")
    if raw != raw.strip():
        raise HashUsageError("Expected digest must not contain surrounding whitespace.")
    if raw.lower().startswith("0x"):
        raise HashUsageError("Expected digest must not include '0x' prefix.")
    if len(raw) != expected_len or any(ch not in _HEX_CHARS for ch in raw):
        raise HashUsageError(
            f"Invalid {canon} digest: expected exactly {expected_len} "
            f"hexadecimal characters."
        )
    return raw.lower()


def algorithm_limitations(algorithm: str) -> tuple[str, ...]:
    """Return accurate security & provenance limitations for ``algorithm``."""
    canon = canonicalize_algorithm(algorithm)
    notes: list[str] = []
    if canon in {"sha1", "md5"}:
        notes.append(
            f"{canon.upper()} is a legacy algorithm with known collision weaknesses "
            "and is unsuitable for adversarial integrity verification."
        )
    elif canon == "crc32":
        notes.append(
            "CRC32 is a non-cryptographic error-detection checksum and must not be "
            "used for adversarial integrity or security verification."
        )
    notes.append(
        "A matching checksum does not establish authenticity, provenance, or "
        "exact byte-for-byte equality without direct byte comparison."
    )
    return tuple(notes)


def map_hash_exception(
    exc: Exception, *, label: str = "file"
) -> tuple[ExitCode, str, str]:
    """Convert hashing or traversal exceptions cleanly to structured cause fields."""
    if isinstance(exc, HashUsageError):
        return (ExitCode.USAGE_ERROR, "invalid-option", str(exc))
    if isinstance(exc, HashUnavailableError):
        return (ExitCode.EXTERNAL_FAILURE, "algorithm-unavailable", str(exc))
    if isinstance(exc, TraversalFailure):
        return (exc.code, exc.kind, exc.message)
    if isinstance(exc, Refused):
        reason = str(exc)
        if reason == "changed":
            return (
                ExitCode.SAFETY_REFUSAL,
                "changed",
                f"Input {label} identity or metadata changed during hashing.",
            )
        if reason in {"input_bytes", "deadline", "files"}:
            return (
                ExitCode.SAFETY_REFUSAL,
                reason,
                f"Hashing refused due to resource budget ({reason}).",
            )
        return (
            ExitCode.SAFETY_REFUSAL,
            reason,
            f"Access to {label} refused by safety policy ({reason}).",
        )
    if isinstance(exc, PermissionError):
        return (
            ExitCode.INPUT_ERROR,
            "permission-denied",
            f"Permission denied reading {label}.",
        )
    if isinstance(exc, FileNotFoundError):
        return (
            ExitCode.INPUT_ERROR,
            "missing-input",
            f"Input {label} no longer exists.",
        )
    if isinstance(exc, OSError):
        return (ExitCode.INPUT_ERROR, "io-error", f"Failed to read {label}.")
    return (ExitCode.EXTERNAL_FAILURE, "hash-error", f"Failed to hash {label}.")


def hash_traversed_file(
    entry: TraversalEntry,
    ctx: ExecutionContext | None,
    algorithm: str = DEFAULT_HASH_ALGORITHM,
    *,
    sample_cap: int = 0,
    chunk_size: int = STREAM_CHUNK_BYTES,
) -> HashResult:
    """Stream-hash a verified regular file cleanly within shared execution budget."""
    if ctx is None:
        raise PermissionError("filesystem execution context is required")
    hasher = StreamingHasher(algorithm)
    sample_buf = bytearray() if sample_cap > 0 else None

    def _on_chunk(chunk: bytes) -> None:
        hasher.update(chunk)
        if sample_buf is not None and len(sample_buf) < sample_cap:
            take = sample_cap - len(sample_buf)
            sample_buf.extend(chunk[:take])

    processed = stream_traversed_file_chunks(
        entry,
        ctx,
        _on_chunk,
        max_bytes=None,
        prefix_only=False,
        chunk_size=chunk_size,
    )
    return HashResult(
        algorithm=hasher.algorithm,
        digest=hasher.hexdigest(),
        logical_size=entry.size,
        bytes_processed=processed,
        sample_prefix=bytes(sample_buf) if sample_buf is not None else b"",
        complete=True,
    )


def hash_traversed_file_prefix(
    entry: TraversalEntry,
    ctx: ExecutionContext | None,
    *,
    max_bytes: int,
    algorithm: str = DEFAULT_HASH_ALGORITHM,
    chunk_size: int = STREAM_CHUNK_BYTES,
) -> PartialFingerprint:
    """Compute a bounded prefix fingerprint (explicitly distinct from full hashes)."""
    if ctx is None:
        raise PermissionError("filesystem execution context is required")
    hasher = StreamingHasher(algorithm)
    processed = stream_traversed_file_chunks(
        entry,
        ctx,
        hasher.update,
        max_bytes=max_bytes,
        prefix_only=True,
        chunk_size=chunk_size,
    )
    covers_all = entry.size <= max_bytes and processed == entry.size
    return PartialFingerprint(
        algorithm=hasher.algorithm,
        digest=hasher.hexdigest(),
        sampled_bytes=processed,
        logical_size=entry.size,
        covers_entire_file=covers_all,
        truncated=not covers_all,
    )


def hash_target_file(
    raw_path: str,
    ctx: ExecutionContext | None,
    algorithm: str = DEFAULT_HASH_ALGORITHM,
    *,
    sample_cap: int = 0,
) -> HashResult:
    """Validate a regular-file target and compute its completed checksum safely."""
    canon = canonicalize_algorithm(algorithm)
    if ctx is None:
        raise PermissionError("filesystem execution context is required")
    entry = inspect_target_entry(raw_path, ctx)
    if entry.is_dir:
        raise TraversalFailure(
            ExitCode.USAGE_ERROR,
            "file-required",
            "Checksum target must be a regular file, not a directory.",
        )
    return hash_traversed_file(entry, ctx, canon, sample_cap=sample_cap)
