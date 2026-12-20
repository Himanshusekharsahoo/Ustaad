"""Bounded, offline dependency graph and metadata analysis."""

# Dependency documents are dynamic, bounded JSON/TOML/YAML-like records.
# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false, reportArgumentType=false, reportUnknownMemberType=false, reportAttributeAccessIssue=false, reportGeneralTypeIssues=false, reportIndexIssue=false
from __future__ import annotations

import json
import re
import tomllib
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from ustaad.core.contracts import CommandResult, ExecutionContext, Finding
from ustaad.core.limits import Refused
from ustaad.core.traversal import (
    TraversalEntry,
    TraversalFailure,
    read_traversed_file_bounded,
)
from ustaad.utilities import project

MAX_METADATA_BYTES = 1_048_576
MAX_SOURCE_BYTES = 262_144
MAX_NODES = 2_000
MAX_DEPTH = 32
MAX_RECORDS = 1_000

SUPPORTED_FILES = frozenset(
    {
        "pyproject.toml",
        "requirements.txt",
        "requirements-dev.txt",
        "package.json",
        "package-lock.json",
        "npm-shrinkwrap.json",
        "yarn.lock",
        "pnpm-lock.yaml",
        "poetry.lock",
        "pipfile.lock",
        "cargo.toml",
        "cargo.lock",
        "go.mod",
        "composer.json",
        "composer.lock",
        "metadata",
    }
)

_REQ_RE = re.compile(
    r"^\s*(?P<name>@?[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)?)"
    r"(?:\[[^\]]+\])?\s*(?P<constraint>.*?)(?:\s+#.*)?$"
)
_PY_IMPORT_RE = re.compile(r"(?m)^\s*(?:from|import)\s+([A-Za-z_][A-Za-z0-9_.]*)")
_JS_IMPORT_RE = re.compile(r"(?:from\s*|(?:require|import)\s*\(\s*)[\"']([^\"']+)[\"']")
_DYNAMIC_RE = re.compile(
    r"""\b(?:importlib|__import__|import_module|require|import)\s*["']"""
)


@dataclass
class _Node:
    name: str
    constraints: list[tuple[str, str, str]] = field(default_factory=list)
    resolved: set[str] = field(default_factory=set)
    installed: set[str] = field(default_factory=set)
    licenses: set[str] = field(default_factory=set)
    categories: set[str] = field(default_factory=set)
    sources: set[str] = field(default_factory=set)
    dependencies: set[str] = field(default_factory=set)
    direct: bool = False


@dataclass
class _Model:
    root: Path
    nodes: dict[str, _Node] = field(default_factory=dict)
    direct: list[tuple[str, str, str, str]] = field(default_factory=list)
    files: dict[str, str] = field(default_factory=dict)
    entries: tuple[TraversalEntry, ...] = ()
    skipped: list[tuple[str, str]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    complete: bool = True
    ecosystems: set[str] = field(default_factory=set)


def _canon(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name.strip().casefold())


def _safe_name(value: object) -> str:
    return str(value).strip()[:256]


def _parse_requirement(raw: object) -> tuple[str, str] | None:
    if not isinstance(raw, str):
        return None
    value = raw.strip()
    if not value or value.startswith(
        ("-r ", "--", "-e ", "#", "http:", "https:", "git+", "file:")
    ):
        return None
    match = _REQ_RE.match(value)
    if not match:
        return None
    return match.group("name"), match.group("constraint").strip()


def _safe_constraint(value: str) -> str:
    if "://" in value or value.startswith(
        ("git+", "git:", "file:", "path:", "workspace:")
    ):
        return "[unsupported-reference]"
    return value[:256]


def _node(model: _Model, name: str) -> _Node:
    key = _canon(name)
    if key not in model.nodes:
        if len(model.nodes) >= MAX_NODES:
            model.complete = False
            return _Node(name=_safe_name(name))
        model.nodes[key] = _Node(name=_safe_name(name))
    return model.nodes[key]


def _declare(
    model: _Model,
    name: str,
    constraint: str,
    category: str,
    source: str,
) -> None:
    constraint = _safe_constraint(constraint)
    node = _node(model, name)
    node.constraints.append((constraint or "*", category, source))
    node.categories.add(category)
    node.sources.add(source)
    node.direct = True
    item = (_canon(name), constraint or "*", category, source)
    if item not in model.direct and len(model.direct) < MAX_RECORDS:
        model.direct.append(item)


def _resolved(
    model: _Model,
    name: str,
    version: object,
    source: str,
    *,
    installed: bool = False,
    license_name: object = None,
) -> None:
    if not isinstance(version, str) or not version.strip():
        return
    node = _node(model, name)
    if installed:
        node.installed.add(version.strip())
    else:
        node.resolved.add(version.strip())
    node.sources.add(source)
    if isinstance(license_name, str) and license_name.strip():
        node.licenses.add(license_name.strip()[:120])


def _edge(model: _Model, parent: str, child: str) -> None:
    _node(model, parent).dependencies.add(_canon(child))
    _node(model, child)


def _parse_package_json(model: _Model, rel: str, parsed: object) -> None:
    if not isinstance(parsed, dict):
        raise ValueError("package manifest must be an object")
    for key, category in (
        ("dependencies", "runtime"),
        ("devDependencies", "development"),
        ("peerDependencies", "peer"),
        ("optionalDependencies", "optional"),
    ):
        values = parsed.get(key, {})
        if isinstance(values, dict):
            for name, constraint in values.items():
                _declare(model, str(name), str(constraint), category, rel)
    model.ecosystems.add("JavaScript/TypeScript")


def _parse_pyproject(model: _Model, rel: str, parsed: object) -> None:
    if not isinstance(parsed, dict):
        raise ValueError("pyproject must be a table")
    project_data = parsed.get("project", {})
    if isinstance(project_data, dict):
        for value in project_data.get("dependencies", ()):
            parsed_req = _parse_requirement(value)
            if parsed_req:
                _declare(model, *parsed_req, "runtime", rel)
        optional = project_data.get("optional-dependencies", {})
        if isinstance(optional, dict):
            for group, values in optional.items():
                if isinstance(values, list):
                    for value in values:
                        parsed_req = _parse_requirement(value)
                        if parsed_req:
                            _declare(model, *parsed_req, f"optional:{group}", rel)
    tools = parsed.get("tool", {})
    if isinstance(tools, dict):
        poetry = tools.get("poetry", {})
        if isinstance(poetry, dict):
            values = poetry.get("dependencies", {})
            if isinstance(values, dict):
                for name, constraint in values.items():
                    if str(name).casefold() != "python":
                        _declare(model, str(name), str(constraint), "runtime", rel)
            for name, constraint in dict(poetry.get("dev-dependencies", {})).items():
                _declare(model, str(name), str(constraint), "development", rel)
        groups = tools.get("dependency-groups", {})
        if isinstance(groups, dict):
            for group, values in groups.items():
                if isinstance(values, list):
                    for value in values:
                        parsed_req = _parse_requirement(value)
                        if parsed_req:
                            _declare(model, *parsed_req, f"development:{group}", rel)
    model.ecosystems.add("Python")


def _parse_requirements(model: _Model, rel: str, text: str) -> None:
    category = "development" if "dev" in Path(rel).name.casefold() else "runtime"
    for line in text.splitlines()[:MAX_RECORDS]:
        parsed_req = _parse_requirement(line)
        if parsed_req:
            _declare(model, *parsed_req, category, rel)
    model.ecosystems.add("Python")


def _package_lock_nodes(model: _Model, rel: str, parsed: object) -> None:
    if not isinstance(parsed, dict):
        raise ValueError("lockfile must be an object")
    packages = parsed.get("packages")
    if isinstance(packages, dict):
        root = packages.get("", {})
        if isinstance(root, dict):
            for key in ("dependencies", "devDependencies", "optionalDependencies"):
                category = "development" if key == "devDependencies" else "runtime"
                values = root.get(key, {})
                if isinstance(values, dict):
                    for name, constraint in values.items():
                        _declare(model, str(name), str(constraint), category, rel)
        for package_path, record in packages.items():
            if (
                not isinstance(package_path, str)
                or not package_path.startswith("node_modules/")
                or not isinstance(record, dict)
            ):
                continue
            name = package_path.rsplit("node_modules/", 1)[1]
            if "/node_modules/" in name:
                name = name.rsplit("/node_modules/", 1)[1]
            _resolved(
                model,
                name,
                record.get("version"),
                rel,
                license_name=record.get("license"),
            )
            for key in ("dependencies", "optionalDependencies", "peerDependencies"):
                values = record.get(key, {})
                if isinstance(values, dict):
                    for child in values:
                        _edge(model, name, str(child))
    legacy = parsed.get("dependencies")
    if isinstance(legacy, dict):

        def visit(values: dict[object, object], parent: str | None = None) -> None:
            for name, record in values.items():
                if not isinstance(record, dict):
                    continue
                child = str(name)
                _resolved(
                    model,
                    child,
                    record.get("version"),
                    rel,
                    license_name=record.get("license"),
                )
                if parent:
                    _edge(model, parent, child)
                nested = record.get("dependencies")
                if isinstance(nested, dict):
                    visit(nested, child)

        visit(legacy)
    model.ecosystems.add("JavaScript/TypeScript")


def _parse_poetry_lock(model: _Model, rel: str, parsed: object) -> None:
    if not isinstance(parsed, dict):
        raise ValueError("poetry lock must be a table")
    packages = parsed.get("package", [])
    if isinstance(packages, list):
        for record in packages[:MAX_NODES]:
            if not isinstance(record, dict):
                continue
            name = record.get("name")
            if not isinstance(name, str):
                continue
            _resolved(
                model,
                name,
                record.get("version"),
                rel,
                license_name=record.get("license"),
            )
            deps = record.get("dependencies", {})
            if isinstance(deps, dict):
                for child in deps:
                    _edge(model, name, str(child))
    model.ecosystems.add("Python")


def _parse_cargo_manifest(model: _Model, rel: str, parsed: object) -> None:
    if not isinstance(parsed, dict):
        raise ValueError("Cargo manifest must be a table")
    for section, category in (
        ("dependencies", "runtime"),
        ("dev-dependencies", "development"),
        ("build-dependencies", "build"),
    ):
        values = parsed.get(section, {})
        if not isinstance(values, dict):
            continue
        for name, value in values.items():
            if isinstance(value, str):
                constraint = value
            elif isinstance(value, dict):
                constraint = str(value.get("version", "[unsupported-reference]"))
            else:
                constraint = "[unsupported-reference]"
            _declare(model, str(name), constraint, category, rel)
    model.ecosystems.add("Rust")


def _parse_cargo_lock(model: _Model, rel: str, parsed: object) -> None:
    if not isinstance(parsed, dict):
        raise ValueError("Cargo lock must be a table")
    packages = parsed.get("package", [])
    if isinstance(packages, list):
        for record in packages[:MAX_NODES]:
            if not isinstance(record, dict) or not isinstance(record.get("name"), str):
                continue
            name = str(record["name"])
            _resolved(model, name, record.get("version"), rel)
            for dependency in record.get("dependencies", []):
                if isinstance(dependency, str):
                    _edge(model, name, dependency.split(" ", 1)[0])
    model.ecosystems.add("Rust")


def _parse_go_mod(model: _Model, rel: str, text: str) -> None:
    in_require = False
    for line in text.splitlines()[:MAX_RECORDS]:
        stripped = line.strip()
        if stripped.startswith("require ("):
            in_require = True
            continue
        if in_require and stripped == ")":
            in_require = False
            continue
        if stripped.startswith("require "):
            stripped = stripped[8:].strip()
        if in_require or stripped.startswith(
            ("require ", "github.com/", "golang.org/")
        ):
            parts = stripped.split()
            if len(parts) >= 2 and parts[1].startswith("v"):
                _declare(model, parts[0], parts[1], "runtime", rel)
    model.ecosystems.add("Go")


def _parse_composer(model: _Model, rel: str, parsed: object) -> None:
    if not isinstance(parsed, dict):
        raise ValueError("Composer manifest must be an object")
    for key, category in (("require", "runtime"), ("require-dev", "development")):
        values = parsed.get(key, {})
        if isinstance(values, dict):
            for name, constraint in values.items():
                _declare(model, str(name), str(constraint), category, rel)
    model.ecosystems.add("PHP")


def _parse_composer_lock(model: _Model, rel: str, parsed: object) -> None:
    if not isinstance(parsed, dict):
        raise ValueError("Composer lock must be an object")
    for group in ("packages", "packages-dev"):
        records = parsed.get(group, [])
        if not isinstance(records, list):
            continue
        for record in records[:MAX_NODES]:
            if not isinstance(record, dict) or not isinstance(record.get("name"), str):
                continue
            licenses = record.get("license")
            license_name = (
                ", ".join(str(item) for item in licenses)
                if isinstance(licenses, list)
                else licenses
            )
            _resolved(
                model,
                record["name"],
                record.get("version"),
                rel,
                license_name=license_name,
            )
            requires = record.get("require", {})
            if isinstance(requires, dict):
                for child in requires:
                    _edge(model, record["name"], str(child))
    model.ecosystems.add("PHP")


def _parse_metadata(model: _Model, rel: str, text: str) -> None:
    fields: dict[str, list[str]] = {}
    for line in text.splitlines()[:MAX_RECORDS]:
        if ": " not in line:
            continue
        key, value = line.split(": ", 1)
        fields.setdefault(key.casefold(), []).append(value.strip())
    names = fields.get("name", [])
    versions = fields.get("version", [])
    if names and versions:
        _resolved(
            model,
            names[0],
            versions[0],
            rel,
            installed=True,
            license_name=(fields.get("license") or [None])[0],
        )
        for requirement in fields.get("requires-dist", []):
            parsed_req = _parse_requirement(requirement)
            if parsed_req:
                _edge(model, names[0], parsed_req[0])
    model.ecosystems.add("Python")


def _parse_yarn(model: _Model, rel: str, text: str) -> None:
    current: list[str] = []
    version: str | None = None
    for line in [*text.splitlines(), ""]:
        if line and not line.startswith((" ", "\t")) and line.rstrip().endswith(":"):
            current = [part.strip().strip('"') for part in line[:-1].split(",")]
            version = None
        elif line.strip().startswith("version "):
            version = line.split(" ", 1)[1].strip().strip('"')
        elif not line.strip() and current:
            for selector in current:
                parsed_req = _parse_requirement(selector)
                if parsed_req:
                    _declare(model, parsed_req[0], parsed_req[1], "runtime", rel)
                    _resolved(model, parsed_req[0], version, rel)
            current = []
    model.ecosystems.add("JavaScript/TypeScript")


def _load_model(ctx: ExecutionContext, target: str) -> _Model:
    root, entries, skipped, complete = project.scan(ctx, target, include_hidden=True)
    model = _Model(root=root, entries=entries, complete=complete)
    model.skipped.extend(skipped[:MAX_RECORDS])
    relevant: dict[str, tuple[TraversalEntry, str]] = {}
    for entry in entries:
        if entry.size > MAX_METADATA_BYTES:
            model.skipped.append(
                (
                    str(entry.path.relative_to(root)).replace("\\", "/"),
                    "oversized-metadata",
                )
            )
            model.complete = False
            continue
        rel = str(entry.path.relative_to(root)).replace("\\", "/")
        if entry.path.name.casefold() not in SUPPORTED_FILES:
            continue
        try:
            raw = read_traversed_file_bounded(
                entry, ctx, max_file_bytes=MAX_METADATA_BYTES
            )
            text = raw.decode("utf-8-sig")
            model.files[rel] = text
            relevant[rel] = (entry, text)
        except (OSError, UnicodeError, Refused, TraversalFailure) as exc:
            model.errors.append(
                f"{rel}: unreadable or malformed metadata ({type(exc).__name__})"
            )
            model.complete = False
    for rel, (_, text) in relevant.items():
        name = Path(rel).name.casefold()
        try:
            if name == "package.json":
                _parse_package_json(model, rel, json.loads(text))
            elif name in {"package-lock.json", "npm-shrinkwrap.json"}:
                _package_lock_nodes(model, rel, json.loads(text))
            elif name == "pyproject.toml":
                _parse_pyproject(model, rel, tomllib.loads(text))
            elif name == "poetry.lock":
                _parse_poetry_lock(model, rel, tomllib.loads(text))
            elif name == "cargo.toml":
                _parse_cargo_manifest(model, rel, tomllib.loads(text))
            elif name == "cargo.lock":
                _parse_cargo_lock(model, rel, tomllib.loads(text))
            elif name == "go.mod":
                _parse_go_mod(model, rel, text)
            elif name == "composer.json":
                _parse_composer(model, rel, json.loads(text))
            elif name == "composer.lock":
                _parse_composer_lock(model, rel, json.loads(text))
            elif name in {"requirements.txt", "requirements-dev.txt"}:
                _parse_requirements(model, rel, text)
            elif name == "metadata":
                _parse_metadata(model, rel, text)
            elif name == "yarn.lock":
                _parse_yarn(model, rel, text)
        except (
            ValueError,
            TypeError,
            KeyError,
            json.JSONDecodeError,
            tomllib.TOMLDecodeError,
        ) as exc:
            model.errors.append(
                f"{rel}: malformed dependency metadata ({type(exc).__name__})"
            )
            model.complete = False
    return model


def _node_data(node: _Node) -> dict[str, object]:
    declared = sorted({constraint for constraint, _, _ in node.constraints})
    return {
        "name": node.name,
        "constraints": declared,
        "resolved_versions": sorted(node.resolved),
        "installed_versions": sorted(node.installed),
        "categories": sorted(node.categories),
        "sources": sorted(node.sources),
        "direct": node.direct,
        "dependencies": sorted(node.dependencies),
        "licenses": sorted(node.licenses),
    }


def _model_data(model: _Model) -> dict[str, object]:
    return {
        "root": str(model.root),
        "ecosystems": sorted(model.ecosystems),
        "nodes": {
            key: _node_data(model.nodes[key]) for key in sorted(model.nodes)[:MAX_NODES]
        },
        "direct": [
            {
                "name": model.nodes[name].name if name in model.nodes else name,
                "constraint": constraint,
                "category": category,
                "source": source,
            }
            for name, constraint, category, source in model.direct
        ],
        "files": sorted(model.files),
        "manifest_errors": sorted(model.errors),
        "complete": model.complete,
        "skipped": [
            {"path": path, "reason": reason}
            for path, reason in model.skipped[:MAX_RECORDS]
        ],
    }


def _result(
    ctx: ExecutionContext,
    message: str,
    data: dict[str, object],
    findings: list[Finding] | None = None,
) -> CommandResult:
    return CommandResult(
        ctx.command_id,
        message=message,
        findings=tuple(findings or ()),
        data=tuple(data.items()),
        skipped=tuple(
            (str(item.get("path", "")), str(item.get("reason", "unknown")))
            for item in data.get("skipped", [])
            if isinstance(item, dict)
        ),
        limitations=tuple(str(item) for item in data.get("limitations", [])),
        summary_items=tuple(
            (key, str(value))
            for key, value in data.items()
            if isinstance(value, (str, int, bool))
        ),
    )


def _error(
    ctx: ExecutionContext, message: str, kind: str = "dependency-analysis"
) -> CommandResult:
    from ustaad.core.contracts import Cause
    from ustaad.exit_codes import ExitCode

    return CommandResult(
        ctx.command_id,
        errors=(Cause(0, 0, ExitCode.INPUT_ERROR, kind),),
        message=message,
    )


def _roots(model: _Model, include_dev: bool) -> list[str]:
    roots: list[str] = []
    for name, _, category, _ in model.direct:
        if not include_dev and category.startswith("development"):
            continue
        if name not in roots:
            roots.append(name)
    return sorted(roots)


def _tree_node(
    model: _Model,
    name: str,
    depth: int,
    max_depth: int,
    stack: tuple[str, ...],
) -> dict[str, object]:
    node = model.nodes.get(name)
    if node is None:
        return {"name": name, "status": "unresolved", "children": []}
    item = _node_data(node)
    item["name"] = node.name
    if name in stack:
        item["cycle"] = True
        item["children"] = []
        return item
    if depth >= max_depth:
        item["truncated"] = bool(node.dependencies)
        item["children"] = []
        return item
    item["children"] = [
        _tree_node(model, child, depth + 1, max_depth, (*stack, name))
        for child in sorted(node.dependencies)[:MAX_RECORDS]
    ]
    return item


def _common_data(model: _Model) -> dict[str, object]:
    data = _model_data(model)
    data["limitations"] = [
        "Analysis is offline and heuristic; it does not validate packages, "
        "licenses, or security.",
    ]
    if not model.complete:
        data["limitations"].append(
            "Some dependency metadata or files could not be analyzed."
        )
    return data


def run_tree(
    ctx: ExecutionContext,
    target: str = ".",
    depth: int = 3,
    include_dev: bool = False,
    **_: object,
) -> CommandResult:
    try:
        model = _load_model(ctx, target)
        depth = max(0, min(depth, MAX_DEPTH))
        roots = _roots(model, include_dev)
        data = _common_data(model)
        data.update(
            {
                "depth": depth,
                "include_development": include_dev,
                "tree": [
                    _tree_node(model, name, 0, depth, ())
                    for name in roots[:MAX_RECORDS]
                ],
                "roots": roots,
                "cycles": sorted(
                    node.name
                    for node in model.nodes.values()
                    if any(
                        child in model.nodes
                        and child in model.nodes[child].dependencies
                        for child in node.dependencies
                    )
                ),
                "shared_dependencies": sorted(
                    model.nodes[name].name
                    for name in model.nodes
                    if sum(name in node.dependencies for node in model.nodes.values())
                    > 1
                ),
            }
        )
        return _result(ctx, "Dependency tree generated from local metadata.", data)
    except (OSError, ValueError, Refused, TraversalFailure):
        return _error(ctx, "Dependency tree could not be analyzed safely.")


def run_compare(
    ctx: ExecutionContext,
    target: str,
    other: str,
    **_: object,
) -> CommandResult:
    try:
        left = _load_model(ctx, target)
        right = _load_model(ctx, other)
        names = sorted(set(left.nodes) | set(right.nodes))
        added: list[dict[str, object]] = []
        removed: list[dict[str, object]] = []
        changed: list[dict[str, object]] = []
        unchanged: list[str] = []
        for name in names[:MAX_NODES]:
            a, b = left.nodes.get(name), right.nodes.get(name)
            if a is None and b is not None:
                added.append(_node_data(b))
            elif a is not None and b is None:
                removed.append(_node_data(a))
            elif a is not None and b is not None:
                av, bv = _node_data(a), _node_data(b)
                if av == bv:
                    unchanged.append(a.name)
                else:
                    changed.append({"name": a.name, "left": av, "right": bv})
        return _result(
            ctx,
            "Dependency sources compared without contacting registries.",
            {
                "left": _common_data(left),
                "right": _common_data(right),
                "added": added,
                "removed": removed,
                "changed": changed,
                "unchanged": unchanged,
            },
        )
    except (OSError, ValueError, Refused, TraversalFailure):
        return _error(ctx, "Dependency sources could not be compared safely.")


def _parse_version(value: str) -> tuple[int, ...] | None:
    if "-" in value:
        return None
    match = re.match(r"^\s*[v=]?([0-9]+(?:\.[0-9]+){0,3})(?:[-+].*)?\s*$", value)
    if not match:
        return None
    return tuple(int(part) for part in match.group(1).split("."))


def _constraint_supported(raw: str) -> bool:
    value = raw.strip()
    return not value.startswith(
        ("git+", "git:", "file:", "http:", "https:", "workspace:", "path:")
    )


def _satisfies(version: str, constraint: str) -> bool | None:
    actual = _parse_version(version)
    if actual is None or not _constraint_supported(constraint):
        return None
    value = constraint.strip()
    if value in {"", "*", "latest"}:
        return True
    if value.startswith("^") or value.startswith("~") or value.startswith("~="):
        operator = "pep" if value.startswith("~=") else value[0]
        lower = _parse_version(value[2:] if operator == "pep" else value[1:])
        if lower is None:
            return None
        if operator == "pep":
            upper = (lower[0] + 1,) if len(lower) <= 2 else (*lower[:-2], lower[-2] + 1)
        elif operator == "~":
            upper = (lower[0] + 1,) if len(lower) == 1 else (lower[0], lower[1] + 1)
        elif lower[0] > 0:
            upper = (lower[0] + 1,)
        elif len(lower) > 1 and lower[1] > 0:
            upper = (0, lower[1] + 1)
        else:
            upper = (0, 0, (lower[2] if len(lower) > 2 else 0) + 1)
        return (
            _version_compare(actual, lower) >= 0 and _version_compare(actual, upper) < 0
        )
    parts = [part for part in re.split(r"\s*,\s*|\s+", value) if part]
    for part in parts:
        if part.startswith((">=", "<=", ">", "<", "==", "=")):
            if part.startswith(">="):
                op, raw = ">=", part[2:]
            elif part.startswith("<="):
                op, raw = "<=", part[2:]
            elif part.startswith("=="):
                op, raw = "==", part[2:]
            elif part.startswith(">"):
                op, raw = ">", part[1:]
            elif part.startswith("<"):
                op, raw = "<", part[1:]
            else:
                op, raw = "=", part[1:]
        else:
            op, raw = "==", part
        if "x" in raw.casefold() or "*" in raw:
            prefix = raw.casefold().replace("x", "*").split("*")[0].rstrip(".")
            prefix_values = tuple(int(part) for part in prefix.split(".") if part)
            if actual[: len(prefix_values)] != prefix_values:
                return False
            continue
        expected = _parse_version(raw)
        if expected is None:
            return None
        comparison = _version_compare(actual, expected)
        if op == "==" and comparison != 0:
            return False
        if op == ">=" and comparison < 0:
            return False
        if op == "<=" and comparison > 0:
            return False
        if op == ">" and comparison <= 0:
            return False
        if op == "<" and comparison >= 0:
            return False
    return True


def _version_compare(left: tuple[int, ...], right: tuple[int, ...]) -> int:
    width = max(len(left), len(right))
    a = left + (0,) * (width - len(left))
    b = right + (0,) * (width - len(right))
    return (a > b) - (a < b)


def run_conflicts(
    ctx: ExecutionContext, target: str = ".", **_: object
) -> CommandResult:
    try:
        model = _load_model(ctx, target)
        confirmed: list[dict[str, object]] = []
        potential: list[dict[str, object]] = []
        unsupported: list[dict[str, object]] = []
        for node in model.nodes.values():
            if len(node.resolved) > 1:
                confirmed.append(
                    {
                        "name": node.name,
                        "kind": "multiple-resolved-versions",
                        "versions": sorted(node.resolved),
                    }
                )
            for constraint, category, source in node.constraints:
                if not _constraint_supported(constraint):
                    unsupported.append(
                        {"name": node.name, "constraint": constraint, "source": source}
                    )
                    continue
                for version in sorted(node.resolved | node.installed):
                    state = _satisfies(version, constraint)
                    if state is False:
                        confirmed.append(
                            {
                                "name": node.name,
                                "kind": "version-mismatch",
                                "constraint": constraint,
                                "version": version,
                                "category": category,
                            }
                        )
                    elif state is None:
                        unsupported.append(
                            {
                                "name": node.name,
                                "constraint": constraint,
                                "source": source,
                            }
                        )
            exact = {
                constraint
                for constraint, _, _ in node.constraints
                if constraint.startswith(("==", "="))
            }
            if len(exact) > 1:
                potential.append(
                    {
                        "name": node.name,
                        "kind": "incompatible-declarations",
                        "constraints": sorted(exact),
                    }
                )
        data = _common_data(model)
        data.update(
            {
                "confirmed": confirmed[:MAX_RECORDS],
                "potential": potential[:MAX_RECORDS],
                "unsupported": unsupported[:MAX_RECORDS],
            }
        )
        findings = [
            Finding("confirmed-conflict", "error", str(item["name"]))
            for item in confirmed[:MAX_RECORDS]
        ]
        findings.extend(
            Finding("potential-conflict", "warning", str(item["name"]))
            for item in potential[:MAX_RECORDS]
        )
        return _result(
            ctx,
            "Dependency conflicts analyzed from available local evidence.",
            data,
            findings,
        )
    except (OSError, ValueError, Refused, TraversalFailure):
        return _error(ctx, "Dependency conflicts could not be analyzed safely.")


def _license_category(value: str) -> str:
    lowered = value.casefold()
    if not lowered:
        return "unknown"
    if any(
        term in lowered for term in ("proprietary", "unknown", "sspl", "commercial")
    ):
        return "concerning-or-unknown"
    if any(term in lowered for term in ("gpl", "agpl", "epl", "mpl", "copyleft")):
        return "copyleft-or-reciprocal"
    if any(term in lowered for term in ("mit", "apache", "bsd", "isc", "unlicense")):
        return "permissive-or-public-domain"
    return "unknown"


def run_licenses(
    ctx: ExecutionContext, target: str = ".", **_: object
) -> CommandResult:
    try:
        model = _load_model(ctx, target)
        summary: Counter[str] = Counter()
        missing: list[str] = []
        concerning: list[dict[str, object]] = []
        for node in model.nodes.values():
            values = sorted(node.licenses)
            if not values:
                missing.append(node.name)
                summary["unknown"] += 1
                continue
            categories = sorted({_license_category(value) for value in values})
            for category in categories:
                summary[category] += 1
            if any(
                category in {"concerning-or-unknown", "copyleft-or-reciprocal"}
                for category in categories
            ):
                concerning.append(
                    {"name": node.name, "licenses": values, "categories": categories}
                )
        data = _common_data(model)
        data.update(
            {
                "license_categories": dict(sorted(summary.items())),
                "missing_or_unknown": sorted(missing),
                "potentially_concerning": concerning[:MAX_RECORDS],
                "legal_compliance": False,
            }
        )
        findings = [
            Finding("missing-license", "warning", name)
            for name in missing[:MAX_RECORDS]
        ]
        findings.extend(
            Finding("potentially-concerning-license", "warning", str(item["name"]))
            for item in concerning[:MAX_RECORDS]
        )
        return _result(
            ctx,
            "Dependency license metadata inspected; no legal conclusion is made.",
            data,
            findings,
        )
    except (OSError, ValueError, Refused, TraversalFailure):
        return _error(ctx, "Dependency license metadata could not be inspected safely.")


def _source_usage(
    model: _Model, ctx: ExecutionContext
) -> tuple[set[str], bool, set[str]]:
    imports: set[str] = set()
    dynamic = False
    config_usage: set[str] = set()
    for entry in model.entries:
        if entry.is_dir or entry.size > MAX_SOURCE_BYTES:
            continue
        rel = str(entry.path.relative_to(model.root)).replace("\\", "/")
        try:
            raw = read_traversed_file_bounded(
                entry, ctx, max_file_bytes=MAX_SOURCE_BYTES
            )
            if b"\x00" in raw:
                continue
            text = raw.decode("utf-8-sig")
        except (OSError, UnicodeError, Refused, TraversalFailure):
            continue
        if Path(rel).suffix.casefold() in {".py", ".js", ".jsx", ".ts", ".tsx"}:
            for match in _PY_IMPORT_RE.finditer(text):
                imports.add(_canon(match.group(1).split(".")[0]))
            for match in _JS_IMPORT_RE.finditer(text):
                value = match.group(1)
                imports.add(
                    _canon(
                        "/".join(value.split("/")[:2])
                        if value.startswith("@")
                        else value.split("/")[0]
                    )
                )
            dynamic = dynamic or bool(_DYNAMIC_RE.search(text))
        if Path(rel).suffix.casefold() in {
            ".json",
            ".toml",
            ".yaml",
            ".yml",
            ".ini",
            ".cfg",
        }:
            config_usage.add(text.casefold())
    return imports, dynamic, config_usage


_IMPORT_ALIASES = {
    "python-dotenv": "dotenv",
    "pyyaml": "yaml",
    "pillow": "pil",
    "beautifulsoup4": "bs4",
    "scikit-learn": "sklearn",
    "opencv-python": "cv2",
}


def run_unused(ctx: ExecutionContext, target: str = ".", **_: object) -> CommandResult:
    try:
        model = _load_model(ctx, target)
        imports, dynamic, config_usage = _source_usage(model, ctx)
        used: list[str] = []
        potentially_unused: list[dict[str, object]] = []
        uncertain: list[dict[str, object]] = []
        for name in _roots(model, True):
            node = model.nodes.get(name)
            if node is None:
                continue
            candidates = {name, name.replace("-", "_"), _IMPORT_ALIASES.get(name, "")}
            if any(
                candidate and _canon(candidate) in imports for candidate in candidates
            ):
                used.append(node.name)
            elif any(
                candidate and candidate.casefold() in " ".join(config_usage)
                for candidate in candidates
            ):
                uncertain.append(
                    {
                        "name": node.name,
                        "reason": "configuration-reference",
                        "category": sorted(node.categories),
                    }
                )
            elif dynamic:
                uncertain.append(
                    {
                        "name": node.name,
                        "reason": "dynamic-imports-present",
                        "category": sorted(node.categories),
                    }
                )
            else:
                potentially_unused.append(
                    {
                        "name": node.name,
                        "category": sorted(node.categories),
                        "confidence": "low",
                        "recommendation": (
                            "Review usage manually; do not remove automatically."
                        ),
                    }
                )
        data = _common_data(model)
        data.update(
            {
                "used": sorted(used),
                "potentially_unused": potentially_unused[:MAX_RECORDS],
                "uncertain": uncertain[:MAX_RECORDS],
                "automatic_removal_safe": False,
            }
        )
        findings = [
            Finding("potentially-unused", "warning", str(item["name"]))
            for item in potentially_unused[:MAX_RECORDS]
        ]
        return _result(
            ctx,
            "Potentially unused dependencies identified by bounded static analysis.",
            data,
            findings,
        )
    except (OSError, ValueError, Refused, TraversalFailure):
        return _error(ctx, "Unused dependency analysis could not be completed safely.")


def run_outdated(
    ctx: ExecutionContext, target: str = ".", **_: object
) -> CommandResult:
    try:
        model = _load_model(ctx, target)
        records: list[dict[str, object]] = []
        for name in _roots(model, True):
            node = model.nodes.get(name)
            if node is None:
                continue
            constraints = sorted({item[0] for item in node.constraints})
            local_versions = sorted(node.installed or node.resolved)
            states: list[str] = []
            for version in local_versions:
                for constraint in constraints:
                    state = _satisfies(version, constraint)
                    states.append(
                        "satisfied"
                        if state is True
                        else "mismatch"
                        if state is False
                        else "unsupported"
                    )
            records.append(
                {
                    "name": node.name,
                    "declared": constraints,
                    "local_versions": local_versions,
                    "status": "satisfied"
                    if states and all(state == "satisfied" for state in states)
                    else "mismatch"
                    if "mismatch" in states
                    else "unavailable",
                    "latest": None,
                    "latest_source": "not-requested",
                }
            )
        data = _common_data(model)
        data.update(
            {
                "packages": records[:MAX_RECORDS],
                "network": "disabled",
                "latest_versions_available": False,
            }
        )
        data["limitations"].append(
            "Live registry checks are disabled; no network authorization was requested."
        )
        return _result(
            ctx, "Dependency freshness inspected from local metadata only.", data
        )
    except (OSError, ValueError, Refused, TraversalFailure):
        return _error(ctx, "Dependency freshness could not be analyzed safely.")
