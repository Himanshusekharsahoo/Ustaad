"""Batch 06B tests for ustaad files duplicates detection and safety."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path
from typing import Any, cast

import pytest
from tests._cli_helpers import python_executable
from typer.testing import CliRunner

from ustaad.cli import app, compose
from ustaad.core import Effect, Mode
from ustaad.core.contracts import ExecutionContext, Grants
from ustaad.core.hashing import HashResult, PartialFingerprint
from ustaad.core.limits import Budget, Limits
from ustaad.core.reporting import resolve_exit
from ustaad.core.traversal import TraversalEntry
from ustaad.exit_codes import ExitCode
from ustaad.utilities.files import (
    DEFAULT_DUPLICATES_TOP,
    InventoryOptions,
    run_duplicates,
)


def _ctx(
    root: Path, *, limits: Limits | None = None, recursive: bool = True
) -> ExecutionContext:
    return ExecutionContext(
        "files.duplicates",
        root,
        root,
        Mode.INSPECT,
        Grants(frozenset({Effect.READ}), frozenset({root}), recursive),
        Budget(limits) if limits is not None else Budget(),
    )


def _snapshot(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        out[rel] = "dir" if p.is_dir() else hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def _run_cli(args: list[str], *, cwd: Path) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["NO_COLOR"] = "1"
    return subprocess.run(
        [python_executable(), "-m", "ustaad", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=30,
    )


def test_duplicates_pipeline_collisions_ranking_limits_and_safety(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify full duplicates pipeline, simulated SHA-256 collisions, and safety."""
    assert DEFAULT_DUPLICATES_TOP == 20
    # Empty & unique directories
    empty_d = tmp_path / "empty_d"
    empty_d.mkdir()
    r_emp = run_duplicates(_ctx(empty_d), str(empty_d), InventoryOptions())
    assert resolve_exit(r_emp) == ExitCode.SUCCESS
    assert dict(r_emp.data)["duplicate_groups_count"] == 0

    proj = tmp_path / "dup_proj"
    (proj / "sub").mkdir(parents=True)
    (proj / ".git").mkdir()
    (proj / ".git" / "x").write_bytes(b"AAAA")
    (proj / ".gitignore").write_text("*.ign\n", encoding="utf-8")

    # Group 1: 3 copies of 100-byte payload (wasted = 200)
    (proj / "big_a.bin").write_bytes(b"P" * 100)
    (proj / "big_b.bin").write_bytes(b"P" * 100)
    (proj / "sub" / "big_c.bin").write_bytes(b"P" * 100)
    # Hardlinked files MUST NOT be grouped as distinct duplicates
    (proj / "hl_a.bin").write_bytes(b"H" * 90)
    os.link(proj / "hl_a.bin", proj / "hl_b.bin")

    # Group 2: multi-chunk (> 65536 bytes) 2 copies (wasted = 70000)
    mc = (b"MultiChunk!" * 7000)[:70_000]
    (proj / "mc1.dat").write_bytes(mc)
    (proj / "sub" / "mc2.dat").write_bytes(mc)

    # Group 3: 2 empty files (0 bytes -> wasted = 0)
    (proj / "e1.empty").write_bytes(b"")
    (proj / "e2.empty").write_bytes(b"")

    # Same size as big (100B), different prefix
    (proj / "diff_pref.bin").write_bytes(b"Q" + b"P" * 99)
    # Same prefix (> 4096 bytes) but different tail (> 8000 bytes)
    same_pref = b"R" * 5000
    (proj / "tail_1.dat").write_bytes(same_pref + b"TAIL1")
    (proj / "tail_2.dat").write_bytes(same_pref + b"TAIL2")
    # Ignored duplicate
    (proj / "dup.ign").write_bytes(b"P" * 100)

    snap_before = _snapshot(proj)

    # Recursive analysis with min_size=0, top=1 checks statistics invariance & ranking
    res_t1 = run_duplicates(
        _ctx(proj), str(proj), InventoryOptions(recursive=True), min_size=0, top=1
    )
    assert resolve_exit(res_t1) == ExitCode.SUCCESS
    dt1 = dict(res_t1.data)
    assert dt1["complete"] is True
    assert dt1["duplicate_groups_count"] == 3
    assert dt1["duplicate_files_count"] == 7  # 2 mc + 3 big + 2 empty
    assert dt1["redundant_copies_count"] == 4
    assert dt1["estimated_wasted_bytes"] == 70_000 + 200
    assert dt1["total_duplicate_logical_bytes"] == (70_000 * 2) + (100 * 3)
    assert int(cast(int, dt1["exact_comparisons_performed"])) >= 4
    assert dt1["returned_groups"] == 1 and dt1["omitted_groups"] == 2
    assert dt1["truncated"] is True
    top_grp = cast(list[dict[str, Any]], dt1["groups"])[0]
    assert top_grp["size_bytes"] == 70_000
    assert [m["path"] for m in top_grp["members"]] == ["mc1.dat", "sub/mc2.dat"]

    # --top 0 summary preserves exact global totals
    res_t0 = run_duplicates(
        _ctx(proj), str(proj), InventoryOptions(recursive=True), min_size=0, top=0
    )
    dt0 = dict(res_t0.data)
    assert dt0["duplicate_groups_count"] == 3 and dt0["returned_groups"] == 0
    assert dt0["estimated_wasted_bytes"] == 70_200

    # Inclusive min_size & extension filter
    res_f = run_duplicates(
        _ctx(proj),
        str(proj),
        InventoryOptions(recursive=True, extensions=(".bin",)),
        min_size=100,
    )
    df = dict(res_f.data)
    assert df["duplicate_groups_count"] == 1
    assert df["duplicate_files_count"] == 3

    # Simulated full SHA-256 collision: same size + forced identical partial/full hash,
    # distinct bytes -> compare_traversed_files_streaming MUST keep them separate!
    col_dir = tmp_path / "col_sim"
    col_dir.mkdir()
    (col_dir / "x1.bin").write_bytes(b"AAAA" * 20)
    (col_dir / "x2.bin").write_bytes(b"BBBB" * 20)
    (col_dir / "x3.bin").write_bytes(b"AAAA" * 20)

    def _colliding_prefix(
        entry: TraversalEntry, ctx: ExecutionContext | None, **kwargs: Any
    ) -> PartialFingerprint:
        return PartialFingerprint(
            "sha256", "ff" * 32, entry.size, entry.size, True, False
        )

    def _colliding_full(
        entry: TraversalEntry, ctx: ExecutionContext | None, **kwargs: Any
    ) -> HashResult:
        return HashResult("sha256", "ff" * 32, entry.size, entry.size)

    with monkeypatch.context() as m:
        m.setattr(
            "ustaad.utilities.files._duplicates.hash_traversed_file_prefix",
            _colliding_prefix,
        )
        m.setattr(
            "ustaad.utilities.files._duplicates.hash_traversed_file", _colliding_full
        )
        res_col = run_duplicates(_ctx(col_dir), str(col_dir), InventoryOptions())
    dc = dict(res_col.data)
    assert dc["duplicate_groups_count"] == 1
    c_members = cast(list[dict[str, Any]], dc["groups"])[0]["members"]
    assert [m["path"] for m in c_members] == ["x1.bin", "x3.bin"]

    # Budget exhaustion during pipeline marks incomplete without false "0 duplicates"
    res_ex = run_duplicates(
        _ctx(proj, limits=Limits(input_bytes=120)),
        str(proj),
        InventoryOptions(recursive=True),
    )
    dex = dict(res_ex.data)
    assert dex["complete"] is False
    assert resolve_exit(res_ex) == ExitCode.PARTIAL_FAILURE

    # Cancellation during pipeline returns USER_INTERRUPTED (130)
    c_int = _ctx(proj)
    orig_cp = c_int.budget.checkpoint
    calls = 0

    def _abort_soon() -> None:
        nonlocal calls
        calls += 1
        if calls >= 12:
            c_int.budget.cancel.set()
        orig_cp()

    with monkeypatch.context() as m:
        m.setattr(c_int.budget, "checkpoint", _abort_soon)
        r_can = run_duplicates(c_int, str(proj), InventoryOptions(recursive=True))
    assert resolve_exit(r_can) == ExitCode.USER_INTERRUPTED

    assert _snapshot(proj) == snap_before


def test_duplicates_cli_options_formats_and_read_only(tmp_path: Path) -> None:
    """Verify files duplicates CLI flags, formats, help, and read-only guarantees."""
    reg = compose()
    desc = reg.entries["files.duplicates"]
    assert Effect.READ in desc.capabilities.effects
    assert Effect.CREATE not in desc.capabilities.effects

    hp = _run_cli(["files", "duplicates", "--help"], cwd=tmp_path)
    assert hp.returncode == int(ExitCode.SUCCESS)
    for opt in (
        "--recursive",
        "--depth",
        "--min-size",
        "--extension",
        "--top",
        "--format",
    ):
        assert opt in hp.stdout

    root = tmp_path / "cli_dup"
    root.mkdir()
    (root / "a.pdf").write_bytes(b"%PDF-same-content")
    (root / "b.pdf").write_bytes(b"%PDF-same-content")
    (root / "c.txt").write_bytes(b"unique")
    snap = _snapshot(root)

    j_res = _run_cli(
        [
            "files",
            "duplicates",
            str(root),
            "--recursive",
            "--extension",
            "pdf",
            "--min-size",
            "5B",
            "--top",
            "10",
            "--format",
            "json",
        ],
        cwd=tmp_path,
    )
    assert j_res.returncode == int(ExitCode.SUCCESS)
    assert j_res.stderr == ""
    jd = json.loads(j_res.stdout)["data"]
    assert jd["duplicate_groups_count"] == 1
    assert jd["duplicate_files_count"] == 2
    assert jd["estimated_wasted_bytes"] == len(b"%PDF-same-content")

    pl = _run_cli(["files", "duplicates", "--format", "plain"], cwd=root)
    assert pl.returncode == int(ExitCode.SUCCESS)
    assert "\x1b[" not in pl.stdout
    assert "DUPLICATE GROUPS" in pl.stdout

    assert CliRunner().invoke(app, ["files", "duplicates", str(root)]).exit_code == 0
    assert _snapshot(root) == snap


def test_duplicates_error_paths_multi_cluster_and_toctou(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify validation errors, multi-cluster hash collisions, and TOCTOU paths."""
    from ustaad.utilities.files import (
        _duplicates as _dup_mod,  # pyright: ignore[reportPrivateUsage]
    )

    proj = tmp_path / "edge_dup"
    proj.mkdir()
    (proj / "one.txt").write_bytes(b"sample")

    # Negative min_size, negative top, and file target rejected as USAGE_ERROR
    assert (
        run_duplicates(_ctx(proj), str(proj), min_size=-1).errors[0].code
        == ExitCode.USAGE_ERROR
    )
    assert (
        run_duplicates(_ctx(proj), str(proj), top=-1).errors[0].code
        == ExitCode.USAGE_ERROR
    )
    assert (
        run_duplicates(_ctx(proj / "one.txt"), str(proj / "one.txt")).errors[0].code
        == ExitCode.USAGE_ERROR
    )

    # Same size + colliding partial & full hashes across TWO distinct real pairs!
    cd = tmp_path / "clusters"
    cd.mkdir()
    (cd / "a1.bin").write_bytes(b"AAAA" * 30)
    (cd / "a2.bin").write_bytes(b"BBBB" * 30)
    (cd / "a3.bin").write_bytes(b"AAAA" * 30)
    (cd / "a4.bin").write_bytes(b"BBBB" * 30)

    def _fp(ent: TraversalEntry, ctx: ExecutionContext | None, **kw: Any) -> Any:
        return PartialFingerprint("sha256", "ab" * 32, ent.size, ent.size, True, False)

    def _fh(ent: TraversalEntry, ctx: ExecutionContext | None, **kw: Any) -> Any:
        return HashResult("sha256", "ab" * 32, ent.size, ent.size)

    with monkeypatch.context() as m:
        m.setattr("ustaad.utilities.files._duplicates.hash_traversed_file_prefix", _fp)
        m.setattr("ustaad.utilities.files._duplicates.hash_traversed_file", _fh)
        r_cl = run_duplicates(_ctx(cd), str(cd), InventoryOptions())
    dcl = dict(r_cl.data)
    assert dcl["duplicate_groups_count"] == 2
    assert dcl["duplicate_files_count"] == 4

    # Budget exhaustion MID-confirmation after prior group completes -> PARTIAL_FAILURE
    part = tmp_path / "part_dup"
    part.mkdir()
    (part / "z1.empty").write_bytes(b"")
    (part / "z2.empty").write_bytes(b"")
    (part / "q1.bin").write_bytes(b"Q" * 20)
    (part / "q2.bin").write_bytes(b"Q" * 20)
    (part / "p1.bin").write_bytes(b"X" * 80)
    (part / "p2.bin").write_bytes(b"X" * 80)
    r_part = run_duplicates(
        _ctx(part, limits=Limits(input_bytes=260)), str(part), InventoryOptions()
    )
    assert resolve_exit(r_part) == ExitCode.PARTIAL_FAILURE
    assert dict(r_part.data)["duplicate_groups_count"] == 2
    assert dict(r_part.data)["complete"] is False

    # Simulated identity change before finalize drops modified member safely
    orig_valid = _dup_mod._is_entry_still_valid  # pyright: ignore[reportPrivateUsage]

    def _drop_a3(ent: TraversalEntry) -> bool:
        return False if ent.rel_path == "a3.bin" else orig_valid(ent)

    with monkeypatch.context() as m:
        m.setattr("ustaad.utilities.files._duplicates._is_entry_still_valid", _drop_a3)
        r_chg = run_duplicates(_ctx(cd), str(cd), InventoryOptions())
    dchg = dict(r_chg.data)
    assert dchg["complete"] is False
    assert dchg["duplicate_groups_count"] == 1
