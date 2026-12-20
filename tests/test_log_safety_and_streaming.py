"""Comprehensive safety, incremental streaming, limit, export, and redaction tests."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import sys
from importlib import import_module
from pathlib import Path
from typing import IO, Any, BinaryIO, cast

import pytest
from typer.testing import CliRunner

from ustaad.cli import app, compose, execute_command
from ustaad.commands.logs import (
    LOG_ANALYZE,
    LOG_ERRORS,
    LOG_FILTER,
    LOG_SEARCH,
    LOG_STATS,
)
from ustaad.core import Mode
from ustaad.core.contracts import ExecutionContext
from ustaad.core.limits import Budget, Limits
from ustaad.core.protection import RedactionPolicy
from ustaad.core.reporting import envelope
from ustaad.exit_codes import ExitCode
from ustaad.presentation.results import render_result_text
from ustaad.utilities.logs import (
    DEFAULT_PREVIEW_LIMIT,
    LogFormat,
    LogLimitError,
    SearchLine,
    analyze_log,
    extract_errors,
    filter_log,
    search_log,
    statistics_log,
)
from ustaad.utilities.text import build_read_grants, build_write_execution
from ustaad.utilities.text._common import (
    UTF8_BOM,
    TextCommandFailure,
    stream_utf8_lines,
)


class _BoundedBinaryReader(io.RawIOBase):
    """Stream wrapper rejecting unbounded read() calls and tracking read sizes."""

    def __init__(self, payload: bytes, *, chunk_cap: int) -> None:
        self._buf = io.BytesIO(payload)
        self._cap = chunk_cap
        self.read_sizes: list[int] = []

    def readable(self) -> bool:
        return True

    def read(self, size: int | None = -1) -> bytes:
        if size is None or size < 0 or size > self._cap:
            raise AssertionError(f"Unbounded or oversized read requested: {size}")
        data = self._buf.read(size)
        if data:
            self.read_sizes.append(len(data))
        return data


def test_incremental_reader_rejects_unbounded_reads_and_handles_boundaries() -> None:
    # Split 3-byte UTF-8 BOM, 4-byte emoji, and \r\n right across 5-byte chunks!
    raw_text = "2026-12-15T10:00:00Z INFO 🚀 café\r\n2026-12-15T10:01:00Z WARN tail"
    raw = UTF8_BOM + raw_text.encode("utf-8")
    stream = _BoundedBinaryReader(raw, chunk_cap=5)
    meta: dict[str, object] = {}
    pairs = list(
        stream_utf8_lines(
            cast(BinaryIO, stream),
            chunk_size=5,
            max_line_bytes=256,
            meta_out=meta,
        )
    )
    assert all(0 < sz <= 5 for sz in stream.read_sizes)
    assert len(stream.read_sizes) > 10
    assert meta["has_bom"] is True
    assert meta["encoding"] == "utf-8-bom"
    assert meta["file_size"] == len(raw)
    assert pairs == [
        ("2026-12-15T10:00:00Z INFO 🚀 café", "\r\n"),
        ("2026-12-15T10:01:00Z WARN tail", ""),
    ]

    # Standalone trailing '\r' and truncated UTF-8 at EOF
    cr_stream = _BoundedBinaryReader(b"line1\r\r\nline2\r", chunk_cap=4)
    cr_pairs = list(
        stream_utf8_lines(cast(BinaryIO, cr_stream), chunk_size=4, max_line_bytes=64)
    )
    assert cr_pairs == [("line1", "\r"), ("", "\r\n"), ("line2", "\r")]

    trunc_utf8 = _BoundedBinaryReader(b"ok\n\xe2\x82", chunk_cap=4)
    with pytest.raises(TextCommandFailure) as utf_exc:
        list(
            stream_utf8_lines(
                cast(BinaryIO, trunc_utf8), chunk_size=4, max_line_bytes=64
            )
        )
    assert utf_exc.value.kind == "invalid-encoding"
    assert "not valid UTF-8" in utf_exc.value.message

    # Early physical line-limit abort WITHOUT reading entire giant stream
    huge_line = b"A" * 1024 + b"\nremainder"
    capped_stream = _BoundedBinaryReader(huge_line, chunk_cap=16)
    with pytest.raises(TextCommandFailure) as line_exc:
        list(
            stream_utf8_lines(
                cast(BinaryIO, capped_stream), chunk_size=16, max_line_bytes=32
            )
        )
    assert line_exc.value.kind == "limit-exceeded"
    assert "line byte limit" in line_exc.value.message
    assert sum(capped_stream.read_sizes) <= 48

    # Streaming engines consume the bounded BinaryIO reader directly in one pass
    multi = (
        b"2026-12-15T10:00:00Z INFO Boot\n"
        b"2026-12-15T10:01:00Z ERROR DB fail\n"
        b"2026-12-15T10:02:00Z WARN Disk\n"
    )
    ana = analyze_log(
        "stream.log",
        stream=cast(BinaryIO, _BoundedBinaryReader(multi, chunk_cap=65536)),
    )
    assert ana["logical_entries"] == 3
    srch = search_log(
        "stream.log",
        "DB fail",
        context=1,
        stream=cast(BinaryIO, _BoundedBinaryReader(multi, chunk_cap=65536)),
    )
    assert srch["matched"] == 1
    assert [
        (m.line_number, m.is_match)
        for m in cast(tuple[SearchLine, ...], srch["matches"])
    ] == [
        (1, False),
        (2, True),
        (3, False),
    ]


def test_export_completeness_over_10000_entries_bom_and_budget_refusal(
    tmp_path: Path,
) -> None:
    # 10,500 short lines (~367 KiB total, well inside 4 MiB default output_bytes)
    src = tmp_path / "ten_thousand.log"
    rows = [f"2026-12-15T10:00:00Z ERROR E{i:05d}\r\n" for i in range(10_500)]
    src.write_bytes(UTF8_BOM + "".join(rows).encode("utf-8"))
    src_sha = hashlib.sha256(src.read_bytes()).hexdigest()

    # 1. Preview returns bounded 100 entries while reporting accurate matched=10500
    prev = extract_errors(src, is_export=False)
    assert prev["matched"] == 10_500
    assert prev["returned"] == DEFAULT_PREVIEW_LIMIT
    assert prev["truncated"] is True

    # 2. Direct CLI default export (no --limit) exports ALL 10,500 entries cleanly!
    runner = CliRunner()
    out_all = tmp_path / "all_10500.log"
    res_all = runner.invoke(
        app,
        ["logs", "errors", str(src), "-o", str(out_all), "--format", "json"],
    )
    assert res_all.exit_code == int(ExitCode.SUCCESS)
    env = json.loads(res_all.stdout)
    assert env["data"]["matched"] == 10_500
    assert env["data"]["exported"] == 10_500
    assert env["data"]["returned"] == DEFAULT_PREVIEW_LIMIT
    assert env["data"]["truncated"] is False
    out_raw = out_all.read_bytes()
    assert out_raw.startswith(UTF8_BOM)
    assert b"\r\n" in out_raw
    assert len(out_raw.splitlines()) == 10_500

    # 3. Filter default export also exports all 10,500 entries cleanly
    out_flt = tmp_path / "flt_10500.log"
    req_ctx = ExecutionContext(
        "logs.filter",
        tmp_path,
        tmp_path,
        Mode.EXECUTE,
        build_write_execution(str(src), str(out_flt), dry_run=False, cwd=tmp_path)[1],
    )
    flt_res = LOG_FILTER.invoke(
        req_ctx,
        {
            "input": str(src),
            "levels": ("ERROR",),
            "output_path": str(out_flt),
            "dry_run": False,
        },
    )
    assert flt_res.results[0].state == "committed"
    assert len(out_flt.read_bytes().splitlines()) == 10_500

    # 4. Dry-run export reports exact byte count (with BOM) and creates NO files
    dry_out = tmp_path / "dry_10500.log"
    dry_mode, dry_grants = build_write_execution(
        str(src), str(dry_out), dry_run=True, cwd=tmp_path
    )
    dry_ctx = ExecutionContext("logs.errors", tmp_path, tmp_path, dry_mode, dry_grants)
    dry_res = LOG_ERRORS.invoke(
        dry_ctx,
        {"input": str(src), "output_path": str(dry_out), "dry_run": True},
    )
    assert dry_res.preview is True
    assert not dry_out.exists()
    assert dict(dry_res.data)["export_bytes"] == len(out_raw)

    # 5. Explicit --limit 0 writes 0 bytes (even when source has BOM) and counts 10500
    zero_out = tmp_path / "zero.log"
    z_mode, z_grants = build_write_execution(
        str(src), str(zero_out), dry_run=False, cwd=tmp_path
    )
    z_res = LOG_ERRORS.invoke(
        ExecutionContext("logs.errors", tmp_path, tmp_path, z_mode, z_grants),
        {"input": str(src), "limit": 0, "output_path": str(zero_out)},
    )
    assert dict(z_res.data)["matched"] == 10_500
    assert dict(z_res.data)["exported"] == 0
    assert zero_out.read_bytes() == b""

    # 6. Output budget exhaustion refuses AND cleans up incomplete output file!
    tiny_out = tmp_path / "tight_budget.log"
    b_mode, b_grants = build_write_execution(
        str(src), str(tiny_out), dry_run=False, cwd=tmp_path
    )
    tight_ctx = ExecutionContext(
        "logs.errors",
        tmp_path,
        tmp_path,
        b_mode,
        b_grants,
        Budget(Limits(output_bytes=500)),
    )
    tight_res = LOG_ERRORS.invoke(
        tight_ctx,
        {"input": str(src), "output_path": str(tiny_out)},
    )
    assert tight_res.errors[0].code == ExitCode.SAFETY_REFUSAL
    assert not tiny_out.exists()

    # Dry-run also refuses output budget exhaustion
    dry_tight_ctx = ExecutionContext(
        "logs.errors",
        tmp_path,
        tmp_path,
        dry_mode,
        dry_grants,
        Budget(Limits(output_bytes=500)),
    )
    dry_tight_res = LOG_ERRORS.invoke(
        dry_tight_ctx,
        {"input": str(src), "output_path": str(dry_out), "dry_run": True},
    )
    assert dry_tight_res.errors[0].code == ExitCode.SAFETY_REFUSAL
    assert hashlib.sha256(src.read_bytes()).hexdigest() == src_sha


def test_shared_path_safety_symlinks_junctions_hardlinks_and_mutation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = tmp_path / "app.log"
    log.write_text("2026-12-15T10:00:00Z ERROR Fail 1\n", encoding="utf-8")

    # 1. Protected path (.git) refused at execution boundary (exit 4)
    git_dir = tmp_path / ".git"
    git_dir.mkdir()
    git_cfg = git_dir / "config"
    git_cfg.write_text("ERROR secret\n", encoding="utf-8")
    _, protected_code = execute_command(
        compose(),
        "logs.analyze",
        {"input": str(git_cfg)},
        cwd=tmp_path,
        root=tmp_path,
        mode=Mode.INSPECT,
        grants=build_read_grants((str(git_cfg),), tmp_path),
    )
    assert protected_code == ExitCode.SAFETY_REFUSAL

    # Protected output refused (exit 4)
    prot_out = git_dir / "out.log"
    p_mode, p_grants = build_write_execution(
        str(log), str(prot_out), dry_run=False, cwd=tmp_path
    )
    _, prot_out_code = execute_command(
        compose(),
        "logs.errors",
        {"input": str(log), "output_path": str(prot_out)},
        cwd=tmp_path,
        root=tmp_path,
        mode=p_mode,
        grants=p_grants,
    )
    assert prot_out_code == ExitCode.SAFETY_REFUSAL
    assert not prot_out.exists()

    # Reserved filename & unsafe path control characters refused (exit 4)
    _, res_code = execute_command(
        compose(),
        "logs.analyze",
        {"input": "CON"},
        cwd=tmp_path,
        root=tmp_path,
        mode=Mode.INSPECT,
        grants=build_read_grants(("CON",), tmp_path),
    )
    assert res_code == ExitCode.SAFETY_REFUSAL

    _, nul_code = execute_command(
        compose(),
        "logs.analyze",
        {"input": "bad\x00.log"},
        cwd=tmp_path,
        root=tmp_path,
        mode=Mode.INSPECT,
        grants=build_read_grants((str(log),), tmp_path),
    )
    assert nul_code == ExitCode.SAFETY_REFUSAL

    # 2. Hardlink input (st_nlink > 1) and source/output hardlink alias refused
    hard = tmp_path / "hardlink.log"
    os.link(log, hard)
    try:
        _, hard_code = execute_command(
            compose(),
            "logs.analyze",
            {"input": str(hard)},
            cwd=tmp_path,
            root=tmp_path,
            mode=Mode.INSPECT,
            grants=build_read_grants((str(hard),), tmp_path),
        )
        assert hard_code == ExitCode.SAFETY_REFUSAL

        h_mode, h_grants = build_write_execution(
            str(log), str(hard), dry_run=False, cwd=tmp_path
        )
        _, alias_code = execute_command(
            compose(),
            "logs.errors",
            {"input": str(log), "output_path": str(hard)},
            cwd=tmp_path,
            root=tmp_path,
            mode=h_mode,
            grants=h_grants,
        )
        assert alias_code == ExitCode.SAFETY_REFUSAL
    finally:
        hard.unlink()

    # 3. Windows junction parent directory refused
    if sys.platform == "win32":
        target_dir = tmp_path / "real_dir"
        target_dir.mkdir()
        (target_dir / "inner.log").write_text("ERROR x\n", encoding="utf-8")
        junc = tmp_path / "junc_dir"
        try:
            import_module("_winapi").CreateJunction(str(target_dir), str(junc))
            _, j_code = execute_command(
                compose(),
                "logs.stats",
                {"input": str(junc / "inner.log")},
                cwd=tmp_path,
                root=tmp_path,
                mode=Mode.INSPECT,
                grants=build_read_grants((str(junc / "inner.log"),), tmp_path),
            )
            assert j_code == ExitCode.SAFETY_REFUSAL
        except PermissionError:
            pass

    # 4. Symlink input / output refused when symlink creation available
    sym = tmp_path / "sym.log"
    try:
        sym.symlink_to(log)
    except OSError:
        sym = None
    if sym is not None:
        _, sym_in_code = execute_command(
            compose(),
            "logs.search",
            {"input": str(sym), "query": "Fail"},
            cwd=tmp_path,
            root=tmp_path,
            mode=Mode.INSPECT,
            grants=build_read_grants((str(sym),), tmp_path),
        )
        assert sym_in_code == ExitCode.SAFETY_REFUSAL

    # 5. Mid-read & mid-export input mutation detected and refused with cleanup
    mut_src = tmp_path / "mutating.log"
    mut_src.write_text("2026-12-15T10:00:00Z ERROR initial\n", encoding="utf-8")
    orig_open = Path.open

    def _mutating_open(self: Path, *args: Any, **kwargs: Any) -> IO[Any]:
        f = cast(IO[Any], orig_open(self, *args, **kwargs))
        if self == mut_src and "r" in str(args[0] if args else "r"):
            # Grow file after lstat snapshot so post-read lstat detects mutation!
            with orig_open(self, "ab") as appender:
                appender.write(b"2026-12-15T10:01:00Z ERROR mutated\n")
        return f

    monkeypatch.setattr(Path, "open", _mutating_open)
    _, mut_read_code = execute_command(
        compose(),
        "logs.analyze",
        {"input": str(mut_src)},
        cwd=tmp_path,
        root=tmp_path,
        mode=Mode.INSPECT,
        grants=build_read_grants((str(mut_src),), tmp_path),
    )
    assert mut_read_code == ExitCode.SAFETY_REFUSAL

    mut_out = tmp_path / "mut_export.log"
    me_mode, me_grants = build_write_execution(
        str(mut_src), str(mut_out), dry_run=False, cwd=tmp_path
    )
    _, mut_exp_code = execute_command(
        compose(),
        "logs.errors",
        {"input": str(mut_src), "output_path": str(mut_out)},
        cwd=tmp_path,
        root=tmp_path,
        mode=me_mode,
        grants=me_grants,
    )
    assert mut_exp_code == ExitCode.SAFETY_REFUSAL
    assert not mut_out.exists()


def test_resource_bounds_cancellation_and_redaction(tmp_path: Path) -> None:
    # 1. Multiline byte & physical-line bounds enforced cleanly
    multi_lines = tmp_path / "deep_stack.log"
    multi_lines.write_text(
        "2026-12-15T10:00:00Z ERROR Head\n" + "  at frame()\n" * 6,
        encoding="utf-8",
    )
    with pytest.raises(LogLimitError, match="physical line bound"):
        analyze_log(multi_lines, max_entry_lines=4)
    with pytest.raises(LogLimitError, match="byte limit"):
        search_log(multi_lines, "Head", max_entry_bytes=40)

    # 2. Detection byte cap, time-bucket cap, unique export cap, preview byte cap
    detect_src = tmp_path / "detect.log"
    detect_src.write_text(
        "2026-12-15T10:00:00Z INFO Line one\n2026-12-15T11:00:00Z ERROR E1\n"
        "2026-12-15T12:00:00Z ERROR E2\n2026-12-15T13:00:00Z ERROR E3\n",
        encoding="utf-8",
    )
    with pytest.raises(LogLimitError, match="Time bucket count"):
        statistics_log(detect_src, group_by="hour", max_buckets=2)

    with pytest.raises(LogLimitError, match="Unique error signatures"):
        extract_errors(detect_src, unique=True, is_export=True, max_signatures=2)

    with pytest.raises(LogLimitError, match="Unique error signatures"):
        extract_errors(detect_src, unique=True, is_export=False, max_signatures=2)

    prev_bytes = extract_errors(detect_src, max_preview_bytes=3)
    assert prev_bytes["preview_bytes_truncated"] is True
    assert prev_bytes["matched"] == 3

    flt_bytes = filter_log(detect_src, levels=("ERROR",), max_preview_bytes=3)
    assert flt_bytes["preview_bytes_truncated"] is True

    srch_bytes = search_log(detect_src, "ERROR", max_preview_bytes=30)
    assert srch_bytes["preview_bytes_truncated"] is True

    # 3. Budget cancel & deadline during execution + clean export cleanup
    cancel_budget = Budget()
    cancel_budget.cancel.set()
    cancel_out = tmp_path / "cancelled.log"
    c_mode, c_grants = build_write_execution(
        str(detect_src), str(cancel_out), dry_run=False, cwd=tmp_path
    )
    with contextlib.suppress(KeyboardInterrupt):
        LOG_ERRORS.invoke(
            ExecutionContext(
                "logs.errors", tmp_path, tmp_path, c_mode, c_grants, cancel_budget
            ),
            {"input": str(detect_src), "output_path": str(cancel_out)},
        )
    assert not cancel_out.exists()

    # Trigger via execute_command using Budget deadline_ms=1 expired
    exp_budget = Budget(Limits(deadline_ms=1))
    exp_budget.started -= 5.0
    res_dead, dead_code = execute_command(
        compose(),
        "logs.analyze",
        {"input": str(detect_src)},
        cwd=tmp_path,
        root=tmp_path,
        mode=Mode.INSPECT,
        grants=build_read_grants((str(detect_src),), tmp_path),
    )
    assert dead_code == ExitCode.SUCCESS and res_dead is not None
    dead_ctx = ExecutionContext(
        "logs.analyze",
        tmp_path,
        tmp_path,
        Mode.INSPECT,
        build_read_grants((str(detect_src),), tmp_path),
        exp_budget,
    )
    dead_res = LOG_ANALYZE.handler({"input": str(detect_src)}, dead_ctx)
    assert dead_res.errors[0].code == ExitCode.SAFETY_REFUSAL

    # 4. Redact displayed previews/signatures/JSON while keeping raw exports intact
    sec_log = tmp_path / "secrets.log"
    sec_log.write_text(
        "2026-12-15T10:00:00Z ERROR Auth failed Authorization: Bearer sk_secret_123 "
        "password=myPass99 https://user:secret@host/path CUSTOM_SECRET_XYZ\n",
        encoding="utf-8",
    )
    raw_out = tmp_path / "raw_export.log"
    policy = RedactionPolicy(secrets=("CUSTOM_SECRET_XYZ",))
    e_mode, e_grants = build_write_execution(
        str(sec_log), str(raw_out), dry_run=False, cwd=tmp_path
    )
    sec_ctx = ExecutionContext(
        "logs.errors",
        tmp_path,
        tmp_path,
        e_mode,
        e_grants,
        diagnostics=policy,
    )
    sec_res = LOG_ERRORS.invoke(
        sec_ctx,
        {"input": str(sec_log), "output_path": str(raw_out)},
    )
    rendered = render_result_text(sec_res)
    env = envelope(sec_res)
    for leak in ("sk_secret_123", "myPass99", "user:secret", "CUSTOM_SECRET_XYZ"):
        assert leak not in rendered
        assert leak not in json.dumps(env)
        # Raw exported file keeps original sensitive log intact!
        assert leak in raw_out.read_text(encoding="utf-8")

    # Analyze & Search also redact displayed signatures and matches
    ana_res = LOG_ANALYZE.invoke(
        ExecutionContext(
            "logs.analyze",
            tmp_path,
            tmp_path,
            Mode.INSPECT,
            build_read_grants((str(sec_log),), tmp_path),
            diagnostics=policy,
        ),
        {"input": str(sec_log)},
    )
    assert "sk_secret_123" not in render_result_text(ana_res)
    assert "CUSTOM_SECRET_XYZ" not in render_result_text(ana_res)

    srch_res = LOG_SEARCH.invoke(
        ExecutionContext(
            "logs.search",
            tmp_path,
            tmp_path,
            Mode.INSPECT,
            build_read_grants((str(sec_log),), tmp_path),
            diagnostics=policy,
        ),
        {"input": str(sec_log), "query": "Auth"},
    )
    assert "sk_secret_123" not in render_result_text(srch_res)
    assert "CUSTOM_SECRET_XYZ" not in render_result_text(srch_res)
    assert LOG_STATS.id == "logs.stats"

    # Mixed format + malformed + unrecognized + naive/aware analyze findings + filter tz
    mix_log = tmp_path / "mixed_findings.log"
    mix_log.write_text(
        "2026-12-15T10:00:00Z ERROR Err1\n"
        "2026-12-15 11:00:00 WARN Naive\n"
        "not a timestamped entry\n"
        "plain line without ts\n",
        encoding="utf-8",
    )
    mix_ana = LOG_ANALYZE.invoke(
        ExecutionContext(
            "logs.analyze",
            tmp_path,
            tmp_path,
            Mode.INSPECT,
            build_read_grants((str(mix_log),), tmp_path),
        ),
        {"input": str(mix_log), "format": LogFormat.TIMESTAMPED},
    )
    mix_txt = render_result_text(mix_ana)
    assert "FINDINGS" in mix_txt
    assert "Mixed timezone-aware and naive timestamps" in mix_txt

    # Filter with mismatched naive/aware entry timestamps excludes mismatched gracefully
    mix_flt = filter_log(
        mix_log,
        fmt=LogFormat.TIMESTAMPED,
        since="2026-12-15T09:00:00Z",
        until="2026-12-15T12:00:00Z",
    )
    assert mix_flt["timestamp_excluded"] == 3  # naive line + 2 missing-ts lines

    # _run error mapping branches: query > 4096 (limit) & bad UTF-8 (input error)
    bad_enc = tmp_path / "bad_enc.log"
    bad_enc.write_bytes(b"\xff\xfe\xfd")
    bad_res = LOG_ANALYZE.invoke(
        ExecutionContext(
            "logs.analyze",
            tmp_path,
            tmp_path,
            Mode.INSPECT,
            build_read_grants((str(bad_enc),), tmp_path),
        ),
        {"input": str(bad_enc)},
    )
    assert bad_res.errors[0].code == ExitCode.INPUT_ERROR

    q_too_long = LOG_SEARCH.invoke(
        ExecutionContext(
            "logs.search",
            tmp_path,
            tmp_path,
            Mode.INSPECT,
            build_read_grants((str(mix_log),), tmp_path),
        ),
        {"input": str(mix_log), "query": "a" * 4097},
    )
    assert q_too_long.errors[0].code == ExitCode.SAFETY_REFUSAL


def test_cli_routes_truncation_warnings_and_engine_edge_branches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = tmp_path / "cli_routes.log"
    log.write_text(
        "2026-12-15 10:00:00 ERROR First long failure payload alpha\n"
        "2026-12-15 11:00:00 ERROR Second failure payload beta\n"
        "2026-12-15 11:05:00 INFO Context tail line\n"
        "\n",
        encoding="utf-8",
    )

    runner = CliRunner()
    assert runner.invoke(app, ["logs", "errors", str(log)]).exit_code == 0
    assert runner.invoke(
        app, ["logs", "errors", str(log), "--dry-run"]
    ).exit_code == int(ExitCode.USAGE_ERROR)
    assert (
        runner.invoke(app, ["logs", "filter", str(log), "--level", "ERROR"]).exit_code
        == 0
    )
    assert (
        runner.invoke(
            app,
            ["logs", "stats", str(log), "--group-by", "day", "--format", "json"],
        ).exit_code
        == 0
    )
    assert (
        runner.invoke(
            app, ["logs", "search", str(log), "failure", "--level", "ERROR"]
        ).exit_code
        == 0
    )
    for bad_argv in (
        ["logs", "filter", str(log)],
        ["logs", "filter", str(log), "--level", "BOGUS"],
        ["logs", "filter", str(log), "--level", "ERROR", "--dry-run"],
        [
            "logs",
            "filter",
            str(log),
            "--since",
            "2026-12-15T12:00:00Z",
            "--until",
            "2026-12-15T10:00:00Z",
        ],
        ["logs", "stats", str(log), "--group-by", "week"],
        ["logs", "search", str(log), "x", "--level", "BAD"],
    ):
        assert runner.invoke(app, bad_argv).exit_code == int(ExitCode.USAGE_ERROR)

    # Aggregation exhaustion raises explicit SAFETY_REFUSAL via commands/logs.py
    ana_w = LOG_ANALYZE.invoke(
        ExecutionContext(
            "logs.analyze",
            tmp_path,
            tmp_path,
            Mode.INSPECT,
            build_read_grants((str(log),), tmp_path),
        ),
        {"input": str(log), "max_signatures": 1},
    )
    assert ana_w.errors[0].code == ExitCode.SAFETY_REFUSAL
    assert ana_w.message is not None and "maximum bound" in ana_w.message

    err_w = LOG_ERRORS.invoke(
        ExecutionContext(
            "logs.errors",
            tmp_path,
            tmp_path,
            Mode.INSPECT,
            build_read_grants((str(log),), tmp_path),
        ),
        {"input": str(log), "max_preview_bytes": 15},
    )
    assert "Displayed preview truncated at retained byte budget." in err_w.warnings
    assert "Completed with warnings." in render_result_text(err_w)

    st_w = LOG_STATS.invoke(
        ExecutionContext(
            "logs.stats",
            tmp_path,
            tmp_path,
            Mode.INSPECT,
            build_read_grants((str(log),), tmp_path),
        ),
        {"input": str(log), "group_by": "hour", "max_buckets": 1},
    )
    assert st_w.errors[0].code == ExitCode.SAFETY_REFUSAL
    assert st_w.message is not None and "maximum bound" in st_w.message

    # Engine edge branches: detect byte cap, unique preview bytes cap, search caps
    big_detect = tmp_path / "big_detect.log"
    big_detect.write_text(
        "\n\n2026-12-15T10:00:00Z ERROR " + "x" * 100 + "\nERROR " + "y" * 100 + "\n",
        encoding="utf-8",
    )
    ana_byte_cap = analyze_log(big_detect, max_detect_bytes=20)
    assert ana_byte_cap["logical_entries"] == 4

    uniq_byte_cap = extract_errors(
        log, fmt=LogFormat.TIMESTAMPED, unique=True, max_preview_bytes=10
    )
    assert uniq_byte_cap["preview_bytes_truncated"] is True

    srch_before_cap = search_log(log, "Context tail", context=2, max_preview_bytes=20)
    assert srch_before_cap["preview_bytes_truncated"] is True

    srch_after_cap = search_log(log, "Second failure", context=2, max_preview_bytes=25)
    assert srch_after_cap["preview_bytes_truncated"] is True

    # stream_utf8_lines enforces max_input_bytes dynamically on custom stream growth
    grown_stream = _BoundedBinaryReader(b"line1\nline2\nline3\n", chunk_cap=6)
    with pytest.raises(TextCommandFailure) as size_exc:
        list(
            stream_utf8_lines(
                cast(BinaryIO, grown_stream),
                chunk_size=6,
                max_input_bytes=10,
                max_line_bytes=64,
            )
        )
    assert size_exc.value.kind == "limit-exceeded"

    # Non-writable / missing input error via LOG_STATS handler
    miss_res = LOG_STATS.invoke(
        ExecutionContext(
            "logs.stats",
            tmp_path,
            tmp_path,
            Mode.INSPECT,
            build_read_grants((str(tmp_path / "missing.log"),), tmp_path),
        ),
        {"input": str(tmp_path / "missing.log")},
    )
    assert miss_res.errors[0].code == ExitCode.INPUT_ERROR


def test_command_contract_branches_http_status_hunks_and_unique_json(
    tmp_path: Path,
) -> None:
    # HTTP access log + --unique + distant search hunks + CLI/handler error branches
    acc = tmp_path / "web.log"
    acc.write_text(
        '127.0.0.1 - - [15/Dec/2026:10:00:00 +0000] "GET /a HTTP/1.1" 200 10\n'
        '127.0.0.1 - - [15/Dec/2026:10:01:00 +0000] "GET /b HTTP/1.1" 502 10\n',
        encoding="utf-8",
    )
    ana_acc = LOG_ANALYZE.invoke(
        ExecutionContext(
            "logs.analyze",
            tmp_path,
            tmp_path,
            Mode.INSPECT,
            build_read_grants((str(acc),), tmp_path),
        ),
        {"input": str(acc)},
    )
    assert "HTTP STATUS" in render_result_text(ana_acc)

    # Search with two separated matches renders hunk delimiter "--"
    hunk_log = tmp_path / "hunks.log"
    hunk_log.write_text(
        "ERROR one\nINFO a\nINFO b\nINFO c\nINFO d\nERROR one\n",
        encoding="utf-8",
    )
    srch_hunks = LOG_SEARCH.invoke(
        ExecutionContext(
            "logs.search",
            tmp_path,
            tmp_path,
            Mode.INSPECT,
            build_read_grants((str(hunk_log),), tmp_path),
        ),
        {"input": str(hunk_log), "query": "ERROR", "context": 1},
    )
    assert "  --" in render_result_text(srch_hunks)

    # Unique errors renders ENTRIES with (2x) suffix & JSON unique_occurrences
    err_uniq = LOG_ERRORS.invoke(
        ExecutionContext(
            "logs.errors",
            tmp_path,
            tmp_path,
            Mode.INSPECT,
            build_read_grants((str(hunk_log),), tmp_path),
        ),
        {"input": str(hunk_log), "unique": True},
    )
    assert "(2x)" in render_result_text(err_uniq)
    assert dict(err_uniq.data)["unique_occurrences"] == {"one": 2}

    # Stats with --group-by hour + truncated preview warning in human result
    st_hr = LOG_STATS.invoke(
        ExecutionContext(
            "logs.stats",
            tmp_path,
            tmp_path,
            Mode.INSPECT,
            build_read_grants((str(acc),), tmp_path),
        ),
        {"input": str(acc), "group_by": "hour"},
    )
    assert "TIME BUCKETS" in render_result_text(st_hr)

    # Handler usage / permission / bad request error contracts
    with pytest.raises(ValueError, match="invalid log request"):
        LOG_ANALYZE.invoke(
            ExecutionContext(
                "logs.analyze",
                tmp_path,
                tmp_path,
                Mode.INSPECT,
                build_read_grants((str(acc),), tmp_path),
            ),
            "not-a-dict",
        )

    bad_dry = LOG_ERRORS.invoke(
        ExecutionContext(
            "logs.errors",
            tmp_path,
            tmp_path,
            Mode.INSPECT,
            build_read_grants((str(acc),), tmp_path),
        ),
        {"input": str(acc), "dry_run": True},
    )
    assert bad_dry.errors[0].code == ExitCode.USAGE_ERROR

    bad_out = LOG_ANALYZE.invoke(
        ExecutionContext(
            "logs.analyze",
            tmp_path,
            tmp_path,
            Mode.INSPECT,
            build_read_grants((str(acc),), tmp_path),
        ),
        {"input": str(acc), "output_path": str(tmp_path / "x.log")},
    )
    assert bad_out.errors[0].code == ExitCode.USAGE_ERROR

    runner = CliRunner()
    for cli_args in (
        ["logs", "analyze", str(acc), "--log-format", "nope"],
        ["logs", "stats", str(acc), "--group-by", "minute"],
        ["logs", "search", str(acc), "q", "--level", "NOPE"],
        ["logs", "filter", str(acc), "--level", "ERROR", "--dry-run"],
        [
            "logs",
            "filter",
            str(acc),
            "--level",
            "ERROR",
            "-o",
            str(tmp_path / "f_dry.log"),
            "--dry-run",
        ],
    ):
        r = runner.invoke(app, cli_args)
        assert r.exit_code in {int(ExitCode.SUCCESS), int(ExitCode.USAGE_ERROR)}

    # Unsupported Effect / missing READ grant refused cleanly via Refused mapping
    no_grant_ctx = ExecutionContext("logs.analyze", tmp_path, tmp_path, Mode.INSPECT)
    no_grant_res = LOG_ANALYZE.invoke(no_grant_ctx, {"input": str(acc)})
    assert no_grant_res.errors[0].code == ExitCode.SAFETY_REFUSAL

    # stream_utf8_lines rejects invalid chunk_size <= 0
    with pytest.raises(ValueError, match="chunk_size"):
        list(stream_utf8_lines(cast(BinaryIO, io.BytesIO(b"a")), chunk_size=0))


def test_additional_critical_edge_branches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ustaad.utilities.logs import (
        LogInputError,
        LogUsageError,
        detect_format,
        parse_boundary,
        read_entries,
    )
    from ustaad.utilities.text._common import (
        iter_input_lines_safe,
        validate_input_path,
    )

    # 1. Tiny 2-byte stream read 1 byte at a time (< 3-byte BOM check at EOF)
    tiny_pairs = list(
        stream_utf8_lines(
            cast(BinaryIO, _BoundedBinaryReader(b"hi", chunk_cap=1)),
            chunk_size=1,
            max_line_bytes=64,
        )
    )
    assert tiny_pairs == [("hi", "")]

    # 2. iter_input_lines_safe size limit, PermissionError, OSError, and swap check
    sample = tmp_path / "edge.log"
    sample.write_text("2026-12-15T10:00:00Z INFO hello world\n", encoding="utf-8")
    tiny_budget = Budget(Limits(input_bytes=10))
    res_tiny = LOG_ANALYZE.invoke(
        ExecutionContext(
            "logs.analyze",
            tmp_path,
            tmp_path,
            Mode.INSPECT,
            build_read_grants((str(sample),), tmp_path),
            tiny_budget,
        ),
        {"input": str(sample)},
    )
    assert res_tiny.errors[0].code == ExitCode.SAFETY_REFUSAL

    ctx = ExecutionContext(
        "logs.analyze",
        tmp_path,
        tmp_path,
        Mode.INSPECT,
        build_read_grants((str(sample),), tmp_path),
    )
    facts = validate_input_path(str(sample), ctx)

    def _perm_open(_self: Path, *_a: object, **_kw: object) -> BinaryIO:
        raise PermissionError("denied")

    monkeypatch.setattr(Path, "open", _perm_open)
    with pytest.raises(TextCommandFailure) as perm_exc:
        list(iter_input_lines_safe(facts, ctx, max_input_bytes=1024))
    assert perm_exc.value.kind == "permission-denied"

    def _os_open(_self: Path, *_a: object, **_kw: object) -> BinaryIO:
        raise OSError("io err")

    monkeypatch.setattr(Path, "open", _os_open)
    with pytest.raises(TextCommandFailure) as os_exc:
        list(iter_input_lines_safe(facts, ctx, max_input_bytes=1024))
    assert os_exc.value.kind == "io-error"
    monkeypatch.undo()

    # 3. Engine edge branches: parse_boundary blank, JSONL array detect, explicit loops
    assert parse_boundary("   ") is None
    assert detect_format(["[1, 2]", '{"k": "v"}'], max_sample=1) == LogFormat.PLAIN
    assert detect_format(['{"k": "v"}', "ignored"], max_sample=1) == LogFormat.JSONL

    # Over 260 lines in explicit PLAIN format exercises periodic checkpoint cleanly
    many_plain = tmp_path / "many_plain.log"
    many_plain.write_text(
        "\n".join(f"INFO Line {i}" for i in range(260)) + "\n", encoding="utf-8"
    )
    pl_ana = analyze_log(many_plain, fmt=LogFormat.PLAIN, budget=Budget())
    assert pl_ana["logical_entries"] == 260

    # Exception traceback continuation starting at col 0 & JSONL empty timestamp
    exc_log = tmp_path / "exc_trace.log"
    exc_log.write_text(
        "2026-12-15T10:00:00Z ERROR Top failure\n"
        "Traceback (most recent call last):\n"
        "ConnectionError: dropped\n"
        "INFO ok tail\n",
        encoding="utf-8",
    )
    exc_entries, _, _, _ = read_entries(exc_log, fmt=LogFormat.TIMESTAMPED)
    assert exc_entries[0].continuation is True
    assert exc_entries[0].end_line == 3

    with pytest.raises(LogInputError):
        read_entries(tmp_path / "no_such_log_file.log")
    with pytest.raises(LogUsageError):
        extract_errors(exc_log, limit=-1)
    with pytest.raises(LogUsageError):
        extract_errors(exc_log, limit=20_000, is_export=True)

    jsonl_empty_ts = tmp_path / "empty_ts.jsonl"
    jsonl_empty_ts.write_text('{"timestamp": "", "level": "WARN", "msg": "x"}\n')
    j_stats = statistics_log(jsonl_empty_ts, fmt=LogFormat.JSONL)
    assert j_stats["missing_timestamps"] == 1


def test_b04_c4_reconciliation_budgets_bytes_and_dry_run_streaming(
    tmp_path: Path,
) -> None:
    """Verify B04-014..017: byte bounds, asymmetric budgets, and chunked dry-run."""
    # B04-015: huge distinct signatures are bounded per label & total signature bytes
    huge_sig_log = tmp_path / "huge_sigs.log"
    huge_sig_log.write_text(
        f"2026-12-15T10:00:00Z ERROR {'a' * 1200} A\n"
        f"2026-12-15T10:01:00Z ERROR {'a' * 1200} B\n",
        encoding="utf-8",
    )
    ana_sig = analyze_log(huge_sig_log)
    top = cast(tuple[tuple[str, int], ...], ana_sig["top_errors"])
    assert len(top) == 2
    assert all(len(pat) <= 512 for pat, _ in top)

    with pytest.raises(LogLimitError, match="Retained error signature storage"):
        analyze_log(huge_sig_log, max_signature_bytes=600)
    with pytest.raises(LogLimitError, match="Retained unique error signatures"):
        extract_errors(huge_sig_log, unique=True, max_signature_bytes=600)

    bkt_log = tmp_path / "buckets.log"
    bkt_log.write_text(
        "2026-12-15T10:00:00Z INFO a\n2026-12-15T11:00:00Z INFO b\n",
        encoding="utf-8",
    )
    with pytest.raises(LogLimitError, match="Retained time bucket storage"):
        statistics_log(bkt_log, group_by="hour", max_bucket_bytes=20)

    # B04-016: asymmetric input/output limits succeed when both input & output fit!
    asym_in = tmp_path / "asym_800.log"
    asym_in.write_bytes(b"2026-12-15T10:00:00Z ERROR Event 1234\n" * 21)  # 798 bytes
    asym_size = asym_in.stat().st_size

    equal_out = tmp_path / "equal_budget_ok.log"
    eq_mode, eq_grants = build_write_execution(
        str(asym_in), str(equal_out), dry_run=False, cwd=tmp_path
    )
    eq_res = LOG_ERRORS.invoke(
        ExecutionContext(
            "logs.errors",
            tmp_path,
            tmp_path,
            eq_mode,
            eq_grants,
            Budget(Limits(input_bytes=1000, output_bytes=1000)),
        ),
        {"input": str(asym_in), "output_path": str(equal_out)},
    )
    assert eq_res.results[0].state == "committed"
    assert equal_out.stat().st_size == asym_size

    # Asymmetric output refusal still enforces output_bytes without leaving residue
    bad_out = tmp_path / "asym_refused.log"
    ao_mode, ao_grants = build_write_execution(
        str(asym_in), str(bad_out), dry_run=False, cwd=tmp_path
    )
    ao_res = LOG_ERRORS.invoke(
        ExecutionContext(
            "logs.errors",
            tmp_path,
            tmp_path,
            ao_mode,
            ao_grants,
            Budget(Limits(input_bytes=1000, output_bytes=500)),
        ),
        {"input": str(asym_in), "output_path": str(bad_out)},
    )
    assert ao_res.errors[0].code == ExitCode.SAFETY_REFUSAL
    assert not bad_out.exists()

    # B04-017: dry-run calls on_export_chunk per individual entry, never monolithic!
    bom_multi = tmp_path / "bom_dry.log"
    bom_multi.write_bytes(
        UTF8_BOM
        + b"2026-12-15T10:00:00Z ERROR First\r\n"
        + b"  Traceback line\r\n"
        + b"2026-12-15T10:01:00Z ERROR Second\r\n"
    )
    chunk_sizes: list[int] = []
    dry_res = extract_errors(
        bom_multi,
        is_export=True,
        on_export_chunk=lambda c: chunk_sizes.append(len(c)),
    )
    assert len(chunk_sizes) == 3  # BOM (3B) + entry1 + entry2
    assert chunk_sizes[0] == 3
    assert dry_res["export_bytes"] == sum(chunk_sizes)
