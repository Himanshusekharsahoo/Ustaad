from pathlib import Path

import pytest

from ustaad.config import discover, merge
from ustaad.core.limits import Refused


def test_config(tmp_path: Path):
    sub = tmp_path / "sub"
    sub.mkdir()
    (tmp_path / "pyproject.toml").touch()
    p = tmp_path / ".ustaad.toml"
    p.write_text('output.format="json"\noutput.quiet=true')
    user = tmp_path / "user"
    user.write_text('output.color="never"\nlimits.files=2')
    exp = sub / "explicit"
    exp.write_text('traversal.exclude=["cache"]')
    c = merge(
        sub, user=user, explicit=Path("explicit"), cli={"output": {"quiet": False}}
    )
    values = dict(c.values)
    assert values["output.quiet"] is False and values["output.format"] == "json"
    assert values["output.color"] == "never" and values["limits.files"] == 2
    assert values["traversal.exclude"] == (sub / "cache",)
    assert dict(c.origins)["output.quiet"][-1].layer == "cli"
    for bad in (
        "[",
        "bad=1",
        'output.format="a"',
        "limits.files=true",
        "limits.files=0",
        "limits.files=100001",
        'traversal.exclude=["*"]',
    ):
        user.write_text(bad)
        with pytest.raises(ValueError):
            merge(sub, user=user)
    for bad in ("apply=true", "limits.allow_network=true", "x" * 65537):
        user.write_text(bad)
        with pytest.raises(Refused):
            merge(sub, user=user)
    user.unlink()
    with pytest.raises(FileNotFoundError):
        merge(sub, user=user, explicit=user)
    p.unlink()
    assert discover(sub) is None
    assert not user.exists()


def test_boundaries(tmp_path: Path):
    path = tmp_path
    for _ in range(8):
        path = path / "nested"
        path.mkdir()
    (tmp_path / ".git").mkdir()
    (tmp_path / ".ustaad.toml").touch()
    assert discover(path.parent) == tmp_path / ".ustaad.toml"
    assert discover(path) is None
    with pytest.raises(OSError):
        merge(path, explicit=path)
    with pytest.raises(Refused):
        merge(path, explicit=tmp_path / ".ustaad.toml", cli={"output": {"yes": True}})
    marker = path / ".git"
    marker.symlink_to(tmp_path / ".git", target_is_directory=True)
    with pytest.raises(Refused):
        discover(path)
    marker.unlink()
    unsafe = path / "settings"
    unsafe.symlink_to(tmp_path / ".ustaad.toml")
    with pytest.raises(Refused):
        merge(path, explicit=unsafe)
    unsafe.unlink()
    unsafe.write_text("output.quiet=true")
    assert dict(merge(path, user=unsafe, explicit=unsafe).values)["output.quiet"]


def test_config_changed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import os

    from ustaad.config import load

    p = tmp_path / "config"
    p.touch()
    with monkeypatch.context() as m:

        def wrong(fd: int) -> os.stat_result:
            return tmp_path.stat()

        m.setattr(os, "fstat", wrong)
        with pytest.raises(OSError):
            load(p)
    original = Path.lstat
    hits = 0

    def switched(path: Path) -> os.stat_result:
        nonlocal hits
        if path == p:
            hits += 1
            if hits > 1:
                return original(tmp_path)
        return original(path)

    monkeypatch.setattr(Path, "lstat", switched)
    with pytest.raises(OSError):
        load(p)


def test_discovery_stops(tmp_path: Path):
    import os

    assert discover(tmp_path, boundary=tmp_path) is None
    assert discover(Path.home()) is None
    with pytest.raises(Refused):
        discover(tmp_path, boundary=tmp_path / "other")
    if os.name == "nt":
        with pytest.raises(Refused):
            merge(tmp_path, explicit=Path("C:relative"))
    file = tmp_path / "deep"
    file.write_text("x=" + "[" * 1800 + "]" * 1800)
    with pytest.raises(ValueError):
        merge(tmp_path, explicit=file)


def test_config_read_cap(tmp_path: Path):
    from ustaad.config import load

    file = tmp_path / "bounded"
    file.write_bytes(b"#" + b"x" * 65535)
    assert load(file) == {}
    file.write_bytes(b"#" + b"x" * 65536)
    with pytest.raises(Refused):
        load(file)
