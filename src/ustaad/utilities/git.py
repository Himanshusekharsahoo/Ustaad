"""Bounded, read-only local Git inspection helpers."""
# pyright: reportUnknownParameterType=false, reportMissingParameterType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownMemberType=false, reportGeneralTypeIssues=false, reportUnknownLambdaType=false

from __future__ import annotations

import os
import shutil
import subprocess
import threading
from datetime import UTC, datetime
from pathlib import Path

from ustaad.core import Effect
from ustaad.core.contracts import Cause, CommandResult, ExecutionContext
from ustaad.core.limits import Refused
from ustaad.core.paths import directory, is_protected_path, linked
from ustaad.core.policy import Plan, check_effect
from ustaad.exit_codes import ExitCode


def _query(
    ctx: ExecutionContext, root: Path, *args: str, optional: bool = False
) -> str:
    ctx.budget.checkpoint()
    exe = shutil.which(
        "git.exe" if os.name == "nt" else "git", path=os.environ.get("PATH", "")
    )
    if not exe or not Path(exe).is_absolute() or Path(exe).is_relative_to(root):
        raise OSError("Git unavailable")
    env = {
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_CEILING_DIRECTORIES": str(root.parent),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ALLOW_PROTOCOL": "",
        "GIT_NO_LAZY_FETCH": "1",
        "GIT_NO_REPLACE_OBJECTS": "1",
        "GIT_LITERAL_PATHSPECS": "1",
        "LC_ALL": "C",
        "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
    }
    argv = [
        exe,
        "--no-pager",
        "-c",
        "core.fsmonitor=false",
        "-c",
        "core.hooksPath=" + os.devnull,
        "-c",
        "maintenance.auto=false",
        "-c",
        "gc.auto=0",
        "-c",
        "log.showSignature=false",
        "-c",
        "submodule.recurse=false",
        *args,
    ]
    try:
        child = subprocess.Popen(
            argv,
            cwd=root,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        raise OSError("Git startup failed") from None
    with child as proc:
        pipe = proc.stdout
        assert pipe
        buf = bytearray()
        done = threading.Event()

        def drain() -> None:
            try:
                while chunk := pipe.read(8192):
                    ctx.budget.charge("child_bytes", len(chunk))
                    buf.extend(chunk)
                done.set()
            except (Refused, KeyboardInterrupt, OSError):
                return

        worker = threading.Thread(target=drain, daemon=True)
        try:
            worker.start()
            while worker.is_alive() or proc.poll() is None:
                ctx.budget.checkpoint()
                if not worker.is_alive() and not done.is_set():
                    raise Refused("Git output limit")
                try:
                    proc.wait(timeout=0.05)
                except subprocess.TimeoutExpired:
                    continue
                worker.join(0.05)
        finally:
            if proc.poll() is None:
                proc.kill()
            worker.join(1)
        ctx.budget.checkpoint()
        if not done.is_set():
            raise Refused("Git output limit")
        if proc.returncode:
            if optional and proc.returncode == 1:
                return ""
            if args[0] == "blame" or (
                args[0] == "rev-parse"
                and ("--end-of-options" in args or "@{upstream}" in args)
            ):
                raise ValueError("Invalid Git reference")
            raise OSError("Git inspection failed")
        try:
            return buf.decode("utf-8")
        except UnicodeDecodeError:
            raise OSError("Invalid Git encoding") from None


def _repo(ctx: ExecutionContext, target: str) -> Path:
    root = ctx.cwd / target
    check_effect(ctx, Plan(Effect.READ, root))
    if is_protected_path(root) or any(root.is_relative_to(p) for p in ctx.protected):
        raise Refused("protected")
    directory(root)
    meta = root / ".git"
    if not meta.exists():
        raise ValueError("repository root required")
    directory(meta)
    if not (meta / "HEAD").is_file() or not (meta / "objects").is_dir():
        raise ValueError("missing Git metadata")
    for item in ("config", "index", "HEAD", "objects", "refs"):
        path = meta / item
        if path.exists() and linked(path.lstat()):
            raise Refused("linked metadata")
    if (meta / "objects/info/alternates").exists():
        raise Refused("alternate object store")
    keys = (
        _query(ctx, root, "config", "--local", "--no-includes", "--name-only", "--list")
        .lower()
        .splitlines()
    )
    if any(
        k.startswith(
            (
                "filter.",
                "include.",
                "includeif.",
                "core.worktree",
                "core.attributesfile",
                "core.excludesfile",
                "core.alternaterefscommand",
                "diff.external",
                "mailmap.file",
                "core.sshcommand",
            )
        )
        for k in keys
    ):
        raise Refused("unsupported repository configuration")
    return root


def _head(ctx: ExecutionContext, root: Path) -> str:
    return _query(
        ctx, root, "rev-parse", "--verify", "--quiet", "HEAD", optional=True
    ).strip()


def repository(ctx: ExecutionContext, target: str = ".") -> Path:
    """Resolve an authorized local repository for other read-only toolkits."""
    return _repo(ctx, target)


def git(
    ctx: ExecutionContext, target: str, args: tuple[str, ...], message: str
) -> CommandResult:
    root = _repo(ctx, target)
    text = (
        ""
        if args[0] == "log" and "HEAD" not in args and not _head(ctx, root)
        else _query(ctx, root, *args)
    )
    lines = tuple(text.splitlines()[:1000])
    return CommandResult(
        ctx.command_id,
        message=message,
        summary_items=(
            ("Repository", str(root)),
            ("Complete", str(True)),
        ),
        sections=(("RESULT", lines),),
        data=(
            ("repository", str(root)),
            ("output", text),
            ("complete", True),
        ),
    )


def run_status(ctx, target="."):
    result = git(
        ctx,
        target,
        (
            "status",
            "--porcelain=v1",
            "-z",
            "--branch",
            "--ahead-behind",
            "--untracked-files=all",
        ),
        "Git status complete.",
    )
    raw = str(dict(result.data).get("output", ""))
    staged = unstaged = untracked = conflicts = 0
    branch = upstream = None
    ahead = behind = 0
    records = raw.split("\x00")
    entries = iter(records)
    for line in entries:
        if line[:1] in {"R", "C"} or line[1:2] in {"R", "C"}:
            next(entries, None)
        if line.startswith("##"):
            branch = line[3:].split("...", 1)[0] or None
            if branch:
                branch = branch.removeprefix("No commits yet on ").removeprefix(
                    "Initial commit on "
                )
                if branch.startswith("HEAD ("):
                    branch = None
            if "..." in line:
                tail = line.split("...", 1)[1]
                upstream = tail.split(" [", 1)[0]
                if "ahead " in tail:
                    ahead = int(
                        tail.split("ahead ", 1)[1].split(",", 1)[0].split("]", 1)[0]
                    )
                if "behind " in tail:
                    behind = int(tail.split("behind ", 1)[1].split("]", 1)[0])
            continue
        if line.startswith("??"):
            untracked += 1
        else:
            staged += int(len(line) > 0 and line[0] != " ")
            unstaged += int(len(line) > 1 and line[1] != " ")
            conflicts += int(
                len(line) >= 2
                and line[:2] in {"UU", "AA", "DD", "AU", "UA", "DU", "UD"}
            )
    return CommandResult(
        result.command_id,
        message=result.message,
        summary_items=(
            *result.summary_items,
            ("Staged", str(staged)),
            ("Unstaged", str(unstaged)),
            ("Untracked", str(untracked)),
            ("Conflicts", str(conflicts)),
            ("Branch", branch or "(detached)"),
            ("Upstream", upstream or ""),
            ("Ahead", str(ahead)),
            ("Behind", str(behind)),
        ),
        sections=result.sections,
        data=(
            *result.data,
            ("staged", staged),
            ("unstaged", unstaged),
            ("untracked", untracked),
            ("conflicts", conflicts),
            ("branch", branch),
            ("upstream", upstream),
            ("ahead", ahead),
            ("behind", behind),
        ),
    )


def run_overview(ctx, target=".", health=False):
    root = _repo(ctx, target)

    def q(args):
        return _query(ctx, root, *args).strip()

    head = _head(ctx, root)
    latest = (
        q(("log", "-1", "--format=%H%x00%an%x00%ad%x00%s", "--date=iso-strict"))
        if head
        else ""
    )
    health_data = ""
    if health:
        health_data = (
            q(("fsck", "--no-progress", "--full")) if head else "empty repository"
        )
    try:
        upstream = (
            q(("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}"))
            if head
            else ""
        )
    except ValueError:
        upstream = ""
    state = dict(run_status(ctx, target).data)
    data = (
        ("branch", state["branch"] or "(detached)"),
        (
            "clean",
            str(
                not any(
                    state[k] for k in ("staged", "unstaged", "untracked", "conflicts")
                )
            ),
        ),
        ("repository", str(root)),
        ("head", head),
        ("latest", latest),
        ("commit_count", q(("rev-list", "--count", "--all")) if head else "0"),
        ("branches", q(("for-each-ref", "--format=%(refname:short)", "refs/heads"))),
        ("tags", q(("tag", "--list"))),
        ("upstream", upstream),
        ("shallow", str((root / ".git" / "shallow").exists())),
        ("health", health_data),
    )
    return CommandResult(
        ctx.command_id,
        message="Git overview complete.",
        summary_items=tuple((k, str(v)) for k, v in data),
        data=data,
    )


def run_history(
    ctx,
    target=".",
    limit=20,
    author=None,
    path=None,
    message=None,
    revision=None,
    blame=None,
    since=None,
    until=None,
):
    if blame:
        result = git(
            ctx,
            target,
            ("blame", "--line-porcelain", "--", blame),
            "Git blame complete.",
        )
        records = []
        current = {}
        for line in str(dict(result.data).get("output", "")).splitlines():
            if line.startswith("\t"):
                current["content"] = line[1:]
                records.append(current)
                current = {}
            elif line.startswith("author "):
                current["author"] = line[7:]
            elif line.startswith("author-time "):
                current["timestamp"] = line[12:]
            elif len(line.split(" ", 1)[0]) in {40, 64} and " " in line:
                current["hash"] = line.split(" ", 1)[0]
                current["line"] = len(records) + 1
        return CommandResult(
            result.command_id,
            message=result.message,
            summary_items=(("Lines", str(len(records))),),
            data=(("blame", records),),
        )
    args = [
        "log",
        "-n",
        str(limit),
        "--date=iso-strict",
        "--format=%H%x00%an%x00%ad%x00%s",
        "--no-show-signature",
    ]
    if author:
        args += ["--author", author]
    if message:
        args += ["--grep", message]
    if since:
        args += ["--since", since]
    if until:
        args += ["--until", until]
    if revision:
        if revision.startswith("-"):
            raise ValueError("invalid revision")
        args += [
            _query(
                ctx,
                _repo(ctx, target),
                "rev-parse",
                "--verify",
                "--end-of-options",
                revision + "^{commit}",
            ).strip()
        ]
    if path:
        args += ["--", path]
    result = git(ctx, target, tuple(args), "Git history complete.")
    raw = str(dict(result.data).get("output", ""))
    commits = []
    for row in raw.splitlines():
        fields = row.split("\x00", 3)
        if len(fields) >= 4:
            commits.append(
                {
                    "hash": fields[0],
                    "author": fields[1],
                    "timestamp": fields[2],
                    "subject": fields[3],
                }
            )
    return CommandResult(
        result.command_id,
        message=result.message,
        summary_items=(("Commits", str(len(commits))),),
        data=(("commits", commits),),
    )


def _now() -> float:
    return datetime.now(UTC).timestamp()


def run_branches(ctx, target=".", compare=None, stale=False, stale_days=90):
    result = git(
        ctx,
        target,
        (
            "for-each-ref",
            "--format=%(HEAD)%00%(refname:short)%00%(upstream:short)%00%(committerdate:iso-strict)%00%(objectname)%00%(subject)",
            "refs/heads",
            *(() if stale else ("refs/remotes",)),
        ),
        "Git branches complete.",
    )
    rows = []
    raw = str(dict(result.data).get("output", ""))
    fields = [f for f in raw.splitlines() if f]
    for line in fields:
        parts = line.split("\0", 5)
        if len(parts) != 6:
            raise OSError("Invalid Git ref output")
        i = 0
        fields = parts
        rows.append(
            {
                "current": fields[i] == "*",
                "name": fields[i + 1],
                "upstream": fields[i + 2] or None,
                "date": fields[i + 3],
                "commit": fields[i + 4],
                "subject": fields[i + 5],
            }
        )
    extra: dict[str, object] = {}
    unknown = False
    candidates: list[str] = []
    if stale:
        now = int(_now())
        for row in rows:
            try:
                seconds = now - int(datetime.fromisoformat(row["date"]).timestamp())
            except (ValueError, OverflowError, OSError):
                unknown = True
                row.update(inactive=None, inactive_days=None)
                continue
            row.update(
                inactive_days=max(0, seconds // 86400),
                inactive=seconds >= stale_days * 86400,
                future_tip=seconds < 0,
            )
            if row["inactive"] and not row["current"]:
                candidates.append(row["name"])
        extra.update(
            stale_days=stale_days,
            reference_utc=datetime.fromtimestamp(now, UTC).isoformat(),
            stale_candidates=candidates,
            complete=not unknown,
        )
    compare_data = None
    if compare:
        parts = compare.split("...", 1)
        if len(parts) != 2:
            raise ValueError("--compare requires BASE...TARGET")
        base, target_ref = parts
        root = Path(str(dict(result.data)["repository"]))
        if (
            not base
            or not target_ref
            or base.startswith("-")
            or target_ref.startswith("-")
        ):
            raise ValueError("invalid comparison")
        left, right = (
            _query(
                ctx, root, "rev-parse", "--verify", "--end-of-options", v + "^{commit}"
            ).strip()
            for v in (base, target_ref)
        )
        cp = _query(
            ctx,
            root,
            "diff",
            "--no-ext-diff",
            "--no-textconv",
            "--shortstat",
            left,
            right,
            "--",
        )
        commits = _query(
            ctx, root, "rev-list", "--left-right", "--count", f"{left}...{right}"
        )
        compare_data = {
            "base": base,
            "target": target_ref,
            "commits": commits.strip(),
            "shortstat": cp.strip(),
        }
    return CommandResult(
        result.command_id,
        message=result.message,
        warnings=("Some tip dates are unavailable.",) if stale and unknown else (),
        summary_items=(
            ("Branches", str(len(rows))),
            ("Stale candidates", str(len(candidates))),
            ("Threshold days", str(stale_days)),
        )
        if stale
        else (("Branches", str(len(rows))),),
        sections=(("STALE CANDIDATES", tuple(candidates)),)
        if stale
        else (
            (
                "BRANCHES",
                tuple(f"{'*' if r['current'] else ' '} {r['name']}" for r in rows),
            ),
        ),
        data=(
            ("branches", rows),
            ("stale_evaluated", stale),
            *extra.items(),
            ("repository", dict(result.data).get("repository")),
            ("compare", compare_data),
        ),
    )


def run_staged(ctx, target=".", review=False, threshold=10 * 1024 * 1024):
    result = git(
        ctx,
        target,
        (
            "diff",
            "--cached",
            "--no-ext-diff",
            "--no-textconv",
            "--raw",
            "--no-abbrev",
            "-z",
        ),
        "Git staged summary complete.",
    )
    raw = str(dict(result.data).get("output", ""))
    records = []
    i = 0
    tokens = [x for x in raw.split("\x00") if x]
    warnings = []
    root = Path(str(dict(result.data)["repository"]))
    sizes: dict[str, int] = {}
    while i < len(tokens):
        header = tokens[i].split()
        status = header[-1][0]
        i += 1 + int(status in {"R", "C"})
        path = tokens[i]
        i += 1
        oid = header[3]
        size = None
        if status not in {"D", "U"} and header[1] != "160000":
            if oid not in sizes:
                sizes[oid] = int(_query(ctx, root, "cat-file", "-s", oid))
            size = sizes[oid]
        rec = {"path": path, "change": status, "binary": None, "bytes": size}
        records.append(rec)
        if size is not None and size >= threshold:
            warnings.append(f"large staged file: {rec['path']}")
        if any(ord(c) < 32 or c in {"\n", "\r"} for c in path):
            warnings.append(f"suspicious filename: {rec['path']}")
    if review:
        warnings.extend(
            ["whitespace review requires staged diff inspection"] if records else []
        )
    return CommandResult(
        result.command_id,
        message=result.message,
        summary_items=(
            ("Staged files", str(len(records))),
            ("Review warnings", str(len(warnings))),
        ),
        sections=(
            ("STAGED", tuple(f"{r['change']} {r['path']}" for r in records)),
            ("REVIEW", tuple(warnings)),
        ),
        data=(("files", records), ("warnings", warnings)),
    )


def run_large(
    ctx,
    target=".",
    limit=20,
    minimum=10 * 1024 * 1024,
    extension=None,
    history=False,
    storage=False,
    history_limit=64,
):
    root = _repo(ctx, target)
    rows = []
    complete = True
    extra: dict[str, object] = {}
    errors: tuple[Cause, ...] = ()
    if history:
        if not 1 <= history_limit <= 1000:
            raise ValueError("Invalid history limit")
        trees = (
            _query(
                ctx, root, "log", "--format=%T", f"-{history_limit + 1}", "HEAD"
            ).splitlines()
            if _head(ctx, root)
            else []
        )
        shallow = (
            _query(ctx, root, "rev-parse", "--is-shallow-repository").strip() == "true"
        )
        more = len(trees) > history_limit
        complete = not shallow and not more
        seen = set()
        processed = set()
        inspected = 0
        for tree in trees[:history_limit]:
            try:
                ctx.budget.checkpoint()
                if tree in processed:
                    inspected += 1
                    continue
                entries = _query(ctx, root, "ls-tree", "-rlz", tree).split("\0")
                parsed = []
                for entry in entries:
                    if entry:
                        meta, name = entry.split("\t", 1)
                        _, kind, oid, length = meta.split()
                        if kind == "blob":
                            parsed.append((name, oid, int(length)))
            except (OSError, Refused, ValueError) as exc:
                complete = False
                code = (
                    ExitCode.SAFETY_REFUSAL
                    if isinstance(exc, Refused)
                    else ExitCode.EXTERNAL_FAILURE
                )
                errors = (
                    Cause(
                        0,
                        0,
                        ExitCode.PARTIAL_FAILURE if inspected else code,
                        "git-budget" if isinstance(exc, Refused) else "git-tree",
                    ),
                )
                break
            processed.add(tree)
            inspected += 1
            for name, oid, size in parsed:
                if (
                    (oid, name) in seen
                    or size < minimum
                    or (
                        extension and not name.casefold().endswith(extension.casefold())
                    )
                ):
                    continue
                seen.add((oid, name))
                rows.append(
                    {
                        "path": name,
                        "bytes": size,
                        "source": "git_blob",
                        "oid": oid,
                    }
                )
        extra.update(
            history_limit=history_limit,
            commits_considered=min(len(trees), history_limit),
            commits_inspected=inspected,
            distinct_trees=len(processed),
            more_history=more,
            shallow=shallow,
            execution_limit=bool(errors and errors[0].kind == "git-budget"),
        )
    else:
        for name in _query(ctx, root, "ls-files", "-z").split("\0"):
            if not name or (
                extension and not name.casefold().endswith(extension.casefold())
            ):
                continue
            p = root / name
            if is_protected_path(p):
                continue
            try:
                directory(p.parent)
                info = p.lstat()
            except FileNotFoundError:
                continue
            if (
                not linked(info)
                and info.st_nlink == 1
                and p.is_file()
                and info.st_size >= minimum
            ):
                rows.append(
                    {"path": name, "bytes": info.st_size, "source": "working_tree"}
                )
    rows.sort(key=lambda r: (-r["bytes"], r["path"]))
    data = (
        ("files", rows[:limit]),
        ("minimum_bytes", minimum),
        ("historical", history),
        *extra.items(),
        ("scope", "HEAD" if history else "tracked working tree"),
        ("complete", complete),
        ("truncated", len(rows) > limit),
    )
    rows = rows[:limit]
    if storage and not errors:
        counts = dict(
            line.split(": ", 1)
            for line in _query(ctx, root, "count-objects", "-v").splitlines()
            if ": " in line
        )
        total = 1024 * (int(counts["size"]) + int(counts["size-pack"]))
        data += (
            ("storage_measurement", "Git loose and packed KiB converted to bytes"),
        )
        data += (("object_database_bytes", total),)
    return CommandResult(
        ctx.command_id,
        errors=errors,
        message="Git historical inspection interrupted."
        if errors
        else "Git file sizes inspected."
        if complete
        else "Incomplete HEAD history (bounded or shallow).",
        sections=(("FILES", tuple(f"{r['bytes']} {r['path']}" for r in rows)),),
        summary_items=(("Returned", str(len(rows))),),
        data=data,
    )


def run_contributors(ctx, target=".", limit=20, author=None, since=None, until=None):
    result = git(
        ctx,
        target,
        (
            "log",
            "--format=%aN%x00%aI",
            "--since",
            since or "1970-01-01",
            "--until",
            until or "now",
        ),
        "Git contributors complete.",
    )
    rows = []
    groups = {}
    for line in str(dict(result.data).get("output", "")).splitlines():
        parts = line.split("\x00", 1)
        if len(parts) == 2 and (not author or author.casefold() in parts[0].casefold()):
            groups.setdefault(parts[0], []).append(parts[1])
    rows = [
        {
            "author": n,
            "commits": len(ds),
            "first": min(ds),
            "last": max(ds),
            "active_days": len({d[:10] for d in ds}),
        }
        for n, ds in groups.items()
    ]
    total = sum(r["commits"] for r in rows)
    for row in rows:
        row["percentage"] = round(row["commits"] * 100 / total, 2) if total else 0
    return CommandResult(
        result.command_id,
        message=result.message,
        summary_items=(("Contributors", str(len(rows))),),
        data=(
            ("contributors", rows[:limit]),
            ("truncated", len(rows) > limit),
        ),
    )


def run_stats(ctx, target=".", limit=20, since=None, until=None, group="day"):
    args = [
        "log",
        "-n",
        str(limit),
        "--numstat",
        "--format=%H%x00%ad%x00%s",
        "--date=short",
    ]
    if since:
        args += ["--since", since]
    if until:
        args += ["--until", until]
    result = git(ctx, target, tuple(args), "Git statistics complete.")
    additions = deletions = commits = 0
    periods = {}
    files = {}
    for line in str(dict(result.data).get("output", "")).splitlines():
        if "\x00" in line:
            commits += 1
            date = line.split("\x00", 2)[1]
            key = (
                date[:10]
                if group == "day"
                else date[:7]
                if group == "month"
                else date[:10]
            )
            periods[key] = periods.get(key, 0) + 1
        parts = line.split("\t")
        if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
            additions += int(parts[0])
            deletions += int(parts[1])
            files[parts[2]] = files.get(parts[2], 0) + 1
    return CommandResult(
        result.command_id,
        message=result.message,
        summary_items=(
            ("Commits", str(commits)),
            ("Additions", str(additions)),
            ("Deletions", str(deletions)),
        ),
        data=(
            ("additions", additions),
            ("deletions", deletions),
            ("periods", periods),
            ("files", sorted(files.items(), key=lambda x: (-x[1], x[0]))[:100]),
            ("binary_indicators", True),
        ),
    )
