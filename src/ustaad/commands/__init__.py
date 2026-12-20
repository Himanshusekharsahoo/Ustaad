"""Command descriptors and metadata discovered from the shared registry."""

from __future__ import annotations

from dataclasses import dataclass

from ustaad.commands.api import API_DESCRIPTORS, api_app
from ustaad.commands.cleanup import CLEANUP_DESCRIPTORS, cleanup_app
from ustaad.commands.code import (
    CODE_DESCRIPTORS,
    build_code_languages_execution,
    build_code_largest_execution,
    build_code_stats_execution,
    build_code_todos_execution,
    build_code_tree_execution,
    code_app,
)
from ustaad.commands.csv import CSV_DESCRIPTORS, csv_app
from ustaad.commands.debug import DEBUG_DESCRIPTORS, debug_app
from ustaad.commands.dependencies import DEPENDENCY_DESCRIPTORS, dependencies_app
from ustaad.commands.environment import ENV_DESCRIPTORS, env_app
from ustaad.commands.files import FILES_DESCRIPTORS, build_files_execution, files_app
from ustaad.commands.git import GIT_DESCRIPTORS, git_app
from ustaad.commands.json import (
    JSON_DESCRIPTORS,
    build_json_diff_execution,
    build_json_format_execution,
    build_json_minify_execution,
    build_json_query_execution,
    build_json_stats_execution,
    build_json_validate_execution,
    json_app,
)
from ustaad.commands.logs import LOG_DESCRIPTORS, logs_app
from ustaad.commands.markdown import (
    MARKDOWN_DESCRIPTORS,
    build_md_check_execution,
    build_md_clean_execution,
    build_md_links_execution,
    build_md_stats_execution,
    build_md_toc_execution,
    md_app,
)
from ustaad.commands.project import PROJECT_DESCRIPTORS, project_app
from ustaad.commands.scaffold import SCAFFOLD_DESCRIPTORS, scaffold_app
from ustaad.commands.secrets import SECRETS_DESCRIPTORS, secrets_app
from ustaad.commands.snapshot import SNAPSHOT_DESCRIPTORS, snapshot_app
from ustaad.commands.system import SYSTEM_DESCRIPTORS, system_app
from ustaad.commands.text import (
    TEXT_DESCRIPTORS,
    TEXT_NORMALIZE_DESCRIPTOR,
    build_dedupe_execution,
    build_diff_execution,
    build_encoding_execution,
    build_normalize_execution,
    build_replace_execution,
    build_search_execution,
    build_stats_execution,
    text_app,
)
from ustaad.commands.workflow import WORKFLOW_DESCRIPTORS, workflow_app
from ustaad.core.registry import CommandDescriptor, Registry

TOOLKIT_CATALOG: dict[str, tuple[str, str]] = {
    "text": ("Text Toolkit", "Text processing utilities"),
    "md": ("Markdown Toolkit", "Markdown utilities"),
    "json": ("JSON Toolkit", "JSON utilities"),
    "logs": ("Log Toolkit", "Log utilities"),
    "code": ("Code Toolkit", "Code analysis utilities"),
    "files": ("Files Toolkit", "Filesystem discovery, integrity, and management"),
    "git": ("Git Toolkit", "Read-only repository inspection"),
    "project": ("Project Toolkit", "Static project analysis"),
    "env": ("Environment Toolkit", "Static environment diagnostics"),
    "snapshot": ("Snapshot Toolkit", "Bounded directory snapshots"),
    "csv": ("CSV Toolkit", "Safe CSV analysis and transformation"),
    "debug": ("Developer Debugging Toolkit", "Offline developer diagnostics"),
    "system": ("System Toolkit", "Read-only system diagnostics"),
    "cleanup": ("Cleanup Toolkit", "Development cleanup planning"),
    "secrets": ("Secrets Toolkit", "Offline redacted secret inspection"),
    "deps": ("Dependency Toolkit", "Offline dependency analysis"),
    "api": ("API Testing Toolkit", "Explicitly authorized API testing"),
    "scaffold": (
        "Scaffolding Toolkit",
        "Offline project generation from bundled templates",
    ),
    "workflow": (
        "Workflow Engine",
        "Offline orchestration of approved USTAAD operations",
    ),
}

COMMAND_LABELS: dict[str, str] = {
    "text.normalize": "Normalize Text",
    "text.diff": "Diff Files",
    "text.replace": "Replace Text",
    "text.encoding": "Inspect / Convert Encoding",
    "text.dedupe": "Deduplicate Lines",
    "text.search": "Search Text",
    "text.stats": "Text Statistics",
    "md.clean": "Clean Markdown",
    "md.check": "Check Markdown",
    "md.toc": "Generate Table of Contents",
    "md.links": "Inspect Markdown Links",
    "md.stats": "Markdown Statistics",
    "json.format": "Format JSON",
    "json.validate": "Validate JSON",
    "json.minify": "Minify JSON",
    "json.diff": "Compare JSON Documents",
    "json.query": "Query JSON",
    "json.stats": "JSON Statistics",
    "logs.analyze": "Analyze Logs",
    "logs.errors": "Extract Errors",
    "logs.filter": "Filter Logs",
    "logs.stats": "Log Statistics",
    "logs.search": "Search Logs",
    "code.stats": "Code Statistics",
    "code.languages": "Language Distribution",
    "code.largest": "Largest Files",
    "code.tree": "Directory Tree",
    "code.todos": "Find TODOs",
    "files.find": "Find Files",
    "files.large": "Large Files",
    "files.size": "File Size Analysis",
    "files.inspect": "Inspect File",
    "files.diff": "Compare Filesystems",
    "files.report": "Filesystem Report",
    "files.duplicates": "Find Duplicate Files",
    "files.checksum": "File Checksum",
    "files.manifest": "Integrity Manifest",
    "files.validate": "Validate Filesystem",
    "files.organize": "Organize Files",
    "files.rename": "Batch Rename Files",
    "files.undo": "Undo File Operations",
    "git.status": "Repository Status",
    "git.overview": "Repository Overview",
    "git.history": "Commit History",
    "git.branches": "Branches",
    "git.staged": "Staged Changes",
    "git.large": "Large Tracked Files",
    "git.contributors": "Contributors",
    "git.stats": "Repository Statistics",
    "project.detect": "Detect Project",
    "project.structure": "Project Structure",
    "project.dependencies": "Project Dependencies",
    "project.health": "Project Health",
    "project.audit": "Project Audit",
    "env.check": "Check Environment",
    "env.compare": "Compare Environments",
    "env.missing": "Find Missing Variables",
    "env.dependencies": "Inspect Environment Dependencies",
    "env.doctor": "Environment Doctor",
    "snapshot.create": "Create Snapshot",
    "snapshot.tree": "Snapshot Tree",
    "snapshot.export": "Export Snapshot",
    "snapshot.compare": "Compare Snapshots",
    "snapshot.inspect": "Inspect Snapshot",
    "csv.inspect": "Inspect CSV",
    "csv.validate": "Validate CSV",
    "csv.stats": "CSV Statistics",
    "csv.filter": "Filter CSV",
    "csv.sort": "Sort CSV",
    "csv.dedupe": "Deduplicate CSV",
    "csv.merge": "Merge CSV Files",
    "csv.convert": "Convert CSV",
    "debug.jwt": "Inspect JWT",
    "debug.regex": "Debug Regex",
    "debug.url": "Parse URL",
    "debug.timestamp": "Debug Timestamp",
    "debug.encode": "Encode or Decode",
    "debug.headers": "Inspect HTTP Headers",
    "system.info": "System Information",
    "system.disk": "System Disk",
    "system.memory": "System Memory",
    "system.ports": "System Ports",
    "system.processes": "System Processes",
    "system.tools": "System Tools",
    "system.doctor": "System Doctor",
    "cleanup.scan": "Scan Cleanup Candidates",
    "cleanup.preview": "Preview Cleanup",
    "cleanup.execute": "Execute Cleanup",
    "cleanup.history": "Cleanup History",
    "cleanup.restore": "Restore Cleanup Transaction",
    "secrets.scan": "Scan for Secrets",
    "secrets.staged": "Scan Staged Secrets",
    "secrets.report": "Secrets Report",
    "deps.tree": "Dependency Tree",
    "deps.compare": "Compare Dependencies",
    "deps.conflicts": "Dependency Conflicts",
    "deps.licenses": "Dependency Licenses",
    "deps.unused": "Unused Dependencies",
    "deps.outdated": "Outdated Dependencies",
    "api.request": "API Request",
    "api.test": "API Test",
    "api.health": "API Health",
    "api.compare": "Compare API Responses",
    "api.validate": "Validate API JSON",
    "api.benchmark": "Benchmark API",
    "scaffold.list": "List Scaffold Templates",
    "scaffold.inspect": "Inspect Scaffold Template",
    "scaffold.preview": "Preview Scaffold",
    "scaffold.create": "Create Scaffold",
    "scaffold.validate": "Validate Scaffold",
    "workflow.list": "List Workflows",
    "workflow.show": "Show Workflow",
    "workflow.validate": "Validate Workflow",
    "workflow.preview": "Preview Workflow",
    "workflow.run": "Run Workflow",
}


@dataclass(frozen=True)
class ToolkitCommand:
    """Interactive command entry derived from a registered descriptor."""

    id: str
    label: str
    description: str


@dataclass(frozen=True)
class ToolkitInfo:
    """Interactive toolkit entry derived from registered commands."""

    group: str
    title: str
    description: str
    commands: tuple[ToolkitCommand, ...]


def registered_descriptors() -> tuple[CommandDescriptor, ...]:
    """Return all currently implemented product command descriptors."""
    return (
        *TEXT_DESCRIPTORS,
        *MARKDOWN_DESCRIPTORS,
        *JSON_DESCRIPTORS,
        *LOG_DESCRIPTORS,
        *CODE_DESCRIPTORS,
        *FILES_DESCRIPTORS,
        *GIT_DESCRIPTORS,
        *PROJECT_DESCRIPTORS,
        *ENV_DESCRIPTORS,
        *SNAPSHOT_DESCRIPTORS,
        *CSV_DESCRIPTORS,
        *DEBUG_DESCRIPTORS,
        *SYSTEM_DESCRIPTORS,
        *CLEANUP_DESCRIPTORS,
        *SECRETS_DESCRIPTORS,
        *DEPENDENCY_DESCRIPTORS,
        *API_DESCRIPTORS,
        *SCAFFOLD_DESCRIPTORS,
        *WORKFLOW_DESCRIPTORS,
    )


def discover_toolkits(registry: Registry) -> tuple[ToolkitInfo, ...]:
    """Discover available toolkits and commands from the authoritative registry."""
    order_index = {cmd_id: idx for idx, cmd_id in enumerate(COMMAND_LABELS)}
    grouped: dict[str, list[ToolkitCommand]] = {}
    for descriptor in sorted(
        registry.entries.values(),
        key=lambda d: (order_index.get(d.id, len(order_index)), d.id),
    ):
        label = COMMAND_LABELS.get(descriptor.id, descriptor.name.title())
        grouped.setdefault(descriptor.group, []).append(
            ToolkitCommand(
                id=descriptor.id,
                label=label,
                description=descriptor.description,
            )
        )
    toolkits: list[ToolkitInfo] = []
    for group, cmds in grouped.items():
        title, description = TOOLKIT_CATALOG.get(
            group, (f"{group.title()} Toolkit", f"{group.title()} utilities")
        )
        toolkits.append(
            ToolkitInfo(
                group=group,
                title=title,
                description=description,
                commands=tuple(cmds),
            )
        )
    return tuple(toolkits)


def discover_root_commands(registry: Registry) -> tuple[tuple[str, str], ...]:
    """Return top-level CLI command summaries derived from the registry."""
    commands = [
        (toolkit.group, toolkit.description) for toolkit in discover_toolkits(registry)
    ]
    commands.append(("interactive", "Launch interactive mode"))
    return tuple(commands)


__all__ = [
    "CODE_DESCRIPTORS",
    "FILES_DESCRIPTORS",
    "JSON_DESCRIPTORS",
    "LOG_DESCRIPTORS",
    "MARKDOWN_DESCRIPTORS",
    "TEXT_DESCRIPTORS",
    "TEXT_NORMALIZE_DESCRIPTOR",
    "ToolkitCommand",
    "ToolkitInfo",
    "api_app",
    "build_code_languages_execution",
    "build_code_largest_execution",
    "build_code_stats_execution",
    "build_code_todos_execution",
    "build_code_tree_execution",
    "build_dedupe_execution",
    "build_diff_execution",
    "build_encoding_execution",
    "build_files_execution",
    "build_json_diff_execution",
    "build_json_format_execution",
    "build_json_minify_execution",
    "build_json_query_execution",
    "build_json_stats_execution",
    "build_json_validate_execution",
    "build_md_check_execution",
    "build_md_clean_execution",
    "build_md_links_execution",
    "build_md_stats_execution",
    "build_md_toc_execution",
    "build_normalize_execution",
    "build_replace_execution",
    "build_search_execution",
    "build_stats_execution",
    "cleanup_app",
    "code_app",
    "csv_app",
    "debug_app",
    "dependencies_app",
    "discover_root_commands",
    "discover_toolkits",
    "env_app",
    "files_app",
    "git_app",
    "json_app",
    "logs_app",
    "md_app",
    "project_app",
    "registered_descriptors",
    "scaffold_app",
    "secrets_app",
    "snapshot_app",
    "system_app",
    "text_app",
    "workflow_app",
]
