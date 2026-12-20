"""Offline, bounded secret-pattern inspection with redacted diagnostics."""

# Detection records intentionally contain no matched values or source snippets.
# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false, reportArgumentType=false, reportUnknownMemberType=false, reportAttributeAccessIssue=false, reportGeneralTypeIssues=false
from __future__ import annotations

import math
import os
import re
import shutil
import subprocess
from collections import Counter
from dataclasses import replace
from pathlib import Path

from ustaad.core import Effect, Mode
from ustaad.core.contracts import (
    Cause,
    CommandResult,
    ExecutionContext,
    Finding,
    Outcome,
)
from ustaad.core.files import create_new
from ustaad.core.limits import Refused
from ustaad.core.policy import Plan, authorize
from ustaad.core.protection import sanitize_diagnostic_text
from ustaad.core.reporting import resolve_exit
from ustaad.core.traversal import (
    TraversalFailure,
    TraversalOptions,
    TraversalResult,
    read_traversed_file_bounded,
    traverse_read_only,
)
from ustaad.exit_codes import ExitCode
from ustaad.utilities import git as git_engine
from ustaad.utilities.files._report import validate_new_output
from ustaad.utilities.text._common import scope_root

MAX_FILE_BYTES = 1_048_576
MAX_FINDINGS = 1_000
MAX_SKIPPED = 500
MAX_GIT_OUTPUT = 2_000_000
MAX_GIT_BLOB_BYTES = 1_048_576
MAX_RECOMMENDATIONS = 20

_PLACEHOLDER_RE = re.compile(
    r"(?i)^(?:$|chang(?:e|e[-_ ]?)?me|change[-_ ]?this|replace[-_ ]?me|"
    r"todo|fixme|dummy|fake|example|sample|test(?:ing)?|null|none|"
    r"redacted|masked|your[-_ ]?(?:api[-_ ]?)?(?:key|token|secret|password)|"
    r"<[^>]{1,80}>|\$\{[^}]{1,80}\}|x{3,}|0{6,})$"
)
_COMMENT_PREFIXES = ("#", "//", ";", "/*", "*", "<!--")

_TOKEN_RULES: tuple[tuple[str, str, re.Pattern[str], str, str], ...] = (
    (
        "aws-access-key",
        "cloud-credential",
        re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
        "high",
        "high",
    ),
    (
        "google-api-key",
        "cloud-credential",
        re.compile(r"\bAIza[0-9A-Za-z_-]{30,}\b"),
        "high",
        "high",
    ),
    (
        "github-token",
        "git-token",
        re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{20,}\b"),
        "high",
        "high",
    ),
    (
        "gitlab-token",
        "git-token",
        re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}\b"),
        "high",
        "high",
    ),
    (
        "slack-token",
        "authentication-token",
        re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{16,}\b"),
        "high",
        "high",
    ),
    (
        "private-key",
        "private-key",
        re.compile(r"-----BEGIN (?:[A-Z0-9]+ )?PRIVATE KEY-----"),
        "critical",
        "high",
    ),
    (
        "database-credential",
        "database-credential",
        re.compile(
            r"(?i)\b(?:postgres(?:ql)?|mysql|mariadb|mongodb(?:\+srv)?|redis)"
            r"://[^\s/@:]+:[^\s/@]+@[^\s]+"
        ),
        "high",
        "high",
    ),
)

_ASSIGNMENT_RE = re.compile(
    r"(?im)^\s*(?:export\s+)?[\"']?(?P<key>[A-Za-z_][A-Za-z0-9_.-]*)"
    r"[\"']?\s*(?:=|:)\s*(?P<value>[^\r\n]*)\r?$"
)
_SENSITIVE_KEY_RE = re.compile(
    r"(?i)(?:password|passwd|secret|api[-_ ]?key|access[-_ ]?key|token|"
    r"auth|credential|private[-_ ]?key|dsn|database[-_ ]?url)"
)


def _safe(value: object, ctx: ExecutionContext, *, max_chars: int = 256) -> str:
    return sanitize_diagnostic_text(value, ctx.diagnostics, max_chars=max_chars)


def _failure(
    ctx: ExecutionContext, code: ExitCode, kind: str, message: str
) -> CommandResult:
    return CommandResult(
        ctx.command_id,
        errors=(Cause(0, 0, code, kind),),
        message=message,
    )


def _placeholder(value: str) -> bool:
    cleaned = value.strip().strip("\"'").strip()
    if _PLACEHOLDER_RE.fullmatch(cleaned):
        return True
    lowered = cleaned.casefold()
    return (
        len(cleaned) <= 4
        or lowered in {"password", "secret", "token", "api_key", "apikey"}
        or (len(set(cleaned)) == 1 and len(cleaned) >= 3)
    )


def _entropy(value: str) -> float:
    if not value:
        return 0.0
    counts = Counter(value)
    length = len(value)
    return -sum(
        (count / length) * math.log2(count / length) for count in counts.values()
    )


def _line_location(text: str, offset: int) -> tuple[int, int]:
    line = text.count("\n", 0, offset) + 1
    line_start = text.rfind("\n", 0, offset) + 1
    return line, offset - line_start + 1


def _comment_line(text: str, offset: int) -> bool:
    start = text.rfind("\n", 0, offset) + 1
    return text[start:].lstrip().startswith(_COMMENT_PREFIXES)


def _recommendation(category: str) -> str:
    if category == "private-key":
        return "Remove the private key, rotate it, and use a protected secret store."
    if category == "database-credential":
        return "Remove embedded database credentials and rotate the account secret."
    if category == "cloud-credential":
        return "Revoke or rotate the cloud credential and use short-lived identity."
    if category == "git-token":
        return "Revoke the token and replace it with a scoped short-lived credential."
    return "Remove the hardcoded credential and load it from a protected secret store."


def _analyze_text(
    text: str, path: str, ctx: ExecutionContext
) -> list[dict[str, object]]:
    records: list[dict[str, object]] = []
    seen: set[tuple[str, int, int]] = set()

    def add(
        rule_id: str,
        category: str,
        match: re.Match[str],
        severity: str,
        confidence: str,
        *,
        placeholder: bool = False,
    ) -> None:
        if len(records) >= MAX_FINDINGS:
            return
        if _comment_line(text, match.start()):
            return
        line, column = _line_location(text, match.start())
        key = (rule_id, line, column)
        if key in seen:
            return
        seen.add(key)
        records.append(
            {
                "rule_id": "placeholder-credential" if placeholder else rule_id,
                "category": category,
                "file": _safe(path, ctx),
                "line": line,
                "column": column,
                "severity": "info" if placeholder else severity,
                "confidence": confidence,
                "status": "placeholder" if placeholder else "likely-credential",
                "recommendation": (
                    "Replace the placeholder before deployment."
                    if placeholder
                    else _recommendation(category)
                ),
            }
        )

    for rule_id, category, pattern, severity, confidence in _TOKEN_RULES:
        for match in pattern.finditer(text):
            add(rule_id, category, match, severity, confidence)

    for match in _ASSIGNMENT_RE.finditer(text):
        key_name = str(match.group("key"))
        if not _SENSITIVE_KEY_RE.search(key_name):
            continue
        raw_value = str(match.group("value")).strip()
        value = raw_value.split(" #", 1)[0].strip().strip("\"'").strip()
        if not value:
            continue
        category = "authentication-token"
        lowered = key_name.casefold()
        if "password" in lowered or "passwd" in lowered:
            category = "hardcoded-password"
            rule_id = "password-assignment"
        elif "database" in lowered or "dsn" in lowered:
            category = "database-credential"
            rule_id = "database-assignment"
        elif "key" in lowered or "secret" in lowered:
            category = "api-key-assignment"
            rule_id = "api-key-assignment"
        else:
            rule_id = "token-assignment"
        if _placeholder(value):
            add(rule_id, category, match, "low", "high", placeholder=True)
        elif len(value) >= 20 and _entropy(value) >= 3.5:
            add(
                "high-entropy-assignment",
                category,
                match,
                "medium",
                "medium",
            )
        else:
            add(rule_id, category, match, "high", "medium")
    return records


def _findings(records: list[dict[str, object]]) -> tuple[Finding, ...]:
    return tuple(
        Finding(
            str(record["rule_id"]),
            str(record["severity"]),
            str(record["file"]),
        )
        for record in records[:MAX_FINDINGS]
    )


def _summaries(
    records: list[dict[str, object]],
) -> tuple[dict[str, int], dict[str, int]]:
    severity = Counter(str(item["severity"]) for item in records)
    category = Counter(str(item["category"]) for item in records)
    return dict(sorted(severity.items())), dict(sorted(category.items()))


def _base_data(
    *,
    scope: str,
    records: list[dict[str, object]],
    files_scanned: int,
    skipped: list[dict[str, str]],
    complete: bool,
    limitations: list[str],
    changes: list[dict[str, str]] | None = None,
) -> dict[str, object]:
    severity, category = _summaries(records)
    affected = sorted({str(item["file"]) for item in records})
    recommendations = sorted({str(item["recommendation"]) for item in records})[
        :MAX_RECOMMENDATIONS
    ]
    data: dict[str, object] = {
        "scope": scope,
        "complete": complete,
        "findings": records[:MAX_FINDINGS],
        "finding_count": min(len(records), MAX_FINDINGS),
        "files_scanned": files_scanned,
        "affected_files": affected,
        "severity_counts": severity,
        "category_counts": category,
        "recommendations": recommendations,
        "skipped": skipped[:MAX_SKIPPED],
        "limitations": limitations[:MAX_SKIPPED],
        "exhaustive_detection": False,
    }
    if changes is not None:
        data["changes"] = changes[:MAX_SKIPPED]
    return data


def _analyze_traversal(
    ctx: ExecutionContext, traversal: TraversalResult
) -> dict[str, object]:
    records: list[dict[str, object]] = []
    skipped: list[dict[str, str]] = []
    files_scanned = 0
    complete = traversal.complete
    limitations = list(traversal.limitations)
    for item in traversal.skipped[:MAX_SKIPPED]:
        skipped.append({"path": _safe(item.rel_path, ctx), "reason": item.reason})
    for entry in traversal.entries:
        if entry.is_dir:
            continue
        ctx.budget.checkpoint()
        if entry.size > min(MAX_FILE_BYTES, ctx.budget.limits.input_bytes):
            skipped.append({"path": _safe(entry.rel_path, ctx), "reason": "oversized"})
            complete = False
            continue
        try:
            raw = read_traversed_file_bounded(entry, ctx, max_file_bytes=MAX_FILE_BYTES)
            if b"\x00" in raw:
                skipped.append({"path": _safe(entry.rel_path, ctx), "reason": "binary"})
                complete = False
                continue
            try:
                text = raw.decode("utf-8-sig")
            except UnicodeDecodeError:
                if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
                    text = raw.decode("utf-16")
                else:
                    skipped.append(
                        {"path": _safe(entry.rel_path, ctx), "reason": "encoding"}
                    )
                    complete = False
                    continue
            files_scanned += 1
            records.extend(_analyze_text(text, entry.rel_path, ctx))
        except (OSError, Refused, TraversalFailure, UnicodeError):
            skipped.append(
                {"path": _safe(entry.rel_path, ctx), "reason": "unavailable"}
            )
            complete = False
    if len(records) >= MAX_FINDINGS:
        limitations.append(
            "Finding limit reached; remaining matches were not retained."
        )
        complete = False
    return _base_data(
        scope="working-tree",
        records=records,
        files_scanned=files_scanned,
        skipped=skipped,
        complete=complete,
        limitations=limitations,
    )


def _run_scan_data(
    ctx: ExecutionContext,
    target: str,
    *,
    include: tuple[str, ...] = (),
    exclude: tuple[str, ...] = (),
) -> dict[str, object]:
    traversal = traverse_read_only(
        target,
        ctx,
        TraversalOptions(
            include=include,
            exclude=exclude,
            include_hidden=True,
            use_default_excludes=True,
            use_gitignore=True,
        ),
        require_directory=False,
    )
    return _analyze_traversal(ctx, traversal)


def _result(
    ctx: ExecutionContext,
    message: str,
    data: dict[str, object],
    *,
    errors: tuple[Cause, ...] = (),
) -> CommandResult:
    records = data.get("findings", [])
    findings = records if isinstance(records, list) else []
    return CommandResult(
        ctx.command_id,
        results=(Outcome(0, "secret-scan", "read"),),
        errors=errors,
        findings=_findings(findings),
        message=message,
        data=tuple(data.items()),
        limitations=tuple(str(item) for item in data.get("limitations", [])),
        skipped=tuple(
            (str(item.get("path", "[redacted]")), str(item.get("reason", "unknown")))
            for item in data.get("skipped", [])
            if isinstance(item, dict)
        ),
        summary_items=(
            ("Scope", str(data.get("scope", ""))),
            ("Findings", str(data.get("finding_count", 0))),
            ("Files scanned", str(data.get("files_scanned", 0))),
            ("Complete", str(data.get("complete", False))),
        ),
    )


def run_scan(
    ctx: ExecutionContext,
    target: str = ".",
    include: tuple[str, ...] = (),
    exclude: tuple[str, ...] = (),
    **_: object,
) -> CommandResult:
    try:
        data = _run_scan_data(ctx, target, include=include, exclude=exclude)
        return _result(
            ctx, "Secret scan complete; values and snippets were redacted.", data
        )
    except TraversalFailure as exc:
        return _failure(
            ctx,
            exc.code,
            exc.kind,
            "Secret scan could not access the authorized target safely.",
        )
    except (OSError, ValueError, Refused):
        return _failure(
            ctx,
            ExitCode.INPUT_ERROR,
            "scan-failed",
            "Secret scan could not be completed safely.",
        )
    except KeyboardInterrupt:
        return _failure(
            ctx,
            ExitCode.USER_INTERRUPTED,
            "interrupted",
            "Secret scan was interrupted.",
        )


def _git_command(
    ctx: ExecutionContext, repo: Path, args: tuple[str, ...], *, limit: int
) -> bytes:
    ctx.budget.checkpoint()
    executable = shutil.which("git")
    if not executable:
        raise ValueError("Git executable unavailable")
    executable_path = Path(executable).resolve()
    if executable_path.is_relative_to(ctx.root.resolve()):
        raise Refused("untrusted-git-executable")
    timeout = max(0.1, min(10.0, ctx.budget.limits.deadline_ms / 1000))
    env = {
        **os.environ,
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_TERMINAL_PROMPT": "0",
    }
    if os.name == "nt" and "SYSTEMROOT" in os.environ:
        env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
    process = subprocess.Popen(
        [str(executable_path), "-C", str(repo), *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        shell=False,
        env=env,
    )
    try:
        output, _ = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        process.communicate()
        raise Refused("deadline") from None
    if process.returncode != 0:
        raise ValueError("Git staged inspection failed")
    if len(output) > limit:
        raise Refused("child_bytes")
    ctx.budget.charge("child_bytes", len(output))
    return output


def _parse_staged_status(raw: bytes, ctx: ExecutionContext) -> list[dict[str, str]]:
    parts = raw.split(b"\x00")
    changes: list[dict[str, str]] = []
    index = 0
    while index < len(parts) - 1:
        status = parts[index].decode("ascii", "replace")
        index += 1
        if not status:
            continue
        if status[:1] in {"R", "C"}:
            if index + 1 >= len(parts):
                raise ValueError("Malformed staged status")
            old_path = parts[index].decode("utf-8", "replace")
            new_path = parts[index + 1].decode("utf-8", "replace")
            index += 2
            changes.append(
                {
                    "status": status,
                    "path": _safe(new_path, ctx),
                    "old_path": _safe(old_path, ctx),
                    "raw_path": new_path,
                }
            )
        else:
            if index >= len(parts):
                raise ValueError("Malformed staged status")
            path = parts[index].decode("utf-8", "replace")
            index += 1
            changes.append(
                {"status": status, "path": _safe(path, ctx), "raw_path": path}
            )
    return changes[:MAX_SKIPPED]


def run_staged(ctx: ExecutionContext, target: str = ".", **_: object) -> CommandResult:
    try:
        repo = git_engine.repository(ctx, target)
        raw_status = _git_command(
            ctx,
            repo,
            ("diff", "--cached", "--name-status", "-z", "--diff-filter=ACDMRTUXB"),
            limit=MAX_GIT_OUTPUT,
        )
        changes = _parse_staged_status(raw_status, ctx)
        records: list[dict[str, object]] = []
        skipped: list[dict[str, str]] = []
        files_scanned = 0
        complete = True
        for change in changes:
            status = str(change["status"])
            path = str(change["raw_path"])
            if status[:1] in {"D", "U"}:
                skipped.append(
                    {"path": str(change["path"]), "reason": "no-staged-blob"}
                )
                complete = complete and status[:1] == "D"
                continue
            try:
                raw = _git_command(
                    ctx,
                    repo,
                    ("show", "--format=", "--no-ext-diff", "--no-textconv", f":{path}"),
                    limit=MAX_GIT_BLOB_BYTES,
                )
                if not raw or b"\x00" in raw:
                    skipped.append({"path": str(change["path"]), "reason": "binary"})
                    complete = False
                    continue
                try:
                    text = raw.decode("utf-8-sig")
                except UnicodeDecodeError:
                    skipped.append({"path": str(change["path"]), "reason": "encoding"})
                    complete = False
                    continue
                files_scanned += 1
                records.extend(_analyze_text(text, path, ctx))
            except (OSError, Refused, ValueError):
                skipped.append({"path": str(change["path"]), "reason": "unavailable"})
                complete = False
        if len(records) >= MAX_FINDINGS:
            complete = False
        data = _base_data(
            scope="git-index-staged-content",
            records=records,
            files_scanned=files_scanned,
            skipped=skipped,
            complete=complete,
            limitations=[
                "Staged analysis reads Git index content and does not inspect "
                "working-tree content.",
                "Secret detection is heuristic and does not validate credentials.",
            ],
            changes=[
                {key: value for key, value in change.items() if key != "raw_path"}
                for change in changes
            ],
        )
        return _result(
            ctx, "Staged secret scan complete; values and snippets were redacted.", data
        )
    except Refused:
        return _failure(
            ctx,
            ExitCode.SAFETY_REFUSAL,
            "staged-limit",
            "Staged secret scan exceeded a safety bound.",
        )
    except (OSError, ValueError):
        return _failure(
            ctx,
            ExitCode.INPUT_ERROR,
            "staged-failed",
            "Staged secret scan could not be completed safely.",
        )
    except KeyboardInterrupt:
        return _failure(
            ctx,
            ExitCode.USER_INTERRUPTED,
            "interrupted",
            "Staged secret scan was interrupted.",
        )


def _export_report(
    ctx: ExecutionContext,
    target: str,
    data: dict[str, object],
    output: str,
) -> CommandResult:
    try:
        facts = validate_new_output(output, target, ctx)
        safe_output = _safe(str(facts.path), ctx)
        document = {
            "schema": "ustaad.secrets.report",
            "version": 1,
            "scope": data.get("scope"),
            "complete": data.get("complete", False),
            "exhaustive_detection": False,
            "findings": data.get("findings", []),
            "finding_count": data.get("finding_count", 0),
            "severity_counts": data.get("severity_counts", {}),
            "category_counts": data.get("category_counts", {}),
            "affected_files": data.get("affected_files", []),
            "skipped": data.get("skipped", []),
            "limitations": data.get("limitations", []),
            "recommendations": data.get("recommendations", []),
        }
        import json

        payload = (json.dumps(document, ensure_ascii=False, indent=2) + "\n").encode(
            "utf-8"
        )
        ctx.budget.charge("output_bytes", len(payload))
        if ctx.mode == Mode.PREVIEW:
            if facts.path.exists() or facts.path.is_symlink():
                raise Refused("collision")
            preview_data = dict(data)
            preview_data.update({"output": safe_output, "exported": False})
            return replace(
                _result(
                    ctx,
                    "Secret report export preview complete; no file was created.",
                    preview_data,
                ),
                preview=True,
                outputs=(safe_output,),
                notes=("Dry-run preview only. No file was created.",),
            )
        out_ctx = replace(ctx, root=scope_root(ctx, facts.path))
        permit = authorize(out_ctx, Plan(Effect.CREATE, facts.path))
        if permit is None:
            return _failure(
                ctx,
                ExitCode.SAFETY_REFUSAL,
                "output-authorization",
                "Report export is not authorized in this mode.",
            )
        created = create_new(permit, facts, payload, private=True, conflict="abort")
        if resolve_exit(created) != ExitCode.SUCCESS:
            return CommandResult(
                ctx.command_id,
                errors=created.errors,
                message="Secret report export failed its safe-write checks.",
            )
        exported_data = dict(data)
        exported_data.update({"output": safe_output, "exported": True})
        return replace(
            _result(
                ctx,
                "Secret report exported without exposing values.",
                exported_data,
            ),
            outputs=(safe_output,),
        )
    except Refused:
        return _failure(
            ctx,
            ExitCode.SAFETY_REFUSAL,
            "output-safety",
            "Report export was refused by output safety policy.",
        )
    except Exception:
        return _failure(
            ctx,
            ExitCode.INPUT_ERROR,
            "output-failed",
            "Secret report export could not be completed safely.",
        )


def run_report(
    ctx: ExecutionContext,
    target: str = ".",
    *,
    staged: bool = False,
    output: str | None = None,
    **options: object,
) -> CommandResult:
    result = (
        run_staged(ctx, target, **options)
        if staged
        else run_scan(ctx, target, **options)
    )
    if result.errors:
        return result
    data = dict(result.data)
    if output is None:
        return replace(
            result,
            message=(
                "Consolidated secret report generated; values and snippets were "
                "redacted."
            ),
        )
    return _export_report(ctx, target, data, output)
