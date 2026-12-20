"""Local trusted trees only. Snapshots never reserve names."""

import hashlib
import os
import stat
from dataclasses import dataclass
from pathlib import Path

from . import Effect
from .contracts import ExecutionContext
from .limits import Budget, Refused
from .path_identity import directory as directory
from .path_identity import identity as identity
from .path_identity import linked as linked
from .path_identity import local as local
from .path_identity import matches_target as matches_target
from .path_identity import within_scope as within_scope
from .policy import Plan, check_effect

IGNORED = frozenset({".git", ".venv", "__pycache__", ".ustaad.toml", ".ustaad"})


@dataclass(frozen=True)
class PathFacts:
    path: Path
    parents: tuple[tuple[int, int], ...]
    object_id: tuple[int, int] | None
    size: int = 0
    mtime: int = 0
    mode: int = 0
    digest: bytes | None = None


def _protected(path: Path) -> bool:
    roots = [
        Path(x)
        for x in (
            "/etc",
            "/usr",
            "/bin",
            "/sbin",
            "/dev",
            "/proc",
            "/sys",
            "/boot",
            "/System",
            "/Applications",
        )
    ]
    roots.extend(
        Path(os.environ[x])
        for x in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData")
        if x in os.environ
    )
    return any(path.is_relative_to(x) for x in roots) or any(
        x.casefold() in IGNORED for x in path.parts
    )


def is_protected_path(path: Path) -> bool:
    """Return True if path targets a protected OS or repository-internal location."""
    return _protected(path)


def inspect_path(
    root: Path,
    path: Path,
    budget: Budget,
    *,
    missing: bool = False,
    content: bool = False,
    charge_budget: bool = True,
) -> PathFacts:
    budget.checkpoint()
    local(root)
    if not path.is_absolute() and path.anchor:
        raise Refused("ambiguous path")
    path = root / path
    local(path)
    if (
        root == root.parent
        or root == Path.home()
        or path == root
        or not within_scope(path, root)
        or _protected(path)
    ):
        raise Refused("protected")
    parents = directory(path.parent)
    try:
        s = path.lstat()
    except FileNotFoundError:
        if missing:
            return PathFacts(path, parents, None)
        raise
    if (
        linked(s)
        or not stat.S_ISREG(s.st_mode)
        or s.st_nlink != 1
        or s.st_dev != parents[-1][0]
    ):
        raise Refused("unsupported file")
    digest = None
    if content:
        h = hashlib.sha256()
        with path.open("rb") as file:
            if identity(os.fstat(file.fileno())) != identity(s):
                raise Refused("changed")
            while chunk := file.read(65536):
                if charge_budget:
                    budget.charge("input_bytes", len(chunk))
                else:
                    budget.checkpoint()
                h.update(chunk)
        after = path.lstat()
        if (
            identity(after) != identity(s)
            or after.st_mtime_ns != s.st_mtime_ns
            or after.st_size != s.st_size
            or linked(after)
            or after.st_nlink != 1
        ):
            raise Refused("changed")
        digest = h.digest()
    return PathFacts(
        path, parents, identity(s), s.st_size, s.st_mtime_ns, s.st_mode, digest
    )


def walk_read(
    ctx: ExecutionContext, plan: Plan, excluded: tuple[Path, ...] = ()
) -> tuple[Path, ...]:
    if plan.effect != Effect.READ:
        raise Refused("read only")
    check_effect(ctx, plan)
    root = plan.target
    directory(root)
    if root == root.parent or root == Path.home() or _protected(root):
        raise Refused("root")
    extra = dict(ctx.config).get("traversal.exclude", ())
    if isinstance(extra, tuple):
        excluded += extra
    found: list[Path] = []

    def walk(folder: Path, depth: int) -> None:
        ctx.budget.charge("depth", depth)
        directory(folder)
        with os.scandir(folder) as stream:
            for row in stream:
                entry = Path(row.path)
                ctx.budget.charge("files", 1)
                if (
                    entry.name.casefold() in IGNORED
                    or entry in excluded
                    or entry.name.endswith((".tmp", ".bak"))
                ):
                    continue
                s = entry.lstat()
                if linked(s):
                    continue
                if stat.S_ISDIR(s.st_mode):
                    if plan.recursive:
                        walk(entry, depth + 1)
                elif stat.S_ISREG(s.st_mode):
                    inspect_path(root, entry, ctx.budget)
                    found.append(entry)

    walk(root, 0)
    return tuple(sorted(found, key=lambda p: p.relative_to(root).as_posix()))


def conflict(facts: PathFacts, planned: set[str]) -> bool:
    return facts.object_id is not None or str(facts.path).casefold() in planned


def plan_tree(paths: tuple[PathFacts, ...]) -> None:
    planned: set[str] = set()
    for facts in paths:
        if conflict(facts, planned):
            raise Refused("collision")
        planned.add(str(facts.path).casefold())
