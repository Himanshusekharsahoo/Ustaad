"""Batch 06A.4 functional and safety tests for files diff (D01-D41)."""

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
from ustaad.core.reporting import envelope, resolve_exit
from ustaad.core.traversal import (
    STREAM_CHUNK_BYTES,
    TraversalEntry,
    compare_traversed_files_streaming,
    inspect_target_entry,
)
from ustaad.exit_codes import ExitCode
from ustaad.utilities.files import InventoryOptions, run_diff


def _ctx(
    root: Path,
    *targets: Path,
    recursive: bool = True,
    limits: Limits | None = None,
    read: bool = True,
) -> ExecutionContext:
    tset = frozenset(targets) if targets else frozenset({root})
    return ExecutionContext(
        "files.diff",
        root,
        root,
        Mode.INSPECT,
        Grants(frozenset({Effect.READ}) if read else frozenset(), tset, recursive),
        Budget(limits=limits or Limits()),
    )


def test_file_vs_file_metadata_and_streaming_content_diff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Covers D01-D15, D36."""
    left = tmp_path / "left.bin"
    right = tmp_path / "right.bin"
    left.write_bytes(b"ABCD" * 10)
    right.write_bytes(b"WXYZ" * 10)  # Same size (40), different bytes!
    os.utime(left, (1_700_000_000.0, 1_700_000_000.0))
    os.utime(right, (1_700_000_000.0, 1_700_000_000.0))

    # D01 & D04: metadata equal does NOT open files or claim content equality
    orig_open: Any = Path.open

    def _no_open(self: Path, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError(f"metadata diff unexpectedly opened {self}")

    with monkeypatch.context() as m:
        m.setattr(Path, "open", _no_open)
        r_meta_eq = run_diff(
            _ctx(tmp_path, left, right, recursive=False),
            str(left),
            str(right),
            "metadata",
        )
    d_eq = dict(r_meta_eq.data)
    assert r_meta_eq.errors == ()
    assert d_eq["changed_count"] == 0
    assert d_eq["unchanged_count"] == 1
    assert d_eq["metadata_only"] is True
    assert d_eq["verified_byte_equal"] is False
    assert any(
        "does not verify identical byte contents" in lim
        for lim in r_meta_eq.limitations
    )

    # D08: content mode catches equal-size different-bytes!
    r_cnt_diff = run_diff(
        _ctx(tmp_path, left, right, recursive=False), str(left), str(right), "content"
    )
    assert dict(r_cnt_diff.data)["changed_count"] == 1
    assert dict(r_cnt_diff.data)["verified_byte_equal"] is False

    # D02 & D03: different size and different mtime by metadata
    os.utime(right, (1_700_000_100.0, 1_700_000_100.0))
    r_mtime = run_diff(
        _ctx(tmp_path, left, right, recursive=False), str(left), str(right), "metadata"
    )
    assert "modified" in cast(dict[str, Any], dict(r_mtime.data)["evidence"])["reasons"]

    right.write_bytes(b"shorter")
    r_sz = run_diff(
        _ctx(tmp_path, left, right, recursive=False), str(left), str(right), "metadata"
    )
    ev_sz = cast(dict[str, Any], dict(r_sz.data)["evidence"])
    assert "size" in ev_sz["reasons"]

    # D05 & D06: empty files & identical binary files by content
    el, er = tmp_path / "el.bin", tmp_path / "er.bin"
    el.write_bytes(b"")
    er.write_bytes(b"")
    assert (
        dict(
            run_diff(
                _ctx(tmp_path, el, er, recursive=False), str(el), str(er), "content"
            ).data
        )["verified_byte_equal"]
        is True
    )

    bl, br = tmp_path / "bl.bin", tmp_path / "br.bin"
    bl.write_bytes(b"\x00\xff\x10\x20" * 500)
    br.write_bytes(b"\x00\xff\x10\x20" * 500)
    assert (
        dict(
            run_diff(
                _ctx(tmp_path, bl, br, recursive=False), str(bl), str(br), "content"
            ).data
        )["verified_byte_equal"]
        is True
    )

    # D07: different sizes detected early by content
    br.write_bytes(b"\x00\xff")
    assert (
        dict(
            run_diff(
                _ctx(tmp_path, bl, br, recursive=False), str(bl), str(br), "content"
            ).data
        )["changed_count"]
        == 1
    )

    # D09, D10, D11: chunk boundary diff, final chunk diff, early stop + identity check
    csize = STREAM_CHUNK_BYTES  # 65_536
    base = bytearray(b"A" * (csize * 2 + 128))
    cl = tmp_path / "chunk_l.bin"
    cr = tmp_path / "chunk_r.bin"

    # Difference right at chunk boundary csize (chunk 2 byte 0) -> stops before chunk 3!
    alt_boundary = bytearray(base)
    alt_boundary[csize] = ord("B")
    cl.write_bytes(base)
    cr.write_bytes(alt_boundary)
    c_early = _ctx(
        tmp_path, cl, cr, recursive=False, limits=Limits(input_bytes=csize * 5)
    )
    res_early = run_diff(c_early, str(cl), str(cr), "content")
    assert dict(res_early.data)["changed_count"] == 1
    # Early termination stopped after 2nd chunk read from each side (< full 2*len bytes)
    assert c_early.budget._used.get("input_bytes", 0) <= csize * 4  # pyright: ignore[reportPrivateUsage]

    # Difference in final chunk (last byte)
    alt_last = bytearray(base)
    alt_last[-1] = ord("Z")
    cr.write_bytes(alt_last)
    res_last = run_diff(
        _ctx(tmp_path, cl, cr, recursive=False), str(cl), str(cr), "content"
    )
    assert dict(res_last.data)["changed_count"] == 1

    # D12: shared byte budget across BOTH inputs enforces Limit
    res_b_over = run_diff(
        _ctx(tmp_path, cl, cr, recursive=False, limits=Limits(input_bytes=64)),
        str(cl),
        str(cr),
        "content",
    )
    assert res_b_over.errors[0].code == ExitCode.SAFETY_REFUSAL

    # D13 & D14: identity change during early-terminated or complete read fails safely!
    other = tmp_path / "swap.bin"
    other.write_bytes(b"different content")
    real_lstat = Path.lstat
    r_calls = 0

    def _swap_right(self: Path) -> Any:
        nonlocal r_calls
        if self == cr:
            r_calls += 1
            if r_calls >= 2:
                return real_lstat(other)
        return real_lstat(self)

    with monkeypatch.context() as m:
        m.setattr(Path, "lstat", _swap_right)
        res_swap = run_diff(
            _ctx(tmp_path, cl, cr, recursive=False), str(cl), str(cr), "content"
        )
    assert res_swap.errors[0].code == ExitCode.SAFETY_REFUSAL
    assert res_swap.data == ()

    # Unavailable mtime in metadata mode reports indeterminate, never equality
    def _zero_mtime(self: Path) -> Any:
        s = real_lstat(self)
        if self == left:
            return SimpleNamespace(
                st_mode=s.st_mode,
                st_ino=s.st_ino,
                st_dev=s.st_dev,
                st_nlink=1,
                st_size=s.st_size,
                st_mtime_ns=0,
                st_file_attributes=getattr(s, "st_file_attributes", 0),
            )
        return s

    with monkeypatch.context() as m:
        m.setattr(Path, "lstat", _zero_mtime)
        res_zm = run_diff(
            _ctx(tmp_path, left, left, recursive=False),
            str(left),
            str(left),
            "metadata",
        )
    assert dict(res_zm.data)["indeterminate_count"] == 1
    assert dict(res_zm.data)["complete"] is False

    # D15: file vs directory rejected cleanly
    d_only = tmp_path / "dir_only"
    d_only.mkdir()
    res_mm = run_diff(
        _ctx(tmp_path, left, d_only, recursive=True), str(left), str(d_only)
    )
    assert res_mm.errors[0].code == ExitCode.USAGE_ERROR
    _ = orig_open


def test_directory_diff_classifications_filters_paths_and_indeterminate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Covers D16-D35, D38-D41."""
    left = tmp_path / "left_dir"
    right = tmp_path / "right_dir"
    for d in (left, right):
        (d / "sub" / "deep").mkdir(parents=True)
        (d / ".git").mkdir()
        (d / ".git" / "internal").write_text("x", encoding="utf-8")

    # Shared files, added, removed, changed, type conflict, hidden, unicode
    (left / "same.txt").write_bytes(b"same")
    (right / "same.txt").write_bytes(b"same")
    os.utime(left / "same.txt", (1_700_000_000.0, 1_700_000_000.0))
    os.utime(right / "same.txt", (1_700_000_000.0, 1_700_000_000.0))

    (left / "changed.txt").write_bytes(b"v1")
    (right / "changed.txt").write_bytes(b"v2")
    (left / "removed.txt").write_bytes(b"only-left")
    (right / "added.txt").write_bytes(b"only-right")
    (left / "conflict").write_bytes(b"file-on-left")
    (right / "conflict").mkdir()
    (left / ".hidden_l").write_bytes(b"h1")
    (right / ".hidden_r").write_bytes(b"h2")
    (left / "sub" / "nested_changed.txt").write_bytes(b"old")
    (right / "sub" / "nested_changed.txt").write_bytes(b"new!")
    (left / "sub" / "deep" / "grand.txt").write_bytes(b"g1")
    (right / "sub" / "deep" / "grand.txt").write_bytes(b"g2")
    (left / "naïve_ü.txt").write_bytes(b"u")
    (right / "naïve_ü.txt").write_bytes(b"u!")

    # D16: identical directory comparison
    res_ident = run_diff(
        _ctx(tmp_path, left, left),
        str(left),
        str(left),
        "content",
        InventoryOptions(recursive=True),
    )
    di = dict(res_ident.data)
    assert (
        di["added_count"] == 0 and di["removed_count"] == 0 and di["changed_count"] == 0
    )
    assert di["complete"] is True

    # D22: non-recursive excludes nested_changed.txt & deep/grand.txt
    res_nr = run_diff(
        _ctx(tmp_path, left, right),
        str(left),
        str(right),
        "content",
        InventoryOptions(recursive=False),
    )
    dnr = dict(res_nr.data)
    assert dnr["added_count"] == 1
    assert dnr["removed_count"] == 1
    assert dnr["type_conflict_count"] == 1
    assert dnr["changed_count"] == 2  # changed.txt, naïve_ü.txt
    assert not any(
        "nested_changed.txt" in str(it["path"])
        for it in cast(list[dict[str, Any]], dnr["items"])
    )
    # D33: matching 'sub' directory notes presence only, not recursive subtree equality
    assert any("presence only" in lim for lim in res_nr.limitations)

    # D23 & D24 & D29: recursive & depth=1 vs depth=None
    res_d1 = run_diff(
        _ctx(tmp_path, left, right),
        str(left),
        str(right),
        "content",
        InventoryOptions(recursive=True, depth=1),
    )
    assert not any(
        "nested_changed.txt" in str(it["path"])
        for it in cast(list[dict[str, Any]], dict(res_d1.data)["items"])
    )

    res_rec = run_diff(
        _ctx(tmp_path, left, right),
        str(left),
        str(right),
        "content",
        InventoryOptions(recursive=True),
    )
    drec = dict(res_rec.data)
    assert (
        drec["changed_count"] == 4
    )  # changed.txt, naïve_ü.txt, nested_changed, deep/grand
    assert any(
        it["path"] == "naïve_ü.txt" and it["classification"] == "changed"
        for it in cast(list[dict[str, Any]], drec["items"])
    )

    # D25 & D26: include/exclude, hidden, mandatory exclusions
    res_inc = run_diff(
        _ctx(tmp_path, left, right),
        str(left),
        str(right),
        "metadata",
        InventoryOptions(
            recursive=True,
            include=("*.txt",),
            exclude=("*grand*",),
            include_hidden=True,
        ),
    )
    inc_paths = {
        it["path"] for it in cast(list[dict[str, Any]], dict(res_inc.data)["items"])
    }
    assert ".git/internal" not in inc_paths
    assert "sub/deep/grand.txt" not in inc_paths
    assert (
        ".hidden_l" not in inc_paths
    )  # include=("*.txt",) filtered out .hidden_l/.hidden_r

    # D27 & D28: asymmetric gitignore -> absent side gitignored = indeterminate!
    (left / ".gitignore").write_text("asym.txt\n", encoding="utf-8")
    (left / "asym.txt").write_bytes(b"ignored-on-left-only")
    (right / "asym.txt").write_bytes(b"ignored-on-left-only")
    res_asym = run_diff(
        _ctx(tmp_path, left, right),
        str(left),
        str(right),
        "metadata",
        InventoryOptions(recursive=False),
    )
    das = dict(res_asym.data)
    assert any(
        it["path"] == "asym.txt" and it["classification"] == "indeterminate"
        for it in cast(list[dict[str, Any]], das["items"])
    )
    assert das["complete"] is False

    # D31: metadata-only directory diff does not open regular files
    (left / ".gitignore").unlink()
    (left / "asym.txt").unlink()
    (right / "asym.txt").unlink()
    orig_open: Any = Path.open

    def _no_regular_open(self: Path, *args: Any, **kwargs: Any) -> Any:
        if self.name != ".gitignore":
            raise AssertionError(f"metadata dir diff opened {self}")
        return orig_open(self, *args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(Path, "open", _no_regular_open)
        res_dir_meta = run_diff(
            _ctx(tmp_path, left, right),
            str(left),
            str(right),
            "metadata",
            InventoryOptions(recursive=True),
        )
    assert res_dir_meta.errors == ()

    # D30: case-distinct & normalization-distinct paths never silently collapsed
    case_l = tmp_path / "cl"
    case_r = tmp_path / "cr"
    case_l.mkdir()
    case_r.mkdir()
    # Verify duplicate & normalization-distinct rel_paths via _diff._index_entries
    from ustaad.core.traversal import TraversalResult
    from ustaad.utilities.files._diff import (
        _index_entries,  # pyright: ignore[reportPrivateUsage]
    )

    e_nfc = TraversalEntry(
        case_l / "café", "cafe\u0301", "café", False, 1, 1, (1, 1), 1, 1, ()
    )
    e_nfd = TraversalEntry(
        case_l / "café2", "caf\u00e9", "café", False, 1, 1, (1, 2), 1, 1, ()
    )
    mapped, dups = _index_entries(TraversalResult(case_l, False, (e_nfc, e_nfd), ()))
    assert len(mapped) == 2 and dups == set()
    e_dup = TraversalEntry(
        case_l / "dup", "caf\u00e9", "dup", False, 1, 1, (1, 3), 1, 1, ()
    )
    mapped2, dups2 = _index_entries(TraversalResult(case_l, False, (e_nfd, e_dup), ()))
    assert "caf\u00e9" in dups2 and "caf\u00e9" not in mapped2

    # D34 & D35: unreadable subdir makes left incomplete -> only-right indeterminate!
    real_scandir = os.scandir

    def _deny_left_sub(p: Any) -> Any:
        if Path(p) == left / "sub":
            raise PermissionError("denied")
        return real_scandir(p)

    with monkeypatch.context() as m:
        m.setattr(os, "scandir", _deny_left_sub)
        res_inc_inv = run_diff(
            _ctx(tmp_path, left, right),
            str(left),
            str(right),
            "metadata",
            InventoryOptions(recursive=True),
        )
    d_inc_inv = dict(res_inc_inv.data)
    assert d_inc_inv["left_complete"] is False
    assert d_inc_inv["complete"] is False
    assert int(cast(int, d_inc_inv["indeterminate_count"])) >= 1
    assert resolve_exit(res_inc_inv) == ExitCode.PARTIAL_FAILURE

    # D38, D39, D40, D41: deterministic order, limit=2 truncation, limit=0 summary, JSON
    res_lim2 = run_diff(
        _ctx(tmp_path, left, right),
        str(left),
        str(right),
        "content",
        InventoryOptions(recursive=True, limit=2),
    )
    dl2 = dict(res_lim2.data)
    assert dl2["returned_details"] == 2
    assert int(cast(int, dl2["omitted_details"])) > 0
    assert dl2["truncated"] is True
    assert dl2["changed_count"] == 4  # Totals unaffected by display limit
    res_lim0 = run_diff(
        _ctx(tmp_path, left, right),
        str(left),
        str(right),
        "content",
        InventoryOptions(recursive=True, limit=0),
    )
    dl0 = dict(res_lim0.data)
    assert dl0["returned_details"] == 0 and dl0["items"] == []
    assert dl0["changed_count"] == 4 and dl0["added_count"] == 1
    env_diff = json.loads(json.dumps(envelope(res_lim2)))
    assert env_diff["schema_version"] == "1.0"
    assert env_diff["command_id"] == "files.diff"


def test_directory_diff_shared_budget_and_exhaustion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Covers D36 & D37: one shared budget across both roots & multi-file exhaustion."""
    left = tmp_path / "bl"
    right = tmp_path / "br"
    left.mkdir()
    right.mkdir()
    for i in range(4):
        (left / f"f{i}.bin").write_bytes(b"X" * 100)
        (right / f"f{i}.bin").write_bytes(b"X" * 100)

    # Budget allows ~2 file pairs (400 bytes total across both sides), then exhausts!
    res_ex = run_diff(
        _ctx(tmp_path, left, right, limits=Limits(input_bytes=450)),
        str(left),
        str(right),
        "content",
    )
    dex = dict(res_ex.data)
    assert int(cast(int, dex["unchanged_count"])) >= 1  # Verified pairs preserved
    assert (
        int(cast(int, dex["indeterminate_count"])) >= 1
    )  # Exhausted + skipped pairs marked indeterminate
    assert dex["complete"] is False
    assert res_ex.errors[0].code == ExitCode.SAFETY_REFUSAL
    assert resolve_exit(res_ex) == ExitCode.PARTIAL_FAILURE

    # R06: verify descriptor cleanup on mid-stream failure (files remain unlocked)
    fail_l = tmp_path / "fd_l.bin"
    fail_r = tmp_path / "fd_r.bin"
    fail_l.write_bytes(b"ABCD" * 10)
    fail_r.write_bytes(b"ABCD" * 10)
    c_fd = _ctx(tmp_path, fail_l, fail_r, recursive=False)
    e_fl = inspect_target_entry(str(fail_l), c_fd)
    e_fr = inspect_target_entry(str(fail_r), c_fd)
    opened_streams: list[Any] = []
    real_open: Any = Path.open

    def _tracking_open(self: Path, *args: Any, **kwargs: Any) -> Any:
        stream: Any = real_open(self, *args, **kwargs)
        opened_streams.append(stream)
        return stream

    orig_checkpoint = c_fd.budget.checkpoint
    calls = 0

    def _mid_stream_abort() -> None:
        nonlocal calls
        calls += 1
        orig_checkpoint()
        if calls >= 2:
            raise RuntimeError("simulated mid-stream abort")

    with monkeypatch.context() as m:
        m.setattr(Path, "open", _tracking_open)
        m.setattr(c_fd.budget, "checkpoint", _mid_stream_abort)
        with pytest.raises(RuntimeError, match="simulated mid-stream abort"):
            compare_traversed_files_streaming(e_fl, e_fr, c_fd)
    assert len(opened_streams) == 2
    assert all(s.closed for s in opened_streams)
    fail_l.unlink()
    fail_r.unlink()


def test_diff_checksum_mode_files_directories_and_safety(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Batch 06B 12.8: diff --by checksum across files and directories."""
    fa = tmp_path / "a.bin"
    fb = tmp_path / "b.bin"
    fc = tmp_path / "c.bin"
    fd = tmp_path / "d_longer.bin"
    fa.write_bytes(b"hello!")
    fb.write_bytes(b"hello!")
    fc.write_bytes(b"HELLO!")
    fd.write_bytes(b"much longer")

    # Matching checksums: checksum_equal=True, verified_byte_equal=None
    r_eq = run_diff(
        _ctx(tmp_path, fa, fb, recursive=False),
        str(fa),
        str(fb),
        "checksum",
    )
    deq = dict(r_eq.data)
    assert resolve_exit(r_eq) == ExitCode.SUCCESS
    assert deq["algorithm"] == "sha256"
    assert deq["checksum_equal"] is True
    assert deq["verified_byte_equal"] is None
    assert any("byte-for-byte" in lim for lim in r_eq.limitations)

    # Same size, different digest -> changed (sha512)
    r_neq = run_diff(
        _ctx(tmp_path, fa, fc, recursive=False),
        str(fa),
        str(fc),
        "checksum",
        algorithm="sha512",
    )
    assert resolve_exit(r_neq) == ExitCode.SUCCESS
    assert dict(r_neq.data)["changed_count"] == 1
    assert dict(r_neq.data)["checksum_equal"] is False

    # Size mismatch shortcut does NOT fabricate checksum values
    r_sz = run_diff(
        _ctx(tmp_path, fa, fd, recursive=False),
        str(fa),
        str(fd),
        "checksum",
    )
    dsz = dict(r_sz.data)
    assert dsz["changed_count"] == 1
    ev_sz = cast(dict[str, Any], dsz["evidence"])
    assert ev_sz["left_checksum"] is None
    assert ev_sz["reason"] == "size"

    # Reject --algorithm on metadata/content modes and invalid algorithm
    assert (
        run_diff(
            _ctx(tmp_path, fa, fb, recursive=False),
            str(fa),
            str(fb),
            "metadata",
            algorithm="sha256",
        )
        .errors[0]
        .code
        == ExitCode.USAGE_ERROR
    )
    assert (
        run_diff(
            _ctx(tmp_path, fa, fb, recursive=False),
            str(fa),
            str(fb),
            "checksum",
            algorithm="badalg",
        )
        .errors[0]
        .code
        == ExitCode.USAGE_ERROR
    )

    # Directory --by checksum preserves added/removed/changed/unchanged/indeterminate
    d1 = tmp_path / "cs_l"
    d2 = tmp_path / "cs_r"
    d1.mkdir()
    d2.mkdir()
    (d1 / "same.txt").write_bytes(b"same")
    (d2 / "same.txt").write_bytes(b"same")
    (d1 / "diff.txt").write_bytes(b"1111")
    (d2 / "diff.txt").write_bytes(b"2222")
    (d1 / "rem.txt").write_bytes(b"r")
    (d2 / "add.txt").write_bytes(b"a")

    r_dir = run_diff(
        _ctx(tmp_path, d1, d2),
        str(d1),
        str(d2),
        "checksum",
        InventoryOptions(recursive=True),
        algorithm="blake2b",
    )
    dd = dict(r_dir.data)
    assert resolve_exit(r_dir) == ExitCode.SUCCESS
    assert dd["algorithm"] == "blake2b"
    assert dd["unchanged_count"] == 1
    assert dd["changed_count"] == 1
    assert dd["added_count"] == 1
    assert dd["removed_count"] == 1

    # Budget exhaustion during directory checksum preserves partial status (exit 6)
    (d1 / "big.txt").write_bytes(b"X" * 200)
    (d2 / "big.txt").write_bytes(b"X" * 200)
    r_dex = run_diff(
        _ctx(tmp_path, d1, d2, limits=Limits(input_bytes=12)),
        str(d1),
        str(d2),
        "checksum",
    )
    assert int(cast(int, dict(r_dex.data)["indeterminate_count"])) >= 1
    assert resolve_exit(r_dex) == ExitCode.PARTIAL_FAILURE
