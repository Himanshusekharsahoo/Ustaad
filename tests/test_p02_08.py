from pathlib import Path

import pytest

from ustaad.core import Effect, Mode
from ustaad.core.contracts import ExecutionContext, Grants
from ustaad.core.files import create_new, replace_selected
from ustaad.core.paths import inspect_path
from ustaad.core.policy import Permit, Plan, authorize
from ustaad.core.reporting import resolve_exit


def issue(path: Path, e: Effect, backup: bool = False) -> Permit:
    ctx = ExecutionContext(
        "fixture",
        path.parent,
        path.parent,
        Mode.EXECUTE,
        Grants(frozenset({e}), frozenset({path})),
    )
    p = authorize(ctx, Plan(e, path, True, backup=backup))
    assert p
    return p


def test_create(tmp_path: Path):
    path = tmp_path / "file.txt"

    def permit() -> Permit:
        return issue(path, Effect.CREATE)

    old = inspect_path(tmp_path, path, permit().context.budget, missing=True)
    assert resolve_exit(create_new(permit(), old, b"a")) == 4
    assert resolve_exit(create_new(permit(), old, b"a", private=True)) == 0
    assert resolve_exit(create_new(permit(), old, b"b", private=True)) == 4
    assert create_new(permit(), old, b"b", private=True, conflict="skip").skipped
    assert (
        resolve_exit(create_new(permit(), old, b"b", private=True, conflict="rename"))
        == 0
    )
    assert (
        path.read_bytes() == b"a" and (tmp_path / "file (1).txt").read_bytes() == b"b"
    )


def test_replace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    path = tmp_path / "file"
    path.write_bytes(b"old")

    def run(backup: bool = False, valid: bool = True, allowed: bool = True) -> int:
        permit = issue(path, Effect.REPLACE, backup)
        old = inspect_path(tmp_path, path, permit.context.budget, content=True)
        return resolve_exit(
            replace_selected(
                permit,
                old,
                b"new",
                lambda _: valid,
                private=True,
                access=lambda a, b: allowed and a.stat().st_mode == b.stat().st_mode,
            )
        )

    path.chmod(0o600)
    assert run(valid=False) == 1
    assert run(allowed=False) == 4
    assert list(tmp_path.iterdir()) == [path]
    assert run(True) == 0
    assert (
        path.read_bytes() == b"new" and (tmp_path / "file.bak").read_bytes() == b"old"
    )
    assert run(True) == 4
    (tmp_path / "file.bak").unlink()

    def fail(*args: object) -> None:
        raise PermissionError

    monkeypatch.setattr("ustaad.core.files.os.replace", fail)
    assert run() == 3
    assert run(True) == 6
    assert not list(tmp_path.glob("*.tmp"))


@pytest.mark.parametrize(
    "event,expected",
    [
        ("cancel", 130),
        ("failure", 5),
        ("changed", 4),
        ("stage", 4),
        ("backup", 4),
        ("late", 6),
        ("replaced", 6),
        ("substitution", 6),
        ("cancel-cleanup", 130),
        ("temp", 3),
        ("full", 3),
        ("residue", 6),
        ("vanished", 4),
    ],
)
def test_faults(
    tmp_path: Path, event: str, expected: int, monkeypatch: pytest.MonkeyPatch
):
    import os

    path = tmp_path / "input"
    path.write_bytes(b"before")
    permit = issue(path, Effect.REPLACE, event in {"changed", "backup", "late"})
    old = inspect_path(tmp_path, path, permit.context.budget, content=True)

    def validate(data: bytes) -> bool:
        if event == "cancel":
            raise KeyboardInterrupt
        if event == "failure":
            raise RuntimeError
        if event == "changed":
            path.write_bytes(b"other")
        return bool(data)

    def check(a: Path, b: Path) -> bool:
        if event == "stage":
            b.write_bytes(b"tamper")
        if b.suffix == ".bak":
            if event == "late":
                a.write_bytes(b"replacement")
            if event == "backup":
                return False
        if event == "substitution":
            b.rename(tmp_path / "moved")
            b.write_bytes(b"unrelated")
            return False
        return True

    def deny(*args: object) -> None:
        raise PermissionError

    def cancel(*args: object) -> None:
        raise KeyboardInterrupt

    if event == "vanished":
        path.unlink()
    if event == "temp":
        monkeypatch.setattr(os, "open", deny)
    if event in {"full", "residue", "cancel-cleanup"}:
        monkeypatch.setattr(os, "fsync", deny)
    if event in {"residue", "cancel-cleanup"}:
        monkeypatch.setattr(Path, "unlink", deny if event == "residue" else cancel)
    if event == "replaced":
        original = os.replace

        def changed(a: Path, b: Path) -> None:
            original(a, b)
            b.write_bytes(b"changed")

        monkeypatch.setattr(os, "replace", changed)
    result = replace_selected(
        permit, old, b"after", validate, access=check, private=True
    )
    assert resolve_exit(result) == expected
    if event == "late":
        assert path.read_bytes() == b"replacement"
        assert (tmp_path / "input.bak").read_bytes() == b"before"
    if event == "substitution":
        assert next(tmp_path.glob("*.tmp")).read_bytes() == b"unrelated"
    if event in {"temp", "full", "failure", "cancel", "stage", "backup"}:
        assert list(tmp_path.iterdir()) == [path] and path.read_bytes() == b"before"
    if event in {"cancel-cleanup", "residue"}:
        assert "residue-uncertain" in result.results[0].effects


def test_windows_lock(tmp_path: Path):
    import sys

    if sys.platform != "win32":
        pytest.skip("Windows delete sharing")
    p = tmp_path / "locked"
    p.write_bytes(b"before")
    permit = issue(p, Effect.REPLACE)
    old = inspect_path(tmp_path, p, permit.context.budget, content=True)
    with p.open("rb"):
        r = replace_selected(
            permit, old, b"after", bool, private=True, access=lambda a, b: True
        )
    assert resolve_exit(r) == 3
    assert p.read_bytes() == b"before" and list(tmp_path.iterdir()) == [p]


def test_parent_changed(tmp_path: Path):
    folder = tmp_path / "folder"
    folder.mkdir()
    f = folder / "out"
    permit = issue(f, Effect.CREATE)
    old = inspect_path(folder, f, permit.context.budget, missing=True)
    folder.rename(tmp_path / "original")
    folder.mkdir()
    assert resolve_exit(create_new(permit, old, b"1", private=True)) == 4
    assert not f.exists()


def test_corruption(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import os

    f = tmp_path / "out"
    permit = issue(f, Effect.CREATE)
    old = inspect_path(tmp_path, f, permit.context.budget, missing=True)

    def corrupt(fd: int) -> None:
        os.write(fd, b"corrupt")

    monkeypatch.setattr(os, "fsync", corrupt)
    assert resolve_exit(create_new(permit, old, b"data", private=True)) == 4
    assert not f.exists()


def test_changed_backup_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from io import BytesIO
    from typing import BinaryIO

    f = tmp_path / "item"
    f.write_bytes(b"initial")
    permit = issue(f, Effect.REPLACE, True)
    old = inspect_path(tmp_path, f, permit.context.budget, content=True)
    original = Path.open
    reads = 0

    def race(path: Path, mode: str) -> BinaryIO:
        assert mode == "rb"
        nonlocal reads
        if path == f:
            reads += 1
            if reads == 3:
                return BytesIO(b"intervening")
        return original(path, "rb")

    monkeypatch.setattr(Path, "open", race)
    result = replace_selected(
        permit, old, b"new", bool, private=True, access=lambda a, b: True
    )
    assert resolve_exit(result) == 4
    assert f.read_bytes() == b"initial" and list(tmp_path.iterdir()) == [f]


def test_conflict_revalidation(tmp_path: Path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    path = tmp_path / "result.txt"
    a = issue(path, Effect.CREATE)
    planned = inspect_path(tmp_path, path, a.context.budget, missing=True)
    path.write_bytes(b"sentinel")
    existed = inspect_path(tmp_path, path, a.context.budget)
    path.unlink()
    assert resolve_exit(create_new(a, existed, b"bad", private=True)) == 4
    assert not path.exists()
    path.write_bytes(b"sentinel")
    barrier = Barrier(2)

    def worker(payload: bytes) -> int:
        permit = issue(path, Effect.CREATE)
        barrier.wait(timeout=10)
        return resolve_exit(
            create_new(permit, planned, payload, private=True, conflict="rename")
        )

    with ThreadPoolExecutor(2) as pool:
        assert list(pool.map(worker, [b"first", b"second"])) == [0, 0]
    assert path.read_bytes() == b"sentinel"
    assert {(tmp_path / f"result ({n}).txt").read_bytes() for n in [1, 2]} == {
        b"first",
        b"second",
    }


@pytest.mark.parametrize(
    "fault", ["space", "short", "residue", "substitute", "interrupt"]
)
def test_incomplete_exclusive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str
):
    import os
    from io import BufferedWriter, FileIO
    from typing import BinaryIO

    path = tmp_path / "output"
    permit = issue(path, Effect.CREATE)
    prior = inspect_path(tmp_path, path, permit.context.budget, missing=True)

    class Partial(BufferedWriter):
        def write(self, buffer: object, /) -> int:
            super().write(b"part")
            self.flush()
            if fault == "space":
                raise OSError(28, "full")
            return 4

    def open_partial(fd: int, mode: str) -> BinaryIO:
        return Partial(FileIO(fd, mode))

    monkeypatch.setattr(os, "fdopen", open_partial)
    orig = Path.lstat

    def swapped(p: Path) -> os.stat_result:
        if p == path and path.exists():
            path.rename(tmp_path / "lost")
            path.write_bytes(b"other")
        return orig(p)

    def deny(p: Path) -> None:
        if fault == "interrupt":
            raise KeyboardInterrupt
        raise PermissionError

    if fault == "substitute":
        monkeypatch.setattr(Path, "lstat", swapped)
    if fault in {"residue", "interrupt"}:
        monkeypatch.setattr(Path, "unlink", deny)
    result = create_new(permit, prior, b"complete", private=True)
    if fault in {"space", "short"}:
        assert resolve_exit(result) == 3 and not path.exists()
    else:
        assert resolve_exit(result) == (130 if fault == "interrupt" else 6)
        assert len(result.errors) == 2 and result.results[0].effects
        assert path.read_bytes() == (b"other" if fault == "substitute" else b"part")


@pytest.mark.parametrize(
    "case,expected",
    [("protected", 4), ("permission", 3), ("changed", 4), ("cancel", 130)],
)
def test_backup_guards(
    case: str, expected: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import os
    from dataclasses import replace

    target = tmp_path / "a.txt"
    backup = tmp_path / "a.txt.bak"
    target.write_bytes(b"original")
    p = issue(target, Effect.REPLACE, True)
    if case == "protected":
        p = replace(p, context=replace(p.context, protected=(backup,)))
    old = inspect_path(tmp_path, target, p.context.budget, content=True)
    original = os.open

    def no_backup(path: Path, flags: int, mode: int) -> int:
        if path == backup:
            raise PermissionError
        return original(path, flags, mode)

    def verify(a: Path, b: Path) -> bool:
        if case == "changed" and b == backup:
            backup.write_bytes(b"changed")
        if case == "cancel":
            p.context.budget.cancel.set()
        return True

    with monkeypatch.context() as m:
        if case == "permission":
            m.setattr(os, "open", no_backup)
        result = replace_selected(p, old, b"new", bool, private=True, access=verify)
    assert resolve_exit(result) == expected
    assert target.read_bytes() == b"original" and list(tmp_path.iterdir()) == [target]


def test_parent_link_after_plan(tmp_path: Path):
    path = tmp_path / "root"
    path.mkdir()
    target = path / "out"
    perm = issue(target, Effect.CREATE)
    old = inspect_path(path, target, perm.context.budget, missing=True)
    path.rename(tmp_path / "moved")
    path.symlink_to(tmp_path / "moved", target_is_directory=True)
    assert resolve_exit(create_new(perm, old, b"bad", private=True)) == 4
    assert not target.exists()


def test_cancel_after_commit(tmp_path: Path):
    from dataclasses import replace

    from ustaad.core.contracts import CommandResult

    first = tmp_path / "first"
    second = tmp_path / "second"
    one = issue(first, Effect.CREATE)
    facts = inspect_path(tmp_path, first, one.context.budget, missing=True)
    result = create_new(one, facts, b"complete", private=True)
    assert resolve_exit(result) == 0
    two = issue(second, Effect.CREATE)
    pending = inspect_path(tmp_path, second, two.context.budget, missing=True)
    two = replace(two, context=replace(two.context, budget=one.context.budget))
    one.context.budget.cancel.set()
    last = create_new(two, pending, b"stopped", private=True)
    combined = CommandResult(
        results=result.results + last.results, interrupted=last.interrupted
    )
    assert resolve_exit(combined) == 130 and combined.results[0].effects
    assert first.read_bytes() == b"complete" and not second.exists()
