"""Static command catalog. No discovery or execution at import."""

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

from .contracts import CommandResult, ExecutionContext, Grants


@dataclass(frozen=True)
class CommandDescriptor:
    group: str
    name: str
    description: str
    validate: Callable[[object], object]
    handler: Callable[[object, ExecutionContext], CommandResult]
    capabilities: Grants = field(default_factory=Grants)
    formats: tuple[str, ...] = ("human",)
    transform: bool = False

    def invoke(self, ctx: ExecutionContext, data: object) -> CommandResult:
        """Apply descriptor restrictions before validation or dispatch."""
        ctx.budget.checkpoint()
        if (
            ctx.command_id != self.id
            or ctx.format not in self.formats
            or not ctx.grants.effects <= self.capabilities.effects
            or (ctx.grants.recursive and not self.capabilities.recursive)
        ):
            raise PermissionError("descriptor capabilities")
        return self.handler(self.validate(data), ctx)

    @property
    def id(self) -> str:
        return self.group + "." + self.name

    def __post_init__(self):
        if (
            not all(
                re.fullmatch(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*", s)
                for s in (self.group, self.name)
            )
            or not self.description.strip()
            or not callable(self.handler)
            or not callable(self.validate)
        ):
            raise ValueError("descriptor")
        if (
            not self.formats
            or len(set(self.formats)) != len(self.formats)
            or set(self.formats) - {"human", "json", "raw"}
            or ("raw" in self.formats and not self.transform)
        ):
            raise ValueError("formats")


class Registry:
    def __init__(self, commands: Iterable[CommandDescriptor] = ()):
        entries: dict[str, CommandDescriptor] = {}
        for cmd in sorted(commands, key=lambda c: c.id):
            if cmd.id in entries:
                raise ValueError("duplicate route")
            entries[cmd.id] = cmd
        self.entries: Mapping[str, CommandDescriptor] = MappingProxyType(entries)


def resolve(registry: Registry, key: str) -> CommandDescriptor:
    try:
        return registry.entries[key]
    except KeyError:
        raise ValueError("unknown command") from None
