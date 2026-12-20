"""Offline, bounded project scaffolding from bundled package resources."""

# Template metadata and generated plans are intentionally dynamic JSON-shaped data.
# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false, reportArgumentType=false, reportUnknownMemberType=false, reportAttributeAccessIssue=false, reportGeneralTypeIssues=false, reportIndexIssue=false, reportOperatorIssue=false
from __future__ import annotations

import json
import os
import re
import stat
import tomllib
import unicodedata
from dataclasses import dataclass
from importlib.resources import files as resource_files
from pathlib import Path

from ustaad.core import Effect
from ustaad.core.contracts import (
    Cause,
    CommandResult,
    ExecutionContext,
    Finding,
    Outcome,
)
from ustaad.core.files import InvalidContent
from ustaad.core.limits import Refused
from ustaad.core.paths import (
    directory,
    identity,
    is_protected_path,
    linked,
    local,
)
from ustaad.core.policy import Plan, authorize, check_effect
from ustaad.core.traversal import (
    TraversalFailure,
    TraversalOptions,
    read_traversed_file_bounded,
    traverse_read_only,
)
from ustaad.exit_codes import ExitCode

TEMPLATE_SCHEMA = "ustaad.scaffold-template"
TEMPLATE_VERSION = 1
MAX_TEMPLATE_FILES = 128
MAX_TEMPLATE_FILE_BYTES = 1_048_576
MAX_TEMPLATE_TOTAL_BYTES = 8 * 1_048_576
MAX_VARIABLES = 32
MAX_VARIABLE_LENGTH = 240
MAX_PROJECT_FILES = 2_000
_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
_PACKAGE_RE = re.compile(r"^[a-z_][a-z0-9_]{0,63}$")
_VARIABLE_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_PLACEHOLDER_RE = re.compile(r"\{\{\s*([a-z][a-z0-9_]*)\s*\}\}")
_ANY_PLACEHOLDER_RE = re.compile(r"\{\{\s*([^{}]+?)\s*\}\}")
_WINDOWS_RESERVED = {
    "con",
    "prn",
    "aux",
    "nul",
    *(f"com{n}" for n in range(1, 10)),
    *(f"lpt{n}" for n in range(1, 10)),
}


class ScaffoldFailure(Exception):
    def __init__(self, code: ExitCode, kind: str, message: str) -> None:
        super().__init__(kind)
        self.code = code
        self.kind = kind
        self.message = message


@dataclass(frozen=True)
class TemplateSpec:
    metadata: dict[str, object]
    files: tuple[tuple[str, bytes], ...]


@dataclass(frozen=True)
class GeneratedPlan:
    spec: TemplateSpec
    destination: Path
    variables: dict[str, str]
    files: tuple[tuple[str, bytes], ...]
    directories: tuple[str, ...]
    conflicts: tuple[str, ...]
    validation: tuple[str, ...]


def _result(
    ctx: ExecutionContext,
    message: str,
    data: dict[str, object],
    *,
    findings: tuple[Finding, ...] = (),
    errors: tuple[Cause, ...] = (),
    outcomes: tuple[Outcome, ...] = (),
    limitations: tuple[str, ...] = (),
) -> CommandResult:
    return CommandResult(
        command_id=ctx.command_id,
        message=message,
        data=tuple(data.items()),
        findings=findings,
        errors=errors,
        results=outcomes,
        limitations=limitations,
        summary_items=tuple(
            (key, str(value))
            for key, value in data.items()
            if isinstance(value, (str, int, bool))
        ),
    )


def _failure(ctx: ExecutionContext, failure: ScaffoldFailure) -> CommandResult:
    return _result(
        ctx,
        failure.message,
        {},
        errors=(Cause(0, 0, failure.code, failure.kind),),
    )


def _pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate metadata key")
        result[key] = value
    return result


def _template_ids() -> tuple[str, ...]:
    root = resource_files("ustaad.templates.scaffold")
    return tuple(
        sorted(
            item.name
            for item in root.iterdir()
            if item.is_dir() and not item.name.startswith("_")
        )
    )


def _safe_template_rel(raw: object) -> str:
    if not isinstance(raw, str) or not raw or len(raw) > 512 or "\x00" in raw:
        raise ValueError("invalid template path")
    if "\\" in raw or raw.startswith("/") or ":" in raw:
        raise ValueError("unsafe template path")
    parts = raw.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError("unsafe template path")
    return raw


def _safe_generated_rel(raw: str) -> str:
    if not raw or len(raw) > 512 or "\x00" in raw or "\\" in raw:
        raise ScaffoldFailure(
            ExitCode.SAFETY_REFUSAL,
            "unsafe-generated-path",
            "Generated path is unsafe.",
        )
    parts = raw.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ScaffoldFailure(
            ExitCode.SAFETY_REFUSAL,
            "unsafe-generated-path",
            "Generated path is unsafe.",
        )
    for part in parts:
        if (
            ":" in part
            or any(char in '<>"|?*' or ord(char) < 32 for char in part)
            or part.endswith((" ", "."))
            or part.casefold().split(".", 1)[0] in _WINDOWS_RESERVED
        ):
            raise ScaffoldFailure(
                ExitCode.SAFETY_REFUSAL,
                "unsafe-generated-path",
                "Generated path contains an unsafe or reserved name.",
            )
    return raw


def _load_spec(template_id: str) -> TemplateSpec:
    if template_id not in _template_ids():
        raise ScaffoldFailure(
            ExitCode.USAGE_ERROR,
            "unknown-template",
            "Requested scaffold template is not bundled.",
        )
    try:
        root = resource_files("ustaad.templates.scaffold").joinpath(template_id)
        raw_manifest = root.joinpath("template.json").read_text(encoding="utf-8")
        manifest = json.loads(raw_manifest, object_pairs_hook=_pairs)
    except (OSError, UnicodeError, ValueError, TypeError):
        raise ScaffoldFailure(
            ExitCode.INPUT_ERROR,
            "invalid-template",
            "Bundled scaffold template metadata is malformed.",
        ) from None
    if not isinstance(manifest, dict):
        raise ScaffoldFailure(
            ExitCode.INPUT_ERROR,
            "invalid-template",
            "Template metadata is not an object.",
        )
    if (
        manifest.get("schema") != TEMPLATE_SCHEMA
        or manifest.get("version") != TEMPLATE_VERSION
        or manifest.get("id") != template_id
        or not isinstance(manifest.get("name"), str)
        or not isinstance(manifest.get("description"), str)
        or not isinstance(manifest.get("runtime"), str)
        or not isinstance(manifest.get("provenance"), str)
    ):
        raise ScaffoldFailure(
            ExitCode.INPUT_ERROR,
            "invalid-template",
            "Template metadata failed validation.",
        )
    files_raw = manifest.get("files")
    variables_raw = manifest.get("variables")
    requirements = manifest.get("requirements")
    if (
        not isinstance(files_raw, list)
        or not isinstance(variables_raw, list)
        or not isinstance(requirements, list)
        or len(files_raw) == 0
        or len(files_raw) > MAX_TEMPLATE_FILES
        or len(variables_raw) > MAX_VARIABLES
        or any(not isinstance(value, str) or not value for value in requirements)
    ):
        raise ScaffoldFailure(
            ExitCode.INPUT_ERROR,
            "invalid-template",
            "Template file or variable metadata is invalid.",
        )
    names: set[str] = set()
    for item in variables_raw:
        if not isinstance(item, dict):
            raise ScaffoldFailure(
                ExitCode.INPUT_ERROR,
                "invalid-template",
                "Template variable metadata is invalid.",
            )
        name = item.get("name")
        if (
            not isinstance(name, str)
            or not _VARIABLE_RE.fullmatch(name)
            or name in names
        ):
            raise ScaffoldFailure(
                ExitCode.INPUT_ERROR,
                "invalid-template",
                "Template variable names are invalid or duplicated.",
            )
        if not isinstance(item.get("description"), str) or not isinstance(
            item.get("required"), bool
        ):
            raise ScaffoldFailure(
                ExitCode.INPUT_ERROR,
                "invalid-template",
                "Template variable metadata is incomplete.",
            )
        names.add(name)
    seen: set[str] = set()
    payloads: list[tuple[str, bytes]] = []
    total = 0
    for item in files_raw:
        try:
            relative = _safe_template_rel(item)
        except ValueError:
            raise ScaffoldFailure(
                ExitCode.INPUT_ERROR,
                "invalid-template",
                "Template file paths are unsafe.",
            ) from None
        key = unicodedata.normalize("NFC", relative).casefold()
        if key in seen or relative == "template.json":
            raise ScaffoldFailure(
                ExitCode.INPUT_ERROR, "invalid-template", "Template file paths collide."
            )
        seen.add(key)
        try:
            payload = root.joinpath(*relative.split("/")).read_bytes()
        except (OSError, UnicodeError):
            raise ScaffoldFailure(
                ExitCode.INPUT_ERROR,
                "invalid-template",
                "A bundled template file is unavailable.",
            ) from None
        if len(payload) > MAX_TEMPLATE_FILE_BYTES:
            raise ScaffoldFailure(
                ExitCode.SAFETY_REFUSAL,
                "template-limit",
                "A bundled template file exceeds the size limit.",
            )
        try:
            payload.decode("utf-8")
        except UnicodeDecodeError:
            raise ScaffoldFailure(
                ExitCode.INPUT_ERROR,
                "invalid-template",
                "Template files must be UTF-8 text.",
            ) from None
        total += len(payload)
        if total > MAX_TEMPLATE_TOTAL_BYTES:
            raise ScaffoldFailure(
                ExitCode.SAFETY_REFUSAL,
                "template-limit",
                "Bundled template exceeds the size limit.",
            )
        payloads.append((relative, payload))
    return TemplateSpec(manifest, tuple(payloads))


def _validate_value(name: str, value: str) -> str:
    if (
        not value
        or len(value) > MAX_VARIABLE_LENGTH
        or any(ord(char) < 32 for char in value)
    ):
        raise ScaffoldFailure(
            ExitCode.USAGE_ERROR,
            "invalid-variable",
            "Scaffold variables must be bounded text values.",
        )
    if any(char in value for char in ("/", "\\", ":", "\x00")):
        raise ScaffoldFailure(
            ExitCode.SAFETY_REFUSAL,
            "unsafe-variable",
            "Scaffold variables cannot contain path separators.",
        )
    if name == "project_name" and not _NAME_RE.fullmatch(value):
        raise ScaffoldFailure(
            ExitCode.USAGE_ERROR,
            "invalid-project-name",
            "Project name must be a portable identifier.",
        )
    if name == "project_name" and value.casefold() in _WINDOWS_RESERVED:
        raise ScaffoldFailure(
            ExitCode.USAGE_ERROR,
            "invalid-project-name",
            "Project name uses a reserved filesystem name.",
        )
    if name == "package_name" and not _PACKAGE_RE.fullmatch(value):
        raise ScaffoldFailure(
            ExitCode.USAGE_ERROR,
            "invalid-package-name",
            "Package name must be a portable Python identifier.",
        )
    return value


def _variables(spec: TemplateSpec, raw: object) -> dict[str, str]:
    supplied: dict[str, str] = {}
    values = raw if isinstance(raw, (list, tuple)) else ()
    for item in values:
        if not isinstance(item, str) or "=" not in item:
            raise ScaffoldFailure(
                ExitCode.USAGE_ERROR,
                "invalid-variable",
                "Variables must use NAME=VALUE syntax.",
            )
        name, value = item.split("=", 1)
        if not _VARIABLE_RE.fullmatch(name) or name in supplied:
            raise ScaffoldFailure(
                ExitCode.USAGE_ERROR,
                "invalid-variable",
                "Variable names are invalid or duplicated.",
            )
        supplied[name] = _validate_value(name, value)
    metadata = spec.metadata.get("variables")
    assert isinstance(metadata, list)
    allowed = {
        item["name"]
        for item in metadata
        if isinstance(item, dict) and isinstance(item.get("name"), str)
    }
    if set(supplied) - allowed:
        raise ScaffoldFailure(
            ExitCode.USAGE_ERROR,
            "unknown-variable",
            "A requested scaffold variable is not supported by the template.",
        )
    project_name = supplied.get("project_name")
    if project_name is None:
        raise ScaffoldFailure(
            ExitCode.USAGE_ERROR, "missing-project-name", "project_name is required."
        )
    if "package_name" in allowed and "package_name" not in supplied:
        supplied["package_name"] = project_name.lower().replace("-", "_")
    for item in metadata:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        if not isinstance(name, str):
            continue
        if name not in supplied and isinstance(item.get("default"), str):
            supplied[name] = _validate_value(name, str(item["default"]))
        if item.get("required") is True and name not in supplied:
            raise ScaffoldFailure(
                ExitCode.USAGE_ERROR,
                "missing-variable",
                "A required scaffold variable is missing.",
            )
    return supplied


def _render_text(payload: bytes, variables: dict[str, str]) -> bytes:
    try:
        text = payload.decode("utf-8")
    except UnicodeDecodeError:
        raise ScaffoldFailure(
            ExitCode.INPUT_ERROR,
            "invalid-template",
            "Template content is not valid UTF-8.",
        ) from None

    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in variables:
            raise ScaffoldFailure(
                ExitCode.USAGE_ERROR,
                "unresolved-variable",
                "Template contains an unsupported variable.",
            )
        return variables[name]

    rendered = _PLACEHOLDER_RE.sub(replace, text)
    if _ANY_PLACEHOLDER_RE.search(rendered):
        raise ScaffoldFailure(
            ExitCode.USAGE_ERROR,
            "unresolved-variable",
            "Template contains an unresolved variable.",
        )
    return rendered.encode("utf-8")


def _resolve_destination(ctx: ExecutionContext, raw: str) -> Path:
    if not raw or not raw.strip():
        raise ScaffoldFailure(
            ExitCode.USAGE_ERROR,
            "missing-destination",
            "An explicit destination is required.",
        )
    candidate = Path(raw)
    if ".." in candidate.parts or (not candidate.is_absolute() and candidate.anchor):
        raise ScaffoldFailure(
            ExitCode.SAFETY_REFUSAL,
            "unsafe-destination",
            "Destination traversal is not allowed.",
        )
    path = Path(
        os.path.abspath(
            str(candidate if candidate.is_absolute() else ctx.cwd / candidate)
        )
    )
    try:
        local(path)
    except Refused:
        raise ScaffoldFailure(
            ExitCode.SAFETY_REFUSAL, "unsafe-destination", "Destination path is unsafe."
        ) from None
    if (
        path == path.parent
        or path == Path.home()
        or path == ctx.root
        or not path.is_relative_to(ctx.root)
    ):
        raise ScaffoldFailure(
            ExitCode.SAFETY_REFUSAL,
            "unsafe-destination",
            "Destination must be a child of the authorized workspace.",
        )
    if is_protected_path(path) or any(
        path.is_relative_to(item) for item in ctx.protected
    ):
        raise ScaffoldFailure(
            ExitCode.SAFETY_REFUSAL,
            "protected-destination",
            "Destination is protected.",
        )
    if str(path) not in {str(item) for item in ctx.grants.targets}:
        raise ScaffoldFailure(
            ExitCode.SAFETY_REFUSAL,
            "destination-authorization",
            "Destination is not explicitly authorized.",
        )
    try:
        directory(path.parent)
    except (OSError, Refused):
        raise ScaffoldFailure(
            ExitCode.SAFETY_REFUSAL,
            "unsafe-destination",
            "Destination cannot be inspected safely.",
        ) from None
    try:
        existing = path.lstat()
    except FileNotFoundError:
        return path
    except OSError:
        raise ScaffoldFailure(
            ExitCode.SAFETY_REFUSAL,
            "unsafe-destination",
            "Destination cannot be inspected safely.",
        ) from None
    if linked(existing):
        raise ScaffoldFailure(
            ExitCode.SAFETY_REFUSAL,
            "unsafe-destination",
            "Destination uses an unsafe filesystem redirection.",
        )
    return path


def _plan(
    ctx: ExecutionContext, template_id: str, raw_destination: str, raw_variables: object
) -> GeneratedPlan:
    spec = _load_spec(template_id)
    variables = _variables(spec, raw_variables)
    destination = _resolve_destination(ctx, raw_destination)
    rendered: list[tuple[str, bytes]] = []
    seen: set[str] = set()
    directories: set[str] = set()
    for raw_path, payload in spec.files:
        path = _PLACEHOLDER_RE.sub(
            lambda match: variables.get(match.group(1), match.group(0)), raw_path
        )
        path = _safe_generated_rel(path)
        key = unicodedata.normalize("NFC", path).casefold()
        if key in seen:
            raise ScaffoldFailure(
                ExitCode.SAFETY_REFUSAL,
                "path-collision",
                "Rendered template paths collide.",
            )
        seen.add(key)
        parts = path.split("/")
        directories.update("/".join(parts[:index]) for index in range(1, len(parts)))
        rendered.append((path, _render_text(payload, variables)))
    conflicts: list[str] = []
    if destination.exists():
        conflicts.append("destination-exists")
    validation: list[str] = []
    if not directories and not rendered:
        validation.append("template-empty")
    return GeneratedPlan(
        spec,
        destination,
        variables,
        tuple(sorted(rendered)),
        tuple(sorted(item for item in directories if item)),
        tuple(conflicts),
        tuple(validation),
    )


def _plan_data(plan: GeneratedPlan) -> dict[str, object]:
    return {
        "template": plan.spec.metadata.get("id"),
        "destination": str(plan.destination),
        "variable_names": sorted(plan.variables),
        "files": [path for path, _ in plan.files],
        "directories": list(plan.directories),
        "file_count": len(plan.files),
        "directory_count": len(plan.directories) + 1,
        "conflicts": list(plan.conflicts),
        "validation": {
            "valid": not plan.validation and not plan.conflicts,
            "issues": list(plan.validation),
        },
    }


def run_list(
    ctx: ExecutionContext, _target: str = ".", **_options: object
) -> CommandResult:
    try:
        records: list[dict[str, object]] = []
        for template_id in _template_ids():
            spec = _load_spec(template_id)
            metadata = spec.metadata
            records.append(
                {
                    "id": template_id,
                    "name": metadata["name"],
                    "description": metadata["description"],
                    "runtime": metadata["runtime"],
                    "requirements": metadata["requirements"],
                }
            )
        return _result(
            ctx,
            "Bundled scaffold templates listed.",
            {"templates": records, "count": len(records)},
            outcomes=(Outcome(0, "templates", "read"),),
        )
    except ScaffoldFailure as failure:
        return _failure(ctx, failure)


def run_inspect(
    ctx: ExecutionContext, template_id: str, **_options: object
) -> CommandResult:
    try:
        spec = _load_spec(template_id)
        files = [path for path, _ in spec.files]
        directories = sorted(
            {
                "/".join(path.split("/")[:index])
                for path in files
                for index in range(1, len(path.split("/")))
            }
        )
        metadata = dict(spec.metadata)
        metadata["expected_files"] = files
        metadata["directory_structure"] = directories
        metadata["declared_dependencies"] = metadata.get("requirements", [])
        return _result(
            ctx,
            "Scaffold template inspected.",
            {"template": metadata},
            outcomes=(Outcome(0, template_id, "read"),),
        )
    except ScaffoldFailure as failure:
        return _failure(ctx, failure)


def run_preview(
    ctx: ExecutionContext, template_id: str, **options: object
) -> CommandResult:
    try:
        plan = _plan(
            ctx,
            template_id,
            str(options.get("destination", "")),
            options.get("variables", ()),
        )
        data = _plan_data(plan)
        findings = tuple(
            Finding("destination-conflict", "error", item) for item in plan.conflicts
        )
        return _result(
            ctx,
            "Scaffold generation preview completed without writing.",
            data,
            findings=findings,
            outcomes=(Outcome(0, str(plan.destination), "planned"),),
            limitations=("Preview performs zero persistent writes.",),
        )
    except ScaffoldFailure as failure:
        return _failure(ctx, failure)


def _create_directory(
    ctx: ExecutionContext,
    path: Path,
    plan: Plan,
    owned: list[tuple[Path, tuple[int, int]]],
) -> None:
    check_effect(ctx, plan)
    ctx.budget.charge("files", 1)
    path.mkdir()
    current = path.lstat()
    owned.append((path, identity(current)))
    if linked(current) or not stat.S_ISDIR(current.st_mode):
        raise Refused("created directory changed")


def _create_files(
    ctx: ExecutionContext,
    plan: GeneratedPlan,
    owned_files: list[tuple[Path, tuple[int, int]]],
    owned_dirs: list[tuple[Path, tuple[int, int]]],
) -> list[str]:
    destination_plan = Plan(
        Effect.CREATE,
        plan.destination,
        confirmed=True,
        recursive=True,
        recursive_write=True,
    )
    permit = authorize(ctx, destination_plan)
    if permit is None:
        raise Refused("creation intent")
    permit.consume(Effect.CREATE)
    destination = plan.destination
    destination.mkdir()
    destination_stat = destination.lstat()
    owned_dirs.append((destination, identity(destination_stat)))
    if linked(destination_stat) or not stat.S_ISDIR(destination_stat.st_mode):
        raise Refused("created destination changed")
    for relative in plan.directories:
        path = destination.joinpath(*relative.split("/"))
        _create_directory(ctx, path, destination_plan, owned_dirs)
    created: list[str] = []
    for relative, payload in plan.files:
        check_effect(ctx, destination_plan)
        path = destination.joinpath(*relative.split("/"))
        ctx.budget.charge("files", 1)
        ctx.budget.charge("output_bytes", len(payload))
        fd = os.open(
            path,
            os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0),
            0o600,
        )
        expected_identity = identity(os.fstat(fd))
        owned_files.append((path, expected_identity))
        try:
            with os.fdopen(fd, "wb") as stream:
                if stream.write(payload) != len(payload):
                    raise OSError("short write")
                stream.flush()
                os.fsync(stream.fileno())
                current = os.fstat(stream.fileno())
            if (
                linked(current)
                or not stat.S_ISREG(current.st_mode)
                or current.st_nlink != 1
                or current.st_size != len(payload)
                or identity(current) != expected_identity
            ):
                raise Refused("created file changed")
            created.append(relative)
        except BaseException:
            raise
    return created


def _cleanup_owned(
    owned_files: list[tuple[Path, tuple[int, int]]],
    owned_dirs: list[tuple[Path, tuple[int, int]]],
) -> bool:
    uncertain = False
    for path, expected in reversed(owned_files):
        try:
            current = path.lstat()
            if (
                linked(current)
                or identity(current) != expected
                or current.st_nlink != 1
            ):
                uncertain = True
            else:
                path.unlink()
        except OSError:
            uncertain = True
    for path, expected in reversed(owned_dirs):
        try:
            current = path.lstat()
            if (
                linked(current)
                or not stat.S_ISDIR(current.st_mode)
                or identity(current) != expected
            ):
                uncertain = True
            else:
                path.rmdir()
        except OSError:
            uncertain = True
    return uncertain


def run_create(
    ctx: ExecutionContext, template_id: str, **options: object
) -> CommandResult:
    owned_files: list[tuple[Path, tuple[int, int]]] = []
    owned_dirs: list[tuple[Path, tuple[int, int]]] = []
    try:
        plan = _plan(
            ctx,
            template_id,
            str(options.get("destination", "")),
            options.get("variables", ()),
        )
        if not bool(options.get("confirm", False)):
            raise ScaffoldFailure(
                ExitCode.SAFETY_REFUSAL,
                "confirmation-required",
                "Creation requires explicit confirmation.",
            )
        if plan.conflicts or plan.validation:
            raise ScaffoldFailure(
                ExitCode.SAFETY_REFUSAL,
                "generation-conflict",
                "Scaffold destination or plan is not safe to create.",
            )
        created = _create_files(ctx, plan, owned_files, owned_dirs)
        return _result(
            ctx,
            "Scaffold project created without executing generated code.",
            {
                "template": template_id,
                "destination": str(plan.destination),
                "created_files": created,
                "file_count": len(created),
            },
            outcomes=(Outcome(0, str(plan.destination), "committed", ("created",)),),
        )
    except ScaffoldFailure as failure:
        return _failure(ctx, failure)
    except (OSError, Refused, InvalidContent, KeyboardInterrupt) as exc:
        uncertain = False
        uncertain = _cleanup_owned(owned_files, owned_dirs)
        return _result(
            ctx,
            "Scaffold creation failed before a complete project was created.",
            {"partial": True, "cleanup_uncertain": uncertain},
            errors=(
                Cause(
                    1,
                    0,
                    ExitCode.SAFETY_REFUSAL
                    if isinstance(exc, Refused)
                    else ExitCode.INPUT_ERROR,
                    "creation-failed",
                ),
            ),
            outcomes=(Outcome(0, "scaffold", "uncertain" if uncertain else "failed"),),
            limitations=("Generated code was not executed.",),
        )


def _validate_config(path: Path, payload: bytes) -> str | None:
    try:
        if path.name == "package.json":
            value: object = json.loads(payload.decode("utf-8"))
            if not isinstance(value, dict):
                return "package.json must contain an object"
        elif path.name == "pyproject.toml":
            tomllib.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, tomllib.TOMLDecodeError):
        return "configuration syntax is malformed"
    return None


def run_validate(
    ctx: ExecutionContext, target: str, **options: object
) -> CommandResult:
    if target in _template_ids():
        try:
            spec = _load_spec(target)
            sample_variables = _variables(spec, ("project_name=example-project",))
            for path, payload in spec.files:
                rendered_path = _PLACEHOLDER_RE.sub(
                    lambda match: sample_variables.get(match.group(1), match.group(0)),
                    path,
                )
                issue = _validate_config(
                    Path(rendered_path), _render_text(payload, sample_variables)
                )
                if issue:
                    raise ScaffoldFailure(
                        ExitCode.INPUT_ERROR, "invalid-template", issue
                    )
            return _result(
                ctx,
                "Bundled scaffold template is valid.",
                {"valid": True, "template": target, "file_count": len(spec.files)},
                outcomes=(Outcome(0, target, "read"),),
            )
        except ScaffoldFailure as failure:
            return _failure(ctx, failure)
    try:
        raw = Path(target)
        path = raw if raw.is_absolute() else ctx.cwd / raw
        traversal = traverse_read_only(
            str(path),
            ctx,
            TraversalOptions(
                include_hidden=True,
                use_default_excludes=False,
                use_gitignore=False,
                max_depth=32,
            ),
        )
        files = {
            entry.rel_path.replace("\\", "/"): entry
            for entry in traversal.entries
            if not entry.is_dir
        }
        issues: list[str] = []
        if (
            not _NAME_RE.fullmatch(path.name)
            or path.name.casefold() in _WINDOWS_RESERVED
        ):
            issues.append("invalid-project-directory-name")
        expected_template = options.get("template")
        if isinstance(expected_template, str) and expected_template:
            spec = _load_spec(expected_template)
            expected_variables = _variables(spec, options.get("variables", ()))
            for relative, _ in spec.files:
                rendered = _PLACEHOLDER_RE.sub(
                    lambda match: expected_variables.get(
                        match.group(1), match.group(0)
                    ),
                    relative,
                )
                if rendered not in files:
                    issues.append("missing:" + rendered)
        for relative, entry in files.items():
            payload = read_traversed_file_bounded(
                entry,
                ctx,
                max_file_bytes=min(
                    MAX_TEMPLATE_FILE_BYTES, ctx.budget.limits.input_bytes
                ),
            )
            if "{{" in payload.decode(
                "utf-8", errors="replace"
            ) or "}}" in payload.decode("utf-8", errors="replace"):
                issues.append("unresolved-placeholder:" + relative)
            config_issue = _validate_config(Path(relative), payload)
            if config_issue:
                issues.append(relative + ":" + config_issue)
        if not traversal.complete:
            issues.append("incomplete-traversal")
        return _result(
            ctx,
            "Generated project validation completed without execution.",
            {
                "valid": not issues,
                "target": str(path),
                "file_count": len(files),
                "issues": issues[:100],
            },
            findings=tuple(
                Finding("validation", "error", issue) for issue in issues[:100]
            ),
            limitations=("Validation does not establish runtime correctness.",),
            outcomes=(Outcome(0, str(path), "read"),),
        )
    except (OSError, Refused, TraversalFailure, ScaffoldFailure) as exc:
        if isinstance(exc, ScaffoldFailure):
            return _failure(ctx, exc)
        return _result(
            ctx,
            "Generated project could not be validated safely.",
            {},
            errors=(Cause(0, 0, ExitCode.INPUT_ERROR, "validation-input"),),
        )
