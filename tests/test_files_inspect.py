"""Batch 06A.4 functional and safety tests for files inspect (I01-I24)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from ustaad.core import Effect, Mode
from ustaad.core.contracts import ExecutionContext, Grants
from ustaad.core.limits import Budget, Limits
from ustaad.core.protection import RedactionPolicy
from ustaad.core.reporting import envelope, resolve_exit
from ustaad.core.traversal import read_traversed_file_prefix
from ustaad.exit_codes import ExitCode
from ustaad.utilities.files import (
    DEFAULT_HEX_PREVIEW_BYTES,
    MAX_HEX_PREVIEW_BYTES,
    run_inspect,
)


def _ctx(
    target: Path,
    *,
    limits: Limits | None = None,
    read: bool = True,
    recursive: bool = False,
    secrets: tuple[str, ...] = (),
) -> ExecutionContext:
    return ExecutionContext(
        "files.inspect",
        target,
        target,
        Mode.INSPECT,
        Grants(
            frozenset({Effect.READ}) if read else frozenset(),
            frozenset({target}),
            recursive,
        ),
        Budget(limits=limits or Limits()),
        diagnostics=RedactionPolicy(secrets=secrets),
    )


def test_inspect_metadata_directory_allocated_timestamps_and_attrs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Covers I01, I02, I03, I04, I05, I06, I16."""
    # I01 & I16: regular file metadata without --hex omits hex preview
    f = tmp_path / "sample.PY"
    f.write_bytes(b"print('hi')\n")
    res_f = run_inspect(_ctx(f), str(f))
    assert res_f.errors == ()
    d_f = dict(res_f.data)
    assert d_f["type"] == "file"
    assert d_f["extension"] == ".py"
    assert d_f["category"] == "source"
    assert d_f["logical_size_bytes"] == len(b"print('hi')\n")
    assert d_f["is_link"] is False
    assert d_f["hardlink_count"] == 1
    assert "hex_preview" not in d_f

    # I02: directory metadata without recursive descendant scanning
    d_target = tmp_path / "dir_target"
    nested = d_target / "sub"
    nested.mkdir(parents=True)
    (nested / "leaf.txt").write_text("hidden inside", encoding="utf-8")

    scanned: list[Path] = []
    real_scandir = os.scandir

    def _spy_scandir(p: Any) -> Any:
        scanned.append(Path(p))
        return real_scandir(p)

    with monkeypatch.context() as m:
        m.setattr(os, "scandir", _spy_scandir)
        res_dir = run_inspect(_ctx(d_target, recursive=False), str(d_target))
    assert res_dir.errors == ()
    d_dir = dict(res_dir.data)
    assert d_dir["type"] == "directory"
    assert d_dir["logical_size_bytes"] == 0
    assert d_dir["is_empty"] is False
    assert sub_never_scanned(nested, scanned)

    # I03, I04, I05, I06: allocated_bytes, birthtime vs no-birthtime POSIX ctime, attrs
    real_lstat = Path.lstat

    def _stat_posix_with_blocks(self: Path) -> Any:
        s = real_lstat(self)
        if self == f:
            return SimpleNamespace(
                st_mode=0o100640,
                st_ino=s.st_ino,
                st_dev=s.st_dev,
                st_nlink=1,
                st_size=12,
                st_mtime_ns=s.st_mtime_ns,
                st_atime_ns=s.st_atime_ns,
                st_birthtime_ns=1_700_000_000_000_000_000,
                st_blocks=8,  # 4096 allocated != 12 logical
            )
        return s

    with monkeypatch.context() as m:
        m.setattr(Path, "lstat", _stat_posix_with_blocks)
        res_alloc = run_inspect(_ctx(f), str(f))
    d_alloc = dict(res_alloc.data)
    assert d_alloc["logical_size_bytes"] == 12
    assert d_alloc["allocated_size_bytes"] == 4096
    assert d_alloc["created"] is not None
    assert d_alloc["permissions_mode"] == "0640"
    assert d_alloc["file_attributes"] is None

    def _stat_posix_no_birth(self: Path) -> Any:
        s = real_lstat(self)
        if self == f:
            return SimpleNamespace(
                st_mode=0o100644,
                st_ino=s.st_ino,
                st_dev=s.st_dev,
                st_nlink=1,
                st_size=12,
                st_mtime_ns=s.st_mtime_ns,
                st_ctime=1_700_000_000.0,  # POSIX ctime MUST NOT become created
                st_atime_ns=0,
                st_file_attributes=0x1 | 0x20,  # READONLY | ARCHIVE
            )
        return s

    with monkeypatch.context() as m:
        m.setattr(Path, "lstat", _stat_posix_no_birth)
        m.setattr("ustaad.core.traversal._IS_WINDOWS", False)
        res_nobirth = run_inspect(_ctx(f), str(f))
    d_nb = dict(res_nobirth.data)
    assert d_nb["created"] is None
    assert d_nb["allocated_size_bytes"] is None
    assert d_nb["accessed"] is None
    assert d_nb["file_attributes"] == ["READONLY", "ARCHIVE"]


def sub_never_scanned(nested: Path, scanned: list[Path]) -> bool:
    return nested not in scanned


@pytest.mark.parametrize(
    ("filename", "payload", "expected_id"),
    [
        ("pic.png", b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR", "png"),
        ("pic.jpg", b"\xff\xd8\xff\xe0\x00\x10JFIF", "jpeg"),
        ("anim.gif", b"GIF89a\x01\x00", "gif"),
        ("photo.webp", b"RIFF\x10\x00\x00\x00WEBP", "webp"),
        ("doc.pdf", b"%PDF-1.7\n", "pdf"),
        ("arc.gz", b"\x1f\x8b\x08\x00\x00\x00\x00\x00", "gzip"),
        ("arc.bz2", b"BZh91AY&SY", "bzip2"),
        ("arc.xz", b"\xfd7zXZ\x00\x00\x04", "xz"),
        ("arc.7z", b"7z\xbc\xaf\x27\x1c\x00\x04", "7z"),
        ("arc.rar", b"Rar!\x1a\x07\x01\x00\x00", "rar"),
        ("data.sqlite", b"SQLite format 3\x00\x10\x00", "sqlite"),
        ("prog.elf", b"\x7fELF\x02\x01\x01\x00", "elf"),
        (
            "app.exe",
            b"MZ" + (b"\x00" * 58) + (64).to_bytes(4, "little") + b"PE\x00\x00\x4c\x01",
            "pe",
        ),
    ],
)
def test_inspect_signatures_mismatches_and_zip_container(
    tmp_path: Path, filename: str, payload: bytes, expected_id: str
) -> None:
    """Covers I07, I08, I09, I10."""
    p = tmp_path / filename
    p.write_bytes(payload)
    res = run_inspect(_ctx(p), str(p))
    assert res.errors == ()
    sig = cast(dict[str, Any], dict(res.data)["signature"])
    assert sig["id"] == expected_id
    assert sig["extension_mismatch"] is False

    # I08: truncated PNG header & unknown random binary
    trunc = tmp_path / "trunc.bin"
    trunc.write_bytes(b"\x89PNG")
    res_tr = run_inspect(_ctx(trunc), str(trunc))
    assert cast(dict[str, Any], dict(res_tr.data)["signature"])["id"] == "unknown"
    assert (
        "truncated"
        in cast(dict[str, Any], dict(res_tr.data)["signature"])["evidence"].lower()
    )

    # I09: extension/signature mismatch (.png containing PDF)
    fake_png = tmp_path / "fake.png"
    fake_png.write_bytes(b"%PDF-1.5\n")
    res_mis = run_inspect(_ctx(fake_png), str(fake_png))
    sig_mis = cast(dict[str, Any], dict(res_mis.data)["signature"])
    assert sig_mis["id"] == "pdf"
    assert sig_mis["extension_mismatch"] is True
    assert any("conflicts" in w for w in res_mis.warnings)

    # I10: ZIP container (even named .docx) must not over-claim inner Office format
    zip_doc = tmp_path / "bundle.docx"
    zip_doc.write_bytes(b"PK\x03\x04\x14\x00\x00\x00")
    res_zip = run_inspect(_ctx(zip_doc), str(zip_doc))
    sig_zip = cast(dict[str, Any], dict(res_zip.data)["signature"])
    assert sig_zip["id"] == "zip"
    assert sig_zip["label"] == "ZIP container"
    assert sig_zip["extension_mismatch"] is False


def test_inspect_encoding_boms_multibyte_boundary_and_hex_preview(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Covers I11, I12, I13, I14, I15, I17, I18, I19, I20, I21."""
    assert DEFAULT_HEX_PREVIEW_BYTES == 256
    assert MAX_HEX_PREVIEW_BYTES == 4096

    # I11: supported BOMs (UTF-8 BOM, UTF-16 LE, UTF-32 LE)
    for name, content, exp_bom in (
        ("u8.txt", b"\xef\xbb\xbfhello", "UTF-8 BOM"),
        ("u16.txt", b"\xff\xfeh\x00i\x00", "UTF-16 LE"),
        ("u32.txt", b"\xff\xfe\x00\x00h\x00\x00\x00", "UTF-32 LE"),
    ):
        fp = tmp_path / name
        fp.write_bytes(content)
        d = dict(run_inspect(_ctx(fp), str(fp)).data)
        assert cast(dict[str, Any], d["encoding"])["bom"] == exp_bom
        assert cast(dict[str, Any], d["encoding"])["confidence"] == "Confirmed"

    # I12: ASCII-compatible & valid UTF-8
    asc = tmp_path / "asc.txt"
    asc.write_bytes(b"plain ascii\n")
    enc_asc = cast(
        dict[str, Any], dict(run_inspect(_ctx(asc), str(asc)).data)["encoding"]
    )
    assert enc_asc["detected"] == "ascii-compatible"

    u8 = tmp_path / "utf8.txt"
    u8.write_text("café \u2603", encoding="utf-8")
    enc_u8 = cast(dict[str, Any], dict(run_inspect(_ctx(u8), str(u8)).data)["encoding"])
    assert enc_u8["detected"] == "utf-8"

    # I13: binary & ambiguous/invalid bytes never silently classified as Latin-1
    bin_f = tmp_path / "bin.dat"
    bin_f.write_bytes(b"\x00\x01\x80\xff")
    enc_bin = cast(
        dict[str, Any], dict(run_inspect(_ctx(bin_f), str(bin_f)).data)["encoding"]
    )
    assert enc_bin["classification"] == "binary"
    assert enc_bin["detected"] is None

    # I14 & I15: sample boundaries cut 4-byte emoji mid-sequence (512 & 4096 bytes)
    big_512 = tmp_path / "boundary512.txt"
    emoji = "🚀".encode()
    big_512.write_bytes(b"a" * 510 + emoji + b"end\n")
    res_b = run_inspect(_ctx(big_512), str(big_512))
    d_b = dict(res_b.data)
    enc_b = cast(dict[str, Any], d_b["encoding"])
    assert d_b["sample_truncated"] is True
    assert d_b["sample_based"] is True
    assert enc_b["detected"] == "utf-8"
    assert enc_b["incomplete_boundary_sequence"] is True
    assert any("bounded prefix" in lim for lim in res_b.limitations)

    big_4096 = tmp_path / "boundary4096.txt"
    big_4096.write_bytes(b"a" * 4094 + emoji + b"end\n")
    res_b4k = run_inspect(
        _ctx(big_4096), str(big_4096), hex_preview=True, hex_bytes=4096
    )
    enc_b4k = cast(dict[str, Any], dict(res_b4k.data)["encoding"])
    assert enc_b4k["detected"] == "utf-8"
    assert enc_b4k["incomplete_boundary_sequence"] is True

    # I17, I18, I19, I20, I21: single shared read, exact hex offsets, empty/short/zero
    hex_f = tmp_path / "hex.bin"
    hex_f.write_bytes(b"Hello\x00\x1bWorld!")
    read_calls = 0

    def _counting_reader(*args: Any, **kwargs: Any) -> bytes:
        nonlocal read_calls
        read_calls += 1
        return read_traversed_file_prefix(*args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(
            "ustaad.utilities.files._inspect.read_traversed_file_prefix",
            _counting_reader,
        )
        res_hex = run_inspect(_ctx(hex_f), str(hex_f), hex_preview=True, hex_bytes=16)
    assert read_calls == 1  # Single shared bounded read for sig + encoding + hex!
    d_hx = dict(res_hex.data)
    hx = cast(dict[str, Any], d_hx["hex_preview"])
    assert hx["requested_bytes"] == 16
    assert hx["returned_bytes"] == 13
    assert hx["lines"][0].startswith("00000000  48 65 6c 6c 6f 00 1b 57")
    assert "|Hello..World!|" in hx["lines"][0]
    assert "\x1b" not in hx["lines"][0]
    assert any("expose sensitive" in w for w in res_hex.warnings)

    # I18: empty file and explicit --hex --bytes 0
    emp_f = tmp_path / "empty.bin"
    emp_f.write_bytes(b"")
    assert (
        cast(
            dict[str, Any],
            dict(run_inspect(_ctx(emp_f), str(emp_f), hex_preview=True).data)[
                "hex_preview"
            ],
        )["returned_bytes"]
        == 0
    )
    res_z = run_inspect(_ctx(hex_f), str(hex_f), hex_preview=True, hex_bytes=0)
    assert cast(dict[str, Any], dict(res_z.data)["hex_preview"])["returned_bytes"] == 0

    # I19: negative, > 4096, and --bytes without --hex rejected with USAGE_ERROR
    bad_cases: tuple[tuple[bool, int], ...] = (
        (True, -1),
        (True, 4097),
        (False, 16),
    )
    for hp, hb in bad_cases:
        err_r = run_inspect(_ctx(hex_f), str(hex_f), hex_preview=hp, hex_bytes=hb)
        assert err_r.errors[0].code == ExitCode.USAGE_ERROR

    # Budget refusal when requested preview > input_bytes budget
    over_budget = run_inspect(
        _ctx(hex_f, limits=Limits(input_bytes=4)),
        str(hex_f),
        hex_preview=True,
        hex_bytes=16,
    )
    assert over_budget.errors[0].code == ExitCode.SAFETY_REFUSAL

    # I20: large file (128 KiB) preview only reads sample_cap bytes, never whole file
    large_f = tmp_path / "large.bin"
    large_f.write_bytes(b"Z" * 131_072)
    res_lg = run_inspect(_ctx(large_f), str(large_f), hex_preview=True, hex_bytes=32)
    assert dict(res_lg.data)["sample_bytes"] == 512
    assert (
        cast(dict[str, Any], dict(res_lg.data)["hex_preview"])["returned_bytes"] == 32
    )


def test_inspect_safety_identity_change_protected_links_and_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Covers I22, I23, I24, R01-R06."""
    # I22: home, protected .git, unauthorized read
    git_dir = tmp_path / ".git"
    git_dir.mkdir()
    assert (
        run_inspect(_ctx(git_dir), str(git_dir)).errors[0].code
        == ExitCode.SAFETY_REFUSAL
    )
    assert (
        run_inspect(_ctx(Path.home()), str(Path.home())).errors[0].code
        == ExitCode.SAFETY_REFUSAL
    )
    f = tmp_path / "doc.txt"
    f.write_text("safe text", encoding="utf-8")
    assert (
        run_inspect(_ctx(f, read=False), str(f)).errors[0].code
        == ExitCode.SAFETY_REFUSAL
    )

    # Link target refused
    link = tmp_path / "link.txt"
    try:
        link.symlink_to(f)
    except OSError:
        pass
    else:
        assert (
            run_inspect(_ctx(link), str(link)).errors[0].code == ExitCode.SAFETY_REFUSAL
        )

    # I23: identity swap mid-inspection aborts cleanly with zero content-derived data
    other = tmp_path / "other.txt"
    other.write_text("completely different longer text", encoding="utf-8")
    real_lstat = Path.lstat
    calls = 0

    def _swap_lstat(self: Path) -> Any:
        nonlocal calls
        if self == f:
            calls += 1
            if calls >= 2:
                return real_lstat(other)
        return real_lstat(self)

    with monkeypatch.context() as m:
        m.setattr(Path, "lstat", _swap_lstat)
        res_swap = run_inspect(_ctx(f), str(f), hex_preview=True, hex_bytes=8)
    assert res_swap.errors[0].code == ExitCode.SAFETY_REFUSAL
    assert res_swap.data == ()

    # Cancellation & deadline enforced
    c_ctx = _ctx(f)
    c_ctx.budget.cancel.set()
    with pytest.raises(KeyboardInterrupt):
        run_inspect(c_ctx, str(f))

    # I24: JSON envelope valid with integer logical size and no ANSI
    res_ok = run_inspect(_ctx(f), str(f), hex_preview=True, hex_bytes=4)
    env = json.loads(json.dumps(envelope(res_ok)))
    assert env["schema_version"] == "1.0"
    assert env["command_id"] == "files.inspect"
    assert isinstance(env["data"]["logical_size_bytes"], int)
    assert "\x1b[" not in json.dumps(env)


def test_inspect_checksum_integration_accounting_and_partial_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Batch 06B 12.7: inspect --checksum single read, algorithms, partial errors."""
    import hashlib

    sample = tmp_path / "chk.bin"
    payload = b"\x89PNG\r\n\x1a\n" + b"X" * 70_000
    sample.write_bytes(payload)

    # Default inspect never runs full-file hashing
    res_def = run_inspect(_ctx(sample), str(sample))
    assert "checksum" not in dict(res_def.data)

    # Explicit SHA-256 + --hex uses ONE streaming read and charges once
    open_calls = 0
    orig_open: Any = Path.open

    def _counting_open(self: Path, *args: Any, **kwargs: Any) -> Any:
        nonlocal open_calls
        if self == sample:
            open_calls += 1
        return orig_open(self, *args, **kwargs)

    c_cs = _ctx(sample)
    with monkeypatch.context() as m:
        m.setattr(Path, "open", _counting_open)
        res_cs = run_inspect(
            c_cs, str(sample), hex_preview=True, hex_bytes=8, checksum=True
        )
    assert open_calls == 1
    assert c_cs.budget.used("input_bytes") == len(payload)
    d_cs = dict(res_cs.data)
    cs_info = cast(dict[str, Any], d_cs["checksum"])
    assert cs_info["algorithm"] == "sha256"
    assert cs_info["digest"] == hashlib.sha256(payload).hexdigest()
    assert cast(dict[str, Any], d_cs["hex_preview"])["returned_bytes"] == 8
    assert cast(dict[str, Any], d_cs["signature"])["id"] == "png"

    # Alternative algorithm & empty file
    empty_f = tmp_path / "emp.txt"
    empty_f.write_bytes(b"")
    res_e = run_inspect(_ctx(empty_f), str(empty_f), checksum=True, algorithm="sha512")
    assert (
        cast(dict[str, Any], dict(res_e.data)["checksum"])["digest"]
        == hashlib.sha512(b"").hexdigest()
    )

    # Reject --algorithm without --checksum and directory --checksum
    assert (
        run_inspect(_ctx(sample), str(sample), checksum=False, algorithm="sha256")
        .errors[0]
        .code
        == ExitCode.USAGE_ERROR
    )
    sub = tmp_path / "adir"
    sub.mkdir()
    assert (
        run_inspect(_ctx(sub), str(sub), checksum=True).errors[0].code
        == ExitCode.USAGE_ERROR
    )

    # Budget exhaustion preserves metadata while marking checksum unavailable
    res_part = run_inspect(
        _ctx(sample, limits=Limits(input_bytes=1024)),
        str(sample),
        checksum=True,
    )
    dp = dict(res_part.data)
    assert dp["logical_size_bytes"] == len(payload)
    cs_dp = cast(dict[str, Any], dp["checksum"])
    assert cs_dp["digest"] is None and cs_dp["status"] == "unavailable"
    assert dp["complete"] is False
    assert resolve_exit(res_part) == ExitCode.PARTIAL_FAILURE

    # Cancellation during checksum preserves partial metadata cleanly
    c_int = _ctx(sample)
    orig_cp = c_int.budget.checkpoint
    calls = 0

    def _cancel_mid() -> None:
        nonlocal calls
        calls += 1
        if calls >= 4:
            c_int.budget.cancel.set()
        orig_cp()

    with monkeypatch.context() as m:
        m.setattr(c_int.budget, "checkpoint", _cancel_mid)
        res_int = run_inspect(c_int, str(sample), checksum=True)
    assert resolve_exit(res_int) == ExitCode.USER_INTERRUPTED
    assert (
        cast(dict[str, Any], dict(res_int.data)["checksum"])["status"] == "interrupted"
    )
