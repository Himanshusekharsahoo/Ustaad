"""Internal reversible Cleanup foundations.

This module is intentionally not registered with the public CLI.  It provides
strict plan/journal contracts and capability-gated primitives for later stages.
"""

# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownMemberType=false, reportUnknownParameterType=false, reportIndexIssue=false, reportGeneralTypeIssues=false, reportArgumentType=false, reportCallIssue=false

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import stat
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

from ustaad.config import locations
from ustaad.core import Effect
from ustaad.core.contracts import ExecutionContext
from ustaad.core.limits import Refused
from ustaad.core.path_identity import identity, linked, local
from ustaad.core.paths import is_protected_path

PLAN_SCHEMA = "ustaad.cleanup.plan.v1"
JOURNAL_SCHEMA = "ustaad.cleanup.journal.v1"
PLAN_MAX_BYTES = 4 * 1024 * 1024
JOURNAL_MAX_BYTES = 16 * 1024 * 1024
MAX_SELECTED_CANDIDATES = 100
MAX_SELECTED_BYTES = 5 * 1024**3
MAX_RECOVERY_BYTES = 10 * 1024**3
MAX_OPERATIONS = 100
PLAN_TTL = timedelta(minutes=15)
_ALLOWED_PLAN = frozenset(
    {
        "schema",
        "plan_id",
        "created_at",
        "expires_at",
        "workspace",
        "root",
        "selection",
        "candidates",
        "policy",
        "limits",
        "recovery",
        "execution_eligibility",
        "limitations",
        "digest",
    }
)


def _canonical(value: object) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def _object_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    out: dict[str, object] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate JSON key")
        out[key] = value
    return out


def _parse(raw: bytes, limit: int) -> dict[str, object]:
    if len(raw) > limit:
        raise ValueError("document exceeds size limit")
    value = json.loads(
        raw.decode("utf-8"),
        object_pairs_hook=_object_pairs,
        parse_constant=lambda _: (_ for _ in ()).throw(ValueError("non-finite number")),
    )
    if not isinstance(value, dict):
        raise ValueError("document must be an object")
    return value


def _digest(document: dict[str, object]) -> str:
    body = {key: value for key, value in document.items() if key != "digest"}
    return "sha256:" + hashlib.sha256(_canonical(body)).hexdigest()


def _safe_relative(path: object) -> bool:
    return (
        isinstance(path, str)
        and bool(path)
        and not Path(path).is_absolute()
        and ".." not in Path(path).parts
        and "\\" not in path
    )


def _validate_common(
    doc: dict[str, object], schema: str, allowed: frozenset[str]
) -> None:
    if doc.get("schema") != schema:
        raise ValueError("unsupported schema")
    if set(doc) != set(allowed):
        raise ValueError("schema fields do not match")
    if not isinstance(doc.get("digest"), str) or doc["digest"] != _digest(doc):
        raise ValueError("invalid integrity digest")


def _parse_time(value: object) -> datetime:
    if not isinstance(value, str):
        raise ValueError("invalid timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("invalid timestamp") from exc
    if parsed.tzinfo is None:
        raise ValueError("timestamp must be timezone-aware")
    return parsed.astimezone(UTC)


@dataclass(frozen=True)
class CleanupPlan:
    document: dict[str, object]

    def __post_init__(self) -> None:
        doc = dict(self.document)
        _validate_common(doc, PLAN_SCHEMA, _ALLOWED_PLAN)
        if not isinstance(doc["plan_id"], str) or not doc["plan_id"]:
            raise ValueError("invalid plan id")
        created = _parse_time(doc["created_at"])
        expires = _parse_time(doc["expires_at"])
        if expires <= created or expires - created > PLAN_TTL:
            raise ValueError("invalid plan validity")
        selection = doc["selection"]
        if not isinstance(selection, list) or len(selection) > MAX_SELECTED_CANDIDATES:
            raise ValueError("invalid selection")
        if len(selection) != len(set(selection)) or not all(
            _safe_relative(x) for x in selection
        ):
            raise ValueError("invalid selection paths")
        if int(doc["limits"]["selected_logical_bytes"]) > MAX_SELECTED_BYTES:
            raise ValueError("selected-byte limit exceeded")
        candidates = doc["candidates"]
        if not isinstance(candidates, list):
            raise ValueError("invalid candidates")
        selected = set(selection)
        for candidate in candidates:
            if not isinstance(candidate, dict) or not _safe_relative(
                candidate.get("path")
            ):
                raise ValueError("invalid candidate")
            if candidate["path"] in selected and not candidate.get("complete", False):
                raise ValueError("incomplete selected candidate")
        for left in selected:
            if any(
                right != left and right.startswith(left + "/") for right in selected
            ):
                raise ValueError("overlapping selection")
        object.__setattr__(self, "document", doc)

    @property
    def digest(self) -> str:
        return str(self.document["digest"])

    @classmethod
    def create(cls, body: dict[str, object]) -> CleanupPlan:
        doc = dict(body)
        doc.setdefault("schema", PLAN_SCHEMA)
        doc.setdefault("plan_id", "pln_" + uuid.uuid4().hex)
        now = datetime.now(UTC)
        doc.setdefault("created_at", now.isoformat().replace("+00:00", "Z"))
        doc.setdefault(
            "expires_at", (now + PLAN_TTL).isoformat().replace("+00:00", "Z")
        )
        doc["digest"] = _digest(doc)
        return cls(doc)

    def bytes(self) -> bytes:
        raw = _canonical(self.document)
        if len(raw) > PLAN_MAX_BYTES:
            raise ValueError("plan exceeds size limit")
        return raw

    def assert_fresh(self, now: datetime | None = None) -> None:
        current = (now or datetime.now(UTC)).astimezone(UTC)
        created = _parse_time(self.document["created_at"])
        expires = _parse_time(self.document["expires_at"])
        if current < created or current >= expires:
            raise ValueError("plan is expired or future-dated")


def _safe_dir(path: Path) -> tuple[int, int]:
    local(path)
    if is_protected_path(path):
        raise Refused("protected recovery path")
    s = path.lstat()
    if linked(s) or not stat.S_ISDIR(s.st_mode):
        raise Refused("recovery path is not a directory")
    return identity(s)


@dataclass(frozen=True)
class CleanupNamespace:
    root: Path
    plans: Path
    journals: Path
    objects: Path
    locks: Path
    workspace_token: str

    @classmethod
    def resolve(cls, workspace: Path, *, create: bool = False) -> CleanupNamespace:
        local(workspace)
        state, _ = locations()
        base = state / "cleanup" / "v1"
        token = hashlib.sha256(str(workspace.resolve()).encode("utf-8")).hexdigest()[
            :32
        ]
        root = base / token
        paths = {
            name: root / name for name in ("plans", "journals", "objects", "locks")
        }
        if create:
            base.mkdir(parents=True, exist_ok=True)
            root.mkdir(exist_ok=False)
            for path in paths.values():
                path.mkdir()
        else:
            _safe_dir(base)
            _safe_dir(root)
            for path in paths.values():
                _safe_dir(path)
        return cls(
            root,
            paths["plans"],
            paths["journals"],
            paths["objects"],
            paths["locks"],
            token,
        )

    def same_device(self, source: Path) -> bool:
        return source.stat().st_dev == self.root.stat().st_dev

    def retained_logical_bytes(self) -> int:
        total = 0
        for path in self.objects.rglob("*"):
            item = path.lstat()
            if linked(item):
                raise Refused("linked recovery object")
            if stat.S_ISREG(item.st_mode):
                total += item.st_size
        return total

    def assert_quota(self, additional: int = 0) -> None:
        if self.retained_logical_bytes() + additional > MAX_RECOVERY_BYTES:
            raise Refused("retained recovery quota exceeded")


def revalidate_plan(
    ctx: ExecutionContext,
    plan: CleanupPlan,
    workspace: Path,
    namespace: CleanupNamespace,
    *,
    confirmed_digest: str,
) -> int:
    if confirmed_digest != plan.digest:
        raise Refused("confirmation does not bind to plan digest")
    plan.assert_fresh()
    if Effect.REPLACE not in ctx.grants.effects:
        raise Refused("relocation authorization missing")
    if not workspace.is_absolute() or not workspace.exists():
        raise Refused("workspace unavailable")
    if not namespace.same_device(workspace):
        raise Refused("recovery storage is on another filesystem")
    candidates = {
        item["path"]: item
        for item in plan.document["candidates"]
        if isinstance(item, dict) and isinstance(item.get("path"), str)
    }
    selected = plan.document["selection"]
    if len(selected) > MAX_SELECTED_CANDIDATES or len(selected) > MAX_OPERATIONS:
        raise Refused("operation limit exceeded")
    total = 0
    for relative in selected:
        candidate = candidates.get(relative)
        if (
            candidate is None
            or not candidate.get("complete", False)
            or candidate.get("confidence") != "verified"
            or candidate.get("risk") != "low"
        ):
            raise Refused("candidate is not initially eligible")
        source = workspace / relative
        if not source.exists() or linked(source.lstat()):
            raise Refused("candidate identity changed")
        source_stat = source.lstat()
        if list(identity(source_stat)) != candidate.get("identity"):
            raise Refused("candidate identity changed")
        if list(identity(source.parent.lstat())) != candidate.get("parent_identity"):
            raise Refused("candidate parent changed")
        if source.is_file():
            total += source_stat.st_size
    if total > MAX_SELECTED_BYTES:
        raise Refused("selected-byte limit exceeded")
    namespace.assert_quota(total)
    return total


class CleanupPlanStore:
    def __init__(self, namespace: CleanupNamespace) -> None:
        self.namespace = namespace

    def save(self, plan: CleanupPlan) -> Path:
        target = self.namespace.plans / (str(plan.document["plan_id"]) + ".json")
        if target.exists():
            raise FileExistsError("plan already exists")
        raw = plan.bytes()
        tmp = target.with_name("." + target.name + "." + uuid.uuid4().hex + ".tmp")
        with tmp.open("xb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, target)
        return target

    def load(self, plan_id: str) -> CleanupPlan:
        if Path(plan_id).name != plan_id or not plan_id:
            raise ValueError("invalid plan id")
        raw = (self.namespace.plans / (plan_id + ".json")).read_bytes()
        return CleanupPlan(_parse(raw, PLAN_MAX_BYTES))

    def consume(self, plan: CleanupPlan) -> None:
        plan.assert_fresh()
        marker = self.namespace.plans / (str(plan.document["plan_id"]) + ".consumed")
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
        try:
            fd = os.open(marker, flags)
        except FileExistsError as exc:
            raise ValueError("plan already consumed") from exc
        with os.fdopen(fd, "wb") as stream:
            stream.write(plan.digest.encode("ascii"))
            stream.flush()
            os.fsync(stream.fileno())

    def release_consumption(self, plan: CleanupPlan) -> None:
        marker = self.namespace.plans / (str(plan.document["plan_id"]) + ".consumed")
        marker.unlink(missing_ok=True)


class CleanupWorkspaceLock:
    def __init__(self, namespace: CleanupNamespace, token: str) -> None:
        self.path = namespace.locks / "active.lock"
        self.token = token
        self._fd: int | None = None

    def acquire(self) -> None:
        try:
            self._fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(self._fd, self.token.encode("ascii"))
            os.fsync(self._fd)
        except FileExistsError as exc:
            raise ValueError("workspace transaction already active") from exc

    def release(self) -> None:
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None
            self.path.unlink(missing_ok=True)


_JOURNAL_FIELDS = frozenset(
    {
        "schema",
        "transaction_id",
        "workspace",
        "plan_id",
        "plan_digest",
        "transaction_state",
        "operations",
        "accounting",
        "limits",
        "digest",
    }
)
_JOURNAL_STATES = frozenset(
    {
        "initialized",
        "intent_persisted",
        "in_progress",
        "partial",
        "completed",
        "failed",
        "recovery_required",
        "ambiguous",
        "restored",
        "restore_partial",
        "restore_failed",
    }
)


@dataclass(frozen=True)
class CleanupJournal:
    document: dict[str, object]

    def __post_init__(self) -> None:
        doc = dict(self.document)
        _validate_common(doc, JOURNAL_SCHEMA, _JOURNAL_FIELDS)
        if not isinstance(doc["transaction_id"], str) or not doc["transaction_id"]:
            raise ValueError("invalid transaction id")
        if doc["transaction_state"] not in _JOURNAL_STATES:
            raise ValueError("invalid transaction state")
        if not isinstance(doc["operations"], list) or len(doc["operations"]) > 100:
            raise ValueError("invalid operations")
        object.__setattr__(self, "document", doc)

    @classmethod
    def create(
        cls, transaction_id: str, plan: CleanupPlan, operations: list[dict[str, object]]
    ) -> CleanupJournal:
        doc: dict[str, object] = {
            "schema": JOURNAL_SCHEMA,
            "transaction_id": transaction_id,
            "workspace": plan.document["workspace"],
            "plan_id": plan.document["plan_id"],
            "plan_digest": plan.digest,
            "transaction_state": "initialized",
            "operations": operations,
            "accounting": {
                "estimated_logical_bytes": 0,
                "selected_logical_bytes": 0,
                "quarantined_logical_bytes": 0,
                "retained_recovery_bytes": 0,
                "restored_logical_bytes": 0,
                "reclaimed_storage_bytes": None,
            },
            "limits": plan.document["limits"],
        }
        doc["digest"] = _digest(doc)
        return cls(doc)

    def bytes(self) -> bytes:
        raw = _canonical(self.document)
        if len(raw) > JOURNAL_MAX_BYTES:
            raise ValueError("journal exceeds size limit")
        return raw


class CleanupJournalStore:
    def __init__(self, namespace: CleanupNamespace) -> None:
        self.namespace = namespace

    def save(self, journal: CleanupJournal) -> Path:
        target = self.namespace.journals / (
            str(journal.document["transaction_id"]) + ".json"
        )
        if target.exists():
            raise FileExistsError("journal already exists")
        tmp = target.with_name("." + target.name + "." + uuid.uuid4().hex + ".tmp")
        with tmp.open("xb") as stream:
            stream.write(journal.bytes())
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, target)
        return target

    def update(self, journal: CleanupJournal) -> Path:
        target = self.namespace.journals / (
            str(journal.document["transaction_id"]) + ".json"
        )
        tmp = target.with_name("." + target.name + "." + uuid.uuid4().hex + ".tmp")
        with tmp.open("xb") as stream:
            stream.write(journal.bytes())
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, target)
        return target

    def load(self, transaction_id: str) -> CleanupJournal:
        if Path(transaction_id).name != transaction_id or not transaction_id:
            raise ValueError("invalid transaction id")
        raw = (self.namespace.journals / (transaction_id + ".json")).read_bytes()
        return CleanupJournal(_parse(raw, JOURNAL_MAX_BYTES))


def relocation_capability() -> str | None:
    if os.name == "nt" and hasattr(ctypes, "windll"):
        return "windows-movefile-noreplace"
    if os.name == "posix" and hasattr(os, "renameat2"):
        return "renameat2-noreplace"
    return None


def relocate_noreplace(source: Path, destination: Path, ctx: ExecutionContext) -> None:
    capability = relocation_capability()
    if capability is None:
        raise Refused("non-replacing relocation capability unavailable")
    if (
        not source.is_absolute()
        or not destination.is_absolute()
        or source.stat().st_dev != destination.parent.stat().st_dev
    ):
        raise Refused("cross-filesystem relocation")
    if destination.exists():
        raise Refused("destination exists")
    if linked(source.lstat()) or source.stat().st_nlink != 1:
        raise Refused("linked source")
    ctx.budget.checkpoint()
    if capability == "windows-movefile-noreplace":
        flags = 0x00000008
        windll = getattr(ctypes, "windll", None)
        kernel32 = getattr(windll, "kernel32", None)
        move_file = getattr(kernel32, "MoveFileExW", None)
        if not callable(move_file):
            raise Refused("Windows relocation API unavailable")
        move_file_typed = move_file
        if not cast(Callable[[str, str, int], int], move_file_typed)(
            str(source), str(destination), flags
        ):
            raise OSError("non-replacing move failed")
    else:
        raise Refused("platform adapter not implemented")


def execute_internal_quarantine(
    ctx: ExecutionContext,
    plan_store: CleanupPlanStore,
    namespace: CleanupNamespace,
    workspace: Path,
    plan_id: str,
    *,
    confirmed: bool,
    confirmed_digest: str | None = None,
) -> CleanupJournal:
    """Execute one internal synthetic/validated plan; never registered publicly."""
    if not confirmed:
        raise Refused("explicit confirmation required")
    plan = plan_store.load(plan_id)
    total = revalidate_plan(
        ctx, plan, workspace, namespace, confirmed_digest=confirmed_digest or ""
    )
    selected = plan.document["selection"]
    candidates = {
        item["path"]: item
        for item in plan.document["candidates"]
        if isinstance(item, dict) and isinstance(item.get("path"), str)
    }
    operations: list[dict[str, object]] = []
    for relative in selected:
        candidate = candidates.get(relative)
        if candidate is None or not candidate.get("complete", False):
            raise Refused("candidate is incomplete")
        source = workspace / relative
        if not source.exists() or linked(source.lstat()):
            raise Refused("candidate identity changed")
        source_stat = source.lstat()
        expected = candidate.get("identity")
        if expected is not None and list(identity(source_stat)) != expected:
            raise Refused("candidate identity changed")
        parent_stat = source.parent.lstat()
        expected_parent = candidate.get("parent_identity")
        if (
            expected_parent is not None
            and list(identity(parent_stat)) != expected_parent
        ):
            raise Refused("candidate parent changed")
        total += source_stat.st_size if stat.S_ISREG(source_stat.st_mode) else 0
        if total > MAX_SELECTED_BYTES:
            raise Refused("selected-byte limit exceeded")
    lock = CleanupWorkspaceLock(namespace, "tx_" + uuid.uuid4().hex)
    lock.acquire()
    try:
        plan_store.consume(plan)
        tx_id = "tx_" + uuid.uuid4().hex
        (namespace.objects / tx_id).mkdir()
        for relative in selected:
            source = workspace / relative
            destination = namespace.objects / tx_id / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            operations.append(
                {
                    "op_id": "op_" + uuid.uuid4().hex,
                    "source_rel": relative,
                    "recovery_rel": destination.relative_to(namespace.root).as_posix(),
                    "object_type": "directory" if source.is_dir() else "file",
                    "logical_size_bytes": source.stat().st_size
                    if source.is_file()
                    else 0,
                    "state": "intent_persisted",
                    "source_identity": list(identity(source.lstat())),
                    "parent_identity": list(identity(source.parent.lstat())),
                }
            )
        journal = CleanupJournal.create(tx_id, plan, operations)
        journal_store = CleanupJournalStore(namespace)
        journal_store.save(journal)
        try:
            for operation in operations:
                source = workspace / str(operation["source_rel"])
                destination = namespace.root / str(operation["recovery_rel"])
                relocate_noreplace(source, destination, ctx)
                if not destination.exists() or linked(destination.lstat()):
                    raise Refused("relocation verification failed")
                operation["state"] = "relocated_verified"
            final = dict(journal.document)
            final["operations"] = operations
            final["transaction_state"] = "completed"
            final["accounting"] = {
                "estimated_logical_bytes": total,
                "selected_logical_bytes": total,
                "quarantined_logical_bytes": total,
                "retained_recovery_bytes": total,
                "restored_logical_bytes": 0,
                "reclaimed_storage_bytes": None,
            }
            final["digest"] = _digest(final)
            result = CleanupJournal(final)
            journal_store.update(result)
            return result
        except Exception:
            failed = dict(journal.document)
            failed["operations"] = operations
            failed["transaction_state"] = "recovery_required"
            failed["digest"] = _digest(failed)
            journal_store.update(CleanupJournal(failed))
            raise
    finally:
        lock.release()


def _journal_view(journal: CleanupJournal) -> dict[str, object]:
    doc = journal.document
    accounting = doc.get("accounting", {})
    operations = doc.get("operations", [])
    return {
        "transaction_id": doc["transaction_id"],
        "plan_id": doc["plan_id"],
        "transaction_state": doc["transaction_state"],
        "operation_count": len(operations) if isinstance(operations, list) else 0,
        "verified_quarantined_objects": sum(
            1
            for item in operations
            if isinstance(item, dict) and item.get("state") == "relocated_verified"
        ),
        "restored_objects": sum(
            1
            for item in operations
            if isinstance(item, dict) and item.get("state") == "restored"
        ),
        "recovery_eligible": doc["transaction_state"] in {"completed", "partial"},
        "retained_recovery_bytes": (
            accounting.get("retained_recovery_bytes", 0)
            if isinstance(accounting, dict)
            else 0
        ),
    }


def cleanup_history(
    ctx: ExecutionContext,
    namespace: CleanupNamespace,
    *,
    limit: int = 50,
) -> dict[str, object]:
    """Read Cleanup journals only; never reconciles or mutates."""
    if Effect.READ not in ctx.grants.effects:
        raise Refused("history read authorization missing")
    if limit < 1 or limit > 200:
        raise ValueError("invalid history limit")
    records: list[dict[str, object]] = []
    corrupted: list[str] = []
    entries = sorted(namespace.journals.glob("*.json"), key=lambda p: p.name)
    complete = True
    for path in entries[:limit]:
        try:
            records.append(
                _journal_view(CleanupJournalStore(namespace).load(path.stem))
            )
        except (OSError, ValueError, Refused):
            corrupted.append(path.name)
            complete = False
    if len(entries) > limit:
        complete = False
    return {
        "records": records,
        "corrupted": corrupted,
        "complete": complete,
        "truncated": len(entries) > limit,
        "count": len(records),
    }


def reconcile_cleanup_transaction(
    ctx: ExecutionContext,
    namespace: CleanupNamespace,
    workspace: Path,
    transaction_id: str,
) -> CleanupJournal:
    """Interpret durable intent without retrying relocation or restoration."""
    if Effect.READ not in ctx.grants.effects:
        raise Refused("reconciliation read authorization missing")
    journal_store = CleanupJournalStore(namespace)
    journal = journal_store.load(transaction_id)
    operations = journal.document["operations"]
    if not isinstance(operations, list):
        raise ValueError("invalid operation list")
    changed = False
    ambiguous = False
    for operation in operations:
        if not isinstance(operation, dict):
            raise ValueError("invalid operation")
        source = workspace / str(operation["source_rel"])
        recovery = namespace.root / str(operation["recovery_rel"])
        source_exists = source.exists()
        recovery_exists = recovery.exists()
        if source_exists and recovery_exists:
            ambiguous = True
        elif not source_exists and recovery_exists:
            if linked(recovery.lstat()):
                ambiguous = True
            elif operation.get("state") in {"intent_persisted", "relocating"}:
                operation["state"] = "relocated_verified"
                changed = True
        elif source_exists and not recovery_exists:
            if operation.get("state") == "relocated_verified":
                ambiguous = True
        else:
            ambiguous = True
    if ambiguous:
        state = "recovery_required"
    elif changed:
        state = "completed"
    else:
        return journal
    document = dict(journal.document)
    document["operations"] = operations
    document["transaction_state"] = state
    document["digest"] = _digest(document)
    result = CleanupJournal(document)
    journal_store.update(result)
    return result


def restore_internal(
    ctx: ExecutionContext,
    namespace: CleanupNamespace,
    workspace: Path,
    transaction_id: str,
    *,
    confirmed_digest: str,
) -> CleanupJournal:
    """Restore verified synthetic Cleanup objects; never registered publicly."""
    if Effect.REPLACE not in ctx.grants.effects:
        raise Refused("restoration authorization missing")
    store = CleanupJournalStore(namespace)
    journal = store.load(transaction_id)
    if confirmed_digest != str(journal.document["digest"]):
        raise Refused("confirmation does not bind to journal")
    if journal.document["transaction_state"] not in {"completed", "partial"}:
        raise Refused("transaction is not restoration eligible")
    operations = journal.document["operations"]
    if not isinstance(operations, list):
        raise ValueError("invalid operation list")
    eligible: list[dict[str, object]] = []
    for operation in operations:
        if not isinstance(operation, dict):
            raise ValueError("invalid operation")
        if operation.get("state") == "restored":
            continue
        if operation.get("state") != "relocated_verified":
            raise Refused("ambiguous operation state")
        source = workspace / str(operation["source_rel"])
        recovery = namespace.root / str(operation["recovery_rel"])
        if source.exists() or not recovery.exists() or linked(recovery.lstat()):
            raise Refused("restoration destination or recovery identity changed")
        if not source.parent.exists() or linked(source.parent.lstat()):
            raise Refused("original parent unavailable")
        expected_parent = operation.get("parent_identity")
        if (
            expected_parent is not None
            and list(identity(source.parent.lstat())) != expected_parent
        ):
            raise Refused("original parent identity changed")
        eligible.append(operation)
    lock = CleanupWorkspaceLock(namespace, "restore_" + uuid.uuid4().hex)
    lock.acquire()
    try:
        intent = dict(journal.document)
        intent["transaction_state"] = "in_progress"
        intent["operations"] = [
            {**item, "state": "restore_intent"} if item in eligible else item
            for item in operations
        ]
        intent["digest"] = _digest(intent)
        intent_journal = CleanupJournal(intent)
        store.update(intent_journal)
        try:
            for operation in eligible:
                source = workspace / str(operation["source_rel"])
                recovery = namespace.root / str(operation["recovery_rel"])
                relocate_noreplace(recovery, source, ctx)
                if not source.exists() or recovery.exists():
                    raise Refused("restoration verification failed")
                operation["state"] = "restored"
            final = dict(intent_journal.document)
            final["operations"] = operations
            final["transaction_state"] = "restored"
            accounting = dict(final["accounting"])
            accounting["restored_logical_bytes"] = sum(
                int(item.get("logical_size_bytes", 0)) for item in eligible
            )
            accounting["retained_recovery_bytes"] = 0
            final["accounting"] = accounting
            final["digest"] = _digest(final)
            result = CleanupJournal(final)
            store.update(result)
            return result
        except Exception:
            failed = dict(intent_journal.document)
            failed["operations"] = operations
            failed["transaction_state"] = "recovery_required"
            failed["digest"] = _digest(failed)
            store.update(CleanupJournal(failed))
            raise
    finally:
        lock.release()
