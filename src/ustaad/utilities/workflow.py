"""Strict, offline orchestration of a small allowlist of USTAAD read operations."""

# Workflow definitions and step results are bounded JSON-shaped records.
# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false, reportArgumentType=false, reportUnknownMemberType=false, reportAttributeAccessIssue=false, reportGeneralTypeIssues=false, reportIndexIssue=false, reportOperatorIssue=false
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, replace
from importlib.resources import files as resource_files
from pathlib import Path

from ustaad.core import Effect, Mode
from ustaad.core.contracts import (
    Cause,
    CommandResult,
    ExecutionContext,
    Finding,
    Grants,
    Outcome,
)
from ustaad.core.limits import Refused
from ustaad.core.paths import (
    directory,
    is_protected_path,
    linked,
    local,
    matches_target,
    within_scope,
)
from ustaad.core.protection import sanitize_diagnostic_text
from ustaad.core.registry import Registry, resolve
from ustaad.core.reporting import resolve_exit
from ustaad.core.traversal import (
    TraversalFailure,
    read_traversed_file_bounded,
    traverse_read_only,
)
from ustaad.exit_codes import ExitCode

WORKFLOW_SCHEMA = "ustaad.workflow"
WORKFLOW_VERSION = 1
MAX_WORKFLOWS = 32
MAX_STEPS = 50
MAX_VARIABLES = 32
MAX_DEFINITION_BYTES = 1_048_576
MAX_RESULT_ITEMS = 100
_ID_RE = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$")
_VAR_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_PLACEHOLDER_RE = re.compile(r"\{\{\s*([a-z][a-z0-9_]*)\s*\}\}")
_ANY_PLACEHOLDER_RE = re.compile(r"\{\{\s*([^{}]+?)\s*\}\}")
_BUILTIN_IDS = (
    "codebase-overview",
    "environment-dependencies",
    "pre-push-safety",
    "project-health",
)
_ALLOWED_OPERATIONS = frozenset(
    {
        "code.languages",
        "code.largest",
        "code.stats",
        "code.todos",
        "code.tree",
        "deps.conflicts",
        "deps.licenses",
        "deps.outdated",
        "deps.tree",
        "env.check",
        "env.dependencies",
        "git.overview",
        "git.staged",
        "git.status",
        "project.audit",
        "project.dependencies",
        "project.detect",
        "project.health",
        "project.structure",
        "secrets.scan",
        "secrets.staged",
    }
)
_READ_ONLY_WITH_OPTIONAL_OUTPUT = frozenset({"secrets.scan", "secrets.staged"})
_OPERATION_ARGUMENTS: dict[str, dict[str, str]] = {
    command: {"target": "path"} for command in _ALLOWED_OPERATIONS
}
_OPERATION_ARGUMENTS.update(
    {
        "code.languages": {"target": "path", "by": "string"},
        "code.largest": {
            "target": "path",
            "by": "string",
            "top": "int",
            "min_lines": "int",
        },
        "code.todos": {"target": "path", "tags": "string_list", "limit": "int"},
        "code.tree": {
            "target": "path",
            "depth": "int",
            "dirs_only": "bool",
            "show_size": "bool",
            "show_lines": "bool",
            "ascii_tree": "bool",
            "code_only": "bool",
        },
        "deps.tree": {"target": "path", "depth": "int", "include_dev": "bool"},
        "git.staged": {"target": "path", "review": "bool", "threshold": "int"},
    }
)
_TOP_KEYS = {
    "schema",
    "version",
    "id",
    "name",
    "description",
    "provenance",
    "variables",
    "limits",
    "on_failure",
    "steps",
}
_VAR_KEYS = {"name", "type", "required", "default"}
_STEP_KEYS = {"id", "command", "args", "on_failure"}


class WorkflowFailure(Exception):
    def __init__(self, code: ExitCode, kind: str, message: str) -> None:
        super().__init__(kind)
        self.code = code
        self.kind = kind
        self.message = message


@dataclass(frozen=True)
class WorkflowSpec:
    metadata: dict[str, object]
    steps: tuple[dict[str, object], ...]


@dataclass(frozen=True)
class PreparedWorkflow:
    spec: WorkflowSpec
    variables: dict[str, object]
    steps: tuple[dict[str, object], ...]


def _pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate workflow key")
        result[key] = value
    return result


def _result(
    ctx: ExecutionContext,
    message: str,
    data: dict[str, object],
    *,
    errors: tuple[Cause, ...] = (),
    findings: tuple[Finding, ...] = (),
    outcomes: tuple[Outcome, ...] = (),
    limitations: tuple[str, ...] = (),
) -> CommandResult:
    return CommandResult(
        command_id=ctx.command_id,
        message=message,
        data=tuple(data.items()),
        errors=errors,
        findings=findings,
        results=outcomes,
        limitations=limitations,
        summary_items=tuple(
            (key, str(value))
            for key, value in data.items()
            if isinstance(value, (str, int, bool))
        ),
    )


def _failure(ctx: ExecutionContext, failure: WorkflowFailure) -> CommandResult:
    return _result(
        ctx,
        failure.message,
        {},
        errors=(Cause(0, 0, failure.code, failure.kind),),
    )


def _builtin_bytes(workflow_id: str) -> bytes:
    if workflow_id not in _BUILTIN_IDS:
        raise WorkflowFailure(
            ExitCode.USAGE_ERROR, "unknown-workflow", "Workflow is not bundled."
        )
    try:
        return (
            resource_files("ustaad.templates.workflows")
            .joinpath(workflow_id + ".json")
            .read_bytes()
        )
    except (OSError, UnicodeError):
        raise WorkflowFailure(
            ExitCode.INPUT_ERROR,
            "workflow-unavailable",
            "Bundled workflow is unavailable.",
        ) from None


def _local_bytes(ctx: ExecutionContext, target: str) -> bytes:
    try:
        traversal = traverse_read_only(target, ctx, require_directory=False)
        if not traversal.entries or traversal.entries[0].is_dir:
            raise WorkflowFailure(
                ExitCode.USAGE_ERROR,
                "file-required",
                "A workflow definition file is required.",
            )
        return read_traversed_file_bounded(
            traversal.entries[0],
            ctx,
            max_file_bytes=min(MAX_DEFINITION_BYTES, ctx.budget.limits.input_bytes),
        )
    except WorkflowFailure:
        raise
    except (OSError, Refused, TraversalFailure):
        raise WorkflowFailure(
            ExitCode.SAFETY_REFUSAL,
            "definition-unavailable",
            "Workflow definition could not be read safely.",
        ) from None


def _decode(raw: bytes) -> dict[str, object]:
    if len(raw) > MAX_DEFINITION_BYTES:
        raise WorkflowFailure(
            ExitCode.SAFETY_REFUSAL,
            "definition-limit",
            "Workflow definition exceeds the size limit.",
        )
    try:
        value = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_pairs)
    except (UnicodeDecodeError, ValueError, TypeError):
        raise WorkflowFailure(
            ExitCode.INPUT_ERROR,
            "invalid-definition",
            "Workflow definition is malformed JSON.",
        ) from None
    if not isinstance(value, dict):
        raise WorkflowFailure(
            ExitCode.INPUT_ERROR,
            "invalid-definition",
            "Workflow definition must be an object.",
        )
    return value


def _load_spec(ctx: ExecutionContext, target: str) -> WorkflowSpec:
    raw = (
        _builtin_bytes(target) if target in _BUILTIN_IDS else _local_bytes(ctx, target)
    )
    value = _decode(raw)
    if set(value) != _TOP_KEYS:
        raise WorkflowFailure(
            ExitCode.INPUT_ERROR,
            "invalid-definition",
            "Workflow definition has unsupported or missing fields.",
        )
    if (
        value.get("schema") != WORKFLOW_SCHEMA
        or value.get("version") != WORKFLOW_VERSION
    ):
        raise WorkflowFailure(
            ExitCode.INPUT_ERROR,
            "unsupported-version",
            "Workflow schema or version is unsupported.",
        )
    workflow_id = value.get("id")
    if not isinstance(workflow_id, str) or not _ID_RE.fullmatch(workflow_id):
        raise WorkflowFailure(
            ExitCode.INPUT_ERROR,
            "invalid-definition",
            "Workflow identifier is invalid.",
        )
    for key in ("name", "description", "provenance"):
        if not isinstance(value.get(key), str) or not str(value[key]).strip():
            raise WorkflowFailure(
                ExitCode.INPUT_ERROR,
                "invalid-definition",
                "Workflow metadata is incomplete.",
            )
    variables = value.get("variables")
    steps = value.get("steps")
    limits = value.get("limits")
    if (
        not isinstance(variables, list)
        or not isinstance(steps, list)
        or not isinstance(limits, dict)
    ):
        raise WorkflowFailure(
            ExitCode.INPUT_ERROR,
            "invalid-definition",
            "Workflow variables, limits, or steps are invalid.",
        )
    if not 0 < len(steps) <= MAX_STEPS or len(variables) > MAX_VARIABLES:
        raise WorkflowFailure(
            ExitCode.SAFETY_REFUSAL,
            "workflow-limit",
            "Workflow exceeds bounded step or variable limits.",
        )
    if value.get("on_failure") not in {"stop", "continue"}:
        raise WorkflowFailure(
            ExitCode.INPUT_ERROR,
            "invalid-failure-policy",
            "Workflow failure policy must be stop or continue.",
        )
    if (
        set(limits) != {"max_steps", "max_duration_ms"}
        or type(limits.get("max_steps")) is not int
        or type(limits.get("max_duration_ms")) is not int
    ):
        raise WorkflowFailure(
            ExitCode.INPUT_ERROR, "invalid-limits", "Workflow limits are invalid."
        )
    if not 0 < int(limits["max_steps"]) <= MAX_STEPS or len(steps) > int(
        limits["max_steps"]
    ):
        raise WorkflowFailure(
            ExitCode.SAFETY_REFUSAL, "workflow-limit", "Workflow step limit is invalid."
        )
    if not 0 < int(limits["max_duration_ms"]) <= 300000:
        raise WorkflowFailure(
            ExitCode.SAFETY_REFUSAL,
            "workflow-limit",
            "Workflow duration limit is invalid.",
        )
    variable_names: set[str] = set()
    for item in variables:
        if not isinstance(item, dict) or set(item) - _VAR_KEYS:
            raise WorkflowFailure(
                ExitCode.INPUT_ERROR,
                "invalid-variable",
                "Workflow variable declaration is invalid.",
            )
        name, kind = item.get("name"), item.get("type")
        if (
            not isinstance(name, str)
            or not _VAR_RE.fullmatch(name)
            or name in variable_names
            or kind not in {"string", "path", "int", "bool"}
        ):
            raise WorkflowFailure(
                ExitCode.INPUT_ERROR,
                "invalid-variable",
                "Workflow variable names or types are invalid.",
            )
        if type(item.get("required")) is not bool:
            raise WorkflowFailure(
                ExitCode.INPUT_ERROR,
                "invalid-variable",
                "Workflow variable required flags are invalid.",
            )
        if "default" in item and not isinstance(item["default"], (str, int, bool)):
            raise WorkflowFailure(
                ExitCode.INPUT_ERROR,
                "invalid-variable",
                "Workflow variable defaults are invalid.",
            )
        variable_names.add(name)
    try:
        registry = Registry(
            __import__(
                "ustaad.commands", fromlist=["registered_descriptors"]
            ).registered_descriptors()
        )
    except Exception:
        raise WorkflowFailure(
            ExitCode.EXTERNAL_FAILURE,
            "registry-unavailable",
            "Workflow command registry is unavailable.",
        ) from None
    step_ids: set[str] = set()
    validated_steps: list[dict[str, object]] = []
    for item in steps:
        if (
            not isinstance(item, dict)
            or set(item) - _STEP_KEYS
            or not {"id", "command", "args"} <= set(item)
        ):
            raise WorkflowFailure(
                ExitCode.INPUT_ERROR,
                "invalid-step",
                "Workflow step structure is invalid.",
            )
        step_id, command, args = item.get("id"), item.get("command"), item.get("args")
        if (
            not isinstance(step_id, str)
            or not _ID_RE.fullmatch(step_id)
            or step_id in step_ids
        ):
            raise WorkflowFailure(
                ExitCode.INPUT_ERROR,
                "duplicate-step",
                "Workflow step identifiers must be unique and valid.",
            )
        if (
            not isinstance(command, str)
            or command.startswith("workflow.")
            or command not in _ALLOWED_OPERATIONS
        ):
            raise WorkflowFailure(
                ExitCode.SAFETY_REFUSAL,
                "unsupported-operation",
                "Workflow operation is not supported.",
            )
        try:
            descriptor = resolve(registry, command)
        except ValueError:
            raise WorkflowFailure(
                ExitCode.INPUT_ERROR,
                "unknown-command",
                "Workflow references an unregistered command.",
            ) from None
        if (
            not isinstance(args, dict)
            or Effect.READ not in descriptor.capabilities.effects
            or any(
                effect not in {Effect.READ, Effect.CREATE}
                for effect in descriptor.capabilities.effects
            )
            or (
                Effect.CREATE in descriptor.capabilities.effects
                and command not in _READ_ONLY_WITH_OPTIONAL_OUTPUT
            )
        ):
            raise WorkflowFailure(
                ExitCode.SAFETY_REFUSAL,
                "unsupported-operation",
                "Workflow operation is not read-only compatible.",
            )
        schema = _OPERATION_ARGUMENTS[command]
        if set(args) - set(schema) or "target" not in args:
            raise WorkflowFailure(
                ExitCode.INPUT_ERROR,
                "invalid-arguments",
                "Workflow step arguments are unsupported or missing target.",
            )
        for key, expected in schema.items():
            if key not in args:
                continue
            arg_value = args[key]
            if not _argument_shape(arg_value, expected, variable_names):
                raise WorkflowFailure(
                    ExitCode.INPUT_ERROR,
                    "invalid-arguments",
                    "Workflow step argument type is invalid.",
                )
        if "on_failure" in item and item["on_failure"] not in {"stop", "continue"}:
            raise WorkflowFailure(
                ExitCode.INPUT_ERROR,
                "invalid-failure-policy",
                "Step failure policy must be stop or continue.",
            )
        step_ids.add(step_id)
        validated_steps.append(dict(item))
    return WorkflowSpec(value, tuple(validated_steps))


def _argument_shape(value: object, expected: str, variables: set[str]) -> bool:
    if isinstance(value, str):
        names = {match.group(1) for match in _PLACEHOLDER_RE.finditer(value)}
        if _ANY_PLACEHOLDER_RE.search(value) and not names <= variables:
            return False
        if expected in {"path", "string", "string_list"}:
            return not _ANY_PLACEHOLDER_RE.search(value) or names <= variables
        return bool(_PLACEHOLDER_RE.fullmatch(value.strip()))
    if expected == "int":
        return type(value) is int
    if expected == "bool":
        return type(value) is bool
    if expected == "string_list":
        return isinstance(value, list) and all(isinstance(item, str) for item in value)
    return False


def _coerce_variable(name: str, kind: str, raw: object) -> object:
    if kind == "int":
        try:
            value = int(str(raw))
        except (TypeError, ValueError):
            raise WorkflowFailure(
                ExitCode.USAGE_ERROR,
                "invalid-variable",
                "Integer workflow variable is invalid.",
            ) from None
        if abs(value) > 1_000_000:
            raise WorkflowFailure(
                ExitCode.SAFETY_REFUSAL,
                "variable-limit",
                "Workflow variable exceeds the bounded range.",
            )
        return value
    if kind == "bool":
        value = str(raw).casefold()
        if value not in {"true", "false", "yes", "no"}:
            raise WorkflowFailure(
                ExitCode.USAGE_ERROR,
                "invalid-variable",
                "Boolean workflow variable is invalid.",
            )
        return value in {"true", "yes"}
    if (
        not isinstance(raw, str)
        or not raw
        or len(raw) > 512
        or any(ord(char) < 32 for char in raw)
    ):
        raise WorkflowFailure(
            ExitCode.USAGE_ERROR,
            "invalid-variable",
            "Workflow variable is invalid or oversized.",
        )
    if kind == "path" and "\x00" in raw:
        raise WorkflowFailure(
            ExitCode.SAFETY_REFUSAL,
            "unsafe-variable",
            "Workflow path variable is unsafe.",
        )
    return raw


def _prepare(
    ctx: ExecutionContext, spec: WorkflowSpec, raw_variables: object
) -> PreparedWorkflow:
    metadata = spec.metadata
    declarations = metadata["variables"]
    assert isinstance(declarations, list)
    supplied: dict[str, str] = {}
    values = raw_variables if isinstance(raw_variables, (tuple, list)) else ()
    for item in values:
        if not isinstance(item, str) or "=" not in item:
            raise WorkflowFailure(
                ExitCode.USAGE_ERROR,
                "invalid-variable",
                "Workflow variables must use NAME=VALUE syntax.",
            )
        name, value = item.split("=", 1)
        if not _VAR_RE.fullmatch(name) or name in supplied:
            raise WorkflowFailure(
                ExitCode.USAGE_ERROR,
                "invalid-variable",
                "Workflow variable names are invalid or duplicated.",
            )
        supplied[name] = value
    allowed = {
        item["name"]
        for item in declarations
        if isinstance(item, dict) and isinstance(item.get("name"), str)
    }
    if set(supplied) - allowed:
        raise WorkflowFailure(
            ExitCode.USAGE_ERROR,
            "unknown-variable",
            "Workflow variable is not declared.",
        )
    resolved: dict[str, object] = {}
    for item in declarations:
        if not isinstance(item, dict):
            continue
        name, kind = item["name"], item["type"]
        assert isinstance(name, str) and isinstance(kind, str)
        if name in supplied:
            raw = supplied[name]
        elif "default" in item:
            raw = item["default"]
        elif item["required"]:
            raise WorkflowFailure(
                ExitCode.USAGE_ERROR,
                "missing-variable",
                "Required workflow variable is missing.",
            )
        else:
            continue
        resolved[name] = _coerce_variable(name, kind, raw)

    def render(value: object) -> object:
        if isinstance(value, dict):
            return {str(key): render(item) for key, item in value.items()}
        if isinstance(value, list):
            return [render(item) for item in value]
        if not isinstance(value, str):
            return value
        exact = _PLACEHOLDER_RE.fullmatch(value.strip())
        if exact:
            if exact.group(1) not in resolved:
                raise WorkflowFailure(
                    ExitCode.USAGE_ERROR,
                    "unresolved-variable",
                    "Workflow variable is unresolved.",
                )
            return resolved[exact.group(1)]
        if _ANY_PLACEHOLDER_RE.search(value):

            def substitute(match: re.Match[str]) -> str:
                name = match.group(1)
                if name not in resolved or not isinstance(resolved[name], str):
                    raise WorkflowFailure(
                        ExitCode.USAGE_ERROR,
                        "unresolved-variable",
                        "Only string variables may be embedded in text.",
                    )
                return str(resolved[name])

            return _PLACEHOLDER_RE.sub(substitute, value)
        return value

    steps = tuple(render(step) for step in spec.steps)
    if not all(isinstance(step, dict) for step in steps):
        raise WorkflowFailure(
            ExitCode.INPUT_ERROR, "invalid-step", "Workflow step rendering failed."
        )
    return PreparedWorkflow(
        spec, resolved, tuple(step for step in steps if isinstance(step, dict))
    )


def _resolve_path(
    ctx: ExecutionContext, raw: object, *, require_grant: bool = True
) -> Path:
    if not isinstance(raw, str) or not raw or "\x00" in raw:
        raise WorkflowFailure(
            ExitCode.SAFETY_REFUSAL, "unsafe-target", "Workflow target is unsafe."
        )
    candidate = Path(raw)
    if ".." in candidate.parts or (not candidate.is_absolute() and candidate.anchor):
        raise WorkflowFailure(
            ExitCode.SAFETY_REFUSAL,
            "unsafe-target",
            "Workflow path traversal is not allowed.",
        )
    lexical = Path(
        os.path.abspath(
            str(candidate if candidate.is_absolute() else ctx.cwd / candidate)
        )
    )
    try:
        local(lexical)
        if os.name == "nt":
            # Do not let resolution erase a reparse point before grant matching.
            try:
                directory(lexical.parent)
                if linked(lexical.lstat()):
                    raise Refused("linked workflow target")
            except FileNotFoundError:
                pass  # Missing step inputs are handled by the existing step policy.
        resolved = lexical.resolve(strict=False)
        local(resolved)
    except (OSError, Refused):
        raise WorkflowFailure(
            ExitCode.SAFETY_REFUSAL, "unsafe-target", "Workflow target is unsafe."
        ) from None
    if (
        not within_scope(resolved, ctx.root)
        or is_protected_path(resolved)
        or any(resolved.is_relative_to(item) for item in ctx.protected)
    ):
        raise WorkflowFailure(
            ExitCode.SAFETY_REFUSAL,
            "unauthorized-target",
            "Workflow target is outside the authorized scope.",
        )
    if require_grant and not any(
        matches_target(resolved, item) for item in ctx.grants.targets
    ):
        raise WorkflowFailure(
            ExitCode.SAFETY_REFUSAL,
            "authorization-expansion",
            "Workflow target was not explicitly authorized.",
        )
    return resolved


def _prepared_steps(
    ctx: ExecutionContext, prepared: PreparedWorkflow, *, require_grant: bool = True
) -> tuple[dict[str, object], ...]:
    result: list[dict[str, object]] = []
    for step in prepared.steps:
        args = step.get("args")
        if not isinstance(args, dict):
            raise WorkflowFailure(
                ExitCode.INPUT_ERROR,
                "invalid-arguments",
                "Workflow step arguments are invalid.",
            )
        target = _resolve_path(ctx, args.get("target"), require_grant=require_grant)
        result.append(
            {
                "id": step["id"],
                "command": step["command"],
                "args": args,
                "target": target,
            }
        )
    return tuple(result)


def _redacted_args(args: object) -> object:
    if isinstance(args, dict):
        return {
            str(key): "[redacted]"
            if key != "target" and key != "depth" and key != "top"
            else _redacted_args(value)
            for key, value in args.items()
        }
    if isinstance(args, list):
        return ["[redacted]" for _ in args]
    return args


def _bounded(value: object, depth: int = 0) -> object:
    if depth > 5:
        return "[depth-limited]"
    if isinstance(value, dict):
        return {
            str(key): _bounded(item, depth + 1)
            for key, item in list(value.items())[:MAX_RESULT_ITEMS]
        }
    if isinstance(value, list):
        return [_bounded(item, depth + 1) for item in value[:MAX_RESULT_ITEMS]]
    if isinstance(value, str):
        return sanitize_diagnostic_text(value, max_chars=512)
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return "[omitted]"


def _load_prepared(
    ctx: ExecutionContext, target: str, variables: object
) -> PreparedWorkflow:
    return _prepare(ctx, _load_spec(ctx, target), variables)


def run_list(
    ctx: ExecutionContext, _target: str = ".", **options: object
) -> CommandResult:
    try:
        records: list[dict[str, object]] = []
        for workflow_id in _BUILTIN_IDS:
            spec = _load_spec(ctx, workflow_id)
            records.append(
                {
                    "id": workflow_id,
                    "name": spec.metadata["name"],
                    "description": spec.metadata["description"],
                    "steps": len(spec.steps),
                    "provenance": spec.metadata["provenance"],
                }
            )
        selected = options.get("definitions")
        for target in selected if isinstance(selected, (tuple, list)) else ():
            spec = _load_spec(ctx, str(target))
            records.append(
                {
                    "id": spec.metadata["id"],
                    "name": spec.metadata["name"],
                    "description": spec.metadata["description"],
                    "steps": len(spec.steps),
                    "source": str(target),
                }
            )
        if len(records) > MAX_WORKFLOWS:
            raise WorkflowFailure(
                ExitCode.SAFETY_REFUSAL,
                "workflow-limit",
                "Workflow catalog exceeds the bounded limit.",
            )
        return _result(
            ctx,
            "Workflows listed.",
            {"workflows": records, "count": len(records)},
            outcomes=(Outcome(0, "workflows", "read"),),
        )
    except WorkflowFailure as failure:
        return _failure(ctx, failure)


def run_show(ctx: ExecutionContext, target: str, **options: object) -> CommandResult:
    try:
        spec = _load_spec(ctx, target)
        return _result(
            ctx,
            "Workflow definition shown.",
            {"workflow": spec.metadata, "steps": list(spec.steps)},
            outcomes=(Outcome(0, target, "read"),),
        )
    except WorkflowFailure as failure:
        return _failure(ctx, failure)


def run_validate(
    ctx: ExecutionContext, target: str, **options: object
) -> CommandResult:
    try:
        prepared = _load_prepared(ctx, target, options.get("variables", ()))
        _prepared_steps(ctx, prepared, require_grant=False)
        return _result(
            ctx,
            "Workflow definition is valid and read-only compatible.",
            {
                "valid": True,
                "id": prepared.spec.metadata["id"],
                "step_count": len(prepared.steps),
                "supported_operations": sorted(
                    {str(step["command"]) for step in prepared.steps}
                ),
            },
            outcomes=(Outcome(0, target, "read"),),
        )
    except WorkflowFailure as failure:
        return _failure(ctx, failure)


def run_preview(ctx: ExecutionContext, target: str, **options: object) -> CommandResult:
    try:
        prepared = _load_prepared(ctx, target, options.get("variables", ()))
        steps = _prepared_steps(ctx, prepared)
        plan_steps = [
            {
                "id": step["id"],
                "command": step["command"],
                "arguments": _redacted_args(step["args"]),
                "target": str(step["target"]),
                "permissions": ["read"],
                "effects": ["filesystem-read"],
                "network": False,
                "mutates_filesystem": False,
            }
            for step in steps
        ]
        return _result(
            ctx,
            "Workflow preview completed without executing operations.",
            {
                "workflow": prepared.spec.metadata["id"],
                "steps": plan_steps,
                "required_permissions": ["read"],
                "network": False,
                "mutates_filesystem": False,
                "conflicts": [],
            },
            outcomes=(Outcome(0, target, "planned"),),
            limitations=(
                "Preview performs zero workflow operations, writes, and network "
                "requests.",
            ),
        )
    except WorkflowFailure as failure:
        return _failure(ctx, failure)


def run_run(ctx: ExecutionContext, target: str, **options: object) -> CommandResult:
    try:
        prepared = _load_prepared(ctx, target, options.get("variables", ()))
        steps = _prepared_steps(ctx, prepared)
        registry = Registry(
            __import__(
                "ustaad.commands", fromlist=["registered_descriptors"]
            ).registered_descriptors()
        )
        step_results: list[dict[str, object]] = []
        skipped: list[str] = []
        failures: list[str] = []
        continued_failure = False
        start_all = time.perf_counter()
        stop = False
        for index, step in enumerate(steps):
            ctx.budget.checkpoint()
            if (time.perf_counter() - start_all) * 1000 > int(
                prepared.spec.metadata["limits"]["max_duration_ms"]
            ):
                skipped.extend(str(item["id"]) for item in steps[index:])
                failures.append("deadline")
                break
            if stop:
                skipped.append(str(step["id"]))
                continue
            command = str(step["command"])
            descriptor = resolve(registry, command)
            target_path = step["target"]
            assert isinstance(target_path, Path)
            grants = Grants(
                frozenset({Effect.READ}),
                frozenset({target_path}),
                descriptor.capabilities.recursive,
            )
            step_ctx = replace(
                ctx, command_id=command, mode=Mode.INSPECT, grants=grants
            )
            started = time.perf_counter()
            try:
                result = descriptor.invoke(step_ctx, step["args"])
                exit_code = resolve_exit(result)
            except KeyboardInterrupt:
                skipped.extend(str(item["id"]) for item in steps[index + 1 :])
                failures.append(str(step["id"]))
                step_results.append(
                    {
                        "id": step["id"],
                        "command": command,
                        "status": "cancelled",
                        "duration_ms": round((time.perf_counter() - started) * 1000, 3),
                    }
                )
                break
            status = "success" if exit_code == ExitCode.SUCCESS else "failed"
            step_results.append(
                {
                    "id": step["id"],
                    "command": command,
                    "status": status,
                    "exit_code": int(exit_code),
                    "duration_ms": round((time.perf_counter() - started) * 1000, 3),
                    "errors": [
                        {"kind": error.kind, "code": int(error.code)}
                        for error in result.errors
                    ],
                    "findings": [
                        {"kind": finding.kind, "severity": finding.severity}
                        for finding in result.findings
                    ],
                    "data": _bounded(dict(result.data)),
                }
            )
            if status != "success":
                failures.append(str(step["id"]))
                policy = step.get("on_failure", prepared.spec.metadata["on_failure"])
                stop = policy == "stop"
                continued_failure |= policy == "continue"
        overall = (
            "success" if not failures else "partial" if continued_failure else "failed"
        )
        return _result(
            ctx,
            "Workflow execution completed.",
            {
                "workflow": prepared.spec.metadata["id"],
                "status": overall,
                "steps": step_results,
                "skipped": skipped,
                "failures": failures,
                "completed": len(step_results),
                "total": len(steps),
            },
            findings=tuple(Finding("step-failure", "error", item) for item in failures),
            outcomes=(Outcome(0, target, "read"),),
            limitations=("Workflow execution is read-only; no rollback is performed.",),
        )
    except WorkflowFailure as failure:
        return _failure(ctx, failure)
    except (KeyboardInterrupt, Refused):
        return _result(
            ctx,
            "Workflow stopped safely before completion.",
            {"status": "partial"},
            errors=(Cause(0, 0, ExitCode.SAFETY_REFUSAL, "workflow-stopped"),),
            limitations=("No automatic rollback is claimed.",),
        )
