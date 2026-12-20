"""Batch 06C tests for ustaad files organize engine and CLI safety."""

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

from ustaad.cli import app
from ustaad.core import Effect, Mode
from ustaad.core.contracts import ExecutionContext, Grants
from ustaad.core.limits import Budget, Limits
from ustaad.core.paths import identity
from ustaad.core.reporting import resolve_exit
from ustaad.core.transactions import TransactionJournalStore
from ustaad.exit_codes import ExitCode
from ustaad.utilities.files import InventoryOptions, run_organize, run_undo


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _ctx(
    root: Path,
    *targets: Path,
    mode: Mode = Mode.EXECUTE,
    recursive: bool = True,
    limits: Limits | None = None,
) -> ExecutionContext:
    return ExecutionContext(
        command_id="files.organize",
        root=root,
        cwd=root,
        mode=mode,
        grants=Grants(
            effects=frozenset({Effect.READ, Effect.REPLACE}),
            targets=frozenset(targets or (root,)),
            recursive=recursive,
        ),
        budget=Budget(limits or Limits()),
    )


def _run_cli(
    args: list[str], *, cwd: Path, state_root: Path
) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    for k in (
        "LOCALAPPDATA",
        "APPDATA",
        "WIN_PD_OVERRIDE_LOCAL_APPDATA",
        "XDG_CONFIG_HOME",
        "XDG_STATE_HOME",
        "XDG_DATA_HOME",
    ):
        env[k] = str(state_root)
    return subprocess.run(
        [python_executable(), "-m", "ustaad", *args],
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def test_organize_rules_custom_mapping_conflicts_and_undo(tmp_path: Path) -> None:
    """Verify extension, category, date, size, custom mapping, conflicts, and undo."""
    store = TransactionJournalStore(tmp_path / "j_org")

    # 1. Extension + empty extensionless + zero-write preview + rediscovery check
    d_ext = tmp_path / "ext_case"
    d_ext.mkdir()
    (d_ext / "a.txt").write_bytes(b"ALPHA")
    (d_ext / "README").write_bytes(b"NOEXT")
    (d_ext / "empty_sub").mkdir()
    sha_a, sha_r = _sha(d_ext / "a.txt"), _sha(d_ext / "README")

    r_prev = run_organize(
        _ctx(d_ext, d_ext, mode=Mode.PREVIEW),
        str(d_ext),
        InventoryOptions(),
        by="extension",
        journal_store=store,
    )
    assert resolve_exit(r_prev) == ExitCode.SUCCESS and r_prev.preview is True
    assert (d_ext / "a.txt").exists() and not (d_ext / "txt").exists()
    assert not (tmp_path / "j_org").exists()

    r_exec = run_organize(
        _ctx(d_ext, d_ext, mode=Mode.EXECUTE),
        str(d_ext),
        InventoryOptions(),
        by="extension",
        journal_store=store,
    )
    assert resolve_exit(r_exec) == ExitCode.SUCCESS
    assert (d_ext / "txt" / "a.txt").read_bytes() == b"ALPHA"
    assert _sha(d_ext / "txt" / "a.txt") == sha_a
    assert (d_ext / "no_extension" / "README").read_bytes() == b"NOEXT"
    assert _sha(d_ext / "no_extension" / "README") == sha_r

    # Re-running recursively does NOT nest into txt/txt/a.txt!
    r_again = run_organize(
        _ctx(d_ext, d_ext, mode=Mode.EXECUTE, recursive=True),
        str(d_ext),
        InventoryOptions(recursive=True),
        by="extension",
        journal_store=store,
    )
    assert resolve_exit(r_again) == ExitCode.SUCCESS
    assert dict(r_again.data)["completed_count"] == 0
    assert dict(r_again.data)["already_organized_count"] == 2
    assert (d_ext / "txt" / "a.txt").exists() and not (d_ext / "txt" / "txt").exists()

    # Undo restores original layout & removes created empty buckets cleanly
    tx_ext = str(dict(r_exec.data)["transaction_id"])
    r_undo = run_undo(
        _ctx(d_ext, d_ext, mode=Mode.EXECUTE), tx_id=tx_ext, journal_store=store
    )
    assert resolve_exit(r_undo) == ExitCode.SUCCESS
    assert _sha(d_ext / "a.txt") == sha_a and _sha(d_ext / "README") == sha_r
    assert not (d_ext / "txt").exists() and (d_ext / "empty_sub").exists()

    # 2. Category + Size + Date rules
    d_rules = tmp_path / "rules"
    d_rules.mkdir()
    (d_rules / "script.py").write_bytes(b"print(1)")
    (d_rules / "photo.png").write_bytes(b"\x89PNG" + b"X" * 2048)
    (d_rules / "zero.dat").write_bytes(b"")

    r_cat = run_organize(
        _ctx(d_rules, d_rules, mode=Mode.PREVIEW),
        str(d_rules),
        by="category",
        journal_store=store,
    )
    dsts_cat = {
        it["dst"] for it in cast(list[dict[str, Any]], dict(r_cat.data)["items"])
    }
    assert dsts_cat == {"source/script.py", "image/photo.png", "other/zero.dat"}

    r_sz = run_organize(
        _ctx(d_rules, d_rules, mode=Mode.PREVIEW),
        str(d_rules),
        by="size",
        journal_store=store,
    )
    dsts_sz = {it["dst"] for it in cast(list[dict[str, Any]], dict(r_sz.data)["items"])}
    assert dsts_sz == {"tiny/script.py", "small/photo.png", "empty/zero.dat"}

    os.utime(d_rules / "script.py", (1_700_000_000, 1_700_000_000))
    r_dt = run_organize(
        _ctx(d_rules, d_rules, mode=Mode.PREVIEW),
        str(d_rules),
        by="date",
        date_format="month",
        journal_store=store,
    )
    assert any(
        it["src"] == "script.py" and str(it["dst"]).startswith("2023-11/")
        for it in cast(list[dict[str, Any]], dict(r_dt.data)["items"])
    )

    # 3. Custom --map rules + traversal rejection + dest subtree exclusion
    d_cust = tmp_path / "custom"
    (d_cust / "a").mkdir(parents=True)
    (d_cust / "b").mkdir()
    (d_cust / "out_dir").mkdir()
    (d_cust / "out_dir" / "already.py").write_bytes(b"keep-in-out")
    (d_cust / "a" / "shared.py").write_bytes(b"PY1")
    (d_cust / "b" / "shared.py").write_bytes(b"PY2")
    (d_cust / "b" / "misc.log").write_bytes(b"LOG")
    id_existing = identity((d_cust / "out_dir" / "already.py").lstat())

    # Reject traversal / unsafe / missing custom mappings & invalid --on-conflict
    for bad_map in (("../escape",), ("py=CON",), ("py=.git",), ("bad_syntax",)):
        r_bad = run_organize(
            _ctx(d_cust, d_cust, mode=Mode.PREVIEW),
            str(d_cust),
            by="custom",
            custom_maps=bad_map,
            journal_store=store,
        )
        assert resolve_exit(r_bad) in {ExitCode.USAGE_ERROR, ExitCode.SAFETY_REFUSAL}

    assert (
        run_organize(
            _ctx(d_cust, d_cust, mode=Mode.PREVIEW),
            str(d_cust),
            by="extension",
            on_conflict="overwrite",
            journal_store=store,
        )
        .errors[0]
        .code
        == ExitCode.USAGE_ERROR
    )

    # Default collision behavior ABORT fails before mutating anything!
    r_abort = run_organize(
        _ctx(d_cust, d_cust, d_cust / "out_dir", mode=Mode.EXECUTE, recursive=True),
        str(d_cust),
        InventoryOptions(recursive=True),
        by="custom",
        dest=str(d_cust / "out_dir"),
        custom_maps=("py=scripts",),
        on_conflict="abort",
        journal_store=store,
    )
    assert resolve_exit(r_abort) == ExitCode.SAFETY_REFUSAL
    assert (d_cust / "a" / "shared.py").exists() and (
        d_cust / "b" / "shared.py"
    ).exists()

    # Conflict SKIP and RENAME + dest subtree never rediscovered
    r_ren = run_organize(
        _ctx(d_cust, d_cust, d_cust / "out_dir", mode=Mode.EXECUTE, recursive=True),
        str(d_cust),
        InventoryOptions(recursive=True),
        by="custom",
        dest=str(d_cust / "out_dir"),
        custom_maps=("py=scripts",),
        on_conflict="rename",
        journal_store=store,
    )
    assert resolve_exit(r_ren) == ExitCode.SUCCESS
    assert (d_cust / "out_dir" / "scripts" / "shared.py").read_bytes() == b"PY1"
    assert (d_cust / "out_dir" / "scripts" / "shared (1).py").read_bytes() == b"PY2"
    assert (d_cust / "out_dir" / "other" / "misc.log").read_bytes() == b"LOG"
    # Existing file inside dest subtree remained untouched
    assert identity((d_cust / "out_dir" / "already.py").lstat()) == id_existing

    # Empty source subdirs preserved unintentionally intact
    assert (d_cust / "a").is_dir() and (d_cust / "b").is_dir()


def test_organize_cli_formats_dry_run_execute_and_undo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify files organize CLI options, JSON output, and end-to-end CLI undo."""
    state = tmp_path / "state_home"
    proj = tmp_path / "cli_org"
    proj.mkdir()
    (proj / "doc.txt").write_bytes(b"hello-cli-organize")
    sha_before = _sha(proj / "doc.txt")

    hp = _run_cli(["files", "organize", "--help"], cwd=tmp_path, state_root=state)
    assert hp.returncode == int(ExitCode.SUCCESS)
    assert (
        "--by" in hp.stdout
        and "--execute" in hp.stdout
        and "--on-conflict" in hp.stdout
    )

    # Reject --execute + --dry-run together
    both = _run_cli(
        [
            "files",
            "organize",
            str(proj),
            "--by",
            "extension",
            "--execute",
            "--dry-run",
        ],
        cwd=tmp_path,
        state_root=state,
    )
    assert both.returncode == int(ExitCode.USAGE_ERROR)

    # Preview JSON creates zero files or journals
    p_res = _run_cli(
        [
            "files",
            "organize",
            str(proj),
            "--by",
            "extension",
            "--dry-run",
            "--format",
            "json",
        ],
        cwd=tmp_path,
        state_root=state,
    )
    assert p_res.returncode == int(ExitCode.SUCCESS)
    assert p_res.stderr == ""
    pdata = json.loads(p_res.stdout)
    assert pdata["data"]["mode"] == "preview"
    assert (proj / "doc.txt").exists() and not state.exists()

    # Explicit --execute succeeds & persists journal inside isolated state root
    e_res = _run_cli(
        [
            "files",
            "organize",
            str(proj),
            "--by",
            "extension",
            "--execute",
            "--format",
            "json",
        ],
        cwd=tmp_path,
        state_root=state,
    )
    assert e_res.returncode == int(ExitCode.SUCCESS)
    edata = json.loads(e_res.stdout)["data"]
    assert edata["completed_count"] == 1
    assert _sha(proj / "txt" / "doc.txt") == sha_before

    # Undo via CLI restores original file cleanly
    u_res = _run_cli(
        [
            "files",
            "undo",
            "--id",
            edata["transaction_id"],
            "--execute",
            "--format",
            "json",
        ],
        cwd=tmp_path,
        state_root=state,
    )
    assert u_res.returncode == int(ExitCode.SUCCESS)
    assert _sha(proj / "doc.txt") == sha_before
    assert not (proj / "txt").exists()

    # Isolated in-process CliRunner coverage for organize, rename, and undo!
    runner = CliRunner()
    inproc = tmp_path / "inproc_ws"
    inproc.mkdir()
    (inproc / "One Two.txt").write_bytes(b"INPROC")
    in_state = tmp_path / "inproc_state"
    with monkeypatch.context() as m:
        for k in (
            "LOCALAPPDATA",
            "APPDATA",
            "WIN_PD_OVERRIDE_LOCAL_APPDATA",
            "XDG_CONFIG_HOME",
            "XDG_STATE_HOME",
            "XDG_DATA_HOME",
        ):
            m.setenv(k, str(in_state))
        assert (
            runner.invoke(
                app,
                ["files", "organize", str(inproc), "--by", "extension", "--execute"],
            ).exit_code
            == 0
        )
        assert (
            runner.invoke(
                app,
                [
                    "files",
                    "rename",
                    str(inproc / "txt"),
                    "--lowercase",
                    "--replace-spaces",
                    "_",
                    "--execute",
                ],
            ).exit_code
            == 0
        )
        assert (inproc / "txt" / "one_two.txt").read_bytes() == b"INPROC"
        assert (
            runner.invoke(
                app, ["files", "undo", "--list", "--format", "json"]
            ).exit_code
            == 0
        )
        assert (
            runner.invoke(app, ["files", "undo", "--last", "--execute"]).exit_code == 0
        )
        assert (
            runner.invoke(app, ["files", "undo", "--last", "--execute"]).exit_code == 0
        )
        assert (inproc / "One Two.txt").read_bytes() == b"INPROC"
