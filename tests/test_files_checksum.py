"""Batch 06B engine and CLI tests for ustaad files checksum."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path
from typing import Any, cast

import pytest
from tests._cli_helpers import python_executable
from typer.testing import CliRunner

from ustaad.cli import app, compose
from ustaad.core import Effect, Mode
from ustaad.core.contracts import ExecutionContext, Grants
from ustaad.core.limits import Budget, Limits
from ustaad.core.reporting import resolve_exit
from ustaad.exit_codes import ExitCode
from ustaad.utilities.files import run_checksum


def _ctx(root: Path, *targets: Path, limits: Limits | None = None) -> ExecutionContext:
    return ExecutionContext(
        "files.checksum",
        root,
        root,
        Mode.INSPECT,
        Grants(frozenset({Effect.READ}), frozenset(targets), False),
        Budget(limits) if limits is not None else Budget(),
    )


def _run_cli(args: list[str], *, cwd: Path) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["NO_COLOR"] = "1"
    return subprocess.run(
        [python_executable(), "-m", "ustaad", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=30,
    )


def test_checksum_engine_multi_file_verify_budget_and_cancel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify multi-file ordering, --verify, mixed failures, budget, and cancel."""
    f1 = tmp_path / "one.bin"
    f2 = tmp_path / "two.bin"
    f1.write_bytes(b"abc")
    f2.write_bytes(b"hello world")
    exp_f1_sha256 = "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"

    # Multi-file deterministic ordering
    r_multi = run_checksum(_ctx(tmp_path, f2, f1), [str(f2), str(f1)])
    assert resolve_exit(r_multi) == ExitCode.SUCCESS
    dm = dict(r_multi.data)
    items = cast(list[dict[str, Any]], dm["items"])
    assert [Path(str(it["target"])).name for it in items] == ["two.bin", "one.bin"]
    assert items[1]["digest"] == exp_f1_sha256
    assert dm["total_bytes_processed"] == 14

    # Verification match & mismatch (uppercase expected normalized)
    r_match = run_checksum(_ctx(tmp_path, f1), [str(f1)], verify=exp_f1_sha256.upper())
    assert resolve_exit(r_match) == ExitCode.SUCCESS
    assert dict(r_match.data)["verified"] is True

    r_mismatch = run_checksum(_ctx(tmp_path, f1), [str(f1)], verify="0" * 64)
    assert resolve_exit(r_mismatch) == ExitCode.VALIDATION_FAILURE
    assert dict(r_mismatch.data)["verified"] is False
    assert dict(r_mismatch.data)["mismatch_count"] == 1

    # Missing file with --verify must NOT claim mismatch
    missing = tmp_path / "missing.bin"
    r_unver = run_checksum(
        _ctx(tmp_path, missing), [str(missing)], verify=exp_f1_sha256
    )
    assert resolve_exit(r_unver) == ExitCode.INPUT_ERROR
    duv = dict(r_unver.data)
    assert duv["verified"] is None
    assert cast(list[dict[str, Any]], duv["items"])[0]["status"] == "unverified"

    # Malformed verify rejected before touching disk
    open_calls = 0

    def _forbid_open(*args: Any, **kwargs: Any) -> Any:
        nonlocal open_calls
        open_calls += 1
        raise AssertionError("should not read file on invalid verify hex")

    with monkeypatch.context() as m:
        m.setattr(Path, "open", _forbid_open)
        r_bad_hex = run_checksum(_ctx(tmp_path, f1), [str(f1)], verify="not-hex")
    assert open_calls == 0
    assert resolve_exit(r_bad_hex) == ExitCode.USAGE_ERROR

    # Mixed success + failure -> PARTIAL_FAILURE retaining completed digest
    r_mix = run_checksum(_ctx(tmp_path, f1, missing), [str(f1), str(missing)])
    assert resolve_exit(r_mix) == ExitCode.PARTIAL_FAILURE
    assert dict(r_mix.data)["completed_count"] == 1
    assert dict(r_mix.data)["failed_count"] == 1

    # Shared budget exhaustion across multiple files
    big = tmp_path / "big.bin"
    big.write_bytes(b"X" * 200)
    r_bud = run_checksum(
        _ctx(tmp_path, f1, big, limits=Limits(input_bytes=10)),
        [str(f1), str(big), str(f2)],
    )
    assert resolve_exit(r_bud) == ExitCode.PARTIAL_FAILURE
    assert dict(r_bud.data)["completed_count"] == 1
    b_items = cast(list[dict[str, Any]], dict(r_bud.data)["items"])
    assert b_items[2]["error_kind"] == "skipped-after-budget-exhaustion"

    # Cancellation after prior completion -> USER_INTERRUPTED keeping completed result
    c_int = _ctx(tmp_path, f1, f2)
    from ustaad.core.hashing import hash_target_file as _real_hash_target_file

    def _hash_then_cancel(
        raw_path: str, ctx: ExecutionContext | None, algorithm: str = "sha256"
    ) -> Any:
        out = _real_hash_target_file(raw_path, ctx, algorithm)
        c_int.budget.cancel.set()
        return out

    with monkeypatch.context() as m:
        m.setattr(
            "ustaad.utilities.files._checksum.hash_target_file", _hash_then_cancel
        )
        r_int = run_checksum(c_int, [str(f1), str(f2)])
    assert resolve_exit(r_int) == ExitCode.USER_INTERRUPTED
    assert dict(r_int.data)["completed_count"] == 1


def test_checksum_cli_algorithms_verify_formats_and_errors(tmp_path: Path) -> None:
    """Verify CLI contract, all algorithms, exit codes, and stream routing."""
    reg = compose()
    assert reg.entries["files.checksum"].capabilities.recursive is False

    hp = _run_cli(["files", "checksum", "--help"], cwd=tmp_path)
    assert hp.returncode == int(ExitCode.SUCCESS)
    assert "--algorithm" in hp.stdout and "--verify" in hp.stdout

    sample = tmp_path / "payload.bin"
    raw = b"Ustaad\x00Binary"
    sample.write_bytes(raw)
    sha_before = hashlib.sha256(raw).hexdigest()

    # Default SHA-256 JSON
    jres = _run_cli(
        ["files", "checksum", str(sample), "--format", "json"], cwd=tmp_path
    )
    assert jres.returncode == int(ExitCode.SUCCESS)
    assert jres.stderr == ""
    jdata = json.loads(jres.stdout)["data"]
    assert jdata["algorithm"] == "sha256"
    assert jdata["items"][0]["digest"] == sha_before

    # Weak & alternative algorithms preserve limitations without breaking JSON stdout
    for alg, exp_len in (
        ("sha512", 128),
        ("sha1", 40),
        ("md5", 32),
        ("blake2b", 128),
        ("crc32", 8),
    ):
        r = _run_cli(
            ["files", "checksum", str(sample), "--algorithm", alg, "--format", "json"],
            cwd=tmp_path,
        )
        assert r.returncode == int(ExitCode.SUCCESS)
        assert r.stderr == ""
        parsed = json.loads(r.stdout)
        assert len(parsed["data"]["items"][0]["digest"]) == exp_len
        if alg in {"sha1", "md5", "crc32"}:
            assert len(parsed["limitations"]) >= 2

    # Plain output & --verify exit 0 / exit 1
    pl = _run_cli(
        ["files", "checksum", str(sample), "--verify", sha_before, "--format", "plain"],
        cwd=tmp_path,
    )
    assert pl.returncode == int(ExitCode.SUCCESS)
    assert "\x1b[" not in pl.stdout
    assert "[MATCH]" in pl.stdout

    bad_v = _run_cli(
        ["files", "checksum", str(sample), "--verify", "0" * 64], cwd=tmp_path
    )
    assert bad_v.returncode == int(ExitCode.VALIDATION_FAILURE)

    # Reject missing paths, multi-file --verify, invalid algorithm, and dir input
    for args, code in (
        (["files", "checksum"], ExitCode.USAGE_ERROR),
        (
            ["files", "checksum", str(sample), str(sample), "--verify", sha_before],
            ExitCode.USAGE_ERROR,
        ),
        (
            ["files", "checksum", str(sample), "--algorithm", "sha3"],
            ExitCode.USAGE_ERROR,
        ),
        (["files", "checksum", str(tmp_path)], ExitCode.USAGE_ERROR),
        (["files", "checksum", str(tmp_path / "missing.txt")], ExitCode.INPUT_ERROR),
    ):
        res = _run_cli(args, cwd=tmp_path)
        assert res.returncode == int(code)
        assert res.stdout == ""

    assert CliRunner().invoke(app, ["files", "checksum", str(sample)]).exit_code == 0
    assert (
        CliRunner()
        .invoke(app, ["files", "checksum", str(sample), "--verify", sha_before])
        .exit_code
        == 0
    )
    assert sample.read_bytes() == raw
