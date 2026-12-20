"""Batch 06B tests for authoritative shared streaming hashing infrastructure."""

from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from ustaad.core import Effect, Mode
from ustaad.core.contracts import ExecutionContext, Grants
from ustaad.core.hashing import (
    DIGEST_HEX_LENGTHS,
    SUPPORTED_HASH_ALGORITHMS,
    HashUnavailableError,
    HashUsageError,
    StreamingHasher,
    algorithm_limitations,
    canonicalize_algorithm,
    hash_target_file,
    hash_traversed_file,
    hash_traversed_file_prefix,
    normalize_expected_digest,
)
from ustaad.core.limits import Budget, Limits, Refused
from ustaad.core.traversal import (
    STREAM_CHUNK_BYTES,
    TraversalFailure,
    inspect_target_entry,
)
from ustaad.exit_codes import ExitCode


def _ctx(
    root: Path,
    *targets: Path,
    limits: Limits | None = None,
    read: bool = True,
    recursive: bool = False,
) -> ExecutionContext:
    tset = frozenset(targets) if targets else frozenset({root})
    return ExecutionContext(
        "files.checksum",
        root,
        root,
        Mode.INSPECT,
        Grants(frozenset({Effect.READ}) if read else frozenset(), tset, recursive),
        Budget(limits) if limits is not None else Budget(),
    )


def test_hashing_known_vectors_validation_and_limitations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify known test vectors across all six supported algorithms."""
    assert set(SUPPORTED_HASH_ALGORITHMS) == {
        "sha256",
        "sha512",
        "sha1",
        "md5",
        "blake2b",
        "crc32",
    }

    # Independent known digests for b"" and b"abc" (with 8-char zero-padded crc32)
    vectors_abc = {
        "sha256": "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
        "sha512": (
            "ddaf35a193617abacc417349ae20413112e6fa4e89a97ea20a9eeee64b55d39a"
            "2192992a274fc1a836ba3c23a3feebbd454d4423643ce80e2a9ac94fa54ca49f"
        ),
        "sha1": "a9993e364706816aba3e25717850c26c9cd0d89d",
        "md5": "900150983cd24fb0d6963f7d28e17f72",
        "blake2b": (
            "ba80a53f981c4d0d6a2797b69f12f6e94c212f14685ac4b74b12bb6fdbffa2d1"
            "7d87c5392aab792dc252d5de4533cc9518d38aa8dbf1925ab92386edd4009923"
        ),
        "crc32": "352441c2",
    }
    vectors_empty = {
        "sha256": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
        "sha512": (
            "cf83e1357eefb8bdf1542850d66d8007d620e4050b5715dc83f4a921d36ce9ce"
            "47d0d13c5d85f2b0ff8318d2877eec2f63b931bd47417a81a538327af927da3e"
        ),
        "sha1": "da39a3ee5e6b4b0d3255bfef95601890afd80709",
        "md5": "d41d8cd98f00b204e9800998ecf8427e",
        "blake2b": (
            "786a02f742015903c6c6fd852552d272912f4740e15847618a86e217f71f5419"
            "d25e1031afee585313896444934eb04b903a685b1448b755d56f701afe9be2ce"
        ),
        "crc32": "00000000",
    }

    for alg, exp in vectors_abc.items():
        h = StreamingHasher(alg.upper())
        h.update(b"a")
        h.update(b"bc")
        got = h.hexdigest()
        assert got == exp
        assert len(got) == DIGEST_HEX_LENGTHS[alg]
        assert normalize_expected_digest(exp.upper(), alg) == exp

    for alg, exp in vectors_empty.items():
        h = StreamingHasher(alg)
        assert h.hexdigest() == exp

    # Unsigned 32-bit CRC32 output on raw integer value matches standard bitmask
    hcrc = StreamingHasher("crc32")
    hcrc.update(b"123456789")
    assert hcrc.hexdigest() == "cbf43926"

    # Reject invalid algorithms & malformed digests
    for bad_alg in ("", "   ", "sha224", "sha-256", "sha3_256", "blake2s", "xxh64"):
        with pytest.raises(HashUsageError):
            canonicalize_algorithm(bad_alg)

    for bad_hex in (
        "",
        " " + vectors_abc["sha256"],
        "0x" + vectors_abc["sha256"],
        vectors_abc["sha256"][:-1],
        vectors_abc["sha256"] + "a",
        "g" * 64,
        "12 34" + "0" * 59,
    ):
        with pytest.raises(HashUsageError):
            normalize_expected_digest(bad_hex, "sha256")

    def _no_fips(name: str) -> Any:
        raise ValueError("fips")

    # Runtime algorithm unavailability is raised cleanly, never silently substituted
    with monkeypatch.context() as m:
        m.setattr(hashlib, "new", _no_fips)
        with pytest.raises(HashUnavailableError, match="unavailable"):
            StreamingHasher("md5")

    assert any("collision" in t for t in algorithm_limitations("sha1"))
    assert any("collision" in t for t in algorithm_limitations("md5"))
    assert any("non-cryptographic" in t for t in algorithm_limitations("crc32"))


def test_hashing_streaming_chunks_safety_toctou_budget_and_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify chunked streaming, safety refusals, TOCTOU identity, and cleanup."""
    # Exact chunk boundary, sub-chunk, binary+NUL, and multi-chunk files
    f_sub = tmp_path / "sub.bin"
    f_sub.write_bytes(b"\x00abc\xff\x00")
    f_exact = tmp_path / "exact.bin"
    f_exact.write_bytes(b"Z" * STREAM_CHUNK_BYTES)
    f_multi = tmp_path / "multi.bin"
    multi_data = b"0123456789abcdef" * ((STREAM_CHUNK_BYTES * 2 // 16) + 3)
    f_multi.write_bytes(multi_data)

    for fp, data in (
        (f_sub, b"\x00abc\xff\x00"),
        (f_exact, b"Z" * STREAM_CHUNK_BYTES),
        (f_multi, multi_data),
    ):
        c = _ctx(tmp_path, fp)
        res = hash_target_file(str(fp), c, "sha256")
        assert res.complete is True
        assert res.logical_size == len(data)
        assert res.bytes_processed == len(data)
        assert c.budget.used("input_bytes") == len(data)
        assert res.digest == hashlib.sha256(data).hexdigest()

    # Partial prefix distinguishes truncated vs covers_entire_file
    c_pref = _ctx(tmp_path, f_multi)
    ent_multi = inspect_target_entry(str(f_multi), c_pref)
    p_part = hash_traversed_file_prefix(ent_multi, c_pref, max_bytes=4096)
    assert p_part.truncated is True and p_part.covers_entire_file is False
    assert p_part.sampled_bytes == 4096
    assert c_pref.budget.used("input_bytes") == 4096

    c_small = _ctx(tmp_path, f_sub)
    ent_sub = inspect_target_entry(str(f_sub), c_small)
    p_full = hash_traversed_file_prefix(ent_sub, c_small, max_bytes=4096)
    assert p_full.covers_entire_file is True and p_full.truncated is False
    assert p_full.digest == hashlib.sha256(b"\x00abc\xff\x00").hexdigest()

    # Missing ExecutionContext fails closed
    with pytest.raises(PermissionError):
        hash_target_file(str(f_sub), None)
    with pytest.raises(PermissionError):
        hash_traversed_file(ent_sub, None)

    # Missing READ grant, outside grant, directory, protected, hardlink, junction
    assert_exc_code = ExitCode.SAFETY_REFUSAL
    with pytest.raises(TraversalFailure) as no_read:
        hash_target_file(str(f_sub), _ctx(tmp_path, f_sub, read=False))
    assert no_read.value.code == assert_exc_code

    with pytest.raises(TraversalFailure) as out_grant:
        hash_target_file(str(f_sub), _ctx(tmp_path, f_exact))
    assert out_grant.value.code == ExitCode.SAFETY_REFUSAL

    sub_dir = tmp_path / "adir"
    sub_dir.mkdir()
    with pytest.raises(TraversalFailure) as is_dir:
        hash_target_file(str(sub_dir), _ctx(tmp_path, sub_dir))
    assert is_dir.value.code == ExitCode.USAGE_ERROR

    git_dir = tmp_path / ".git"
    git_dir.mkdir()
    (git_dir / "config").write_bytes(b"x")
    with pytest.raises(TraversalFailure) as prot_err:
        hash_target_file(str(git_dir / "config"), _ctx(tmp_path, git_dir / "config"))
    assert prot_err.value.code == ExitCode.SAFETY_REFUSAL

    hl = tmp_path / "f_hardlink.bin"
    os.link(f_sub, hl)
    with pytest.raises(TraversalFailure) as hl_err:
        hash_target_file(str(hl), _ctx(tmp_path, hl))
    assert hl_err.value.code == ExitCode.SAFETY_REFUSAL
    hl.unlink()

    # Native NTFS junction on Windows, native directory symlink on POSIX
    junc = tmp_path / "junc_dir"
    if os.name == "nt":
        mk = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(junc), str(sub_dir)],
            capture_output=True,
            text=True,
        )
        assert mk.returncode == 0
    else:
        junc.symlink_to(sub_dir, target_is_directory=True)
    with pytest.raises(TraversalFailure) as j_err:
        hash_target_file(str(junc), _ctx(tmp_path, junc))
    assert j_err.value.code == ExitCode.SAFETY_REFUSAL

    # Modification before/during hashing raises Refused("changed") & leaves FD unlocked
    swap_f = tmp_path / "swap.bin"
    swap_f.write_bytes(b"before" * 20)
    c_swap = _ctx(tmp_path, swap_f)
    ent_swap = inspect_target_entry(str(swap_f), c_swap)
    swap_f.write_bytes(b"after!" * 25)
    with pytest.raises(Refused, match="changed"):
        hash_traversed_file(ent_swap, c_swap)

    # Descriptor identity mismatch on fstat
    swap2 = tmp_path / "swap2.bin"
    swap2.write_bytes(b"ABCD" * 10)
    c_fd = _ctx(tmp_path, swap2)
    ent_fd = inspect_target_entry(str(swap2), c_fd)
    real_fstat: Any = os.fstat

    def _fake_fstat(fd: int) -> Any:
        return type(
            "S",
            (),
            {
                "st_mode": 0o100644,
                "st_dev": 99999,
                "st_ino": 99999,
                "st_nlink": 1,
                "st_size": 40,
            },
        )()

    with monkeypatch.context() as m:
        m.setattr(os, "fstat", _fake_fstat)
        with pytest.raises(Refused, match="changed"):
            hash_traversed_file(ent_fd, c_fd)
    _ = real_fstat
    swap2.unlink()  # Proves descriptor closed cleanly even after fstat refusal!

    # Mid-stream cancellation, deadline exhaustion, and input_bytes budget exhaustion
    c_cancel = _ctx(tmp_path, f_multi)
    c_cancel.budget.cancel.set()
    with pytest.raises(KeyboardInterrupt):
        hash_traversed_file(
            inspect_target_entry(str(f_multi), _ctx(tmp_path, f_multi)), c_cancel
        )

    c_dead = _ctx(tmp_path, f_multi, limits=Limits(deadline_ms=1))
    ent_dead = inspect_target_entry(str(f_multi), _ctx(tmp_path, f_multi))
    with monkeypatch.context() as m:
        m.setattr("ustaad.core.limits.monotonic", lambda: c_dead.budget.started + 10.0)
        with pytest.raises(Refused, match="deadline"):
            hash_traversed_file(ent_dead, c_dead)

    c_small_budget = _ctx(tmp_path, f_multi, limits=Limits(input_bytes=1024))
    ent_b = inspect_target_entry(str(f_multi), _ctx(tmp_path, f_multi))
    with pytest.raises(Refused, match="input_bytes"):
        hash_traversed_file(ent_b, c_small_budget)
