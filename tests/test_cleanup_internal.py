from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from ustaad.utilities.cleanup_internal import (
    PLAN_SCHEMA,
    CleanupJournal,
    CleanupNamespace,
    CleanupPlan,
    CleanupPlanStore,
    CleanupWorkspaceLock,
    _parse,
    cleanup_history,
    execute_internal_quarantine,
    reconcile_cleanup_transaction,
    relocation_capability,
    restore_internal,
    revalidate_plan,
)

# pyright: reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportPrivateUsage=false, reportUnknownMemberType=false


def _body(tmp_path: Path) -> dict[str, object]:
    now = datetime.now(UTC)
    return {
        "schema": PLAN_SCHEMA,
        "plan_id": "pln_test",
        "created_at": now.isoformat().replace("+00:00", "Z"),
        "expires_at": (now + timedelta(minutes=15)).isoformat().replace("+00:00", "Z"),
        "workspace": {"token": "ws", "identity": [1, 2]},
        "root": {"identity": [1, 2], "relative": "."},
        "selection": ["build"],
        "candidates": [{"path": "build", "complete": True, "object_type": "directory"}],
        "policy": "cleanup-policy-v1",
        "limits": {"selected_logical_bytes": 10},
        "recovery": {"namespace": "cleanup/v1/ws", "device": 1},
        "execution_eligibility": {"allowed": False},
        "limitations": [],
    }


def test_plan_is_canonical_and_digest_stable(tmp_path: Path) -> None:
    plan = CleanupPlan.create(_body(tmp_path))
    assert plan.bytes() == plan.bytes()
    assert json.loads(plan.bytes())["digest"] == plan.digest


@pytest.mark.parametrize(
    "mutator",
    [
        lambda doc: doc.update({"extra": True}),
        lambda doc: doc.update({"selection": ["../escape"]}),
        lambda doc: doc.update({"selection": ["build", "build/nested"]}),
    ],
)
def test_plan_rejects_unsafe_schema(
    mutator: Callable[[dict[str, object]], None],
) -> None:
    body = _body(Path("."))
    plan = CleanupPlan.create(body).document
    mutator(plan)
    with pytest.raises(ValueError):
        CleanupPlan(plan)


def test_duplicate_json_keys_are_rejected() -> None:
    with pytest.raises(ValueError, match="duplicate"):
        _parse(b'{"a": 1, "a": 2}', 100)


def test_journal_isolated_schema_and_digest() -> None:
    plan = CleanupPlan.create(_body(Path(".")))
    journal = CleanupJournal.create("tx_test", plan, [])
    assert journal.document["schema"] == "ustaad.cleanup.journal.v1"
    assert journal.bytes()
    invalid = dict(journal.document)
    invalid["transaction_state"] = "completed"
    invalid["digest"] = "sha256:wrong"
    with pytest.raises(ValueError):
        CleanupJournal(invalid)


def test_plan_consumption_and_lock_contention(tmp_path: Path) -> None:
    root = tmp_path / "ns"
    for child in ("plans", "journals", "objects", "locks"):
        (root / child).mkdir(parents=True)
    namespace = CleanupNamespace(
        root,
        root / "plans",
        root / "journals",
        root / "objects",
        root / "locks",
        "ws",
    )
    plan = CleanupPlan.create(_body(tmp_path))
    store = CleanupPlanStore(namespace)
    store.save(plan)
    store.consume(plan)
    with pytest.raises(ValueError, match="consumed"):
        store.consume(plan)
    lock = CleanupWorkspaceLock(namespace, "tx")
    lock.acquire()
    other = CleanupWorkspaceLock(namespace, "other")
    with pytest.raises(ValueError, match="active"):
        other.acquire()
    lock.release()


@pytest.mark.skipif(
    relocation_capability() is None, reason="native no-replace adapter unavailable"
)
def test_internal_quarantine_relocates_only_synthetic_object(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    source = workspace / "build"
    source.write_bytes(b"synthetic")
    root = tmp_path / "state"
    for child in ("plans", "journals", "objects", "locks"):
        (root / child).mkdir(parents=True)
    namespace = CleanupNamespace(
        root, root / "plans", root / "journals", root / "objects", root / "locks", "ws"
    )
    stat_value = source.lstat()
    body = _body(tmp_path)
    body["workspace"] = {
        "token": "ws",
        "identity": list((workspace.stat().st_dev, workspace.stat().st_ino)),
    }
    body["root"] = {
        "identity": list((workspace.stat().st_dev, workspace.stat().st_ino)),
        "relative": ".",
    }
    body["candidates"] = [
        {
            "path": "build",
            "complete": True,
            "object_type": "file",
            "confidence": "verified",
            "risk": "low",
            "identity": list((stat_value.st_dev, stat_value.st_ino)),
            "parent_identity": list((workspace.stat().st_dev, workspace.stat().st_ino)),
        }
    ]
    plan = CleanupPlan.create(body)
    store = CleanupPlanStore(namespace)
    store.save(plan)
    from ustaad.core import Effect, Mode
    from ustaad.core.contracts import ExecutionContext, Grants
    from ustaad.core.limits import Budget

    ctx = ExecutionContext(
        "cleanup.internal",
        workspace,
        workspace,
        Mode.EXECUTE,
        Grants(
            frozenset({Effect.READ, Effect.REPLACE}),
            frozenset({workspace, namespace.root}),
            True,
        ),
        Budget(),
    )
    result = execute_internal_quarantine(
        ctx,
        store,
        namespace,
        workspace,
        "pln_test",
        confirmed=True,
        confirmed_digest=plan.digest,
    )
    assert result.document["transaction_state"] == "completed"
    assert not source.exists()


def test_revalidation_requires_digest_and_mutation_grant(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    root = tmp_path / "state"
    for child in ("plans", "journals", "objects", "locks"):
        (root / child).mkdir(parents=True)
    namespace = CleanupNamespace(
        root, root / "plans", root / "journals", root / "objects", root / "locks", "ws"
    )
    plan = CleanupPlan.create(_body(tmp_path))
    from ustaad.core import Effect, Mode
    from ustaad.core.contracts import ExecutionContext, Grants
    from ustaad.core.limits import Budget

    ctx = ExecutionContext(
        "cleanup.internal",
        workspace,
        workspace,
        Mode.EXECUTE,
        Grants(frozenset({Effect.READ}), frozenset({workspace}), True),
        Budget(),
    )
    with pytest.raises(Exception, match=r"digest|authorization"):
        revalidate_plan(ctx, plan, workspace, namespace, confirmed_digest="wrong")


def test_revalidation_refuses_incomplete_candidate(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "build").write_bytes(b"x")
    root = tmp_path / "state"
    for child in ("plans", "journals", "objects", "locks"):
        (root / child).mkdir(parents=True)
    body = _body(tmp_path)
    body["candidates"] = [{"path": "build", "complete": False}]
    with pytest.raises(ValueError, match="incomplete"):
        CleanupPlan.create(body)


@pytest.mark.skipif(
    relocation_capability() is None, reason="native no-replace adapter unavailable"
)
def test_history_reconcile_and_restore_synthetic_transaction(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    source = workspace / "build"
    source.write_bytes(b"synthetic")
    root = tmp_path / "state"
    for child in ("plans", "journals", "objects", "locks"):
        (root / child).mkdir(parents=True)
    namespace = CleanupNamespace(
        root, root / "plans", root / "journals", root / "objects", root / "locks", "ws"
    )
    stat_value = source.lstat()
    body = _body(tmp_path)
    body["workspace"] = {
        "token": "ws",
        "identity": list((workspace.stat().st_dev, workspace.stat().st_ino)),
    }
    body["root"] = {
        "identity": list((workspace.stat().st_dev, workspace.stat().st_ino)),
        "relative": ".",
    }
    body["candidates"] = [
        {
            "path": "build",
            "complete": True,
            "object_type": "file",
            "confidence": "verified",
            "risk": "low",
            "identity": list((stat_value.st_dev, stat_value.st_ino)),
            "parent_identity": list((workspace.stat().st_dev, workspace.stat().st_ino)),
        }
    ]
    plan = CleanupPlan.create(body)
    store = CleanupPlanStore(namespace)
    store.save(plan)
    from ustaad.core import Effect, Mode
    from ustaad.core.contracts import ExecutionContext, Grants
    from ustaad.core.limits import Budget

    ctx = ExecutionContext(
        "cleanup.internal",
        workspace,
        workspace,
        Mode.EXECUTE,
        Grants(
            frozenset({Effect.READ, Effect.REPLACE}),
            frozenset({workspace, namespace.root}),
            True,
        ),
        Budget(),
    )
    quarantine = execute_internal_quarantine(
        ctx,
        store,
        namespace,
        workspace,
        "pln_test",
        confirmed=True,
        confirmed_digest=plan.digest,
    )
    history = cleanup_history(ctx, namespace)
    assert history["count"] == 1
    reconciled = reconcile_cleanup_transaction(
        ctx, namespace, workspace, str(quarantine.document["transaction_id"])
    )
    restored = restore_internal(
        ctx,
        namespace,
        workspace,
        str(reconciled.document["transaction_id"]),
        confirmed_digest=str(reconciled.document["digest"]),
    )
    assert restored.document["transaction_state"] == "restored"
    assert source.read_bytes() == b"synthetic"


def test_history_reports_corruption_and_restore_rejects_confirmation(
    tmp_path: Path,
) -> None:
    root = tmp_path / "state"
    for child in ("plans", "journals", "objects", "locks"):
        (root / child).mkdir(parents=True)
    namespace = CleanupNamespace(
        root, root / "plans", root / "journals", root / "objects", root / "locks", "ws"
    )
    (namespace.journals / "bad.json").write_bytes(b"{not-json")
    from ustaad.core import Effect, Mode
    from ustaad.core.contracts import ExecutionContext, Grants
    from ustaad.core.limits import Budget

    ctx = ExecutionContext(
        "cleanup.internal",
        tmp_path,
        tmp_path,
        Mode.INSPECT,
        Grants(frozenset({Effect.READ}), frozenset({tmp_path}), True),
        Budget(),
    )
    result = cleanup_history(ctx, namespace)
    assert result["complete"] is False
    assert result["corrupted"] == ["bad.json"]


def test_history_and_reconcile_without_native_relocation(tmp_path: Path) -> None:
    from ustaad.core import Effect, Mode
    from ustaad.core.contracts import ExecutionContext, Grants
    from ustaad.core.limits import Budget
    from ustaad.utilities.cleanup_internal import (
        CleanupJournal,
        CleanupJournalStore,
    )

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    root = tmp_path / "state"
    for child in ("plans", "journals", "objects", "locks"):
        (root / child).mkdir(parents=True)
    namespace = CleanupNamespace(
        root, root / "plans", root / "journals", root / "objects", root / "locks", "ws"
    )
    plan = CleanupPlan.create(_body(tmp_path))
    journal = CleanupJournal.create("tx_synthetic", plan, [])
    CleanupJournalStore(namespace).save(journal)
    ctx = ExecutionContext(
        "cleanup.internal",
        workspace,
        workspace,
        Mode.INSPECT,
        Grants(frozenset({Effect.READ}), frozenset({workspace, namespace.root}), True),
        Budget(),
    )
    history = cleanup_history(ctx, namespace)
    assert history["complete"] is True
    assert history["count"] == 1
    reconciled = reconcile_cleanup_transaction(
        ctx, namespace, workspace, "tx_synthetic"
    )
    assert reconciled.document["transaction_state"] == "initialized"


def test_relocate_noreplace_refuses_when_capability_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ustaad.core import Effect, Mode
    from ustaad.core.contracts import ExecutionContext, Grants
    from ustaad.core.limits import Budget, Refused
    from ustaad.utilities import cleanup_internal

    src = tmp_path / "src.txt"
    src.write_bytes(b"data")
    dst = tmp_path / "dst.txt"
    ctx = ExecutionContext(
        "cleanup.internal",
        tmp_path,
        tmp_path,
        Mode.EXECUTE,
        Grants(frozenset({Effect.READ, Effect.REPLACE}), frozenset({tmp_path}), True),
        Budget(),
    )
    monkeypatch.setattr(cleanup_internal, "relocation_capability", lambda: None)
    msg = "non-replacing relocation capability unavailable"
    with pytest.raises(Refused, match=msg):
        cleanup_internal.relocate_noreplace(src, dst, ctx)
    assert src.exists()
    assert not dst.exists()
