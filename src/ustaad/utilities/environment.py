"""Bounded, read-only environment configuration analysis."""
# Dynamic environment and manifest schemas are intentionally JSON-shaped.
# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false, reportArgumentType=false, reportUnknownMemberType=false, reportGeneralTypeIssues=false

from __future__ import annotations

import os
import re
import shutil
from dataclasses import replace
from pathlib import Path
from typing import Any

from ustaad.core.contracts import CommandResult, ExecutionContext, Finding
from ustaad.core.limits import Refused
from ustaad.core.paths import matches_target, within_scope
from ustaad.core.traversal import (
    TraversalFailure,
    inspect_target_entry,
    read_traversed_file_bounded,
)
from ustaad.exit_codes import ExitCode
from ustaad.utilities import project

_DECL = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$")
_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)")
_PLACEHOLDER = re.compile(
    r"^(?:\$\{[^}]+\}|\$[A-Za-z_][A-Za-z0-9_]*|<[^>]+>|CHANGE_ME|TODO|REPLACE_ME|your[-_].*)$",
    re.I,
)


def _path(ctx: ExecutionContext, value: str) -> Path:
    p = Path(value)
    if not p.is_absolute() and p.anchor:
        raise Refused("ambiguous path")
    p = ctx.cwd / p
    if not within_scope(p, ctx.root):
        raise Refused("scope")
    return p


def parse_file(ctx: ExecutionContext, filename: str) -> dict[str, Any]:
    path = _path(ctx, filename)
    entry = inspect_target_entry(str(path), ctx)
    if entry.is_dir:
        raise TraversalFailure(
            ExitCode.INPUT_ERROR, "file-required", "Expected an environment file."
        )
    raw = read_traversed_file_bounded(entry, ctx, max_file_bytes=1_048_576)
    values: dict[str, str] = {}
    duplicates: list[str] = []
    malformed: list[int] = []
    for number, line in enumerate(raw.decode("utf-8-sig").splitlines(), 1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = _DECL.match(line)
        if not match:
            malformed.append(number)
            continue
        key, value = match.groups()
        if key in values:
            duplicates.append(key)
        values[key] = value.strip().strip('"').strip("'")
    refs = {
        key: tuple(a or b for a, b in _REF.findall(value))
        for key, value in values.items()
    }
    unresolved: set[str] = set()
    cycles: set[str] = set()

    def visit(key: str, stack: tuple[str, ...] = ()) -> None:
        if key in stack:
            cycles.update(stack[stack.index(key) :])
            return
        for ref in refs.get(key, ()):
            if ref not in values:
                unresolved.add(ref)
            else:
                visit(ref, (*stack, key))

    for key in values:
        visit(key)
    return {
        "path": str(path.relative_to(ctx.root).as_posix()),
        "keys": tuple(sorted(values)),
        "values": values,
        "malformed_lines": tuple(malformed),
        "duplicates": tuple(sorted(set(duplicates))),
        "unresolved": tuple(sorted(unresolved)),
        "cycles": tuple(sorted(cycles)),
    }


def _result(
    ctx: ExecutionContext,
    message: str,
    data: dict[str, object],
    findings: list[Finding] | None = None,
    limitations: tuple[str, ...] = (),
) -> CommandResult:
    return CommandResult(
        ctx.command_id,
        message=message,
        data=tuple(data.items()),
        findings=tuple(
            replace(f, code=ExitCode.VALIDATION_FAILURE) if f.severity == "error" else f
            for f in findings or ()
        ),
        limitations=limitations,
        summary_items=tuple((k, str(v)) for k, v in data.items()),
    )


def run_check(
    ctx: ExecutionContext, target: str = ".env", **_: object
) -> CommandResult:
    parsed = parse_file(ctx, target)
    findings: list[Finding] = []
    for line in parsed["malformed_lines"]:
        findings.append(Finding("malformed-declaration", "error", f"line {line}"))
    for key in parsed["duplicates"]:
        findings.append(Finding("duplicate-key", "error", key))
    for key in parsed["unresolved"]:
        findings.append(Finding("unresolved-reference", "warning", key))
    for key in parsed["cycles"]:
        findings.append(Finding("circular-reference", "error", key))
    for key, value in parsed["values"].items():
        if value == "":
            findings.append(Finding("empty-value", "warning", key))
        elif _PLACEHOLDER.fullmatch(value):
            findings.append(Finding("placeholder", "warning", key))
    safe = {
        k: parsed[k]
        for k in (
            "path",
            "keys",
            "malformed_lines",
            "duplicates",
            "unresolved",
            "cycles",
        )
    }
    return _result(ctx, "Environment configuration checked.", safe, findings)


def run_compare(
    ctx: ExecutionContext, target: str, other: str, **_: object
) -> CommandResult:
    left, right = parse_file(ctx, target), parse_file(ctx, other)
    a, b = left["values"], right["values"]
    common = set(a) & set(b)
    data = {
        "left": left["path"],
        "right": right["path"],
        "missing": sorted(set(a) - set(b)),
        "additional": sorted(set(b) - set(a)),
        "changed": sorted(
            k for k in common if a[k] != b[k] and a[k] != "" and b[k] != ""
        ),
        "unchanged": sorted(k for k in common if a[k] == b[k] and a[k] != ""),
        "empty": sorted(k for k in common if not a[k] or not b[k]),
    }
    return _result(ctx, "Environment files compared without exposing values.", data)


def run_missing(
    ctx: ExecutionContext,
    target: str,
    required: tuple[str, ...] = (),
    reference: str | None = None,
    process_env: bool = False,
    **_: object,
) -> CommandResult:
    parsed = parse_file(ctx, target)
    names = set(required)
    if reference:
        names.update(parse_file(ctx, reference)["keys"])
    actual = os.environ if process_env else parsed["values"]
    missing = sorted(k for k in names if k not in actual)
    empty = sorted(k for k in names if k in actual and actual[k] == "")
    placeholders = sorted(
        k for k in names if k in actual and _PLACEHOLDER.fullmatch(str(actual[k]))
    )
    return _result(
        ctx,
        "Required environment variables checked.",
        {
            "source": "process" if process_env else parsed["path"],
            "missing": missing,
            "empty": empty,
            "placeholders": placeholders,
        },
    )


def run_dependencies(
    ctx: ExecutionContext,
    target: str = ".",
    probe: tuple[str, ...] = (),
    **options: object,
) -> CommandResult:
    path = _path(ctx, target)
    if not ctx.grants.recursive:
        raise Refused("recursive")
    if not inspect_target_entry(str(path), ctx).is_dir:
        raise TraversalFailure(
            ExitCode.INPUT_ERROR, "directory-required", "Expected a project directory."
        )
    audit = project.run_audit(ctx, str(path), **options)
    report = dict(audit.data)
    data = {**report["detect"], **report["dependencies"]}
    tools = {name: bool(shutil.which(name)) for name in probe[:16]}
    result = _result(
        ctx,
        "Environment dependencies inspected.",
        {
            "runtimes": data.get("runtimes", []),
            "package_managers": data.get("package_managers", []),
            "manifests": data.get("manifests", []),
            "manifest_errors": data.get("manifest_errors", []),
            "tools": tools,
            "virtual_environment": any(
                (path / marker).exists() for marker in (".venv", "venv")
            ),
        },
    )
    return replace(
        result,
        skipped=audit.skipped,
        warnings=audit.warnings,
        limitations=audit.limitations,
    )


def run_doctor(
    ctx: ExecutionContext, target: str = ".env", **options: object
) -> CommandResult:
    check = run_check(ctx, target, **options)
    # A file grant alone never authorizes a project scan.
    if ctx.grants.recursive and any(
        matches_target(ctx.root, p) for p in ctx.grants.targets
    ):
        dep = run_dependencies(ctx, str(ctx.root), **options)
        message = "Environment doctor report complete."
    else:
        message = (
            "Configuration checked. Project dependencies skipped without a "
            "recursive project grant. Run env dependencies separately."
        )
        dep = CommandResult(
            ctx.command_id,
            skipped=(("dependencies", "project-scope-unavailable"),),
            limitations=(message,),
        )
    findings = list(check.findings)
    findings.extend(
        Finding("manifest-error", "warning", str(x))
        for x in dict(dep.data).get("manifest_errors", [])
    )
    rec = (
        ["Resolve error findings before starting the project."]
        if any(f.severity == "error" for f in findings)
        else []
    )
    result = _result(
        ctx,
        message,
        {
            "severity_counts": {
                s: sum(f.severity == s for f in findings)
                for s in ("error", "warning", "info")
            },
            "recommendations": rec,
            "configuration": dict(check.data),
            "dependencies": dict(dep.data),
        },
        findings,
    )
    return replace(
        result, skipped=dep.skipped, warnings=dep.warnings, limitations=dep.limitations
    )
