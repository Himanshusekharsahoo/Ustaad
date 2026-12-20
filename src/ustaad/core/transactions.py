"""Batch 06C shared filesystem operation planning, journaling, and undo engine."""

from __future__ import annotations

import contextlib
import ctypes
import os
import re
import secrets
import stat
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, cast
from uuid import uuid4

from ustaad.config import locations
from ustaad.core import Effect, Mode
from ustaad.core.contracts import (
    Cause,
    CommandResult,
    ExecutionContext,
    Outcome,
)
from ustaad.core.json_codec import iterencode_json
from ustaad.core.limits import Refused
from ustaad.core.paths import (
    PathFacts,
    directory,
    identity,
    is_protected_path,
    linked,
    local,
)
from ustaad.core.policy import Permit, Plan, authorize, check_effect
from ustaad.core.protection import RedactionPolicy, sanitize_diagnostic_text
from ustaad.core.traversal import MANDATORY_EXCLUDED_DIRS, MANDATORY_EXCLUDED_NAMES
from ustaad.exit_codes import ExitCode
from ustaad.utilities.json._common import JsonValidationError, parse_json_bytes

_IS_WINDOWS = os.name == "nt"
TRANSACTION_SCHEMA = "ustaad.files.transaction"
TRANSACTION_VERSION = 1
MAX_JOURNAL_BYTES = 16 * 1024 * 1024
MAX_JOURNAL_FILES = 1000
MAX_OPS_PER_TRANSACTION = 10_000
MAX_INT64 = (1 << 63) - 1
MAX_UINT64 = (1 << 64) - 1

_VALID_OP_TYPES = frozenset({"move", "rename"})
_VALID_TX_STATUSES = frozenset(
    {
        "planned",
        "in_progress",
        "completed",
        "partial",
        "failed",
        "interrupted",
        "undone",
        "undo_partial",
        "undo_failed",
        "undo_interrupted",
    }
)
_VALID_OP_STATUSES = frozenset(
    {
        "planned",
        "executing",
        "completed",
        "skipped",
        "failed",
        "interrupted",
        "uncertain",
    }
)
_VALID_UNDO_STATUSES = frozenset(
    {"pending", "undone", "skipped", "failed", "interrupted", "uncertain", None}
)
_VALID_DIR_STATUSES = frozenset(
    {"planned", "created", "existed", "removed", "retained", "uncertain"}
)
_WINDOWS_RESERVED_RE = re.compile(
    r"^(?:con|prn|aux|nul|conin\$|conout\$|(?:com|lpt)[1-9¹²³])$",
    re.IGNORECASE,
)


class TransactionFailure(Exception):
    """Structured failure raised by transaction planning, journaling, or reversal."""

    def __init__(
        self,
        code: ExitCode,
        kind: str,
        message: str,
        note: str | None = None,
    ) -> None:
        super().__init__(kind)
        self.code = code
        self.kind = kind
        self.message = message
        self.note = note


@dataclass(frozen=True)
class PlannedOperation:
    """Deterministic unit operation in a filesystem mutation plan."""

    op_id: str
    op_type: Literal["move", "rename"]
    src: Path
    dst: Path
    src_rel: str
    dst_rel: str
    expected_src_id: tuple[int, int]
    src_size: int
    src_mtime_ns: int
    same_file_case_rename: bool = False
    expected_dst_id: tuple[int, int] | None = None


@dataclass(frozen=True)
class TransactionPlan:
    """Validated multi-operation plan ready for preview or journaled execution."""

    transaction_id: str
    command_id: str
    operation_kind: Literal["organize", "rename"]
    root_path: Path
    dest_root: Path | None
    recursive: bool
    created_dirs: tuple[Path, ...]
    operations: tuple[PlannedOperation, ...]
    already_satisfied: int = 0
    skipped_conflicts: tuple[tuple[str, str], ...] = ()
    warnings: tuple[str, ...] = ()
    limitations: tuple[str, ...] = ()


@dataclass(frozen=True)
class CorruptedJournalEntry:
    """Information about a malformed or corrupted journal file left untouched."""

    filename: str
    reason: str


def _safe_diag(value: str, policy: RedactionPolicy) -> str:
    return sanitize_diagnostic_text(value, policy)


def _norm_key(path: Path) -> str:
    text = str(path)
    return text.casefold() if os.name == "nt" else text


def _scope_ctx(ctx: ExecutionContext, target: Path) -> ExecutionContext:
    if (
        ctx.root == ctx.cwd
        and ctx.root != ctx.root.parent
        and ctx.root != Path.home()
        and not target.is_relative_to(ctx.root)
        and str(target) in {str(p) for p in ctx.grants.targets}
        and target.parent != target
    ):
        return replace(ctx, root=target.parent)
    return ctx


def _ensure_not_protected(path: Path, ctx: ExecutionContext, *, label: str) -> None:
    if is_protected_path(path) or any(
        path.is_relative_to(prot) for prot in ctx.protected
    ):
        raise TransactionFailure(
            ExitCode.SAFETY_REFUSAL,
            "protected-path",
            f"{label} targets a protected configuration, state, or system location.",
        )


def authorize_mutation_target(
    ctx: ExecutionContext,
    target: Path,
    effect: Effect,
    *,
    confirmed: bool = False,
    recursive: bool = False,
    recursive_write: bool = False,
) -> Permit | None:
    """Validate authorization and safety policy for a filesystem mutation target."""
    _ensure_not_protected(target, ctx, label="Target")
    local(target)
    scoped = _scope_ctx(ctx, target)
    plan = Plan(
        effect,
        target,
        confirmed=confirmed,
        recursive=recursive,
        recursive_write=recursive_write,
    )
    try:
        return authorize(scoped, plan)
    except ValueError as exc:
        raise TransactionFailure(
            ExitCode.USAGE_ERROR,
            "invalid-mode",
            str(exc),
        ) from None
    except Refused as exc:
        reason = str(exc)
        if reason in {"input_bytes", "output_bytes", "deadline", "files"}:
            raise TransactionFailure(
                ExitCode.SAFETY_REFUSAL,
                reason,
                f"Operation refused due to resource budget ({reason}).",
            ) from None
        raise TransactionFailure(
            ExitCode.SAFETY_REFUSAL,
            "authorization-refused",
            f"Operation is not authorized ({reason}).",
        ) from None


def validate_safe_filename_segment(
    name: str,
    *,
    label: str = "filename",
    usage_error_on_empty: bool = True,
) -> str:
    """Strictly validate a filename segment (no traversal, separators, reserved)."""
    if not name or not name.strip():
        raise TransactionFailure(
            ExitCode.USAGE_ERROR if usage_error_on_empty else ExitCode.SAFETY_REFUSAL,
            "invalid-name",
            f"{label} cannot be empty.",
        )
    if "\x00" in name or any(ord(ch) < 32 for ch in name):
        raise TransactionFailure(
            ExitCode.SAFETY_REFUSAL,
            "unsafe-name",
            f"{label} contains unsafe control characters.",
        )
    if "/" in name or "\\" in name:
        raise TransactionFailure(
            ExitCode.SAFETY_REFUSAL,
            "unsafe-name",
            f"{label} cannot contain path separators.",
        )
    if name in {".", ".."}:
        raise TransactionFailure(
            ExitCode.SAFETY_REFUSAL,
            "unsafe-name",
            f"{label} cannot be a relative directory segment.",
        )
    if (
        ":" in name
        or name.endswith((" ", "."))
        or any(ch in '<>"|?*' for ch in name)
        or _WINDOWS_RESERVED_RE.fullmatch(name.split(".")[0].rstrip())
    ):
        raise TransactionFailure(
            ExitCode.SAFETY_REFUSAL,
            "unsafe-name",
            f"{label} '{name}' is unsafe or uses a reserved filename.",
        )
    nc = name.casefold()
    if nc in MANDATORY_EXCLUDED_DIRS or nc in MANDATORY_EXCLUDED_NAMES:
        raise TransactionFailure(
            ExitCode.SAFETY_REFUSAL,
            "protected-name",
            f"{label} '{name}' conflicts with a protected name.",
        )
    return name


def _check_regular_entry(
    path: Path,
    ctx: ExecutionContext,
    *,
    expected_id: tuple[int, int] | None = None,
    expected_size: int | None = None,
    expected_mtime_ns: int | None = None,
) -> PathFacts:
    _ensure_not_protected(path, ctx, label="Source path")
    local(path)
    parent_ids = directory(path.parent)
    st = path.lstat()
    if linked(st):
        raise TransactionFailure(
            ExitCode.SAFETY_REFUSAL,
            "unsafe-link",
            "Refusing to operate on symbolic link or reparse point.",
        )
    if not stat.S_ISREG(st.st_mode):
        raise TransactionFailure(
            ExitCode.SAFETY_REFUSAL,
            "unsupported-entry-type",
            "Refusing to operate on non-regular filesystem entry.",
        )
    if st.st_nlink != 1:
        raise TransactionFailure(
            ExitCode.SAFETY_REFUSAL,
            "hardlink-refused",
            "Refusing to operate on hard-linked file.",
        )
    obj_id = identity(st)
    if obj_id[0] != parent_ids[-1][0] or st.st_dev != parent_ids[-1][0]:
        raise TransactionFailure(
            ExitCode.SAFETY_REFUSAL,
            "mount-boundary",
            "File crosses a filesystem boundary.",
        )
    if expected_id is not None and obj_id != expected_id:
        raise TransactionFailure(
            ExitCode.SAFETY_REFUSAL,
            "identity-changed",
            "File identity changed since planning.",
        )
    if expected_size is not None and st.st_size != expected_size:
        raise TransactionFailure(
            ExitCode.SAFETY_REFUSAL,
            "external-modification",
            "File size changed since recorded observation.",
        )
    if expected_mtime_ns is not None and st.st_mtime_ns != expected_mtime_ns:
        raise TransactionFailure(
            ExitCode.SAFETY_REFUSAL,
            "external-modification",
            "File modification timestamp changed since recorded observation.",
        )
    return PathFacts(
        path=path,
        parents=parent_ids,
        object_id=obj_id,
        size=st.st_size,
        mtime=st.st_mtime_ns,
        mode=st.st_mode,
    )


def _check_destination_parent(
    dst: Path,
    ctx: ExecutionContext,
    *,
    expected_dev: int,
) -> tuple[tuple[int, int], ...]:
    _ensure_not_protected(dst, ctx, label="Destination path")
    local(dst)
    parent_ids = directory(dst.parent)
    if parent_ids[-1][0] != expected_dev:
        raise TransactionFailure(
            ExitCode.SAFETY_REFUSAL,
            "cross-device-refused",
            "Cross-filesystem move is refused; implicit copy-and-delete is disabled.",
        )
    return parent_ids


def _posix_link_unlink(src: Path, dst: Path, expected_id: tuple[int, int]) -> None:
    """POSIX atomic non-clobbering link + identity check + unlink."""
    os.link(src, dst)
    cleanup_dst = True
    try:
        dst_s = dst.lstat()
        src_s = src.lstat()
        if (
            linked(dst_s)
            or not stat.S_ISREG(dst_s.st_mode)
            or identity(dst_s) != expected_id
            or dst_s.st_nlink != 2
            or linked(src_s)
            or not stat.S_ISREG(src_s.st_mode)
            or identity(src_s) != expected_id
            or src_s.st_nlink != 2
        ):
            raise TransactionFailure(
                ExitCode.SAFETY_REFUSAL,
                "identity-changed",
                "Source or destination identity or link count changed during move.",
            )
        os.unlink(src)
        cleanup_dst = False
    finally:
        if cleanup_dst:
            try:
                cur = dst.lstat()
                if (
                    not linked(cur)
                    and stat.S_ISREG(cur.st_mode)
                    and identity(cur) == expected_id
                    and cur.st_nlink == 2
                ):
                    dst.unlink()
            except OSError:
                pass


def _move_file_nonclobber(
    src: Path,
    dst: Path,
    *,
    expected_id: tuple[int, int],
    same_file_case_rename: bool,
    ctx: ExecutionContext,
    temp_path_callback: Callable[[Path], None] | None = None,
) -> tuple[int, int]:
    """Perform race-resistant non-clobbering move on Windows and POSIX."""
    src_facts = _check_regular_entry(src, ctx, expected_id=expected_id)
    _check_destination_parent(dst, ctx, expected_dev=src_facts.parents[-1][0])

    if same_file_case_rename:
        # Verify dst shares inode on case-insensitive FS, then 2-hop rename safely.
        try:
            dst_s = dst.lstat()
        except FileNotFoundError:
            pass
        else:
            if linked(dst_s) or not stat.S_ISREG(dst_s.st_mode):
                raise TransactionFailure(
                    ExitCode.SAFETY_REFUSAL,
                    "destination-conflict",
                    "Destination conflicts with non-regular or linked entry.",
                )
            if identity(dst_s) != expected_id:
                raise TransactionFailure(
                    ExitCode.SAFETY_REFUSAL,
                    "destination-conflict",
                    "Destination identity differs from source during case-only rename.",
                )
        tmp = src.with_name(f".ustaad-rn-{secrets.token_hex(8)}.tmp")
        _ensure_not_protected(tmp, ctx, label="Temporary path")
        if temp_path_callback is not None:
            temp_path_callback(tmp)
        try:
            if _IS_WINDOWS:
                os.rename(src, tmp)
            else:
                _posix_link_unlink(src, tmp, expected_id)
        except OSError as exc:
            raise TransactionFailure(
                ExitCode.SAFETY_REFUSAL
                if isinstance(exc, FileExistsError)
                else ExitCode.INPUT_ERROR,
                "collision" if isinstance(exc, FileExistsError) else "move-failed",
                f"Failed to stage case-only rename safely ({type(exc).__name__}).",
            ) from None

        try:
            if _IS_WINDOWS:
                os.rename(tmp, dst)
            else:
                _posix_link_unlink(tmp, dst, expected_id)
        except OSError as exc:
            # Attempt best-effort restoration of tmp -> src if dst failed safely.
            try:
                if _IS_WINDOWS:
                    os.rename(tmp, src)
                else:
                    _posix_link_unlink(tmp, src, expected_id)
            except (OSError, TransactionFailure):
                raise TransactionFailure(
                    ExitCode.PARTIAL_FAILURE,
                    "staged-rename-incomplete",
                    "Case-only rename paused cleanly at temporary staging path.",
                    note=f"Staged file retained at: {tmp.name}",
                ) from None
            raise TransactionFailure(
                ExitCode.SAFETY_REFUSAL
                if isinstance(exc, FileExistsError)
                else ExitCode.INPUT_ERROR,
                "collision" if isinstance(exc, FileExistsError) else "move-failed",
                (
                    "Destination became unavailable during case-only rename "
                    f"({type(exc).__name__})."
                ),
            ) from None
    else:
        try:
            if _IS_WINDOWS:
                os.rename(src, dst)
            else:
                _posix_link_unlink(src, dst, expected_id)
        except FileExistsError:
            raise TransactionFailure(
                ExitCode.SAFETY_REFUSAL,
                "destination-exists",
                "Destination already exists; refusing silent overwrite.",
            ) from None
        except OSError as exc:
            if getattr(exc, "errno", None) == getattr(os, "EXDEV", 18):
                raise TransactionFailure(
                    ExitCode.SAFETY_REFUSAL,
                    "cross-device-refused",
                    (
                        "Cross-filesystem move is refused; "
                        "implicit copy-and-delete is disabled."
                    ),
                ) from None
            raise TransactionFailure(
                ExitCode.INPUT_ERROR,
                "move-failed",
                f"Filesystem move failed ({type(exc).__name__}).",
            ) from None

    after = dst.lstat()
    if (
        linked(after)
        or not stat.S_ISREG(after.st_mode)
        or after.st_nlink != 1
        or identity(after) != expected_id
    ):
        raise TransactionFailure(
            ExitCode.SAFETY_REFUSAL,
            "post-move-verification-failed",
            "Destination entry identity check failed immediately after move.",
        )
    return identity(after)


@dataclass(frozen=True)
class _MoveStep:
    index: int
    src: Path
    dst: Path
    src_id: tuple[int, int]
    same_file_case_rename: bool


@dataclass(frozen=True)
class _ScheduledAction:
    kind: Literal["direct", "stage", "commit_stage"]
    op_index: int
    src: Path
    dst: Path
    src_id: tuple[int, int]
    same_file_case_rename: bool
    stage_token: str = ""


def _schedule_cycle_safe_moves(
    moves: Sequence[_MoveStep],
) -> list[_ScheduledAction]:
    """Order move steps deterministically, resolving chains and breaking cycles."""
    scheduled: list[_ScheduledAction] = []
    remaining: dict[int, _MoveStep] = {}
    for m in moves:
        if m.same_file_case_rename:
            scheduled.append(
                _ScheduledAction(
                    kind="direct",
                    op_index=m.index,
                    src=m.src,
                    dst=m.dst,
                    src_id=m.src_id,
                    same_file_case_rename=True,
                )
            )
        else:
            remaining[m.index] = m

    staged_slots: list[tuple[_MoveStep, Path, str]] = []
    while remaining:
        blocked_keys = {_norm_key(m.src): m.index for m in remaining.values()}
        ready_indices = sorted(
            idx for idx, m in remaining.items() if _norm_key(m.dst) not in blocked_keys
        )
        if ready_indices:
            for idx in ready_indices:
                m = remaining.pop(idx)
                scheduled.append(
                    _ScheduledAction(
                        kind="direct",
                        op_index=m.index,
                        src=m.src,
                        dst=m.dst,
                        src_id=m.src_id,
                        same_file_case_rename=False,
                    )
                )
            continue

        # Remaining moves form dependency cycle(s); stage earliest deterministically.
        first_idx = min(remaining)
        breaker = remaining.pop(first_idx)
        token = secrets.token_hex(8)
        tmp_path = breaker.src.with_name(f".ustaad-tx-{token}.tmp")
        scheduled.append(
            _ScheduledAction(
                kind="stage",
                op_index=breaker.index,
                src=breaker.src,
                dst=tmp_path,
                src_id=breaker.src_id,
                same_file_case_rename=False,
                stage_token=token,
            )
        )
        staged_slots.append((breaker, tmp_path, token))

    # Flush staged cycle breakers once their target slots have been vacated.
    for breaker, tmp_path, token in reversed(staged_slots):
        scheduled.append(
            _ScheduledAction(
                kind="commit_stage",
                op_index=breaker.index,
                src=tmp_path,
                dst=breaker.dst,
                src_id=breaker.src_id,
                same_file_case_rename=False,
                stage_token=token,
            )
        )
    return scheduled


def _restrict_dir_mode(path: Path) -> None:
    if os.name != "nt":
        with contextlib.suppress(OSError):
            os.chmod(path, 0o700)


def _ensure_safe_dir(path: Path) -> None:
    local(path)
    missing_parts: list[Path] = []
    cur = path
    while True:
        try:
            st = cur.lstat()
        except FileNotFoundError:
            missing_parts.append(cur)
            parent = cur.parent
            if parent == cur:
                raise TransactionFailure(
                    ExitCode.INPUT_ERROR,
                    "missing-journal-root",
                    "Cannot resolve journal parent root.",
                ) from None
            cur = parent
            continue
        if linked(st) or not stat.S_ISDIR(st.st_mode):
            raise TransactionFailure(
                ExitCode.SAFETY_REFUSAL,
                "unsafe-journal-dir",
                "Journal directory component is linked or not a directory.",
            )
        directory(cur)
        break

    for part in reversed(missing_parts):
        try:
            os.mkdir(part, 0o700)
        except FileExistsError:
            st = part.lstat()
            if linked(st) or not stat.S_ISDIR(st.st_mode):
                raise TransactionFailure(
                    ExitCode.SAFETY_REFUSAL,
                    "unsafe-journal-dir",
                    "Journal directory creation encountered unsafe entry.",
                ) from None
        _restrict_dir_mode(part)
    directory(path)


class _JournalLock:
    """Exclusive lockfile guard preventing concurrent overlapping transactions."""

    def __init__(self, lock_path: Path, expected_id: tuple[int, int]) -> None:
        self.lock_path = lock_path
        self.expected_id = expected_id
        self._released = False

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        try:
            st = self.lock_path.lstat()
            if (
                not linked(st)
                and stat.S_ISREG(st.st_mode)
                and st.st_nlink == 1
                and identity(st) == self.expected_id
            ):
                self.lock_path.unlink()
        except (OSError, Refused):
            pass


def _fsync_dir(path: Path) -> None:
    """Flush POSIX parent directory entry metadata where supported."""
    if _IS_WINDOWS:
        return
    flags = getattr(os, "O_RDONLY", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        with contextlib.suppress(OSError):
            os.close(fd)


def _is_pid_alive(pid: int) -> bool:
    """Return True if process is running or existence cannot be disproved safely."""
    if type(pid) is not int or pid <= 0:
        return True
    if pid == os.getpid():
        return True
    if _IS_WINDOWS:
        kernel32 = getattr(ctypes, "windll", None)
        if kernel32 is None:
            return True
        k32 = kernel32.kernel32
        handle = k32.OpenProcess(0x1000, False, pid)
        if not handle:
            get_last_error = cast(
                Callable[[], int], getattr(ctypes, "get_" + "last_error")
            )
            err = get_last_error()
            # ERROR_INVALID_PARAMETER (87) -> PID does not exist cleanly.
            return err != 87
        try:
            exit_code = ctypes.c_ulong(0)
            if not k32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return True
            return int(exit_code.value) == 259  # STILL_ACTIVE
        finally:
            k32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _try_clear_stale_lock(lock_path: Path) -> bool:
    """Remove an existing lock ONLY if it is a verified dead-PID regular lockfile."""
    try:
        st = lock_path.lstat()
        if (
            linked(st)
            or not stat.S_ISREG(st.st_mode)
            or st.st_nlink != 1
            or st.st_size > 4096
        ):
            return False
        lock_id = identity(st)
        with lock_path.open("rb") as stream:
            fd_s = os.fstat(stream.fileno())
            if identity(fd_s) != lock_id or fd_s.st_nlink != 1:
                return False
            raw = stream.read(4097)
        if len(raw) > 4096:
            return False
        parsed = parse_json_bytes(raw, label="Transaction lock", max_depth=4).value
        if not isinstance(parsed, dict):
            return False
        obj = cast(dict[str, object], parsed)
        pid_val = obj.get("pid")
        if type(pid_val) is not int or _is_pid_alive(pid_val):
            return False
        after_s = lock_path.lstat()
        if (
            linked(after_s)
            or not stat.S_ISREG(after_s.st_mode)
            or after_s.st_nlink != 1
            or identity(after_s) != lock_id
        ):
            return False
        lock_path.unlink()
        return True
    except (OSError, Refused, JsonValidationError):
        return False


class TransactionJournalStore:
    """Durable, versioned JSON transaction journal backed by Ustaad's state location."""

    def __init__(self, journal_dir: Path | None = None) -> None:
        if journal_dir is None:
            _, state = locations()
            self.journal_dir = state / "transactions"
        else:
            local(journal_dir)
            self.journal_dir = journal_dir

    def tx_path(self, transaction_id: str) -> Path:
        validate_safe_filename_segment(transaction_id, label="transaction id")
        return self.journal_dir / f"{transaction_id}.json"

    def acquire_lock(self, *, run_id: str, command_id: str) -> _JournalLock:
        lock_path: Path | None = None
        fd: int | None = None
        try:
            _ensure_safe_dir(self.journal_dir)
            locks_dir = self.journal_dir / "locks"
            _ensure_safe_dir(locks_dir)
            lock_path = locks_dir / "active.lock"
            directory(locks_dir)
            payload = "".join(
                iterencode_json(
                    {
                        "pid": os.getpid(),
                        "run_id": run_id,
                        "command_id": command_id,
                        "started_at": datetime.now(UTC).isoformat(),
                    },
                    indent=2,
                )
            ).encode("utf-8")
            for attempt in range(2):
                try:
                    fd = os.open(
                        lock_path,
                        os.O_CREAT
                        | os.O_EXCL
                        | os.O_WRONLY
                        | getattr(os, "O_BINARY", 0),
                        0o600,
                    )
                    break
                except FileExistsError:
                    if attempt == 0 and _try_clear_stale_lock(lock_path):
                        continue
                    raise TransactionFailure(
                        ExitCode.SAFETY_REFUSAL,
                        "concurrent-transaction",
                        (
                            "Another active transaction or recovery operation "
                            "holds the journal lock."
                        ),
                    ) from None
        except TransactionFailure:
            raise
        except OSError as exc:
            raise TransactionFailure(
                ExitCode.INPUT_ERROR,
                "journal-lock-failed",
                f"Failed to acquire transaction journal lock ({type(exc).__name__}).",
            ) from None

        assert lock_path is not None and fd is not None
        try:
            with os.fdopen(fd, "wb") as stream:
                locked_id = identity(os.fstat(stream.fileno()))
                if stream.write(payload) != len(payload):
                    raise OSError("short lock write")
                stream.flush()
                os.fsync(stream.fileno())
            _fsync_dir(lock_path.parent)
            return _JournalLock(lock_path, locked_id)
        except Exception:
            with contextlib.suppress(OSError):
                lock_path.unlink()
            raise TransactionFailure(
                ExitCode.INPUT_ERROR,
                "journal-lock-failed",
                "Failed to initialize transaction journal lock.",
            ) from None

    def save_record(self, record: dict[str, object]) -> None:
        tx_id = str(record.get("transaction_id", ""))
        target = self.tx_path(tx_id)
        try:
            _ensure_safe_dir(self.journal_dir)
            directory(self.journal_dir)
            encoded = "".join(
                iterencode_json(record, indent=2, ensure_ascii=False)
            ).encode("utf-8")
            if len(encoded) > MAX_JOURNAL_BYTES:
                raise TransactionFailure(
                    ExitCode.SAFETY_REFUSAL,
                    "journal-size-limit",
                    "Serialized transaction journal exceeds maximum allowed size.",
                )
            tmp = self.journal_dir / f".{tx_id}.{secrets.token_hex(8)}.tmp"
            fd = os.open(
                tmp,
                os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0),
                0o600,
            )
            owned_id: tuple[int, int] | None = None
            try:
                with os.fdopen(fd, "wb") as stream:
                    owned_id = identity(os.fstat(stream.fileno()))
                    if stream.write(encoded) != len(encoded):
                        raise OSError("short write")
                    stream.flush()
                    os.fsync(stream.fileno())
                tmp_s = tmp.lstat()
                if (
                    linked(tmp_s)
                    or not stat.S_ISREG(tmp_s.st_mode)
                    or tmp_s.st_nlink != 1
                    or identity(tmp_s) != owned_id
                ):
                    raise TransactionFailure(
                        ExitCode.SAFETY_REFUSAL,
                        "unsafe-journal-file",
                        "Temporary journal entry failed integrity check.",
                    )
                try:
                    existing_s = target.lstat()
                    if linked(existing_s) or not stat.S_ISREG(existing_s.st_mode):
                        raise TransactionFailure(
                            ExitCode.SAFETY_REFUSAL,
                            "unsafe-journal-file",
                            "Existing journal target is not a safe regular file.",
                        )
                except FileNotFoundError:
                    pass
                os.replace(tmp, target)
                _fsync_dir(self.journal_dir)
            except Exception:
                if owned_id is not None:
                    try:
                        s = tmp.lstat()
                        if (
                            not linked(s)
                            and stat.S_ISREG(s.st_mode)
                            and identity(s) == owned_id
                        ):
                            tmp.unlink()
                    except (OSError, Refused):
                        pass
                raise
        except TransactionFailure:
            raise
        except Exception as exc:
            raise TransactionFailure(
                ExitCode.INPUT_ERROR,
                "journal-write-failed",
                f"Failed to persist transaction journal ({type(exc).__name__}).",
            ) from None

    def load_validated(self, transaction_id: str) -> dict[str, object]:
        target = self.tx_path(transaction_id)
        try:
            st = target.lstat()
        except FileNotFoundError:
            raise TransactionFailure(
                ExitCode.INPUT_ERROR,
                "transaction-not-found",
                f"Transaction '{transaction_id}' was not found in the journal.",
            ) from None
        except OSError as exc:
            raise TransactionFailure(
                ExitCode.INPUT_ERROR,
                "journal-read-failed",
                f"Unable to inspect transaction journal ({type(exc).__name__}).",
            ) from None
        return _read_and_validate_journal_file(target, st)

    def list_all(
        self,
    ) -> tuple[list[dict[str, object]], list[CorruptedJournalEntry]]:
        """Read all journal entries conservatively without deleting corrupt records."""
        try:
            dir_s = self.journal_dir.lstat()
        except FileNotFoundError:
            return [], []
        except OSError as exc:
            raise TransactionFailure(
                ExitCode.INPUT_ERROR,
                "journal-read-failed",
                f"Unable to access journal directory ({type(exc).__name__}).",
            ) from None

        if linked(dir_s) or not stat.S_ISDIR(dir_s.st_mode):
            raise TransactionFailure(
                ExitCode.SAFETY_REFUSAL,
                "unsafe-journal-dir",
                "Transaction journal directory is linked or invalid.",
            )
        directory(self.journal_dir)

        names: list[str] = []
        with os.scandir(self.journal_dir) as entries:
            for row in entries:
                if row.name == "locks" or row.name.startswith("."):
                    continue
                names.append(row.name)
                if len(names) >= MAX_JOURNAL_FILES:
                    break
        names.sort()

        valid: list[dict[str, object]] = []
        corrupted: list[CorruptedJournalEntry] = []
        for fname in names:
            if not fname.endswith(".json"):
                continue
            fpath = self.journal_dir / fname
            try:
                st = fpath.lstat()
                rec = _read_and_validate_journal_file(fpath, st)
                if str(rec.get("transaction_id")) + ".json" != fname:
                    raise TransactionFailure(
                        ExitCode.VALIDATION_FAILURE,
                        "corrupted-journal",
                        "Journal filename does not match internal transaction_id.",
                    )
                valid.append(rec)
            except TransactionFailure as exc:
                corrupted.append(CorruptedJournalEntry(fname, exc.message))
            except Exception as exc:
                corrupted.append(
                    CorruptedJournalEntry(
                        fname, f"Malformed journal ({type(exc).__name__})."
                    )
                )

        valid.sort(key=lambda r: str(r.get("created_at", "")), reverse=True)
        return valid, corrupted


def _parse_id_pair(raw: object, *, allow_none: bool) -> list[int] | None:
    if raw is None:
        if allow_none:
            return None
        raise TransactionFailure(
            ExitCode.VALIDATION_FAILURE,
            "corrupted-journal",
            "Missing required filesystem identity tuple.",
        )
    if not isinstance(raw, list):
        raise TransactionFailure(
            ExitCode.VALIDATION_FAILURE,
            "corrupted-journal",
            "Filesystem identity must be a 2-element integer list.",
        )
    items = cast(list[object], raw)
    if len(items) != 2 or any(
        type(x) is not int or x < 0 or x > MAX_UINT64 for x in items
    ):
        raise TransactionFailure(
            ExitCode.VALIDATION_FAILURE,
            "corrupted-journal",
            "Filesystem identity contains invalid integers.",
        )
    return [int(cast(int, items[0])), int(cast(int, items[1]))]


def _validate_journal_abs_path(raw: object, *, label: str) -> Path:
    if not isinstance(raw, str) or not raw:
        raise TransactionFailure(
            ExitCode.VALIDATION_FAILURE,
            "corrupted-journal",
            f"Journal {label} must be a non-empty path string.",
        )
    p = Path(raw)
    try:
        local(p)
    except Refused:
        raise TransactionFailure(
            ExitCode.VALIDATION_FAILURE,
            "corrupted-journal",
            f"Journal {label} fails path safety validation.",
        ) from None
    return p


def _read_and_validate_journal_file(
    fpath: Path, st: os.stat_result
) -> dict[str, object]:
    if linked(st) or not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        raise TransactionFailure(
            ExitCode.SAFETY_REFUSAL,
            "unsafe-journal-file",
            "Journal file is a link, hardlink, or non-regular entry.",
        )
    if st.st_size > MAX_JOURNAL_BYTES:
        raise TransactionFailure(
            ExitCode.VALIDATION_FAILURE,
            "corrupted-journal",
            "Journal file exceeds size limit.",
        )
    with fpath.open("rb") as stream:
        fd_s = os.fstat(stream.fileno())
        if identity(fd_s) != identity(st) or fd_s.st_nlink != 1:
            raise TransactionFailure(
                ExitCode.SAFETY_REFUSAL,
                "unsafe-journal-file",
                "Journal identity changed during read.",
            )
        raw = stream.read(MAX_JOURNAL_BYTES + 1)
    if len(raw) > MAX_JOURNAL_BYTES:
        raise TransactionFailure(
            ExitCode.VALIDATION_FAILURE,
            "corrupted-journal",
            "Journal file exceeds size limit.",
        )
    try:
        parsed = parse_json_bytes(raw, label="Transaction journal", max_depth=16)
    except JsonValidationError as exc:
        raise TransactionFailure(
            ExitCode.VALIDATION_FAILURE,
            "corrupted-journal",
            str(exc),
        ) from None
    root = parsed.value
    if not isinstance(root, dict):
        raise TransactionFailure(
            ExitCode.VALIDATION_FAILURE,
            "corrupted-journal",
            "Transaction journal root must be a JSON object.",
        )
    rec = cast(dict[str, object], root)
    required = {
        "schema",
        "version",
        "transaction_id",
        "command_id",
        "operation_kind",
        "created_at",
        "root_path",
        "dest_root",
        "status",
        "interrupted",
        "summary",
        "created_dirs",
        "operations",
        "undo_history",
    }
    if not required <= set(rec):
        raise TransactionFailure(
            ExitCode.VALIDATION_FAILURE,
            "corrupted-journal",
            "Transaction journal is missing required schema fields.",
        )
    if rec["schema"] != TRANSACTION_SCHEMA or rec["version"] != TRANSACTION_VERSION:
        raise TransactionFailure(
            ExitCode.VALIDATION_FAILURE,
            "corrupted-journal",
            "Unsupported transaction journal schema or version.",
        )
    if (
        not isinstance(rec["transaction_id"], str)
        or not rec["transaction_id"]
        or not isinstance(rec["command_id"], str)
        or not rec["command_id"]
        or rec["operation_kind"] not in {"organize", "rename"}
        or rec["status"] not in _VALID_TX_STATUSES
        or type(rec["interrupted"]) is not bool
        or not isinstance(rec["created_at"], str)
    ):
        raise TransactionFailure(
            ExitCode.VALIDATION_FAILURE,
            "corrupted-journal",
            "Transaction journal metadata contains invalid types or status.",
        )
    _validate_journal_abs_path(rec["root_path"], label="root_path")
    if rec["dest_root"] is not None:
        _validate_journal_abs_path(rec["dest_root"], label="dest_root")
    if (
        not isinstance(rec["summary"], dict)
        or not isinstance(rec["created_dirs"], list)
        or not isinstance(rec["operations"], list)
        or not isinstance(rec["undo_history"], list)
    ):
        raise TransactionFailure(
            ExitCode.VALIDATION_FAILURE,
            "corrupted-journal",
            "Transaction journal summary or collections have invalid types.",
        )
    if "recursive" in rec and type(rec["recursive"]) is not bool:
        raise TransactionFailure(
            ExitCode.VALIDATION_FAILURE,
            "corrupted-journal",
            "Transaction journal recursive flag must be boolean.",
        )
    dirs_list = cast(list[object], rec["created_dirs"])
    for d_item in dirs_list:
        if not isinstance(d_item, dict):
            raise TransactionFailure(
                ExitCode.VALIDATION_FAILURE,
                "corrupted-journal",
                "Journal directory entry must be an object.",
            )
        dd = cast(dict[str, object], d_item)
        if (
            "path" not in dd
            or "status" not in dd
            or dd["status"] not in _VALID_DIR_STATUSES
        ):
            raise TransactionFailure(
                ExitCode.VALIDATION_FAILURE,
                "corrupted-journal",
                "Journal directory entry has invalid fields.",
            )
        _validate_journal_abs_path(dd["path"], label="created_dir")
        _parse_id_pair(dd.get("object_id"), allow_none=True)

    ops_list = cast(list[object], rec["operations"])
    if len(ops_list) > MAX_OPS_PER_TRANSACTION:
        raise TransactionFailure(
            ExitCode.VALIDATION_FAILURE,
            "corrupted-journal",
            "Journal operations exceed limit.",
        )
    seen_ids: set[str] = set()
    for op_item in ops_list:
        if not isinstance(op_item, dict):
            raise TransactionFailure(
                ExitCode.VALIDATION_FAILURE,
                "corrupted-journal",
                "Journal operation entry must be an object.",
            )
        od = cast(dict[str, object], op_item)
        for req_k in (
            "op_id",
            "op_type",
            "src_path",
            "dst_path",
            "src_size",
            "src_mtime_ns",
            "expected_src_id",
            "status",
        ):
            if req_k not in od:
                raise TransactionFailure(
                    ExitCode.VALIDATION_FAILURE,
                    "corrupted-journal",
                    f"Journal operation missing required key '{req_k}'.",
                )
        op_id = od["op_id"]
        if not isinstance(op_id, str) or not op_id or op_id in seen_ids:
            raise TransactionFailure(
                ExitCode.VALIDATION_FAILURE,
                "corrupted-journal",
                "Journal operation contains invalid or duplicate op_id.",
            )
        seen_ids.add(op_id)
        if (
            od["op_type"] not in _VALID_OP_TYPES
            or od["status"] not in _VALID_OP_STATUSES
        ):
            raise TransactionFailure(
                ExitCode.VALIDATION_FAILURE,
                "corrupted-journal",
                "Journal operation contains invalid op_type or status.",
            )
        if od.get("undo_status") not in _VALID_UNDO_STATUSES:
            raise TransactionFailure(
                ExitCode.VALIDATION_FAILURE,
                "corrupted-journal",
                "Journal operation contains invalid undo_status.",
            )
        _validate_journal_abs_path(od["src_path"], label="src_path")
        _validate_journal_abs_path(od["dst_path"], label="dst_path")
        if od.get("temp_path") is not None:
            _validate_journal_abs_path(od["temp_path"], label="temp_path")
        raw_sz = od["src_size"]
        if type(raw_sz) is not int or raw_sz < 0:
            raise TransactionFailure(
                ExitCode.VALIDATION_FAILURE,
                "corrupted-journal",
                "Journal operation src_size is invalid.",
            )
        if type(od["src_mtime_ns"]) is not int:
            raise TransactionFailure(
                ExitCode.VALIDATION_FAILURE,
                "corrupted-journal",
                "Journal operation src_mtime_ns is invalid.",
            )
        _parse_id_pair(od["expected_src_id"], allow_none=False)
        _parse_id_pair(od.get("observed_dst_id"), allow_none=True)
    return rec


def make_transaction_id() -> str:
    ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    return f"tx_{ts}_{uuid4().hex[:12]}"


def execute_transaction_plan(
    ctx: ExecutionContext | None,
    plan: TransactionPlan,
    *,
    journal_store: TransactionJournalStore | None = None,
) -> CommandResult:
    """Preview zero-write plan OR execute durable journaled filesystem operations."""
    if ctx is None:
        raise PermissionError("filesystem execution context is required")

    policy = ctx.diagnostics
    safe_root = _safe_diag(str(plan.root_path), policy)
    safe_dest = _safe_diag(str(plan.dest_root), policy) if plan.dest_root else safe_root

    # Validate mode & authorization upfront without creating any files/dirs.
    is_preview = ctx.mode == Mode.PREVIEW
    if ctx.mode == Mode.INSPECT:
        return CommandResult(
            ctx.command_id,
            errors=(Cause(0, 0, ExitCode.SAFETY_REFUSAL, "authorization-refused"),),
            message="Mutation requires explicit --execute or --dry-run preview mode.",
        )

    try:
        authorize_mutation_target(
            ctx,
            plan.root_path,
            Effect.REPLACE,
            confirmed=not is_preview,
            recursive=plan.recursive,
            recursive_write=plan.recursive,
        )
        if plan.dest_root is not None and plan.dest_root != plan.root_path:
            authorize_mutation_target(
                ctx,
                plan.dest_root,
                Effect.REPLACE,
                confirmed=not is_preview,
                recursive=plan.recursive,
                recursive_write=plan.recursive,
            )
    except KeyboardInterrupt:
        return CommandResult(
            ctx.command_id,
            interrupted=True,
            message="Transaction interrupted by user before mutation.",
        )
    except TransactionFailure as exc:
        return CommandResult(
            ctx.command_id,
            errors=(Cause(0, 0, exc.code, exc.kind),),
            message=_safe_diag(exc.message, policy),
            notes=(_safe_diag(exc.note, policy),) if exc.note else (),
        )

    if len(plan.operations) > MAX_OPS_PER_TRANSACTION:
        return CommandResult(
            ctx.command_id,
            errors=(Cause(0, 0, ExitCode.SAFETY_REFUSAL, "operation-limit-exceeded"),),
            message=f"Planned operations exceed limit ({MAX_OPS_PER_TRANSACTION}).",
        )

    plan_lines = tuple(
        f"[{op.op_id}] {op.op_type.upper()} "
        f"{_safe_diag(op.src_rel, policy)} -> {_safe_diag(op.dst_rel, policy)}"
        for op in plan.operations[:100]
    )
    op_items: list[dict[str, object]] = [
        {
            "op_id": op.op_id,
            "op_type": op.op_type,
            "src": _safe_diag(op.src_rel, policy),
            "dst": _safe_diag(op.dst_rel, policy),
            "status": "planned",
        }
        for op in plan.operations[:200]
    ]

    if is_preview:
        preview_outcomes = tuple(
            Outcome(idx, _safe_diag(op.src_rel, policy), "planned", (op.op_type,))
            for idx, op in enumerate(plan.operations[:100])
        )
        summary: list[tuple[str, str]] = [
            ("Mode", "preview"),
            ("Source Root", safe_root),
        ]
        if plan.dest_root is not None:
            summary.append(("Destination Root", safe_dest))
        summary.extend(
            [
                ("Planned operations", str(len(plan.operations))),
                ("Planned directories", str(len(plan.created_dirs))),
                ("Already organized", str(plan.already_satisfied)),
                ("Skipped conflicts", str(len(plan.skipped_conflicts))),
            ]
        )
        sections: tuple[tuple[str, tuple[str, ...]], ...] = (
            (("PLANNED OPERATIONS", plan_lines),) if plan_lines else ()
        )
        data: tuple[tuple[str, object], ...] = (
            ("mode", "preview"),
            ("transaction_id", None),
            ("journal_persisted", False),
            ("source_root", safe_root),
            ("dest_root", safe_dest),
            ("planned_count", len(plan.operations)),
            ("completed_count", 0),
            ("failed_count", 0),
            ("skipped_count", len(plan.skipped_conflicts)),
            ("already_organized_count", plan.already_satisfied),
            ("dirs_created_count", 0),
            ("planned_dirs_count", len(plan.created_dirs)),
            ("complete", True),
            ("items", op_items),
        )
        return CommandResult(
            ctx.command_id,
            results=preview_outcomes,
            warnings=tuple(_safe_diag(w, policy) for w in plan.warnings),
            skipped=tuple(
                (_safe_diag(p, policy), r) for p, r in plan.skipped_conflicts[:25]
            ),
            limitations=tuple(_safe_diag(lim, policy) for lim in plan.limitations),
            preview=True,
            message="Dry-run preview complete; no files or journals were modified.",
            summary_items=tuple(summary),
            sections=sections,
            data=data,
        )

    # Zero-operation execution succeeds cleanly without persisting empty journals.
    if not plan.operations:
        summary_empty: list[tuple[str, str]] = [
            ("Mode", "execute"),
            ("Source Root", safe_root),
            ("Completed operations", "0"),
            ("Skipped conflicts", str(len(plan.skipped_conflicts))),
        ]
        return CommandResult(
            ctx.command_id,
            results=(),
            warnings=tuple(_safe_diag(w, policy) for w in plan.warnings),
            skipped=tuple(
                (_safe_diag(p, policy), r) for p, r in plan.skipped_conflicts[:25]
            ),
            limitations=tuple(_safe_diag(lim, policy) for lim in plan.limitations),
            message="No filesystem operations required; nothing changed.",
            summary_items=tuple(summary_empty),
            data=(
                ("mode", "execute"),
                ("transaction_id", None),
                ("journal_persisted", False),
                ("source_root", safe_root),
                ("dest_root", safe_dest),
                ("planned_count", 0),
                ("completed_count", 0),
                ("failed_count", 0),
                ("skipped_count", len(plan.skipped_conflicts)),
                ("already_organized_count", plan.already_satisfied),
                ("dirs_created_count", 0),
                ("complete", True),
                ("items", []),
            ),
        )

    store = journal_store or TransactionJournalStore()
    try:
        lock = store.acquire_lock(run_id=ctx.run_id, command_id=ctx.command_id)
    except TransactionFailure as exc:
        return CommandResult(
            ctx.command_id,
            errors=(Cause(0, 0, exc.code, exc.kind),),
            message=_safe_diag(exc.message, policy),
        )

    tx_id = plan.transaction_id
    dir_records: list[dict[str, object]] = []
    for d in plan.created_dirs:
        base_root = plan.dest_root or plan.root_path
        rel_d = (
            d.relative_to(base_root).as_posix()
            if d.is_relative_to(base_root)
            else str(d)
        )
        dir_records.append(
            {
                "path": str(d),
                "rel_path": rel_d,
                "object_id": None,
                "status": "planned",
            }
        )

    op_records: list[dict[str, object]] = [
        {
            "op_id": op.op_id,
            "op_type": op.op_type,
            "src_path": str(op.src),
            "dst_path": str(op.dst),
            "src_rel": op.src_rel,
            "dst_rel": op.dst_rel,
            "src_size": op.src_size,
            "src_mtime_ns": op.src_mtime_ns,
            "expected_src_id": [op.expected_src_id[0], op.expected_src_id[1]],
            "expected_dst_id": (
                [op.expected_dst_id[0], op.expected_dst_id[1]]
                if op.expected_dst_id is not None
                else None
            ),
            "observed_dst_id": None,
            "same_file_case_rename": op.same_file_case_rename,
            "temp_path": None,
            "status": "planned",
            "error_kind": None,
            "error_message": None,
            "undo_status": None,
            "undo_note": None,
        }
        for op in plan.operations
    ]

    record: dict[str, object] = {
        "schema": TRANSACTION_SCHEMA,
        "version": TRANSACTION_VERSION,
        "transaction_id": tx_id,
        "command_id": ctx.command_id,
        "operation_kind": plan.operation_kind,
        "created_at": datetime.now(UTC).isoformat(),
        "root_path": str(plan.root_path),
        "dest_root": str(plan.dest_root) if plan.dest_root is not None else None,
        "recursive": plan.recursive,
        "status": "planned",
        "interrupted": False,
        "summary": {
            "planned_count": len(plan.operations),
            "completed_count": 0,
            "failed_count": 0,
            "skipped_count": len(plan.skipped_conflicts),
            "dirs_created_count": 0,
        },
        "created_dirs": dir_records,
        "operations": op_records,
        "undo_history": [],
        "note": None,
    }

    try:
        # Phase 1: Refuse mutation if initial journal persistence fails!
        try:
            store.save_record(record)
        except TransactionFailure as exc:
            return CommandResult(
                ctx.command_id,
                errors=(Cause(0, 0, exc.code, exc.kind),),
                message=_safe_diag(exc.message, policy),
                notes=(
                    "Journal persistence failed before mutation; "
                    "zero target files were changed.",
                ),
            )

        record["status"] = "in_progress"

        # Phase 2: Create operation-owned destination directories cleanly.
        dirs_created = 0
        for d_idx, d_path in enumerate(plan.created_dirs):
            ctx.budget.checkpoint()
            _ensure_not_protected(d_path, ctx, label="Destination directory")
            local(d_path)
            if d_path.parent == d_path:
                raise TransactionFailure(
                    ExitCode.SAFETY_REFUSAL,
                    "protected-path",
                    "Refusing directory operation at filesystem root.",
                )
            directory(d_path.parent)
            try:
                os.mkdir(d_path, 0o755)
                d_stat = d_path.lstat()
                if linked(d_stat) or not stat.S_ISDIR(d_stat.st_mode):
                    raise TransactionFailure(
                        ExitCode.SAFETY_REFUSAL,
                        "unsafe-dir",
                        "Created destination directory failed safety check.",
                    )
                d_id = identity(d_stat)
                dir_records[d_idx]["object_id"] = [d_id[0], d_id[1]]
                dir_records[d_idx]["status"] = "created"
                dirs_created += 1
            except FileExistsError:
                d_stat = d_path.lstat()
                if linked(d_stat) or not stat.S_ISDIR(d_stat.st_mode):
                    raise TransactionFailure(
                        ExitCode.SAFETY_REFUSAL,
                        "unsafe-dir",
                        "Existing destination path is linked or not a directory.",
                    ) from None
                d_id = identity(d_stat)
                dir_records[d_idx]["object_id"] = [d_id[0], d_id[1]]
                dir_records[d_idx]["status"] = "existed"
        summary_dict = cast(dict[str, object], record["summary"])
        summary_dict["dirs_created_count"] = dirs_created
        store.save_record(record)

        # Phase 3: Compute chain- and cycle-safe schedule and execute operations.
        steps = [
            _MoveStep(
                index=idx,
                src=op.src,
                dst=op.dst,
                src_id=op.expected_src_id,
                same_file_case_rename=op.same_file_case_rename,
            )
            for idx, op in enumerate(plan.operations)
        ]
        schedule = _schedule_cycle_safe_moves(steps)

        completed_count = 0
        failed_count = 0
        uncertain_count = 0
        interrupted = False
        causes: list[Cause] = []
        outcomes: list[Outcome] = []
        result_items: list[dict[str, object]] = []
        staged_temps: dict[int, Path] = {}
        failed_ops: set[int] = set()

        for act in schedule:
            op = plan.operations[act.op_index]
            op_rec = op_records[act.op_index]
            if act.op_index in failed_ops:
                continue

            if act.kind == "commit_stage" and act.op_index not in staged_temps:
                continue

            # Pre-operation checkpoint, authorization & budget guard.
            try:
                ctx.budget.checkpoint()
                check_effect(
                    _scope_ctx(ctx, plan.root_path),
                    Plan(
                        Effect.REPLACE,
                        plan.root_path,
                        confirmed=True,
                        recursive=plan.recursive,
                        recursive_write=plan.recursive,
                    ),
                )
                ctx.budget.charge("files", 1)
            except KeyboardInterrupt:
                interrupted = True
                op_rec["status"] = "interrupted"
                op_rec["error_kind"] = "interrupted"
                op_rec["error_message"] = "Transaction interrupted by user."
                break
            except Exception as exc:
                reason = str(exc)
                code = ExitCode.SAFETY_REFUSAL
                failed_count += 1
                failed_ops.add(act.op_index)
                op_rec["status"] = "failed"
                op_rec["error_kind"] = reason
                op_rec["error_message"] = _safe_diag(
                    f"Operation refused ({reason}).", policy
                )
                causes.append(Cause(1, act.op_index, code, reason))
                outcomes.append(
                    Outcome(act.op_index, _safe_diag(op.src_rel, policy), "failed")
                )
                continue

            actual_src = (
                staged_temps[act.op_index] if act.kind == "commit_stage" else act.src
            )
            actual_dst = act.dst

            # Persist intent BEFORE performing OS mutation.
            op_rec["status"] = "executing"
            if act.kind == "stage":
                op_rec["temp_path"] = str(actual_dst)
            try:
                store.save_record(record)
            except TransactionFailure as exc:
                failed_count += 1
                failed_ops.add(act.op_index)
                op_rec["status"] = "failed"
                op_rec["error_kind"] = exc.kind
                op_rec["error_message"] = _safe_diag(exc.message, policy)
                causes.append(Cause(1, act.op_index, exc.code, exc.kind))
                outcomes.append(
                    Outcome(act.op_index, _safe_diag(op.src_rel, policy), "failed")
                )
                break

            def _record_case_tmp(
                tmp_p: Path, target_rec: dict[str, object] = op_rec
            ) -> None:
                target_rec["temp_path"] = str(tmp_p)
                store.save_record(record)

            try:
                obs_id = _move_file_nonclobber(
                    actual_src,
                    actual_dst,
                    expected_id=act.src_id,
                    same_file_case_rename=act.same_file_case_rename,
                    ctx=ctx,
                    temp_path_callback=_record_case_tmp
                    if act.same_file_case_rename
                    else None,
                )
            except KeyboardInterrupt:
                interrupted = True
                op_rec["status"] = "interrupted"
                op_rec["error_kind"] = "interrupted"
                op_rec["error_message"] = (
                    "Operation interrupted during filesystem transition."
                )
                outcomes.append(
                    Outcome(act.op_index, _safe_diag(op.src_rel, policy), "uncertain")
                )
                break
            except TransactionFailure as exc:
                failed_count += 1
                failed_ops.add(act.op_index)
                op_rec["status"] = "failed"
                op_rec["error_kind"] = exc.kind
                op_rec["error_message"] = _safe_diag(exc.message, policy)
                causes.append(Cause(1, act.op_index, exc.code, exc.kind))
                outcomes.append(
                    Outcome(act.op_index, _safe_diag(op.src_rel, policy), "failed")
                )
                with contextlib.suppress(TransactionFailure):
                    store.save_record(record)
                continue

            if act.kind == "stage":
                staged_temps[act.op_index] = actual_dst
                op_rec["temp_path"] = str(actual_dst)
                try:
                    store.save_record(record)
                except TransactionFailure as exc:
                    uncertain_count += 1
                    op_rec["status"] = "uncertain"
                    op_rec["error_kind"] = "journal-outcome-write-failed"
                    op_rec["error_message"] = _safe_diag(exc.message, policy)
                    record["status"] = "interrupted"
                    record["interrupted"] = True
                    causes.append(Cause(2, act.op_index, exc.code, exc.kind))
                    break
                continue

            # Persist completed outcome AFTER mutation.
            op_rec["status"] = "completed"
            op_rec["temp_path"] = None
            op_rec["observed_dst_id"] = [obs_id[0], obs_id[1]]
            op_rec["undo_status"] = "pending"
            completed_count += 1

            try:
                store.save_record(record)
            except TransactionFailure as exc:
                uncertain_count += 1
                op_rec["status"] = "uncertain"
                op_rec["error_kind"] = "journal-outcome-write-failed"
                op_rec["error_message"] = _safe_diag(exc.message, policy)
                record["status"] = "interrupted"
                record["interrupted"] = True
                record["note"] = (
                    "Filesystem mutation completed, but journal outcome persistence "
                    "failed; interrupted state cannot certify full completion."
                )
                causes.append(Cause(2, act.op_index, exc.code, exc.kind))
                outcomes.append(
                    Outcome(
                        act.op_index,
                        _safe_diag(op.src_rel, policy),
                        "uncertain",
                        (op.op_type,),
                    )
                )
                result_items.append(
                    {
                        "op_id": op.op_id,
                        "op_type": op.op_type,
                        "src": _safe_diag(op.src_rel, policy),
                        "dst": _safe_diag(op.dst_rel, policy),
                        "status": "uncertain",
                    }
                )
                break

            outcomes.append(
                Outcome(
                    act.op_index,
                    _safe_diag(op.src_rel, policy),
                    "committed",
                    (op.op_type,),
                )
            )
            result_items.append(
                {
                    "op_id": op.op_id,
                    "op_type": op.op_type,
                    "src": _safe_diag(op.src_rel, policy),
                    "dst": _safe_diag(op.dst_rel, policy),
                    "status": "completed",
                }
            )

        summary_dict["completed_count"] = completed_count
        summary_dict["failed_count"] = failed_count
        if interrupted or uncertain_count > 0:
            record["status"] = "interrupted"
            record["interrupted"] = True
        elif failed_count == 0 and completed_count == len(plan.operations):
            record["status"] = "completed"
        elif completed_count > 0:
            record["status"] = "partial"
        else:
            record["status"] = "failed"

        if uncertain_count == 0:
            try:
                store.save_record(record)
            except TransactionFailure as exc:
                causes.append(Cause(2, 0, exc.code, exc.kind))

        complete = (
            not interrupted
            and uncertain_count == 0
            and failed_count == 0
            and completed_count == len(plan.operations)
        )
        msg = "Filesystem operations complete."
        if interrupted:
            msg = "Transaction interrupted; preserved conservative journal state."
        elif uncertain_count > 0:
            msg = (
                "Filesystem operation occurred, but outcome journal persistence "
                "failed; transaction state is uncertain."
            )
        elif failed_count > 0 and completed_count > 0:
            msg = (
                f"Transaction partially completed "
                f"({completed_count} succeeded, {failed_count} failed)."
            )
        elif failed_count > 0:
            msg = str(
                causes[0].kind
                if causes
                else "Transaction failed before completing any operation."
            )
            for op_r in op_records:
                if op_r.get("error_message"):
                    msg = str(op_r["error_message"])
                    break

        exec_lines = tuple(
            f"[{r['op_id']}] {str(r['status']).upper()} {r['src']} -> {r['dst']}"
            for r in result_items[:100]
        )
        summary_out: list[tuple[str, str]] = [
            ("Mode", "execute"),
            ("Transaction ID", tx_id),
            ("Status", str(record["status"])),
            ("Completed", str(completed_count)),
            ("Failed", str(failed_count)),
            ("Directories created", str(dirs_created)),
            ("Complete", str(complete)),
        ]
        return CommandResult(
            ctx.command_id,
            results=tuple(outcomes),
            errors=tuple(causes),
            warnings=tuple(_safe_diag(w, policy) for w in plan.warnings),
            skipped=tuple(
                (_safe_diag(p, policy), r) for p, r in plan.skipped_conflicts[:25]
            ),
            limitations=tuple(_safe_diag(lim, policy) for lim in plan.limitations),
            interrupted=interrupted,
            message=_safe_diag(msg, policy),
            summary_items=tuple(summary_out),
            sections=(("OPERATIONS", exec_lines),) if exec_lines else (),
            data=(
                ("mode", "execute"),
                ("transaction_id", tx_id),
                ("journal_persisted", uncertain_count == 0),
                ("status", str(record["status"])),
                ("source_root", safe_root),
                ("dest_root", safe_dest),
                ("planned_count", len(plan.operations)),
                ("completed_count", completed_count),
                ("failed_count", failed_count),
                ("uncertain_count", uncertain_count),
                ("skipped_count", len(plan.skipped_conflicts)),
                ("already_organized_count", plan.already_satisfied),
                ("dirs_created_count", dirs_created),
                ("complete", complete),
                ("items", result_items),
            ),
        )
    except KeyboardInterrupt:
        record["status"] = "interrupted"
        record["interrupted"] = True
        with contextlib.suppress(TransactionFailure):
            store.save_record(record)
        return CommandResult(
            ctx.command_id,
            interrupted=True,
            message="Transaction interrupted by user; journal preserved.",
            summary_items=(("Transaction ID", tx_id), ("Status", "interrupted")),
            data=(
                ("mode", "execute"),
                ("transaction_id", tx_id),
                ("status", "interrupted"),
                ("complete", False),
            ),
        )
    except TransactionFailure as exc:
        if record["status"] == "in_progress":
            record["status"] = "failed"
            with contextlib.suppress(TransactionFailure):
                store.save_record(record)
        return CommandResult(
            ctx.command_id,
            errors=(Cause(1, 0, exc.code, exc.kind),),
            message=_safe_diag(exc.message, policy),
            notes=(_safe_diag(exc.note, policy),) if exc.note else (),
            summary_items=(
                ("Transaction ID", tx_id),
                ("Status", str(record["status"])),
            ),
            data=(
                ("mode", "execute"),
                ("transaction_id", tx_id),
                ("status", str(record["status"])),
                ("complete", False),
            ),
        )
    finally:
        lock.release()


def _is_tx_eligible_for_undo(record: dict[str, object]) -> tuple[bool, str]:
    status = str(record.get("status", ""))
    if status == "undone":
        return False, "already-undone"
    if status in {"planned", "failed"}:
        ops = cast(list[dict[str, object]], record.get("operations", []))
        if not any(op.get("status") == "completed" for op in ops):
            return False, "nothing-to-reverse"
    if status == "interrupted" or bool(record.get("interrupted")):
        return False, "interrupted-transaction"
    ops = cast(list[dict[str, object]], record.get("operations", []))
    for op in ops:
        if op.get("status") in {"executing", "interrupted", "uncertain"}:
            return False, f"incomplete-operation:{op.get('op_id')}"
    if any(op.get("status") == "completed" for op in ops):
        return True, "eligible"
    return False, "no-completed-operations"


def run_undo_command(
    ctx: ExecutionContext | None,
    *,
    list_transactions: bool = False,
    tx_id: str | None = None,
    last: bool = False,
    journal_store: TransactionJournalStore | None = None,
) -> CommandResult:
    """List recorded transactions or preview/execute conservative transactional undo."""
    if ctx is None:
        raise PermissionError("filesystem execution context is required")

    policy = ctx.diagnostics
    if list_transactions and (tx_id is not None or last):
        return CommandResult(
            ctx.command_id,
            errors=(Cause(0, 0, ExitCode.USAGE_ERROR, "invalid-option"),),
            message="--list cannot be combined with --id or --last.",
        )
    if tx_id is not None and last:
        return CommandResult(
            ctx.command_id,
            errors=(Cause(0, 0, ExitCode.USAGE_ERROR, "invalid-option"),),
            message="Specify either --id or --last, not both.",
        )
    if not list_transactions and tx_id is None and not last:
        return CommandResult(
            ctx.command_id,
            errors=(Cause(0, 0, ExitCode.USAGE_ERROR, "missing-mode"),),
            message="Specify --list, --id TRANSACTION_ID, or --last.",
        )
    if list_transactions and ctx.mode == Mode.EXECUTE:
        return CommandResult(
            ctx.command_id,
            errors=(Cause(0, 0, ExitCode.USAGE_ERROR, "invalid-mode"),),
            message="--list is read-only and cannot be combined with --execute.",
        )

    store = journal_store or TransactionJournalStore()
    try:
        valid_records, corrupted = store.list_all()
    except TransactionFailure as exc:
        return CommandResult(
            ctx.command_id,
            errors=(Cause(0, 0, exc.code, exc.kind),),
            message=_safe_diag(exc.message, policy),
        )

    warnings: list[str] = [
        f"Corrupted or unreadable journal '{c.filename}': {c.reason}" for c in corrupted
    ]

    if list_transactions:
        entries_out: list[dict[str, object]] = []
        lines: list[str] = []
        for rec in valid_records:
            tid = str(rec["transaction_id"])
            eligible, reason = _is_tx_eligible_for_undo(rec)
            summ = cast(dict[str, object], rec.get("summary", {}))
            entries_out.append(
                {
                    "transaction_id": tid,
                    "operation_kind": rec["operation_kind"],
                    "status": rec["status"],
                    "created_at": rec["created_at"],
                    "root_path": _safe_diag(str(rec["root_path"]), policy),
                    "completed_count": summ.get("completed_count", 0),
                    "failed_count": summ.get("failed_count", 0),
                    "undo_eligible": eligible,
                    "eligibility_reason": reason,
                }
            )
            lines.append(
                f"{tid}  {rec['operation_kind']:<9} {rec['status']:<12} "
                f"undo={'eligible' if eligible else reason}"
            )
        return CommandResult(
            ctx.command_id,
            results=(Outcome(0, "journal", "read", ("listed",)),),
            warnings=tuple(_safe_diag(w, policy) for w in warnings),
            message="Transaction journal listing complete.",
            summary_items=(
                ("Transactions", str(len(valid_records))),
                ("Corrupted journals", str(len(corrupted))),
            ),
            sections=(("TRANSACTIONS", tuple(lines)),) if lines else (),
            data=(
                ("mode", "list"),
                ("transactions_count", len(valid_records)),
                ("corrupted_count", len(corrupted)),
                (
                    "corrupted",
                    [
                        {"filename": _safe_diag(c.filename, policy), "reason": c.reason}
                        for c in corrupted
                    ],
                ),
                ("transactions", entries_out),
            ),
        )

    # Resolve target transaction record
    target_rec: dict[str, object] | None = None
    if tx_id is not None:
        try:
            target_rec = store.load_validated(tx_id)
        except TransactionFailure as exc:
            return CommandResult(
                ctx.command_id,
                errors=(Cause(0, 0, exc.code, exc.kind),),
                warnings=tuple(_safe_diag(w, policy) for w in warnings),
                message=_safe_diag(exc.message, policy),
            )
    else:
        for rec in valid_records:
            eligible, _ = _is_tx_eligible_for_undo(rec)
            if eligible:
                target_rec = rec
                break
        if target_rec is None:
            if valid_records and all(
                not _is_tx_eligible_for_undo(r)[0] for r in valid_records
            ):
                # If the newest transaction is interrupted/unsafe, fail conservatively.
                newest = valid_records[0]
                _, newest_reason = _is_tx_eligible_for_undo(newest)
                code = (
                    ExitCode.SAFETY_REFUSAL
                    if "interrupted" in newest_reason or "incomplete" in newest_reason
                    else ExitCode.INPUT_ERROR
                )
                return CommandResult(
                    ctx.command_id,
                    errors=(Cause(0, 0, code, "no-eligible-transaction"),),
                    warnings=tuple(_safe_diag(w, policy) for w in warnings),
                    message=(
                        "No eligible transaction found to undo "
                        f"(latest status: {newest['status']}; {newest_reason})."
                    ),
                )
            return CommandResult(
                ctx.command_id,
                errors=(Cause(0, 0, ExitCode.INPUT_ERROR, "no-eligible-transaction"),),
                warnings=tuple(_safe_diag(w, policy) for w in warnings),
                message="No recorded transactions available to undo.",
            )

    chosen_id = str(target_rec["transaction_id"])
    eligible, elig_reason = _is_tx_eligible_for_undo(target_rec)
    if not eligible:
        err_code = (
            ExitCode.SAFETY_REFUSAL
            if "interrupted" in elig_reason or "incomplete" in elig_reason
            else ExitCode.USAGE_ERROR
        )
        return CommandResult(
            ctx.command_id,
            errors=(Cause(0, 0, err_code, elig_reason),),
            warnings=tuple(_safe_diag(w, policy) for w in warnings),
            message=(
                f"Transaction '{chosen_id}' is not eligible for automatic undo "
                f"({elig_reason})."
            ),
            summary_items=(
                ("Transaction ID", chosen_id),
                ("Status", str(target_rec["status"])),
                ("Eligibility", elig_reason),
            ),
            data=(
                ("mode", "preview" if ctx.mode != Mode.EXECUTE else "execute"),
                ("transaction_id", chosen_id),
                ("eligible", False),
                ("reason", elig_reason),
            ),
        )

    is_preview = ctx.mode == Mode.PREVIEW
    if ctx.mode == Mode.INSPECT:
        return CommandResult(
            ctx.command_id,
            errors=(Cause(0, 0, ExitCode.SAFETY_REFUSAL, "authorization-refused"),),
            message="Undo execution requires --execute or --dry-run preview.",
        )

    root_p = _validate_journal_abs_path(target_rec["root_path"], label="root_path")
    dest_p = (
        _validate_journal_abs_path(target_rec["dest_root"], label="dest_root")
        if target_rec["dest_root"] is not None
        else None
    )
    tx_recursive = bool(target_rec.get("recursive", True))
    try:
        authorize_mutation_target(
            ctx,
            root_p,
            Effect.REPLACE,
            confirmed=not is_preview,
            recursive=tx_recursive,
            recursive_write=tx_recursive,
        )
        if dest_p is not None and dest_p != root_p:
            authorize_mutation_target(
                ctx,
                dest_p,
                Effect.REPLACE,
                confirmed=not is_preview,
                recursive=tx_recursive,
                recursive_write=tx_recursive,
            )
    except KeyboardInterrupt:
        return CommandResult(
            ctx.command_id,
            interrupted=True,
            warnings=tuple(_safe_diag(w, policy) for w in warnings),
            message="Undo interrupted by user before reversal.",
        )
    except TransactionFailure as exc:
        return CommandResult(
            ctx.command_id,
            errors=(Cause(0, 0, exc.code, exc.kind),),
            warnings=tuple(_safe_diag(w, policy) for w in warnings),
            message=_safe_diag(exc.message, policy),
        )

    ops_raw = cast(list[dict[str, object]], target_rec["operations"])
    completed_ops = [op for op in ops_raw if op.get("status") == "completed"]
    reverse_steps: list[_MoveStep] = []
    reverse_op_map: dict[int, dict[str, object]] = {}
    planned_reverse_dst_keys = {
        _norm_key(Path(str(op["dst_path"]))): Path(str(op["src_path"]))
        for op in completed_ops
    }

    # Preflight every completed operation before any mutation.
    preflight_errors: list[tuple[str, str, ExitCode]] = []
    for idx, op in enumerate(completed_ops):
        cur_src = Path(str(op["dst_path"]))  # current location on disk
        orig_dst = Path(str(op["src_path"]))  # destination to restore into
        same_case = bool(op.get("same_file_case_rename", False))
        obs_list = cast(list[int], op["observed_dst_id"])
        obs_id = (obs_list[0], obs_list[1])
        exp_size = cast(int, op["src_size"])
        exp_mtime = cast(int, op["src_mtime_ns"])
        try:
            ctx.budget.checkpoint()
            facts = _check_regular_entry(
                cur_src,
                ctx,
                expected_id=obs_id,
                expected_size=exp_size,
                expected_mtime_ns=exp_mtime,
            )
            _check_destination_parent(orig_dst, ctx, expected_dev=facts.parents[-1][0])
            # Check destination collision unless case rename or vacated by undo.
            if not same_case and _norm_key(orig_dst) not in planned_reverse_dst_keys:
                try:
                    orig_dst.lstat()
                except FileNotFoundError:
                    pass
                else:
                    raise TransactionFailure(
                        ExitCode.SAFETY_REFUSAL,
                        "destination-conflict",
                        (
                            "Cannot undo into existing destination "
                            f"'{_safe_diag(str(orig_dst.name), policy)}'."
                        ),
                    )
        except KeyboardInterrupt:
            return CommandResult(
                ctx.command_id,
                interrupted=True,
                warnings=tuple(_safe_diag(w, policy) for w in warnings),
                message="Undo interrupted by user during safety preflight.",
            )
        except FileNotFoundError:
            preflight_errors.append(
                (str(op["op_id"]), "missing-recorded-destination", ExitCode.INPUT_ERROR)
            )
        except TransactionFailure as exc:
            preflight_errors.append((str(op["op_id"]), exc.kind, exc.code))
        else:
            reverse_steps.append(
                _MoveStep(
                    index=idx,
                    src=cur_src,
                    dst=orig_dst,
                    src_id=obs_id,
                    same_file_case_rename=same_case,
                )
            )
            reverse_op_map[idx] = op

    if preflight_errors:
        first_op, first_kind, _ = preflight_errors[0]
        return CommandResult(
            ctx.command_id,
            errors=tuple(
                Cause(1, i, code, kind)
                for i, (_, kind, code) in enumerate(preflight_errors)
            ),
            warnings=tuple(_safe_diag(w, policy) for w in warnings),
            message=(
                f"Refusing undo of transaction '{chosen_id}': "
                f"operation '{first_op}' failed safety check ({first_kind})."
            ),
            summary_items=(
                ("Transaction ID", chosen_id),
                ("Eligible", "False"),
                ("Blocked operations", str(len(preflight_errors))),
            ),
            data=(
                ("mode", "preview" if is_preview else "execute"),
                ("transaction_id", chosen_id),
                ("eligible", False),
                (
                    "blocked",
                    [{"op_id": o, "reason": k} for o, k, _ in preflight_errors],
                ),
            ),
        )

    undo_lines = tuple(
        f"[{op['op_id']}] UNDO "
        f"{_safe_diag(str(op.get('dst_rel', op['dst_path'])), policy)} -> "
        f"{_safe_diag(str(op.get('src_rel', op['src_path'])), policy)}"
        for op in completed_ops[:100]
    )
    if is_preview:
        return CommandResult(
            ctx.command_id,
            results=tuple(
                Outcome(
                    i,
                    _safe_diag(str(op.get("src_rel", op["src_path"])), policy),
                    "planned",
                    ("restore",),
                )
                for i, op in enumerate(completed_ops[:100])
            ),
            warnings=tuple(_safe_diag(w, policy) for w in warnings),
            preview=True,
            message=(
                f"Dry-run undo preview complete for transaction '{chosen_id}'; "
                "no files modified."
            ),
            summary_items=(
                ("Mode", "preview"),
                ("Transaction ID", chosen_id),
                ("Operations to reverse", str(len(completed_ops))),
                ("Eligible", "True"),
            ),
            sections=(("PLANNED REVERSALS", undo_lines),) if undo_lines else (),
            data=(
                ("mode", "preview"),
                ("transaction_id", chosen_id),
                ("eligible", True),
                ("planned_count", len(completed_ops)),
                ("reversed_count", 0),
                ("complete", True),
            ),
        )

    # Execute transactional reversal under exclusive lock without erasing history.
    try:
        lock = store.acquire_lock(run_id=ctx.run_id, command_id=ctx.command_id)
    except TransactionFailure as exc:
        return CommandResult(
            ctx.command_id,
            errors=(Cause(0, 0, exc.code, exc.kind),),
            message=_safe_diag(exc.message, policy),
        )

    undo_tx_id = make_transaction_id()
    reversed_count = 0
    failed_count = 0
    skipped_count = 0
    dirs_removed = 0
    interrupted = False
    causes: list[Cause] = []
    outcomes: list[Outcome] = []

    try:
        for op in ops_raw:
            if op.get("status") != "completed":
                op["undo_status"] = "skipped"
                skipped_count += 1

        schedule = _schedule_cycle_safe_moves(reverse_steps)
        staged_temps: dict[int, Path] = {}
        failed_indices: set[int] = set()

        for act in schedule:
            op_rec = reverse_op_map[act.op_index]
            if act.op_index in failed_indices:
                continue
            if act.kind == "commit_stage" and act.op_index not in staged_temps:
                continue

            try:
                ctx.budget.checkpoint()
                ctx.budget.charge("files", 1)
            except KeyboardInterrupt:
                interrupted = True
                op_rec["undo_status"] = "interrupted"
                break
            except Exception as exc:
                failed_count += 1
                failed_indices.add(act.op_index)
                op_rec["undo_status"] = "failed"
                op_rec["undo_note"] = str(exc)
                causes.append(Cause(1, act.op_index, ExitCode.SAFETY_REFUSAL, str(exc)))
                continue

            actual_src = (
                staged_temps[act.op_index] if act.kind == "commit_stage" else act.src
            )
            op_rec["undo_status"] = "executing"
            if act.kind == "stage":
                op_rec["undo_temp_path"] = str(act.dst)
            try:
                store.save_record(target_rec)
            except TransactionFailure as exc:
                failed_count += 1
                failed_indices.add(act.op_index)
                op_rec["undo_status"] = "failed"
                op_rec["undo_note"] = exc.kind
                causes.append(Cause(1, act.op_index, exc.code, exc.kind))
                break

            def _record_undo_case_tmp(
                tmp_p: Path, rec_op: dict[str, object] = op_rec
            ) -> None:
                rec_op["undo_temp_path"] = str(tmp_p)
                store.save_record(target_rec)

            try:
                _move_file_nonclobber(
                    actual_src,
                    act.dst,
                    expected_id=act.src_id,
                    same_file_case_rename=act.same_file_case_rename,
                    ctx=ctx,
                    temp_path_callback=_record_undo_case_tmp
                    if act.same_file_case_rename
                    else None,
                )
            except KeyboardInterrupt:
                interrupted = True
                op_rec["undo_status"] = "interrupted"
                break
            except TransactionFailure as exc:
                failed_count += 1
                failed_indices.add(act.op_index)
                op_rec["undo_status"] = "failed"
                op_rec["undo_note"] = exc.kind
                causes.append(Cause(1, act.op_index, exc.code, exc.kind))
                outcomes.append(
                    Outcome(
                        act.op_index,
                        _safe_diag(str(op_rec.get("src_rel", "")), policy),
                        "failed",
                    )
                )
                with contextlib.suppress(TransactionFailure):
                    store.save_record(target_rec)
                continue

            if act.kind == "stage":
                staged_temps[act.op_index] = act.dst
                op_rec["undo_temp_path"] = str(act.dst)
                with contextlib.suppress(TransactionFailure):
                    store.save_record(target_rec)
                continue

            op_rec["undo_status"] = "undone"
            op_rec.pop("undo_temp_path", None)
            reversed_count += 1
            outcomes.append(
                Outcome(
                    act.op_index,
                    _safe_diag(str(op_rec.get("src_rel", "")), policy),
                    "committed",
                    ("restore",),
                )
            )
            try:
                store.save_record(target_rec)
            except TransactionFailure as exc:
                interrupted = True
                op_rec["undo_status"] = "uncertain"
                causes.append(Cause(2, act.op_index, exc.code, exc.kind))
                break

        # Clean up ONLY empty operation-created directories owned by this transaction.
        created_dirs = cast(list[dict[str, object]], target_rec.get("created_dirs", []))
        if not interrupted and failed_count == 0:
            for d_rec in reversed(created_dirs):
                if d_rec.get("status") != "created":
                    continue
                d_path = Path(str(d_rec["path"]))
                exp_dir_id = _parse_id_pair(d_rec.get("object_id"), allow_none=True)
                try:
                    _ensure_not_protected(d_path, ctx, label="Created directory")
                    d_stat = d_path.lstat()
                    if linked(d_stat) or not stat.S_ISDIR(d_stat.st_mode):
                        d_rec["status"] = "retained"
                        continue
                    cur_id = identity(d_stat)
                    if exp_dir_id is not None and [cur_id[0], cur_id[1]] != exp_dir_id:
                        d_rec["status"] = "retained"
                        continue
                    with os.scandir(d_path) as it:
                        has_any = next(it, None) is not None
                    if has_any:
                        d_rec["status"] = "retained"
                        continue
                    os.rmdir(d_path)
                    d_rec["status"] = "removed"
                    dirs_removed += 1
                except (OSError, Refused, TransactionFailure):
                    d_rec["status"] = "retained"

        undo_status = (
            "undo_interrupted"
            if interrupted
            else (
                "undone"
                if failed_count == 0 and reversed_count == len(completed_ops)
                else ("undo_partial" if reversed_count > 0 else "undo_failed")
            )
        )
        target_rec["status"] = undo_status
        history = cast(list[dict[str, object]], target_rec.get("undo_history", []))
        history.append(
            {
                "undo_tx_id": undo_tx_id,
                "timestamp": datetime.now(UTC).isoformat(),
                "status": undo_status,
                "reversed_count": reversed_count,
                "failed_count": failed_count,
                "skipped_count": skipped_count,
                "dirs_removed": dirs_removed,
            }
        )
        try:
            store.save_record(target_rec)
        except TransactionFailure as exc:
            causes.append(Cause(2, 0, exc.code, exc.kind))
            return CommandResult(
                ctx.command_id,
                results=tuple(outcomes),
                errors=tuple(causes),
                interrupted=interrupted,
                warnings=tuple(_safe_diag(w, policy) for w in warnings),
                message=(
                    "Undo filesystem actions occurred, but updating the journal "
                    "failed; journal status may be stale."
                ),
            )

        complete = not interrupted and failed_count == 0
        msg = (
            f"Transaction '{chosen_id}' undone "
            f"({reversed_count} operation(s) restored)."
            if complete
            else f"Undo of '{chosen_id}' finished with status '{undo_status}'."
        )
        return CommandResult(
            ctx.command_id,
            results=tuple(outcomes),
            errors=tuple(causes),
            warnings=tuple(_safe_diag(w, policy) for w in warnings),
            interrupted=interrupted,
            message=_safe_diag(msg, policy),
            summary_items=(
                ("Transaction ID", chosen_id),
                ("Undo Status", undo_status),
                ("Reversed", str(reversed_count)),
                ("Failed", str(failed_count)),
                ("Directories removed", str(dirs_removed)),
                ("Complete", str(complete)),
            ),
            sections=(("REVERSED OPERATIONS", undo_lines),) if undo_lines else (),
            data=(
                ("mode", "execute"),
                ("transaction_id", chosen_id),
                ("undo_tx_id", undo_tx_id),
                ("status", undo_status),
                ("reversed_count", reversed_count),
                ("failed_count", failed_count),
                ("skipped_count", skipped_count),
                ("dirs_removed_count", dirs_removed),
                ("complete", complete),
            ),
        )
    finally:
        lock.release()
