"""Invocation records shared by dispatch, policy and reporting."""

from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal
from uuid import uuid4

from . import Effect, IssueKind, Mode
from .limits import Budget, Refused
from .protection import RedactionPolicy


@dataclass(frozen=True)
class Grants:
    effects: frozenset[Effect] = frozenset()
    targets: frozenset[Path] = frozenset()
    recursive: bool = False

    def __post_init__(self) -> None:
        if (
            type(self.recursive) is not bool
            or any(type(e) is not Effect for e in self.effects)
            or any(not p.is_absolute() for p in self.targets)
        ):
            raise ValueError("invalid grants")
        object.__setattr__(self, "effects", frozenset(self.effects))
        object.__setattr__(self, "targets", frozenset(self.targets))


@dataclass(frozen=True)
class ExecutionContext:
    command_id: str
    root: Path
    cwd: Path
    mode: Mode = Mode.INSPECT
    grants: Grants = Grants()
    budget: Budget = field(default_factory=Budget)
    run_id: str = field(default_factory=lambda: uuid4().hex)
    format: Literal["human", "json", "raw"] = "human"
    quiet: bool = False
    color: bool = False
    config: tuple[tuple[str, str | int | bool | tuple[Path, ...]], ...] = ()
    origins: tuple[tuple[str, tuple[tuple[str, Path], ...]], ...] = ()
    protected: tuple[Path, ...] = ()
    diagnostics: RedactionPolicy = field(default_factory=RedactionPolicy)

    def __post_init__(self):
        if (
            not self.command_id
            or not self.root.is_absolute()
            or not self.cwd.is_absolute()
            or type(self.mode) is not Mode
        ):
            raise ValueError("context")

    def child(self, command_id: str, grants: Grants) -> "ExecutionContext":
        if (
            not grants.effects <= self.grants.effects
            or not grants.targets <= self.grants.targets
            or (grants.recursive and not self.grants.recursive)
        ):
            raise Refused("escalation")
        return replace(self, command_id=command_id, grants=grants)


@dataclass(frozen=True)
class Outcome:
    ordinal: int
    item: str
    state: Literal["planned", "read", "committed", "unchanged", "failed", "uncertain"]
    effects: tuple[str, ...] = ()


@dataclass(frozen=True)
class Finding:
    kind: str
    severity: Literal["info", "warning", "error"] = "info"
    item: str | None = None
    code: IssueKind | None = None


@dataclass(frozen=True, order=True)
class Cause:
    stage: int
    ordinal: int
    code: IssueKind
    kind: str


@dataclass(frozen=True)
class CommandResult:
    command_id: str | None = None
    results: tuple[Outcome, ...] = ()
    errors: tuple[Cause, ...] = ()
    findings: tuple[Finding, ...] = ()
    warnings: tuple[str, ...] = ()
    skipped: tuple[tuple[str, str], ...] = ()
    limitations: tuple[str, ...] = ()
    interrupted: bool = False
    preview: bool = False
    delivered: bool = False
    message: str | None = None
    summary_items: tuple[tuple[str, str], ...] = ()
    outputs: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    sections: tuple[tuple[str, tuple[str, ...]], ...] = ()
    data: tuple[tuple[str, object], ...] = ()
