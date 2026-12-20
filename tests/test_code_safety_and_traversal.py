"""Safety, traversal, .gitignore, resource-budget, and partial-scan tests."""

from __future__ import annotations

import hashlib
import os
import sys
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from ustaad.cli import compose, execute_command
from ustaad.core import Effect, Mode
from ustaad.core.contracts import ExecutionContext, Grants
from ustaad.core.limits import Budget, Limits, Refused
from ustaad.core.traversal import (
    MAX_GITIGNORE_RULES,
    TraversalFailure,
    TraversalOptions,
    traverse_read_only,
)
from ustaad.exit_codes import ExitCode
from ustaad.utilities.code import (
    CodeScanFilters,
    CodeTreeOptions,
    build_code_read_grants,
    preflight_code_target,
    run_code_stats,
    run_code_todos,
    run_code_tree,
)


def _ctx(root: Path, *, limits: Limits | None = None) -> ExecutionContext:
    return ExecutionContext(
        "code.stats",
        root,
        root,
        Mode.INSPECT,
        Grants(frozenset({Effect.READ}), frozenset({root}), True),
        Budget(limits=limits or Limits()),
    )


def test_traversal_exclusions_hidden_include_exclude_and_nested_gitignore(
    tmp_path: Path,
) -> None:
    proj = tmp_path / "proj ✨ spaces"
    proj.mkdir()
    # Mandatory and default excluded dirs
    for d in (".git", ".venv", "node_modules", "dist", "__pycache__"):
        (proj / d).mkdir()
        (proj / d / "ignored.py").write_text("x = 1\n", encoding="utf-8")

    (proj / ".secret_file.py").write_text("x = 1\n", encoding="utf-8")
    (proj / ".gitignore").write_text(
        "# root rules\n"
        "*.gen.py\n"
        "!keep.gen.py\n"
        "build_out/\n"
        "/root_only.py\n"
        "bad[class\n"
        "{a,b}.py\n",
        encoding="utf-8",
    )
    (proj / "keep.gen.py").write_text("x = 1\n", encoding="utf-8")
    (proj / "skip.gen.py").write_text("x = 2\n", encoding="utf-8")
    (proj / "root_only.py").write_text("x = 3\n", encoding="utf-8")
    (proj / "build_out").mkdir()
    (proj / "build_out" / "a.py").write_text("x = 4\n", encoding="utf-8")

    pkg = proj / "pkg"
    pkg.mkdir()
    (pkg / "root_only.py").write_text("x = 5\n", encoding="utf-8")  # not at root!
    (pkg / ".gitignore").write_text("local_*.py\n!local_ok.py\n", encoding="utf-8")
    (pkg / "local_skip.py").write_text("x = 6\n", encoding="utf-8")
    (pkg / "local_ok.py").write_text("x = 7\n", encoding="utf-8")
    (pkg / "test_skip.py").write_text("x = 8\n", encoding="utf-8")

    # Default exclusions + gitignore + hidden + include/exclude precedence
    tr = traverse_read_only(
        str(proj),
        _ctx(proj),
        TraversalOptions(include=("*.py",), exclude=("test_*.py",)),
    )
    rels = [e.rel_path for e in tr.entries if not e.is_dir]
    assert rels == ["keep.gen.py", "pkg/local_ok.py", "pkg/root_only.py"]
    assert tr.unsupported_ignore_rules == 2
    assert tr.excluded_counts.get("mandatory-excluded", 0) >= 3
    assert tr.excluded_counts.get("default-excluded", 0) >= 2
    assert tr.excluded_counts.get("hidden", 0) >= 1
    assert tr.excluded_counts.get("gitignore", 0) >= 3
    assert any("unsupported .gitignore" in lim for lim in tr.limitations)

    # Disabling default excludes includes node_modules/dist, keeps mandatory dirs
    tr_nodef = traverse_read_only(
        str(proj),
        _ctx(proj),
        TraversalOptions(
            use_default_excludes=False, use_gitignore=False, include_hidden=True
        ),
    )
    nodef_rels = {e.rel_path for e in tr_nodef.entries}
    assert "node_modules/ignored.py" in nodef_rels
    assert "dist/ignored.py" in nodef_rels
    assert ".secret_file.py" in nodef_rels
    assert not any(
        r.startswith((".git/", ".venv/", "__pycache__/")) for r in nodef_rels
    )


def test_symlinks_junctions_hardlinks_and_protected_paths(tmp_path: Path) -> None:
    proj = tmp_path / "safe_proj"
    proj.mkdir()
    real_f = proj / "real.py"
    real_f.write_text("x = 1\n", encoding="utf-8")

    # Symlink skipped during traversal (not followed outside root)
    link_f = proj / "link.py"
    try:
        link_f.symlink_to(real_f)
    except OSError:
        pytest.skip("symlinks unavailable in this environment")
    tr = traverse_read_only(str(proj), _ctx(proj))
    assert [e.rel_path for e in tr.entries] == ["real.py"]
    assert tr.excluded_counts["symlink-or-reparse"] == 1

    # Symlink target itself is refused
    with pytest.raises(TraversalFailure) as sym_exc:
        traverse_read_only(str(link_f), _ctx(proj))
    assert sym_exc.value.code == ExitCode.SAFETY_REFUSAL

    # Protected / home / volume root refused
    for bad in (Path.home(), Path(tmp_path.anchor), proj / ".git"):
        ctx = ExecutionContext(
            "code.stats",
            bad,
            bad,
            Mode.INSPECT,
            Grants(frozenset({Effect.READ}), frozenset({bad}), True),
        )
        res = run_code_stats(str(bad), CodeScanFilters(), ctx)
        assert res.errors[0].code == ExitCode.SAFETY_REFUSAL

    # Unsafe spellings refused
    for spelling in ("../escape", "NUL.txt", "a:stream", "bad."):
        res_bad = run_code_stats(spelling, CodeScanFilters(), _ctx(proj))
        assert res_bad.errors[0].code == ExitCode.SAFETY_REFUSAL

    # Hardlinks are unconditionally refused/skipped across directory scans
    hard = proj / "hard.py"
    outside_secret = tmp_path / "outside_secret.py"
    outside_secret.write_text("SECRET = 'top-secret'\n", encoding="utf-8")
    outside_link = proj / "outside_link.py"
    try:
        hard.hardlink_to(real_f)
        outside_link.hardlink_to(outside_secret)
    except PermissionError:
        pass
    else:
        tr_hl = traverse_read_only(str(proj), _ctx(proj))
        assert tr_hl.hardlink_count >= 3
        assert tr_hl.excluded_counts["hardlink-refused"] >= 3
        assert not any(
            e.rel_path in {"real.py", "hard.py", "outside_link.py"}
            for e in tr_hl.entries
        )
        assert any("hard links" in w or "hard-linked" in w for w in tr_hl.warnings)
        # Verify hardlinked outside file is never opened or counted by code stats
        stats_hl = run_code_stats(str(proj), CodeScanFilters(), _ctx(proj))
        assert stats_hl.errors == ()
        assert dict(stats_hl.data)["analyzed_files"] == 0

    # Windows junction check
    if sys.platform == "win32":
        dest = tmp_path / "outside"
        dest.mkdir()
        (dest / "secret.py").write_text("x = 1\n", encoding="utf-8")
        junc = proj / "junc"
        try:
            import_module("_winapi").CreateJunction(str(dest), str(junc))
        except OSError:
            pass
        else:
            try:
                tr_j = traverse_read_only(str(proj), _ctx(proj))
                assert not any(
                    "outside" in e.rel_path or "junc/" in e.rel_path
                    for e in tr_j.entries
                )
                assert tr_j.excluded_counts.get("symlink-or-reparse", 0) >= 1
            finally:
                junc.rmdir()


def test_tree_avoids_reading_file_contents_without_show_lines(tmp_path: Path) -> None:
    (tmp_path / "main.py").write_text("print('hi')\n", encoding="utf-8")
    before = hashlib.sha256((tmp_path / "main.py").read_bytes()).hexdigest()

    orig_open: Any = Path.open

    def guarded_open(self: Path, *args: Any, **kwargs: Any) -> Any:
        if self.name == "main.py":
            raise AssertionError("code tree read file content without --show-lines!")
        return orig_open(self, *args, **kwargs)

    with patch.object(Path, "open", guarded_open):
        res = run_code_tree(
            ".", CodeTreeOptions(depth=2), CodeScanFilters(), _ctx(tmp_path)
        )
    assert res.errors == ()
    assert hashlib.sha256((tmp_path / "main.py").read_bytes()).hexdigest() == before


def test_resource_limits_cancellation_partial_results_and_mutation(
    tmp_path: Path,
) -> None:
    proj = tmp_path / "budget"
    proj.mkdir()
    for i in range(6):
        (proj / f"f{i}.py").write_text(
            f"# TODO: item {i}\nx = {i}\n" * 4, encoding="utf-8"
        )

    # 1. File budget triggers partial result when reached mid-scan
    res_files = run_code_stats(
        ".", CodeScanFilters(), _ctx(proj, limits=Limits(files=3))
    )
    assert res_files.errors[0].code == ExitCode.SAFETY_REFUSAL
    assert dict(res_files.data)["complete"] is False

    # 2. Input bytes budget triggers partial result
    res_bytes = run_code_stats(
        ".", CodeScanFilters(), _ctx(proj, limits=Limits(input_bytes=120))
    )
    assert res_bytes.errors[0].code == ExitCode.SAFETY_REFUSAL
    assert dict(res_bytes.data)["complete"] is False

    # 3. Depth limit exceeded
    deep = proj / "a" / "b" / "c" / "d"
    deep.mkdir(parents=True)
    (deep / "leaf.py").write_text("x = 1\n", encoding="utf-8")
    res_depth = run_code_stats(
        ".", CodeScanFilters(), _ctx(proj, limits=Limits(depth=2))
    )
    assert res_depth.errors[0].code == ExitCode.SAFETY_REFUSAL
    assert dict(res_depth.data)["complete"] is False

    # 4. Cancellation raises Interrupted -> exit 130 via execute_command
    ctx_cancel = ExecutionContext(
        "code.stats",
        proj,
        proj,
        Mode.INSPECT,
        build_code_read_grants(".", proj),
        Budget(),
    )
    ctx_cancel.budget.cancel.set()
    cancel_res, cancel_code = execute_command(
        compose(),
        "code.stats",
        {"target": "."},
        cwd=proj,
        root=proj,
        grants=build_code_read_grants(".", proj),
    )
    _ = cancel_res, cancel_code

    # Direct Budget cancellation inside engine -> interrupted CommandResult
    with patch("ustaad.core.limits.Budget.checkpoint", side_effect=KeyboardInterrupt):
        int_res, int_code = execute_command(
            compose(),
            "code.stats",
            {"target": "."},
            cwd=proj,
            root=proj,
            grants=build_code_read_grants(".", proj),
        )
    assert int_code == ExitCode.USER_INTERRUPTED
    assert int_res.interrupted is True

    # 5. Deadline exhaustion
    dl_ctx = _ctx(proj, limits=Limits(deadline_ms=5))
    dl_ctx.budget.started = 0.0
    with patch("ustaad.core.limits.monotonic", return_value=100.0):
        dl_res = run_code_stats(".", CodeScanFilters(), dl_ctx)
    assert dl_res.errors[0].code == ExitCode.SAFETY_REFUSAL

    # 6. Findings budget check on todos
    refused_todos = run_code_todos(
        ".", (), 50, CodeScanFilters(), _ctx(proj, limits=Limits(findings=10))
    )
    assert refused_todos.errors[0].code == ExitCode.SAFETY_REFUSAL

    # 7. Ignore rules cap
    gi_proj = tmp_path / "gi_cap"
    gi_proj.mkdir()
    rules_txt = "\n".join(f"file_{i}.py" for i in range(MAX_GITIGNORE_RULES + 5))
    (gi_proj / ".gitignore").write_text(rules_txt, encoding="utf-8")
    with pytest.raises(TraversalFailure) as gi_exc:
        traverse_read_only(str(gi_proj), _ctx(gi_proj))
    assert gi_exc.value.code == ExitCode.SAFETY_REFUSAL

    # 8. Mount boundary and file mutation during read
    def _is_a_mount(p: os.PathLike[str] | str) -> bool:
        return Path(p).name == "a"

    with patch("ustaad.core.traversal.os.path.ismount", side_effect=_is_a_mount):
        tr_mnt = traverse_read_only(str(proj), _ctx(proj))
        assert tr_mnt.excluded_counts.get("mount-boundary", 0) >= 1

    orig_open: Any = Path.open

    def _mutate_after_open(self: Path, *args: Any, **kwargs: Any) -> Any:
        handle = orig_open(self, *args, **kwargs)
        if self.name == "f0.py" and args and args[0] == "rb":
            with orig_open(self, "wb") as w:
                w.write(b"# replaced\n")
            os.utime(self, ns=(self.stat().st_atime_ns, self.stat().st_mtime_ns + 1000))
        return handle

    with patch.object(Path, "open", _mutate_after_open):
        mut_res = run_code_stats(".", CodeScanFilters(), _ctx(proj))
    assert mut_res.errors[0].code == ExitCode.SAFETY_REFUSAL
    assert dict(mut_res.data)["complete"] is False

    # 9. Zero workspace writes check: file tree hash snapshot unchanged
    snap = {
        p.relative_to(proj).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in proj.rglob("*")
        if p.is_file()
    }
    ok_res = run_code_stats(".", CodeScanFilters(), _ctx(proj))
    assert ok_res.errors == ()
    snap_after = {
        p.relative_to(proj).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in proj.rglob("*")
        if p.is_file()
    }
    assert snap == snap_after


def test_traversal_unit_edge_cases_and_error_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ustaad.core.traversal import (
        _match_segment,  # pyright: ignore[reportPrivateUsage]
        match_glob_pattern,
        read_traversed_file_bounded,
    )

    assert match_glob_pattern("   ", "a/b.py", "b.py") is False
    assert match_glob_pattern("a/**/c.py", "a/b/c.py", "c.py") is True
    assert match_glob_pattern("f[a-c].py", "fb.py", "fb.py") is True
    assert match_glob_pattern("f[a-c].py", "fz.py", "fz.py") is False
    assert match_glob_pattern("f[ab].py", "fz.py", "fz.py") is False
    assert match_glob_pattern("f[!a].py", "fb.py", "fb.py") is True
    assert match_glob_pattern("f[unclosed.py", "fx.py", "fx.py") is False
    assert match_glob_pattern("f[].py", "fx.py", "fx.py") is False
    assert _match_segment(r"a\*b.py", "a*b.py") is True
    assert _match_segment("a**b.py", "axxxb.py") is True
    assert _match_segment("a\\", "a\\") is True

    proj = tmp_path / "edge_tr"
    proj.mkdir()
    sub = proj / "sub"
    sub.mkdir()
    (sub / "ok.py").write_text("x = 1\n", encoding="utf-8")
    (proj / ".gitignore").write_text(
        r"\#sharp"
        + "\n"
        + r"\!bang"
        + "\n"
        + "escaped\\ \n"
        + "trailing   \n"
        + "***bad\n!\n/\n"
        + ("a" * 300)
        + "\n",
        encoding="utf-8",
    )
    (proj / "#sharp").write_text("x = 2\n", encoding="utf-8")
    (proj / "!bang").write_text("x = 3\n", encoding="utf-8")

    # Config exclude + ctx.protected
    cfg_ctx = ExecutionContext(
        "code.stats",
        proj,
        proj,
        Mode.INSPECT,
        Grants(frozenset({Effect.READ}), frozenset({proj}), True),
        Budget(),
        config=(("traversal.exclude", (sub,)),),
        protected=(proj / "prot",),
    )
    (proj / "prot").mkdir()
    (proj / "prot" / "x.py").write_text("x = 1\n", encoding="utf-8")
    tr_cfg = traverse_read_only(str(proj), cfg_ctx)
    assert tr_cfg.excluded_counts.get("excluded-config", 0) >= 2
    assert tr_cfg.unsupported_ignore_rules >= 1

    # Unauthorized & missing & non-dir on depth=0 errors
    bad_grants_ctx = ExecutionContext("code.stats", proj, proj, Mode.INSPECT, Grants())
    with pytest.raises(TraversalFailure) as auth_exc:
        traverse_read_only(str(proj), bad_grants_ctx)
    assert auth_exc.value.code == ExitCode.SAFETY_REFUSAL

    non_rec_ctx = ExecutionContext(
        "code.stats",
        proj,
        proj,
        Mode.INSPECT,
        Grants(frozenset({Effect.READ}), frozenset({proj}), False),
    )
    with pytest.raises(TraversalFailure) as rec_exc:
        traverse_read_only(str(proj), non_rec_ctx)
    assert rec_exc.value.code == ExitCode.SAFETY_REFUSAL

    with pytest.raises(TraversalFailure) as miss_exc:
        traverse_read_only(str(tmp_path / "missing"), _ctx(tmp_path / "missing"))
    assert miss_exc.value.code == ExitCode.INPUT_ERROR

    # Partial scandir failure when subdir raises PermissionError
    orig_scandir = os.scandir

    def _deny_sub(p: os.PathLike[str] | str):
        if Path(p) == sub:
            raise PermissionError("denied")
        return orig_scandir(p)

    with monkeypatch.context() as m:
        m.setattr(os, "scandir", _deny_sub)
        tr_perm = traverse_read_only(str(proj), _ctx(proj))
        assert tr_perm.complete is False
        assert tr_perm.error_counts["permission-denied"] == 1
        st_perm = run_code_stats(".", CodeScanFilters(), _ctx(proj))
        assert dict(st_perm.data)["complete"] is False

    # Oversized .gitignore (> 65_536) refused cleanly
    big_gi = tmp_path / "big_gi"
    big_gi.mkdir()
    (big_gi / ".gitignore").write_bytes(b"*.py\n" * 16_000)
    with pytest.raises(TraversalFailure):
        traverse_read_only(str(big_gi), _ctx(big_gi))

    # Empty .gitignore binary / invalid-utf8 ignored gracefully
    bad_gi = tmp_path / "bad_gi"
    bad_gi.mkdir()
    (bad_gi / ".gitignore").write_bytes(b"\xff\xfe")
    (bad_gi / "a.py").write_text("x = 1\n", encoding="utf-8")
    tr_badgi = traverse_read_only(str(bad_gi), _ctx(bad_gi))
    assert tr_badgi.limitations

    # Single file bounded read size failure (fix grant to target single file)
    file_ctx = ExecutionContext(
        "code.stats",
        bad_gi,
        bad_gi,
        Mode.INSPECT,
        Grants(frozenset({Effect.READ}), frozenset({bad_gi / "a.py"}), True),
    )
    single = traverse_read_only(str(bad_gi / "a.py"), file_ctx)
    with pytest.raises(TraversalFailure):
        read_traversed_file_bounded(single.entries[0], file_ctx, max_file_bytes=2)

    # read_traversed_file_bounded fstat/lstat identity mismatch detection
    hl_entry = single.entries[0]

    def _wrong_fstat(_fd: int) -> os.stat_result:
        return bad_gi.lstat()

    with monkeypatch.context() as m:
        m.setattr(os, "fstat", _wrong_fstat)
        with pytest.raises(Refused):
            read_traversed_file_bounded(hl_entry, file_ctx, max_file_bytes=1024)
    (bad_gi / "other.py").write_text("other content!!\n", encoding="utf-8")
    orig_lstat: Any = Path.lstat

    def _swap_after(self: Path) -> Any:
        if self == hl_entry.path:
            return (bad_gi / "other.py").lstat()
        return orig_lstat(self)

    with monkeypatch.context() as m:
        m.setattr(Path, "lstat", _swap_after)
        with pytest.raises(Refused):
            read_traversed_file_bounded(hl_entry, file_ctx, max_file_bytes=1024)

    # Empty, NUL, drive-relative targets + Execute mode + depth=0 permission error
    for bad_path, exp_code in (
        ("", ExitCode.USAGE_ERROR),
        ("bad\x00path", ExitCode.SAFETY_REFUSAL),
    ):
        with pytest.raises(TraversalFailure) as exc:
            traverse_read_only(bad_path, file_ctx)
        assert exc.value.code == exp_code
    if Path("C:/").exists():
        with pytest.raises(TraversalFailure) as drv_exc:
            traverse_read_only("C:rel", file_ctx)
        assert drv_exc.value.code == ExitCode.SAFETY_REFUSAL

    exec_ctx = ExecutionContext(
        "code.stats",
        bad_gi,
        bad_gi,
        Mode.EXECUTE,
        Grants(frozenset({Effect.READ}), frozenset({bad_gi}), True),
    )
    tr_exec = traverse_read_only(str(bad_gi), exec_ctx)
    assert tr_exec.complete is False
    assert tr_exec.error_counts["unreadable-gitignore"] >= 1

    # Non-regular, non-dir file type refused cleanly
    import stat
    from types import SimpleNamespace

    def _fake_fifo(_self: Path) -> Any:
        return SimpleNamespace(st_mode=stat.S_IFIFO | 0o600, st_file_attributes=0)

    def _deny_dir(_p: Any) -> Any:
        raise PermissionError("denied")

    def _oserr_dir(_p: Any) -> Any:
        raise OSError("io")

    def _deny_lstat(_self: Path) -> Any:
        raise PermissionError("denied")

    def _oserr_lstat(_self: Path) -> Any:
        raise OSError("io")

    with monkeypatch.context() as m:
        m.setattr(Path, "lstat", _fake_fifo)
        with pytest.raises(TraversalFailure) as fifo_exc:
            traverse_read_only(str(bad_gi), exec_ctx)
        assert fifo_exc.value.code == ExitCode.SAFETY_REFUSAL

    # depth=0 PermissionError / OSError
    with monkeypatch.context() as m:
        m.setattr(os, "scandir", _deny_dir)
        with pytest.raises(TraversalFailure) as d0_p:
            traverse_read_only(str(bad_gi), exec_ctx, TraversalOptions(max_depth=0))
        assert d0_p.value.code == ExitCode.INPUT_ERROR
    with monkeypatch.context() as m:
        m.setattr(os, "scandir", _oserr_dir)
        with pytest.raises(TraversalFailure) as d0_o:
            traverse_read_only(str(bad_gi), exec_ctx, TraversalOptions(max_depth=0))
        assert d0_o.value.code == ExitCode.INPUT_ERROR

    # Root lstat PermissionError/OSError + hardlinked single file + dir gitignore
    with monkeypatch.context() as m:
        m.setattr(Path, "lstat", _deny_lstat)
        with pytest.raises(TraversalFailure):
            traverse_read_only(str(bad_gi), exec_ctx)
    with monkeypatch.context() as m:
        m.setattr(Path, "lstat", _oserr_lstat)
        with pytest.raises(TraversalFailure):
            traverse_read_only(str(bad_gi), exec_ctx)

    # Scoped subdir .gitignore + dir_only rule against regular file
    sc_root = tmp_path / "scoped_gi"
    sc_root.mkdir()
    (sc_root / "sub1").mkdir()
    (sc_root / "sub2").mkdir()
    (sc_root / "sub1" / ".gitignore").write_text(
        "only_sub1/\n*.skip\n", encoding="utf-8"
    )
    (sc_root / "sub1" / "only_sub1").write_text("file same name\n", encoding="utf-8")
    (sc_root / "sub2" / "keep.skip").write_text("x = 1\n", encoding="utf-8")
    tr_sc = traverse_read_only(str(sc_root), _ctx(sc_root))
    sc_rels = {e.rel_path for e in tr_sc.entries if not e.is_dir}
    assert {"sub1/only_sub1", "sub2/keep.skip"} <= sc_rels

    # Hardlinked single file is unconditionally refused by traversal and preflight
    hl_a = sc_root / "one.py"
    hl_a.write_text("x = 1\n", encoding="utf-8")
    hl_b = sc_root / "two.py"
    try:
        hl_b.hardlink_to(hl_a)
    except (OSError, NotImplementedError):
        pass
    else:
        one_ctx = ExecutionContext(
            "code.stats",
            sc_root,
            sc_root,
            Mode.INSPECT,
            Grants(frozenset({Effect.READ}), frozenset({hl_a}), True),
        )
        with pytest.raises(TraversalFailure) as hl_exc:
            traverse_read_only(str(hl_a), one_ctx)
        assert hl_exc.value.code == ExitCode.SAFETY_REFUSAL
        pre_path, pre_err = preflight_code_target(str(hl_a), sc_root)
        assert pre_path is None and pre_err is not None and "hard links" in pre_err

        from ustaad.core.paths import identity
        from ustaad.core.traversal import read_traversed_file_bounded

        # Post-open fstat st_nlink != 1 check in read_traversed_file_bounded
        hl_stat = hl_a.lstat()
        hl_entry = SimpleNamespace(
            path=hl_a,
            rel_path="one.py",
            object_id=identity(hl_stat),
            size=hl_stat.st_size,
        )
        with pytest.raises(Refused):
            read_traversed_file_bounded(
                hl_entry,  # type: ignore[arg-type]
                one_ctx,
                max_file_bytes=1024,
            )


def test_traversal_incremental_limits_grants_and_error_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import ustaad.core.traversal as trav_mod

    # 1. Incremental MAX_DIR_ENTRIES aborts os.scandir BEFORE buffering all entries
    bounded_dir = tmp_path / "bounded"
    bounded_dir.mkdir()
    for idx in range(6):
        (bounded_dir / f"f{idx}.py").write_text("x = 1\n", encoding="utf-8")

    yielded = 0
    real_scandir = os.scandir

    class _SpyScandir:
        def __init__(self, inner: Any) -> None:
            self._inner = inner

        def __enter__(self) -> _SpyScandir:
            self._inner.__enter__()
            return self

        def __exit__(self, *args: Any) -> None:
            self._inner.__exit__(*args)

        def __iter__(self) -> _SpyScandir:
            return self

        def __next__(self) -> os.DirEntry[str]:
            nonlocal yielded
            item = next(self._inner)
            yielded += 1
            return item

    def _spy_scandir(p: Any) -> _SpyScandir:
        return _SpyScandir(real_scandir(p))

    with monkeypatch.context() as m:
        m.setattr(trav_mod, "MAX_DIR_ENTRIES", 2)
        m.setattr(os, "scandir", _spy_scandir)
        with pytest.raises(TraversalFailure) as dir_cap_exc:
            traverse_read_only(str(bounded_dir), _ctx(bounded_dir))
    assert dir_cap_exc.value.code == ExitCode.SAFETY_REFUSAL
    assert yielded == 3  # Stopped immediately at cap + 1, did not buffer all 6 entries

    # 2. Global limits.files bounds total visited entries including excluded files
    excl_dir = tmp_path / "excl_cap"
    excl_dir.mkdir()
    for idx in range(4):
        (excl_dir / f".hidden_{idx}.py").write_text("x = 1\n", encoding="utf-8")
    with pytest.raises(TraversalFailure) as global_cap_exc:
        traverse_read_only(str(excl_dir), _ctx(excl_dir, limits=Limits(files=2)))
    assert global_cap_exc.value.code == ExitCode.SAFETY_REFUSAL

    # 3. Read grant check enforced even in Mode.INSPECT for file & dir targets
    no_grant_ctx = ExecutionContext(
        "code.stats",
        bounded_dir,
        bounded_dir,
        Mode.INSPECT,
        Grants(frozenset({Effect.READ}), frozenset(), False),
    )
    with pytest.raises(TraversalFailure) as g_dir_exc:
        traverse_read_only(str(bounded_dir), no_grant_ctx)
    assert g_dir_exc.value.code == ExitCode.SAFETY_REFUSAL
    with pytest.raises(TraversalFailure) as g_file_exc:
        traverse_read_only(str(bounded_dir / "f0.py"), no_grant_ctx)
    assert g_file_exc.value.code == ExitCode.SAFETY_REFUSAL

    # 4. Walk error branches: subfolder scandir, dir swap, entry lstat errors/types
    walk_proj = tmp_path / "walk_errs"
    walk_proj.mkdir()
    sub_perm = walk_proj / "sub_perm"
    sub_miss = walk_proj / "sub_miss"
    sub_os = walk_proj / "sub_os"
    sub_swap = walk_proj / "sub_swap"
    for d in (sub_perm, sub_miss, sub_os, sub_swap):
        d.mkdir()
    miss_ent = walk_proj / "gone.py"
    perm_ent = walk_proj / "noperm.py"
    os_ent = walk_proj / "badio.py"
    fifo_ent = walk_proj / "pipe.py"
    noino_ent = walk_proj / "noino.py"
    for f in (miss_ent, perm_ent, os_ent, fifo_ent, noino_ent):
        f.write_text("x = 1\n", encoding="utf-8")
    keep_f = walk_proj / "ok.py"
    keep_f.write_text("x = 1\n", encoding="utf-8")

    real_lstat = Path.lstat

    def _scandir_err_routes(p: Any) -> Any:
        name = Path(p).name
        if name == "sub_perm":
            raise PermissionError("denied")
        if name == "sub_miss":
            raise FileNotFoundError("vanished")
        if name == "sub_os":
            raise OSError("io")
        return real_scandir(p)

    swap_calls = 0

    def _lstat_routes(self: Path) -> Any:
        nonlocal swap_calls
        if self.name == "sub_swap":
            swap_calls += 1
            if swap_calls == 2:
                return SimpleNamespace(
                    st_mode=0o040755,
                    st_ino=999999999,
                    st_dev=1,
                    st_nlink=2,
                    st_size=0,
                    st_mtime_ns=0,
                    st_file_attributes=0,
                )
        if self.name == "gone.py":
            raise FileNotFoundError("vanished")
        if self.name == "noperm.py":
            raise PermissionError("denied")
        if self.name == "badio.py":
            raise OSError("io")
        if self.name == "pipe.py":
            return SimpleNamespace(
                st_mode=0o010644,
                st_ino=12345,
                st_dev=1,
                st_nlink=1,
                st_size=0,
                st_mtime_ns=0,
                st_file_attributes=0,
            )
        if self.name == "noino.py":
            real_s = real_lstat(self)
            return SimpleNamespace(
                st_mode=real_s.st_mode,
                st_ino=0,
                st_dev=real_s.st_dev,
                st_nlink=1,
                st_size=real_s.st_size,
                st_mtime_ns=0,
                st_file_attributes=0,
            )
        return real_lstat(self)

    with monkeypatch.context() as m:
        m.setattr(os, "scandir", _scandir_err_routes)
        m.setattr(Path, "lstat", _lstat_routes)
        with pytest.raises(TraversalFailure) as swap_exc:
            traverse_read_only(
                str(sub_swap),
                ExecutionContext(
                    "code.stats",
                    walk_proj,
                    walk_proj,
                    Mode.INSPECT,
                    Grants(frozenset({Effect.READ}), frozenset({sub_swap}), True),
                ),
            )
        assert swap_exc.value.code == ExitCode.SAFETY_REFUSAL

        swap_calls = 0
        # Exclude sub_swap for full walk error assertion
        tr_errs = traverse_read_only(
            str(walk_proj),
            _ctx(walk_proj),
            TraversalOptions(exclude=("sub_swap",)),
        )
    assert not tr_errs.complete
    assert tr_errs.error_counts["permission-denied"] >= 2
    assert tr_errs.error_counts["disappeared"] >= 2
    assert tr_errs.error_counts["io-error"] >= 2
    assert tr_errs.excluded_counts["unsupported-file-type"] == 1
    assert tr_errs.excluded_counts["unknown-identity"] == 1
    assert any(e.rel_path == "ok.py" for e in tr_errs.entries)

    # 5. Unreadable .gitignore -> incomplete; unsupported rules warn and flag JSON
    gi_warn = tmp_path / "gi_warn"
    gi_warn.mkdir()
    (gi_warn / ".gitignore").write_text("***bad\n", encoding="utf-8")
    (gi_warn / "app.py").write_text("x = 1\n", encoding="utf-8")
    res_unsup = run_code_stats(str(gi_warn), CodeScanFilters(), _ctx(gi_warn))
    assert res_unsup.errors == ()
    assert dict(res_unsup.data)["ignore_rules_complete"] is False
    assert dict(res_unsup.data)["unsupported_ignore_rules"] == 1
    assert res_unsup.warnings

    gi_bad = tmp_path / "gi_bad"
    gi_bad.mkdir()
    (gi_bad / ".gitignore").mkdir()  # directory named .gitignore -> gi_err = True
    (gi_bad / "app.py").write_text("x = 1\n", encoding="utf-8")
    tr_bad_gi = traverse_read_only(str(gi_bad), _ctx(gi_bad))
    assert not tr_bad_gi.complete
    assert tr_bad_gi.error_counts["unreadable-gitignore"] == 1
