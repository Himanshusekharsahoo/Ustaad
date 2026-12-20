"""Batch 06A.6 read-only cross-platform filesystem compatibility validator."""

from __future__ import annotations

import os
import re
import stat
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from ustaad.core.contracts import (
    Cause,
    CommandResult,
    ExecutionContext,
    Finding,
    Outcome,
)
from ustaad.core.limits import Refused
from ustaad.core.paths import identity, is_protected_path, linked, local
from ustaad.core.protection import RedactionPolicy, sanitize_diagnostic_text
from ustaad.core.traversal import (
    MANDATORY_EXCLUDED_DIRS,
    MANDATORY_EXCLUDED_NAMES,
    TraversalFailure,
    TraversalResult,
)
from ustaad.exit_codes import ExitCode

if TYPE_CHECKING:
    from ustaad.utilities.files.inventory import Entry, InventoryOptions

Severity = Literal["error", "warning", "info"]

MAX_VALIDATED_GROUPS = 50_000
MAX_RETAINED_DIAGNOSTICS = 100
DEFAULT_VALIDATE_LIMIT = 100

_WINDOWS_FORBIDDEN_CHARS = frozenset('<>:"/\\|?*')
_WINDOWS_RESERVED_RE = re.compile(
    r"^(?:con|prn|aux|nul|conin\$|conout\$|(?:com|lpt)[1-9¹²³])$",
    re.IGNORECASE,
)
_BIDI_CONTROL_CHARS = frozenset(
    {
        "\u202a",
        "\u202b",
        "\u202c",
        "\u202d",
        "\u202e",
        "\u2066",
        "\u2067",
        "\u2068",
        "\u2069",
    }
)


@dataclass(frozen=True)
class ProfileSpec:
    name: str
    default_max_name_length: int
    default_max_path_length: int
    name_unit: str
    path_unit: str
    path_default_is_warning: bool
    normalization_form: str


_PROFILES: dict[str, ProfileSpec] = {
    "windows": ProfileSpec(
        name="windows",
        default_max_name_length=255,
        default_max_path_length=260,
        name_unit="utf16_code_units",
        path_unit="utf16_code_units",
        path_default_is_warning=True,
        normalization_form="none",
    ),
    "linux": ProfileSpec(
        name="linux",
        default_max_name_length=255,
        default_max_path_length=4096,
        name_unit="utf8_bytes",
        path_unit="utf8_bytes",
        path_default_is_warning=False,
        normalization_form="none",
    ),
    "macos": ProfileSpec(
        name="macos",
        default_max_name_length=255,
        default_max_path_length=1024,
        name_unit="utf8_bytes",
        path_unit="utf8_bytes",
        path_default_is_warning=False,
        normalization_form="NFC",
    ),
    "portable": ProfileSpec(
        name="portable",
        default_max_name_length=255,
        default_max_path_length=260,
        name_unit="utf8_bytes+utf16_code_units",
        path_unit="utf8_bytes+utf16_code_units",
        path_default_is_warning=True,
        normalization_form="NFC",
    ),
}

_RULE_ORDER = (
    "FV001",
    "FV002",
    "FV003",
    "FV004",
    "FV005",
    "FV006",
    "FV007",
    "FV008",
    "FV009",
    "FV010",
    "FV011",
    "FV012",
)


@dataclass(frozen=True)
class _RuleIssue:
    rule_id: str
    severity: Severity
    rel_path: str
    entry_type: str
    profile: str
    message: str
    observed: str
    limit: str | None = None
    collision_group: dict[str, object] | None = None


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


def _utf8_byte_len(text: str) -> int:
    try:
        return len(text.encode("utf-8", errors="surrogateescape"))
    except UnicodeEncodeError:
        return len(text.encode("utf-8", errors="replace"))


def _utf16_unit_len(text: str) -> int:
    try:
        return len(text.encode("utf-16-le", errors="surrogatepass")) // 2
    except UnicodeEncodeError:
        return len(text.encode("utf-16-le", errors="replace")) // 2


def _measure_component(name: str, spec: ProfileSpec) -> tuple[int, str]:
    if spec.name == "windows":
        return _utf16_unit_len(name), "UTF-16 code units"
    if spec.name in {"linux", "macos"}:
        return _utf8_byte_len(name), "UTF-8 bytes"
    u8 = _utf8_byte_len(name)
    u16 = _utf16_unit_len(name)
    if u8 >= u16:
        return u8, "UTF-8 bytes"
    return u16, "UTF-16 code units"


def _measure_path(path_str: str, spec: ProfileSpec) -> tuple[int, str]:
    if spec.name == "windows":
        return _utf16_unit_len(path_str), "UTF-16 code units"
    if spec.name in {"linux", "macos"}:
        return _utf8_byte_len(path_str), "UTF-8 bytes"
    u8 = _utf8_byte_len(path_str)
    u16 = _utf16_unit_len(path_str)
    if u8 >= u16:
        return u8, "UTF-8 bytes"
    return u16, "UTF-16 code units"


def _effective_severity(raw: Severity, strict: bool) -> Severity:
    if strict and raw == "warning":
        return "error"
    return raw


def _is_win_reserved(name: str) -> bool:
    # Strip trailing spaces on Win32 stem before extension check
    stem = name.split(".", 1)[0].rstrip(" ")
    if not stem:
        return False
    return bool(_WINDOWS_RESERVED_RE.fullmatch(stem))


def _check_name_and_path_rules(
    *,
    rel_path: str,
    abs_path: Path,
    entry_type: str,
    spec: ProfileSpec,
    max_name_limit: int,
    max_path_limit: int,
    explicit_path_limit: bool,
    policy: RedactionPolicy,
    issues: list[_RuleIssue],
) -> None:
    parts = [part for part in rel_path.split("/") if part and part != "."]
    leaf = parts[-1] if parts else rel_path
    safe_rel = _safe(rel_path, policy)
    safe_leaf = _safe(leaf, policy)

    # FV008 — Control characters (check NUL, ASCII <0x20, DEL, bidi overrides)
    has_nul = "\x00" in leaf
    ctrl_codes = sorted({ord(c) for c in leaf if ord(c) < 32 and c != "\x00"})
    has_del = "\x7f" in leaf
    has_bidi = any(c in _BIDI_CONTROL_CHARS for c in leaf)
    if has_nul:
        issues.append(
            _RuleIssue(
                "FV008",
                "error",
                safe_rel,
                entry_type,
                spec.name,
                "Filename contains NUL byte (prohibited across all filesystems).",
                safe_leaf,
                "No NUL byte allowed",
            )
        )
    elif ctrl_codes:
        sev: Severity = "error" if spec.name in {"windows", "portable"} else "warning"
        hex_list = ", ".join(f"0x{c:02x}" for c in ctrl_codes[:4])
        issues.append(
            _RuleIssue(
                "FV008",
                sev,
                safe_rel,
                entry_type,
                spec.name,
                "Filename contains ASCII control character(s).",
                f"{safe_leaf} ({hex_list})",
                "Control characters < 0x20 disallowed",
            )
        )
    elif has_del or has_bidi:
        issues.append(
            _RuleIssue(
                "FV008",
                "warning",
                safe_rel,
                entry_type,
                spec.name,
                "Filename contains DEL (0x7f) or bidirectional control character.",
                safe_leaf,
                "Avoid terminal/UI spoofing control characters",
            )
        )

    # FV001 — Invalid filename characters (evaluate leaf component, not '/' separators)
    bad_win = sorted(
        {c for c in leaf if c in _WINDOWS_FORBIDDEN_CHARS and ord(c) >= 32}
    )
    if spec.name in {"windows", "portable"} and bad_win:
        sev_fv1: Severity = "error"
        issues.append(
            _RuleIssue(
                "FV001",
                sev_fv1,
                safe_rel,
                entry_type,
                spec.name,
                f"Filename contains disallowed character(s): {' '.join(bad_win)}.",
                safe_leaf,
                'Disallow <>:"/\\|?*',
            )
        )
    elif spec.name == "macos" and ":" in leaf:
        issues.append(
            _RuleIssue(
                "FV001",
                "warning",
                safe_rel,
                entry_type,
                spec.name,
                "Filename contains ':', which is restricted in macOS Finder/HFS+.",
                safe_leaf,
                "Avoid ':' in macOS filenames",
            )
        )

    # FV002 — Windows reserved device names
    if spec.name in {"windows", "portable"} and _is_win_reserved(leaf):
        issues.append(
            _RuleIssue(
                "FV002",
                "error",
                safe_rel,
                entry_type,
                spec.name,
                "Filename uses a Windows reserved device name.",
                safe_leaf,
                "Disallow CON, PRN, AUX, NUL, COM1-9, LPT1-9, CONIN$, CONOUT$",
            )
        )

    # FV003 — Trailing dots and spaces
    if spec.name in {"windows", "portable"} and leaf.endswith((".", " ")):
        issues.append(
            _RuleIssue(
                "FV003",
                "error",
                safe_rel,
                entry_type,
                spec.name,
                "Filename ends with a trailing dot or space.",
                safe_leaf,
                "Disallow trailing '.' or ' '",
            )
        )

    # FV004 — Filename component length
    obs_name, unit_name = _measure_component(leaf, spec)
    if obs_name > max_name_limit:
        issues.append(
            _RuleIssue(
                "FV004",
                "error",
                safe_rel,
                entry_type,
                spec.name,
                (
                    f"Filename length ({obs_name} {unit_name}) exceeds limit "
                    f"({max_name_limit} {unit_name})."
                ),
                f"{obs_name} {unit_name}",
                f"{max_name_limit} {unit_name}",
            )
        )

    # FV005 — Path length (relative primary check + host absolute observation)
    obs_rel, unit_path = _measure_path(rel_path, spec)
    obs_abs, unit_abs = _measure_path(str(abs_path), spec)
    if obs_rel > max_path_limit:
        is_warn = spec.path_default_is_warning and not explicit_path_limit
        sev_fv5: Severity = "warning" if is_warn else "error"
        issues.append(
            _RuleIssue(
                "FV005",
                sev_fv5,
                safe_rel,
                entry_type,
                spec.name,
                (
                    f"Relative path length ({obs_rel} {unit_path}) exceeds "
                    f"{'conventional compatibility' if is_warn else 'configured'} "
                    f"limit ({max_path_limit} {unit_path})."
                ),
                f"relative {obs_rel} {unit_path} (host absolute {obs_abs} {unit_abs})",
                f"{max_path_limit} {unit_path}",
            )
        )
    elif obs_abs > max_path_limit and (
        explicit_path_limit or spec.name in {"linux", "macos"}
    ):
        issues.append(
            _RuleIssue(
                "FV005",
                "warning",
                safe_rel,
                entry_type,
                spec.name,
                (
                    f"Relative path fits ({obs_rel} {unit_path}), but full current "
                    f"host path ({obs_abs} {unit_abs}) exceeds {max_path_limit}."
                ),
                f"absolute {obs_abs} {unit_abs}",
                f"{max_path_limit} {unit_abs}",
            )
        )


def _inspect_symlink_safety(
    entry_path: Path, root: Path, protected: tuple[Path, ...]
) -> Literal["broken", "unverifiable", "valid-internal", "unsupported-reparse"]:
    """Inspect skipped symlink or reparse entry without dereferencing targets."""
    try:
        st = entry_path.lstat()
    except OSError:
        return "unverifiable"

    if not stat.S_ISLNK(st.st_mode):
        return "unsupported-reparse"

    try:
        raw_target = os.readlink(entry_path)
    except OSError:
        return "unverifiable"

    if not raw_target or "\x00" in raw_target:
        return "unverifiable"

    target_p = Path(raw_target)
    candidate = Path(
        os.path.normpath(
            str(target_p if target_p.is_absolute() else (entry_path.parent / target_p))
        )
    )

    try:
        local(candidate)
    except Exception:
        return "unverifiable"

    if (
        is_protected_path(candidate)
        or any(candidate.is_relative_to(p) for p in protected)
        or not candidate.is_relative_to(root)
    ):
        return "unverifiable"

    # Verify lexical parent chain inside root does not traverse another link
    cur = candidate.parent
    while cur != root and cur.is_relative_to(root):
        try:
            ps = cur.lstat()
        except FileNotFoundError:
            return "broken"
        except OSError:
            return "unverifiable"
        if linked(ps) or not stat.S_ISDIR(ps.st_mode):
            return "unverifiable"
        cur = cur.parent

    try:
        ts = candidate.lstat()
    except FileNotFoundError:
        return "broken"
    except NotADirectoryError:
        return "broken"
    except OSError:
        return "unverifiable"

    # Do not chase chained links or cycles inside root; mark chained links unverifiable
    if linked(ts):
        return "unverifiable"
    try:
        identity(ts)
    except Refused:
        return "unverifiable"
    if stat.S_ISREG(ts.st_mode) or stat.S_ISDIR(ts.st_mode):
        return "valid-internal"
    return "valid-internal"


def run_validate_command(
    ctx: ExecutionContext | None,
    target: str,
    options: InventoryOptions,
    *,
    profile: str = "portable",
    strict: bool = False,
    max_name_length: int | None = None,
    max_path_length: int | None = None,
    traverse_fn: Callable[
        [str | Path, InventoryOptions, ExecutionContext | None],
        tuple[TraversalResult, tuple[Entry, ...], tuple[tuple[str, str], ...]],
    ],
) -> CommandResult:
    """Validate filesystem compatibility and portability without reading contents."""
    if ctx is None:
        raise PermissionError("filesystem execution context is required")

    try:
        prof_key = profile.casefold()
        spec = _PROFILES.get(prof_key)
        if spec is None:
            raise ValueError(
                f"Unsupported profile '{profile}'. "
                "Expected: windows, linux, macos, or portable."
            )
        if options.limit < 0:
            raise ValueError("limit cannot be negative")
        if max_name_length is not None and max_name_length <= 0:
            raise ValueError("max_name_length must be positive")
        if max_path_length is not None and max_path_length <= 0:
            raise ValueError("max_path_length must be positive")

        eff_name_limit = (
            max_name_length
            if max_name_length is not None
            else spec.default_max_name_length
        )
        eff_path_limit = (
            max_path_length
            if max_path_length is not None
            else spec.default_max_path_length
        )

        # Validation must inspect hidden, gitignored, and default-excluded entries
        val_opts = replace(
            options,
            include_hidden=True,
            default_excludes=False,
            use_gitignore=False,
            include=(),
            exclude=(),
            extensions=(),
            names=(),
        )
        traversal, entries, _ = traverse_fn(target, val_opts, ctx)
    except ValueError as exc:
        return _fail(ctx, ExitCode.USAGE_ERROR, "invalid-option", str(exc))
    except TraversalFailure as exc:
        return _fail(ctx, exc.code, exc.kind, exc.message, exc.note)

    if traversal.is_file_target:
        return _fail(
            ctx,
            ExitCode.USAGE_ERROR,
            "directory-required",
            "This command requires a directory path.",
        )

    policy = ctx.diagnostics
    issues: list[_RuleIssue] = []
    indeterminate_all: list[dict[str, str]] = []
    skipped_scope: list[tuple[str, str]] = []
    policy_excluded_count = 0

    # Sibling maps by parent_rel for bounded FV006 & FV007 collision detection
    case_buckets: dict[tuple[str, str], list[tuple[str, str]]] = {}
    nfd_buckets: dict[tuple[str, str], list[tuple[str, str]]] = {}
    collision_truncated = False

    def _record_for_collisions(parent_rel: str, name: str, rel_path: str) -> None:
        nonlocal collision_truncated
        ckey = (parent_rel, name.casefold())
        c_list = case_buckets.get(ckey)
        if c_list is None:
            if len(case_buckets) >= MAX_VALIDATED_GROUPS:
                collision_truncated = True
            else:
                case_buckets[ckey] = [(name, rel_path)]
        else:
            c_list.append((name, rel_path))

        nkey = (parent_rel, unicodedata.normalize("NFC", name))
        n_list = nfd_buckets.get(nkey)
        if n_list is None:
            if len(nfd_buckets) >= MAX_VALIDATED_GROUPS:
                collision_truncated = True
            else:
                nfd_buckets[nkey] = [(name, rel_path)]
        else:
            n_list.append((name, rel_path))

    # 1. Inspect traversed entries
    for e in entries:
        rel = e.path
        parent_rel, _, name = rel.rpartition("/")
        parent_key = parent_rel if parent_rel else "."
        _check_name_and_path_rules(
            rel_path=rel,
            abs_path=e.absolute,
            entry_type=e.kind,
            spec=spec,
            max_name_limit=eff_name_limit,
            max_path_limit=eff_path_limit,
            explicit_path_limit=max_path_length is not None,
            policy=policy,
            issues=issues,
        )
        _record_for_collisions(parent_key, name, rel)

    # 2. Safely classify skipped entries without losing naming/link/unreadable evidence
    entry_paths_seen = {e.path for e in entries}
    validated_skipped_count = 0
    for skip in traversal.skipped:
        rel = skip.rel_path
        safe_rel = _safe(rel, policy)
        skipped_scope.append((safe_rel, skip.reason))
        parent_rel, _, name = rel.rpartition("/")
        parent_key = parent_rel if parent_rel else "."
        name_cf = name.casefold()

        if skip.reason == "mandatory-excluded" or (
            name_cf in MANDATORY_EXCLUDED_NAMES or name_cf in MANDATORY_EXCLUDED_DIRS
        ):
            policy_excluded_count += 1
            continue

        if (
            skip.reason
            in {
                "unsafe-name",
                "symlink-or-reparse",
                "unsupported-file-type",
                "mount-boundary",
                "hardlink-refused",
                "unknown-identity",
            }
            and rel not in entry_paths_seen
        ):
            _record_for_collisions(parent_key, name, rel)

        if skip.reason == "unsafe-name":
            before = len(issues)
            _check_name_and_path_rules(
                rel_path=rel,
                abs_path=traversal.root / rel,
                entry_type="unknown",
                spec=spec,
                max_name_limit=eff_name_limit,
                max_path_limit=eff_path_limit,
                explicit_path_limit=max_path_length is not None,
                policy=policy,
                issues=issues,
            )
            indeterminate_all.append(
                {"path": safe_rel, "reason": "skipped-unsafe-name-subtree"}
            )
            if len(issues) == before and spec.name in {"windows", "portable"}:
                issues.append(
                    _RuleIssue(
                        "FV011",
                        "warning",
                        safe_rel,
                        "unknown",
                        spec.name,
                        "Path rejected by host path-spelling safety guard.",
                        _safe(name, policy),
                        "Use unambiguous relative path spelling",
                    )
                )
        elif skip.reason == "symlink-or-reparse":
            link_status = _inspect_symlink_safety(
                traversal.root / rel, traversal.root, ctx.protected
            )
            _check_name_and_path_rules(
                rel_path=rel,
                abs_path=traversal.root / rel,
                entry_type=(
                    "reparse-point"
                    if link_status == "unsupported-reparse"
                    else "symlink"
                ),
                spec=spec,
                max_name_limit=eff_name_limit,
                max_path_limit=eff_path_limit,
                explicit_path_limit=max_path_length is not None,
                policy=policy,
                issues=issues,
            )
            if link_status == "broken":
                validated_skipped_count += 1
                issues.append(
                    _RuleIssue(
                        "FV009",
                        "error",
                        safe_rel,
                        "symlink",
                        spec.name,
                        "Symbolic link points to a missing target (broken link).",
                        safe_rel,
                        "Repair or remove dangling symlink",
                    )
                )
            elif link_status == "unverifiable":
                indeterminate_all.append(
                    {"path": safe_rel, "reason": "unverifiable-symlink"}
                )
                issues.append(
                    _RuleIssue(
                        "FV009",
                        "warning",
                        safe_rel,
                        "symlink",
                        spec.name,
                        (
                            "Symbolic link target points outside authorized scope, "
                            "chains to another link, or cannot be verified safely."
                        ),
                        safe_rel,
                        (
                            "Link targets outside scope or chained/unreadable targets "
                            "are unverifiable"
                        ),
                    )
                )
            elif link_status == "unsupported-reparse":
                indeterminate_all.append(
                    {"path": safe_rel, "reason": "unsupported-reparse-point"}
                )
                issues.append(
                    _RuleIssue(
                        "FV010",
                        "warning",
                        safe_rel,
                        "reparse-point",
                        spec.name,
                        (
                            "Unsupported reparse point or junction cannot be "
                            "safely traversed."
                        ),
                        safe_rel,
                    )
                )
            else:
                validated_skipped_count += 1
                issues.append(
                    _RuleIssue(
                        "FV009",
                        "info",
                        safe_rel,
                        "symlink",
                        spec.name,
                        "Valid internal symbolic link was skipped from traversal.",
                        safe_rel,
                    )
                )
        elif skip.reason == "unsupported-file-type":
            validated_skipped_count += 1
            _check_name_and_path_rules(
                rel_path=rel,
                abs_path=traversal.root / rel,
                entry_type="special",
                spec=spec,
                max_name_limit=eff_name_limit,
                max_path_limit=eff_path_limit,
                explicit_path_limit=max_path_length is not None,
                policy=policy,
                issues=issues,
            )
            issues.append(
                _RuleIssue(
                    "FV010",
                    "warning",
                    safe_rel,
                    "special",
                    spec.name,
                    (
                        "Special or unsupported filesystem entry type "
                        "(FIFO, socket, or device)."
                    ),
                    safe_rel,
                    "Regular files and directories only",
                )
            )
        elif skip.reason == "hardlink-refused":
            validated_skipped_count += 1
            _check_name_and_path_rules(
                rel_path=rel,
                abs_path=traversal.root / rel,
                entry_type="file",
                spec=spec,
                max_name_limit=eff_name_limit,
                max_path_limit=eff_path_limit,
                explicit_path_limit=max_path_length is not None,
                policy=policy,
                issues=issues,
            )
            issues.append(
                _RuleIssue(
                    "FV010",
                    "warning",
                    safe_rel,
                    "file",
                    spec.name,
                    (
                        "File has multiple hard links (st_nlink > 1) and is "
                        "excluded by link safety policy."
                    ),
                    safe_rel,
                )
            )
        elif skip.reason in {"mount-boundary", "unknown-identity"}:
            _check_name_and_path_rules(
                rel_path=rel,
                abs_path=traversal.root / rel,
                entry_type="unknown",
                spec=spec,
                max_name_limit=eff_name_limit,
                max_path_limit=eff_path_limit,
                explicit_path_limit=max_path_length is not None,
                policy=policy,
                issues=issues,
            )
            indeterminate_all.append({"path": safe_rel, "reason": skip.reason})
            issues.append(
                _RuleIssue(
                    "FV011",
                    "warning",
                    safe_rel,
                    "unknown",
                    spec.name,
                    f"Ambiguous filesystem boundary or identity ({skip.reason}).",
                    safe_rel,
                )
            )
        elif skip.category == "error":
            indeterminate_all.append({"path": safe_rel, "reason": skip.reason})
            issues.append(
                _RuleIssue(
                    "FV012",
                    "error",
                    safe_rel,
                    "unknown",
                    spec.name,
                    (
                        "Entry metadata or directory listing could not be accessed "
                        f"({skip.reason})."
                    ),
                    safe_rel,
                    "Ensure readable permissions and valid entry access",
                )
            )

    # 3. Evaluate sibling collisions FV006 & FV007
    collision_group_count = 0
    if spec.name in {"windows", "macos", "portable"}:
        fv6_sev: Severity = "error" if spec.name == "windows" else "warning"
        for (parent_key, cfold), members in sorted(case_buckets.items()):
            distinct_names = sorted({n for n, _ in members})
            if len(distinct_names) < 2:
                continue
            collision_group_count += 1
            rep_rel = sorted(r for _, r in members)[0]
            group_meta: dict[str, object] = {
                "type": "case-insensitive",
                "parent": _safe(parent_key, policy),
                "normalized_key": _safe(cfold, policy),
                "members": [_safe(n, policy) for n in distinct_names],
            }
            issues.append(
                _RuleIssue(
                    "FV006",
                    fv6_sev,
                    _safe(rep_rel, policy),
                    "sibling-group",
                    spec.name,
                    "Sibling entries collide under case-insensitive comparison.",
                    ", ".join(_safe(n, policy) for n in distinct_names),
                    "Unique case-folded names per parent directory",
                    collision_group=group_meta,
                )
            )

    if spec.name in {"macos", "portable"}:
        for (parent_key, norm_key), members in sorted(nfd_buckets.items()):
            distinct_names = sorted({n for n, _ in members})
            if len(distinct_names) < 2:
                continue
            collision_group_count += 1
            rep_rel = sorted(r for _, r in members)[0]
            group_meta_u: dict[str, object] = {
                "type": "unicode-normalization",
                "form": spec.normalization_form,
                "parent": _safe(parent_key, policy),
                "normalized_key": _safe(norm_key, policy),
                "members": [_safe(n, policy) for n in distinct_names],
            }
            issues.append(
                _RuleIssue(
                    "FV007",
                    "warning",
                    _safe(rep_rel, policy),
                    "sibling-group",
                    spec.name,
                    (
                        f"Sibling entries become equivalent under Unicode "
                        f"{spec.normalization_form} normalization."
                    ),
                    ", ".join(_safe(n, policy) for n in distinct_names),
                    f"Unique {spec.normalization_form}-normalized sibling names",
                    collision_group=group_meta_u,
                )
            )

    # 4. Sort deterministically and summarize
    issues.sort(key=lambda x: (x.rel_path, x.rule_id, x.observed))

    error_count = 0
    warning_count = 0
    info_count = 0
    per_rule: dict[str, int] = {r: 0 for r in _RULE_ORDER}
    mapped_issues: list[tuple[_RuleIssue, Severity]] = []
    for item in issues:
        eff_sev = _effective_severity(item.severity, strict)
        mapped_issues.append((item, eff_sev))
        if eff_sev == "error":
            error_count += 1
        elif eff_sev == "warning":
            warning_count += 1
        else:
            info_count += 1
        per_rule[item.rule_id] = per_rule.get(item.rule_id, 0) + 1

    total_findings = len(mapped_issues)
    limit = options.limit
    effective_limit = min(limit, ctx.budget.limits.findings)
    shown = mapped_issues[:effective_limit]
    omitted_findings = total_findings - len(shown)
    truncated = omitted_findings > 0

    overall_complete = (
        traversal.complete and not collision_truncated and len(indeterminate_all) == 0
    )
    validated_total = len(entries) + validated_skipped_count
    warnings = list(traversal.warnings)
    limitations = list(traversal.limitations)
    if spec.name == "linux":
        limitations.append(
            "Linux maximum filename/path byte limits vary by filesystem; "
            "default uses common 255/4096-byte bounds."
        )
    elif spec.name == "windows":
        limitations.append(
            "Windows 260-unit path limit reflects conventional MAX_PATH compatibility; "
            "long-path opt-in allows longer paths on Windows."
        )
    elif spec.name == "macos":
        limitations.append(
            "macOS filesystem behavior depends on case-sensitive vs "
            "case-insensitive volume formatting and NFC/NFD normalization."
        )
    else:
        limitations.append(
            "Portable profile checks cross-platform length units "
            "(UTF-8 bytes / UTF-16 code units) and conventional 260-unit path risk."
        )
    if policy_excluded_count:
        limitations.append(
            f"Skipped {policy_excluded_count} mandatory safety-excluded path(s) "
            "(.git, .venv, __pycache__, .ustaad)."
        )
    if collision_truncated:
        msg_col = (
            f"Collision tracking reached bounded group cap ({MAX_VALIDATED_GROUPS}); "
            "validation could not verify all sibling collision groups."
        )
        warnings.append(msg_col)
        limitations.append(msg_col)
    if truncated:
        warnings.append(
            f"Displayed {len(shown)} of {total_findings} validation findings."
        )
    if indeterminate_all:
        limitations.append(
            f"Validation incomplete: {len(indeterminate_all)} entry/entries "
            "could not be fully verified (indeterminate)."
        )
    if not traversal.complete and traversal.incomplete_reason:
        limitations.append(traversal.incomplete_reason)

    finding_objs: list[Finding] = []
    finding_dicts: list[dict[str, object]] = []
    finding_lines: list[str] = []
    for item, eff_sev in shown:
        f_code = ExitCode.VALIDATION_FAILURE if eff_sev == "error" else None
        finding_objs.append(
            Finding(
                kind=item.rule_id,
                severity=eff_sev,
                item=item.rel_path,
                code=f_code,
            )
        )
        f_dict: dict[str, object] = {
            "rule_id": item.rule_id,
            "severity": eff_sev,
            "path": item.rel_path,
            "entry_type": item.entry_type,
            "profile": item.profile,
            "message": item.message,
            "observed": item.observed,
            "limit": item.limit,
        }
        if item.collision_group is not None:
            f_dict["collision_group"] = item.collision_group
        finding_dicts.append(f_dict)
        finding_lines.append(
            f"[{eff_sev.upper()}] {item.rule_id}  {item.rel_path}: {item.message}"
        )

    errors: list[Cause] = []
    if not traversal.complete:
        errors.append(
            Cause(
                1,
                0,
                traversal.incomplete_code or ExitCode.INPUT_ERROR,
                traversal.incomplete_kind or "incomplete-scan",
            )
        )
    elif collision_truncated:
        errors.append(Cause(1, 0, ExitCode.SAFETY_REFUSAL, "limit-exceeded"))
    elif error_count > 0 and not any(eff_sev == "error" for _, eff_sev in shown):
        # Preserve ExitCode.VALIDATION_FAILURE when error findings fall outside --limit
        errors.append(Cause(1, 0, ExitCode.VALIDATION_FAILURE, "validation-failed"))

    outcome_effects = (
        ("inspected",) if overall_complete and error_count == 0 else ("partial",)
    )
    outcomes = (Outcome(0, "inventory", "read", outcome_effects),)
    safe_root = _safe(str(traversal.root), policy)

    data: tuple[tuple[str, object], ...] = (
        ("target", safe_root),
        ("profile", spec.name),
        ("recursive", options.recursive),
        ("depth", options.depth),
        ("strict", strict),
        ("max_name_length", eff_name_limit),
        ("max_path_length", eff_path_limit),
        ("name_length_unit", spec.name_unit),
        ("path_length_unit", spec.path_unit),
        ("normalization_form", spec.normalization_form),
        ("discovered_entries", len(entries) + len(traversal.skipped)),
        ("validated_entries", validated_total),
        ("error_count", error_count),
        ("warning_count", warning_count),
        ("info_count", info_count),
        ("per_rule_counts", per_rule),
        ("collision_group_count", collision_group_count),
        ("total_findings", total_findings),
        ("returned_findings", len(shown)),
        ("omitted_findings", omitted_findings),
        ("skipped_count", len(skipped_scope)),
        ("skipped", [{"item": i, "reason": r} for i, r in skipped_scope[:25]]),
        ("indeterminate_count", len(indeterminate_all)),
        ("indeterminate", indeterminate_all[:MAX_RETAINED_DIAGNOSTICS]),
        ("depth_truncated", traversal.depth_truncated),
        ("truncated", truncated),
        ("metadata_only", True),
        ("complete", overall_complete),
        ("findings", finding_dicts),
    )

    msg = "Filesystem compatibility validation complete."
    if not overall_complete:
        msg = "Filesystem compatibility validation incomplete."
    elif error_count > 0:
        msg = f"Filesystem compatibility validation failed ({error_count} error(s))."

    return CommandResult(
        ctx.command_id,
        results=outcomes,
        errors=tuple(errors),
        findings=tuple(finding_objs),
        warnings=tuple(_safe(w, policy) for w in warnings),
        skipped=tuple(skipped_scope[:25]),
        limitations=tuple(_safe(lim, policy) for lim in limitations),
        message=msg,
        summary_items=(
            ("Target", safe_root),
            ("Profile", spec.name),
            ("Strict", str(strict)),
            ("Validated", str(validated_total)),
            ("Errors", str(error_count)),
            ("Warnings", str(warning_count)),
            ("Info", str(info_count)),
            ("Collisions", str(collision_group_count)),
            ("Total findings", str(total_findings)),
            ("Returned", str(len(shown))),
            ("Omitted", str(omitted_findings)),
            ("Complete", str(overall_complete)),
        ),
        sections=(("FINDINGS", tuple(finding_lines)),) if finding_lines else (),
        data=data,
    )
