"""Development-artifact discovery and fail-closed cleanup planning."""

# Candidate records are JSON-shaped; mutations are disabled in this batch.
# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false, reportArgumentType=false, reportUnknownMemberType=false, reportAttributeAccessIssue=false, reportGeneralTypeIssues=false
from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from xml.etree import ElementTree

from ustaad.core.contracts import Cause, CommandResult, ExecutionContext, Finding
from ustaad.core.limits import Refused
from ustaad.core.paths import is_protected_path
from ustaad.core.protection import sanitize_diagnostic_text
from ustaad.core.traversal import (
    TraversalEntry,
    TraversalFailure,
    TraversalOptions,
    read_traversed_file_prefix,
    traverse_read_only,
)
from ustaad.exit_codes import ExitCode

CATEGORIES = {
    "cache": {
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".cache",
        "__pycache__",
    },
    "build": {"build", "dist", "target", "coverage", "htmlcov", ".next", ".nuxt"},
    "testing": {
        "test-results",
        "allure-results",
        ".coverage",
        "coverage.xml",
        "pytestdebug.log",
    },
    "dependency": {"node_modules", "vendor"},
    "virtualenv": {".venv", "venv", "env", ".tox", ".nox"},
}
HIGH_RISK = {"dependency", "virtualenv", "build", "testing", "cache"}
FILE_NAMES = frozenset({".coverage", "coverage.xml", "pytestdebug.log"})
MAX_CANDIDATES = 500
EVIDENCE_BYTES = 4096


def _result(
    ctx: ExecutionContext,
    message: str,
    data: dict[str, object],
    findings: tuple[Finding, ...] = (),
    errors: tuple[Cause, ...] = (),
) -> CommandResult:
    return CommandResult(
        ctx.command_id,
        message=message,
        data=tuple(data.items()),
        findings=findings,
        errors=errors,
        summary_items=tuple(
            (k, str(v)) for k, v in data.items() if isinstance(v, (str, int, bool))
        ),
    )


def _root(ctx: ExecutionContext, target: str) -> Path:
    raw = Path(target)
    root = (raw if raw.is_absolute() else ctx.cwd / raw).absolute()
    if not root.is_relative_to(ctx.root.absolute()) or is_protected_path(root):
        raise ValueError("cleanup target is outside the authorized workspace")
    return root


def _classification(name: str, is_file: bool) -> tuple[str, str] | None:
    lowered = name.casefold()
    for category, names in CATEGORIES.items():
        if lowered in names and ((lowered in FILE_NAMES) == is_file):
            return category, "high" if category in HIGH_RISK else "medium"
    return None


def _read_evidence(
    entry: TraversalEntry, ctx: ExecutionContext
) -> tuple[bytes | None, str | None]:
    """Read only an already-authorized, identity-bound evidence entry."""
    try:
        return read_traversed_file_prefix(entry, ctx, max_bytes=EVIDENCE_BYTES), None
    except Refused as exc:
        if str(exc) == "deadline":
            raise
        return None, f"evidence-unavailable:{type(exc).__name__}"
    except (TraversalFailure, OSError, ValueError) as exc:
        return None, f"evidence-unavailable:{type(exc).__name__}"


def _validate_evidence(
    ctx: ExecutionContext,
    candidate: str,
    category: str,
    entries: list[TraversalEntry],
) -> tuple[str, str, list[str], list[str]]:
    """Apply small artifact-specific validators; never infer from names alone."""
    name = Path(candidate).name.casefold()
    descendants = [
        entry
        for entry in entries
        if (entry.rel_path == candidate or entry.rel_path.startswith(candidate + "/"))
        and not entry.is_dir
    ]
    by_name = {Path(entry.rel_path).name.casefold(): entry for entry in descendants}
    evidence = ["recognized-artifact-name", "verified-object-type"]
    limitations: list[str] = []
    contradictory = False

    def content(filename: str) -> bytes | None:
        entry = by_name.get(filename.casefold())
        if entry is None:
            return None
        data, unavailable = _read_evidence(entry, ctx)
        if unavailable:
            limitations.append(unavailable)
        return data

    def context_contains(filename: str, needle: bytes) -> bool:
        for entry in entries:
            if (
                entry.is_dir
                or Path(entry.rel_path).name.casefold() != filename.casefold()
            ):
                continue
            data, unavailable = _read_evidence(entry, ctx)
            if unavailable:
                limitations.append(unavailable)
            if data is not None and needle in data:
                return True
        return False

    if category == "virtualenv":
        marker = content("pyvenv.cfg")
        if marker is None:
            return "unverified", "high", [*evidence, "missing-pyvenv-cfg"], limitations
        text = marker.decode("utf-8", errors="replace")
        valid = "home =" in text and "include-system-site-packages =" in text
        if not valid:
            contradictory = True
            evidence.append("malformed-pyvenv-cfg")
        else:
            evidence.append("valid-pyvenv-cfg")
        has_layout = any(
            "/scripts/" in entry.rel_path.casefold()
            or "/lib/" in entry.rel_path.casefold()
            for entry in entries
            if entry.rel_path.startswith(candidate + "/")
        )
        if name in {".tox", ".nox"}:
            context_marker = (
                name == ".tox"
                and (
                    context_contains("tox.ini", b"[tox")
                    or context_contains("pyproject.toml", b"[tool.tox")
                )
            ) or (
                name == ".nox"
                and (
                    context_contains("noxfile.py", b"session")
                    or context_contains("pyproject.toml", b"[tool.nox")
                )
            )
            if valid and has_layout and context_marker:
                return (
                    "probable",
                    "high",
                    [*evidence, "valid-pyvenv-cfg", f"{name[1:]}-context"],
                    limitations,
                )
            evidence.append(f"missing-{name[1:]}-context")
            return "unverified", "high", evidence, limitations
        # Layout and marker evidence do not prove project context or complete
        # descendant inspection; that gate belongs to the traversal milestone.
        confidence = (
            "probable"
            if valid and has_layout
            else "probable"
            if valid
            else "unverified"
        )
        return confidence, "high", evidence, limitations

    if name == "coverage.xml":
        raw = content(name)
        if raw is None:
            return (
                "unverified",
                "high",
                [*evidence, "coverage-evidence-unavailable"],
                limitations,
            )
        try:
            root = ElementTree.fromstring(raw)
            valid = root.tag.casefold().endswith("coverage") and (
                "line-rate" in root.attrib or "lines-valid" in root.attrib
            )
        except ElementTree.ParseError:
            valid = False
        if not valid:
            contradictory = True
            evidence.append("contradictory-coverage-format")
            return "unverified", "high", evidence, limitations
        return "probable", "medium", [*evidence, "validated-coverage-xml"], limitations

    if name == ".coverage":
        raw = content(name)
        if raw is None:
            return (
                "unverified",
                "high",
                [*evidence, "coverage-evidence-unavailable"],
                limitations,
            )
        if raw.startswith(b"SQLite format 3\x00"):
            return (
                "probable",
                "medium",
                [*evidence, "sqlite-coverage-signature"],
                limitations,
            )
        contradictory = True
        evidence.append("contradictory-coverage-signature")
        return "unverified", "high", evidence, limitations

    if name == "pytestdebug.log":
        raw = content(name)
        if (
            raw is not None
            and b"pytest" in raw.lower()
            and any(
                marker in raw.lower()
                for marker in (b"collecting", b"session", b"debug")
            )
        ):
            return (
                "probable",
                "medium",
                [*evidence, "pytest-debug-log-indicators"],
                limitations,
            )
        return (
            "unverified",
            "high",
            [*evidence, "missing-pytest-debug-indicators"],
            limitations,
        )

    tag = content("CACHEDIR.TAG")
    valid_tag = (
        tag is not None and b"Signature: 8a477f597d28d172789f06886806bc55" in tag
    )
    names = {Path(entry.rel_path).name.casefold() for entry in descendants}

    if category == "cache":
        if name == "__pycache__":
            return "unverified", "high", [*evidence, "mandatory-exclusion"], limitations
        if (
            name == ".pytest_cache"
            and valid_tag
            and any("/v/cache/" in entry.rel_path.casefold() for entry in descendants)
        ):
            return (
                "probable",
                "high",
                [*evidence, "pytest-cache-tag", "pytest-cache-layout"],
                limitations,
            )
        if (
            name == ".mypy_cache"
            and any(
                item.startswith("meta.json") or item.endswith(".meta.json")
                for item in names
            )
            and (
                context_contains("mypy.ini", b"[mypy")
                or context_contains("pyproject.toml", b"[tool.mypy")
            )
        ):
            return "probable", "high", [*evidence, "mypy-cache-metadata"], limitations
        if (
            name == ".ruff_cache"
            and context_contains("pyproject.toml", b"[tool.ruff")
            and valid_tag
        ):
            return (
                "probable",
                "high",
                [*evidence, "ruff-cache-context", "ruff-cache-tag"],
                limitations,
            )
        if name == ".cache":
            return (
                "unverified",
                "high",
                [*evidence, "unknown-cache-generator"],
                limitations,
            )
        return (
            "unverified",
            "high",
            [*evidence, "cache-specific-evidence-unavailable"],
            limitations,
        )

    if category == "dependency":
        if name == "node_modules":
            package_context = context_contains(
                "package.json", b'"dependencies"'
            ) or context_contains("package.json", b'"devDependencies"')
            lock_context = any(
                context_contains(lock, marker)
                for lock, marker in (
                    ("package-lock.json", b'"lockfileVersion"'),
                    ("yarn.lock", b"__metadata:"),
                    ("pnpm-lock.yaml", b"lockfileVersion:"),
                )
            )
            package_layout = any(
                entry.rel_path.startswith(candidate + "/")
                and Path(entry.rel_path).name.casefold() == "package.json"
                for entry in entries
            )
            if package_context and lock_context and package_layout:
                return (
                    "probable",
                    "high",
                    [
                        *evidence,
                        "node-package-context",
                        "lockfile-evidence",
                        "package-layout",
                    ],
                    limitations,
                )
            return (
                "unverified",
                "high",
                [*evidence, "dependency-layout-or-lockfile-unavailable"],
                limitations,
            )
        if name == "vendor":
            composer_context = context_contains("composer.json", b'"require"')
            composer_lock = context_contains("composer.lock", b'"packages"')
            package_layout = any(
                entry.rel_path.startswith(candidate + "/")
                and Path(entry.rel_path).name.casefold() == "autoload.php"
                for entry in entries
            )
            if composer_context and composer_lock and package_layout:
                return (
                    "probable",
                    "high",
                    [
                        *evidence,
                        "composer-context",
                        "composer-lockfile",
                        "vendor-layout",
                    ],
                    limitations,
                )
            return (
                "unverified",
                "high",
                [*evidence, "vendor-ecosystem-or-layout-unavailable"],
                limitations,
            )

    def text_from(entry: TraversalEntry) -> bytes | None:
        data, unavailable = _read_evidence(entry, ctx)
        if unavailable:
            limitations.append(unavailable)
        return data

    def has_text(name_filter: set[str], needle: bytes) -> bool:
        return any(
            (data := text_from(entry)) is not None and needle in data
            for entry in entries
            if not entry.is_dir and Path(entry.rel_path).name.casefold() in name_filter
        )

    if name == "build":
        if has_text({"pyproject.toml"}, b"[build-system") and any(
            Path(entry.rel_path).suffix.casefold() in {".whl", ".zip"}
            for entry in descendants
        ):
            return (
                "probable",
                "medium",
                [*evidence, "build-system-context", "generated-package-output"],
                limitations,
            )
    elif name == "dist":
        if has_text({"pyproject.toml"}, b"[build-system") and any(
            entry.name.casefold().endswith((".whl", ".tar.gz", ".zip"))
            for entry in descendants
        ):
            return (
                "probable",
                "medium",
                [*evidence, "distribution-context", "distribution-file-inventory"],
                limitations,
            )
    elif name == "target":
        cargo = has_text({"cargo.toml"}, b"[package") and any(
            "/debug/" in entry.rel_path.casefold()
            or "/release/" in entry.rel_path.casefold()
            for entry in descendants
        )
        maven = has_text({"pom.xml"}, b"<project") and any(
            "/classes/" in entry.rel_path.casefold() for entry in descendants
        )
        if cargo or maven:
            return (
                "probable",
                "medium",
                [*evidence, "tool-specific-target-context", "target-output-layout"],
                limitations,
            )
    elif name == "coverage":
        if any(
            Path(entry.rel_path).name.casefold() in {"coverage.xml", "index.html"}
            for entry in descendants
        ) and (has_text({".coveragerc", "pyproject.toml"}, b"coverage")):
            return (
                "probable",
                "medium",
                [*evidence, "coverage-context", "coverage-report-layout"],
                limitations,
            )
    elif name == "htmlcov":
        index = next(
            (
                entry
                for entry in descendants
                if Path(entry.rel_path).name.casefold() == "index.html"
            ),
            None,
        )
        data = text_from(index) if index else None
        if (
            data is not None
            and b"coverage" in data.lower()
            and any(
                entry.name.casefold().endswith((".css", ".js")) for entry in descendants
            )
        ):
            return (
                "probable",
                "medium",
                [*evidence, "coverage-html-index", "coverage-html-assets"],
                limitations,
            )
    elif name == ".next":
        if has_text({"package.json"}, b'"next"') and any(
            Path(entry.rel_path).name.casefold() == "build_id" for entry in descendants
        ):
            return (
                "probable",
                "high",
                [*evidence, "next-project-context", "next-build-id"],
                limitations,
            )
    elif name == ".nuxt":
        if has_text({"package.json"}, b'"nuxt"') and descendants:
            return (
                "probable",
                "high",
                [*evidence, "nuxt-project-context", "nuxt-output-content"],
                limitations,
            )
    elif name == "test-results":
        for entry in descendants:
            if Path(entry.rel_path).suffix.casefold() not in {".xml", ".json"}:
                continue
            data = text_from(entry)
            if data is None:
                continue
            if (
                b"<testsuite" in data
                or b"<testsuites" in data
                or b'"testResults"' in data
            ):
                return (
                    "probable",
                    "medium",
                    [*evidence, "supported-test-result-schema"],
                    limitations,
                )
    elif name == "allure-results":
        result_json = False
        unknown_attachment = False
        for entry in descendants:
            if entry.name.casefold().endswith("-result.json"):
                data = text_from(entry)
                try:
                    parsed = (
                        json.loads(data.decode("utf-8")) if data is not None else {}
                    )
                    result_json = result_json or (
                        isinstance(parsed, dict)
                        and "uuid" in parsed
                        and "status" in parsed
                    )
                    unknown_attachment = (
                        unknown_attachment or bool(parsed.get("attachments"))
                        if isinstance(parsed, dict)
                        else unknown_attachment
                    )
                except (UnicodeDecodeError, json.JSONDecodeError):
                    contradictory = True
        if result_json and not unknown_attachment:
            return "probable", "high", [*evidence, "allure-result-schema"], limitations
        if unknown_attachment:
            return (
                "unverified",
                "high",
                [*evidence, "unknown-allure-attachments"],
                limitations,
            )
    elif name == "pytestdebug.log":
        raw = content(name)
        if (
            raw is not None
            and b"pytest" in raw.lower()
            and any(
                marker in raw.lower()
                for marker in (b"collecting", b"session", b"debug")
            )
        ):
            return (
                "probable",
                "medium",
                [*evidence, "pytest-context-log-structure"],
                limitations,
            )

    if contradictory:
        evidence.append("contradictory-evidence")
    return (
        "unverified",
        "high",
        [*evidence, "artifact-specific-evidence-unavailable"],
        limitations,
    )


def _scan(
    ctx: ExecutionContext,
    target: str,
    *,
    category: str | None = None,
    risk: str | None = None,
    include_dependency: bool = False,
    include_virtualenv: bool = False,
    limit: int = MAX_CANDIDATES,
) -> dict[str, object]:
    if category is not None and category not in CATEGORIES:
        raise ValueError(f"unsupported cleanup category: {category}")
    valid_risks = {"low", "medium", "high"}
    if risk is not None and risk not in valid_risks:
        raise ValueError(f"unsupported cleanup risk: {risk}")
    root = _root(ctx, target)
    traversal = traverse_read_only(
        str(root),
        ctx,
        TraversalOptions(
            include_hidden=True, use_default_excludes=False, use_gitignore=True
        ),
        require_directory=True,
    )
    candidates: dict[str, dict[str, object]] = {}
    candidate_entries: defaultdict[str, set[str]] = defaultdict(set)
    entry_sizes = {entry.rel_path: entry.size for entry in traversal.entries}
    for entry in traversal.entries:
        rel = entry.rel_path
        parts = rel.split("/")
        matches: list[tuple[str, str, bool]] = []
        for index, part in enumerate(parts):
            match = _classification(part, index == len(parts) - 1 and not entry.is_dir)
            if match is not None:
                matches.append(
                    (
                        "/".join(parts[: index + 1]),
                        match[0],
                        index == len(parts) - 1 and not entry.is_dir,
                    )
                )
        if not matches:
            continue
        for rel_candidate, cat, is_file_candidate in matches:
            level = "high" if cat in {"dependency", "virtualenv"} else "medium"
            if cat == "dependency" and not include_dependency:
                continue
            if cat == "virtualenv" and not include_virtualenv:
                continue
            if category and cat != category:
                continue
            if risk and level != risk:
                continue
            record = candidates.setdefault(
                rel_candidate,
                {
                    "path": rel_candidate,
                    "category": cat,
                    "risk": level,
                    "confidence": "unverified",
                    "type": "file" if is_file_candidate else "directory",
                    "logical_size_bytes": 0,
                    "exclusive_logical_size_bytes": 0,
                    "project_evidence": [],
                    "evidence": [],
                    "evidence_limitations": [
                        "candidate subtree was recognized by name only",
                        "verified classification requires "
                        "artifact-specific corroboration",
                    ],
                    "mutation_eligible": False,
                },
            )
            candidate_entries[rel_candidate].add(entry.rel_path)
            if not is_file_candidate:
                record["type"] = "directory"
    for path, record in candidates.items():
        members = candidate_entries[path]
        record["logical_size_bytes"] = sum(entry_sizes[item] for item in members)
        direct = {
            item
            for item in members
            if not any(
                child != path
                and child.startswith(path + "/")
                and item.startswith(child + "/")
                for child in candidate_entries
            )
        }
        record["exclusive_logical_size_bytes"] = sum(
            entry_sizes[item] for item in direct
        )
        parents = sorted(
            parent
            for parent in candidate_entries
            if parent != path and path.startswith(parent + "/")
        )
        record["parent_candidate"] = max(parents, key=len) if parents else None
        record["nested_candidates"] = sorted(
            child
            for child in candidate_entries
            if child != path
            and child.startswith(path + "/")
            and not any(
                middle != path
                and middle != child
                and child.startswith(middle + "/")
                and middle.startswith(path + "/")
                for middle in candidate_entries
            )
        )
        Path(path).name.casefold()
        confidence, validated_risk, evidence, limitations = _validate_evidence(
            ctx, path, str(record["category"]), traversal.entries
        )
        record["confidence"] = confidence
        record["risk"] = validated_risk
        record["project_evidence"] = evidence
        record["evidence"] = evidence
        record["evidence_limitations"] = limitations or record["evidence_limitations"]
    eligible = [
        record
        for record in candidates.values()
        if str(record["type"]) == "file" or int(record["logical_size_bytes"]) > 0
    ]
    sorted_candidates = sorted(eligible, key=lambda item: str(item["path"]))
    ordered = sorted_candidates[: max(1, min(limit, MAX_CANDIDATES))]
    included_paths = {str(item["path"]) for item in ordered}
    included_entries = {
        rel for path in included_paths for rel in candidate_entries[path]
    }
    exclusions = [
        {"path": item.rel_path, "reason": item.reason}
        for item in traversal.skipped
        if item.reason in {"mandatory-excluded", "link", "policy", "unsupported"}
    ]
    return {
        "root": str(root),
        "candidates": ordered,
        "candidate_count": len(ordered),
        "discovered_candidate_count": len(sorted_candidates),
        "candidates_truncated": len(sorted_candidates) > len(ordered),
        "exclusions": exclusions[:MAX_CANDIDATES],
        "limitations": list(traversal.limitations),
        "complete": traversal.complete,
        "logical_size_bytes": sum(entry_sizes[item] for item in included_entries),
        "selected_logical_size_bytes": sum(
            entry_sizes[item] for item in included_entries
        ),
        "reclaimable_storage": (
            "logical size only; physical reclaimable storage is not certified"
        ),
    }


def run_scan(
    ctx: ExecutionContext, target: str = ".", **options: object
) -> CommandResult:
    try:
        data = _scan(
            ctx,
            target,
            category=cast_str(options.get("category")),
            risk=cast_str(options.get("risk")),
            include_dependency=bool(options.get("include_dependency", False)),
            include_virtualenv=bool(options.get("include_virtualenv", False)),
            limit=int(options.get("limit", MAX_CANDIDATES)),
        )
        return _result(ctx, "Cleanup candidates scanned.", data)
    except ValueError as exc:
        return _result(
            ctx,
            "Cleanup scan options are invalid.",
            {"complete": False, "candidates": [], "exclusions": []},
            (Finding("invalid-filter", "error", sanitize_diagnostic_text(str(exc))),),
        )
    except Exception:
        return _result(
            ctx,
            "Cleanup scan was incomplete.",
            {
                "complete": False,
                "candidates": [],
                "exclusions": [],
                "limitations": ["cleanup scan could not be completed safely"],
            },
            (Finding("scan-incomplete", "warning"),),
        )


def cast_str(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def run_preview(
    ctx: ExecutionContext,
    target: str = ".",
    selected: tuple[str, ...] = (),
    **options: object,
) -> CommandResult:
    result = run_scan(ctx, target, **options)
    data = dict(result.data)
    discovered = data.get("candidates", [])
    discovered_paths = {
        str(item.get("path")) for item in discovered if isinstance(item, dict)
    }
    unknown = sorted(set(selected) - discovered_paths)
    if unknown:
        return _result(
            ctx,
            "Cleanup preview selection is invalid.",
            {
                **data,
                "selected": [],
                "selected_count": 0,
                "selection_error": "unknown candidate selection",
                "unknown_selections": unknown,
                "mutation_enabled": False,
            },
            (*result.findings, Finding("unknown-selection", "error")),
            (Cause(0, 0, ExitCode.INPUT_ERROR, "cleanup-preview-selection"),),
        )
    candidates = [
        item
        for item in discovered
        if not selected or str(item.get("path")) in set(selected)
    ]
    selected_paths = {str(item.get("path")) for item in candidates}
    selected_bytes = sum(int(item.get("logical_size_bytes", 0)) for item in candidates)
    if len(selected_paths) > 1:
        selected_bytes = sum(
            int(item.get("exclusive_logical_size_bytes", 0)) for item in candidates
        )
    data.update(
        {
            "plan": "cleanup-preview-v1",
            "selected": candidates,
            "selected_count": len(candidates),
            "selected_logical_size_bytes": selected_bytes,
            "authorization": "explicit cleanup authorization required",
            "mutation_enabled": False,
        }
    )
    return _result(
        ctx,
        "Cleanup preview generated; no files or journals were modified.",
        data,
        result.findings,
    )


def _disabled_result(
    ctx: ExecutionContext,
    reason: str,
    kind: str,
    finding: str,
    **details: object,
) -> CommandResult:
    """Refuse without inspecting targets, journals, or recovery state."""
    return _result(
        ctx,
        reason,
        {
            "mutation_enabled": False,
            "operation_attempted": False,
            "disabled_reason": reason,
            **details,
        },
        (Finding(finding, "error"),),
        (Cause(0, 0, ExitCode.SAFETY_REFUSAL, kind),),
    )


def run_execute(
    ctx: ExecutionContext, target: str = ".", confirm: bool = False, **_: object
) -> CommandResult:
    return _disabled_result(
        ctx,
        "Cleanup execution is disabled pending transaction safety acceptance. "
        "Confirmation cannot enable execution.",
        "cleanup-mutation-disabled",
        "mutation-disabled",
        confirmed=confirm,
        transaction_id=None,
        quarantine="not attempted",
    )


def run_history(
    ctx: ExecutionContext, target: str = ".", limit: int = 50, **_: object
) -> CommandResult:
    return _disabled_result(
        ctx,
        "Cleanup history is disabled until isolated Cleanup history is available.",
        "cleanup-history-disabled",
        "history-unavailable",
        history_available=False,
        history_present=None,
    )


def run_restore(
    ctx: ExecutionContext,
    target: str = ".",
    transaction_id: str | None = None,
    confirm: bool = False,
    **_: object,
) -> CommandResult:
    return _disabled_result(
        ctx,
        "Cleanup restoration is disabled pending recovery safety acceptance. "
        "Confirmation cannot enable restoration.",
        "cleanup-mutation-disabled",
        "mutation-disabled",
        confirmed=confirm,
        restoration_enabled=False,
    )
