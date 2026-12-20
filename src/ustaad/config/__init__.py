"""Strict five-layer configuration with read-only platform discovery."""

import os
import stat
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from ustaad.core.limits import Limits, Refused
from ustaad.core.paths import directory, identity, linked, local

type_value = str | bool | int | tuple[Path, ...]


@dataclass(frozen=True)
class Origin:
    layer: str
    source: Path


@dataclass(frozen=True)
class Config:
    values: tuple[tuple[str, type_value], ...]
    origins: tuple[tuple[str, tuple[Origin, ...]], ...]


def locations() -> tuple[Path, Path]:
    """Compute local user locations lazily. Never create them."""
    from platformdirs import PlatformDirs

    dirs = PlatformDirs(
        "ustaad",
        appauthor=False,
        version=None,
        roaming=False,
        multipath=False,
        opinion=True,
        ensure_exists=False,
    )
    config = dirs.user_config_path / "config.toml"
    state = dirs.user_state_path / "state"
    local(config)
    local(state)
    return config, state


def discover(cwd: Path, boundary: Path | None = None) -> Path | None:
    local(cwd)
    if boundary and not cwd.is_relative_to(boundary):
        raise Refused("discovery boundary")
    candidates: list[Path] = []
    here = cwd
    for _ in range(8):
        if here == here.parent or here == Path.home():
            break
        directory(here)
        candidates.append(here / ".ustaad.toml")
        for marker in (here / ".git", here / "pyproject.toml"):
            try:
                s = marker.lstat()
            except FileNotFoundError:
                continue
            if linked(s):
                raise Refused("marker")
            for file in candidates:
                try:
                    file.lstat()
                except FileNotFoundError:
                    continue
                return file
            return None
        if here == boundary:
            break
        here = here.parent
    return None


def load(file: Path) -> dict[str, object]:
    local(file)
    directory(file.parent)
    s = file.lstat()
    if linked(s):
        raise Refused("linked")
    if not stat.S_ISREG(s.st_mode):
        raise OSError("config kind")
    if s.st_nlink != 1:
        raise Refused("linked")
    with file.open("rb") as stream:
        if identity(os.fstat(stream.fileno())) != identity(s):
            raise OSError("changed")
        data = stream.read(65537)
    if len(data) > 65536:
        raise Refused("config cap")
    after = file.lstat()
    if identity(after) != identity(s) or after.st_mtime_ns != s.st_mtime_ns:
        raise OSError("changed")
    try:
        return tomllib.loads(data.decode("utf8"))
    except RecursionError as exc:
        raise ValueError("configuration nesting") from exc


def _value(key: str, v: object, base: Path) -> type_value:
    if key == "output.format" and isinstance(v, str) and v in ("json", "human"):
        return v
    if key == "output.color" and isinstance(v, str) and v in ("auto", "never"):
        return v
    if key == "output.quiet" and isinstance(v, bool):
        return v
    if key == "traversal.exclude" and isinstance(v, list):
        result: list[Path] = []
        for item in cast(list[object], v):
            if (
                not isinstance(item, str)
                or not Path(item).parts
                or Path(item).anchor
                or any(c in item for c in "*?[]:")
            ):
                raise ValueError(key)
            local(base / item)
            result.append(base / item)
        return tuple(result)
    if (
        key.startswith("limits.")
        and type(v) is int
        and 0 < v <= Limits.caps.get(key[7:], 0)
    ):
        return v
    raise ValueError(key)


def merge(
    cwd: Path,
    *,
    user: Path | None = None,
    boundary: Path | None = None,
    explicit: Path | None = None,
    cli: dict[str, object] | None = None,
) -> Config:
    """Pass only explicitly supplied CLI values, grouped by table."""
    defaults: dict[str, type_value] = {
        "output.format": "human",
        "output.color": "auto",
        "output.quiet": False,
        "traversal.exclude": (),
    }
    for name in Limits.caps:
        defaults["limits." + name] = getattr(Limits(), name)
    origins = {k: [Origin("default", cwd)] for k in defaults}
    cache: dict[Path, dict[str, object]] = {}
    forbidden = {
        "apply",
        "execute_command",
        "allow_recursive",
        "disable_safety",
        "executable",
        "command",
        "allow_write",
        "mutation",
        "write",
        "protected_paths",
        "ignore_safety",
        "allow_subprocess",
        "unsafe",
        "allow_network",
        "allow_mutation",
        "in_place",
        "yes",
        "execute",
        "backup",
        "recursive",
        "shell",
        "safety",
        "network",
        "authorization",
        "allow_unsafe",
    }
    for layer, file in [
        ("user", user),
        ("project", discover(cwd, boundary)),
        ("explicit", explicit),
        ("cli", None),
    ]:
        data: dict[str, object]
        base = cwd
        if layer == "cli":
            data = cli or {}
        elif file is not None:
            if not file.is_absolute() and file.anchor:
                raise Refused("ambiguous path")
            file = cwd / file
            base = file.parent
            try:
                if file not in cache:
                    cache[file] = load(file)
                data = cache[file]
            except FileNotFoundError:
                if layer == "user":
                    continue
                raise
        else:
            continue
        for table, items in data.items():
            if table.replace("-", "_") in forbidden:
                raise Refused("authority")
            if table not in ("output", "limits", "traversal") or not isinstance(
                items, dict
            ):
                raise ValueError("table")
            for leaf, val in cast(dict[str, object], items).items():
                if leaf.replace("-", "_") in forbidden:
                    raise Refused("authority")
                key = table + "." + leaf
                defaults[key] = _value(key, val, base)
                origins[key].append(Origin(layer, file or cwd))
    return Config(
        tuple(sorted(defaults.items())),
        tuple((k, tuple(v)) for k, v in origins.items()),
    )
