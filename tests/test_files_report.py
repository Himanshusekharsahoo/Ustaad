"""Batch 06A.5 functional and safety tests for files report and safe JSON export."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from ustaad.core import Effect, Mode
from ustaad.core.contracts import ExecutionContext, Grants
from ustaad.core.limits import Budget, Limits
from ustaad.core.protection import sanitize_diagnostic_text
from ustaad.core.reporting import envelope, resolve_exit
from ustaad.exit_codes import ExitCode
from ustaad.utilities.files import (
    DEFAULT_REPORT_TOP,
    InventoryOptions,
    run_report,
)
from ustaad.utilities.files.inventory import (
    _traverse_inventory,  # pyright: ignore[reportPrivateUsage]
)


def _read_ctx(
    root: Path,
    *targets: Path,
    recursive: bool = True,
    limits: Limits | None = None,
    read: bool = True,
) -> ExecutionContext:
    tset = frozenset(targets) if targets else frozenset({root})
    return ExecutionContext(
        "files.report",
        root,
        root,
        Mode.INSPECT,
        Grants(frozenset({Effect.READ}) if read else frozenset(), tset, recursive),
        Budget(limits) if limits is not None else Budget(),
    )


def _write_ctx(
    root: Path,
    target: Path,
    output: Path,
    *,
    mode: Mode = Mode.EXECUTE,
    recursive: bool = True,
    limits: Limits | None = None,
    protected: tuple[Path, ...] = (),
    grant_create: bool = True,
    grant_output_target: bool = True,
) -> ExecutionContext:
    effects = (
        frozenset({Effect.READ, Effect.CREATE})
        if grant_create
        else frozenset({Effect.READ})
    )
    targets = (
        frozenset({target, output}) if grant_output_target else frozenset({target})
    )
    return ExecutionContext(
        "files.report",
        root,
        root,
        mode,
        Grants(effects, targets, recursive),
        Budget(limits) if limits is not None else Budget(),
        protected=protected,
    )


def _snapshot(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        out[rel] = "dir" if p.is_dir() else hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def test_report_core_analysis_distributions_emptiness_and_metadata_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify single-pass reporting, distributions, emptiness, mtimes, and safety."""
    assert DEFAULT_REPORT_TOP == 20

    # Empty directory succeeds with zero denominator safety
    empty_root = tmp_path / "empty_root"
    empty_root.mkdir()
    res_empty = run_report(_read_ctx(empty_root), str(empty_root), InventoryOptions())
    assert res_empty.errors == ()
    de = dict(res_empty.data)
    assert de["files"] == 0 and de["directories"] == 0 and de["total_bytes"] == 0
    assert de["denominator_zero"] is True
    assert de["complete"] is True
    assert de["largest_file"] is None
    assert cast(dict[str, Any], de["empty_directories"])["confirmed_total"] == 0

    # Populated directory tree
    proj = tmp_path / "proj"
    (proj / "src").mkdir(parents=True)
    (proj / "empty_sub").mkdir()
    (proj / "hidden_only_dir").mkdir()
    (proj / "hidden_only_dir" / ".keep").write_bytes(b"h")
    (proj / ".git").mkdir()
    (proj / ".git" / "HEAD").write_bytes(b"ref: refs/heads/main\n")
    (proj / "node_modules").mkdir()
    (proj / "node_modules" / "pkg.js").write_bytes(b"module.exports = {}\n")

    ref = datetime(2026, 6, 15, 12, 0, 0, tzinfo=UTC)
    ref_ts = ref.timestamp()

    (proj / "app.PY").write_bytes(b"x" * 2500)
    os.utime(proj / "app.PY", (ref_ts - 60, ref_ts - 60))  # last_24h, Small
    (proj / "README").write_bytes(b"doc")
    os.utime(proj / "README", (ref_ts - 3 * 86_400, ref_ts - 3 * 86_400))  # last_7d
    (proj / "empty.txt").write_bytes(b"")
    os.utime(
        proj / "empty.txt", (ref_ts - 20 * 86_400, ref_ts - 20 * 86_400)
    )  # last_30d, Empty
    (proj / "src" / "old.json").write_bytes(b"{}" * 50)
    os.utime(
        proj / "src" / "old.json", (ref_ts - 400 * 86_400, ref_ts - 400 * 86_400)
    )  # older
    (proj / ".hidden.cfg").write_bytes(b"k=v")

    snap_before = _snapshot(proj)

    # Single scan verification + metadata-only (no regular file open!)
    trav_calls = 0
    orig_traverse = _traverse_inventory
    orig_open: Any = Path.open

    def _counting_traverse(*args: Any, **kwargs: Any) -> Any:
        nonlocal trav_calls
        trav_calls += 1
        return orig_traverse(*args, **kwargs)

    def _forbid_regular_open(self: Path, *args: Any, **kwargs: Any) -> Any:
        if self.name != ".gitignore":
            raise AssertionError(f"report opened regular file {self}")
        return orig_open(self, *args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(
            "ustaad.utilities.files.inventory._traverse_inventory", _counting_traverse
        )
        m.setattr(Path, "open", _forbid_regular_open)
        res_rec = run_report(
            _read_ctx(proj),
            str(proj),
            InventoryOptions(recursive=True),
            top=2,
            reference_time=ref,
        )
    assert trav_calls == 1
    assert res_rec.errors == ()
    dr = dict(res_rec.data)
    assert dr["complete"] is True
    assert dr["metadata_only"] is True
    assert dr["files"] == 4
    assert dr["directories"] == 3  # src, empty_sub, hidden_only_dir
    assert dr["total_bytes"] == 2500 + 3 + 0 + 100
    assert dr["truncated"] is True  # top=2 truncated 4 extensions & 4 largest files
    assert cast(dict[str, Any], dr["largest_file"])["path"] == "app.PY"

    exts = cast(dict[str, Any], dr["extensions"])
    assert exts["total_groups"] == 4
    assert exts["returned"] == 2 and exts["omitted"] == 2
    ext_items = cast(list[dict[str, Any]], exts["items"])
    assert [it["name"] for it in ext_items] == [".py", ".json"]

    cats = cast(dict[str, Any], dr["categories"])
    assert cast(list[dict[str, Any]], cats["items"])[0]["name"] == "source"

    buckets = {
        b["name"]: b["files"] for b in cast(list[dict[str, Any]], dr["size_buckets"])
    }
    assert buckets == {"Empty": 1, "Tiny": 2, "Small": 1}

    mtimes = {
        b["name"]: b["files"]
        for b in cast(list[dict[str, Any]], dr["modified_distribution"])
    }
    assert mtimes["last_24h"] == 1 and mtimes["last_7d"] == 1
    assert mtimes["last_30d"] == 1 and mtimes["older"] == 1

    ef = cast(dict[str, Any], dr["empty_files"])
    assert ef["total"] == 1
    ed = cast(dict[str, Any], dr["empty_directories"])
    assert ed["confirmed_total"] == 1  # empty_sub only, not hidden_only_dir
    assert [it["path"] for it in cast(list[dict[str, Any]], ed["items"])] == [
        "empty_sub"
    ]

    # Non-recursive & depth=1 exclude src/old.json while reporting depth_truncated=True
    res_nr = run_report(_read_ctx(proj), str(proj), InventoryOptions(recursive=False))
    dnr = dict(res_nr.data)
    assert dnr["files"] == 3
    assert dnr["depth_truncated"] is True

    # top=0 preserves exact totals & largest_file summary while returning empty lists
    res_t0 = run_report(
        _read_ctx(proj), str(proj), InventoryOptions(recursive=True), top=0
    )
    dt0 = dict(res_t0.data)
    assert dt0["files"] == 4 and dt0["total_bytes"] == 2603
    assert dt0["largest_file"] is not None
    assert cast(dict[str, Any], dt0["largest_files"])["items"] == []
    assert cast(dict[str, Any], dt0["extensions"])["items"] == []
    assert dt0["truncated"] is True

    # Invalid top & non-directory target rejected
    assert (
        run_report(_read_ctx(proj), str(proj), InventoryOptions(), top=-1)
        .errors[0]
        .code
        == ExitCode.USAGE_ERROR
    )
    assert (
        run_report(
            _read_ctx(proj / "app.PY", proj / "app.PY", recursive=False),
            str(proj / "app.PY"),
            InventoryOptions(),
        )
        .errors[0]
        .code
        == ExitCode.USAGE_ERROR
    )
    assert _snapshot(proj) == snap_before


def test_report_incomplete_unavailable_metadata_budget_and_safety(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify unavailable mtime, unknown emptiness, gitignore, budget & group cap."""
    proj = tmp_path / "inc"
    (proj / "locked").mkdir(parents=True)
    (proj / "good.txt").write_bytes(b"ok")
    (proj / "ign.log").write_bytes(b"ignored")
    (proj / ".gitignore").write_text("*.log\n", encoding="utf-8")

    # Unknown directory emptiness + unavailable mtime + missing execution context
    with pytest.raises(PermissionError):
        run_report(None, str(proj), InventoryOptions())  # type: ignore[arg-type]

    no_read = run_report(_read_ctx(proj, read=False), str(proj), InventoryOptions())
    assert no_read.errors[0].code == ExitCode.SAFETY_REFUSAL

    real_scandir: Any = os.scandir

    def _deny_locked(p: Any) -> Any:
        if Path(p) == proj / "locked":
            raise PermissionError("denied")
        return real_scandir(p)

    with monkeypatch.context() as m:
        m.setattr(os, "scandir", _deny_locked)
        res_unk = run_report(
            _read_ctx(proj), str(proj), InventoryOptions(recursive=True)
        )
    du = dict(res_unk.data)
    assert du["complete"] is False
    assert cast(dict[str, Any], du["empty_directories"])["unknown_emptiness_total"] == 1
    assert any(
        it["reason"] == "unknown-emptiness"
        for it in cast(list[dict[str, Any]], du["indeterminate"])
    )
    assert resolve_exit(res_unk) == ExitCode.PARTIAL_FAILURE

    # Unavailable mtime (<= 0) + future mtime
    real_lstat: Any = Path.lstat

    def _zero_mtime_lstat(self: Path) -> Any:
        s = real_lstat(self)
        if self.name == "good.txt":
            return SimpleNamespace(
                st_mode=s.st_mode,
                st_ino=s.st_ino,
                st_dev=s.st_dev,
                st_nlink=s.st_nlink,
                st_size=s.st_size,
                st_mtime_ns=0,
                st_atime_ns=0,
                st_birthtime_ns=0,
                st_file_attributes=getattr(s, "st_file_attributes", 0),
            )
        return s

    with monkeypatch.context() as m:
        m.setattr(Path, "lstat", _zero_mtime_lstat)
        res_mt = run_report(_read_ctx(proj), str(proj), InventoryOptions())
    dmt = dict(res_mt.data)
    mb_names = {
        b["name"] for b in cast(list[dict[str, Any]], dmt["modified_distribution"])
    }
    assert "unavailable" in mb_names
    assert any(
        it["reason"] == "unavailable-modified-time"
        for it in cast(list[dict[str, Any]], dmt["indeterminate"])
    )

    # Bounded extension groups exhaustion sets incomplete + PARTIAL_FAILURE
    for i in range(4):
        (proj / f"f{i}.ext{i}").write_bytes(b"a")
    res_gcap = run_report(
        _read_ctx(proj),
        str(proj),
        InventoryOptions(),
        top=10,
        max_groups=2,
    )
    assert dict(res_gcap.data)["complete"] is False
    assert (
        cast(dict[str, Any], dict(res_gcap.data)["extensions"])["groups_truncated"]
        is True
    )
    assert resolve_exit(res_gcap) == ExitCode.PARTIAL_FAILURE

    # Traversal resource budget exhaustion
    res_budget = run_report(
        _read_ctx(proj, limits=Limits(files=1)),
        str(proj),
        InventoryOptions(recursive=True),
    )
    assert res_budget.errors[0].code in {
        ExitCode.SAFETY_REFUSAL,
        ExitCode.PARTIAL_FAILURE,
    }


def test_report_safe_json_export_collisions_limits_and_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify safe JSON export, exclusion of destination, refusals, and cleanup."""
    src = tmp_path / "src"
    src.mkdir()
    (src / "a.py").write_bytes(b"print(1)\n")
    (src / ".git").mkdir()
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    snap_src = _snapshot(src)

    # Successful export into src itself excludes report destination and preserves src
    in_src_out = src / "report.json"
    ctx_ok = _write_ctx(tmp_path, src, in_src_out)
    res_ok = run_report(
        ctx_ok, str(src), InventoryOptions(recursive=True), output=str(in_src_out)
    )
    assert res_ok.errors == ()
    assert resolve_exit(res_ok) == ExitCode.SUCCESS
    assert in_src_out.is_file()
    assert res_ok.outputs == (
        sanitize_diagnostic_text(str(in_src_out), ctx_ok.diagnostics),
    )
    doc = json.loads(in_src_out.read_text(encoding="utf-8"))
    assert doc["schema_version"] == "1.0"
    assert doc["report_type"] == "filesystem-inventory-report"
    assert doc["complete"] is True
    assert doc["status"] == "complete"
    assert doc["report"]["files"] == 1
    in_src_out.unlink()
    assert _snapshot(src) == snap_src

    # Envelope check for stdout JSON mode alongside export
    env = json.loads(json.dumps(envelope(res_ok)))
    assert env["command_id"] == "files.report"
    assert env["data"]["exported"] is True

    # Existing file collision refused without overwriting
    existing = out_dir / "existing.json"
    existing.write_bytes(b"keep-me")
    res_col = run_report(
        _write_ctx(tmp_path, src, existing),
        str(src),
        InventoryOptions(),
        output=str(existing),
    )
    assert res_col.errors[0].code == ExitCode.SAFETY_REFUSAL
    assert resolve_exit(res_col) == ExitCode.SAFETY_REFUSAL
    assert existing.read_bytes() == b"keep-me"

    # Missing parent directory refused without creating it
    missing_parent = out_dir / "nope" / "rep.json"
    res_mp = run_report(
        _write_ctx(tmp_path, src, missing_parent),
        str(src),
        InventoryOptions(),
        output=str(missing_parent),
    )
    assert res_mp.errors[0].code == ExitCode.INPUT_ERROR
    assert resolve_exit(res_mp) == ExitCode.INPUT_ERROR
    assert not (out_dir / "nope").exists()

    # Protected destination (.git & ctx.protected) and Mode.INSPECT refused
    git_dest = src / ".git" / "rep.json"
    res_git = run_report(
        _write_ctx(tmp_path, src, git_dest),
        str(src),
        InventoryOptions(),
        output=str(git_dest),
    )
    assert res_git.errors[0].code == ExitCode.SAFETY_REFUSAL
    assert not git_dest.exists()

    prot_dest = out_dir / "prot.json"
    res_prot = run_report(
        _write_ctx(tmp_path, src, prot_dest, protected=(out_dir,)),
        str(src),
        InventoryOptions(),
        output=str(prot_dest),
    )
    assert res_prot.errors[0].code == ExitCode.SAFETY_REFUSAL

    no_create = out_dir / "nocreate.json"
    res_nc = run_report(
        _write_ctx(tmp_path, src, no_create, mode=Mode.INSPECT, grant_create=False),
        str(src),
        InventoryOptions(),
        output=str(no_create),
    )
    assert res_nc.errors[0].code == ExitCode.SAFETY_REFUSAL
    assert not no_create.exists()

    # Symlink/reparse destination refused with SAFETY_REFUSAL
    from ustaad.core.limits import Refused

    sym_dest = out_dir / "sym.json"

    def _refuse_link(*args: Any, **kwargs: Any) -> Any:
        raise Refused("symlink")

    with monkeypatch.context() as m:
        m.setattr("ustaad.utilities.files._report.inspect_path", _refuse_link)
        res_sym = run_report(
            _write_ctx(tmp_path, src, sym_dest),
            str(src),
            InventoryOptions(),
            output=str(sym_dest),
        )
    assert res_sym.errors[0].code == ExitCode.SAFETY_REFUSAL
    assert not sym_dest.exists()

    # Native Windows NTFS junction parent (or POSIX directory symlink) refused
    real_target = tmp_path / "junc_real_target"
    real_target.mkdir()
    junc_out = out_dir / "junc_parent"
    if os.name == "nt":
        mk = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(junc_out), str(real_target)],
            capture_output=True,
            text=True,
        )
        assert mk.returncode == 0
    else:
        junc_out.symlink_to(real_target, target_is_directory=True)
    junc_file = junc_out / "rep.json"
    res_junc = run_report(
        _write_ctx(tmp_path, src, junc_file),
        str(src),
        InventoryOptions(),
        output=str(junc_file),
    )
    assert res_junc.errors[0].code == ExitCode.SAFETY_REFUSAL
    assert not (real_target / "rep.json").exists()

    # Output byte limit refused cleanly with zero written files
    over_out = out_dir / "over.json"
    res_over = run_report(
        _write_ctx(tmp_path, src, over_out, limits=Limits(output_bytes=32)),
        str(src),
        InventoryOptions(),
        output=str(over_out),
    )
    assert res_over.errors[0].code == ExitCode.SAFETY_REFUSAL
    assert resolve_exit(res_over) == ExitCode.SAFETY_REFUSAL
    assert not over_out.exists()
    assert res_over.outputs == ()

    # Preview mode (Mode.PREVIEW) writes nothing
    prev_out = out_dir / "preview.json"
    res_prev = run_report(
        _write_ctx(tmp_path, src, prev_out, mode=Mode.PREVIEW),
        str(src),
        InventoryOptions(),
        output=str(prev_out),
    )
    assert res_prev.errors == () and res_prev.preview is True
    assert not prev_out.exists()

    # Mid-write failure removes partial output safely without touching unrelated sibling
    sibling = out_dir / "unrelated.txt"
    sibling.write_bytes(b"safe")
    fail_out = out_dir / "fail_write.json"

    def _boom_write(p: Path, payload: Any, owned: dict[Path, tuple[int, int]]) -> bytes:
        fd = os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        try:
            with os.fdopen(fd, "wb") as f:
                from ustaad.core.paths import identity

                owned[p] = identity(os.fstat(f.fileno()))
                f.write(b"{partial")
        except Exception:
            raise
        raise OSError("simulated disk error")

    with monkeypatch.context() as m:
        m.setattr("ustaad.core.files._write", _boom_write)
        res_io = run_report(
            _write_ctx(tmp_path, src, fail_out),
            str(src),
            InventoryOptions(),
            output=str(fail_out),
        )
    assert resolve_exit(res_io) == ExitCode.INPUT_ERROR
    assert res_io.outputs == ()
    assert not fail_out.exists()
    assert sibling.read_bytes() == b"safe"

    # Incomplete report export records status='incomplete' and preserves PARTIAL_FAILURE
    (src / "locked").mkdir()
    real_scandir: Any = os.scandir

    def _deny_sub(p: Any) -> Any:
        if Path(p) == src / "locked":
            raise PermissionError("denied")
        return real_scandir(p)

    inc_out = out_dir / "incomplete.json"
    with monkeypatch.context() as m:
        m.setattr(os, "scandir", _deny_sub)
        res_inc_exp = run_report(
            _write_ctx(tmp_path, src, inc_out),
            str(src),
            InventoryOptions(recursive=True),
            output=str(inc_out),
        )
    assert resolve_exit(res_inc_exp) == ExitCode.PARTIAL_FAILURE
    assert inc_out.is_file()
    inc_doc = json.loads(inc_out.read_text(encoding="utf-8"))
    assert inc_doc["complete"] is False and inc_doc["status"] == "incomplete"
    assert inc_doc["limitations"]
