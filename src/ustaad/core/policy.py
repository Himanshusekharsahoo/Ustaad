"""Trusted composition supplies runtime grants. No configuration-based permits."""

from dataclasses import dataclass
from pathlib import Path

from . import Effect, Mode
from .contracts import ExecutionContext
from .limits import Refused
from .path_identity import matches_target, within_scope


@dataclass(frozen=True)
class Plan:
    effect: Effect
    target: Path
    confirmed: bool = False
    recursive: bool = False
    recursive_write: bool = False
    backup: bool = False


def check_effect(ctx: ExecutionContext, plan: Plan) -> None:
    ctx.budget.checkpoint()
    g = ctx.grants
    if plan.effect != Effect.READ and any(
        plan.target.is_relative_to(p) for p in ctx.protected
    ):
        raise Refused("protected configuration")
    if ctx.mode == Mode.PREVIEW and plan.effect == Effect.NETWORK:
        raise ValueError("preview network")
    if plan.effect == Effect.NETWORK and not ctx.command_id.startswith("api."):
        raise Refused("unsupported")
    if plan.effect == Effect.NETWORK and ctx.mode != Mode.EXECUTE:
        raise Refused("network-intent")
    if plan.effect not in {Effect.READ, Effect.CREATE, Effect.REPLACE, Effect.NETWORK}:
        raise Refused("unsupported")
    if plan.backup and plan.effect != Effect.REPLACE:
        raise ValueError("backup")
    if ctx.mode == Mode.PREVIEW and plan.effect == Effect.CREATE:
        raise ValueError("preview output")
    if (
        plan.effect not in g.effects
        or not plan.target.is_absolute()
        or not within_scope(plan.target, ctx.root)
        or not any(
            matches_target(plan.target, p, create=plan.effect == Effect.CREATE)
            if plan.effect in {Effect.READ, Effect.CREATE}
            else str(plan.target) == str(p)
            for p in g.targets
        )
    ):
        raise Refused("grant")
    if plan.recursive and (
        not g.recursive or (plan.effect != Effect.READ and not plan.recursive_write)
    ):
        raise Refused("recursive")
    if plan.effect != Effect.READ and (
        ctx.mode == Mode.INSPECT
        or (
            ctx.mode == Mode.EXECUTE
            and plan.effect == Effect.REPLACE
            and not plan.confirmed
        )
    ):
        raise Refused("intent")


@dataclass(frozen=True)
class Permit:
    context: ExecutionContext
    plan: Plan
    _used: list[bool]

    def consume(self, effect: Effect) -> None:
        check_effect(self.context, self.plan)
        if (
            self._used
            or self.context.mode != Mode.EXECUTE
            or effect != self.plan.effect
        ):
            raise Refused("permit")
        self._used.append(True)


def authorize(ctx: ExecutionContext, plan: Plan) -> Permit | None:
    check_effect(ctx, plan)
    if ctx.mode != Mode.EXECUTE or plan.effect == Effect.READ:
        return None
    return Permit(ctx, plan, [])
