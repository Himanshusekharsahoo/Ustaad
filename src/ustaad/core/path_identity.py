"""Lexical checks and filesystem identity evidence shared by paths and policy."""

import os
import re
import stat
from pathlib import Path

from .limits import Refused


def identity(s: os.stat_result) -> tuple[int, int]:
    if not s.st_ino:
        raise Refused("unknown identity")
    return s.st_dev, s.st_ino


def linked(s: os.stat_result) -> bool:
    return stat.S_ISLNK(s.st_mode) or bool(getattr(s, "st_file_attributes", 0) & 1024)


def local(path: Path) -> None:
    if (
        not path.is_absolute()
        or path.drive.startswith("\\")
        or ".." in path.parts
        or any(
            not name
            or "\x00" in name
            or ":" in name
            or name.endswith((" ", "."))
            or re.fullmatch(
                r"(?i:con|prn|aux|nul|conin\$|conout\$|(?:com|lpt)[1-9¹²³])",
                name.split(".")[0].rstrip(),
            )
            or any(c in '<>"|?*' or ord(c) < 32 for c in name)
            for name in path.parts[1:]
        )
    ):
        raise Refused("unsafe spelling")


def directory(path: Path) -> tuple[tuple[int, int], ...]:
    local(path)
    ids: list[tuple[int, int]] = []
    for parent in [*reversed(path.parents), path]:
        s = parent.lstat()
        if (
            linked(s)
            or not stat.S_ISDIR(s.st_mode)
            or (ids and (s.st_dev != ids[-1][0] or os.path.ismount(parent)))
        ):
            raise Refused("boundary")
        ids.append(identity(s))
    return tuple(ids)


def matches_target(target: Path, grant: Path, *, create: bool = False) -> bool:
    """Match a grant spelling. Normal path inspection and open checks still apply."""
    if str(target) == str(grant):
        return True
    # Windows Path equality only selects candidates. Case-sensitive directories
    # can contain distinct entries with equal WindowsPath values.
    if os.name != "nt" or target != grant:
        return False
    try:
        local(target)
        local(grant)
        parents = directory(target.parent)
        if parents != directory(grant.parent):
            return False
        if create:
            # A proposed name has no identity. Only its parent can vary in case.
            if target.name != grant.name:
                return False
            try:
                target.lstat()
            except FileNotFoundError:
                return True
            return False
        left, right = target.lstat(), grant.lstat()
        if linked(left) or linked(right) or identity(left) != identity(right):
            return False
        if left.st_dev != parents[-1][0]:
            return False
        if stat.S_ISDIR(left.st_mode):
            return not os.path.ismount(target) and not os.path.ismount(grant)
        return stat.S_ISREG(left.st_mode) and left.st_nlink == right.st_nlink == 1
    except (OSError, Refused):
        return False


def within_scope(target: Path, root: Path) -> bool:
    """Check the actual root component when Windows lexical containment folds case."""
    if not target.is_relative_to(root) or ".." in target.parts:
        return False
    return matches_target(Path(*target.parts[: len(root.parts)]), root)
