"""Versioned, bounded directory snapshots and offline snapshot analysis."""

# Dynamic snapshot documents are JSON-shaped by design.
# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false, reportArgumentType=false, reportUnknownMemberType=false, reportAttributeAccessIssue=false, reportGeneralTypeIssues=false
from __future__ import annotations

import csv
import io
import json
from collections import Counter
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

from ustaad.core import Effect, Mode
from ustaad.core.contracts import (
    Cause,
    CommandResult,
    ExecutionContext,
    Outcome,
)
from ustaad.core.files import create_new
from ustaad.core.hashing import (
    DEFAULT_HASH_ALGORITHM,
    DIGEST_HEX_LENGTHS,
    canonicalize_algorithm,
    hash_traversed_file,
)
from ustaad.core.policy import Plan, authorize
from ustaad.core.reporting import resolve_exit
from ustaad.core.traversal import (
    TraversalEntry,
    TraversalOptions,
    inspect_target_entry,
    read_traversed_file_bounded,
    traverse_read_only,
)
from ustaad.utilities.files._report import validate_new_output
from ustaad.utilities.json import serialize_json
from ustaad.utilities.text._common import scope_root

SNAPSHOT_SCHEMA = "ustaad.snapshot"
SNAPSHOT_VERSION = 1
MAX_SNAPSHOT_ENTRIES = 100_000
MAX_SNAPSHOT_BYTES = 32 * 1024 * 1024
MAX_PATH = 4096
_TOP = {"schema", "version", "created_at", "scope", "complete", "entries"}
_SCOPE = {
    "root",
    "recursive",
    "depth",
    "include",
    "exclude",
    "include_hidden",
    "use_gitignore",
    "default_excludes",
    "self_excluded_path",
}
_ENTRY = {"path", "type", "size_bytes", "mtime_ns", "checksum"}
_TYPES = {"file", "directory"}


def _fail(
    ctx: ExecutionContext, kind: str, message: str, *, usage: bool = False
) -> CommandResult:
    from ustaad.exit_codes import ExitCode

    return CommandResult(
        ctx.command_id,
        errors=(
            Cause(0, 0, ExitCode.USAGE_ERROR if usage else ExitCode.INPUT_ERROR, kind),
        ),
        message=message,
    )


def _pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    out: dict[str, object] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate JSON object key")
        out[key] = value
    return out


def _safe_rel(raw: object) -> str:
    if not isinstance(raw, str) or not raw or len(raw) > MAX_PATH or "\x00" in raw:
        raise ValueError("invalid snapshot relative path")
    if "\\" in raw or raw.startswith("/") or "//" in raw or ":" in raw:
        raise ValueError("unsafe snapshot relative path")
    parts = raw.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError("unsafe snapshot relative path")
    return raw


def parse_snapshot(ctx: ExecutionContext, filename: str) -> dict[str, object]:
    entry = inspect_target_entry(filename, ctx)
    if entry.is_dir:
        raise ValueError("snapshot input must be a file")
    raw = read_traversed_file_bounded(
        entry,
        ctx,
        max_file_bytes=min(MAX_SNAPSHOT_BYTES, ctx.budget.limits.input_bytes),
    )
    parsed = json.loads(raw, object_pairs_hook=_pairs)
    if not isinstance(parsed, dict) or set(parsed) != _TOP:
        raise ValueError("unsupported or incomplete snapshot schema")
    if parsed["schema"] != SNAPSHOT_SCHEMA or parsed["version"] != SNAPSHOT_VERSION:
        raise ValueError("unsupported snapshot schema version")
    if not isinstance(parsed["created_at"], str) or not isinstance(
        parsed["complete"], bool
    ):
        raise ValueError("invalid snapshot metadata")
    scope = parsed["scope"]
    if not isinstance(scope, dict) or not set(scope) <= _SCOPE or "root" not in scope:
        raise ValueError("invalid snapshot capture scope")
    entries = parsed["entries"]
    if not isinstance(entries, list) or len(entries) > MAX_SNAPSHOT_ENTRIES:
        raise ValueError("invalid snapshot entries")
    seen: set[str] = set()
    validated: list[dict[str, object]] = []
    for item in entries:
        if (
            not isinstance(item, dict)
            or not set(item) <= _ENTRY
            or not {"path", "type", "size_bytes", "mtime_ns"} <= set(item)
        ):
            raise ValueError("invalid snapshot entry")
        path = _safe_rel(item["path"])
        if path in seen:
            raise ValueError("duplicate snapshot path")
        seen.add(path)
        typ = item["type"]
        if (
            typ not in _TYPES
            or type(item["size_bytes"]) is not int
            or item["size_bytes"] < 0
            or type(item["mtime_ns"]) is not int
            or item["mtime_ns"] < 0
        ):
            raise ValueError("invalid snapshot entry metadata")
        checksum = item.get("checksum")
        if checksum is not None and (
            not isinstance(checksum, dict)
            or set(checksum) != {"algorithm", "digest"}
            or not isinstance(checksum["algorithm"], str)
            or not isinstance(checksum["digest"], str)
            or not checksum["digest"]
            or any(ch not in "0123456789abcdefABCDEF" for ch in checksum["digest"])
        ):
            raise ValueError("malformed snapshot checksum")
        if checksum is not None:
            try:
                algorithm = canonicalize_algorithm(cast(str, checksum["algorithm"]))
            except Exception as exc:
                raise ValueError("malformed snapshot checksum") from exc
            digest = cast(str, checksum["digest"])
            if len(digest) != DIGEST_HEX_LENGTHS[algorithm]:
                raise ValueError("malformed snapshot checksum")
        validated.append(cast(dict[str, object], item))
    return {
        "schema": parsed["schema"],
        "version": parsed["version"],
        "created_at": parsed["created_at"],
        "scope": cast(dict[str, object], scope),
        "complete": parsed["complete"],
        "entries": validated,
    }


def _read_data(ctx: ExecutionContext, filename: str) -> dict[str, object]:
    try:
        return parse_snapshot(ctx, filename)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise ValueError("invalid snapshot input") from exc


def _output(
    ctx: ExecutionContext,
    raw: str,
    source: str,
    payload: bytes,
    message: str,
    data: dict[str, object],
) -> CommandResult:
    try:
        facts = validate_new_output(
            raw,
            source,
            ctx,
            same_msg="Snapshot output must be different from its input scope.",
        )
        if len(payload) > ctx.budget.limits.output_bytes:
            raise ValueError("snapshot output exceeds output budget")
    except Exception:
        return _fail(
            ctx, "unsafe-output", "Snapshot output is not authorized or already exists."
        )
    safe = str(facts.path)
    if ctx.mode == Mode.PREVIEW:
        if facts.path.exists() or facts.path.is_symlink():
            return _fail(ctx, "collision", "Snapshot output already exists.")
        return CommandResult(
            ctx.command_id,
            results=(Outcome(0, "output", "planned"),),
            preview=True,
            outputs=(safe,),
            message=message + " Preview complete.",
            data=tuple(
                {**data, "output": safe, "preview": True, "exported": False}.items()
            ),
        )
    try:
        out_ctx = (
            ctx
            if facts.path.parent == ctx.root
            else replace(ctx, root=scope_root(ctx, facts.path))
        )
        permit = authorize(out_ctx, Plan(Effect.CREATE, facts.path))
        if permit is None:
            return _fail(ctx, "unsafe-output", "Snapshot output is not authorized.")
        result = create_new(permit, facts, payload, private=True, conflict="abort")
        if resolve_exit(result):
            return CommandResult(
                ctx.command_id,
                errors=result.errors,
                message="Snapshot output was not created.",
            )
    except Exception:
        return _fail(ctx, "unsafe-output", "Snapshot output was not created safely.")
    return CommandResult(
        ctx.command_id,
        results=(Outcome(0, "output", "committed", ("created",)),),
        outputs=(safe,),
        message=message,
        data=tuple({**data, "output": safe, "exported": True}.items()),
    )


def _entry_dict(
    entry: TraversalEntry, checksum: dict[str, str] | None = None
) -> dict[str, object]:
    return {
        "path": entry.rel_path,
        "type": "directory" if entry.is_dir else "file",
        "size_bytes": entry.size,
        "mtime_ns": entry.mtime_ns,
        "checksum": checksum,
    }


def run_create(
    ctx: ExecutionContext,
    target: str = ".",
    output: str | None = None,
    checksum: bool = False,
    include: tuple[str, ...] = (),
    exclude: tuple[str, ...] = (),
    include_hidden: bool = False,
    no_gitignore: bool = False,
    depth: int | None = None,
    **_: object,
) -> CommandResult:
    if not output:
        return _fail(
            ctx,
            "missing-output",
            "Snapshot create requires an explicit output path.",
            usage=True,
        )
    try:
        traversal = traverse_read_only(
            target,
            ctx,
            TraversalOptions(
                include=include,
                exclude=exclude,
                include_hidden=include_hidden,
                use_gitignore=not no_gitignore,
                max_depth=depth,
            ),
            require_directory=True,
        )
        output_facts = validate_new_output(
            output,
            target,
            ctx,
            same_msg="Snapshot output must be outside the capture scope.",
        )
    except Exception:
        return _fail(
            ctx,
            "capture-failed",
            "Snapshot capture could not be authorized or completed.",
        )
    self_rel = (
        output_facts.path.relative_to(traversal.root).as_posix()
        if output_facts.path.is_relative_to(traversal.root)
        else None
    )
    entries: list[dict[str, object]] = []
    for item in traversal.entries:
        if self_rel and item.rel_path == self_rel:
            continue
        digest = None
        if checksum and not item.is_dir:
            try:
                hashed = hash_traversed_file(item, ctx, DEFAULT_HASH_ALGORITHM)
                digest = {"algorithm": hashed.algorithm, "digest": hashed.digest}
            except Exception:
                continue
        entries.append(_entry_dict(item, digest))
    scope = {
        "root": ".",
        "recursive": depth is None or depth > 0,
        "depth": depth,
        "include": list(include),
        "exclude": list(exclude),
        "include_hidden": include_hidden,
        "use_gitignore": not no_gitignore,
        "default_excludes": True,
        "self_excluded_path": self_rel,
    }
    complete = traversal.complete and (
        not checksum
        or len(entries)
        == len(
            [
                e
                for e in traversal.entries
                if not e.is_dir and (not self_rel or e.rel_path != self_rel)
            ]
        )
        + len(
            [
                e
                for e in traversal.entries
                if e.is_dir and (not self_rel or e.rel_path != self_rel)
            ]
        )
    )
    doc = {
        "schema": SNAPSHOT_SCHEMA,
        "version": SNAPSHOT_VERSION,
        "created_at": datetime.now(UTC).isoformat(),
        "scope": scope,
        "complete": complete,
        "entries": sorted(entries, key=lambda e: str(e["path"])),
    }
    try:
        payload = serialize_json(
            doc,
            indent=2,
            trailing_newline=True,
            max_output_bytes=ctx.budget.limits.output_bytes,
        )
    except Exception:
        return _fail(
            ctx, "output-limit", "Snapshot output exceeds the configured limit."
        )
    return _output(
        ctx,
        output,
        target,
        payload,
        "Snapshot created.",
        {
            "schema": SNAPSHOT_SCHEMA,
            "version": SNAPSHOT_VERSION,
            "entries_count": len(entries),
            "complete": complete,
            "checksums": checksum,
        },
    )


def _filtered(
    data: dict[str, object],
    include: tuple[str, ...] = (),
    exclude: tuple[str, ...] = (),
) -> list[dict[str, object]]:
    entries = cast(list[dict[str, object]], data["entries"])

    def ok(path: str) -> bool:
        return (
            not include
            or any(path == x or path.startswith(x.rstrip("/") + "/") for x in include)
        ) and not any(
            path == x or path.startswith(x.rstrip("/") + "/") for x in exclude
        )

    return [e for e in entries if ok(str(e["path"]))]


def run_tree(
    ctx: ExecutionContext,
    target: str,
    depth: int | None = None,
    include: tuple[str, ...] = (),
    exclude: tuple[str, ...] = (),
    sort: str = "path",
    sizes: bool = False,
    **_: object,
) -> CommandResult:
    data = _read_data(ctx, target)
    entries = _filtered(data, include, exclude)
    if depth is not None:
        entries = [e for e in entries if str(e["path"]).count("/") < depth]
    entries.sort(
        key=lambda e: (
            str(e["path"])
            if sort == "path"
            else (-int(e["size_bytes"]), str(e["path"]))
        )
    )
    lines = [
        (str(e["path"]) + (f" ({e['size_bytes']} bytes)" if sizes else ""))
        for e in entries
    ]
    dirs = sum(e["type"] == "directory" for e in entries)
    return CommandResult(
        ctx.command_id,
        message="Snapshot tree rendered.",
        outputs=tuple(lines),
        summary_items=(("Entries", str(len(entries))), ("Directories", str(dirs))),
        data=(
            ("entries", entries),
            ("directory_count", dirs),
            ("file_count", len(entries) - dirs),
            ("complete", data["complete"]),
        ),
    )


def _render_export(entries: list[dict[str, object]], fmt: str) -> bytes:
    if fmt == "json":
        return json.dumps(entries, indent=2, sort_keys=True).encode()
    if fmt == "csv":
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(["path", "type", "size_bytes", "mtime_ns", "checksum"])
        for e in entries:
            writer.writerow(
                [
                    e["path"],
                    e["type"],
                    e["size_bytes"],
                    e["mtime_ns"],
                    (e.get("checksum") or {}).get("digest", "")
                    if isinstance(e.get("checksum"), dict)
                    else "",
                ]
            )
        return out.getvalue().encode()
    if fmt == "markdown":
        return (
            "| Path | Type | Size | Modified |\n|---|---|---:|---:|\n"
            + "\n".join(
                f"| {e['path']} | {e['type']} | {e['size_bytes']} | {e['mtime_ns']} |"
                for e in entries
            )
        ).encode()
    return (
        "\n".join(f"{e['type']}\t{e['size_bytes']}\t{e['path']}" for e in entries)
        + "\n"
    ).encode()


def run_export(
    ctx: ExecutionContext,
    target: str,
    output: str | None = None,
    format: str = "json",
    include: tuple[str, ...] = (),
    exclude: tuple[str, ...] = (),
    **_: object,
) -> CommandResult:
    if format not in {"json", "csv", "markdown", "plain"}:
        return _fail(
            ctx, "invalid-format", "Unsupported snapshot export format.", usage=True
        )
    data = _read_data(ctx, target)
    entries = _filtered(data, include, exclude)
    payload = _render_export(entries, format)
    if not output:
        return CommandResult(
            ctx.command_id,
            message="Snapshot export preview generated.",
            outputs=(payload.decode(errors="replace"),),
            data=(
                ("format", format),
                ("entries_count", len(entries)),
                ("preview", True),
            ),
        )
    return _output(
        ctx,
        output,
        target,
        payload,
        "Snapshot exported.",
        {"format": format, "entries_count": len(entries)},
    )


def run_compare(
    ctx: ExecutionContext,
    target: str,
    other: str,
    metadata: bool = True,
    checksums: bool = True,
    renames: bool = False,
    **_: object,
) -> CommandResult:
    left, right = _read_data(ctx, target), _read_data(ctx, other)
    if left["scope"] != right["scope"]:
        return _fail(
            ctx, "incompatible-scope", "Snapshots have incompatible capture scopes."
        )
    a = {str(e["path"]): e for e in cast(list[dict[str, object]], left["entries"])}
    b = {str(e["path"]): e for e in cast(list[dict[str, object]], right["entries"])}
    added = sorted(set(b) - set(a))
    removed = sorted(set(a) - set(b))
    unchanged: list[str] = []
    modified: list[str] = []
    conflicts: list[str] = []
    indeterminate: list[str] = []
    for path in sorted(set(a) & set(b)):
        x, y = a[path], b[path]
        if x["type"] != y["type"]:
            conflicts.append(path)
            continue
        if x["type"] == "directory":
            if metadata and (
                x["mtime_ns"] != y["mtime_ns"] or x["size_bytes"] != y["size_bytes"]
            ):
                modified.append(path)
            else:
                unchanged.append(path)
        elif checksums and x.get("checksum") and y.get("checksum"):
            (unchanged if x["checksum"] == y["checksum"] else modified).append(path)
        elif x["size_bytes"] != y["size_bytes"] or (
            metadata and x["mtime_ns"] != y["mtime_ns"]
        ):
            modified.append(path)
        else:
            indeterminate.append(path)
    possible_renames: list[dict[str, str]] = []
    if renames:
        removed_by_signature: dict[tuple[object, ...], list[str]] = {}
        for path in removed:
            item = a[path]
            checksum = item.get("checksum")
            signature = (
                (
                    item["type"],
                    checksum.get("algorithm"),
                    checksum.get("digest"),
                )
                if isinstance(checksum, dict)
                else (item["type"], item["size_bytes"], item["mtime_ns"])
            )
            removed_by_signature.setdefault(signature, []).append(path)
        for path in added:
            item = b[path]
            checksum = item.get("checksum")
            signature = (
                (
                    item["type"],
                    checksum.get("algorithm"),
                    checksum.get("digest"),
                )
                if isinstance(checksum, dict)
                else (item["type"], item["size_bytes"], item["mtime_ns"])
            )
            matches = removed_by_signature.get(signature, [])
            if matches:
                possible_renames.append(
                    {"from": matches.pop(0), "to": path, "confidence": "possible"}
                )
    return CommandResult(
        ctx.command_id,
        message="Snapshots compared.",
        data=(
            ("added", added),
            ("removed", removed),
            ("modified", modified),
            ("unchanged", unchanged),
            ("type_conflicts", conflicts),
            ("indeterminate", indeterminate),
            ("possible_renames", possible_renames),
            ("complete", bool(left["complete"] and right["complete"])),
        ),
        summary_items=(
            ("Added", str(len(added))),
            ("Removed", str(len(removed))),
            ("Modified", str(len(modified))),
            ("Indeterminate", str(len(indeterminate))),
        ),
    )


def run_inspect(
    ctx: ExecutionContext, target: str, largest: int = 10, **_: object
) -> CommandResult:
    data = _read_data(ctx, target)
    entries = cast(list[dict[str, object]], data["entries"])
    files = [e for e in entries if e["type"] == "file"]
    ext = Counter(Path(str(e["path"])).suffix.lower() or "<none>" for e in files)
    return CommandResult(
        ctx.command_id,
        message="Snapshot inspected.",
        data=(
            ("schema", data["schema"]),
            ("version", data["version"]),
            ("complete", data["complete"]),
            ("entry_count", len(entries)),
            ("file_count", len(files)),
            ("directory_count", len(entries) - len(files)),
            (
                "largest",
                sorted(
                    ((e["path"], e["size_bytes"]) for e in files),
                    key=lambda x: (-int(x[1]), str(x[0])),
                )[:largest],
            ),
            ("extensions", dict(sorted(ext.items()))),
            ("valid", True),
        ),
    )
