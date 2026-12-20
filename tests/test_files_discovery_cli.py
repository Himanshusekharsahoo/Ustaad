"""Batch 06A.3 CLI functional and regression tests for files find/large/size."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from tests._cli_helpers import python_executable

from ustaad.cli import compose
from ustaad.exit_codes import ExitCode


def _run_cli(args: list[str], *, cwd: Path) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["NO_COLOR"] = "1"
    return subprocess.run(
        [python_executable(), "-m", "ustaad", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def _snapshot(root: Path) -> dict[str, tuple[str, int]]:
    return {
        p.relative_to(root).as_posix(): (
            hashlib.sha256(p.read_bytes()).hexdigest(),
            p.stat().st_mtime_ns,
        )
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def test_files_cli_help_registry_default_target_and_nonrecursive(
    tmp_path: Path,
) -> None:
    """Verify CLI help surfaces, registry descriptors, default '.', and depth."""
    reg = compose()
    for cid in ("files.find", "files.large", "files.size"):
        desc = reg.entries[cid]
        assert "json" in desc.formats
    assert reg.entries["files.inspect"].capabilities.recursive is False

    # --help surfaces (including no unintended '--sort created')
    for args in (
        ["--help"],
        ["files", "--help"],
        ["files", "find", "--help"],
        ["files", "large", "--help"],
        ["files", "size", "--help"],
    ):
        hp = _run_cli(args, cwd=tmp_path)
        assert hp.returncode == int(ExitCode.SUCCESS)
        assert hp.stderr == ""

    # S49 & S50: default target '.' + non-recursive directory discovery works via CLI
    (tmp_path / "top.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "empty_top").mkdir()
    nested = tmp_path / "nested"
    nested.mkdir()
    (nested / "deep.py").write_text("y = 2\n", encoding="utf-8")

    find_nr = _run_cli(["files", "find", "--format", "json"], cwd=tmp_path)
    assert find_nr.returncode == int(ExitCode.SUCCESS)
    assert find_nr.stderr == ""
    d_find = json.loads(find_nr.stdout)["data"]
    assert {it["path"] for it in d_find["items"]} == {"top.py", "empty_top", "nested"}

    large_nr = _run_cli(
        ["files", "large", "--min-size", "1B", "--format", "json"], cwd=tmp_path
    )
    assert large_nr.returncode == int(ExitCode.SUCCESS)
    assert [it["path"] for it in json.loads(large_nr.stdout)["data"]["files"]] == [
        "top.py"
    ]

    size_nr = _run_cli(["files", "size", "--format", "json"], cwd=tmp_path)
    assert size_nr.returncode == int(ExitCode.SUCCESS)
    assert json.loads(size_nr.stdout)["data"]["files"] == 1


def test_files_cli_find_large_size_end_to_end_and_integrity(tmp_path: Path) -> None:
    """Verify find/large/size end-to-end CLI, filters, JSON schemas, integrity."""
    proj = tmp_path / "cli_proj"
    sub = proj / "sub"
    sub.mkdir(parents=True)
    (proj / ".gitignore").write_text("*.ignored\n", encoding="utf-8")
    (proj / "Makefile").write_bytes(b"all:\n")  # 5 B
    (proj / "root.py").write_bytes(b"ab")  # 2 B
    (proj / "zero.py").write_bytes(b"")  # 0 B
    (proj / ".hidden.py").write_bytes(b"h" * 12)  # 12 B
    (proj / "drop.ignored").write_bytes(b"ignored")
    (proj / "truly_empty").mkdir()
    h_only = proj / "hidden_only"
    h_only.mkdir()
    (h_only / ".secret").write_bytes(b"s")
    (sub / "app.py").write_bytes(b"x" * 20)  # 20 B
    (sub / "data.json").write_bytes(b"y" * 30)  # 30 B

    now = datetime.now(UTC)
    old_ts = (now - timedelta(days=5)).timestamp()
    os.utime(proj / "Makefile", (old_ts, old_ts))
    snap_before = _snapshot(proj)

    # S51, S52, S65: recursive find + filters + empty dir accuracy + no false redaction
    res_emp = _run_cli(
        ["files", "find", str(proj), "--recursive", "--empty"], cwd=tmp_path
    )
    assert res_emp.returncode == int(ExitCode.SUCCESS)
    assert "truly_empty" in res_emp.stdout
    assert "zero.py" in res_emp.stdout
    assert "hidden_only (" not in res_emp.stdout
    assert "Skipped             drop.ignored: gitignore" in res_emp.stdout

    # S53 & S54: size, sort, limit, modified-within + JSON schema (S69)
    res_find_json = _run_cli(
        [
            "files",
            "find",
            str(proj),
            "--recursive",
            "--type",
            "file",
            "--min-size",
            "2B",
            "--max-size",
            "25B",
            "--modified-within",
            "1d",
            "--sort",
            "size",
            "--descending",
            "--limit",
            "2",
            "--include-hidden",
            "--format",
            "json",
        ],
        cwd=tmp_path,
    )
    assert res_find_json.returncode == int(ExitCode.SUCCESS)
    env_find = json.loads(res_find_json.stdout)
    assert env_find["schema_version"] == "1.0"
    assert env_find["command_id"] == "files.find"
    assert [it["path"] for it in env_find["data"]["items"]] == [
        "sub/app.py",
        ".hidden.py",
    ]
    assert (
        env_find["data"]["matched_entries"] == 4
    )  # sub/app.py, .hidden.py, .gitignore, root.py
    assert env_find["data"]["omitted_entries"] == 2
    assert env_find["data"]["truncated"] is True

    # S54 / capability-aware --created-within verification
    sample_stat = (proj / "sub" / "app.py").lstat()
    has_creation_ts = (
        (
            isinstance(getattr(sample_stat, "st_birthtime_ns", None), int)
            and getattr(sample_stat, "st_birthtime_ns", 0) > 0
        )
        or (
            isinstance(getattr(sample_stat, "st_birthtime", None), (int, float))
            and getattr(sample_stat, "st_birthtime", 0) > 0
        )
        or (os.name == "nt" and getattr(sample_stat, "st_ctime_ns", 0) > 0)
    )

    created_args = [
        "files",
        "find",
        str(proj),
        "--recursive",
        "--type",
        "file",
        "--min-size",
        "2B",
        "--max-size",
        "25B",
        "--modified-within",
        "1d",
        "--created-within",
        "1d",
        "--sort",
        "size",
        "--descending",
        "--limit",
        "2",
        "--include-hidden",
    ]
    res_created_json = _run_cli([*created_args, "--format", "json"], cwd=tmp_path)
    assert res_created_json.returncode == int(ExitCode.SUCCESS)
    env_created = json.loads(res_created_json.stdout)
    if has_creation_ts:
        assert [it["path"] for it in env_created["data"]["items"]] == [
            "sub/app.py",
            ".hidden.py",
        ]
        assert env_created["data"]["matched_entries"] == 4
        assert env_created["data"]["omitted_entries"] == 2
        assert env_created["data"]["truncated"] is True
        assert env_created["data"]["created_metadata_unavailable"] == 0
    else:
        assert env_created["data"]["items"] == []
        assert env_created["data"]["matched_entries"] == 0
        assert env_created["data"]["created_metadata_unavailable"] >= 4
        assert env_created["data"]["indeterminate_count"] >= 4
        assert any(
            item["reason"] == "unavailable-creation-time"
            for item in env_created["data"]["indeterminate"]
        )
        assert any(
            "Creation time metadata was unavailable" in msg
            for msg in env_created["limitations"]
        )
        assert any(
            "Creation time metadata was unavailable" in msg
            for msg in env_created["warnings"]
        )
        res_created_human = _run_cli(created_args, cwd=tmp_path)
        assert res_created_human.returncode == int(ExitCode.SUCCESS)
        assert "Creation time metadata was unavailable" in res_created_human.stdout

    # S54: modified-before / modified-after ISO timestamp filtering
    after_iso = (now - timedelta(days=6)).strftime("%Y-%m-%dT%H:%M:%SZ")
    before_iso = (now - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    res_ts = _run_cli(
        [
            "files",
            "find",
            str(proj),
            "--modified-after",
            after_iso,
            "--modified-before",
            before_iso,
            "--format",
            "json",
        ],
        cwd=tmp_path,
    )
    assert [it["path"] for it in json.loads(res_ts.stdout)["data"]["items"]] == [
        "Makefile"
    ]

    # S56 & S57: files large + truncation warning + top 0
    res_lg = _run_cli(
        ["files", "large", str(proj), "--recursive", "--min-size", "5B", "--top", "2"],
        cwd=tmp_path,
    )
    assert res_lg.returncode == int(ExitCode.SUCCESS)
    assert "Displayed top 2 of 3 qualifying files." in res_lg.stdout
    assert "WARNINGS\n  [redacted]" not in res_lg.stdout

    res_lg0 = _run_cli(
        [
            "files",
            "large",
            str(proj),
            "--recursive",
            "--min-size",
            "5B",
            "--top",
            "0",
            "--format",
            "json",
        ],
        cwd=tmp_path,
    )
    d_lg0 = json.loads(res_lg0.stdout)["data"]
    assert d_lg0["qualifying_files"] == 3
    assert d_lg0["qualifying_bytes"] == 55
    assert d_lg0["returned_files"] == 0
    assert d_lg0["largest_file"]["path"] == "sub/data.json"

    # S58-S60: files size directory ("."), ext ([none]), category, bucket, zero-pct
    res_sz_dir = _run_cli(
        [
            "files",
            "size",
            str(proj),
            "--recursive",
            "--by",
            "directory",
            "--format",
            "json",
        ],
        cwd=tmp_path,
    )
    d_sz = json.loads(res_sz_dir.stdout)["data"]
    dir_map = {g["name"]: g for g in d_sz["groups"]}
    assert dir_map["."]["bytes"] == 7  # Makefile (5) + root.py (2) + zero.py (0)
    assert dir_map["sub"]["bytes"] == 50  # sub/app.py (20) + sub/data.json (30)

    res_sz_ext = _run_cli(
        [
            "files",
            "size",
            str(proj),
            "--recursive",
            "--by",
            "extension",
            "--format",
            "json",
        ],
        cwd=tmp_path,
    )
    ext_map = {g["name"]: g for g in json.loads(res_sz_ext.stdout)["data"]["groups"]}
    assert ext_map["[none]"]["bytes"] == 5

    res_sz_cat = _run_cli(
        [
            "files",
            "size",
            str(proj),
            "--recursive",
            "--by",
            "category",
            "--format",
            "json",
        ],
        cwd=tmp_path,
    )
    cat_map = {g["name"]: g for g in json.loads(res_sz_cat.stdout)["data"]["groups"]}
    assert cat_map["source"]["bytes"] == 22
    assert cat_map["data"]["bytes"] == 30

    res_sz_bkt = _run_cli(
        [
            "files",
            "size",
            str(proj),
            "--recursive",
            "--by",
            "bucket",
            "--format",
            "json",
        ],
        cwd=tmp_path,
    )
    bkt_map = {g["name"]: g for g in json.loads(res_sz_bkt.stdout)["data"]["groups"]}
    assert set(bkt_map) == {"Empty", "Tiny"}

    # Zero-byte single-file or dir percentage safety
    z_only = tmp_path / "z_only"
    z_only.mkdir()
    (z_only / "z").write_bytes(b"")
    res_z_cli = _run_cli(["files", "size", str(z_only)], cwd=tmp_path)
    assert res_z_cli.returncode == int(ExitCode.SUCCESS)
    assert "N/A" in res_z_cli.stdout

    # Single file target on files find
    res_single = _run_cli(
        ["files", "find", str(proj / "root.py"), "--format", "json"], cwd=tmp_path
    )
    assert res_single.returncode == int(ExitCode.SUCCESS)
    assert len(json.loads(res_single.stdout)["data"]["items"]) == 1

    # Complete JSON fields verified (target, filters, eligible/matched/returned, bytes)
    assert "filters" in env_find["data"]
    assert env_find["data"]["eligible_entries"] >= 4
    assert "total_matched_bytes" in env_find["data"]
    assert "total_analyzed_bytes" in json.loads(res_lg0.stdout)["data"]

    # Source files & mtimes unchanged
    assert _snapshot(proj) == snap_before


def test_files_cli_error_exit_codes_symlinks_and_stream_routing(tmp_path: Path) -> None:
    """Verify CLI exit codes (2/3/4), symlink non-dereference, and ANSI-free streams."""
    proj = tmp_path / "err_proj"
    proj.mkdir()
    (proj / ".git").mkdir()
    (proj / "real.py").write_text("x=1\n", encoding="utf-8")

    # Usage errors (including unapproved '--sort created') -> exit 2 on stderr
    invalid_cases = [
        ["files", "find", str(proj), "--type", "invalid"],
        ["files", "find", str(proj), "--sort", "bogus"],
        ["files", "find", str(proj), "--sort", "created"],
        ["files", "find", str(proj), "--limit", "-1"],
        ["files", "find", str(proj), "--min-size", "not-a-size"],
        ["files", "find", str(proj), "--min-size", "10B", "--max-size", "5B"],
        ["files", "find", str(proj), "--modified-within", "5y"],
        ["files", "find", str(proj), "--modified-within", "bad"],
        ["files", "find", str(proj), "--created-within", "bad"],
        ["files", "find", str(proj), "--modified-before", "2026-12-16T00:00:00"],
        ["files", "find", str(proj), "--modified-before", "not-a-timestamp"],
        [
            "files",
            "find",
            str(proj),
            "--modified-after",
            "2026-12-16T10:00:00Z",
            "--modified-before",
            "2026-12-16T09:00:00Z",
        ],
        ["files", "large", str(proj), "--min-size", "bad", "--top", "5"],
        ["files", "large", str(proj), "--top", "-1"],
        ["files", "size", str(proj), "--by", "owner"],
        ["files", "size", str(proj), "--top", "-1"],
    ]
    for args in invalid_cases:
        res = _run_cli(args, cwd=tmp_path)
        assert res.returncode == int(ExitCode.USAGE_ERROR), args
        assert res.stdout == ""
        assert res.stderr != ""

    # S61 & S62: missing -> exit 3, protected / unsafe -> exit 4 on stderr
    for subcmd in ("find", "large", "size"):
        miss = _run_cli(["files", subcmd, str(tmp_path / "missing")], cwd=tmp_path)
        assert miss.returncode == int(ExitCode.INPUT_ERROR)
        assert miss.stdout == ""
        assert miss.stderr != ""

        prot = _run_cli(["files", subcmd, str(proj / ".git")], cwd=tmp_path)
        assert prot.returncode == int(ExitCode.SAFETY_REFUSAL)
        assert prot.stdout == ""
        assert prot.stderr != ""

        unsafe = _run_cli(["files", subcmd, "NUL.txt"], cwd=tmp_path)
        assert unsafe.returncode == int(ExitCode.SAFETY_REFUSAL)
        assert unsafe.stdout == ""

    # S63 & S68: symlink target refused by CLI (not dereferenced) and no ANSI escapes
    link = proj / "sym"
    try:
        link.symlink_to(proj / "real.py")
    except OSError:
        pass
    else:
        sym_res = _run_cli(["files", "find", str(link)], cwd=tmp_path)
        assert sym_res.returncode == int(ExitCode.SAFETY_REFUSAL)
        assert sym_res.stdout == ""
        assert "\x1b[" not in sym_res.stderr


def test_files_cli_inprocess_find_large_size_dispatch(tmp_path: Path) -> None:
    """In-process CliRunner coverage for files find, large, size command wiring."""
    from typer.testing import CliRunner

    from ustaad.cli import app

    proj = tmp_path / "inproc_proj"
    sub = proj / "sub"
    sub.mkdir(parents=True)
    (proj / "a.py").write_text("print(1)\n", encoding="utf-8")
    (sub / "b.json").write_text("{}\n", encoding="utf-8")
    (sub / "empty_dir").mkdir()

    runner = CliRunner()
    assert runner.invoke(
        app,
        [
            "files",
            "find",
            str(proj),
            "--recursive",
            "--ext",
            "py",
            "--name",
            "*.py",
            "--min-size",
            "1B",
            "--max-size",
            "100B",
            "--modified-within",
            "1d",
            "--created-within",
            "1d",
            "--sort",
            "name",
        ],
    ).exit_code == int(ExitCode.SUCCESS)
    assert runner.invoke(
        app,
        [
            "files",
            "find",
            str(proj),
            "--recursive",
            "--empty",
            "--format",
            "json",
        ],
    ).exit_code == int(ExitCode.SUCCESS)
    assert runner.invoke(
        app,
        [
            "files",
            "large",
            str(proj),
            "--recursive",
            "--min-size",
            "1B",
            "--top",
            "5",
            "--ext",
            "py",
        ],
    ).exit_code == int(ExitCode.SUCCESS)
    assert runner.invoke(
        app,
        [
            "files",
            "size",
            str(proj),
            "--recursive",
            "--by",
            "directory",
            "--top",
            "10",
            "--format",
            "json",
        ],
    ).exit_code == int(ExitCode.SUCCESS)
    assert runner.invoke(
        app, ["files", "find", str(proj), "--type", "invalid"]
    ).exit_code == int(ExitCode.USAGE_ERROR)


def test_focused_authorization_and_effective_depth_bounds(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Instrument scandir & grants to prove non-recursive depth & grant boundaries."""
    from typer.testing import CliRunner

    import ustaad.cli as cli_mod
    from ustaad.cli import app
    from ustaad.core import Effect, Mode
    from ustaad.core.contracts import ExecutionContext, Grants
    from ustaad.utilities.files import InventoryOptions, run_find, run_large, run_size

    proj = tmp_path / "depth_proj"
    sub = proj / "sub"
    grand = sub / "grand"
    grand.mkdir(parents=True)
    top_f = proj / "top.py"
    top_f.write_bytes(b"12345")
    (sub / "child.py").write_bytes(b"1234567890")
    (grand / "grandchild.py").write_bytes(b"123456789012345")
    (proj / "empty_sub").mkdir()

    # 1. Instrument os.scandir: non-recursive find/large/size skip grandchildren
    scanned_paths: list[Path] = []
    real_scandir = os.scandir

    def _spy_scandir(p: Any) -> Any:
        scanned_paths.append(Path(p))
        return real_scandir(p)

    ctx_dir = ExecutionContext(
        "files.find",
        proj,
        proj,
        Mode.INSPECT,
        Grants(frozenset({Effect.READ}), frozenset({proj}), True),
    )
    with monkeypatch.context() as m:
        m.setattr(os, "scandir", _spy_scandir)
        res_f = run_find(ctx_dir, ".", InventoryOptions(recursive=False))
        res_f_emp = run_find(
            ctx_dir, ".", InventoryOptions(recursive=False), empty=True
        )
        res_l = run_large(ctx_dir, ".", InventoryOptions(recursive=False), minimum=1)
        res_s = run_size(ctx_dir, ".", InventoryOptions(recursive=False))

    assert res_f.errors == ()
    assert res_l.errors == ()
    assert res_s.errors == ()
    # No descendant (child.py, grand, grandchild.py) is ever discovered or scanned
    for res in (res_f, res_l, res_s):
        assert "child.py" not in str(res.data)
        assert "grandchild.py" not in str(res.data)
    assert dict(res_f.data)["discovered_entries"] == 3  # top.py, sub, empty_sub
    assert [
        it["path"]
        for it in dict(res_f_emp.data)["items"]  # type: ignore[index]
    ] == ["empty_sub"]
    assert grand not in scanned_paths

    # 2. Instrument CLI dispatch: single-file & inspect receive recursive=False grants
    captured_grants: list[tuple[str, Grants, bool]] = []

    def _fake_dispatch(
        _registry: Any,
        key: str,
        data: Any,
        *,
        grants: Grants,
        **_kwargs: Any,
    ) -> ExitCode:
        captured_grants.append((key, grants, bool(data.get("recursive", False))))
        return ExitCode.SUCCESS

    runner = CliRunner()
    with monkeypatch.context() as m:
        m.setattr(cli_mod, "dispatch", _fake_dispatch)
        assert runner.invoke(app, ["files", "find", str(top_f)]).exit_code == 0
        assert runner.invoke(app, ["files", "large", str(top_f)]).exit_code == 0
        assert runner.invoke(app, ["files", "size", str(top_f)]).exit_code == 0
        assert runner.invoke(app, ["files", "inspect", str(top_f)]).exit_code == 0
        assert runner.invoke(app, ["files", "inspect", str(proj)]).exit_code == 0

        link = proj / "sym_link"
        try:
            link.symlink_to(proj)
        except OSError:
            pass
        else:
            assert runner.invoke(app, ["files", "find", str(link)]).exit_code == 0

    for _cmd_id, gr, _req_rec in captured_grants:
        assert gr.recursive is False

    # 3. Direct engine calls on directory with Grants(recursive=False) fail closed
    non_rec = ExecutionContext(
        "files.find",
        proj,
        proj,
        Mode.INSPECT,
        Grants(frozenset({Effect.READ}), frozenset({proj}), False),
    )
    for blocked in (
        run_find(non_rec, ".", InventoryOptions(recursive=False)),
        run_find(non_rec, ".", InventoryOptions(recursive=True)),
        run_large(non_rec, ".", InventoryOptions(recursive=False), minimum=1),
        run_size(non_rec, ".", InventoryOptions(recursive=False)),
    ):
        assert blocked.errors[0].code == ExitCode.SAFETY_REFUSAL
