"""Batch 06C tests for shared transactions, durable journals, locking, and undo."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path
from typing import Any, cast

import pytest

from ustaad.config import locations
from ustaad.core import Effect, Mode
from ustaad.core.contracts import ExecutionContext, Grants
from ustaad.core.limits import Budget, Limits
from ustaad.core.paths import identity
from ustaad.core.reporting import resolve_exit
from ustaad.core.transactions import (
    TRANSACTION_SCHEMA,
    TRANSACTION_VERSION,
    PlannedOperation,
    TransactionFailure,
    TransactionJournalStore,
    TransactionPlan,
    execute_transaction_plan,
    run_undo_command,
    validate_safe_filename_segment,
)
from ustaad.exit_codes import ExitCode


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _ctx(
    cmd: str,
    root: Path,
    *targets: Path,
    mode: Mode = Mode.EXECUTE,
    effects: frozenset[Effect] = frozenset({Effect.READ, Effect.REPLACE}),
    recursive: bool = True,
    limits: Limits | None = None,
    protected: tuple[Path, ...] = (),
) -> ExecutionContext:
    return ExecutionContext(
        command_id=cmd,
        root=root,
        cwd=root,
        mode=mode,
        grants=Grants(effects=effects, targets=frozenset(targets), recursive=recursive),
        budget=Budget(limits or Limits()),
        protected=protected,
    )


def _op(
    idx: int, op_type: str, src: Path, dst: Path, root: Path, *, case_self: bool = False
) -> PlannedOperation:
    st = src.lstat()
    oid = identity(st)
    return PlannedOperation(
        op_id=f"op_{idx:04d}",
        op_type="move" if op_type == "move" else "rename",
        src=src,
        dst=dst,
        src_rel=src.relative_to(root).as_posix(),
        dst_rel=dst.relative_to(root).as_posix(),
        expected_src_id=oid,
        src_size=st.st_size,
        src_mtime_ns=st.st_mtime_ns,
        same_file_case_rename=case_self,
        expected_dst_id=oid if case_self else None,
    )


def test_journal_default_platformdirs_preview_zero_writes_and_auth(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify platformdirs store convention, zero-write preview, and closed auth."""
    _, default_state = locations()
    default_store = TransactionJournalStore()
    assert default_store.journal_dir == default_state / "transactions"

    jdir = tmp_path / "journal_state"
    store = TransactionJournalStore(jdir)
    root = tmp_path / "ws"
    root.mkdir()
    src = root / "a.txt"
    dst = root / "sub" / "a.txt"
    src.write_bytes(b"hello-tx")
    before_sha = _sha(src)

    plan = TransactionPlan(
        transaction_id="tx_preview_01",
        command_id="files.organize",
        operation_kind="organize",
        root_path=root,
        dest_root=None,
        recursive=False,
        created_dirs=(root / "sub",),
        operations=(_op(1, "move", src, dst, root),),
    )

    # Missing context fails closed
    with pytest.raises(PermissionError):
        execute_transaction_plan(None, plan, journal_store=store)

    # Mode.INSPECT, missing Effect.REPLACE, missing recursive grant -> SAFETY_REFUSAL
    assert (
        resolve_exit(
            execute_transaction_plan(
                _ctx("files.organize", root, root, mode=Mode.INSPECT),
                plan,
                journal_store=store,
            )
        )
        == ExitCode.SAFETY_REFUSAL
    )
    assert (
        resolve_exit(
            execute_transaction_plan(
                _ctx(
                    "files.organize",
                    root,
                    root,
                    effects=frozenset({Effect.READ}),
                ),
                plan,
                journal_store=store,
            )
        )
        == ExitCode.SAFETY_REFUSAL
    )
    assert not jdir.exists() and not (root / "sub").exists()

    # Mode.PREVIEW produces ZERO filesystem writes (neither journal dir nor subdirs)
    events: list[str] = []
    real_open = os.open

    def _spy_open(*a: Any, **kw: Any) -> int:
        events.append("open")
        return real_open(*a, **kw)

    with monkeypatch.context() as m:
        m.setattr(os, "open", _spy_open)
        m.setattr(
            os,
            "mkdir",
            lambda *a, **kw: events.append("mkdir"),  # type: ignore[arg-type]
        )
        m.setattr(
            os,
            "rename",
            lambda *a, **kw: events.append("rename"),  # type: ignore[arg-type]
        )
        r_prev = execute_transaction_plan(
            _ctx("files.organize", root, root, mode=Mode.PREVIEW),
            plan,
            journal_store=store,
        )
    assert resolve_exit(r_prev) == ExitCode.SUCCESS
    assert r_prev.preview is True
    assert events == []
    assert not jdir.exists()
    assert not (root / "sub").exists()
    assert src.exists() and _sha(src) == before_sha

    # Safe filename validation checks
    for bad in ("", " ", "../evil", "a/b", "CON", ".git", "bad.", "bad ", "x*y"):
        with pytest.raises(TransactionFailure):
            validate_safe_filename_segment(bad)


def test_journal_durability_failures_corruption_and_concurrency(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify journal failure handling, corruption isolation, and concurrency."""
    jdir = tmp_path / "jdir"
    store = TransactionJournalStore(jdir)
    root = tmp_path / "proj"
    root.mkdir()
    f1 = root / "f1.txt"
    f2 = root / "f2.txt"
    f1.write_bytes(b"FILE-ONE")
    f2.write_bytes(b"FILE-TWO")

    # 1. Initial journal persistence failure before mutation -> ZERO target changes!
    plan1 = TransactionPlan(
        transaction_id="tx_prefail_01",
        command_id="files.rename",
        operation_kind="rename",
        root_path=root,
        dest_root=None,
        recursive=False,
        created_dirs=(),
        operations=(_op(1, "rename", f1, root / "f1_new.txt", root),),
    )

    def _fail_save(rec: dict[str, object]) -> None:
        from ustaad.core.transactions import TransactionFailure

        raise TransactionFailure(
            ExitCode.INPUT_ERROR, "disk-full", "simulated disk err"
        )

    with monkeypatch.context() as m:
        m.setattr(store, "save_record", _fail_save)
        r_pre = execute_transaction_plan(
            _ctx("files.rename", root, root, recursive=False),
            plan1,
            journal_store=store,
        )
    assert resolve_exit(r_pre) == ExitCode.INPUT_ERROR
    assert f1.exists() and not (root / "f1_new.txt").exists()

    # 2. Outcome persistence failure AFTER mutation preserves interrupted state!
    orig_save = store.save_record
    save_calls = 0

    def _fail_third_save(rec: dict[str, object]) -> None:
        nonlocal save_calls
        save_calls += 1
        # Save 1: planned, 2: dirs, 3: op1 executing, 4: op1 completed -> fail!
        if save_calls == 4:
            from ustaad.core.transactions import TransactionFailure

            raise TransactionFailure(
                ExitCode.INPUT_ERROR, "journal-io", "post-mutation write failed"
            )
        orig_save(rec)

    with monkeypatch.context() as m:
        m.setattr(store, "save_record", _fail_third_save)
        r_post = execute_transaction_plan(
            _ctx("files.rename", root, root, recursive=False),
            plan1,
            journal_store=store,
        )
    assert resolve_exit(r_post) != ExitCode.SUCCESS
    assert dict(r_post.data)["journal_persisted"] is False
    assert (root / "f1_new.txt").exists()
    # Undo refuses interrupted/executing journal conservatively rather than guessing!
    r_u_int = run_undo_command(
        _ctx("files.undo", root, root, recursive=False),
        tx_id="tx_prefail_01",
        journal_store=store,
    )
    assert resolve_exit(r_u_int) == ExitCode.SAFETY_REFUSAL

    # 3. Corrupted journals left untouched and reported via --list warnings
    corrupt_json = jdir / "tx_bad.json"
    corrupt_json.write_text("{corrupt", encoding="utf-8")
    corrupt_dup = jdir / "tx_dup.json"
    corrupt_dup.write_text('{"a":1,"a":2}', encoding="utf-8")
    corrupt_schema = jdir / "tx_ver.json"
    corrupt_schema.write_text(
        json.dumps({"schema": TRANSACTION_SCHEMA, "version": 999}), encoding="utf-8"
    )
    r_list = run_undo_command(
        _ctx("files.undo", root, mode=Mode.INSPECT, effects=frozenset({Effect.READ})),
        list_transactions=True,
        journal_store=store,
    )
    assert resolve_exit(r_list) == ExitCode.SUCCESS
    dl = dict(r_list.data)
    assert dl["corrupted_count"] == 3
    assert dl["transactions_count"] == 1
    assert corrupt_json.exists() and corrupt_dup.exists() and corrupt_schema.exists()

    # 4. Concurrent transaction lock refusal
    lock = store.acquire_lock(run_id="other-run", command_id="files.organize")
    try:
        plan2 = TransactionPlan(
            transaction_id="tx_conc_01",
            command_id="files.rename",
            operation_kind="rename",
            root_path=root,
            dest_root=None,
            recursive=False,
            created_dirs=(),
            operations=(_op(1, "rename", f2, root / "f2_new.txt", root),),
        )
        r_conc = execute_transaction_plan(
            _ctx("files.rename", root, root, recursive=False),
            plan2,
            journal_store=store,
        )
        assert resolve_exit(r_conc) == ExitCode.SAFETY_REFUSAL
        assert r_conc.errors[0].kind == "concurrent-transaction"
        assert f2.exists()
    finally:
        lock.release()


def test_cycles_partial_execution_external_mod_and_safe_undo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify cycle scheduling, TOCTOU collision/change, undo auth, and dir cleanup."""
    jdir = tmp_path / "j_undo"
    store = TransactionJournalStore(jdir)
    root = tmp_path / "cycle_ws"
    root.mkdir()
    a = root / "a.txt"
    b = root / "b.txt"
    a.write_bytes(b"PAYLOAD-A")
    b.write_bytes(b"PAYLOAD-B")
    sha_a, sha_b = _sha(a), _sha(b)

    # Two-element cycle a <-> b
    op_ab = PlannedOperation(
        op_id="op_0001",
        op_type="rename",
        src=a,
        dst=b,
        src_rel="a.txt",
        dst_rel="b.txt",
        expected_src_id=identity(a.lstat()),
        src_size=a.lstat().st_size,
        src_mtime_ns=a.lstat().st_mtime_ns,
    )
    op_ba = PlannedOperation(
        op_id="op_0002",
        op_type="rename",
        src=b,
        dst=a,
        src_rel="b.txt",
        dst_rel="a.txt",
        expected_src_id=identity(b.lstat()),
        src_size=b.lstat().st_size,
        src_mtime_ns=b.lstat().st_mtime_ns,
    )
    cycle_plan = TransactionPlan(
        transaction_id="tx_cycle_01",
        command_id="files.rename",
        operation_kind="rename",
        root_path=root,
        dest_root=None,
        recursive=False,
        created_dirs=(),
        operations=(op_ab, op_ba),
    )
    r_cyc = execute_transaction_plan(
        _ctx("files.rename", root, root, recursive=False),
        cycle_plan,
        journal_store=store,
    )
    assert resolve_exit(r_cyc) == ExitCode.SUCCESS
    assert _sha(a) == sha_b and _sha(b) == sha_a

    # Journal paths MUST NOT authorize undo without matching ctx.grants!
    r_no_auth = run_undo_command(
        _ctx("files.undo", root, tmp_path / "wrong_dir", recursive=False),
        tx_id="tx_cycle_01",
        journal_store=store,
    )
    assert resolve_exit(r_no_auth) == ExitCode.SAFETY_REFUSAL

    # Authorized preview & execute restores cycle cleanly
    r_u_prev = run_undo_command(
        _ctx("files.undo", root, root, mode=Mode.PREVIEW, recursive=False),
        tx_id="tx_cycle_01",
        journal_store=store,
    )
    assert resolve_exit(r_u_prev) == ExitCode.SUCCESS and r_u_prev.preview is True
    assert _sha(a) == sha_b  # unchanged in preview

    r_u_exec = run_undo_command(
        _ctx("files.undo", root, root, mode=Mode.EXECUTE, recursive=False),
        tx_id="tx_cycle_01",
        journal_store=store,
    )
    assert resolve_exit(r_u_exec) == ExitCode.SUCCESS
    assert _sha(a) == sha_a and _sha(b) == sha_b

    # Already undone -> refuse second undo
    r_u_again = run_undo_command(
        _ctx("files.undo", root, root, mode=Mode.EXECUTE, recursive=False),
        tx_id="tx_cycle_01",
        journal_store=store,
    )
    assert resolve_exit(r_u_again) != ExitCode.SUCCESS

    # Created-dir reversal: remove empty owned dirs, retain user-modified dirs!
    dir_ok = root / "owned_empty"
    dir_keep = root / "owned_nonempty"
    f_ok = root / "move_ok.txt"
    f_keep = root / "move_keep.txt"
    f_ok.write_bytes(b"OK")
    f_keep.write_bytes(b"KEEP")
    plan_dirs = TransactionPlan(
        transaction_id="tx_dirs_01",
        command_id="files.organize",
        operation_kind="organize",
        root_path=root,
        dest_root=None,
        recursive=True,
        created_dirs=(dir_ok, dir_keep),
        operations=(
            PlannedOperation(
                op_id="op_0001",
                op_type="move",
                src=f_ok,
                dst=dir_ok / "move_ok.txt",
                src_rel="move_ok.txt",
                dst_rel="owned_empty/move_ok.txt",
                expected_src_id=identity(f_ok.lstat()),
                src_size=2,
                src_mtime_ns=f_ok.lstat().st_mtime_ns,
            ),
            PlannedOperation(
                op_id="op_0002",
                op_type="move",
                src=f_keep,
                dst=dir_keep / "move_keep.txt",
                src_rel="move_keep.txt",
                dst_rel="owned_nonempty/move_keep.txt",
                expected_src_id=identity(f_keep.lstat()),
                src_size=4,
                src_mtime_ns=f_keep.lstat().st_mtime_ns,
            ),
        ),
    )
    assert (
        resolve_exit(
            execute_transaction_plan(
                _ctx("files.organize", root, root), plan_dirs, journal_store=store
            )
        )
        == ExitCode.SUCCESS
    )
    # Place unrelated file inside dir_keep before undo -> must be preserved!
    (dir_keep / "user_extra.txt").write_bytes(b"do-not-delete")
    # External modification check: modify move_ok.txt -> undo refuses!
    (dir_ok / "move_ok.txt").write_bytes(b"MODIFIED-EXTERNALLY")
    r_u_mod = run_undo_command(
        _ctx("files.undo", root, root), tx_id="tx_dirs_01", journal_store=store
    )
    assert resolve_exit(r_u_mod) == ExitCode.SAFETY_REFUSAL

    # Clean undo test on a fresh owned-dir transaction
    d_rm = root / "rm_me"
    d_ret = root / "retain_me"
    x1 = root / "x1.txt"
    x2 = root / "x2.txt"
    x1.write_bytes(b"X1")
    x2.write_bytes(b"X2")
    plan_dirs2 = TransactionPlan(
        transaction_id="tx_dirs_02",
        command_id="files.organize",
        operation_kind="organize",
        root_path=root,
        dest_root=None,
        recursive=True,
        created_dirs=(d_rm, d_ret),
        operations=(
            PlannedOperation(
                op_id="op_0001",
                op_type="move",
                src=x1,
                dst=d_rm / "x1.txt",
                src_rel="x1.txt",
                dst_rel="rm_me/x1.txt",
                expected_src_id=identity(x1.lstat()),
                src_size=2,
                src_mtime_ns=x1.lstat().st_mtime_ns,
            ),
            PlannedOperation(
                op_id="op_0002",
                op_type="move",
                src=x2,
                dst=d_ret / "x2.txt",
                src_rel="x2.txt",
                dst_rel="retain_me/x2.txt",
                expected_src_id=identity(x2.lstat()),
                src_size=2,
                src_mtime_ns=x2.lstat().st_mtime_ns,
            ),
        ),
    )
    assert (
        resolve_exit(
            execute_transaction_plan(
                _ctx("files.organize", root, root), plan_dirs2, journal_store=store
            )
        )
        == ExitCode.SUCCESS
    )
    (d_ret / "user_note.txt").write_bytes(b"keep")
    # Verify original transaction JSON still exists with schema & undo_history!
    r_u_ok = run_undo_command(
        _ctx("files.undo", root, root), tx_id="tx_dirs_02", journal_store=store
    )
    assert resolve_exit(r_u_ok) == ExitCode.SUCCESS
    assert not d_rm.exists() and d_ret.exists()
    assert (d_ret / "user_note.txt").read_bytes() == b"keep"
    assert x1.read_bytes() == b"X1" and x2.read_bytes() == b"X2"
    rec_after = store.load_validated("tx_dirs_02")
    assert rec_after["schema"] == TRANSACTION_SCHEMA
    assert rec_after["version"] == TRANSACTION_VERSION
    assert len(cast(list[Any], rec_after["undo_history"])) == 1

    # Conflicting destination file created before undo -> SAFETY_REFUSAL
    c_src = root / "c_orig.txt"
    c_dst = root / "c_moved.txt"
    c_src.write_bytes(b"ORIG")
    plan_conf = TransactionPlan(
        transaction_id="tx_conf_01",
        command_id="files.rename",
        operation_kind="rename",
        root_path=root,
        dest_root=None,
        recursive=False,
        created_dirs=(),
        operations=(_op(1, "rename", c_src, c_dst, root),),
    )
    assert (
        resolve_exit(
            execute_transaction_plan(
                _ctx("files.rename", root, root, recursive=False),
                plan_conf,
                journal_store=store,
            )
        )
        == ExitCode.SUCCESS
    )
    c_src.write_bytes(b"UNRELATED-OCCUPANT")
    r_conf_undo = run_undo_command(
        _ctx("files.undo", root, root, recursive=False),
        tx_id="tx_conf_01",
        journal_store=store,
    )
    assert resolve_exit(r_conf_undo) == ExitCode.SAFETY_REFUSAL
    assert c_src.read_bytes() == b"UNRELATED-OCCUPANT"

    # Cancellation during transaction -> USER_INTERRUPTED
    i_src = root / "i_src.txt"
    i_src.write_bytes(b"INT")
    i_ctx = _ctx("files.rename", root, root, recursive=False)
    i_ctx.budget.cancel.set()
    r_int = execute_transaction_plan(
        i_ctx,
        TransactionPlan(
            transaction_id="tx_int_01",
            command_id="files.rename",
            operation_kind="rename",
            root_path=root,
            dest_root=None,
            recursive=False,
            created_dirs=(),
            operations=(_op(1, "rename", i_src, root / "i_dst.txt", root),),
        ),
        journal_store=store,
    )
    assert resolve_exit(r_int) == ExitCode.USER_INTERRUPTED
    assert i_src.exists()

    # Cross-device (EXDEV) move fails closed without copy-delete fallback!
    if os.name == "nt":
        real_rename = os.rename

        def _fake_exdev(s: Any, d: Any) -> None:
            err = OSError("cross device")
            err.errno = 18
            raise err

        with monkeypatch.context() as m:
            m.setattr(os, "rename", _fake_exdev)
            r_exdev = execute_transaction_plan(
                _ctx("files.rename", root, root, recursive=False),
                TransactionPlan(
                    transaction_id="tx_exdev_01",
                    command_id="files.rename",
                    operation_kind="rename",
                    root_path=root,
                    dest_root=None,
                    recursive=False,
                    created_dirs=(),
                    operations=(_op(1, "rename", i_src, root / "i_exdev.txt", root),),
                ),
                journal_store=store,
            )
        assert resolve_exit(r_exdev) == ExitCode.SAFETY_REFUSAL
        assert i_src.read_bytes() == b"INT"
        _ = real_rename

    # Junction destination directory refused cleanly on Windows
    if os.name == "nt":
        j_real = tmp_path / "j_target"
        j_real.mkdir()
        junc = root / "j_dir"
        assert (
            subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(junc), str(j_real)],
                capture_output=True,
            ).returncode
            == 0
        )
        r_junc = execute_transaction_plan(
            _ctx("files.organize", root, root),
            TransactionPlan(
                transaction_id="tx_junc_01",
                command_id="files.organize",
                operation_kind="organize",
                root_path=root,
                dest_root=None,
                recursive=True,
                created_dirs=(junc,),
                operations=(
                    PlannedOperation(
                        op_id="op_0001",
                        op_type="move",
                        src=i_src,
                        dst=junc / "i_src.txt",
                        src_rel="i_src.txt",
                        dst_rel="j_dir/i_src.txt",
                        expected_src_id=identity(i_src.lstat()),
                        src_size=3,
                        src_mtime_ns=i_src.lstat().st_mtime_ns,
                    ),
                ),
            ),
            journal_store=store,
        )
        assert resolve_exit(r_junc) == ExitCode.SAFETY_REFUSAL
        assert i_src.exists()


def test_partial_execution_undo_hardlink_protected_and_race_collision(
    tmp_path: Path,
) -> None:
    """Verify partial execution + undo, hardlink/protected refusal, and race guard."""
    store = TransactionJournalStore(tmp_path / "j_partial")
    root = tmp_path / "ws_part"
    root.mkdir()

    # 1. Partial execution: op1 succeeds, op2 hits concurrent existing destination.
    s1 = root / "p1.txt"
    s2 = root / "p2.txt"
    d2 = root / "p2_taken.txt"
    s1.write_bytes(b"ONE")
    s2.write_bytes(b"TWO")
    # Build op2 before d2 exists (simulating concurrent race creation after plan)
    op1 = _op(1, "rename", s1, root / "p1_done.txt", root)
    op2 = _op(2, "rename", s2, d2, root)
    d2.write_bytes(b"RACE-WINNER")

    r_part = execute_transaction_plan(
        _ctx("files.rename", root, root, recursive=False),
        TransactionPlan(
            transaction_id="tx_partial_01",
            command_id="files.rename",
            operation_kind="rename",
            root_path=root,
            dest_root=None,
            recursive=False,
            created_dirs=(),
            operations=(op1, op2),
        ),
        journal_store=store,
    )
    assert resolve_exit(r_part) == ExitCode.PARTIAL_FAILURE
    dp = dict(r_part.data)
    assert dp["status"] == "partial"
    assert dp["completed_count"] == 1 and dp["failed_count"] == 1
    assert (root / "p1_done.txt").exists()
    assert d2.read_bytes() == b"RACE-WINNER" and s2.read_bytes() == b"TWO"

    # Undo of partial tx reverses only completed op1 and skips failed op2.
    r_undo_p = run_undo_command(
        _ctx("files.undo", root, root, recursive=False),
        tx_id="tx_partial_01",
        journal_store=store,
    )
    assert resolve_exit(r_undo_p) == ExitCode.SUCCESS
    du = dict(r_undo_p.data)
    assert du["reversed_count"] == 1 and du["skipped_count"] == 1
    assert s1.read_bytes() == b"ONE" and d2.read_bytes() == b"RACE-WINNER"

    # 2. Hardlinked source file refused during execution
    hl_a = root / "hl_a.txt"
    hl_b = root / "hl_b.txt"
    hl_a.write_bytes(b"HL")
    op_hl = _op(1, "rename", hl_a, root / "hl_moved.txt", root)
    os.link(hl_a, hl_b)
    r_hl = execute_transaction_plan(
        _ctx("files.rename", root, root, recursive=False),
        TransactionPlan(
            transaction_id="tx_hl_01",
            command_id="files.rename",
            operation_kind="rename",
            root_path=root,
            dest_root=None,
            recursive=False,
            created_dirs=(),
            operations=(op_hl,),
        ),
        journal_store=store,
    )
    assert resolve_exit(r_hl) == ExitCode.SAFETY_REFUSAL
    assert hl_a.exists() and not (root / "hl_moved.txt").exists()

    # 3. Protected path & resource budget refusal
    r_prot = execute_transaction_plan(
        _ctx("files.organize", root, root, protected=(root / "priv",)),
        TransactionPlan(
            transaction_id="tx_prot_01",
            command_id="files.organize",
            operation_kind="organize",
            root_path=root / "priv",
            dest_root=None,
            recursive=False,
            created_dirs=(),
            operations=(),
        ),
        journal_store=store,
    )
    assert resolve_exit(r_prot) == ExitCode.SAFETY_REFUSAL

    # Budget Limit(files=1) stops on op2 cleanly -> PARTIAL_FAILURE
    b1 = root / "b1.txt"
    b2 = root / "b2.txt"
    b1.write_bytes(b"B1")
    b2.write_bytes(b"B2")
    r_bud = execute_transaction_plan(
        _ctx("files.rename", root, root, recursive=False, limits=Limits(files=1)),
        TransactionPlan(
            transaction_id="tx_bud_01",
            command_id="files.rename",
            operation_kind="rename",
            root_path=root,
            dest_root=None,
            recursive=False,
            created_dirs=(),
            operations=(
                _op(1, "rename", b1, root / "b1_m.txt", root),
                _op(2, "rename", b2, root / "b2_m.txt", root),
            ),
        ),
        journal_store=store,
    )
    assert resolve_exit(r_bud) == ExitCode.PARTIAL_FAILURE
    assert (root / "b1_m.txt").exists() and b2.exists()
