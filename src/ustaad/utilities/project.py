"""Static, read-only project inspection built on the shared file inventory."""

# The manifest formats intentionally have dynamic schemas; values are retained as
# structured JSON-compatible data after bounded parsing.
# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false, reportArgumentType=false, reportUnknownMemberType=false, reportAttributeAccessIssue=false, reportIndexIssue=false, reportGeneralTypeIssues=false

from __future__ import annotations

import json
import re
import tomllib
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from ustaad.core.contracts import CommandResult, ExecutionContext
from ustaad.core.traversal import (
    TraversalEntry,
    TraversalOptions,
    read_traversed_file_bounded,
    traverse_read_only,
)

MANIFEST_NAMES = frozenset(
    {
        "pyproject.toml",
        "package.json",
        "pom.xml",
        "Cargo.toml",
        "go.mod",
        "composer.json",
    }
)
LANGUAGES = {
    ".py": "Python",
    ".js": "JavaScript",
    ".jsx": "JavaScript",
    ".ts": "TypeScript",
    ".tsx": "TypeScript",
    ".java": "Java",
    ".rs": "Rust",
    ".go": "Go",
    ".php": "PHP",
}


def scan(
    ctx: ExecutionContext,
    target: str = ".",
    *,
    include: tuple[str, ...] = (),
    exclude: tuple[str, ...] = (),
    include_hidden: bool = True,
    use_gitignore: bool = True,
    limit: int | None = None,
) -> tuple[Path, tuple[TraversalEntry, ...], tuple[tuple[str, str], ...], bool]:
    """Collect project files through the authorized shared inventory boundary."""
    raw = Path(target)
    root = (ctx.cwd / raw).resolve() if not raw.is_absolute() else raw.resolve()
    if not root.is_relative_to(ctx.root.resolve()):
        raise ValueError("project outside authorized boundary")
    traversal = traverse_read_only(
        str(root),
        ctx,
        TraversalOptions(
            include=include,
            exclude=exclude,
            include_hidden=include_hidden,
            use_default_excludes=True,
            use_gitignore=use_gitignore,
            max_depth=None,
        ),
    )
    effective_limit = min(ctx.budget.limits.files, limit or ctx.budget.limits.files)
    files = tuple(entry for entry in traversal.entries if not entry.is_dir)
    limited = len(files) > effective_limit
    if limited:
        files = files[:effective_limit]
        skipped = (
            *tuple((item.rel_path, item.reason) for item in traversal.skipped),
            ("<project>", "project-file-limit"),
        )
    else:
        skipped = tuple((item.rel_path, item.reason) for item in traversal.skipped)
    return (
        root,
        files,
        skipped,
        traversal.complete and not limited,
    )


def _result(
    ctx: ExecutionContext,
    message: str,
    data: dict[str, object],
    *,
    skipped: tuple[tuple[str, str], ...] = (),
    complete: bool = True,
) -> CommandResult:
    diagnostics = tuple(
        f"{path}: {reason}" for path, reason in skipped[: ctx.budget.limits.findings]
    )
    return CommandResult(
        command_id=ctx.command_id,
        message=message,
        summary_items=tuple((key, str(value)) for key, value in data.items()),
        data=tuple(data.items()),
        skipped=skipped[: ctx.budget.limits.findings],
        warnings=diagnostics,
        limitations=(
            ("Analysis is incomplete because the shared inventory was limited.",)
            if not complete
            else ()
        ),
    )


def _relative(root: Path, files: tuple[Path, ...]) -> tuple[str, ...]:
    return tuple(
        sorted(str(path.relative_to(root)).replace("\\", "/") for path in files)
    )


def _manifest_data(
    root: Path, entries: tuple[TraversalEntry, ...], ctx: ExecutionContext
) -> tuple[list[str], dict[str, object], list[str]]:
    manifest_entries = [entry for entry in entries if entry.path.name in MANIFEST_NAMES]
    names: list[str] = []
    details: dict[str, object] = {}
    errors: list[str] = []
    for entry in sorted(manifest_entries, key=lambda item: str(item.path)):
        path = entry.path
        rel = str(path.relative_to(root)).replace("\\", "/")
        names.append(rel)
        try:
            raw = read_traversed_file_bounded(
                entry, ctx, max_file_bytes=min(1_048_576, ctx.budget.limits.input_bytes)
            )
            if path.name in {"pyproject.toml", "Cargo.toml"}:
                parsed: Any = tomllib.loads(raw.decode("utf-8"))
                if path.name == "pyproject.toml":
                    project = parsed.get("project", {})
                    deps = (
                        list(project.get("dependencies", ()))
                        if isinstance(project, dict)
                        else []
                    )
                    details[rel] = {
                        "dependencies": deps,
                        "build": parsed.get("build-system", {}),
                        "requires_python": project.get("requires-python")
                        if isinstance(project, dict)
                        else None,
                    }
                else:
                    deps = parsed.get("dependencies", {})
                    details[rel] = {
                        "dependencies": sorted(deps) if isinstance(deps, dict) else []
                    }
            elif path.name in {"package.json", "composer.json"}:
                parsed = json.loads(raw.decode("utf-8"))
                if not isinstance(parsed, dict):
                    raise ValueError("manifest must be an object")
                keys = (
                    ("dependencies", "devDependencies", "peerDependencies")
                    if path.name == "package.json"
                    else ("require", "require-dev")
                )
                details[rel] = {
                    **{key: parsed.get(key, {}) for key in keys},
                    "workspaces": parsed.get("workspaces", ()),
                    "engines": parsed.get("engines", {}),
                }
            elif path.name == "go.mod":
                lines = raw.decode("utf-8").splitlines()
                details[rel] = {
                    "dependencies": [
                        line.strip()
                        for line in lines
                        if re.match(r"^\s*[^/\s]+/[^\s]+\s+v", line)
                    ]
                }
            else:
                tree = ET.fromstring(raw)
                details[rel] = {
                    "dependencies": [
                        ":".join(
                            filter(
                                None,
                                (node.findtext("groupId"), node.findtext("artifactId")),
                            )
                        )
                        for node in tree.findall(".//dependency")
                    ]
                }
        except (
            OSError,
            ValueError,
            TypeError,
            KeyError,
            json.JSONDecodeError,
            tomllib.TOMLDecodeError,
            ET.ParseError,
        ) as exc:
            errors.append(
                f"{rel}: malformed or unreadable manifest ({type(exc).__name__})"
            )
    return names, details, errors


def _analyze(
    ctx: ExecutionContext,
    target: str,
    *,
    include: tuple[str, ...] = (),
    exclude: tuple[str, ...] = (),
    include_hidden: bool = True,
    use_gitignore: bool = True,
    limit: int | None = None,
) -> tuple[
    Path,
    tuple[Path, ...],
    tuple[tuple[str, str], ...],
    bool,
    dict[str, object],
]:
    root, entries, skipped, complete = scan(
        ctx,
        target,
        include=include,
        exclude=exclude,
        include_hidden=include_hidden,
        use_gitignore=use_gitignore,
        limit=limit,
    )
    files = tuple(entry.path for entry in entries)
    names = {path.name.lower() for path in files}
    relative = _relative(root, files)
    manifests, manifest_details, manifest_errors = _manifest_data(root, entries, ctx)
    extensions = {path.suffix.lower() for path in files}
    languages = sorted({label for ext, label in LANGUAGES.items() if ext in extensions})
    framework_evidence: list[str] = []
    if "manage.py" in names:
        framework_evidence.append("Django")
    if any(
        path.name in {"pytest.ini", "tox.ini", "conftest.py"}
        or path.name.startswith("test")
        for path in files
    ):
        framework_evidence.append("pytest-compatible tests")
    if "package.json" in names:
        framework_evidence.append("Node.js project")
    package_managers = sorted(
        {
            manager
            for manager, marker in (
                ("Poetry", "poetry.lock"),
                ("npm", "package-lock.json"),
                ("Yarn", "yarn.lock"),
                ("Cargo", "cargo.lock"),
                ("Go modules", "go.mod"),
                ("Composer", "composer.lock"),
            )
            if marker in names
        }
    )
    structure = {
        "source": sum(path.suffix.lower() in LANGUAGES for path in files),
        "tests": sum(
            "test" in path.name.lower() or "tests" in path.parts for path in files
        ),
        "docs": sum(
            path.suffix.lower() in {".md", ".rst", ".txt"} or "docs" in path.parts
            for path in files
        ),
        "configuration": sum(
            path.name in MANIFEST_NAMES or path.name.startswith(".") for path in files
        ),
    }
    health = {
        "documentation": any(
            path.name.lower() in {"readme.md", "readme.rst", "changelog.md"}
            or "docs" in path.parts
            for path in files
        ),
        "tests": any(
            "test" in path.name.lower() or "tests" in path.parts for path in files
        ),
        "license": any(path.name.lower().startswith("license") for path in files),
        "ci_cd": any(
            ".github" in path.parts
            or path.name.lower() in {".gitlab-ci.yml", "azure-pipelines.yml"}
            for path in files
        ),
        "declared_build": any(path.name in MANIFEST_NAMES for path in files),
    }
    lower_names = {path.name.lower() for path in files}
    project_types = sorted(
        {
            label
            for marker, label in (
                ("pyproject.toml", "Python package"),
                ("package.json", "Node.js package"),
                ("pom.xml", "Maven project"),
                ("cargo.toml", "Rust crate"),
                ("go.mod", "Go module"),
                ("composer.json", "PHP package"),
            )
            if marker in lower_names
        }
    )
    runtimes = sorted(
        {
            runtime
            for marker, runtime in (
                ("pyproject.toml", "Python"),
                ("package.json", "Node.js"),
                ("go.mod", "Go"),
                ("cargo.toml", "Rust"),
            )
            if marker in lower_names
        }
    )
    databases = sorted(
        name
        for name in ("postgres", "mysql", "sqlite", "redis", "mongodb")
        if any(name in path.lower() for path in relative)
    )
    infrastructure = sorted(
        label
        for marker, label in (
            ("dockerfile", "Docker"),
            ("docker-compose.yml", "Docker Compose"),
            ("main.tf", "Terraform"),
            ("kustomization.yaml", "Kubernetes"),
        )
        if marker in lower_names
    )
    ci_cd = sorted(
        label
        for marker, label in (
            (".gitlab-ci.yml", "GitLab CI"),
            ("azure-pipelines.yml", "Azure Pipelines"),
        )
        if marker in lower_names
    )
    if any(
        ".github" in path.parts and path.suffix.lower() in {".yml", ".yaml"}
        for path in files
    ):
        ci_cd.append("GitHub Actions")
    testing = {
        label
        for marker, label in (
            ("pytest.ini", "pytest"),
            ("tox.ini", "tox"),
            ("jest.config.js", "Jest"),
            ("vitest.config.ts", "Vitest"),
        )
        if marker in lower_names
    }
    if "pytest-compatible tests" in framework_evidence:
        testing.add("pytest-compatible tests")
    entry_points = sorted(
        relative_path
        for relative_path in relative
        if Path(relative_path).name.lower()
        in {"__main__.py", "main.py", "main.go", "index.js", "index.ts"}
    )
    packages = sorted(
        {
            str(path.parent.relative_to(root)).replace("\\", "/")
            for path in files
            if path.name in MANIFEST_NAMES and path.parent != root
        }
    )
    architecture = {
        "src_layout": any(
            part.lower() == "src" for path in files for part in path.parts
        ),
        "test_layout": any(
            "tests" in path.parts or "test" in path.name.lower() for path in files
        ),
        "monorepo": len(manifests) > 1 or len(packages) > 1,
    }
    data: dict[str, object] = {
        "root": str(root),
        "files": len(files),
        "paths": relative,
        "languages": languages,
        "frameworks": sorted(set(framework_evidence)),
        "project_types": project_types,
        "runtimes": runtimes,
        "databases": databases,
        "infrastructure": infrastructure,
        "ci_cd": sorted(set(ci_cd)),
        "testing_frameworks": sorted(testing),
        "entry_points": entry_points,
        "packages": packages,
        "architecture": architecture,
        "package_managers": package_managers,
        "manifests": manifests,
        "manifest_details": manifest_details,
        "manifest_errors": manifest_errors,
        "structure": structure,
        "health": health,
        "complete": complete,
    }
    return root, files, skipped, complete, data


def _options(data: dict[str, object]) -> dict[str, object]:
    return {
        "include": tuple(str(value) for value in data.get("include", ())),
        "exclude": tuple(str(value) for value in data.get("exclude", ())),
        "include_hidden": bool(data.get("include_hidden", True)),
        "use_gitignore": not bool(data.get("no_gitignore", False)),
        "limit": int(data["limit"]) if data.get("limit") is not None else None,
    }


def _run_options(ctx: ExecutionContext, target: str, data: dict[str, object]):
    return _analyze(ctx, target, **_options(data))


def run_detect(
    ctx: ExecutionContext, target: str = ".", **options: object
) -> CommandResult:
    _, _, skipped, complete, data = _run_options(ctx, target, options)
    selected = {
        key: data[key]
        for key in (
            "root",
            "languages",
            "frameworks",
            "project_types",
            "runtimes",
            "databases",
            "infrastructure",
            "ci_cd",
            "testing_frameworks",
            "package_managers",
            "files",
            "complete",
        )
    }
    return _result(
        ctx, "Project detection complete.", selected, skipped=skipped, complete=complete
    )


def run_structure(
    ctx: ExecutionContext, target: str = ".", **options: object
) -> CommandResult:
    _, files, skipped, complete, data = _run_options(ctx, target, options)
    directories = sorted({str(path.parent).replace("\\", "/") for path in files})
    output = {
        "root": data["root"],
        "files": len(files),
        "categories": data["structure"],
        "directories": directories,
        "packages": data["packages"],
        "entry_points": data["entry_points"],
        "architecture": data["architecture"],
        "complete": complete,
    }
    return _result(
        ctx, "Project structure complete.", output, skipped=skipped, complete=complete
    )


def run_dependencies(
    ctx: ExecutionContext, target: str = ".", **options: object
) -> CommandResult:
    _, _, skipped, complete, data = _run_options(ctx, target, options)
    output = {
        "root": data["root"],
        "manifests": data["manifests"],
        "manifest_details": data["manifest_details"],
        "manifest_errors": data["manifest_errors"],
        "lockfiles": sorted(
            path
            for path in data["paths"]
            if Path(str(path)).name.lower()
            in {
                "poetry.lock",
                "package-lock.json",
                "yarn.lock",
                "cargo.lock",
                "composer.lock",
            }
        ),
        "complete": complete,
    }
    return _result(
        ctx,
        "Project dependencies inspected.",
        output,
        skipped=skipped,
        complete=complete,
    )


def run_health(
    ctx: ExecutionContext, target: str = ".", **options: object
) -> CommandResult:
    _, _, skipped, complete, data = _run_options(ctx, target, options)
    output = {"root": data["root"], "checks": data["health"], "complete": complete}
    return _result(
        ctx,
        "Project health assessment complete.",
        output,
        skipped=skipped,
        complete=complete,
    )


def run_audit(
    ctx: ExecutionContext, target: str = ".", **options: object
) -> CommandResult:
    _, files, skipped, complete, data = _run_options(ctx, target, options)
    audit = {
        "root": data["root"],
        "complete": complete,
        "detect": {
            key: data[key]
            for key in (
                "languages",
                "frameworks",
                "project_types",
                "runtimes",
                "databases",
                "infrastructure",
                "ci_cd",
                "testing_frameworks",
                "package_managers",
            )
        },
        "structure": {"files": len(files), "categories": data["structure"]},
        "dependencies": {
            "manifests": data["manifests"],
            "manifest_errors": data["manifest_errors"],
        },
        "health": data["health"],
        "recommendations": [
            f"Add {name.replace('_', ' ')} evidence."
            for name, present in data["health"].items()
            if not present
        ],
    }
    return _result(
        ctx, "Project audit complete.", audit, skipped=skipped, complete=complete
    )
