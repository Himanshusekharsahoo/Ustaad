from pathlib import Path

import pytest

from ustaad.core import Effect
from ustaad.core.contracts import ExecutionContext, Grants
from ustaad.core.limits import Budget, Refused
from ustaad.core.paths import inspect_path, plan_tree, walk_read
from ustaad.core.policy import Plan


def test_tree(tmp_path: Path):
    b = Budget()
    a = tmp_path / "a"
    f = inspect_path(tmp_path, a, b, missing=True)
    with pytest.raises(Refused):
        plan_tree((f, f))
    with pytest.raises(FileNotFoundError):
        inspect_path(tmp_path, a, b)
    a.write_bytes(b"abc")
    old = inspect_path(tmp_path, a, b, content=True)
    second = tmp_path / "second"
    try:
        second.hardlink_to(a)
    except PermissionError:
        pytest.skip("hard links unavailable in this execution environment")
    with pytest.raises(Refused):
        inspect_path(tmp_path, a, b)
    second.unlink()
    second.write_bytes(b"abc")
    second.replace(a)
    new = inspect_path(tmp_path, a, b, content=True)
    assert old.digest == new.digest and old.object_id != new.object_id
    for name in ("../a", "a:x", "NUL.txt", ".git/config", "a."):
        with pytest.raises(Refused):
            inspect_path(tmp_path, Path(name), b)
    for folder in ("dir", ".git"):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "b").touch()
    ctx = ExecutionContext(
        "test",
        tmp_path,
        tmp_path,
        grants=Grants(frozenset({Effect.READ}), frozenset({tmp_path}), True),
    )
    assert walk_read(ctx, Plan(Effect.READ, tmp_path, recursive=True)) == (
        a,
        tmp_path / "dir/b",
    )
    assert walk_read(ctx, Plan(Effect.READ, tmp_path)) == (a,)


def test_symlink(tmp_path: Path):
    p = tmp_path / "link"
    try:
        p.symlink_to(tmp_path, target_is_directory=True)
    except OSError:
        pytest.skip("link creation unavailable")
    with pytest.raises(Refused):
        inspect_path(tmp_path, p / "a", Budget())


def test_walk_boundaries(tmp_path: Path):
    import os

    from ustaad.core.paths import identity

    with pytest.raises(Refused):
        identity(os.stat_result((0,) * 10))
    plan_tree(())
    link = tmp_path / "link"
    link.symlink_to(tmp_path, target_is_directory=True)
    for root in (tmp_path, tmp_path / ".git"):
        if root != tmp_path:
            root.mkdir()
        ctx = ExecutionContext(
            "test",
            root,
            root,
            grants=Grants(frozenset(Effect), frozenset({root}), True),
        )
        with pytest.raises(Refused):
            walk_read(ctx, Plan(Effect.CREATE, root))
        plan = Plan(Effect.READ, root, recursive=True)
        if root == tmp_path:
            assert not walk_read(ctx, plan)
        else:
            with pytest.raises(Refused):
                walk_read(ctx, plan)


def test_changed_during_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import os

    f = tmp_path / "a"
    f.write_bytes(b"first")
    other = tmp_path / "other"
    other.write_bytes(b"other")
    with monkeypatch.context() as m:

        def wrong(fd: int) -> os.stat_result:
            return other.stat()

        m.setattr(os, "fstat", wrong)
        with pytest.raises(Refused):
            inspect_path(tmp_path, f, Budget(), content=True)
    original = Path.lstat
    calls = 0

    def race(p: Path) -> os.stat_result:
        nonlocal calls
        if p == f:
            calls += 1
            if calls == 2:
                return original(other)
        return original(p)

    monkeypatch.setattr(Path, "lstat", race)
    with pytest.raises(Refused):
        inspect_path(tmp_path, f, Budget(), content=True)


def test_junction(tmp_path: Path):
    import sys
    from importlib import import_module

    if sys.platform != "win32":
        pytest.skip("requires Windows junction")
    dest = tmp_path / "dest"
    dest.mkdir()
    link = tmp_path / "junction"
    try:
        import_module("_winapi").CreateJunction(str(dest), str(link))
    except PermissionError:
        pytest.skip("junction creation unavailable in this execution environment")
    try:
        with pytest.raises(Refused):
            inspect_path(tmp_path, link / "a", Budget(), missing=True)
    finally:
        link.rmdir()


def test_boundaries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import os

    b = Budget()
    for root in (Path.home(), Path(tmp_path.anchor)):
        with pytest.raises(Refused):
            inspect_path(root, Path("test"), b, missing=True)
    child = tmp_path / "mnt"
    child.mkdir()
    with monkeypatch.context() as m:

        def mount(p: Path) -> bool:
            return p == child

        m.setattr(os.path, "ismount", mount)
        with pytest.raises(Refused):
            inspect_path(tmp_path, child / "a", b, missing=True)
    if os.name == "nt":
        for raw in (
            r"\\server\share\file",
            r"\\?\C:\file",
            r"\\.\NUL",
            "aux.txt",
            "COM1",
            "a:stream",
            r"C:relative",
            r"\rooted",
            "LPT1.abc",
            "x.",
            "x ",
        ):
            with pytest.raises(Refused):
                inspect_path(tmp_path, Path(raw), b, missing=True)
    else:
        pipe = tmp_path / "fifo"
        os.mkfifo(pipe)
        with pytest.raises(Refused):
            inspect_path(tmp_path, pipe, b)
    with pytest.raises(Refused):
        plan_tree(
            tuple(
                inspect_path(tmp_path, Path(n), b, missing=True)
                for n in ("Name", "name")
            )
        )


def test_walk_cancellation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import os

    for i in range(4):
        (tmp_path / str(i)).touch()
    ctx = ExecutionContext(
        "a",
        tmp_path,
        tmp_path,
        grants=Grants(frozenset({Effect.READ}), frozenset({tmp_path})),
    )
    original = Path.lstat

    def interrupt(p: Path) -> os.stat_result:
        if Path(p).parent == tmp_path:
            ctx.budget.cancel.set()
        return original(p)

    with monkeypatch.context() as m, pytest.raises(KeyboardInterrupt):
        m.setattr(Path, "lstat", interrupt)
        walk_read(ctx, Plan(Effect.READ, tmp_path))


@pytest.mark.skipif(__import__("os").name == "nt", reason="POSIX mode bits required")
def test_denied_posix(tmp_path: Path):
    import os

    if os.stat(tmp_path).st_uid == 0:
        pytest.skip("requires unprivileged process")
    ctx = ExecutionContext(
        "read",
        tmp_path,
        tmp_path,
        grants=Grants(frozenset({Effect.READ}), frozenset({tmp_path})),
    )
    tmp_path.chmod(0)
    try:
        with pytest.raises(PermissionError):
            walk_read(ctx, Plan(Effect.READ, tmp_path))
    finally:
        tmp_path.chmod(0o700)
