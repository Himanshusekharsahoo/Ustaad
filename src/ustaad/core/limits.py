"""Invocation-local cooperative limits."""

from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from threading import Event
from time import monotonic
from types import MappingProxyType
from typing import ClassVar


class Refused(Exception):
    """A policy limit or safety precondition failed."""


@dataclass(frozen=True)
class Limits:
    input_bytes: int = 67108864
    files: int = 10000
    depth: int = 32
    output_bytes: int = 4194304
    findings: int = 1000
    child_bytes: int = 1048576
    deadline_ms: int = 30000
    temporary_bytes: int = 67108864
    caps: ClassVar[Mapping[str, int]] = MappingProxyType(
        dict(
            input_bytes=1073741824,
            files=100000,
            depth=128,
            output_bytes=67108864,
            findings=10000,
            child_bytes=8388608,
            deadline_ms=300000,
            temporary_bytes=1073741824,
        )
    )

    def __post_init__(self):
        for f in fields(self):
            n = getattr(self, f.name)
            if type(n) is not int or not 0 < n <= self.caps[f.name]:
                raise ValueError(f.name)


CancelToken = Event


@dataclass
class Budget:
    """Share one budget across synchronous stages and children."""

    limits: Limits = Limits()
    cancel: CancelToken = field(default_factory=CancelToken)
    started: float = field(default_factory=monotonic, init=False)
    _used: dict[str, int] = field(default_factory=dict[str, int], init=False)

    def checkpoint(self) -> None:
        if self.cancel.is_set():
            raise KeyboardInterrupt
        if (monotonic() - self.started) * 1000 >= self.limits.deadline_ms:
            raise Refused("deadline")

    def charge(self, key: str, n: int) -> None:
        self.checkpoint()
        if (
            key not in Limits.caps
            or key == "deadline_ms"
            or type(n) is not int
            or n < 0
        ):
            raise ValueError(key)
        total = n if key == "depth" else self._used.get(key, 0) + n
        if total > getattr(self.limits, key):
            raise Refused(key)
        self._used[key] = total

    def used(self, key: str) -> int:
        """Return cumulative units charged so far for ``key``."""
        return self._used.get(key, 0)


def checkpoint(budget: Budget) -> None:
    budget.checkpoint()
