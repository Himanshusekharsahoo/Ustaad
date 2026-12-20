"""Reusable, bounded, read-only filesystem traversal with .gitignore support."""

from __future__ import annotations

import os
import stat
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal

from ustaad.core import Effect
from ustaad.core.contracts import ExecutionContext
from ustaad.core.limits import Refused
from ustaad.core.paths import (
    directory,
    identity,
    is_protected_path,
    linked,
    local,
    matches_target,
    within_scope,
)
from ustaad.core.policy import Plan, check_effect
from ustaad.exit_codes import ExitCode

_IS_WINDOWS = os.name == "nt"

MANDATORY_EXCLUDED_DIRS: frozenset[str] = frozenset(
    {".git", ".venv", "__pycache__", ".ustaad"}
)
MANDATORY_EXCLUDED_NAMES: frozenset[str] = frozenset({".ustaad.toml"})

DEFAULT_EXCLUDED_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".tox",
        ".nox",
        ".next",
        ".nuxt",
        "dist",
        "build",
        "coverage",
        "target",
        ".artifacts",
        ".ustaad",
    }
)

MAX_GITIGNORE_FILE_BYTES = 65_536
MAX_GITIGNORE_RULES = 2_000
MAX_IGNORE_PATTERN_LEN = 256
STREAM_CHUNK_BYTES = 65_536
MAX_DIR_ENTRIES = 10_000


class TraversalFailure(Exception):
    """Structured traversal failure with mapped Ustaad exit code."""

    def __init__(
        self,
        code: ExitCode,
        kind: str,
        message: str,
        note: str | None = None,
    ) -> None:
        super().__init__(kind)
        self.code = code
        self.kind = kind
        self.message = message
        self.note = note


@dataclass(frozen=True)
class TraversalOptions:
    """Configuration controlling read-only traversal and filtering."""

    include: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()
    use_default_excludes: bool = True
    use_gitignore: bool = True
    include_hidden: bool = False
    max_depth: int | None = None
    dirs_only: bool = False


@dataclass(frozen=True)
class SkippedEntry:
    """Recorded skipped path during traversal or safety checks."""

    rel_path: str
    reason: str
    category: Literal["policy", "ignore", "link", "unsupported", "error"]


@dataclass(frozen=True)
class TraversalEntry:
    """Validated file or directory discovered during safe traversal."""

    path: Path
    rel_path: str
    name: str
    is_dir: bool
    depth: int
    size: int
    object_id: tuple[int, int]
    mtime_ns: int
    nlink: int
    parent_ids: tuple[tuple[int, int], ...]
    has_unvisited_children: bool = False
    created_ns: int | None = None
    is_empty: bool | None = None
    atime_ns: int | None = None
    mode: int = 0
    allocated_bytes: int | None = None
    file_attributes: int | None = None


def _birthtime_ns(s: os.stat_result) -> int | None:
    bns = getattr(s, "st_birthtime_ns", None)
    if isinstance(bns, int) and not isinstance(bns, bool) and bns > 0:
        return bns
    bt = getattr(s, "st_birthtime", None)
    if isinstance(bt, (int, float)) and not isinstance(bt, bool) and bt > 0:
        return int(bt * 1_000_000_000)
    if _IS_WINDOWS:
        # Windows Python 3.11 exposes file creation time via st_ctime_ns/st_ctime.
        cns = getattr(s, "st_ctime_ns", None)
        if isinstance(cns, int) and not isinstance(cns, bool) and cns > 0:
            return cns
        ct = getattr(s, "st_ctime", None)
        if isinstance(ct, (int, float)) and not isinstance(ct, bool) and ct > 0:
            return int(ct * 1_000_000_000)
    return None


def _atime_ns(s: os.stat_result) -> int | None:
    val = getattr(s, "st_atime_ns", None)
    return val if isinstance(val, int) and val > 0 else None


def _allocated_bytes(s: os.stat_result) -> int | None:
    blocks = getattr(s, "st_blocks", None)
    if isinstance(blocks, int) and blocks >= 0:
        return blocks * 512
    return None


def _file_attributes(s: os.stat_result) -> int | None:
    attrs = getattr(s, "st_file_attributes", None)
    return attrs if isinstance(attrs, int) else None


@dataclass
class TraversalResult:
    """Outcome of a bounded read-only directory or single-file traversal."""

    root: Path
    is_file_target: bool
    entries: tuple[TraversalEntry, ...]
    skipped: tuple[SkippedEntry, ...]
    warnings: tuple[str, ...] = ()
    limitations: tuple[str, ...] = ()
    excluded_counts: dict[str, int] = field(default_factory=dict[str, int])
    error_counts: dict[str, int] = field(default_factory=dict[str, int])
    directories_visited: int = 0
    files_seen: int = 0
    hardlink_count: int = 0
    unsupported_ignore_rules: int = 0
    depth_truncated: bool = False
    complete: bool = True
    incomplete_reason: str | None = None
    incomplete_code: ExitCode | None = None
    incomplete_kind: str | None = None


@dataclass(frozen=True)
class _GitignoreRule:
    negated: bool
    dir_only: bool
    anchored: bool
    base_rel: str
    parts: tuple[str, ...]


def _split_pattern_parts(pattern: str) -> tuple[str, ...]:
    if not pattern:
        return ()
    return tuple(p for p in pattern.split("/") if p != "")


def _match_segment(pattern: str, text: str) -> bool:
    """Bounded glob matcher for a single path segment (*, ?, [chars])."""
    p_len = len(pattern)
    t_len = len(text)
    tokens: list[tuple[str, str]] = []
    i = 0
    while i < p_len:
        ch = pattern[i]
        if ch == "\\":
            if i + 1 < p_len:
                tokens.append(("lit", pattern[i + 1]))
                i += 2
            else:
                tokens.append(("lit", ch))
                i += 1
        elif ch == "*":
            if not tokens or tokens[-1][0] != "star":
                tokens.append(("star", "*"))
            i += 1
        elif ch == "?":
            tokens.append(("q", "?"))
            i += 1
        elif ch == "[":
            end = pattern.find("]", i + 1)
            if end == -1:
                return False
            cls_body = pattern[i + 1 : end]
            tokens.append(("cls", cls_body))
            i = end + 1
        else:
            tokens.append(("lit", ch))
            i += 1

    # Iterative DP across (token_idx, text_idx) — strictly O(|pattern| * |text|).
    dp = [False] * (t_len + 1)
    dp[0] = True
    for kind, val in tokens:
        nxt = [False] * (t_len + 1)
        if kind == "star":
            seen_true = False
            for j in range(t_len + 1):
                if dp[j]:
                    seen_true = True
                if seen_true:
                    nxt[j] = True
        else:
            for j in range(t_len):
                if not dp[j]:
                    continue
                c = text[j]
                if (
                    kind == "q"
                    or (kind == "lit" and c == val)
                    or (kind == "cls" and _in_char_class(c, val))
                ):
                    nxt[j + 1] = True
        dp = nxt
    return dp[t_len]


def _in_char_class(ch: str, body: str) -> bool:
    if not body:
        return False
    neg = body[0] in {"!", "^"}
    spec = body[1:] if neg else body
    matched = False
    i = 0
    n = len(spec)
    while i < n:
        if i + 2 < n and spec[i + 1] == "-":
            lo, hi = spec[i], spec[i + 2]
            if ord(lo) <= ord(ch) <= ord(hi):
                matched = True
            i += 3
        else:
            if ch == spec[i]:
                matched = True
            i += 1
    return not matched if neg else matched


def _match_segments(pat_parts: tuple[str, ...], path_parts: tuple[str, ...]) -> bool:
    """Iteratively match path segment tuples including '**'."""
    t_len = len(path_parts)
    dp = [False] * (t_len + 1)
    dp[0] = True
    for pat in pat_parts:
        nxt = [False] * (t_len + 1)
        if pat == "**":
            seen = False
            for j in range(t_len + 1):
                if dp[j]:
                    seen = True
                if seen:
                    nxt[j] = True
        else:
            for j in range(t_len):
                if dp[j] and _match_segment(pat, path_parts[j]):
                    nxt[j + 1] = True
        dp = nxt
    return dp[t_len]


def match_glob_pattern(pattern: str, rel_path: str, name: str) -> bool:
    """Match a user --include/--exclude glob against rel_path or basename."""
    norm = pattern.strip().replace("\\", "/")
    if not norm:
        return False
    anchored = "/" in norm
    if anchored:
        clean = norm.lstrip("/")
        return _match_segments(
            _split_pattern_parts(clean), _split_pattern_parts(rel_path)
        )
    return _match_segment(norm, name)


def _has_unsupported_ignore_syntax(raw_pattern: str) -> bool:
    if len(raw_pattern) > MAX_IGNORE_PATTERN_LEN:
        return True
    if "***" in raw_pattern:
        return True
    if "{" in raw_pattern and "}" in raw_pattern:
        return True
    i = 0
    n = len(raw_pattern)
    while i < n:
        ch = raw_pattern[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "[":
            end = raw_pattern.find("]", i + 1)
            if end == -1:
                return True
            i = end + 1
            continue
        i += 1
    return False


def _parse_gitignore_lines(
    content: str,
    base_rel: str,
) -> tuple[list[_GitignoreRule], int]:
    rules: list[_GitignoreRule] = []
    unsupported = 0
    for raw_line in content.splitlines():
        line = raw_line
        if not line.strip():
            continue
        if line.startswith("#"):
            continue
        # Trim unescaped trailing spaces
        while line.endswith(" ") and not line.endswith("\\ "):
            line = line[:-1]
        if not line:
            continue
        negated = False
        if line.startswith("!"):
            negated = True
            line = line[1:]
        elif line.startswith(r"\#") or line.startswith(r"\!"):
            line = line[1:]
        line = line.replace("\\ ", " ")
        if not line:
            continue
        if _has_unsupported_ignore_syntax(line):
            unsupported += 1
            continue
        dir_only = line.endswith("/")
        if dir_only:
            line = line.rstrip("/")
        if not line:
            continue
        anchored = line.startswith("/") or ("/" in line)
        clean = line.lstrip("/")
        parts = _split_pattern_parts(clean)
        if not parts:
            continue
        rules.append(
            _GitignoreRule(
                negated=negated,
                dir_only=dir_only,
                anchored=anchored,
                base_rel=base_rel,
                parts=parts,
            )
        )
    return rules, unsupported


def _match_gitignore_rule(
    rule: _GitignoreRule, rel_path: str, name: str, is_dir: bool
) -> bool:
    if rule.dir_only and not is_dir:
        return False
    if rule.base_rel:
        prefix = rule.base_rel + "/"
        if not rel_path.startswith(prefix):
            return False
        scoped_rel = rel_path[len(prefix) :]
    else:
        scoped_rel = rel_path
    if not rule.anchored:
        return _match_segment(rule.parts[0], name)
    return _match_segments(rule.parts, _split_pattern_parts(scoped_rel))


def _is_ignored_by_gitignore(
    rules: Sequence[_GitignoreRule],
    rel_path: str,
    name: str,
    is_dir: bool,
) -> bool:
    ignored = False
    for rule in rules:
        if _match_gitignore_rule(rule, rel_path, name, is_dir):
            ignored = not rule.negated
    return ignored


def _resolve_target(raw_target: str, ctx: ExecutionContext) -> Path:
    if not raw_target or not raw_target.strip():
        raise TraversalFailure(
            ExitCode.USAGE_ERROR,
            "missing-path",
            "Target path cannot be empty.",
        )
    if "\x00" in raw_target:
        raise TraversalFailure(
            ExitCode.SAFETY_REFUSAL,
            "unsafe-path",
            "Path contains unsafe control characters.",
        )
    candidate = Path(raw_target)
    if not candidate.is_absolute() and candidate.anchor:
        raise TraversalFailure(
            ExitCode.SAFETY_REFUSAL,
            "unsafe-path",
            "Ambiguous drive-relative or rooted path is not allowed.",
        )
    resolved = candidate if candidate.is_absolute() else ctx.cwd / candidate
    try:
        local(resolved)
    except Refused:
        raise TraversalFailure(
            ExitCode.SAFETY_REFUSAL,
            "unsafe-path",
            "Path spelling is unsafe or uses a reserved system name.",
        ) from None
    return resolved


def _map_core_refused(exc: Refused) -> tuple[ExitCode, str, str]:
    reason = str(exc)
    if reason in {
        "files",
        "depth",
        "input_bytes",
        "output_bytes",
        "findings",
        "deadline",
        "gitignore-rules",
    }:
        return (
            ExitCode.SAFETY_REFUSAL,
            "limit-exceeded",
            f"Resource limit exceeded during traversal ({reason}).",
        )
    return (
        ExitCode.SAFETY_REFUSAL,
        "unsafe-path",
        "Path targets a protected location or uses an unsupported link/boundary.",
    )


def _load_gitignore_safely(
    folder: Path,
    base_rel: str,
    folder_id: tuple[int, int],
    folder_dev: int,
) -> tuple[list[_GitignoreRule], int, bool]:
    """Read a directory-local .gitignore file safely without following links."""
    gi_path = folder / ".gitignore"
    try:
        s = gi_path.lstat()
    except FileNotFoundError:
        return [], 0, False
    except OSError:
        return [], 0, True
    if linked(s) or not stat.S_ISREG(s.st_mode) or s.st_dev != folder_dev:
        return [], 0, True
    if s.st_size > MAX_GITIGNORE_FILE_BYTES:
        raise Refused("gitignore-rules")
    try:
        with gi_path.open("rb") as stream:
            if identity(os.fstat(stream.fileno())) != identity(s):
                return [], 0, True
            raw = stream.read(MAX_GITIGNORE_FILE_BYTES + 1)
    except OSError:
        return [], 0, True
    if len(raw) > MAX_GITIGNORE_FILE_BYTES or b"\x00" in raw:
        return [], 0, True
    try:
        text = raw.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        return [], 0, True
    _ = folder_id
    rules, unsupported = _parse_gitignore_lines(text, base_rel)
    return rules, unsupported, False


def _config_excluded_paths(ctx: ExecutionContext) -> frozenset[str]:
    cfg_val = dict(ctx.config).get("traversal.exclude", ())
    if not isinstance(cfg_val, tuple):
        return frozenset()
    return frozenset(os.path.normcase(str(p)) for p in cfg_val)


def traverse_read_only(
    raw_target: str,
    ctx: ExecutionContext,
    options: TraversalOptions | None = None,
    *,
    require_directory: bool = False,
) -> TraversalResult:
    """Safely traverse a trusted file or directory root within budget."""
    opts = options or TraversalOptions()
    try:
        ctx.budget.checkpoint()
    except Refused as exc:
        code, kind, msg = _map_core_refused(exc)
        raise TraversalFailure(code, kind, msg) from None
    target = _resolve_target(raw_target, ctx)

    if (
        target == target.parent
        or target == Path.home()
        or is_protected_path(target)
        or any(target.is_relative_to(p) for p in ctx.protected)
    ):
        raise TraversalFailure(
            ExitCode.SAFETY_REFUSAL,
            "protected-path",
            "Refusing to traverse a protected, home, or volume root directory.",
        )

    if Effect.READ not in ctx.grants.effects or not any(
        matches_target(target, p) for p in ctx.grants.targets
    ):
        raise TraversalFailure(
            ExitCode.SAFETY_REFUSAL,
            "unauthorized",
            "Read access is not authorized for the selected target.",
        )

    try:
        target_stat = target.lstat()
    except FileNotFoundError:
        raise TraversalFailure(
            ExitCode.INPUT_ERROR,
            "missing-input",
            "Target path does not exist.",
        ) from None
    except PermissionError:
        raise TraversalFailure(
            ExitCode.INPUT_ERROR,
            "permission-denied",
            "Permission denied accessing target path.",
        ) from None
    except OSError:
        raise TraversalFailure(
            ExitCode.INPUT_ERROR,
            "io-error",
            "Unable to inspect target path.",
        ) from None

    if linked(target_stat):
        raise TraversalFailure(
            ExitCode.SAFETY_REFUSAL,
            "unsafe-path",
            "Target path cannot be a symbolic link, junction, or reparse point.",
        )

    if stat.S_ISREG(target_stat.st_mode):
        if require_directory:
            raise TraversalFailure(
                ExitCode.USAGE_ERROR,
                "directory-required",
                "This command requires a directory path.",
            )
        try:
            parent_ids = directory(target.parent)
            obj_id = identity(target_stat)
        except Refused as exc:
            code, kind, msg = _map_core_refused(exc)
            raise TraversalFailure(code, kind, msg) from None
        except PermissionError:
            raise TraversalFailure(
                ExitCode.INPUT_ERROR,
                "permission-denied",
                "Permission denied inspecting target parent directory.",
            ) from None
        except OSError:
            raise TraversalFailure(
                ExitCode.INPUT_ERROR,
                "io-error",
                "Unable to inspect target parent directory.",
            ) from None
        if target_stat.st_dev != parent_ids[-1][0]:
            raise TraversalFailure(
                ExitCode.SAFETY_REFUSAL,
                "boundary",
                "Target crosses filesystem boundary.",
            )
        if target_stat.st_nlink != 1:
            raise TraversalFailure(
                ExitCode.SAFETY_REFUSAL,
                "unsafe-path",
                "Target file has multiple hard links or an unsupported link count.",
            )
        auth_root = target.parent if not target.is_relative_to(ctx.root) else ctx.root
        try:
            check_effect(
                ExecutionContext(
                    ctx.command_id,
                    auth_root,
                    ctx.cwd,
                    ctx.mode,
                    ctx.grants,
                    ctx.budget,
                ),
                Plan(Effect.READ, target, recursive=False),
            )
        except Refused as exc:
            code, kind, msg = _map_core_refused(exc)
            raise TraversalFailure(code, kind, msg) from None
        ctx.budget.charge("files", 1)
        entry = TraversalEntry(
            path=target,
            rel_path=target.name,
            name=target.name,
            is_dir=False,
            depth=0,
            size=target_stat.st_size,
            object_id=obj_id,
            mtime_ns=target_stat.st_mtime_ns,
            nlink=target_stat.st_nlink,
            parent_ids=parent_ids,
            created_ns=_birthtime_ns(target_stat),
            is_empty=None,
            atime_ns=_atime_ns(target_stat),
            mode=getattr(target_stat, "st_mode", 0),
            allocated_bytes=_allocated_bytes(target_stat),
            file_attributes=_file_attributes(target_stat),
        )
        return TraversalResult(
            root=target,
            is_file_target=True,
            entries=(entry,),
            skipped=(),
            files_seen=1,
            complete=True,
        )

    if not stat.S_ISDIR(target_stat.st_mode):
        raise TraversalFailure(
            ExitCode.SAFETY_REFUSAL,
            "unsupported-file",
            "Target path must be a regular file or directory.",
        )

    if not ctx.grants.recursive:
        raise TraversalFailure(
            ExitCode.SAFETY_REFUSAL,
            "unauthorized",
            "Recursive read access is not authorized for directory traversal.",
        )

    try:
        root_ids = directory(target)
        auth_root = target if not target.is_relative_to(ctx.root) else ctx.root
        check_effect(
            ExecutionContext(
                ctx.command_id,
                auth_root,
                ctx.cwd,
                ctx.mode,
                ctx.grants,
                ctx.budget,
            ),
            Plan(Effect.READ, target, recursive=True),
        )
    except Refused as exc:
        code, kind, msg = _map_core_refused(exc)
        raise TraversalFailure(code, kind, msg) from None
    except PermissionError:
        raise TraversalFailure(
            ExitCode.INPUT_ERROR,
            "permission-denied",
            "Permission denied accessing target directory.",
        ) from None
    except OSError:
        raise TraversalFailure(
            ExitCode.INPUT_ERROR,
            "io-error",
            "Unable to verify target directory.",
        ) from None

    cfg_excludes = _config_excluded_paths(ctx)
    protected_paths = ctx.protected
    entries: list[TraversalEntry] = []
    skipped: list[SkippedEntry] = []
    excluded_counts: dict[str, int] = {}
    error_counts: dict[str, int] = {}
    warnings_list: list[str] = []
    limitations_list: list[str] = []
    dirs_visited = 0
    files_seen = 0
    hardlink_count = 0
    unsupported_ignore_rules = 0
    gi_read_errors = 0
    depth_truncated = False
    complete = True
    incomplete_reason: str | None = None
    incomplete_code: ExitCode | None = None
    incomplete_kind: str | None = None
    active_rule_count = 0

    def _bump_excluded(
        reason: str,
        rel_path: str,
        cat: Literal["policy", "ignore", "link", "unsupported", "error"],
    ) -> None:
        excluded_counts[reason] = excluded_counts.get(reason, 0) + 1
        skipped.append(SkippedEntry(rel_path=rel_path, reason=reason, category=cat))

    def _bump_error(reason: str, rel_path: str) -> None:
        nonlocal complete, incomplete_reason, incomplete_code, incomplete_kind
        error_counts[reason] = error_counts.get(reason, 0) + 1
        skipped.append(SkippedEntry(rel_path=rel_path, reason=reason, category="error"))
        complete = False
        if incomplete_code is None:
            incomplete_code = ExitCode.INPUT_ERROR
            incomplete_kind = reason
            incomplete_reason = f"Directory scan encountered {reason} on '{rel_path}'."

    def _walk(
        folder: Path,
        folder_rel: str,
        depth: int,
        expected_ids: tuple[tuple[int, int], ...],
        inherited_rules: tuple[_GitignoreRule, ...],
    ) -> bool | None:
        nonlocal dirs_visited, files_seen, hardlink_count
        nonlocal unsupported_ignore_rules, gi_read_errors, depth_truncated
        nonlocal active_rule_count

        ctx.budget.charge("depth", depth)
        dirs_visited += 1
        folder_id = expected_ids[-1]
        folder_dev = folder_id[0]

        rules_stack = inherited_rules
        if opts.use_gitignore:
            local_rules, unsup, gi_err = _load_gitignore_safely(
                folder, folder_rel, folder_id, folder_dev
            )
            unsupported_ignore_rules += unsup
            if gi_err:
                gi_read_errors += 1
                gi_rel = f"{folder_rel}/.gitignore" if folder_rel else ".gitignore"
                _bump_error("unreadable-gitignore", gi_rel)
            if local_rules:
                active_rule_count += len(local_rules)
                if active_rule_count > MAX_GITIGNORE_RULES:
                    raise Refused("gitignore-rules")
                rules_stack = (*inherited_rules, *local_rules)

        raw_rows: list[os.DirEntry[str]] = []
        try:
            with os.scandir(folder) as stream:
                for row in stream:
                    ctx.budget.checkpoint()
                    raw_rows.append(row)
                    if len(raw_rows) > MAX_DIR_ENTRIES:
                        raise Refused("files")
        except PermissionError:
            _bump_error("permission-denied", folder_rel or ".")
            return None
        except FileNotFoundError:
            _bump_error("disappeared", folder_rel or ".")
            return None
        except OSError:
            _bump_error("io-error", folder_rel or ".")
            return None

        # Revalidate directory identity after listing to detect directory swap.
        try:
            after_folder = folder.lstat()
            if (
                linked(after_folder)
                or not stat.S_ISDIR(after_folder.st_mode)
                or identity(after_folder) != folder_id
                or (os.path.ismount(folder) and depth > 0)
            ):
                raise Refused("boundary")
        except FileNotFoundError:
            _bump_error("disappeared", folder_rel or ".")
            return None
        except OSError:
            _bump_error("io-error", folder_rel or ".")
            return None

        sorted_rows = sorted(raw_rows, key=lambda r: (r.name, r.name.casefold()))
        for row in sorted_rows:
            ctx.budget.checkpoint()
            name = row.name
            rel_path = f"{folder_rel}/{name}" if folder_rel else name
            entry_path = folder / name
            files_seen += 1
            ctx.budget.charge("files", 1)

            try:
                local(entry_path)
            except Refused:
                _bump_excluded("unsafe-name", rel_path, "policy")
                continue

            if os.path.normcase(str(entry_path)) in cfg_excludes or any(
                entry_path.is_relative_to(p) for p in protected_paths
            ):
                _bump_excluded("excluded-config", rel_path, "ignore")
                continue

            name_cf = name.casefold()
            if name_cf in MANDATORY_EXCLUDED_NAMES:
                _bump_excluded("mandatory-excluded", rel_path, "policy")
                continue

            try:
                s = entry_path.lstat()
            except FileNotFoundError:
                _bump_error("disappeared", rel_path)
                continue
            except PermissionError:
                _bump_error("permission-denied", rel_path)
                continue
            except OSError:
                _bump_error("io-error", rel_path)
                continue

            if linked(s):
                _bump_excluded("symlink-or-reparse", rel_path, "link")
                continue

            is_dir = stat.S_ISDIR(s.st_mode)
            is_reg = stat.S_ISREG(s.st_mode)
            if not (is_dir or is_reg):
                _bump_excluded("unsupported-file-type", rel_path, "unsupported")
                continue

            if s.st_dev != folder_dev or (is_dir and os.path.ismount(entry_path)):
                _bump_excluded("mount-boundary", rel_path, "policy")
                continue

            if is_dir and name_cf in MANDATORY_EXCLUDED_DIRS:
                _bump_excluded("mandatory-excluded", rel_path, "policy")
                continue

            if (
                opts.use_default_excludes
                and is_dir
                and name_cf in DEFAULT_EXCLUDED_DIRS
            ):
                _bump_excluded("default-excluded", rel_path, "ignore")
                continue

            if not opts.include_hidden and name.startswith("."):
                _bump_excluded("hidden", rel_path, "ignore")
                continue

            if opts.use_gitignore and _is_ignored_by_gitignore(
                rules_stack, rel_path, name, is_dir
            ):
                _bump_excluded("gitignore", rel_path, "ignore")
                continue

            if opts.exclude and any(
                match_glob_pattern(pat, rel_path, name) for pat in opts.exclude
            ):
                _bump_excluded("excluded-pattern", rel_path, "ignore")
                continue

            if (
                is_reg
                and opts.include
                and not any(
                    match_glob_pattern(pat, rel_path, name) for pat in opts.include
                )
            ):
                _bump_excluded("not-included", rel_path, "ignore")
                continue

            if is_reg and opts.dirs_only:
                continue

            try:
                obj_id = identity(s)
            except Refused:
                _bump_excluded("unknown-identity", rel_path, "policy")
                continue

            if is_reg and s.st_nlink != 1:
                hardlink_count += 1
                _bump_excluded("hardlink-refused", rel_path, "policy")
                continue

            child_ids = (*expected_ids, obj_id) if is_dir else expected_ids
            at_depth_limit = opts.max_depth is not None and depth + 1 >= opts.max_depth

            has_children_hint = False
            dir_is_empty: bool | None = None
            if is_dir and at_depth_limit:
                try:
                    saw_raw = False
                    with os.scandir(entry_path) as sub_stream:
                        for sub in sub_stream:
                            ctx.budget.checkpoint()
                            saw_raw = True
                            sub_cf = sub.name.casefold()
                            if (
                                sub_cf in MANDATORY_EXCLUDED_DIRS
                                or sub_cf in MANDATORY_EXCLUDED_NAMES
                            ):
                                continue
                            if not opts.include_hidden and sub.name.startswith("."):
                                continue
                            has_children_hint = True
                            break
                    dir_is_empty = not saw_raw
                except OSError:
                    has_children_hint = False
                    dir_is_empty = None
                if has_children_hint:
                    depth_truncated = True

            entry_idx = len(entries)
            entries.append(
                TraversalEntry(
                    path=entry_path,
                    rel_path=rel_path,
                    name=name,
                    is_dir=is_dir,
                    depth=depth + 1,
                    size=0 if is_dir else s.st_size,
                    object_id=obj_id,
                    mtime_ns=s.st_mtime_ns,
                    nlink=s.st_nlink,
                    parent_ids=child_ids if is_dir else expected_ids,
                    has_unvisited_children=has_children_hint,
                    created_ns=_birthtime_ns(s),
                    is_empty=dir_is_empty,
                    atime_ns=_atime_ns(s),
                    mode=getattr(s, "st_mode", 0),
                    allocated_bytes=_allocated_bytes(s),
                    file_attributes=_file_attributes(s),
                )
            )

            if is_dir and not at_depth_limit:
                sub_empty = _walk(
                    entry_path, rel_path, depth + 1, child_ids, rules_stack
                )
                entries[entry_idx] = replace(entries[entry_idx], is_empty=sub_empty)
        return len(raw_rows) == 0

    if opts.max_depth is None or opts.max_depth > 0:
        try:
            _walk(target, "", 0, root_ids, ())
        except Refused as exc:
            code, kind, msg = _map_core_refused(exc)
            if not entries:
                raise TraversalFailure(code, kind, msg) from None
            complete = False
            incomplete_code = code
            incomplete_kind = kind
            incomplete_reason = msg
    else:
        dirs_visited = 1
        try:
            with os.scandir(target) as root_stream:
                if any(True for _ in root_stream):
                    depth_truncated = True
        except PermissionError:
            raise TraversalFailure(
                ExitCode.INPUT_ERROR,
                "permission-denied",
                "Permission denied accessing target directory.",
            ) from None
        except OSError:
            raise TraversalFailure(
                ExitCode.INPUT_ERROR,
                "io-error",
                "Unable to inspect target directory.",
            ) from None

    if not opts.use_default_excludes:
        limitations_list.append(
            "Default dependency exclusions disabled; mandatory safety exclusions "
            "(.git, .venv, __pycache__, .ustaad) remain active."
        )
    if unsupported_ignore_rules:
        msg_unsup = (
            f"Skipped {unsupported_ignore_rules} unsupported .gitignore rule(s); "
            "ignore filtering may be incomplete."
        )
        limitations_list.append(msg_unsup)
        warnings_list.append(msg_unsup)
    if gi_read_errors:
        limitations_list.append(
            f"Encountered {gi_read_errors} unreadable or invalid .gitignore file(s)."
        )
    if hardlink_count:
        warnings_list.append(
            f"Skipped {hardlink_count} hard-linked regular file(s) "
            "per link safety policy."
        )

    return TraversalResult(
        root=target,
        is_file_target=False,
        entries=tuple(entries),
        skipped=tuple(skipped),
        warnings=tuple(warnings_list),
        limitations=tuple(limitations_list),
        excluded_counts=excluded_counts,
        error_counts=error_counts,
        directories_visited=dirs_visited,
        files_seen=files_seen,
        hardlink_count=hardlink_count,
        unsupported_ignore_rules=unsupported_ignore_rules,
        depth_truncated=depth_truncated,
        complete=complete,
        incomplete_reason=incomplete_reason,
        incomplete_code=incomplete_code,
        incomplete_kind=incomplete_kind,
    )


def _authorize_traversed_read(entry: TraversalEntry, ctx: ExecutionContext) -> None:
    if getattr(entry, "is_dir", False):
        raise TraversalFailure(
            ExitCode.USAGE_ERROR,
            "file-required",
            "Content reading requires a regular file.",
        )
    if is_protected_path(entry.path) or any(
        entry.path.is_relative_to(p) for p in ctx.protected
    ):
        raise Refused("protected")
    if Effect.READ not in ctx.grants.effects:
        raise Refused("grant")
    allowed = False
    for g in ctx.grants.targets:
        if matches_target(entry.path, g) or matches_target(entry.path.parent, g):
            allowed = True
            break
        if ctx.grants.recursive and within_scope(entry.path, g):
            allowed = True
            break
    if not allowed:
        raise Refused("grant")


def stream_traversed_file_chunks(
    entry: TraversalEntry,
    ctx: ExecutionContext | None,
    on_chunk: Callable[[bytes], None],
    *,
    max_bytes: int | None = None,
    prefix_only: bool = False,
    chunk_size: int = STREAM_CHUNK_BYTES,
) -> int:
    """Stream an authorized regular file in verified chunks under one budget."""
    if ctx is None:
        raise PermissionError("filesystem execution context is required")
    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive")
    ctx.budget.checkpoint()
    _authorize_traversed_read(entry, ctx)
    if max_bytes is not None and max_bytes < 0:
        raise TraversalFailure(
            ExitCode.SAFETY_REFUSAL,
            "limit-exceeded",
            "Requested read budget cannot be negative.",
        )
    if (
        not prefix_only
        and max_bytes is not None
        and max_bytes > ctx.budget.limits.input_bytes
    ):
        raise TraversalFailure(
            ExitCode.SAFETY_REFUSAL,
            "limit-exceeded",
            "Requested read exceeds byte budget.",
        )
    if (
        not prefix_only
        and max_bytes is None
        and entry.size > ctx.budget.limits.input_bytes
    ):
        raise Refused("input_bytes")

    total = 0
    with entry.path.open("rb") as stream:
        fd_stat = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(fd_stat.st_mode)
            or identity(fd_stat) != entry.object_id
            or fd_stat.st_nlink != 1
            or fd_stat.st_size != entry.size
        ):
            raise Refused("changed")
        while True:
            ctx.budget.checkpoint()
            to_read = (
                chunk_size if max_bytes is None else min(chunk_size, max_bytes - total)
            )
            if prefix_only:
                rem = max(
                    0, ctx.budget.limits.input_bytes - ctx.budget.used("input_bytes")
                )
                to_read = min(to_read, rem + 1)
            if to_read <= 0:
                break
            chunk = stream.read(to_read)
            if not chunk:
                break
            total += len(chunk)
            if max_bytes is not None and total > max_bytes and not prefix_only:
                raise Refused("input_bytes")
            ctx.budget.charge("input_bytes", len(chunk))
            on_chunk(chunk)

    after = entry.path.lstat()
    expected_mtime = getattr(entry, "mtime_ns", None)
    if (
        identity(after) != entry.object_id
        or (expected_mtime is not None and after.st_mtime_ns != expected_mtime)
        or after.st_size != entry.size
        or linked(after)
        or after.st_nlink != 1
    ):
        raise Refused("changed")
    return total


def read_traversed_file_bounded(
    entry: TraversalEntry,
    ctx: ExecutionContext,
    *,
    max_file_bytes: int,
) -> bytes:
    """Safely open, bound-read, and TOCTOU-verify a single-link regular file."""
    ctx.budget.checkpoint()
    effective_limit = min(max_file_bytes, ctx.budget.limits.input_bytes)
    if entry.size > effective_limit:
        raise TraversalFailure(
            ExitCode.SAFETY_REFUSAL,
            "limit-exceeded",
            f"Source file '{entry.rel_path}' exceeds byte budget ({effective_limit}).",
        )
    chunks = bytearray()
    stream_traversed_file_chunks(
        entry,
        ctx,
        chunks.extend,
        max_bytes=effective_limit,
        prefix_only=False,
    )
    return bytes(chunks)


def read_traversed_file_prefix(
    entry: TraversalEntry, ctx: ExecutionContext, *, max_bytes: int
) -> bytes:
    """Read a bounded prefix while retaining descriptor and path identity checks."""
    chunks = bytearray()
    stream_traversed_file_chunks(
        entry,
        ctx,
        chunks.extend,
        max_bytes=max_bytes,
        prefix_only=True,
    )
    return bytes(chunks)


def check_directory_empty(entry: TraversalEntry, ctx: ExecutionContext) -> bool | None:
    """Verify whether a traversed directory is empty under shared authorization."""
    if not entry.is_dir or not ctx.grants.recursive:
        return None
    ctx.budget.checkpoint()
    try:
        local(entry.path)
        if is_protected_path(entry.path):
            return None
        grant_root = next(
            (g for g in ctx.grants.targets if within_scope(entry.path, g)),
            None,
        )
        if grant_root is None:
            return None
        auth_root = grant_root if not grant_root.is_relative_to(ctx.root) else ctx.root
        check_effect(
            ExecutionContext(
                ctx.command_id,
                auth_root,
                ctx.cwd,
                ctx.mode,
                ctx.grants,
                ctx.budget,
            ),
            Plan(Effect.READ, grant_root, recursive=True),
        )
        s = entry.path.lstat()
        if (
            linked(s)
            or not stat.S_ISDIR(s.st_mode)
            or identity(s) != entry.object_id
            or (os.path.ismount(entry.path) and entry.depth > 0)
        ):
            return None
        with os.scandir(entry.path) as stream:
            return next(stream, None) is None
    except (Refused, OSError):
        return None


def inspect_target_entry(raw_target: str, ctx: ExecutionContext) -> TraversalEntry:
    """Safely inspect metadata for one file or directory without descending."""
    try:
        ctx.budget.checkpoint()
    except Refused as exc:
        code, kind, msg = _map_core_refused(exc)
        raise TraversalFailure(code, kind, msg) from None
    target = _resolve_target(raw_target, ctx)
    if (
        target == target.parent
        or target == Path.home()
        or is_protected_path(target)
        or any(target.is_relative_to(p) for p in ctx.protected)
    ):
        raise TraversalFailure(
            ExitCode.SAFETY_REFUSAL,
            "protected-path",
            "Refusing to inspect a protected, home, or volume root path.",
        )
    if Effect.READ not in ctx.grants.effects or not any(
        matches_target(target, p) for p in ctx.grants.targets
    ):
        raise TraversalFailure(
            ExitCode.SAFETY_REFUSAL,
            "unauthorized",
            "Read access is not authorized for the selected target.",
        )
    try:
        target_stat = target.lstat()
    except FileNotFoundError:
        raise TraversalFailure(
            ExitCode.INPUT_ERROR,
            "missing-input",
            "Target path does not exist.",
        ) from None
    except PermissionError:
        raise TraversalFailure(
            ExitCode.INPUT_ERROR,
            "permission-denied",
            "Permission denied accessing target path.",
        ) from None
    except OSError:
        raise TraversalFailure(
            ExitCode.INPUT_ERROR,
            "io-error",
            "Unable to inspect target path.",
        ) from None

    if linked(target_stat):
        raise TraversalFailure(
            ExitCode.SAFETY_REFUSAL,
            "unsafe-path",
            "Target path cannot be a symbolic link, junction, or reparse point.",
        )

    is_reg = stat.S_ISREG(target_stat.st_mode)
    is_dir = stat.S_ISDIR(target_stat.st_mode)
    if not (is_reg or is_dir):
        raise TraversalFailure(
            ExitCode.SAFETY_REFUSAL,
            "unsupported-file",
            "Target path must be a regular file or directory.",
        )

    if is_reg:
        if target_stat.st_nlink != 1:
            raise TraversalFailure(
                ExitCode.SAFETY_REFUSAL,
                "unsafe-path",
                "Target file has multiple hard links or an unsupported link count.",
            )
        try:
            parent_ids = directory(target.parent)
            obj_id = identity(target_stat)
            if target_stat.st_dev != parent_ids[-1][0]:
                raise Refused("boundary")
            auth_root = (
                target.parent if not target.is_relative_to(ctx.root) else ctx.root
            )
            check_effect(
                ExecutionContext(
                    ctx.command_id,
                    auth_root,
                    ctx.cwd,
                    ctx.mode,
                    ctx.grants,
                    ctx.budget,
                ),
                Plan(Effect.READ, target, recursive=False),
            )
            ctx.budget.charge("files", 1)
        except Refused as exc:
            code, kind, msg = _map_core_refused(exc)
            raise TraversalFailure(code, kind, msg) from None
        except PermissionError:
            raise TraversalFailure(
                ExitCode.INPUT_ERROR,
                "permission-denied",
                "Permission denied inspecting target parent directory.",
            ) from None
        except OSError:
            raise TraversalFailure(
                ExitCode.INPUT_ERROR,
                "io-error",
                "Unable to inspect target parent directory.",
            ) from None
        return TraversalEntry(
            path=target,
            rel_path=target.name,
            name=target.name,
            is_dir=False,
            depth=0,
            size=target_stat.st_size,
            object_id=obj_id,
            mtime_ns=target_stat.st_mtime_ns,
            nlink=target_stat.st_nlink,
            parent_ids=parent_ids,
            created_ns=_birthtime_ns(target_stat),
            is_empty=None,
            atime_ns=_atime_ns(target_stat),
            mode=getattr(target_stat, "st_mode", 0),
            allocated_bytes=_allocated_bytes(target_stat),
            file_attributes=_file_attributes(target_stat),
        )

    # Regular directory target: verify directory ancestry & non-recursive read grant.
    try:
        dir_ids = directory(target)
        auth_root = target if not target.is_relative_to(ctx.root) else ctx.root
        check_effect(
            ExecutionContext(
                ctx.command_id,
                auth_root,
                ctx.cwd,
                ctx.mode,
                ctx.grants,
                ctx.budget,
            ),
            Plan(Effect.READ, target, recursive=False),
        )
        ctx.budget.charge("files", 1)
    except Refused as exc:
        code, kind, msg = _map_core_refused(exc)
        raise TraversalFailure(code, kind, msg) from None
    except PermissionError:
        raise TraversalFailure(
            ExitCode.INPUT_ERROR,
            "permission-denied",
            "Permission denied accessing target directory.",
        ) from None
    except OSError:
        raise TraversalFailure(
            ExitCode.INPUT_ERROR,
            "io-error",
            "Unable to verify target directory.",
        ) from None

    dir_empty: bool | None
    try:
        with os.scandir(target) as stream:
            dir_empty = next(stream, None) is None
    except OSError:
        dir_empty = None

    return TraversalEntry(
        path=target,
        rel_path=".",
        name=target.name or str(target),
        is_dir=True,
        depth=0,
        size=0,
        object_id=dir_ids[-1],
        mtime_ns=target_stat.st_mtime_ns,
        nlink=target_stat.st_nlink,
        parent_ids=dir_ids,
        has_unvisited_children=False if dir_empty is None else not dir_empty,
        created_ns=_birthtime_ns(target_stat),
        is_empty=dir_empty,
        atime_ns=_atime_ns(target_stat),
        mode=getattr(target_stat, "st_mode", 0),
        allocated_bytes=_allocated_bytes(target_stat),
        file_attributes=_file_attributes(target_stat),
    )


def compare_traversed_files_streaming(
    left: TraversalEntry,
    right: TraversalEntry,
    ctx: ExecutionContext,
    *,
    chunk_size: int = STREAM_CHUNK_BYTES,
) -> bool:
    """Compare two verified regular files in bounded chunks sharing one budget."""
    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive")
    ctx.budget.checkpoint()
    if left.is_dir or right.is_dir:
        raise TraversalFailure(
            ExitCode.USAGE_ERROR,
            "type-mismatch",
            "Binary comparison requires two regular files.",
        )
    different = False
    with left.path.open("rb") as lstream:
        lfd = os.fstat(lstream.fileno())
        if (
            not stat.S_ISREG(lfd.st_mode)
            or identity(lfd) != left.object_id
            or lfd.st_nlink != 1
        ):
            raise Refused("changed")
        with right.path.open("rb") as rstream:
            rfd = os.fstat(rstream.fileno())
            if (
                not stat.S_ISREG(rfd.st_mode)
                or identity(rfd) != right.object_id
                or rfd.st_nlink != 1
            ):
                raise Refused("changed")
            if lfd.st_size != rfd.st_size:
                different = True
            else:
                while True:
                    ctx.budget.checkpoint()
                    lchunk = lstream.read(chunk_size)
                    rchunk = rstream.read(chunk_size)
                    ctx.budget.charge("input_bytes", len(lchunk) + len(rchunk))
                    if lchunk != rchunk:
                        different = True
                        break
                    if not lchunk and not rchunk:
                        break
    for item in (left, right):
        after = item.path.lstat()
        if (
            identity(after) != item.object_id
            or after.st_mtime_ns != item.mtime_ns
            or after.st_size != item.size
            or linked(after)
            or after.st_nlink != 1
        ):
            raise Refused("changed")
    return different
