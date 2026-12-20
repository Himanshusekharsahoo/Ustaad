"""Exclusive writes in an explicitly trusted, isolated local directory only."""

import hashlib
import os
import secrets
from collections.abc import Callable
from pathlib import Path
from typing import BinaryIO, Literal

from . import Effect
from . import IssueKind as Code
from .contracts import Cause, CommandResult, Outcome
from .limits import Refused
from .paths import PathFacts, directory, identity, inspect_path, linked
from .policy import Permit, check_effect


class InvalidContent(Exception):
    """A completed content check failed."""


def _write(
    p: Path,
    payload: bytes | Callable[[BinaryIO], bytes],
    owned: dict[Path, tuple[int, int]],
) -> bytes:
    fd = os.open(
        p, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0), 0o600
    )
    with os.fdopen(fd, "wb") as f:
        owned[p] = identity(os.fstat(f.fileno()))
        if callable(payload):
            digest = payload(f)
        else:
            if f.write(payload) != len(payload):
                raise OSError("short write")
            digest = hashlib.sha256(payload).digest()
        f.flush()
        os.fsync(f.fileno())
    return digest


def _perform(
    permit: Permit,
    prior: PathFacts,
    data: bytes | Callable[[BinaryIO], bytes],
    private: bool,
    conflict: str,
    validate: Callable[[bytes], bool] | None,
    access: Callable[[Path, Path], bool] | None,
) -> CommandResult:
    ctx = permit.context
    plan = permit.plan
    b = ctx.budget
    target = prior.path
    owned: dict[Path, tuple[int, int]] = {}
    effects: list[str] = []
    causes: list[Cause] = []
    interrupted = False

    def snapshot(p: Path, *, charge_budget: bool = True) -> PathFacts:
        return inspect_path(
            ctx.root, p, b, missing=True, content=True, charge_budget=charge_budget
        )

    def guard(candidate: Path = target) -> None:
        check_effect(ctx, plan)
        if any(candidate.is_relative_to(path) for path in ctx.protected):
            raise Refused("protected output")
        if directory(target.parent) != prior.parents:
            raise Refused("parent changed")

    def verify(p: Path, expected_digest: bytes) -> PathFacts:
        actual = snapshot(p, charge_budget=False)
        if validate is None and actual.size > b.limits.output_bytes:
            raise Refused("output_bytes")
        if actual.object_id != owned[p] or actual.digest != expected_digest:
            raise Refused("changed output")
        return actual

    try:
        replacing = validate is not None
        permit.consume(Effect.REPLACE if replacing else Effect.CREATE)
        if (
            not private
            or str(target) != str(plan.target)
            or conflict not in {"abort", "skip", "rename"}
        ):
            raise Refused("trust")
        guard()
        inspect_path(ctx.root, target, b, missing=True)
        if isinstance(data, bytes):
            b.charge("output_bytes", len(data))
        if validate is None:
            if conflict == "abort" and prior.object_id is not None:
                raise Refused("planned collision")
            n = 0
            while True:
                b.charge("files", 1)
                dest = (
                    target
                    if not n
                    else target.with_name(f"{target.stem} ({n}){target.suffix}")
                )
                guard(dest)
                try:
                    digest = _write(dest, data, owned)
                except FileExistsError:
                    if conflict == "skip":
                        return CommandResult(
                            ctx.command_id, skipped=(("output", "collision"),)
                        )
                    if conflict == "abort":
                        raise Refused("collision") from None
                    n += 1
                    continue
                verify(dest, digest)
                del owned[dest]
                effects.append("created-" + str(n))
                break
        else:
            if (
                not isinstance(data, bytes)
                or access is None
                or prior.digest is None
                or snapshot(target) != prior
            ):
                raise Refused("source")
            tmp = target.with_name(".ustaad-" + secrets.token_hex(16) + ".tmp")
            b.charge("temporary_bytes", len(data))
            guard(tmp)
            digest = _write(tmp, data, owned)
            staged = verify(tmp, digest)
            if not validate(data):
                raise InvalidContent
            if not access(target, tmp):
                raise Refused("metadata")
            if plan.backup:
                dest = target.with_name(target.name + ".bak")
                if snapshot(target) != prior:
                    raise Refused("changed")
                b.charge("input_bytes", prior.size)
                with target.open("rb") as source:
                    original = source.read(prior.size + 1)
                if hashlib.sha256(original).digest() != prior.digest:
                    raise Refused("changed")
                guard(dest)
                bak_digest = _write(dest, original, owned)
                saved = verify(dest, bak_digest)
                if not access(target, dest):
                    raise Refused("backup access")
                if snapshot(dest) != saved:
                    raise Refused("changed backup")
                del owned[dest]
                effects.append("backup")
            if (
                not access(target, tmp)
                or snapshot(tmp) != staged
                or snapshot(target) != prior
            ):
                raise Refused("changed")
            guard()
            os.replace(tmp, target)
            del owned[tmp]
            effects.append("replaced")
            current = snapshot(target)
            if current.object_id != staged.object_id or current.digest != staged.digest:
                raise Refused("publication")
    except KeyboardInterrupt:
        interrupted = True
    except (Refused, FileExistsError):
        causes.append(Cause(1, 0, Code.SAFETY_REFUSAL, "refusal"))
    except InvalidContent:
        causes.append(Cause(1, 0, Code.VALIDATION_FAILURE, "validation"))
    except OSError:
        causes.append(Cause(1, 0, Code.INPUT_ERROR, "io"))
    except Exception:
        causes.append(Cause(1, 0, Code.EXTERNAL_FAILURE, "callback"))
    finally:
        for path, key in owned.items():
            try:
                s = path.lstat()
                if (
                    directory(path.parent) != prior.parents
                    or linked(s)
                    or identity(s) != key
                    or s.st_nlink != 1
                ):
                    raise Refused("ownership")
                path.unlink()
            except (OSError, Refused, KeyboardInterrupt) as exc:
                interrupted |= isinstance(exc, KeyboardInterrupt)
                effects.append("residue-uncertain")
                causes.append(Cause(2, 0, Code.INPUT_ERROR, "cleanup"))
    return CommandResult(
        ctx.command_id,
        results=(
            Outcome(
                0,
                "target",
                "failed" if causes or interrupted else "committed",
                tuple(effects),
            ),
        ),
        errors=tuple(causes),
        interrupted=interrupted,
    )


def create_new(
    permit: Permit,
    prior: PathFacts,
    data: bytes,
    *,
    private: bool = False,
    conflict: Literal["abort", "skip", "rename"] = "abort",
) -> CommandResult:
    """Caller attests exclusive control of the parent and any rename scope."""
    return _perform(permit, prior, data, private, conflict, None, None)


def create_new_stream(
    permit: Permit,
    prior: PathFacts,
    writer: Callable[[BinaryIO], bytes],
    *,
    private: bool = False,
    conflict: Literal["abort", "skip", "rename"] = "abort",
) -> CommandResult:
    """Stream-write new output safely using bounded chunk charges and cleanup."""
    return _perform(permit, prior, writer, private, conflict, None, None)


def replace_selected(
    permit: Permit,
    prior: PathFacts,
    data: bytes,
    validate: Callable[[bytes], bool],
    *,
    private: bool = False,
    access: Callable[[Path, Path], bool] | None = None,
) -> CommandResult:
    """Require a trusted metadata verifier for the specific filesystem profile."""
    return _perform(permit, prior, data, private, "abort", validate, access)
