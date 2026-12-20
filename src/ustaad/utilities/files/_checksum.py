"""Batch 06B safe streaming file checksum calculation and verification."""

from __future__ import annotations

from collections.abc import Sequence

from ustaad.core.contracts import (
    Cause,
    CommandResult,
    ExecutionContext,
    Finding,
    Outcome,
)
from ustaad.core.hashing import (
    DEFAULT_HASH_ALGORITHM,
    HashUsageError,
    StreamingHasher,
    algorithm_limitations,
    canonicalize_algorithm,
    hash_target_file,
    map_hash_exception,
    normalize_expected_digest,
)
from ustaad.core.protection import RedactionPolicy, sanitize_diagnostic_text
from ustaad.exit_codes import ExitCode


def _safe(value: str, policy: RedactionPolicy) -> str:
    return sanitize_diagnostic_text(value, policy)


def _fail(
    ctx: ExecutionContext,
    code: ExitCode,
    kind: str,
    message: str,
) -> CommandResult:
    return CommandResult(
        ctx.command_id,
        errors=(Cause(0, 0, code, kind),),
        message=_safe(message, ctx.diagnostics),
    )


def run_checksum_command(
    ctx: ExecutionContext | None,
    targets: Sequence[str],
    *,
    algorithm: str = DEFAULT_HASH_ALGORITHM,
    verify: str | None = None,
) -> CommandResult:
    """Calculate or verify checksums for one or more explicitly supplied files."""
    if ctx is None:
        raise PermissionError("filesystem execution context is required")

    try:
        if not targets:
            raise HashUsageError("At least one input file path is required.")
        canon_alg = canonicalize_algorithm(algorithm)
        # Validate runtime algorithm support before opening files.
        StreamingHasher(canon_alg)
        expected_norm: str | None = None
        if verify is not None:
            if len(targets) != 1:
                raise HashUsageError(
                    "Single expected-digest verification (--verify) supports "
                    "exactly one input file."
                )
            expected_norm = normalize_expected_digest(verify, canon_alg)
    except Exception as exc:
        code, kind, msg = map_hash_exception(exc, label="checksum request")
        return _fail(ctx, code, kind, msg)

    policy = ctx.diagnostics
    items: list[dict[str, object]] = []
    findings: list[Finding] = []
    causes: list[Cause] = []
    lines: list[str] = []

    completed_count = 0
    failed_count = 0
    matched_count = 0
    mismatch_count = 0
    total_bytes = 0
    budget_exhausted = False
    interrupted = False

    for idx, raw_target in enumerate(targets):
        safe_target = _safe(raw_target, policy)
        if budget_exhausted:
            failed_count += 1
            items.append(
                {
                    "target": safe_target,
                    "status": "unverified" if verify is not None else "failed",
                    "algorithm": canon_alg,
                    "digest": None,
                    "size_bytes": None,
                    "bytes_processed": 0,
                    "error_code": int(ExitCode.SAFETY_REFUSAL),
                    "error_kind": "skipped-after-budget-exhaustion",
                    "error": "Skipped after prior resource budget exhaustion.",
                }
            )
            lines.append(f"[SKIPPED] {safe_target} (budget exhausted)")
            continue

        try:
            ctx.budget.checkpoint()
            hres = hash_target_file(raw_target, ctx, canon_alg)
        except KeyboardInterrupt:
            interrupted = True
            failed_count += 1
            items.append(
                {
                    "target": safe_target,
                    "status": "interrupted",
                    "algorithm": canon_alg,
                    "digest": None,
                    "size_bytes": None,
                    "bytes_processed": 0,
                    "error_code": int(ExitCode.USER_INTERRUPTED),
                    "error_kind": "interrupted",
                    "error": "Checksum calculation interrupted by user.",
                }
            )
            lines.append(f"[INTERRUPTED] {safe_target}")
            break
        except Exception as exc:
            code, kind, err_msg = map_hash_exception(exc, label="input file")
            failed_count += 1
            safe_err = _safe(err_msg, policy)
            causes.append(Cause(1, idx, code, kind))
            if kind in {"input_bytes", "deadline"}:
                budget_exhausted = True
            items.append(
                {
                    "target": safe_target,
                    "status": "unverified" if verify is not None else "failed",
                    "algorithm": canon_alg,
                    "digest": None,
                    "size_bytes": None,
                    "bytes_processed": 0,
                    "error_code": int(code),
                    "error_kind": kind,
                    "error": safe_err,
                }
            )
            lines.append(f"[FAILED] {safe_target}: {safe_err}")
            continue

        completed_count += 1
        total_bytes += hres.bytes_processed
        status_val = "ok"
        if expected_norm is not None:
            if hres.digest == expected_norm:
                status_val = "match"
                matched_count += 1
                lines.append(f"[MATCH] {hres.digest}  {safe_target}")
            else:
                status_val = "mismatch"
                mismatch_count += 1
                findings.append(
                    Finding(
                        kind="checksum-mismatch",
                        severity="error",
                        item=safe_target,
                        code=ExitCode.VALIDATION_FAILURE,
                    )
                )
                lines.append(f"[MISMATCH] {hres.digest}  {safe_target}")
        else:
            lines.append(f"{hres.digest}  {safe_target}")

        items.append(
            {
                "target": safe_target,
                "status": status_val,
                "algorithm": canon_alg,
                "digest": hres.digest,
                "size_bytes": hres.logical_size,
                "bytes_processed": hres.bytes_processed,
            }
        )

    complete = failed_count == 0 and not interrupted
    outcomes: tuple[Outcome, ...] = (
        (
            Outcome(
                0,
                "checksum",
                "read",
                ("inspected",) if complete else ("partial",),
            ),
        )
        if completed_count > 0
        else ()
    )

    limitations = algorithm_limitations(canon_alg)
    verified_result: bool | None = None
    if verify is not None:
        if mismatch_count > 0:
            verified_result = False
        elif matched_count == 1 and complete:
            verified_result = True

    if interrupted:
        msg = "Checksum calculation interrupted by user."
    elif causes and completed_count > 0:
        msg = (
            f"Checksum calculation partially completed "
            f"({completed_count} succeeded, {failed_count} failed)."
        )
    elif causes:
        msg = str(items[0].get("error", "Checksum calculation failed."))
    elif mismatch_count > 0:
        msg = "Checksum verification failed: digest mismatch."
    elif verified_result is True:
        msg = "Checksum verification passed."
    else:
        msg = "Checksum calculation complete."

    summary: list[tuple[str, str]] = [
        ("Algorithm", canon_alg),
        ("Files", str(len(targets))),
        ("Completed", str(completed_count)),
        ("Failed", str(failed_count)),
        ("Bytes processed", str(total_bytes)),
        ("Complete", str(complete)),
    ]
    if verify is not None:
        verify_label = (
            "Match"
            if verified_result is True
            else ("Mismatch" if verified_result is False else "Unverified")
        )
        summary.insert(2, ("Verification", verify_label))

    data: tuple[tuple[str, object], ...] = (
        ("algorithm", canon_alg),
        ("verify_requested", verify is not None),
        ("expected_digest", expected_norm),
        ("verified", verified_result),
        ("files_requested", len(targets)),
        ("completed_count", completed_count),
        ("failed_count", failed_count),
        ("matched_count", matched_count),
        ("mismatch_count", mismatch_count),
        ("total_bytes_processed", total_bytes),
        ("complete", complete),
        ("items", items),
    )

    sections: tuple[tuple[str, tuple[str, ...]], ...] = (
        (("CHECKSUMS", tuple(lines)),) if lines else ()
    )
    return CommandResult(
        ctx.command_id,
        results=outcomes,
        errors=tuple(causes),
        findings=tuple(findings),
        limitations=limitations,
        interrupted=interrupted,
        message=msg,
        summary_items=tuple(summary),
        sections=sections,
        data=data,
    )
