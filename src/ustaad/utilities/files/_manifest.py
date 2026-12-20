"""Batch 06B deterministic versioned integrity manifest create and verify."""

from __future__ import annotations

import os
import unicodedata
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, cast

from ustaad.core import Effect, Mode
from ustaad.core.contracts import (
    Cause,
    CommandResult,
    ExecutionContext,
    Finding,
    Outcome,
)
from ustaad.core.files import create_new
from ustaad.core.hashing import (
    DEFAULT_HASH_ALGORITHM,
    StreamingHasher,
    algorithm_limitations,
    canonicalize_algorithm,
    hash_traversed_file,
    map_hash_exception,
    normalize_expected_digest,
)
from ustaad.core.limits import Refused
from ustaad.core.paths import directory
from ustaad.core.policy import Plan, authorize
from ustaad.core.protection import RedactionPolicy, sanitize_diagnostic_text
from ustaad.core.reporting import resolve_exit
from ustaad.core.traversal import (
    MANDATORY_EXCLUDED_DIRS,
    MANDATORY_EXCLUDED_NAMES,
    SkippedEntry,
    TraversalEntry,
    TraversalFailure,
    TraversalResult,
    inspect_target_entry,
    read_traversed_file_bounded,
)
from ustaad.exit_codes import ExitCode
from ustaad.utilities.files._report import validate_new_output
from ustaad.utilities.json import JsonValidationError, parse_json_bytes, serialize_json
from ustaad.utilities.text._common import (
    TextCommandFailure,
    map_refused,
    scope_root,
)

if TYPE_CHECKING:
    from ustaad.utilities.files.inventory import Entry, InventoryOptions

MANIFEST_SCHEMA = "ustaad.files.manifest"
MANIFEST_VERSION = 1
MAX_MANIFEST_ENTRIES = 100_000
MAX_MANIFEST_BYTES = 32 * 1024 * 1024
MAX_MANIFEST_PATH_LEN = 4096
MAX_INT64 = (1 << 63) - 1

_TOP_KEYS = frozenset(
    {"schema", "version", "algorithm", "complete", "scope", "entries"}
)
_SCOPE_KEYS = frozenset(
    {
        "recursive",
        "depth",
        "include",
        "exclude",
        "include_hidden",
        "use_gitignore",
        "default_excludes",
        "self_excluded_path",
    }
)
_ENTRY_KEYS = frozenset({"path", "size_bytes", "checksum"})


def _safe(value: str, policy: RedactionPolicy) -> str:
    return sanitize_diagnostic_text(value, policy)


def _fail(
    ctx: ExecutionContext,
    code: ExitCode,
    kind: str,
    message: str,
    note: str | None = None,
) -> CommandResult:
    notes = (_safe(note, ctx.diagnostics),) if note else ()
    return CommandResult(
        ctx.command_id,
        errors=(Cause(0, 0, code, kind),),
        message=_safe(message, ctx.diagnostics),
        notes=notes,
    )


def _validate_manifest_rel_path(raw_path: object, *, label: str = "entry path") -> str:
    if not isinstance(raw_path, str):
        raise ValueError(f"Manifest {label} must be a string.")
    if not raw_path:
        raise ValueError(f"Manifest {label} cannot be empty.")
    if len(raw_path) > MAX_MANIFEST_PATH_LEN:
        raise ValueError(f"Manifest {label} exceeds maximum length.")
    if "\x00" in raw_path or any(ord(ch) < 32 for ch in raw_path):
        raise ValueError(f"Manifest {label} contains unsafe control characters.")
    if "\\" in raw_path or raw_path.startswith("/") or raw_path.endswith("/"):
        raise ValueError(f"Manifest {label} uses unsafe or non-canonical separators.")
    if "//" in raw_path or ":" in raw_path or Path(raw_path).is_absolute():
        raise ValueError(f"Manifest {label} must be a relative slash-separated path.")
    segments = raw_path.split("/")
    for seg in segments:
        if seg in {"", ".", ".."}:
            raise ValueError(
                f"Manifest {label} contains empty or relative dot segment."
            )
        seg_cf = seg.casefold()
        if seg_cf in MANDATORY_EXCLUDED_DIRS or seg_cf in MANDATORY_EXCLUDED_NAMES:
            raise ValueError(
                f"Manifest {label} references mandatory protected path '{seg}'."
            )
    return raw_path


def _has_ancestor(rel_path: str, paths: set[str]) -> bool:
    if rel_path in paths:
        return True
    parts = rel_path.split("/")
    cur = ""
    for part in parts[:-1]:
        cur = f"{cur}/{part}" if cur else part
        if cur in paths:
            return True
    return False


def _find_skip_entry(
    rel_path: str, skipped_map: dict[str, SkippedEntry]
) -> SkippedEntry | None:
    if rel_path in skipped_map:
        return skipped_map[rel_path]
    parts = rel_path.split("/")
    cur = ""
    for part in parts[:-1]:
        cur = f"{cur}/{part}" if cur else part
        if cur in skipped_map:
            return skipped_map[cur]
    return None


def _is_unsafe_skip(skip: SkippedEntry) -> bool:
    return skip.reason != "mandatory-excluded" and skip.category in {
        "link",
        "policy",
        "unsupported",
        "error",
    }


def _parse_and_validate_manifest(
    raw_bytes: bytes,
    policy: RedactionPolicy,
) -> tuple[
    str,
    bool,
    dict[str, object],
    dict[str, tuple[int, str]],
]:
    """Strictly parse and validate an untrusted JSON manifest before filesystem work."""
    parsed = parse_json_bytes(raw_bytes, label="Manifest file", max_depth=16)
    root = parsed.value
    if not isinstance(root, dict):
        raise ValueError("Manifest root must be a JSON object.")
    root_dict = cast(dict[str, object], root)
    if frozenset(root_dict) != _TOP_KEYS:
        raise ValueError("Manifest contains missing or unknown top-level fields.")

    if root_dict["schema"] != MANIFEST_SCHEMA:
        raise ValueError("Unsupported manifest schema identifier.")
    ver = root_dict["version"]
    if type(ver) is not int or ver != MANIFEST_VERSION:
        raise ValueError("Unsupported manifest schema version.")

    raw_alg = root_dict["algorithm"]
    if not isinstance(raw_alg, str):
        raise ValueError("Manifest algorithm must be a string.")
    canon_alg = canonicalize_algorithm(raw_alg)
    StreamingHasher(canon_alg)

    complete_val = root_dict["complete"]
    if type(complete_val) is not bool:
        raise ValueError("Manifest complete field must be boolean.")

    scope_obj = root_dict["scope"]
    if not isinstance(scope_obj, dict):
        raise ValueError("Manifest scope must be a JSON object.")
    scope_dict = cast(dict[str, object], scope_obj)
    if frozenset(scope_dict) != _SCOPE_KEYS:
        raise ValueError("Manifest scope contains missing or unknown fields.")

    for bool_key in (
        "recursive",
        "include_hidden",
        "use_gitignore",
        "default_excludes",
    ):
        if type(scope_dict[bool_key]) is not bool:
            raise ValueError(f"Manifest scope.{bool_key} must be boolean.")

    depth_val = scope_dict["depth"]
    if depth_val is not None and (type(depth_val) is not int or depth_val < 0):
        raise ValueError("Manifest scope.depth must be null or a non-negative integer.")

    for list_key in ("include", "exclude"):
        val_l = scope_dict[list_key]
        if not isinstance(val_l, list):
            raise ValueError(f"Manifest scope.{list_key} must be a list of strings.")
        val_items = cast(list[object], val_l)
        if any(not isinstance(x, str) for x in val_items):
            raise ValueError(f"Manifest scope.{list_key} must be a list of strings.")

    self_excl = scope_dict["self_excluded_path"]
    if self_excl is not None:
        _validate_manifest_rel_path(self_excl, label="self_excluded_path")

    entries_obj = root_dict["entries"]
    if not isinstance(entries_obj, list):
        raise ValueError("Manifest entries must be a JSON array.")
    entries_list = cast(list[object], entries_obj)
    if len(entries_list) > MAX_MANIFEST_ENTRIES:
        raise ValueError(f"Manifest entries exceed limit ({MAX_MANIFEST_ENTRIES}).")

    validated: dict[str, tuple[int, str]] = {}
    case_seen: dict[str, str] = {}
    for item in entries_list:
        if not isinstance(item, dict):
            raise ValueError("Manifest entry must be a JSON object.")
        ed = cast(dict[str, object], item)
        if frozenset(ed) != _ENTRY_KEYS:
            raise ValueError("Manifest entry contains missing or unknown fields.")
        rel_path = _validate_manifest_rel_path(ed["path"])
        if rel_path in validated:
            raise ValueError(
                f"Duplicate manifest entry path: '{_safe(rel_path, policy)}'."
            )
        if os.name == "nt":
            nc_key = rel_path.casefold()
            if nc_key in case_seen:
                raise ValueError(
                    f"Ambiguous case-colliding manifest paths: "
                    f"'{_safe(case_seen[nc_key], policy)}' vs "
                    f"'{_safe(rel_path, policy)}'."
                )
            case_seen[nc_key] = rel_path

        size_val = ed["size_bytes"]
        if type(size_val) is not int or size_val < 0 or size_val > MAX_INT64:
            raise ValueError(
                f"Invalid manifest size_bytes for '{_safe(rel_path, policy)}'."
            )
        ck_raw = ed["checksum"]
        if not isinstance(ck_raw, str):
            raise ValueError("Manifest checksum must be a hexadecimal string.")
        ck_norm = normalize_expected_digest(ck_raw, canon_alg)
        validated[rel_path] = (size_val, ck_norm)

    return canon_alg, complete_val, scope_dict, validated


def run_manifest_command(
    ctx: ExecutionContext | None,
    target: str,
    options: InventoryOptions,
    *,
    create: bool = False,
    verify: str | None = None,
    output: str | None = None,
    algorithm: str | None = None,
    scope_override_requested: bool = False,
    traverse_fn: Callable[
        [str | Path, InventoryOptions, ExecutionContext | None],
        tuple[TraversalResult, tuple[Entry, ...], tuple[tuple[str, str], ...]],
    ],
) -> CommandResult:
    """Create or strictly verify deterministic versioned filesystem manifests."""
    if ctx is None:
        raise PermissionError("filesystem execution context is required")

    if create and verify is not None:
        return _fail(
            ctx,
            ExitCode.USAGE_ERROR,
            "invalid-option",
            "Specify either --create or --verify, not both.",
        )
    if not create and verify is None:
        return _fail(
            ctx,
            ExitCode.USAGE_ERROR,
            "invalid-option",
            "Specify --create -o PATH or --verify MANIFEST.",
        )

    if create:
        if output is None:
            return _fail(
                ctx,
                ExitCode.USAGE_ERROR,
                "missing-output",
                "--create requires --output PATH (-o).",
            )
        return _run_create_manifest(
            ctx,
            target,
            options,
            output=output,
            algorithm=algorithm or DEFAULT_HASH_ALGORITHM,
            traverse_fn=traverse_fn,
        )

    # Verification mode
    if output is not None:
        return _fail(
            ctx,
            ExitCode.USAGE_ERROR,
            "invalid-option",
            "--output cannot be used with --verify.",
        )
    if algorithm is not None:
        return _fail(
            ctx,
            ExitCode.USAGE_ERROR,
            "invalid-option",
            "Verification uses the algorithm recorded in the manifest; "
            "do not supply --algorithm with --verify.",
        )
    if scope_override_requested:
        return _fail(
            ctx,
            ExitCode.USAGE_ERROR,
            "invalid-option",
            "Verification uses the scope recorded in the manifest; "
            "do not override discovery filters with --verify.",
        )
    assert verify is not None
    return _run_verify_manifest(
        ctx,
        target,
        verify_path=verify,
        limit=options.limit,
        traverse_fn=traverse_fn,
    )


def _run_create_manifest(
    ctx: ExecutionContext,
    target: str,
    options: InventoryOptions,
    *,
    output: str,
    algorithm: str,
    traverse_fn: Callable[
        [str | Path, InventoryOptions, ExecutionContext | None],
        tuple[TraversalResult, tuple[Entry, ...], tuple[tuple[str, str], ...]],
    ],
) -> CommandResult:
    policy = ctx.diagnostics
    try:
        canon_alg = canonicalize_algorithm(algorithm)
        StreamingHasher(canon_alg)
        output_facts = validate_new_output(
            output,
            target,
            ctx,
            same_msg="Manifest output path must be different from target directory.",
        )
        traversal, entries, skipped = traverse_fn(target, options, ctx)
    except KeyboardInterrupt:
        return CommandResult(
            ctx.command_id,
            interrupted=True,
            message="Manifest creation interrupted by user.",
        )
    except TextCommandFailure as exc:
        return _fail(ctx, exc.code, exc.kind, exc.message, exc.note)
    except TraversalFailure as exc:
        return _fail(ctx, exc.code, exc.kind, exc.message, exc.note)
    except Exception as exc:
        code, kind, msg = map_hash_exception(exc, label="manifest creation")
        return _fail(ctx, code, kind, msg)

    if traversal.is_file_target:
        return _fail(
            ctx,
            ExitCode.USAGE_ERROR,
            "directory-required",
            "Manifest creation requires a directory root.",
        )

    self_rel: str | None = None
    if output_facts.path.is_relative_to(traversal.root):
        self_rel = output_facts.path.relative_to(traversal.root).as_posix()

    file_entries = sorted(
        (
            e
            for e in traversal.entries
            if not e.is_dir and (self_rel is None or e.rel_path != self_rel)
        ),
        key=lambda x: x.rel_path,
    )
    allowed_rel = {e.path for e in entries}
    eligible_files = [e for e in file_entries if e.rel_path in allowed_rel]

    manifest_entries: list[dict[str, object]] = []
    hash_errors: list[Cause] = []
    warnings = list(traversal.warnings)
    limitations = list(traversal.limitations)
    limitations.extend(algorithm_limitations(canon_alg))

    bytes_hashed = 0
    budget_exhausted = False
    interrupted = False

    for idx, t_entry in enumerate(eligible_files):
        if budget_exhausted:
            hash_errors.append(
                Cause(
                    1, idx, ExitCode.SAFETY_REFUSAL, "skipped-after-budget-exhaustion"
                )
            )
            continue
        try:
            ctx.budget.checkpoint()
            hres = hash_traversed_file(t_entry, ctx, canon_alg)
        except KeyboardInterrupt:
            interrupted = True
            break
        except Exception as exc:
            code, kind, msg = map_hash_exception(exc, label=t_entry.rel_path)
            hash_errors.append(Cause(1, idx, code, kind))
            warnings.append(_safe(f"{t_entry.rel_path}: {msg}", policy))
            if kind in {"input_bytes", "deadline"}:
                budget_exhausted = True
            continue

        bytes_hashed += hres.bytes_processed
        manifest_entries.append(
            {
                "path": t_entry.rel_path,
                "size_bytes": hres.logical_size,
                "checksum": hres.digest,
            }
        )

    if interrupted:
        return CommandResult(
            ctx.command_id,
            results=(Outcome(0, "inventory", "read", ("partial",)),)
            if manifest_entries or traversal.entries
            else (),
            warnings=tuple(_safe(w, policy) for w in warnings),
            limitations=tuple(_safe(lim, policy) for lim in limitations),
            interrupted=True,
            message="Manifest creation interrupted by user; no output written.",
        )

    if len(manifest_entries) > MAX_MANIFEST_ENTRIES:
        return _fail(
            ctx,
            ExitCode.SAFETY_REFUSAL,
            "limit-exceeded",
            f"Manifest entries exceed maximum bound ({MAX_MANIFEST_ENTRIES}).",
        )

    overall_complete = traversal.complete and len(hash_errors) == 0
    if not traversal.complete and traversal.incomplete_reason:
        limitations.append(traversal.incomplete_reason)

    scope_obj: dict[str, object] = {
        "recursive": options.recursive,
        "depth": options.depth,
        "include": list(options.include),
        "exclude": list(options.exclude),
        "include_hidden": options.include_hidden,
        "use_gitignore": options.use_gitignore,
        "default_excludes": options.default_excludes,
        "self_excluded_path": self_rel,
    }
    manifest_doc: dict[str, object] = {
        "schema": MANIFEST_SCHEMA,
        "version": MANIFEST_VERSION,
        "algorithm": canon_alg,
        "complete": overall_complete,
        "scope": scope_obj,
        "entries": manifest_entries,
    }

    try:
        payload_bytes = serialize_json(
            manifest_doc,
            indent=2,
            sort_keys=False,
            ensure_ascii=False,
            trailing_newline=True,
            max_output_bytes=ctx.budget.limits.output_bytes,
        )
    except TextCommandFailure as exc:
        return _fail(ctx, exc.code, exc.kind, exc.message, exc.note)

    safe_out = _safe(str(output_facts.path), policy)
    safe_root = _safe(str(traversal.root), policy)
    if ctx.mode == Mode.PREVIEW:
        try:
            ctx.budget.charge("output_bytes", len(payload_bytes))
            if directory(output_facts.path.parent) != output_facts.parents:
                raise Refused("parent changed")
            if output_facts.path.exists() or output_facts.path.is_symlink():
                raise Refused("collision")
        except Refused as exc:
            err = map_refused(exc)
            return _fail(ctx, err.code, err.kind, err.message)
        return CommandResult(
            ctx.command_id,
            results=(Outcome(0, "output", "planned"),),
            preview=True,
            warnings=tuple(_safe(w, policy) for w in warnings),
            limitations=tuple(_safe(lim, policy) for lim in limitations),
            outputs=(safe_out,),
            notes=("Dry-run preview only. No manifest file was created.",),
            message="Manifest creation preview complete.",
            summary_items=(
                ("Target", safe_root),
                ("Output", safe_out),
                ("Algorithm", canon_alg),
                ("Entries", str(len(manifest_entries))),
                ("Complete", str(overall_complete)),
            ),
            data=(
                ("mode", "create"),
                ("schema", MANIFEST_SCHEMA),
                ("version", MANIFEST_VERSION),
                ("target", safe_root),
                ("output", safe_out),
                ("algorithm", canon_alg),
                ("entries_count", len(manifest_entries)),
                ("bytes_hashed", bytes_hashed),
                ("complete", overall_complete),
                ("exported", False),
                ("preview", True),
            ),
        )

    out_ctx = replace(ctx, root=scope_root(ctx, output_facts.path))
    try:
        permit = authorize(out_ctx, Plan(Effect.CREATE, output_facts.path))
    except Refused as exc:
        err = map_refused(exc)
        return _fail(ctx, err.code, err.kind, err.message)
    if permit is None:
        return _fail(
            ctx,
            ExitCode.SAFETY_REFUSAL,
            "unsafe-path",
            "Output creation is not authorized in current mode.",
        )

    create_res = create_new(
        permit, output_facts, payload_bytes, private=True, conflict="abort"
    )
    create_code = resolve_exit(create_res)
    if create_res.interrupted or create_code == ExitCode.USER_INTERRUPTED:
        return replace(
            create_res,
            command_id=ctx.command_id,
            message="Manifest export interrupted by user.",
        )
    if create_code != ExitCode.SUCCESS:
        err_msg = (
            "Manifest export refused due to output safety check or byte limit."
            if create_code == ExitCode.SAFETY_REFUSAL
            else "Failed to write manifest output file."
        )
        return CommandResult(
            ctx.command_id,
            results=create_res.results,
            errors=create_res.errors,
            warnings=tuple(_safe(w, policy) for w in warnings),
            skipped=tuple((_safe(p, policy), r) for p, r in skipped[:25]),
            limitations=tuple(_safe(lim, policy) for lim in limitations),
            message=err_msg,
        )

    causes: list[Cause] = []
    if not traversal.complete:
        causes.append(
            Cause(
                1,
                0,
                traversal.incomplete_code or ExitCode.INPUT_ERROR,
                traversal.incomplete_kind or "incomplete-scan",
            )
        )
    causes.extend(hash_errors)

    outcomes = (
        Outcome(
            0, "inventory", "read", ("inspected",) if overall_complete else ("partial",)
        ),
        Outcome(1, "output", "committed", ("created",)),
    )
    msg = (
        "Integrity manifest created."
        if overall_complete
        else "Incomplete integrity manifest exported."
    )
    return CommandResult(
        ctx.command_id,
        results=outcomes,
        errors=tuple(causes),
        warnings=tuple(_safe(w, policy) for w in warnings),
        skipped=tuple((_safe(p, policy), r) for p, r in skipped[:25]),
        limitations=tuple(_safe(lim, policy) for lim in limitations),
        outputs=(safe_out,),
        notes=("Target filesystem contents were not modified.",),
        message=msg,
        summary_items=(
            ("Target", safe_root),
            ("Output", safe_out),
            ("Algorithm", canon_alg),
            ("Entries", str(len(manifest_entries))),
            ("Bytes hashed", str(bytes_hashed)),
            ("Export bytes", str(len(payload_bytes))),
            ("Complete", str(overall_complete)),
        ),
        data=(
            ("mode", "create"),
            ("schema", MANIFEST_SCHEMA),
            ("version", MANIFEST_VERSION),
            ("target", safe_root),
            ("output", safe_out),
            ("algorithm", canon_alg),
            ("scope", scope_obj),
            ("self_excluded_path", _safe(self_rel, policy) if self_rel else None),
            ("entries_count", len(manifest_entries)),
            ("bytes_hashed", bytes_hashed),
            ("export_bytes", len(payload_bytes)),
            ("skipped_count", len(skipped)),
            ("complete", overall_complete),
            ("exported", True),
        ),
    )


def _run_verify_manifest(
    ctx: ExecutionContext,
    target: str,
    *,
    verify_path: str,
    limit: int,
    traverse_fn: Callable[
        [str | Path, InventoryOptions, ExecutionContext | None],
        tuple[TraversalResult, tuple[Entry, ...], tuple[tuple[str, str], ...]],
    ],
) -> CommandResult:
    from ustaad.utilities.files.inventory import InventoryOptions

    policy = ctx.diagnostics
    try:
        if limit < 0:
            raise ValueError("limit cannot be negative")
        man_entry = inspect_target_entry(verify_path, ctx)
        if man_entry.is_dir:
            raise ValueError("Manifest path must be a regular file, not a directory.")
        man_bytes = read_traversed_file_bounded(
            man_entry,
            ctx,
            max_file_bytes=min(MAX_MANIFEST_BYTES, ctx.budget.limits.input_bytes),
        )
        canon_alg, man_complete, scope_dict, expected_map = (
            _parse_and_validate_manifest(man_bytes, policy)
        )
    except (ValueError, JsonValidationError) as exc:
        return _fail(ctx, ExitCode.VALIDATION_FAILURE, "invalid-manifest", str(exc))
    except TextCommandFailure as exc:
        return _fail(ctx, exc.code, exc.kind, exc.message, exc.note)
    except TraversalFailure as exc:
        return _fail(ctx, exc.code, exc.kind, exc.message, exc.note)
    except Exception as exc:
        code, kind, msg = map_hash_exception(exc, label="manifest file")
        return _fail(ctx, code, kind, msg)

    raw_depth = scope_dict["depth"]
    rec_opts = InventoryOptions(
        recursive=bool(scope_dict["recursive"]),
        depth=int(cast(int, raw_depth)) if raw_depth is not None else None,
        include=tuple(cast(list[str], scope_dict["include"])),
        exclude=tuple(cast(list[str], scope_dict["exclude"])),
        include_hidden=bool(scope_dict["include_hidden"]),
        use_gitignore=bool(scope_dict["use_gitignore"]),
        default_excludes=bool(scope_dict["default_excludes"]),
    )

    try:
        traversal, filtered_entries, skipped = traverse_fn(target, rec_opts, ctx)
    except KeyboardInterrupt:
        return CommandResult(
            ctx.command_id,
            interrupted=True,
            message="Manifest verification interrupted by user.",
        )
    except TraversalFailure as exc:
        return _fail(ctx, exc.code, exc.kind, exc.message, exc.note)

    if traversal.is_file_target:
        return _fail(
            ctx,
            ExitCode.USAGE_ERROR,
            "directory-required",
            "Manifest verification requires a directory root.",
        )

    actual_manifest_rel: str | None = None
    if man_entry.path.is_relative_to(traversal.root):
        actual_manifest_rel = man_entry.path.relative_to(traversal.root).as_posix()

    allowed_rels = {e.path for e in filtered_entries}
    disk_map: dict[str, TraversalEntry] = {}
    ambiguous_paths: set[str] = set()
    case_map: dict[str, str] = {}
    nfc_map: dict[str, str] = {}
    for te in traversal.entries:
        if not te.is_dir and te.rel_path not in allowed_rels:
            continue
        if te.rel_path in disk_map:
            ambiguous_paths.add(te.rel_path)
            continue
        disk_map[te.rel_path] = te
        if os.name == "nt":
            cf = te.rel_path.casefold()
            if cf in case_map and case_map[cf] != te.rel_path:
                ambiguous_paths.update({te.rel_path, case_map[cf]})
            else:
                case_map[cf] = te.rel_path
        nfc = unicodedata.normalize("NFC", te.rel_path)
        if nfc in nfc_map and nfc_map[nfc] != te.rel_path:
            ambiguous_paths.update({te.rel_path, nfc_map[nfc]})
        else:
            nfc_map[nfc] = te.rel_path

    skipped_map = {s.rel_path: s for s in traversal.skipped}
    unsafe_skips = {s.rel_path for s in traversal.skipped if _is_unsafe_skip(s)}

    unchanged_count = 0
    modified_count = 0
    missing_count = 0
    unexpected_count = 0
    indeterminate_count = 0
    bytes_hashed = 0
    details: list[dict[str, object]] = []
    findings: list[Finding] = []
    verify_errors: list[Cause] = []
    warnings = list(traversal.warnings)
    limitations = list(traversal.limitations)
    limitations.extend(algorithm_limitations(canon_alg))

    if not man_complete:
        limitations.append(
            "Source manifest is marked incomplete; verification cannot certify full "
            "tree integrity."
        )

    all_keys = sorted(
        set(expected_map)
        | {
            rel
            for rel, te in disk_map.items()
            if not te.is_dir
            and rel != actual_manifest_rel
            and te.object_id != man_entry.object_id
        }
        | unsafe_skips
    )
    budget_exhausted = False
    interrupted = False

    for idx, rel in enumerate(all_keys):
        safe_rel = _safe(rel, policy)
        if rel in ambiguous_paths:
            indeterminate_count += 1
            details.append(
                {
                    "path": safe_rel,
                    "classification": "indeterminate",
                    "reason": "ambiguous-relative-path",
                }
            )
            continue

        in_man = rel in expected_map
        te_cur = disk_map.get(rel)

        if in_man and te_cur is not None:
            exp_size, exp_digest = expected_map[rel]
            if te_cur.is_dir:
                modified_count += 1
                details.append(
                    {
                        "path": safe_rel,
                        "classification": "modified",
                        "reason": "type-conflict",
                        "expected_size": exp_size,
                        "actual_type": "directory",
                    }
                )
                findings.append(
                    Finding(
                        "manifest-modified",
                        "error",
                        safe_rel,
                        ExitCode.VALIDATION_FAILURE,
                    )
                )
                continue
            if te_cur.size != exp_size:
                modified_count += 1
                details.append(
                    {
                        "path": safe_rel,
                        "classification": "modified",
                        "reason": "size-mismatch",
                        "expected_size": exp_size,
                        "actual_size": te_cur.size,
                    }
                )
                findings.append(
                    Finding(
                        "manifest-modified",
                        "error",
                        safe_rel,
                        ExitCode.VALIDATION_FAILURE,
                    )
                )
                continue
            if budget_exhausted:
                indeterminate_count += 1
                details.append(
                    {
                        "path": safe_rel,
                        "classification": "indeterminate",
                        "reason": "skipped-after-budget-exhaustion",
                    }
                )
                continue
            try:
                hres = hash_traversed_file(te_cur, ctx, canon_alg)
            except KeyboardInterrupt:
                interrupted = True
                indeterminate_count += 1
                details.append(
                    {
                        "path": safe_rel,
                        "classification": "indeterminate",
                        "reason": "interrupted",
                    }
                )
                break
            except Exception as exc:
                code, kind, _ = map_hash_exception(exc, label=safe_rel)
                indeterminate_count += 1
                details.append(
                    {
                        "path": safe_rel,
                        "classification": "indeterminate",
                        "reason": kind,
                    }
                )
                verify_errors.append(Cause(1, idx, code, kind))
                if kind in {"input_bytes", "deadline"}:
                    budget_exhausted = True
                continue

            bytes_hashed += hres.bytes_processed
            if hres.digest == exp_digest:
                unchanged_count += 1
            else:
                modified_count += 1
                details.append(
                    {
                        "path": safe_rel,
                        "classification": "modified",
                        "reason": "checksum-mismatch",
                        "expected_size": exp_size,
                        "actual_size": te_cur.size,
                        "expected_checksum": exp_digest,
                        "actual_checksum": hres.digest,
                    }
                )
                findings.append(
                    Finding(
                        "manifest-modified",
                        "error",
                        safe_rel,
                        ExitCode.VALIDATION_FAILURE,
                    )
                )
            continue

        if in_man and te_cur is None:
            skip_hit = _find_skip_entry(rel, skipped_map)
            if (
                skip_hit is not None
                or _has_ancestor(rel, unsafe_skips)
                or not traversal.complete
            ):
                indeterminate_count += 1
                details.append(
                    {
                        "path": safe_rel,
                        "classification": "indeterminate",
                        "reason": skip_hit.reason
                        if skip_hit
                        else "incomplete-inventory",
                    }
                )
            else:
                missing_count += 1
                details.append(
                    {"path": safe_rel, "classification": "missing", "reason": "missing"}
                )
                findings.append(
                    Finding(
                        "manifest-missing",
                        "error",
                        safe_rel,
                        ExitCode.VALIDATION_FAILURE,
                    )
                )
            continue

        if not in_man and te_cur is not None and not te_cur.is_dir:
            if not man_complete:
                indeterminate_count += 1
                details.append(
                    {
                        "path": safe_rel,
                        "classification": "indeterminate",
                        "reason": "source-manifest-incomplete",
                    }
                )
            else:
                unexpected_count += 1
                details.append(
                    {
                        "path": safe_rel,
                        "classification": "unexpected",
                        "reason": "not-in-manifest",
                        "actual_size": te_cur.size,
                    }
                )
                findings.append(
                    Finding(
                        "manifest-unexpected",
                        "error",
                        safe_rel,
                        ExitCode.VALIDATION_FAILURE,
                    )
                )
            continue

        if rel in unsafe_skips:
            indeterminate_count += 1
            details.append(
                {
                    "path": safe_rel,
                    "classification": "indeterminate",
                    "reason": skipped_map[rel].reason
                    if rel in skipped_map
                    else "unsafe",
                }
            )

    verified_complete = (
        man_complete
        and traversal.complete
        and not interrupted
        and len(verify_errors) == 0
        and indeterminate_count == 0
    )
    differences = modified_count + missing_count + unexpected_count
    effective_limit = min(limit, ctx.budget.limits.findings)
    shown_details = details[:limit]
    shown_findings = findings[:effective_limit]

    causes: list[Cause] = []
    if not traversal.complete:
        causes.append(
            Cause(
                1,
                0,
                traversal.incomplete_code or ExitCode.INPUT_ERROR,
                traversal.incomplete_kind or "incomplete-scan",
            )
        )
    causes.extend(verify_errors)
    if not causes and not man_complete:
        causes.append(Cause(1, 0, ExitCode.VALIDATION_FAILURE, "incomplete-manifest"))
    if not causes and indeterminate_count > 0:
        causes.append(Cause(1, 0, ExitCode.INPUT_ERROR, "indeterminate-entries"))
    if (
        not causes
        and differences > 0
        and not any(f.code == ExitCode.VALIDATION_FAILURE for f in shown_findings)
    ):
        causes.append(Cause(1, 0, ExitCode.VALIDATION_FAILURE, "verification-failed"))

    safe_man = _safe(str(man_entry.path), policy)
    safe_root = _safe(str(traversal.root), policy)
    section_lines = tuple(
        f"{str(d['classification']).upper():<13} {d['path']} ({d['reason']})"
        for d in shown_details
    )
    outcomes = (
        Outcome(
            0,
            "manifest",
            "read",
            ("inspected",) if verified_complete and differences == 0 else ("partial",),
        ),
    )

    msg = "Manifest verification passed."
    if interrupted:
        msg = "Manifest verification interrupted by user."
    elif not verified_complete:
        msg = "Manifest verification incomplete."
    elif differences > 0:
        msg = f"Manifest verification failed ({differences} difference(s))."

    return CommandResult(
        ctx.command_id,
        results=outcomes,
        errors=tuple(causes),
        findings=tuple(shown_findings),
        warnings=tuple(_safe(w, policy) for w in warnings),
        skipped=tuple((_safe(p, policy), r) for p, r in skipped[:25]),
        limitations=tuple(_safe(lim, policy) for lim in limitations),
        interrupted=interrupted,
        message=msg,
        summary_items=(
            ("Target", safe_root),
            ("Manifest", safe_man),
            ("Algorithm", canon_alg),
            ("Unchanged", str(unchanged_count)),
            ("Modified", str(modified_count)),
            ("Missing", str(missing_count)),
            ("Unexpected", str(unexpected_count)),
            ("Indeterminate", str(indeterminate_count)),
            ("Complete", str(verified_complete)),
        ),
        sections=(("VERIFICATION", section_lines),) if section_lines else (),
        data=(
            ("mode", "verify"),
            ("schema", MANIFEST_SCHEMA),
            ("version", MANIFEST_VERSION),
            ("target", safe_root),
            ("manifest", safe_man),
            ("algorithm", canon_alg),
            ("manifest_complete", man_complete),
            ("scope", scope_dict),
            ("unchanged_count", unchanged_count),
            ("modified_count", modified_count),
            ("missing_count", missing_count),
            ("unexpected_count", unexpected_count),
            ("indeterminate_count", indeterminate_count),
            ("differences", differences),
            ("bytes_hashed", bytes_hashed),
            ("total_details", len(details)),
            ("returned_details", len(shown_details)),
            ("omitted_details", len(details) - len(shown_details)),
            ("truncated", len(details) > len(shown_details)),
            ("complete", verified_complete),
            ("items", shown_details),
        ),
    )
