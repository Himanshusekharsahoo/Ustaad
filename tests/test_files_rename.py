"""Batch 06C tests for ustaad files rename engine, CLI, case-only, chains, and undo."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path
from typing import Any, cast

from tests._cli_helpers import python_executable
from typer.testing import CliRunner

from ustaad.cli import app, compose
from ustaad.core import Effect, Mode
from ustaad.core.contracts import ExecutionContext, Grants
from ustaad.core.limits import Budget, Limits
from ustaad.core.paths import identity
from ustaad.core.reporting import resolve_exit
from ustaad.core.transactions import TransactionJournalStore
from ustaad.exit_codes import ExitCode
from ustaad.utilities.files import InventoryOptions, run_rename, run_undo


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _ctx(
    root: Path,
    *targets: Path,
    mode: Mode = Mode.EXECUTE,
    recursive: bool = True,
) -> ExecutionContext:
    return ExecutionContext(
        command_id="files.rename",
        root=root,
        cwd=root,
        mode=mode,
        grants=Grants(
            effects=frozenset({Effect.READ, Effect.REPLACE}),
            targets=frozenset(targets or (root,)),
            recursive=recursive,
        ),
        budget=Budget(Limits()),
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


def test_rename_all_operations_safety_chains_case_and_undo(tmp_path: Path) -> None:
    """Verify 8 rename rules, validation, collisions, chains, case-only, undo."""
    store = TransactionJournalStore(tmp_path / "j_ren")
    ws = tmp_path / "ren_ws"
    ws.mkdir()
    (ws / "Alpha One.txt").write_bytes(b"ONE")
    (ws / "Beta Two.txt").write_bytes(b"TWO")
    sha1, sha2 = _sha(ws / "Alpha One.txt"), _sha(ws / "Beta Two.txt")

    # Usage rejections: no op, conflicts, empty --find, invalid fragments, reserved
    bad_cases: list[dict[str, Any]] = [
        {},
        {"lowercase": True, "uppercase": True},
        {"remove_spaces": True, "replace_spaces": "_"},
        {"find_text": "", "replace_text": "x"},
        {"find_text": "a"},
        {"prefix": "../evil"},
        {"suffix": "a/b"},
        {"new_ext": ""},
        {"start": -1, "number": True},
    ]
    for kw in bad_cases:
        r_bad = run_rename(
            _ctx(ws, mode=Mode.PREVIEW), str(ws), journal_store=store, **kw
        )
        assert resolve_exit(r_bad) in {ExitCode.USAGE_ERROR, ExitCode.SAFETY_REFUSAL}

    # Reserved Windows device target name rejection (CON.txt -> refused!)
    con_dir = tmp_path / "con_case"
    con_dir.mkdir()
    (con_dir / "item.txt").write_bytes(b"x")
    r_con = run_rename(
        _ctx(con_dir, mode=Mode.PREVIEW),
        str(con_dir),
        find_text="item",
        replace_text="CON",
        journal_store=store,
    )
    assert resolve_exit(r_con) == ExitCode.SAFETY_REFUSAL

    # Prefix + suffix + replace + space replace + numbering + ext + limitation!
    r_prev = run_rename(
        _ctx(ws, mode=Mode.PREVIEW),
        str(ws),
        InventoryOptions(),
        prefix="p_",
        suffix="_s",
        find_text="One",
        replace_text="1st",
        replace_spaces="_",
        number=True,
        start=10,
        pad=2,
        new_ext="md",
        journal_store=store,
    )
    assert resolve_exit(r_prev) == ExitCode.SUCCESS and r_prev.preview is True
    assert any("does not convert" in lim for lim in r_prev.limitations)
    prev_dsts = [
        it["dst"] for it in cast(list[dict[str, Any]], dict(r_prev.data)["items"])
    ]
    assert prev_dsts == ["p_Alpha_1st_s_10.md", "p_Beta_Two_s_11.md"]
    assert (ws / "Alpha One.txt").exists() and not (ws / "p_Alpha_1st_s_10.md").exists()

    # Execute & undo preserves exact SHA-256 content
    r_exec = run_rename(
        _ctx(ws, mode=Mode.EXECUTE),
        str(ws),
        InventoryOptions(),
        prefix="p_",
        suffix="_s",
        remove_spaces=True,
        number=True,
        start=1,
        pad=3,
        uppercase=True,
        journal_store=store,
    )
    assert resolve_exit(r_exec) == ExitCode.SUCCESS
    assert (ws / "P_ALPHAONE_S_001.TXT").read_bytes() == b"ONE"
    assert (ws / "P_BETATWO_S_002.TXT").read_bytes() == b"TWO"

    tx_id = str(dict(r_exec.data)["transaction_id"])
    r_undo = run_undo(_ctx(ws, mode=Mode.EXECUTE), tx_id=tx_id, journal_store=store)
    assert resolve_exit(r_undo) == ExitCode.SUCCESS
    assert _sha(ws / "Alpha One.txt") == sha1 and _sha(ws / "Beta Two.txt") == sha2

    # Collision preflight (many-to-one) refuses before mutating
    col_dir = tmp_path / "col_ren"
    col_dir.mkdir()
    (col_dir / "a1.txt").write_bytes(b"1")
    (col_dir / "a2.txt").write_bytes(b"2")
    r_col = run_rename(
        _ctx(col_dir, mode=Mode.EXECUTE),
        str(col_dir),
        find_text="1",
        replace_text="2",
        journal_store=store,
    )
    assert resolve_exit(r_col) == ExitCode.SAFETY_REFUSAL
    assert (col_dir / "a1.txt").exists() and (col_dir / "a2.txt").exists()

    # External hidden collision refuses safely when not in moving set
    ext_dir = tmp_path / "ext_col"
    ext_dir.mkdir()
    (ext_dir / "file.txt").write_bytes(b"A")
    (ext_dir / ".hidden.txt").write_bytes(b"H")
    r_ext_col = run_rename(
        _ctx(ext_dir, mode=Mode.EXECUTE),
        str(ext_dir),
        find_text="file",
        replace_text=".hidden",
        journal_store=store,
    )
    assert resolve_exit(r_ext_col) == ExitCode.SAFETY_REFUSAL
    assert (ext_dir / "file.txt").exists()

    # Chain test: 'item.txt' -> 'item2.txt' & 'item2.txt' -> 'item22.txt'
    ch_dir = tmp_path / "chain_dir"
    ch_dir.mkdir()
    (ch_dir / "item.txt").write_bytes(b"ITEM1")
    (ch_dir / "item2.txt").write_bytes(b"ITEM2")
    r_ch = run_rename(
        _ctx(ch_dir, mode=Mode.EXECUTE),
        str(ch_dir),
        find_text="item",
        replace_text="item2",
        journal_store=store,
    )
    assert resolve_exit(r_ch) == ExitCode.SUCCESS
    assert (ch_dir / "item2.txt").read_bytes() == b"ITEM1"
    assert (ch_dir / "item22.txt").read_bytes() == b"ITEM2"
    r_ch_u = run_undo(
        _ctx(ch_dir, mode=Mode.EXECUTE),
        tx_id=str(dict(r_ch.data)["transaction_id"]),
        journal_store=store,
    )
    assert resolve_exit(r_ch_u) == ExitCode.SUCCESS
    assert (ch_dir / "item.txt").read_bytes() == b"ITEM1"
    assert (ch_dir / "item2.txt").read_bytes() == b"ITEM2"

    # Windows case-only renaming + identity preservation + undo!
    if os.name == "nt":
        c_dir = tmp_path / "win_case"
        c_dir.mkdir()
        src_upper = c_dir / "CamelCase.TXT"
        src_upper.write_bytes(b"CASE-DATA")
        orig_id = identity(src_upper.lstat())
        r_lc = run_rename(
            _ctx(c_dir, mode=Mode.EXECUTE),
            str(c_dir),
            lowercase=True,
            journal_store=store,
        )
        assert resolve_exit(r_lc) == ExitCode.SUCCESS
        names_now = [p.name for p in c_dir.iterdir()]
        assert names_now == ["camelcase.txt"]
        assert identity((c_dir / "camelcase.txt").lstat()) == orig_id
        assert (c_dir / "camelcase.txt").read_bytes() == b"CASE-DATA"

        r_lc_u = run_undo(
            _ctx(c_dir, mode=Mode.EXECUTE),
            tx_id=str(dict(r_lc.data)["transaction_id"]),
            journal_store=store,
        )
        assert resolve_exit(r_lc_u) == ExitCode.SUCCESS
        assert [p.name for p in c_dir.iterdir()] == ["CamelCase.TXT"]


def test_rename_and_undo_cli_integration_and_registry(tmp_path: Path) -> None:
    """Verify files rename/undo CLI registration, scope, and JSON."""
    reg = compose()
    assert len(reg.entries) == 115
    for cid in ("files.organize", "files.rename", "files.undo"):
        assert cid in reg.entries
        assert Effect.REPLACE in reg.entries[cid].capabilities.effects

    state = tmp_path / "state_cli"
    proj = tmp_path / "cli_ren"
    proj.mkdir()
    (proj / "Draft Report.txt").write_bytes(b"REPORT")
    sha_orig = _sha(proj / "Draft Report.txt")

    # --help & --list on empty state produces zero state dirs & exits 0
    for args in (
        ["files", "rename", "--help"],
        ["files", "undo", "--help"],
        ["files", "undo", "--list", "--format", "json"],
    ):
        res = _run_cli(args, cwd=tmp_path, state_root=state)
        assert res.returncode == int(ExitCode.SUCCESS)
    assert not state.exists()

    # Reject --list --execute and conflicting --execute --dry-run
    assert _run_cli(
        ["files", "undo", "--list", "--execute"], cwd=tmp_path, state_root=state
    ).returncode == int(ExitCode.USAGE_ERROR)
    assert _run_cli(
        ["files", "rename", str(proj), "--lowercase", "--execute", "--dry-run"],
        cwd=tmp_path,
        state_root=state,
    ).returncode == int(ExitCode.USAGE_ERROR)

    # Preview CLI leaves filesystem & journal state untouched
    r_p = _run_cli(
        [
            "files",
            "rename",
            str(proj),
            "--lowercase",
            "--replace-spaces",
            "-",
            "--dry-run",
            "--format",
            "json",
        ],
        cwd=tmp_path,
        state_root=state,
    )
    assert r_p.returncode == int(ExitCode.SUCCESS) and r_p.stderr == ""
    assert (proj / "Draft Report.txt").exists() and not state.exists()

    # Execute rename CLI
    r_e = _run_cli(
        [
            "files",
            "rename",
            str(proj),
            "--lowercase",
            "--replace-spaces",
            "-",
            "--execute",
            "--format",
            "json",
        ],
        cwd=tmp_path,
        state_root=state,
    )
    assert r_e.returncode == int(ExitCode.SUCCESS)
    assert (proj / "draft-report.txt").read_bytes() == b"REPORT"

    # Undo CLI with mismatched --target scope REFUSES!
    other_dir = tmp_path / "other"
    other_dir.mkdir()
    r_bad_scope = _run_cli(
        [
            "files",
            "undo",
            "--last",
            "--target",
            str(other_dir),
            "--execute",
        ],
        cwd=tmp_path,
        state_root=state,
    )
    assert r_bad_scope.returncode == int(ExitCode.SAFETY_REFUSAL)
    assert (proj / "draft-report.txt").exists()

    # Undo CLI --last --execute restores original file cleanly
    r_u = _run_cli(
        ["files", "undo", "--last", "--execute", "--format", "json"],
        cwd=tmp_path,
        state_root=state,
    )
    assert r_u.returncode == int(ExitCode.SUCCESS)
    assert _sha(proj / "Draft Report.txt") == sha_orig

    # List CLI shows undone status accurately
    r_l = _run_cli(
        ["files", "undo", "--list", "--format", "json"], cwd=tmp_path, state_root=state
    )
    assert r_l.returncode == int(ExitCode.SUCCESS)
    ld = json.loads(r_l.stdout)["data"]
    assert ld["transactions_count"] == 1
    assert ld["transactions"][0]["status"] == "undone"

    assert CliRunner().invoke(app, ["files", "rename", "--help"]).exit_code == 0
    assert CliRunner().invoke(app, ["files", "undo", "--help"]).exit_code == 0
