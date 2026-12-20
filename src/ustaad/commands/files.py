"""Batch 06A Files Toolkit command registration."""
# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownMemberType=false, reportGeneralTypeIssues=false, reportMissingParameterType=false, reportUnknownParameterType=false, reportArgumentType=false

from __future__ import annotations

import stat
import sys
from datetime import datetime
from pathlib import Path
from typing import Annotated, cast

import typer

from ustaad.core import Effect, Mode
from ustaad.core.contracts import Cause, CommandResult, ExecutionContext, Grants
from ustaad.core.hashing import DEFAULT_HASH_ALGORITHM
from ustaad.core.limits import Refused
from ustaad.core.paths import is_protected_path, local
from ustaad.core.registry import CommandDescriptor
from ustaad.core.transactions import TransactionJournalStore
from ustaad.exit_codes import ExitCode
from ustaad.utilities.files import (
    DEFAULT_DUPLICATES_TOP,
    DEFAULT_LARGE_MIN_BYTES,
    DEFAULT_LARGE_TOP,
    DEFAULT_REPORT_TOP,
    DEFAULT_SIZE_TOP,
    DEFAULT_VALIDATE_LIMIT,
    InventoryOptions,
    parse_duration,
    parse_size,
    parse_timestamp,
    run_checksum,
    run_diff,
    run_duplicates,
    run_find,
    run_inspect,
    run_large,
    run_manifest,
    run_organize,
    run_rename,
    run_report,
    run_size,
    run_undo,
    run_validate,
)
from ustaad.utilities.text._common import build_targets


def _req(data: object) -> dict[str, object]:
    if not isinstance(data, dict):
        raise ValueError("invalid files request")
    return cast(dict[str, object], data)


def _opt_size(value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, str):
        return parse_size(value)
    return int(value)


def _opt_duration(value: object) -> float | None:
    if value is None:
        return None
    if isinstance(value, str):
        return parse_duration(value)
    return float(value)


def _opt_timestamp(value: object) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, str):
        return parse_timestamp(value)
    if isinstance(value, datetime):
        return value
    raise ValueError("invalid timestamp")


def _opts(req: dict[str, object]) -> InventoryOptions:
    raw_names = req.get("names", ())
    names = (raw_names,) if isinstance(raw_names, str) else tuple(raw_names)
    return InventoryOptions(
        recursive=bool(req.get("recursive")),
        depth=int(req["depth"]) if req.get("depth") is not None else None,
        include=tuple(req.get("include", ())),
        exclude=tuple(req.get("exclude", ())),
        extensions=tuple(req.get("ext", ())),
        include_hidden=bool(req.get("include_hidden")),
        default_excludes=not bool(req.get("no_default_excludes")),
        limit=int(req.get("limit", 100)),
        names=names,
        case_sensitive=bool(req.get("case_sensitive", False)),
        sort=str(req.get("sort", "path")),
        descending=bool(req.get("descending", False)),
        modified_within=_opt_duration(req.get("modified_within")),
        modified_before=_opt_timestamp(req.get("modified_before")),
        modified_after=_opt_timestamp(req.get("modified_after")),
        created_within=_opt_duration(req.get("created_within")),
        use_gitignore=not bool(req.get("no_gitignore", False)),
    )


def _handle(name: str, data: object, ctx: ExecutionContext) -> CommandResult:
    try:
        req = _req(data)
        opts = _opts(req)
        if name == "find":
            return run_find(
                ctx,
                str(req["target"]),
                opts,
                kind=str(req.get("type", "any")),
                min_size=_opt_size(req.get("min_size")),
                max_size=_opt_size(req.get("max_size")),
                empty=bool(req.get("empty", False)),
            )
        if name == "large":
            raw_min = req.get("min_size", DEFAULT_LARGE_MIN_BYTES)
            min_bytes = _opt_size(raw_min)
            if min_bytes is None:
                min_bytes = DEFAULT_LARGE_MIN_BYTES
            return run_large(
                ctx,
                str(req["target"]),
                opts,
                min_bytes,
                int(req.get("top", DEFAULT_LARGE_TOP)),
            )
        if name == "size":
            return run_size(
                ctx,
                str(req["target"]),
                opts,
                str(req.get("by", "directory")),
                int(req.get("top", DEFAULT_SIZE_TOP)),
            )
        if name == "inspect":
            raw_hex = req.get("hex")
            raw_bytes = req.get("bytes")
            parsed_bytes = int(raw_bytes) if raw_bytes is not None else None
            raw_alg = req.get("algorithm")
            return run_inspect(
                ctx,
                str(req["target"]),
                hex_preview=bool(raw_hex) if raw_hex is not None else None,
                hex_bytes=parsed_bytes,
                checksum=bool(req.get("checksum", False)),
                algorithm=str(raw_alg) if raw_alg is not None else None,
            )
        if name == "report":
            raw_out = req.get("output")
            return run_report(
                ctx,
                str(req["target"]),
                opts,
                int(req.get("top", DEFAULT_REPORT_TOP)),
                output=str(raw_out) if raw_out is not None else None,
            )
        if name == "diff":
            raw_alg_diff = req.get("algorithm")
            return run_diff(
                ctx,
                str(req["left"]),
                str(req["right"]),
                str(req.get("by", "metadata")),
                opts,
                algorithm=str(raw_alg_diff) if raw_alg_diff is not None else None,
            )
        if name == "checksum":
            raw_targets_cs = tuple(str(x) for x in req.get("targets", ()))
            raw_verify = req.get("verify")
            return run_checksum(
                ctx,
                raw_targets_cs,
                algorithm=str(req.get("algorithm", DEFAULT_HASH_ALGORITHM)),
                verify=str(raw_verify) if raw_verify is not None else None,
            )
        if name == "manifest":
            raw_ver = req.get("verify")
            raw_out_m = req.get("output")
            raw_alg_m = req.get("algorithm")
            return run_manifest(
                ctx,
                str(req["target"]),
                opts,
                create=bool(req.get("create", False)),
                verify=str(raw_ver) if raw_ver is not None else None,
                output=str(raw_out_m) if raw_out_m is not None else None,
                algorithm=str(raw_alg_m) if raw_alg_m is not None else None,
                scope_override_requested=bool(
                    req.get("scope_override_requested", False)
                ),
            )
        if name == "duplicates":
            raw_min = req.get("min_size", 0)
            min_bytes = _opt_size(raw_min)
            if min_bytes is None:
                min_bytes = 0
            return run_duplicates(
                ctx,
                str(req["target"]),
                opts,
                min_size=min_bytes,
                top=int(req.get("top", DEFAULT_DUPLICATES_TOP)),
            )
        if name == "organize":
            if bool(req.get("execute")) and bool(req.get("dry_run")):
                raise ValueError("Cannot specify both --execute and --dry-run.")
            raw_dest = req.get("dest")
            return run_organize(
                ctx,
                str(req["target"]),
                opts,
                by=str(req.get("by", "")),
                dest=str(raw_dest) if raw_dest is not None else None,
                custom_maps=tuple(str(m) for m in req.get("maps", ())),
                date_format=str(req.get("date_format", "day")),
                on_conflict=str(req.get("on_conflict", "abort")),
            )
        if name == "rename":
            if bool(req.get("execute")) and bool(req.get("dry_run")):
                raise ValueError("Cannot specify both --execute and --dry-run.")
            raw_prefix = req.get("prefix")
            raw_suffix = req.get("suffix")
            raw_find = req.get("find")
            raw_replace = req.get("replace")
            raw_rep_spaces = req.get("replace_spaces")
            raw_ext = req.get("new_ext")
            return run_rename(
                ctx,
                str(req["target"]),
                opts,
                prefix=str(raw_prefix) if raw_prefix is not None else None,
                suffix=str(raw_suffix) if raw_suffix is not None else None,
                find_text=str(raw_find) if raw_find is not None else None,
                replace_text=str(raw_replace) if raw_replace is not None else None,
                lowercase=bool(req.get("lowercase", False)),
                uppercase=bool(req.get("uppercase", False)),
                remove_spaces=bool(req.get("remove_spaces", False)),
                replace_spaces=(
                    str(raw_rep_spaces) if raw_rep_spaces is not None else None
                ),
                number=bool(req.get("number", False)),
                start=int(req.get("start", 1)),
                pad=int(req.get("pad", 3)),
                new_ext=str(raw_ext) if raw_ext is not None else None,
            )
        if name == "undo":
            if bool(req.get("execute")) and bool(req.get("dry_run")):
                raise ValueError("Cannot specify both --execute and --dry-run.")
            raw_id = req.get("id")
            return run_undo(
                ctx,
                list_transactions=bool(req.get("list", False)),
                tx_id=str(raw_id) if raw_id is not None else None,
                last=bool(req.get("last", False)),
            )
        raw_max_name = req.get("max_name_length")
        raw_max_path = req.get("max_path_length")
        return run_validate(
            ctx,
            str(req["target"]),
            opts,
            str(req.get("profile", "portable")),
            bool(req.get("strict")),
            int(raw_max_name) if raw_max_name is not None else None,
            int(raw_max_path) if raw_max_path is not None else None,
        )
    except ValueError as exc:
        return CommandResult(
            ctx.command_id,
            errors=(Cause(0, 0, ExitCode.USAGE_ERROR, "invalid-option"),),
            message=str(exc),
        )


def _descriptor(
    name: str,
    description: str,
    *,
    recursive: bool = True,
    can_create: bool = False,
    can_replace: bool = False,
) -> CommandDescriptor:
    eff_set: set[Effect] = {Effect.READ}
    if can_create:
        eff_set.add(Effect.CREATE)
    if can_replace:
        eff_set.add(Effect.REPLACE)
    return CommandDescriptor(
        "files",
        name,
        description,
        _req,
        lambda data, ctx: _handle(name, data, ctx),
        capabilities=Grants(effects=frozenset(eff_set), recursive=recursive),
        formats=("human", "json"),
    )


FILES_DESCRIPTORS = tuple(
    _descriptor(
        name,
        desc,
        recursive=name not in {"inspect", "checksum"},
        can_create=name in {"report", "manifest"},
        can_replace=name in {"organize", "rename", "undo"},
    )
    for name, desc in (
        ("find", "Find files and directories."),
        ("large", "Find large files."),
        ("size", "Analyze filesystem size."),
        ("inspect", "Inspect one filesystem entry."),
        ("report", "Generate a filesystem report."),
        ("diff", "Compare filesystem entries."),
        ("validate", "Validate filesystem compatibility."),
        ("checksum", "Calculate or verify file checksums."),
        ("manifest", "Create or verify integrity manifests."),
        ("duplicates", "Find byte-identical duplicate files."),
        ("organize", "Safely organize files with transaction journaling."),
        ("rename", "Safely batch-rename files with transaction journaling."),
        ("undo", "Inspect or undo recorded file transactions."),
    )
)
files_app = typer.Typer(
    name="files",
    help="Filesystem discovery and analysis utilities.",
    no_args_is_help=True,
    add_completion=False,
    context_settings={"help_option_names": ["--help"]},
    rich_markup_mode=None,
)


def _is_nonlink_dir(path: Path) -> bool:
    try:
        st = path.lstat()
    except OSError:
        return False
    return not stat.S_ISLNK(st.st_mode) and stat.S_ISDIR(st.st_mode)


def _undo_scope_from_journal(
    tx_id: str | None, last: bool
) -> tuple[frozenset[Path], bool]:
    """Derive bounded, non-protected directory targets from journaled metadata only."""
    try:
        store = TransactionJournalStore()
        rec: dict[str, object] | None = None
        if tx_id is not None:
            rec = store.load_validated(tx_id)
        elif last:
            valid, _ = store.list_all()
            for cand in valid:
                if cand.get("status") not in {"undone", "interrupted"}:
                    rec = cand
                    break
        if rec is None:
            return frozenset(), False
        paths: set[Path] = set()
        for key in ("root_path", "dest_root"):
            raw = rec.get(key)
            if isinstance(raw, str) and raw:
                p = Path(raw)
                local(p)
                if p != p.parent and p != Path.home() and not is_protected_path(p):
                    paths.add(p)
        return frozenset(paths), bool(rec.get("recursive", True))
    except (OSError, Refused, Exception):
        return frozenset(), False


def build_files_execution(
    name: str, data: dict[str, object], *, cwd: Path
) -> tuple[dict[str, object], Mode, Grants]:
    """Build request, execution mode, and least-privilege grants for Files utilities."""
    raw_out = data.get("output") if name in {"report", "manifest"} else None
    undo_recursive = False
    if name == "checksum":
        targets_seq = tuple(str(x) for x in data.get("targets", ()))
        resolved_targets = build_targets(targets_seq, cwd)
        scan_targets: frozenset[Path] = frozenset()
        effects = frozenset({Effect.READ})
        mode = Mode.INSPECT
    elif name == "organize":
        src_raw = str(data.get("target", "."))
        dst_raw = data.get("dest")
        raw_targets = (src_raw, str(dst_raw)) if dst_raw is not None else (src_raw,)
        scan_targets = build_targets((src_raw,), cwd)
        resolved_targets = build_targets(raw_targets, cwd)
        effects = frozenset({Effect.READ, Effect.REPLACE})
        exec_flag = bool(data.get("execute", False))
        dry_flag = bool(data.get("dry_run", False))
        mode = Mode.EXECUTE if (exec_flag and not dry_flag) else Mode.PREVIEW
    elif name == "rename":
        src_raw = str(data.get("target", "."))
        resolved_targets = build_targets((src_raw,), cwd)
        scan_targets = resolved_targets
        effects = frozenset({Effect.READ, Effect.REPLACE})
        exec_flag = bool(data.get("execute", False))
        dry_flag = bool(data.get("dry_run", False))
        mode = Mode.EXECUTE if (exec_flag and not dry_flag) else Mode.PREVIEW
    elif name == "undo":
        scan_targets = frozenset()
        is_list = bool(data.get("list", False))
        exec_flag = bool(data.get("execute", False))
        dry_flag = bool(data.get("dry_run", False))
        if is_list:
            resolved_targets = frozenset()
            effects = frozenset({Effect.READ})
            mode = Mode.EXECUTE if (exec_flag and not dry_flag) else Mode.INSPECT
        else:
            raw_scope = data.get("target")
            if raw_scope is not None:
                resolved_targets = build_targets((str(raw_scope),), cwd)
                undo_recursive = True
            else:
                raw_tid = data.get("id")
                resolved_targets, undo_recursive = _undo_scope_from_journal(
                    str(raw_tid) if raw_tid is not None else None,
                    bool(data.get("last", False)),
                )
            effects = frozenset({Effect.READ, Effect.REPLACE})
            mode = Mode.EXECUTE if (exec_flag and not dry_flag) else Mode.PREVIEW
    elif name == "manifest" and bool(data.get("create")) and raw_out is not None:
        scan_raw = (str(data.get("target", ".")),)
        raw_targets = (*scan_raw, str(raw_out))
        scan_targets = build_targets(scan_raw, cwd)
        resolved_targets = build_targets(raw_targets, cwd)
        effects = frozenset({Effect.READ, Effect.CREATE})
        mode = Mode.EXECUTE
    elif name == "manifest" and data.get("verify") is not None:
        scan_raw = (str(data.get("target", ".")),)
        raw_targets = (*scan_raw, str(data["verify"]))
        scan_targets = build_targets(scan_raw, cwd)
        resolved_targets = build_targets(raw_targets, cwd)
        effects = frozenset({Effect.READ})
        mode = Mode.INSPECT
    elif raw_out is not None and name == "report":
        scan_raw = (str(data.get("target", ".")),)
        raw_targets = (*scan_raw, str(raw_out))
        scan_targets = build_targets(scan_raw, cwd)
        resolved_targets = build_targets(raw_targets, cwd)
        effects = frozenset({Effect.READ, Effect.CREATE})
        mode = Mode.EXECUTE
    elif "left" in data and "right" in data:
        raw_targets = (str(data["left"]), str(data["right"]))
        resolved_targets = build_targets(raw_targets, cwd)
        scan_targets = resolved_targets
        effects = frozenset({Effect.READ})
        mode = Mode.INSPECT
    else:
        raw_targets = (str(data.get("target", ".")),)
        resolved_targets = build_targets(raw_targets, cwd)
        scan_targets = resolved_targets
        effects = frozenset({Effect.READ})
        mode = Mode.INSPECT

    has_dir_target = any(_is_nonlink_dir(p) for p in scan_targets)
    if name == "undo":
        recursive_grant = undo_recursive
    else:
        recursive_grant = (name not in {"inspect", "checksum"}) and (
            bool(data.get("recursive", False)) or has_dir_target
        )
    grants = Grants(
        effects=effects,
        targets=resolved_targets,
        recursive=recursive_grant,
    )
    return data, mode, grants


def _dispatch(name: str, data: dict[str, object], output_format: str) -> None:
    from ustaad.cli import compose, dispatch

    cwd = Path.cwd()
    payload, mode, grants = build_files_execution(name, data, cwd=cwd)
    dispatch_options: dict[str, object] = (
        {"format": "human", "color": "never"}
        if output_format == "plain"
        else {"format": output_format}
    )
    code = dispatch(
        compose(),
        f"files.{name}",
        payload,
        cwd=cwd,
        root=cwd,
        output=sys.stdout.buffer,
        diagnostic=sys.stderr.buffer,
        mode=mode,
        grants=grants,
        options=dispatch_options,
    )
    raise typer.Exit(code=int(code))


def _common(
    target: str | None,
    recursive: bool,
    depth: int | None,
    include: list[str] | None,
    exclude: list[str] | None,
    include_hidden: bool,
    no_default_excludes: bool,
    limit: int,
) -> dict[str, object]:
    return {
        "target": target or ".",
        "recursive": recursive,
        "depth": depth,
        "include": tuple(include or ()),
        "exclude": tuple(exclude or ()),
        "include_hidden": include_hidden,
        "no_default_excludes": no_default_excludes,
        "limit": limit,
    }


Fmt = Annotated[str, typer.Option("--format")]


@files_app.command("find")
def find(
    target: Annotated[str | None, typer.Argument()] = None,
    name: Annotated[list[str] | None, typer.Option("--name")] = None,
    ext: Annotated[list[str] | None, typer.Option("--ext")] = None,
    type: str = "any",
    min_size: str | None = None,
    max_size: str | None = None,
    recursive: bool = False,
    depth: int | None = None,
    include: Annotated[list[str] | None, typer.Option("--include")] = None,
    exclude: Annotated[list[str] | None, typer.Option("--exclude")] = None,
    include_hidden: bool = False,
    no_default_excludes: bool = False,
    empty: bool = False,
    case_sensitive: bool = False,
    modified_within: str | None = None,
    modified_before: str | None = None,
    modified_after: str | None = None,
    created_within: str | None = None,
    sort: str = "path",
    descending: bool = False,
    limit: int = 100,
    output_format: Fmt = "human",
) -> None:
    data = _common(
        target,
        recursive,
        depth,
        include,
        exclude,
        include_hidden,
        no_default_excludes,
        limit,
    )
    data.update(
        {
            "type": type,
            "ext": tuple(ext or ()),
            "min_size": min_size,
            "max_size": max_size,
            "names": tuple(name or ()),
            "empty": empty,
            "case_sensitive": case_sensitive,
            "modified_within": modified_within,
            "modified_before": modified_before,
            "modified_after": modified_after,
            "created_within": created_within,
            "sort": sort,
            "descending": descending,
        }
    )
    _dispatch("find", data, output_format)


@files_app.command("large")
def large(
    target: Annotated[str | None, typer.Argument()] = None,
    min_size: str = "10MiB",
    top: int = DEFAULT_LARGE_TOP,
    recursive: bool = False,
    depth: int | None = None,
    ext: Annotated[list[str] | None, typer.Option("--ext")] = None,
    include: Annotated[list[str] | None, typer.Option("--include")] = None,
    exclude: Annotated[list[str] | None, typer.Option("--exclude")] = None,
    include_hidden: bool = False,
    no_default_excludes: bool = False,
    output_format: Fmt = "human",
) -> None:
    data = _common(
        target,
        recursive,
        depth,
        include,
        exclude,
        include_hidden,
        no_default_excludes,
        top,
    )
    data["ext"] = tuple(ext or ())
    data["min_size"] = min_size
    data["top"] = top
    _dispatch("large", data, output_format)


@files_app.command("size")
def size(
    target: Annotated[str | None, typer.Argument()] = None,
    by: str = "directory",
    recursive: bool = False,
    depth: int | None = None,
    include: Annotated[list[str] | None, typer.Option("--include")] = None,
    exclude: Annotated[list[str] | None, typer.Option("--exclude")] = None,
    include_hidden: bool = False,
    no_default_excludes: bool = False,
    top: int = DEFAULT_SIZE_TOP,
    output_format: Fmt = "human",
) -> None:
    data = _common(
        target,
        recursive,
        depth,
        include,
        exclude,
        include_hidden,
        no_default_excludes,
        top,
    )
    data.update({"by": by, "top": top})
    _dispatch("size", data, output_format)


@files_app.command("inspect")
def inspect(
    target: Annotated[str, typer.Argument()],
    hex_preview: bool = typer.Option(False, "--hex"),
    bytes: Annotated[int | None, typer.Option("--bytes")] = None,
    checksum: bool = typer.Option(False, "--checksum"),
    algorithm: Annotated[str | None, typer.Option("--algorithm")] = None,
    output_format: Fmt = "human",
) -> None:
    _dispatch(
        "inspect",
        {
            "target": target,
            "hex": hex_preview,
            "bytes": bytes,
            "checksum": checksum,
            "algorithm": algorithm,
        },
        output_format,
    )


@files_app.command("report")
def report(
    target: Annotated[str | None, typer.Argument()] = None,
    recursive: bool = False,
    depth: int | None = None,
    top: int = DEFAULT_REPORT_TOP,
    include: Annotated[list[str] | None, typer.Option("--include")] = None,
    exclude: Annotated[list[str] | None, typer.Option("--exclude")] = None,
    include_hidden: bool = False,
    no_gitignore: bool = False,
    no_default_excludes: bool = False,
    output_format: Fmt = "human",
    output: Annotated[str | None, typer.Option("--output", "-o")] = None,
) -> None:
    data = _common(
        target,
        recursive,
        depth,
        include,
        exclude,
        include_hidden,
        no_default_excludes,
        top,
    )
    data["top"] = top
    data["no_gitignore"] = no_gitignore
    data["output"] = output
    _dispatch("report", data, output_format)


@files_app.command("diff")
def diff(
    left: Annotated[str, typer.Argument()],
    right: Annotated[str, typer.Argument()],
    by: str = "metadata",
    algorithm: Annotated[str | None, typer.Option("--algorithm")] = None,
    recursive: bool = False,
    depth: int | None = None,
    include: Annotated[list[str] | None, typer.Option("--include")] = None,
    exclude: Annotated[list[str] | None, typer.Option("--exclude")] = None,
    include_hidden: bool = False,
    no_gitignore: bool = False,
    no_default_excludes: bool = False,
    limit: int = 100,
    output_format: Fmt = "human",
) -> None:
    _dispatch(
        "diff",
        {
            "left": left,
            "right": right,
            "by": by,
            "algorithm": algorithm,
            "recursive": recursive,
            "depth": depth,
            "include": tuple(include or ()),
            "exclude": tuple(exclude or ()),
            "include_hidden": include_hidden,
            "no_gitignore": no_gitignore,
            "no_default_excludes": no_default_excludes,
            "limit": limit,
        },
        output_format,
    )


@files_app.command("validate")
def validate(
    target: Annotated[str | None, typer.Argument()] = None,
    profile: str = "portable",
    recursive: bool = False,
    depth: int | None = None,
    strict: bool = False,
    max_name_length: int | None = None,
    max_path_length: int | None = None,
    limit: int = DEFAULT_VALIDATE_LIMIT,
    output_format: Fmt = "human",
) -> None:
    data = _common(target, recursive, depth, None, None, True, False, limit)
    data.update(
        {
            "profile": profile,
            "strict": strict,
            "max_name_length": max_name_length,
            "max_path_length": max_path_length,
        }
    )
    _dispatch("validate", data, output_format)


@files_app.command("checksum")
def checksum(
    files: Annotated[list[str] | None, typer.Argument()] = None,
    algorithm: str = DEFAULT_HASH_ALGORITHM,
    verify: Annotated[str | None, typer.Option("--verify")] = None,
    output_format: Fmt = "human",
) -> None:
    """Calculate or verify cryptographic/CRC32 checksums for regular files."""
    _dispatch(
        "checksum",
        {
            "targets": tuple(files or ()),
            "algorithm": algorithm,
            "verify": verify,
        },
        output_format,
    )


@files_app.command("manifest")
def manifest(
    ctx: typer.Context,
    target: Annotated[str, typer.Argument()],
    create: bool = typer.Option(False, "--create"),
    verify: Annotated[str | None, typer.Option("--verify")] = None,
    output: Annotated[str | None, typer.Option("--output", "-o")] = None,
    algorithm: Annotated[str | None, typer.Option("--algorithm")] = None,
    recursive: Annotated[bool, typer.Option("--recursive/--no-recursive")] = True,
    depth: int | None = None,
    include: Annotated[list[str] | None, typer.Option("--include")] = None,
    exclude: Annotated[list[str] | None, typer.Option("--exclude")] = None,
    include_hidden: bool = False,
    no_gitignore: bool = False,
    no_default_excludes: bool = False,
    limit: int = 100,
    output_format: Fmt = "human",
) -> None:
    """Create or verify deterministic versioned JSON integrity manifests."""
    scope_params = (
        "recursive",
        "depth",
        "include",
        "exclude",
        "include_hidden",
        "no_gitignore",
        "no_default_excludes",
    )
    scope_override = any(
        (src := ctx.get_parameter_source(p)) is not None and src.name == "COMMANDLINE"
        for p in scope_params
    )
    data = _common(
        target,
        recursive,
        depth,
        include,
        exclude,
        include_hidden,
        no_default_excludes,
        limit,
    )
    data.update(
        {
            "create": create,
            "verify": verify,
            "output": output,
            "algorithm": algorithm,
            "no_gitignore": no_gitignore,
            "scope_override_requested": scope_override,
        }
    )
    _dispatch("manifest", data, output_format)


@files_app.command("duplicates")
def duplicates(
    target: Annotated[str | None, typer.Argument()] = None,
    recursive: bool = False,
    depth: int | None = None,
    min_size: str = "0",
    extension: Annotated[list[str] | None, typer.Option("--extension", "--ext")] = None,
    include: Annotated[list[str] | None, typer.Option("--include")] = None,
    exclude: Annotated[list[str] | None, typer.Option("--exclude")] = None,
    include_hidden: bool = False,
    no_gitignore: bool = False,
    no_default_excludes: bool = False,
    top: int = DEFAULT_DUPLICATES_TOP,
    output_format: Fmt = "human",
) -> None:
    """Detect byte-verified groups of identical regular files read-only."""
    data = _common(
        target,
        recursive,
        depth,
        include,
        exclude,
        include_hidden,
        no_default_excludes,
        top,
    )
    data.update(
        {
            "ext": tuple(extension or ()),
            "min_size": min_size,
            "top": top,
            "no_gitignore": no_gitignore,
        }
    )
    _dispatch("duplicates", data, output_format)


@files_app.command("organize")
def organize(
    target: Annotated[str | None, typer.Argument()] = None,
    by: Annotated[str, typer.Option("--by")] = "extension",
    dest: Annotated[str | None, typer.Option("--dest")] = None,
    map_rules: Annotated[list[str] | None, typer.Option("--map")] = None,
    date_format: Annotated[str, typer.Option("--date-format")] = "day",
    on_conflict: Annotated[str, typer.Option("--on-conflict")] = "abort",
    recursive: bool = False,
    depth: int | None = None,
    include: Annotated[list[str] | None, typer.Option("--include")] = None,
    exclude: Annotated[list[str] | None, typer.Option("--exclude")] = None,
    include_hidden: bool = False,
    no_gitignore: bool = False,
    no_default_excludes: bool = False,
    limit: int = 100,
    execute: bool = False,
    dry_run: bool = False,
    output_format: Fmt = "human",
) -> None:
    """Safely organize files into structured subfolders with transaction journaling."""
    data = _common(
        target,
        recursive,
        depth,
        include,
        exclude,
        include_hidden,
        no_default_excludes,
        limit,
    )
    data.update(
        {
            "by": by,
            "dest": dest,
            "maps": tuple(map_rules or ()),
            "date_format": date_format,
            "on_conflict": on_conflict,
            "no_gitignore": no_gitignore,
            "execute": execute,
            "dry_run": dry_run,
        }
    )
    _dispatch("organize", data, output_format)


@files_app.command("rename")
def rename(
    target: Annotated[str | None, typer.Argument()] = None,
    prefix: Annotated[str | None, typer.Option("--prefix")] = None,
    suffix: Annotated[str | None, typer.Option("--suffix")] = None,
    find: Annotated[str | None, typer.Option("--find")] = None,
    replace: Annotated[str | None, typer.Option("--replace")] = None,
    lowercase: bool = False,
    uppercase: bool = False,
    remove_spaces: bool = False,
    replace_spaces: Annotated[str | None, typer.Option("--replace-spaces")] = None,
    number: bool = False,
    start: int = 1,
    pad: int = 3,
    ext: Annotated[str | None, typer.Option("--ext")] = None,
    recursive: bool = False,
    depth: int | None = None,
    include: Annotated[list[str] | None, typer.Option("--include")] = None,
    exclude: Annotated[list[str] | None, typer.Option("--exclude")] = None,
    include_hidden: bool = False,
    no_gitignore: bool = False,
    no_default_excludes: bool = False,
    limit: int = 100,
    execute: bool = False,
    dry_run: bool = False,
    output_format: Fmt = "human",
) -> None:
    """Safely batch-rename files with collision preflight and transaction journaling."""
    data = _common(
        target,
        recursive,
        depth,
        include,
        exclude,
        include_hidden,
        no_default_excludes,
        limit,
    )
    data.update(
        {
            "prefix": prefix,
            "suffix": suffix,
            "find": find,
            "replace": replace,
            "lowercase": lowercase,
            "uppercase": uppercase,
            "remove_spaces": remove_spaces,
            "replace_spaces": replace_spaces,
            "number": number,
            "start": start,
            "pad": pad,
            "new_ext": ext,
            "no_gitignore": no_gitignore,
            "execute": execute,
            "dry_run": dry_run,
        }
    )
    _dispatch("rename", data, output_format)


@files_app.command("undo")
def undo(
    list_tx: Annotated[bool, typer.Option("--list")] = False,
    tx_id: Annotated[str | None, typer.Option("--id")] = None,
    last: bool = False,
    target: Annotated[str | None, typer.Option("--target")] = None,
    execute: bool = False,
    dry_run: bool = False,
    output_format: Fmt = "human",
) -> None:
    """List recorded file transactions or safely preview/undo eligible ones."""
    _dispatch(
        "undo",
        {
            "list": list_tx,
            "id": tx_id,
            "last": last,
            "target": target,
            "execute": execute,
            "dry_run": dry_run,
        },
        output_format,
    )
