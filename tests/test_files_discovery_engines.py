"""Batch 06A.3 functional regression tests for files find, large, and size engines."""

from __future__ import annotations

import hashlib
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from ustaad.core import Effect, Mode
from ustaad.core.contracts import ExecutionContext, Grants
from ustaad.core.limits import Budget, Limits
from ustaad.core.protection import RedactionPolicy
from ustaad.core.reporting import envelope, render_plain, resolve_exit
from ustaad.core.traversal import TraversalEntry, check_directory_empty
from ustaad.exit_codes import ExitCode
from ustaad.presentation.results import result_renderable
from ustaad.utilities.files import (
    DEFAULT_LARGE_MIN_BYTES,
    DEFAULT_LARGE_TOP,
    InventoryOptions,
    parse_duration,
    parse_size,
    parse_timestamp,
    run_find,
    run_large,
    run_size,
)
from ustaad.utilities.files.inventory import _category  # pyright: ignore[reportPrivateUsage]


def _ctx(
    cmd: str,
    root: Path,
    *,
    recursive: bool = True,
    limits: Limits | None = None,
    secrets: tuple[str, ...] = (),
) -> ExecutionContext:
    return ExecutionContext(
        cmd,
        root,
        root,
        Mode.INSPECT,
        Grants(frozenset({Effect.READ}), frozenset({root}), recursive),
        Budget(limits=limits or Limits()),
        diagnostics=RedactionPolicy(secrets=secrets),
    )


def _snapshot(root: Path) -> dict[str, tuple[str, int]]:
    return {
        p.relative_to(root).as_posix(): (
            hashlib.sha256(p.read_bytes()).hexdigest(),
            p.stat().st_mtime_ns,
        )
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def _set_mtime(path: Path, ts: datetime) -> None:
    epoch = ts.timestamp()
    os.utime(path, (epoch, epoch))


def _stat_patch_sizes(
    monkeypatch: pytest.MonkeyPatch, size_by_name: dict[str, int]
) -> None:
    real_lstat = Path.lstat

    def _fake_lstat(self: Path) -> Any:
        s = real_lstat(self)
        if self.name in size_by_name:
            return SimpleNamespace(
                st_mode=s.st_mode,
                st_ino=s.st_ino,
                st_dev=s.st_dev,
                st_nlink=s.st_nlink,
                st_size=size_by_name[self.name],
                st_mtime_ns=s.st_mtime_ns,
                st_birthtime_ns=getattr(s, "st_birthtime_ns", 0),
                st_file_attributes=getattr(s, "st_file_attributes", 0),
            )
        return s

    monkeypatch.setattr(Path, "lstat", _fake_lstat)


# ---------------------------------------------------------------------------
# Priority 1 - files find
# ---------------------------------------------------------------------------


def test_find_nonrecursive_depth_type_name_ext_and_filters(tmp_path: Path) -> None:
    """Verify find non-recursive, depth, type, name, ext, include/exclude, hidden."""
    sub = tmp_path / "pkg"
    deep = sub / "nested"
    deep.mkdir(parents=True)
    node_m = tmp_path / "node_modules"
    node_m.mkdir()
    (node_m / "dep.py").write_text("x=1\n", encoding="utf-8")
    (tmp_path / ".gitignore").write_text("*.ignored\n", encoding="utf-8")
    (tmp_path / "skip.ignored").write_text("ignored", encoding="utf-8")
    (tmp_path / ".hidden.py").write_text("h", encoding="utf-8")
    (tmp_path / "Alpha.py").write_text("aa", encoding="utf-8")
    (tmp_path / "notes.txt").write_text("bbb", encoding="utf-8")
    (sub / "beta.py").write_text("cccc", encoding="utf-8")
    (deep / "gamma.PY").write_text("ddddd", encoding="utf-8")

    # S01: non-recursive discovers only immediate children (Alpha.py, notes.txt, pkg)
    res_nr = run_find(_ctx("files.find", tmp_path), ".", InventoryOptions())
    d_nr = dict(res_nr.data)
    nr_paths = {it["path"] for it in cast(list[dict[str, Any]], d_nr["items"])}
    assert nr_paths == {"Alpha.py", "notes.txt", "pkg"}
    assert "pkg/beta.py" not in nr_paths

    # S02: recursive with depth=2 reaches pkg/beta.py & pkg/nested, not deep gamma.PY
    res_d2 = run_find(
        _ctx("files.find", tmp_path),
        ".",
        InventoryOptions(recursive=True, depth=2),
    )
    d2_paths = {
        it["path"] for it in cast(list[dict[str, Any]], dict(res_d2.data)["items"])
    }
    assert "pkg/beta.py" in d2_paths
    assert "pkg/nested" in d2_paths
    assert "pkg/nested/gamma.PY" not in d2_paths

    # S03: --type directory / dir / file / invalid
    res_dirs = run_find(
        _ctx("files.find", tmp_path),
        ".",
        InventoryOptions(recursive=True),
        kind="dir",
    )
    assert all(
        it["type"] == "directory"
        for it in cast(list[dict[str, Any]], dict(res_dirs.data)["items"])
    )
    res_bad_type = run_find(
        _ctx("files.find", tmp_path), ".", InventoryOptions(), kind="symlink"
    )
    assert res_bad_type.errors[0].code == ExitCode.USAGE_ERROR

    # S04: --name case-insensitive vs case-sensitive
    res_ci = run_find(
        _ctx("files.find", tmp_path),
        ".",
        InventoryOptions(recursive=True, names=("alpha*",), case_sensitive=False),
    )
    assert [
        it["path"] for it in cast(list[dict[str, Any]], dict(res_ci.data)["items"])
    ] == ["Alpha.py"]
    res_cs = run_find(
        _ctx("files.find", tmp_path),
        ".",
        InventoryOptions(recursive=True, names=("alpha*",), case_sensitive=True),
    )
    assert res_cs.errors == ()
    assert resolve_exit(res_cs) == ExitCode.SUCCESS
    assert dict(res_cs.data)["matched_entries"] == 0
    assert dict(res_cs.data)["items"] == []

    # S05: --ext case-insensitive & dot normalization
    res_ext = run_find(
        _ctx("files.find", tmp_path),
        ".",
        InventoryOptions(recursive=True, extensions=("py",)),
        kind="file",
    )
    assert {
        it["path"] for it in cast(list[dict[str, Any]], dict(res_ext.data)["items"])
    } == {"Alpha.py", "pkg/beta.py", "pkg/nested/gamma.PY"}

    # S06: include/exclude, include_hidden, no_default_excludes
    res_inc = run_find(
        _ctx("files.find", tmp_path),
        ".",
        InventoryOptions(
            recursive=True,
            include=("*.py", "*.PY"),
            exclude=("pkg/nested/*",),
            include_hidden=True,
            default_excludes=False,
        ),
        kind="file",
    )
    inc_paths = {
        it["path"] for it in cast(list[dict[str, Any]], dict(res_inc.data)["items"])
    }
    assert {".hidden.py", "Alpha.py", "node_modules/dep.py", "pkg/beta.py"} == inc_paths


def test_find_size_time_created_and_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Covers S07, S08, S09, S10, S11, S19, S22."""
    now = datetime(2026, 12, 16, 12, 0, 0, tzinfo=UTC)
    f_old = tmp_path / "old.txt"
    f_mid = tmp_path / "mid.txt"
    f_new = tmp_path / "new.txt"
    f_old.write_bytes(b"12")  # 2 bytes
    f_mid.write_bytes(b"12345")  # 5 bytes
    f_new.write_bytes(b"1234567890")  # 10 bytes
    _set_mtime(f_old, now - timedelta(days=10))
    _set_mtime(f_mid, now - timedelta(hours=12))
    _set_mtime(f_new, now - timedelta(minutes=10))
    snap_before = _snapshot(tmp_path)

    # S07: inclusive min_size & max_size + invalid size ranges
    res_sz = run_find(
        _ctx("files.find", tmp_path),
        ".",
        InventoryOptions(),
        min_size=2,
        max_size=5,
    )
    assert {
        it["path"] for it in cast(list[dict[str, Any]], dict(res_sz.data)["items"])
    } == {"mid.txt", "old.txt"}
    assert (
        run_find(
            _ctx("files.find", tmp_path),
            ".",
            InventoryOptions(),
            min_size=10,
            max_size=5,
        )
        .errors[0]
        .code
        == ExitCode.USAGE_ERROR
    )
    assert (
        run_find(_ctx("files.find", tmp_path), ".", InventoryOptions(), min_size=-1)
        .errors[0]
        .code
        == ExitCode.USAGE_ERROR
    )

    # S08: modified_within duration & reference_time consistency
    dur_1d = parse_duration("1d")
    assert dur_1d == 86400.0
    with pytest.raises(ValueError):
        parse_duration("5y")
    res_mw = run_find(
        _ctx("files.find", tmp_path),
        ".",
        InventoryOptions(modified_within=dur_1d),
        reference_time=now,
    )
    d_mw = dict(res_mw.data)
    assert d_mw["reference_time"] == now.isoformat()
    assert {it["path"] for it in cast(list[dict[str, Any]], d_mw["items"])} == {
        "mid.txt",
        "new.txt",
    }

    # S09: modified_before & modified_after timezone contract + contradiction rejection
    with pytest.raises(ValueError):
        parse_timestamp("2026-12-16T12:00:00")
    after_dt = parse_timestamp("2026-12-15T20:00:00+00:00")
    before_dt = parse_timestamp("2026-12-16T06:00:00+05:30")  # 00:30 UTC
    res_win = run_find(
        _ctx("files.find", tmp_path),
        ".",
        InventoryOptions(modified_after=after_dt, modified_before=before_dt),
    )
    assert [
        it["path"] for it in cast(list[dict[str, Any]], dict(res_win.data)["items"])
    ] == ["mid.txt"]
    res_contra = run_find(
        _ctx("files.find", tmp_path),
        ".",
        InventoryOptions(modified_after=now, modified_before=now - timedelta(hours=1)),
    )
    assert res_contra.errors[0].code == ExitCode.USAGE_ERROR

    # S10 & S11 & S22: reliable creation time vs unavailable creation metadata
    real_lstat = Path.lstat

    def _patched_birth_lstat(self: Path) -> Any:
        s = real_lstat(self)
        if self.name == "new.txt":
            bns = int((now - timedelta(minutes=5)).timestamp() * 1_000_000_000)
            return SimpleNamespace(
                st_mode=s.st_mode,
                st_ino=s.st_ino,
                st_dev=s.st_dev,
                st_nlink=s.st_nlink,
                st_size=s.st_size,
                st_mtime_ns=s.st_mtime_ns,
                st_birthtime_ns=bns,
                st_file_attributes=getattr(s, "st_file_attributes", 0),
            )
        if self.name == "old.txt":
            bns = int((now - timedelta(days=5)).timestamp() * 1_000_000_000)
            return SimpleNamespace(
                st_mode=s.st_mode,
                st_ino=s.st_ino,
                st_dev=s.st_dev,
                st_nlink=s.st_nlink,
                st_size=s.st_size,
                st_mtime_ns=s.st_mtime_ns,
                st_birthtime_ns=bns,
                st_file_attributes=getattr(s, "st_file_attributes", 0),
            )
        if self.name == "mid.txt":
            # Simulate POSIX without st_birthtime (only st_ctime present -> ignored!)
            return SimpleNamespace(
                st_mode=s.st_mode,
                st_ino=s.st_ino,
                st_dev=s.st_dev,
                st_nlink=s.st_nlink,
                st_size=s.st_size,
                st_mtime_ns=s.st_mtime_ns,
                st_ctime=now.timestamp(),
                st_file_attributes=getattr(s, "st_file_attributes", 0),
            )
        return s

    with monkeypatch.context() as m:
        m.setattr(Path, "lstat", _patched_birth_lstat)
        m.setattr("ustaad.core.traversal._IS_WINDOWS", False)
        res_cr = run_find(
            _ctx("files.find", tmp_path),
            ".",
            InventoryOptions(created_within=3600.0),
            reference_time=now,
        )
    d_cr = dict(res_cr.data)
    assert [it["path"] for it in cast(list[dict[str, Any]], d_cr["items"])] == [
        "new.txt"
    ]
    assert d_cr["created_metadata_unavailable"] == 1
    assert d_cr["indeterminate_count"] == 1
    assert {
        "path": "mid.txt",
        "reason": "unavailable-creation-time",
    } in cast(list[dict[str, Any]], d_cr["indeterminate"])
    assert any("Creation time metadata" in w for w in res_cr.warnings)

    # S19: no mutation across read-only find invocations
    assert _snapshot(tmp_path) == snap_before


def test_find_empty_dirs_indeterminate_sorting_limits_and_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Covers S12, S13, S14, S15, S16, S17, S18, S20, S21."""
    proj = tmp_path / "empty_proj"
    proj.mkdir()
    (proj / ".gitignore").write_text("*.tmp\n", encoding="utf-8")
    (proj / "zero.txt").write_bytes(b"")
    (proj / "nonempty.txt").write_bytes(b"123")
    d_empty = proj / "truly_empty"
    d_empty.mkdir()
    d_hidden_only = proj / "hidden_only"
    d_hidden_only.mkdir()
    (d_hidden_only / ".secret").write_text("x", encoding="utf-8")
    d_ignored_only = proj / "ignored_only"
    d_ignored_only.mkdir()
    (d_ignored_only / "one.tmp").write_text("tmp", encoding="utf-8")
    d_excluded_only = proj / "excluded_only"
    d_excluded_only.mkdir()
    (d_excluded_only / "__pycache__").mkdir()
    d_glob_excl_only = proj / "glob_excl_only"
    d_glob_excl_only.mkdir()
    (d_glob_excl_only / "skip_glob.log").write_text("log", encoding="utf-8")
    d_unreadable = proj / "unreadable_dir"
    d_unreadable.mkdir()

    # Truly empty dir + zero.txt match; hidden/ignored/excluded dirs do NOT
    res_emp = run_find(
        _ctx("files.find", proj),
        ".",
        InventoryOptions(recursive=True, exclude=("*.log",)),
        empty=True,
    )
    emp_paths = {
        it["path"] for it in cast(list[dict[str, Any]], dict(res_emp.data)["items"])
    }
    assert emp_paths == {"truly_empty", "unreadable_dir", "zero.txt"}

    # Simulate unreadable subdirectory -> empty filter marks it unknown/indeterminate!
    real_scandir = os.scandir

    def _deny_unreadable(p: Any) -> Any:
        if Path(p).name == "unreadable_dir":
            raise PermissionError("denied")
        return real_scandir(p)

    # S14 & S17: partial unreadable dir during recursive & non-recursive empty check
    with monkeypatch.context() as m:
        m.setattr(os, "scandir", _deny_unreadable)
        res_unk_rec = run_find(
            _ctx("files.find", proj),
            ".",
            InventoryOptions(recursive=True),
            empty=True,
        )
        res_unk_nr = run_find(
            _ctx("files.find", proj),
            ".",
            InventoryOptions(recursive=False),
            empty=True,
        )
    d_unk = dict(res_unk_rec.data)
    assert d_unk["complete"] is False
    assert d_unk["unknown_emptiness_count"] == 1
    assert {"path": "unreadable_dir", "reason": "unknown-emptiness"} in cast(
        list[dict[str, Any]], d_unk["indeterminate"]
    )
    assert "unreadable_dir" not in {
        it["path"] for it in cast(list[dict[str, Any]], d_unk["items"])
    }
    assert res_unk_rec.errors[0].code == ExitCode.INPUT_ERROR
    assert dict(res_unk_nr.data)["complete"] is False
    assert dict(res_unk_nr.data)["unknown_emptiness_count"] == 1

    # S21: check_directory_empty auth, boundary & cancellation checks
    e_ok = TraversalEntry(
        path=d_empty,
        rel_path="truly_empty",
        name="truly_empty",
        is_dir=True,
        depth=1,
        size=0,
        object_id=(d_empty.lstat().st_dev, d_empty.lstat().st_ino),
        mtime_ns=d_empty.lstat().st_mtime_ns,
        nlink=d_empty.lstat().st_nlink,
        parent_ids=(),
    )
    assert check_directory_empty(e_ok, _ctx("files.find", proj, recursive=True)) is True
    assert (
        check_directory_empty(e_ok, _ctx("files.find", proj, recursive=False)) is None
    )
    bad_id_entry = TraversalEntry(
        path=d_empty,
        rel_path="truly_empty",
        name="truly_empty",
        is_dir=True,
        depth=1,
        size=0,
        object_id=(999, 999),
        mtime_ns=0,
        nlink=1,
        parent_ids=(),
    )
    assert check_directory_empty(bad_id_entry, _ctx("files.find", proj)) is None
    cancel_ctx = _ctx("files.find", proj)
    cancel_ctx.budget.cancel.set()
    with pytest.raises(KeyboardInterrupt):
        check_directory_empty(e_ok, cancel_ctx)

    # S15, S16, S20: all sort modes, ties, limit=2/0, full JSON counts
    sort_dir = tmp_path / "sort_dir"
    sort_dir.mkdir()
    (sort_dir / "b_tie.txt").write_bytes(b"xx")
    (sort_dir / "a_tie.txt").write_bytes(b"xx")
    (sort_dir / "z_big.txt").write_bytes(b"xxxxxx")
    now_s = datetime(2026, 12, 16, 12, 0, 0, tzinfo=UTC)
    _set_mtime(sort_dir / "b_tie.txt", now_s - timedelta(seconds=10))
    _set_mtime(sort_dir / "a_tie.txt", now_s - timedelta(seconds=20))
    _set_mtime(sort_dir / "z_big.txt", now_s)

    for sort_by, desc, expected in (
        ("path", False, ["a_tie.txt", "b_tie.txt", "z_big.txt"]),
        ("name", True, ["z_big.txt", "b_tie.txt", "a_tie.txt"]),
        ("size", False, ["a_tie.txt", "b_tie.txt", "z_big.txt"]),
        ("modified", False, ["a_tie.txt", "b_tie.txt", "z_big.txt"]),
    ):
        rs = run_find(
            _ctx("files.find", sort_dir),
            ".",
            InventoryOptions(sort=sort_by, descending=desc),
        )
        got = [it["path"] for it in cast(list[dict[str, Any]], dict(rs.data)["items"])]
        assert got == expected

    # Unsupported sort keys (e.g. 'created', 'bogus') and negative limit -> USAGE_ERROR
    for bad_sort in ("bogus", "created"):
        assert (
            run_find(_ctx("files.find", sort_dir), ".", InventoryOptions(sort=bad_sort))
            .errors[0]
            .code
            == ExitCode.USAGE_ERROR
        )
    assert (
        run_find(_ctx("files.find", sort_dir), ".", InventoryOptions(limit=-1))
        .errors[0]
        .code
        == ExitCode.USAGE_ERROR
    )

    # S16 & S20: limit=1 truncation + full JSON keys
    res_lim = run_find(
        _ctx("files.find", sort_dir), ".", InventoryOptions(limit=1, sort="size")
    )
    d_lim = dict(res_lim.data)
    assert d_lim["discovered_entries"] == 3
    assert d_lim["matched_entries"] == 3
    assert d_lim["returned_entries"] == 1
    assert d_lim["omitted_entries"] == 2
    assert d_lim["truncated"] is True
    assert d_lim["complete"] is True
    assert json.loads(json.dumps(envelope(res_lim)))["data"]["returned_entries"] == 1

    # S18: missing and protected roots
    assert (
        run_find(
            _ctx("files.find", tmp_path / "missing"),
            str(tmp_path / "missing"),
            InventoryOptions(),
        )
        .errors[0]
        .code
        == ExitCode.INPUT_ERROR
    )
    assert (
        run_find(_ctx("files.find", Path.home()), str(Path.home()), InventoryOptions())
        .errors[0]
        .code
        == ExitCode.SAFETY_REFUSAL
    )


# ---------------------------------------------------------------------------
# Priority 2 - files large
# ---------------------------------------------------------------------------


def test_large_thresholds_heap_top_zero_metadata_and_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Covers S23, S24, S25, S26, S27, S28, S29, S30, S31, S32, S33."""
    assert DEFAULT_LARGE_MIN_BYTES == 10 * 1024 * 1024
    assert DEFAULT_LARGE_TOP == 20

    proj = tmp_path / "large_proj"
    sub = proj / "sub"
    sub.mkdir(parents=True)
    sizes = {
        "below.bin": 10 * 1024 * 1024 - 1,
        "exact.bin": 10 * 1024 * 1024,
        "b_tie.bin": 15 * 1024 * 1024,
        "a_tie.bin": 15 * 1024 * 1024,
        "huge.py": 25 * 1024 * 1024,
        "ignore.tmp": 50 * 1024 * 1024,
    }
    for name in sizes:
        target = sub / name if name in {"b_tie.bin", "huge.py"} else proj / name
        target.write_bytes(b"placeholder")
    (proj / ".gitignore").write_text("*.tmp\n", encoding="utf-8")

    # S23, S24, S25, S30, S33: default threshold 10 MiB, exact bound, tie-break, JSON
    with monkeypatch.context() as m:
        _stat_patch_sizes(m, sizes)
        res_def = run_large(
            _ctx("files.large", proj), ".", InventoryOptions(recursive=True)
        )
        d_def = dict(res_def.data)
        assert d_def["min_size_bytes"] == DEFAULT_LARGE_MIN_BYTES
        assert d_def["top"] == DEFAULT_LARGE_TOP
        assert d_def["analyzed_files"] == 5
        assert d_def["qualifying_files"] == 4
        assert d_def["returned_files"] == 4
        assert d_def["omitted_files"] == 0
        assert d_def["qualifying_bytes"] == (10 + 15 + 15 + 25) * 1024 * 1024
        assert d_def["truncated"] is False
        assert cast(dict[str, Any], d_def["largest_file"])["path"] == "sub/huge.py"
        ranked_paths = [f["path"] for f in cast(list[dict[str, Any]], d_def["files"])]
        assert ranked_paths == [
            "sub/huge.py",
            "a_tie.bin",
            "sub/b_tie.bin",
            "exact.bin",
        ]

        # S26 & S30: bounded top=2 preserves exact qualifying_files & qualifying_bytes
        res_top2 = run_large(
            _ctx("files.large", proj),
            ".",
            InventoryOptions(recursive=True),
            top=2,
        )
        d_top2 = dict(res_top2.data)
        assert d_top2["qualifying_files"] == 4
        assert d_top2["qualifying_bytes"] == (10 + 15 + 15 + 25) * 1024 * 1024
        assert d_top2["returned_files"] == 2
        assert d_top2["omitted_files"] == 2
        assert d_top2["truncated"] is True
        assert [f["path"] for f in cast(list[dict[str, Any]], d_top2["files"])] == [
            "sub/huge.py",
            "a_tie.bin",
        ]
        assert any(
            "Displayed top 2 of 4 qualifying files." in w for w in res_top2.warnings
        )

        # S27: top=0 summary behavior preserves totals and largest_file without rows
        res_top0 = run_large(
            _ctx("files.large", proj),
            ".",
            InventoryOptions(recursive=True),
            top=0,
        )
        d_top0 = dict(res_top0.data)
        assert d_top0["qualifying_files"] == 4
        assert d_top0["returned_files"] == 0
        assert d_top0["omitted_files"] == 4
        assert d_top0["truncated"] is True
        assert d_top0["files"] == []
        assert cast(dict[str, Any], d_top0["largest_file"])["path"] == "sub/huge.py"
        assert res_top0.sections == ()

        # S28 & S29: ext filter & zero qualifying files
        res_ext = run_large(
            _ctx("files.large", proj),
            ".",
            InventoryOptions(recursive=True, extensions=("py",)),
        )
        assert [
            f["path"] for f in cast(list[dict[str, Any]], dict(res_ext.data)["files"])
        ] == ["sub/huge.py"]

        res_none = run_large(
            _ctx("files.large", proj),
            ".",
            InventoryOptions(recursive=True),
            minimum=100 * 1024 * 1024,
        )
        d_none = dict(res_none.data)
        assert d_none["qualifying_files"] == 0
        assert d_none["largest_file"] is None
        assert d_none["truncated"] is False

    # S24 invalid min/top + S31 incomplete subdir + S32 missing/protected
    assert (
        run_large(_ctx("files.large", proj), ".", InventoryOptions(), minimum=-1)
        .errors[0]
        .code
        == ExitCode.USAGE_ERROR
    )
    assert (
        run_large(_ctx("files.large", proj), ".", InventoryOptions(), top=-1)
        .errors[0]
        .code
        == ExitCode.USAGE_ERROR
    )
    assert (
        run_large(
            _ctx("files.large", tmp_path / "missing"),
            str(tmp_path / "missing"),
            InventoryOptions(),
        )
        .errors[0]
        .code
        == ExitCode.INPUT_ERROR
    )
    assert (
        run_large(
            _ctx("files.large", Path.home()), str(Path.home()), InventoryOptions()
        )
        .errors[0]
        .code
        == ExitCode.SAFETY_REFUSAL
    )
    real_scandir = os.scandir

    def _deny_sub(p: Any) -> Any:
        if Path(p).name == "sub":
            raise PermissionError("denied")
        return real_scandir(p)

    with monkeypatch.context() as m:
        m.setattr(os, "scandir", _deny_sub)
        res_inc = run_large(
            _ctx("files.large", proj), ".", InventoryOptions(recursive=True)
        )
    assert dict(res_inc.data)["complete"] is False
    assert res_inc.errors[0].code == ExitCode.INPUT_ERROR


# ---------------------------------------------------------------------------
# Priority 3 - files size
# ---------------------------------------------------------------------------


def test_size_exclusive_dirs_extensions_categories_buckets_limits_and_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify size directories, extensions, categories, buckets, limits, errors."""
    proj = tmp_path / "size_proj"
    sub = proj / "sub"
    deep = sub / "deep"
    deep.mkdir(parents=True)
    (proj / "Makefile").write_bytes(b"1234")  # 4 B -> other, ext [none], dir "."
    (proj / "root.PY").write_bytes(b"123456")  # 6 B -> source, ext .py, dir "."
    (sub / "icon.png").write_bytes(b"1234567890")  # 10 B -> image, ext .png, dir "sub"
    (deep / "cfg.json").write_bytes(
        b"x" * 20
    )  # 20 B -> data, ext .json, dir "sub/deep"
    (deep / "arc.zip").write_bytes(
        b"z" * 40
    )  # 40 B -> archive, ext .zip, dir "sub/deep"

    # S34 & S38: exclusive dir aggregation + explicit "." root + no double-count
    res_dir = run_size(
        _ctx("files.size", proj),
        ".",
        InventoryOptions(recursive=True),
        group="directory",
    )
    d_dir = dict(res_dir.data)
    assert d_dir["files"] == 5
    assert d_dir["total_bytes"] == 80
    assert d_dir["complete"] is True
    dir_groups = {g["name"]: g for g in cast(list[dict[str, Any]], d_dir["groups"])}
    assert set(dir_groups) == {".", "sub", "sub/deep"}
    assert dir_groups["."] == {"name": ".", "files": 2, "bytes": 10, "percentage": 12.5}
    assert dir_groups["sub"] == {
        "name": "sub",
        "files": 1,
        "bytes": 10,
        "percentage": 12.5,
    }
    assert dir_groups["sub/deep"] == {
        "name": "sub/deep",
        "files": 2,
        "bytes": 60,
        "percentage": 75.0,
    }
    assert sum(g["bytes"] for g in dir_groups.values()) == d_dir["total_bytes"]

    # S35: extension grouping including case normalization & extensionless "[none]"
    res_ext = run_size(
        _ctx("files.size", proj),
        ".",
        InventoryOptions(recursive=True),
        group="extension",
    )
    ext_groups = {
        g["name"]: g for g in cast(list[dict[str, Any]], dict(res_ext.data)["groups"])
    }
    assert "[none]" in ext_groups and ".py" in ext_groups
    assert ext_groups["[none]"]["bytes"] == 4
    assert ext_groups[".py"]["bytes"] == 6

    # S36 & S40: category grouping + deterministic ranking (-bytes, -files, name)
    res_cat = run_size(
        _ctx("files.size", proj),
        ".",
        InventoryOptions(recursive=True),
        group="category",
    )
    cat_list = cast(list[dict[str, Any]], dict(res_cat.data)["groups"])
    assert [g["name"] for g in cat_list] == [
        "archive",
        "data",
        "image",
        "source",
        "other",
    ]

    # S37: exact 7 approved size buckets with boundary sizes
    bdir = tmp_path / "buckets"
    bdir.mkdir()
    bucket_sizes = {
        "b_empty": 0,
        "b_tiny_lo": 1,
        "b_tiny_hi": 1023,
        "b_small_lo": 1024,
        "b_small_hi": 1024**2 - 1,
        "b_med_lo": 1024**2,
        "b_med_hi": 10 * 1024**2 - 1,
        "b_large_lo": 10 * 1024**2,
        "b_large_hi": 100 * 1024**2 - 1,
        "b_vlarge_lo": 100 * 1024**2,
        "b_vlarge_hi": 1024**3 - 1,
        "b_huge_lo": 1024**3,
    }
    for name in bucket_sizes:
        (bdir / name).write_bytes(b"x")
    with monkeypatch.context() as m:
        _stat_patch_sizes(m, bucket_sizes)
        res_bkt = run_size(
            _ctx("files.size", bdir), ".", InventoryOptions(), group="bucket"
        )
    bkt_groups = {
        g["name"]: g for g in cast(list[dict[str, Any]], dict(res_bkt.data)["groups"])
    }
    assert bkt_groups["Empty"]["files"] == 1
    assert bkt_groups["Tiny"]["files"] == 2
    assert bkt_groups["Small"]["files"] == 2
    assert bkt_groups["Medium"]["files"] == 2
    assert bkt_groups["Large"]["files"] == 2
    assert bkt_groups["Very large"]["files"] == 2
    assert bkt_groups["Huge"]["files"] == 1

    # S39: zero-safe percentages when all files are 0 bytes or directory has 0 files
    zdir = tmp_path / "zero_only"
    zdir.mkdir()
    (zdir / "a.txt").write_bytes(b"")
    res_zero = run_size(
        _ctx("files.size", zdir), ".", InventoryOptions(), group="directory"
    )
    d_zero = dict(res_zero.data)
    assert d_zero["denominator_zero"] is True
    assert cast(list[dict[str, Any]], d_zero["groups"])[0]["percentage"] is None
    assert "N/A" in "\n".join(res_zero.sections[0][1])

    # S41: top accounting & negative top -> USAGE_ERROR
    res_t2 = run_size(
        _ctx("files.size", proj),
        ".",
        InventoryOptions(recursive=True),
        group="category",
        top=2,
    )
    d_t2 = dict(res_t2.data)
    assert d_t2["total_groups"] == 5
    assert d_t2["returned_groups"] == 2
    assert d_t2["omitted_groups"] == 3
    assert d_t2["truncated"] is True
    assert d_t2["aggregation_complete"] is True
    assert (
        run_size(_ctx("files.size", proj), ".", InventoryOptions(), top=-1)
        .errors[0]
        .code
        == ExitCode.USAGE_ERROR
    )

    # S42: bounded aggregation state never silently discards groups with complete=True
    res_cap = run_size(
        _ctx("files.size", proj),
        ".",
        InventoryOptions(recursive=True),
        group="extension",
        max_groups=2,
    )
    d_cap = dict(res_cap.data)
    assert d_cap["groups_truncated"] is True
    assert d_cap["aggregation_complete"] is False
    assert d_cap["complete"] is False
    assert d_cap["total_groups"] is None  # Never misreport capped count as exact total
    assert d_cap["tracked_groups"] == 2
    assert d_cap["untracked_files"] == 3
    assert any("bounded aggregation limit" in w for w in res_cap.warnings)
    assert res_cap.errors[0].code == ExitCode.SAFETY_REFUSAL
    assert resolve_exit(res_cap) == ExitCode.PARTIAL_FAILURE

    # S43, S44, S45, S46: incomplete traversal, invalid --by, missing/protected, JSON
    assert (
        run_size(_ctx("files.size", proj), ".", InventoryOptions(), group="bad")
        .errors[0]
        .code
        == ExitCode.USAGE_ERROR
    )
    assert (
        run_size(
            _ctx("files.size", tmp_path / "missing"),
            str(tmp_path / "missing"),
            InventoryOptions(),
        )
        .errors[0]
        .code
        == ExitCode.INPUT_ERROR
    )
    assert (
        run_size(_ctx("files.size", Path.home()), str(Path.home()), InventoryOptions())
        .errors[0]
        .code
        == ExitCode.SAFETY_REFUSAL
    )
    real_scandir = os.scandir

    def _deny_sub(p: Any) -> Any:
        if Path(p).name == "sub":
            raise PermissionError("denied")
        return real_scandir(p)

    with monkeypatch.context() as m:
        m.setattr(os, "scandir", _deny_sub)
        res_inc = run_size(
            _ctx("files.size", proj), ".", InventoryOptions(recursive=True)
        )
    assert dict(res_inc.data)["complete"] is False
    assert res_inc.errors[0].code == ExitCode.INPUT_ERROR
    env_ok = json.loads(json.dumps(envelope(res_dir)))
    assert env_ok["data"]["group_by"] == "directory"


def test_b06a3_size_parsing_filters_unicode_categories_metadata_and_auth(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify explicit B06A3-002/003/004 functional, safety, and schema contracts."""
    # 1. Exact decimal & binary sizes, fractional-byte rejection, overflow/nonfinite
    assert parse_size("0B") == 0
    assert parse_size(" 512 b ") == 512
    assert parse_size("1KB") == 1000
    assert parse_size("1KiB") == 1024
    assert parse_size("1.5KB") == 1500
    assert parse_size("1.5KiB") == 1536
    assert parse_size("0.5MiB") == 524_288
    assert parse_size("0.25GB") == 250_000_000
    assert parse_size("2MB") == 2_000_000
    assert parse_size("2MiB") == 2 * 1024**2
    assert parse_size("1GB") == 1_000_000_000
    assert parse_size("1GiB") == 1024**3
    assert parse_size("1TB") == 1_000_000_000_000
    assert parse_size("1TiB") == 1024**4
    for bad_size in (
        "",
        "   ",
        "-1B",
        "1.5B",
        "0.1B",
        "1.0001KB",
        "NaN",
        "inf",
        "1e5",
        "999999999TB",  # > 2**63 - 1 overflow
        "1PiB",
    ):
        with pytest.raises(ValueError):
            parse_size(bad_size)

    # 2. All 9 disjoint categories + every file belongs to exactly one category
    cat_samples = {
        "main.py": "source",
        "notes.pdf": "document",
        "pic.webp": "image",
        "song.flac": "audio",
        "clip.mp4": "video",
        "bundle.tar": "archive",
        "settings.yaml": "data",
        "tool.exe": "executable",
        "Makefile": "other",
        "blob.unknownext": "other",
    }
    for fname, exp_cat in cat_samples.items():
        assert _category(fname) == exp_cat

    # 3. Repeatable OR within options + independent AND across options + Unicode paths
    uproj = tmp_path / "uni_proj"
    usub = uproj / "café_dir"
    usub.mkdir(parents=True)
    f_py = usub / "naïve_app.py"
    f_md = usub / "résumé_notes.md"
    f_png = usub / "crème_icon.png"
    f_py.write_bytes(b"a" * 10)
    f_md.write_bytes(b"b" * 10)
    f_png.write_bytes(b"c" * 10)

    # OR on extensions (.py OR .md), AND with name/exclude/min_size
    res_combo = run_find(
        _ctx("files.find", uproj),
        ".",
        InventoryOptions(
            recursive=True,
            extensions=("py", "md"),
            names=("naïve_*", "résumé_*"),
            exclude=("*notes*",),
        ),
        kind="file",
        min_size=5,
    )
    d_combo = dict(res_combo.data)
    assert [it["path"] for it in cast(list[dict[str, Any]], d_combo["items"])] == [
        "café_dir/naïve_app.py"
    ]
    assert d_combo["eligible_entries"] == 1
    assert d_combo["total_matched_bytes"] == 10
    assert cast(dict[str, Any], d_combo["filters"])["type"] == "file"
    assert cast(dict[str, Any], d_combo["filters"])["min_size"] == 5

    # Large & Size preserve Unicode paths and include complete filters/totals schemas
    res_u_lg = run_large(
        _ctx("files.large", uproj),
        ".",
        InventoryOptions(recursive=True),
        minimum=5,
        top=10,
    )
    du_lg = dict(res_u_lg.data)
    assert du_lg["total_analyzed_bytes"] == 30
    assert cast(dict[str, Any], du_lg["filters"])["min_size_bytes"] == 5
    assert "skipped_count" in du_lg

    res_u_sz = run_size(
        _ctx("files.size", uproj),
        ".",
        InventoryOptions(recursive=True),
        group="category",
    )
    du_sz = dict(res_u_sz.data)
    assert du_sz["total_bytes"] == 30
    assert cast(dict[str, Any], du_sz["filters"])["group_by"] == "category"
    assert {g["name"] for g in cast(list[dict[str, Any]], du_sz["groups"])} == {
        "source",
        "document",
        "image",
    }

    # 4. Metadata-only guarantee: find, large, size never call Path.open() on content
    orig_open: Any = Path.open

    def _no_open(self: Path, *args: Any, **kwargs: Any) -> Any:
        if self.name != ".gitignore":
            raise AssertionError(f"unexpected file content open on {self}")
        return orig_open(self, *args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(Path, "open", _no_open)
        assert (
            run_find(
                _ctx("files.find", uproj), ".", InventoryOptions(recursive=True)
            ).errors
            == ()
        )
        assert (
            run_large(
                _ctx("files.large", uproj),
                ".",
                InventoryOptions(recursive=True),
                minimum=1,
            ).errors
            == ()
        )
        assert (
            run_size(
                _ctx("files.size", uproj), ".", InventoryOptions(recursive=True)
            ).errors
            == ()
        )

    # 5. Non-recursive authorization cannot perform recursive discovery
    non_rec = _ctx("files.find", uproj, recursive=False)
    for fn in (
        run_find(non_rec, ".", InventoryOptions(recursive=True)),
        run_large(non_rec, ".", InventoryOptions(recursive=True), minimum=1),
        run_size(non_rec, ".", InventoryOptions(recursive=True)),
    ):
        assert fn.errors[0].code == ExitCode.SAFETY_REFUSAL

    # 6. Zero-byte percentage formatting consistent across plain, human, and JSON
    zdir = tmp_path / "z_pct_cons"
    zdir.mkdir()
    (zdir / "zero").write_bytes(b"")
    res_z = run_size(_ctx("files.size", zdir), ".", InventoryOptions())
    plain_z = render_plain(res_z)
    human_z = result_renderable(res_z, color=False).plain
    json_z = json.loads(json.dumps(envelope(res_z)))
    assert "N/A" in plain_z and "N/A" in human_z
    assert json_z["data"]["denominator_zero"] is True
    assert json_z["data"]["groups"][0]["percentage"] is None

    # Empty 0-file directory in run_size returns 0 files, 0 bytes, denominator_zero
    empty_dir = tmp_path / "no_files_dir"
    empty_dir.mkdir()
    res_z0 = run_size(_ctx("files.size", empty_dir), ".", InventoryOptions())
    assert res_z0.errors == ()
    assert dict(res_z0.data)["files"] == 0
    assert dict(res_z0.data)["total_bytes"] == 0
    assert dict(res_z0.data)["denominator_zero"] is True
    assert dict(res_z0.data)["groups"] == []


def test_birthtime_windows_311_ctime_fallback_and_posix_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from ustaad.core import traversal

    proj = tmp_path / "birth_proj"
    proj.mkdir()
    sample = proj / "sample.txt"
    sample.write_text("hello", encoding="utf-8")
    now = datetime.now(UTC)
    recent_ns = int((now - timedelta(minutes=5)).timestamp() * 1_000_000_000)
    real_lstat = Path.lstat

    def _make_lstat(attrs: dict[str, Any]):
        def _lstat(self: Path) -> Any:
            s = real_lstat(self)
            if self.name != "sample.txt":
                return s
            return SimpleNamespace(
                st_mode=s.st_mode,
                st_ino=s.st_ino,
                st_dev=s.st_dev,
                st_nlink=s.st_nlink,
                st_size=s.st_size,
                st_mtime_ns=s.st_mtime_ns,
                st_file_attributes=getattr(s, "st_file_attributes", 0),
                **attrs,
            )

        return _lstat

    # Windows Python 3.11: st_ctime_ns used when st_birthtime* is absent.
    with monkeypatch.context() as m:
        m.setattr(traversal, "_IS_WINDOWS", True)  # pyright: ignore[reportPrivateUsage]
        m.setattr(Path, "lstat", _make_lstat({"st_ctime_ns": recent_ns}))
        res = run_find(
            _ctx("files.find", proj),
            ".",
            InventoryOptions(created_within=3600.0),
            reference_time=now,
        )
        assert [
            it["path"] for it in cast(list[dict[str, Any]], dict(res.data)["items"])
        ] == ["sample.txt"]

        # Windows with neither birthtime nor ctime -> unavailable-creation-time.
        m.setattr(Path, "lstat", _make_lstat({}))
        res_none = run_find(
            _ctx("files.find", proj),
            ".",
            InventoryOptions(created_within=3600.0),
            reference_time=now,
        )
        d_none = dict(res_none.data)
        assert d_none["items"] == []
        assert d_none["created_metadata_unavailable"] == 1

    # POSIX without st_birthtime*: st_ctime_ns must NOT be treated as creation time.
    with monkeypatch.context() as m:
        m.setattr(traversal, "_IS_WINDOWS", False)  # pyright: ignore[reportPrivateUsage]
        m.setattr(Path, "lstat", _make_lstat({"st_ctime_ns": recent_ns}))
        res_posix = run_find(
            _ctx("files.find", proj),
            ".",
            InventoryOptions(created_within=3600.0),
            reference_time=now,
        )
        d_posix = dict(res_posix.data)
        assert d_posix["items"] == []
        assert d_posix["created_metadata_unavailable"] == 1
