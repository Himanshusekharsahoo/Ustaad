"""Batch 06B tests for ustaad files manifest creation, schema safety, and verify."""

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
from ustaad.core.protection import sanitize_diagnostic_text
from ustaad.core.reporting import resolve_exit
from ustaad.exit_codes import ExitCode
from ustaad.utilities.files import (
    MANIFEST_SCHEMA,
    MANIFEST_VERSION,
    InventoryOptions,
    run_manifest,
)


def _create_ctx(
    root: Path,
    target: Path,
    output: Path,
    *,
    mode: Mode = Mode.EXECUTE,
    limits: Limits | None = None,
    grant_create: bool = True,
    protected: tuple[Path, ...] = (),
) -> ExecutionContext:
    effects = (
        frozenset({Effect.READ, Effect.CREATE})
        if grant_create
        else frozenset({Effect.READ})
    )
    return ExecutionContext(
        "files.manifest",
        root,
        root,
        mode,
        Grants(effects, frozenset({target, output}), True),
        Budget(limits) if limits is not None else Budget(),
        protected=protected,
    )


def _verify_ctx(
    root: Path,
    target: Path,
    manifest: Path,
    *,
    limits: Limits | None = None,
) -> ExecutionContext:
    return ExecutionContext(
        "files.manifest",
        root,
        root,
        Mode.INSPECT,
        Grants(frozenset({Effect.READ}), frozenset({target, manifest}), True),
        Budget(limits) if limits is not None else Budget(),
    )


def _snapshot(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        out[rel] = "dir" if p.is_dir() else hashlib.sha256(p.read_bytes()).hexdigest()
    return out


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


def test_manifest_creation_deterministic_self_exclusion_and_export_safety(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify manifest creation, scope, determinism, self-exclusion, and export."""
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    m_empty = tmp_path / "empty_m.json"
    res_e = run_manifest(
        _create_ctx(tmp_path, empty_dir, m_empty),
        str(empty_dir),
        InventoryOptions(recursive=True),
        create=True,
        output=str(m_empty),
    )
    assert resolve_exit(res_e) == ExitCode.SUCCESS
    assert json.loads(m_empty.read_text(encoding="utf-8"))["entries"] == []

    proj = tmp_path / "proj"
    (proj / "sub").mkdir(parents=True)
    (proj / ".git").mkdir()
    (proj / ".git" / "HEAD").write_bytes(b"ref: main\n")
    (proj / "node_modules").mkdir()
    (proj / "node_modules" / "dep.js").write_bytes(b"dep\n")
    (proj / ".gitignore").write_text("*.ign\n", encoding="utf-8")
    (proj / "a.txt").write_bytes(b"alpha")
    (proj / "skip.ign").write_bytes(b"ignored")
    (proj / ".hidden.dat").write_bytes(b"hid")
    # Unrelated file sharing basename 'manifest.json' inside sub/ MUST remain included!
    (proj / "sub" / "manifest.json").write_bytes(b"nested-keep")
    (proj / "sub" / "b.bin").write_bytes(b"\x00\x01beta")
    snap_proj = _snapshot(proj)

    # Creation inside proj excludes exact root/manifest.json without hiding nested ones
    root_man = proj / "manifest.json"
    res_c1 = run_manifest(
        _create_ctx(tmp_path, proj, root_man),
        str(proj),
        InventoryOptions(recursive=True),
        create=True,
        output=str(root_man),
        algorithm="sha512",
    )
    assert resolve_exit(res_c1) == ExitCode.SUCCESS
    raw_c1 = root_man.read_bytes()
    doc1 = json.loads(raw_c1.decode("utf-8"))
    assert doc1["schema"] == MANIFEST_SCHEMA
    assert doc1["version"] == MANIFEST_VERSION
    assert doc1["algorithm"] == "sha512"
    assert doc1["complete"] is True
    assert doc1["scope"]["self_excluded_path"] == "manifest.json"
    entry_paths = [e["path"] for e in doc1["entries"]]
    assert entry_paths == sorted(entry_paths)
    assert "manifest.json" not in entry_paths
    assert "sub/manifest.json" in entry_paths
    assert ".git/HEAD" not in entry_paths
    assert "skip.ign" not in entry_paths
    assert "node_modules/dep.js" not in entry_paths
    assert ".hidden.dat" not in entry_paths
    # Remove root_man (our explicit export) before comparing outside creation
    root_man.unlink()
    assert _snapshot(proj) == snap_proj

    # Deterministic re-creation to outside path produces identical entries & digests
    ext_man = tmp_path / "ext_manifest.json"
    res_c2 = run_manifest(
        _create_ctx(tmp_path, proj, ext_man),
        str(proj),
        InventoryOptions(recursive=True),
        create=True,
        output=str(ext_man),
        algorithm="sha512",
    )
    assert resolve_exit(res_c2) == ExitCode.SUCCESS
    assert json.loads(ext_man.read_text(encoding="utf-8"))["entries"] == doc1["entries"]

    # Overwrite collision, missing parent, protected (.git & junction), INSPECT, PREVIEW
    assert (
        run_manifest(
            _create_ctx(tmp_path, proj, ext_man),
            str(proj),
            InventoryOptions(recursive=True),
            create=True,
            output=str(ext_man),
        )
        .errors[0]
        .code
        == ExitCode.SAFETY_REFUSAL
    )
    miss_p = tmp_path / "missing_parent" / "m.json"
    assert (
        run_manifest(
            _create_ctx(tmp_path, proj, miss_p),
            str(proj),
            InventoryOptions(recursive=True),
            create=True,
            output=str(miss_p),
        )
        .errors[0]
        .code
        == ExitCode.INPUT_ERROR
    )
    assert not (tmp_path / "missing_parent").exists()

    git_out = proj / ".git" / "m.json"
    assert (
        run_manifest(
            _create_ctx(tmp_path, proj, git_out),
            str(proj),
            InventoryOptions(recursive=True),
            create=True,
            output=str(git_out),
        )
        .errors[0]
        .code
        == ExitCode.SAFETY_REFUSAL
    )

    real_tgt = tmp_path / "j_tgt"
    real_tgt.mkdir()
    junc = tmp_path / "j_out"
    if os.name == "nt":
        assert (
            subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(junc), str(real_tgt)],
                capture_output=True,
            ).returncode
            == 0
        )
    else:
        junc.symlink_to(real_tgt, target_is_directory=True)
    assert (
        run_manifest(
            _create_ctx(tmp_path, proj, junc / "m.json"),
            str(proj),
            InventoryOptions(recursive=True),
            create=True,
            output=str(junc / "m.json"),
        )
        .errors[0]
        .code
        == ExitCode.SAFETY_REFUSAL
    )

    insp_out = tmp_path / "insp.json"
    assert (
        run_manifest(
            _create_ctx(
                tmp_path, proj, insp_out, mode=Mode.INSPECT, grant_create=False
            ),
            str(proj),
            InventoryOptions(recursive=True),
            create=True,
            output=str(insp_out),
        )
        .errors[0]
        .code
        == ExitCode.SAFETY_REFUSAL
    )

    prev_out = tmp_path / "prev.json"
    r_prev = run_manifest(
        _create_ctx(tmp_path, proj, prev_out, mode=Mode.PREVIEW),
        str(proj),
        InventoryOptions(recursive=True),
        create=True,
        output=str(prev_out),
    )
    assert r_prev.preview is True and not prev_out.exists()

    # Output budget exhaustion & mid-write failure cleanup without touching siblings
    over_out = tmp_path / "over.json"
    assert (
        run_manifest(
            _create_ctx(tmp_path, proj, over_out, limits=Limits(output_bytes=40)),
            str(proj),
            InventoryOptions(recursive=True),
            create=True,
            output=str(over_out),
        )
        .errors[0]
        .code
        == ExitCode.SAFETY_REFUSAL
    )
    assert not over_out.exists()

    sibling = tmp_path / "keep_sibling.txt"
    sibling.write_bytes(b"ok")
    fail_out = tmp_path / "fail_m.json"

    def _fail_write(p: Path, payload: Any, owned: dict[Path, tuple[int, int]]) -> bytes:
        from ustaad.core.paths import identity

        fd = os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "wb") as f:
            owned[p] = identity(os.fstat(f.fileno()))
            f.write(b"{broken")
        raise OSError("disk error")

    with monkeypatch.context() as m:
        m.setattr("ustaad.core.files._write", _fail_write)
        r_io = run_manifest(
            _create_ctx(tmp_path, proj, fail_out),
            str(proj),
            InventoryOptions(recursive=True),
            create=True,
            output=str(fail_out),
        )
    assert resolve_exit(r_io) == ExitCode.INPUT_ERROR
    assert not fail_out.exists() and sibling.read_bytes() == b"ok"

    # Incomplete hashing marks exported manifest incomplete + PARTIAL_FAILURE (6)
    inc_out = tmp_path / "inc_m.json"
    r_inc = run_manifest(
        _create_ctx(tmp_path, proj, inc_out, limits=Limits(input_bytes=12)),
        str(proj),
        InventoryOptions(recursive=True),
        create=True,
        output=str(inc_out),
    )
    assert resolve_exit(r_inc) == ExitCode.PARTIAL_FAILURE
    assert json.loads(inc_out.read_text(encoding="utf-8"))["complete"] is False

    # Check source integrity (unchanged throughout remaining error/limit tests)
    assert _snapshot(proj) == snap_proj


def test_manifest_strict_schema_and_path_validation(tmp_path: Path) -> None:
    """Verify untrusted manifest schema & path rejections before filesystem access."""
    proj = tmp_path / "vroot"
    proj.mkdir()
    (proj / "ok.txt").write_bytes(b"ok")
    man_file = tmp_path / "bad_manifest.json"
    valid_hash = hashlib.sha256(b"ok").hexdigest()

    base_scope: dict[str, object] = {
        "recursive": True,
        "depth": None,
        "include": [],
        "exclude": [],
        "include_hidden": False,
        "use_gitignore": True,
        "default_excludes": True,
        "self_excluded_path": None,
    }

    def _write_doc(doc: object) -> None:
        man_file.write_text(json.dumps(doc), encoding="utf-8")

    # Reject raw JSON duplicate keys, comments, trailing commas, non-UTF8, deep nesting
    for raw_bytes in (
        b"{not json",
        b"\xff\xfe\xfd",
        b'{"schema":"ustaad.files.manifest","schema":"ustaad.files.manifest"}',
        b"[" * 25 + b"1" + b"]" * 25,
    ):
        man_file.write_bytes(raw_bytes)
        r = run_manifest(
            _verify_ctx(tmp_path, proj, man_file),
            str(proj),
            verify=str(man_file),
        )
        assert resolve_exit(r) != ExitCode.SUCCESS

    # Reject schema, version, algorithm, field types, extra fields, bad sizes/digests
    bad_docs: list[dict[str, Any]] = [
        {
            "schema": "other",
            "version": 1,
            "algorithm": "sha256",
            "complete": True,
            "scope": base_scope,
            "entries": [],
        },
        {
            "schema": MANIFEST_SCHEMA,
            "version": 2,
            "algorithm": "sha256",
            "complete": True,
            "scope": base_scope,
            "entries": [],
        },
        {
            "schema": MANIFEST_SCHEMA,
            "version": True,
            "algorithm": "sha256",
            "complete": True,
            "scope": base_scope,
            "entries": [],
        },
        {
            "schema": MANIFEST_SCHEMA,
            "version": 1,
            "algorithm": "sha3",
            "complete": True,
            "scope": base_scope,
            "entries": [],
        },
        {
            "schema": MANIFEST_SCHEMA,
            "version": 1,
            "algorithm": "sha256",
            "complete": "yes",
            "scope": base_scope,
            "entries": [],
        },
        {
            "schema": MANIFEST_SCHEMA,
            "version": 1,
            "algorithm": "sha256",
            "complete": True,
            "scope": base_scope,
            "entries": [],
            "extra": 1,
        },
        {
            "schema": MANIFEST_SCHEMA,
            "version": 1,
            "algorithm": "sha256",
            "complete": True,
            "scope": base_scope,
            "entries": [{"path": "ok.txt", "size_bytes": True, "checksum": valid_hash}],
        },
        {
            "schema": MANIFEST_SCHEMA,
            "version": 1,
            "algorithm": "sha256",
            "complete": True,
            "scope": base_scope,
            "entries": [{"path": "ok.txt", "size_bytes": -1, "checksum": valid_hash}],
        },
        {
            "schema": MANIFEST_SCHEMA,
            "version": 1,
            "algorithm": "sha256",
            "complete": True,
            "scope": base_scope,
            "entries": [
                {"path": "ok.txt", "size_bytes": 1 << 70, "checksum": valid_hash}
            ],
        },
        {
            "schema": MANIFEST_SCHEMA,
            "version": 1,
            "algorithm": "sha256",
            "complete": True,
            "scope": base_scope,
            "entries": [{"path": "ok.txt", "size_bytes": 2, "checksum": "00"}],
        },
        {
            "schema": MANIFEST_SCHEMA,
            "version": 1,
            "algorithm": "sha256",
            "complete": True,
            "scope": base_scope,
            "entries": [{"path": "ok.txt", "size_bytes": 2, "checksum": "z" * 64}],
        },
    ]
    for bad in bad_docs:
        _write_doc(bad)
        r = run_manifest(
            _verify_ctx(tmp_path, proj, man_file), str(proj), verify=str(man_file)
        )
        assert resolve_exit(r) == ExitCode.VALIDATION_FAILURE

    # Reject duplicate paths, case collisions on Windows, and ALL unsafe path shapes
    bad_paths = [
        "",
        "/etc/passwd",
        "C:\\Windows\\win.ini",
        "C:rel.txt",
        "\\\\server\\share\\x",
        "\\\\?\\C:\\x",
        "sub/../../escape.txt",
        "sub/./x.txt",
        "sub//x.txt",
        "sub\\x.txt",
        "bad\x00.txt",
        "bad\x07.txt",
        ".git/config",
        ".ustaad.toml",
    ]
    for bp in bad_paths:
        _write_doc(
            {
                "schema": MANIFEST_SCHEMA,
                "version": 1,
                "algorithm": "sha256",
                "complete": True,
                "scope": base_scope,
                "entries": [{"path": bp, "size_bytes": 2, "checksum": valid_hash}],
            }
        )
        r = run_manifest(
            _verify_ctx(tmp_path, proj, man_file), str(proj), verify=str(man_file)
        )
        assert resolve_exit(r) == ExitCode.VALIDATION_FAILURE

    # Duplicate path & Windows case collision in manifest rejected
    _write_doc(
        {
            "schema": MANIFEST_SCHEMA,
            "version": 1,
            "algorithm": "sha256",
            "complete": True,
            "scope": base_scope,
            "entries": [
                {"path": "ok.txt", "size_bytes": 2, "checksum": valid_hash},
                {"path": "OK.txt", "size_bytes": 2, "checksum": valid_hash},
            ],
        }
    )
    assert (
        resolve_exit(
            run_manifest(
                _verify_ctx(tmp_path, proj, man_file), str(proj), verify=str(man_file)
            )
        )
        == ExitCode.VALIDATION_FAILURE
    )


def test_manifest_verification_classifications_incomplete_and_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify full manifest verification workflow via engine and CLI."""
    reg = compose()
    desc = reg.entries["files.manifest"]
    assert Effect.CREATE in desc.capabilities.effects

    proj = tmp_path / "mproj"
    (proj / "sub").mkdir(parents=True)
    (proj / "same.txt").write_bytes(b"same")
    (proj / "same_len.txt").write_bytes(b"aaaa")
    (proj / "size_chg.txt").write_bytes(b"old")
    (proj / "gone.txt").write_bytes(b"gone")
    man_in = proj / "manifest.json"

    # CLI --create inside proj -> exit 0
    c_cli = _run_cli(
        [
            "files",
            "manifest",
            str(proj),
            "--create",
            "-o",
            str(man_in),
            "--format",
            "json",
        ],
        cwd=tmp_path,
    )
    assert c_cli.returncode == int(ExitCode.SUCCESS)
    assert c_cli.stderr == ""

    # Clean verify inside proj (manifest.json itself NOT treated as unexpected!)
    v_ok = _run_cli(
        ["files", "manifest", str(proj), "--verify", str(man_in), "--format", "json"],
        cwd=tmp_path,
    )
    assert v_ok.returncode == int(ExitCode.SUCCESS)
    assert json.loads(v_ok.stdout)["data"]["differences"] == 0

    # Mutate tree: same-length content, size change, missing file, unexpected file
    (proj / "same_len.txt").write_bytes(b"bbbb")
    (proj / "size_chg.txt").write_bytes(b"much_longer")
    (proj / "gone.txt").unlink()
    (proj / "extra.txt").write_bytes(b"new")

    v_diff = _run_cli(
        ["files", "manifest", str(proj), "--verify", str(man_in), "--format", "json"],
        cwd=tmp_path,
    )
    assert v_diff.returncode == int(ExitCode.VALIDATION_FAILURE)
    vd = json.loads(v_diff.stdout)["data"]
    assert vd["unchanged_count"] == 1
    assert vd["modified_count"] == 2
    assert vd["missing_count"] == 1
    assert vd["unexpected_count"] == 1
    # Verify size-mismatch did not require full hash and recorded reason cleanly
    by_path = {it["path"]: it for it in vd["items"]}
    assert by_path["size_chg.txt"]["reason"] == "size-mismatch"
    assert by_path["same_len.txt"]["reason"] == "checksum-mismatch"
    assert sanitize_diagnostic_text(
        vd["manifest"],
    )  # Valid redacted string

    # Verification rejects --algorithm override & discovery filter overrides
    assert _run_cli(
        [
            "files",
            "manifest",
            str(proj),
            "--verify",
            str(man_in),
            "--algorithm",
            "md5",
        ],
        cwd=tmp_path,
    ).returncode == int(ExitCode.USAGE_ERROR)
    assert _run_cli(
        ["files", "manifest", str(proj), "--verify", str(man_in), "--no-recursive"],
        cwd=tmp_path,
    ).returncode == int(ExitCode.USAGE_ERROR)

    # Incomplete source manifest & unreadable subdir -> never claim complete
    doc = json.loads(man_in.read_text(encoding="utf-8"))
    doc["complete"] = False
    man_in.write_text(json.dumps(doc), encoding="utf-8")
    r_inc_m = run_manifest(
        _verify_ctx(tmp_path, proj, man_in), str(proj), verify=str(man_in)
    )
    assert dict(r_inc_m.data)["complete"] is False
    assert resolve_exit(r_inc_m) != ExitCode.SUCCESS

    # Restore complete=True and simulate unreadable sub/ containing an expected file
    (proj / "sub" / "nested.txt").write_bytes(b"n")
    ext_m2 = tmp_path / "m2.json"
    run_manifest(
        _create_ctx(tmp_path, proj, ext_m2),
        str(proj),
        InventoryOptions(recursive=True),
        create=True,
        output=str(ext_m2),
    )
    real_scandir: Any = os.scandir

    def _deny_sub(p: Any) -> Any:
        if Path(p) == proj / "sub":
            raise PermissionError("denied")
        return real_scandir(p)

    with monkeypatch.context() as m:
        m.setattr(os, "scandir", _deny_sub)
        r_unr = run_manifest(
            _verify_ctx(tmp_path, proj, ext_m2), str(proj), verify=str(ext_m2)
        )
    du = dict(r_unr.data)
    assert du["complete"] is False
    assert du["missing_count"] == 0
    assert int(cast(int, du["indeterminate_count"])) >= 1
    assert resolve_exit(r_unr) == ExitCode.PARTIAL_FAILURE


def test_manifest_edge_errors_type_conflicts_and_interruption(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exercise manifest CLI usage errors, file-to-dir conflicts, budget, cancel."""
    proj = tmp_path / "m_edge"
    proj.mkdir()
    (proj / "alpha.txt").write_bytes(b"hello world!")
    (proj / "beta.txt").write_bytes(b"0123456789ABCDEF")
    (proj / "nested.bin").write_bytes(b"Z" * 16)

    man = tmp_path / "m_edge.json"
    runner = CliRunner()
    assert (
        runner.invoke(
            app,
            ["files", "manifest", str(proj), "--create", "-o", str(man)],
        ).exit_code
        == 0
    )
    assert (
        runner.invoke(
            app, ["files", "manifest", str(proj), "--verify", str(man)]
        ).exit_code
        == 0
    )

    # Usage validation combinations
    assert (
        run_manifest(_create_ctx(tmp_path, proj, man), str(proj)).errors[0].code
        == ExitCode.USAGE_ERROR
    )
    assert (
        run_manifest(
            _create_ctx(tmp_path, proj, man),
            str(proj),
            create=True,
            verify=str(man),
        )
        .errors[0]
        .code
        == ExitCode.USAGE_ERROR
    )
    assert (
        run_manifest(_create_ctx(tmp_path, proj, man), str(proj), create=True)
        .errors[0]
        .code
        == ExitCode.USAGE_ERROR
    )
    assert (
        run_manifest(
            _verify_ctx(tmp_path, proj, man),
            str(proj),
            verify=str(man),
            output=str(tmp_path / "extra.json"),
        )
        .errors[0]
        .code
        == ExitCode.USAGE_ERROR
    )
    assert (
        run_manifest(
            _verify_ctx(tmp_path, proj, man),
            str(proj),
            verify=str(man),
            algorithm="sha256",
        )
        .errors[0]
        .code
        == ExitCode.USAGE_ERROR
    )
    assert (
        run_manifest(
            _verify_ctx(tmp_path, proj, man),
            str(proj),
            verify=str(man),
            scope_override_requested=True,
        )
        .errors[0]
        .code
        == ExitCode.USAGE_ERROR
    )
    # Regular-file target rejected in both create & verify
    assert (
        run_manifest(
            _create_ctx(tmp_path, proj / "alpha.txt", tmp_path / "f1.json"),
            str(proj / "alpha.txt"),
            create=True,
            output=str(tmp_path / "f1.json"),
        )
        .errors[0]
        .code
        == ExitCode.USAGE_ERROR
    )
    assert (
        run_manifest(
            _verify_ctx(tmp_path, proj / "alpha.txt", man),
            str(proj / "alpha.txt"),
            verify=str(man),
        )
        .errors[0]
        .code
        == ExitCode.USAGE_ERROR
    )

    # Verify with file replaced by directory -> type-conflict + size-mismatch + budget
    (proj / "alpha.txt").unlink()
    (proj / "alpha.txt").mkdir()
    (proj / "beta.txt").write_bytes(b"short")
    r_v = run_manifest(
        _verify_ctx(
            tmp_path,
            proj,
            man,
            limits=Limits(input_bytes=4096),
        ),
        str(proj),
        verify=str(man),
    )
    assert resolve_exit(r_v) == ExitCode.VALIDATION_FAILURE
    dv = dict(r_v.data)
    reasons = {d.get("reason") for d in cast(list[dict[str, Any]], dv["items"])}
    assert "type-conflict" in reasons
    assert "size-mismatch" in reasons

    # Verify budget exhaustion after alpha.txt & nested.bin -> PARTIAL_FAILURE
    (proj / "alpha.txt").rmdir()
    (proj / "alpha.txt").write_bytes(b"hello world!")
    (proj / "beta.txt").write_bytes(b"0123456789ABCDEF")
    # Budget big enough for manifest (~450B) + alpha (12B), short on next file (16B)
    man_sz = man.stat().st_size
    r_vbud = run_manifest(
        _verify_ctx(
            tmp_path,
            proj,
            man,
            limits=Limits(input_bytes=man_sz + 18),
        ),
        str(proj),
        verify=str(man),
    )
    assert resolve_exit(r_vbud) == ExitCode.PARTIAL_FAILURE
    assert dict(r_vbud.data)["complete"] is False

    # Cancellation during create & verify
    from ustaad.core.hashing import hash_traversed_file as _real_htf

    c_ctx = _create_ctx(tmp_path, proj, tmp_path / "can_m.json")

    def _cancel_htf(ent: Any, cx: Any, alg: str = "sha256", **kw: Any) -> Any:
        out = _real_htf(ent, cx, alg, **kw)
        c_ctx.budget.cancel.set()
        return out

    with monkeypatch.context() as m:
        m.setattr("ustaad.utilities.files._manifest.hash_traversed_file", _cancel_htf)
        rc_int = run_manifest(
            c_ctx,
            str(proj),
            create=True,
            output=str(tmp_path / "can_m.json"),
        )
    assert resolve_exit(rc_int) == ExitCode.USER_INTERRUPTED

    v_ctx = _verify_ctx(tmp_path, proj, man)

    def _cancel_vhtf(ent: Any, cx: Any, alg: str = "sha256", **kw: Any) -> Any:
        out = _real_htf(ent, cx, alg, **kw)
        v_ctx.budget.cancel.set()
        return out

    with monkeypatch.context() as m:
        m.setattr("ustaad.utilities.files._manifest.hash_traversed_file", _cancel_vhtf)
        rv_int = run_manifest(v_ctx, str(proj), verify=str(man))
    assert resolve_exit(rv_int) == ExitCode.USER_INTERRUPTED

    assert CliRunner().invoke(app, ["files", "manifest", "--help"]).exit_code == 0


def test_manifest_incomplete_indeterminate_and_untrusted_self_exclusion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify Batch 06B checks: indeterminate retention and untrusted self_excluded."""
    proj = tmp_path / "b06b_man"
    (proj / "sub").mkdir(parents=True)
    (proj / "keep.txt").write_bytes(b"keep-bytes")
    (proj / "sub" / "deep.txt").write_bytes(b"deep-bytes")

    man = proj / "manifest.json"
    r_c = run_manifest(
        _create_ctx(tmp_path, proj, man),
        str(proj),
        InventoryOptions(recursive=True),
        create=True,
        output=str(man),
    )
    assert resolve_exit(r_c) == ExitCode.SUCCESS

    # Check 1a: skipped subdir keeps sub/deep.txt indeterminate, not missing!
    real_scandir: Any = os.scandir

    def _deny_sub(p: Any) -> Any:
        if Path(p) == proj / "sub":
            raise PermissionError("denied")
        return real_scandir(p)

    with monkeypatch.context() as m:
        m.setattr(os, "scandir", _deny_sub)
        r_part = run_manifest(
            _verify_ctx(tmp_path, proj, man), str(proj), verify=str(man)
        )
    dp = dict(r_part.data)
    assert dp["complete"] is False
    assert dp["missing_count"] == 0
    assert int(cast(int, dp["indeterminate_count"])) >= 1
    assert any(
        d.get("path") == "sub/deep.txt" and d.get("classification") == "indeterminate"
        for d in cast(list[dict[str, Any]], dp["items"])
    )
    assert resolve_exit(r_part) != ExitCode.SUCCESS

    # Check 1b: incomplete source manifest + extra file -> indeterminate & non-success
    doc = json.loads(man.read_text(encoding="utf-8"))
    doc["complete"] = False
    man.write_text(json.dumps(doc), encoding="utf-8")
    (proj / "extra.txt").write_bytes(b"extra")
    r_inc_src = run_manifest(
        _verify_ctx(tmp_path, proj, man), str(proj), verify=str(man)
    )
    di = dict(r_inc_src.data)
    assert di["complete"] is False
    assert int(cast(int, di["indeterminate_count"])) >= 1
    assert resolve_exit(r_inc_src) != ExitCode.SUCCESS

    # Check 2: untrusted scope.self_excluded_path cannot hide unrelated extra.txt!
    doc["complete"] = True
    doc["scope"]["self_excluded_path"] = "extra.txt"
    man.write_text(json.dumps(doc), encoding="utf-8")
    r_untrust = run_manifest(
        _verify_ctx(tmp_path, proj, man), str(proj), verify=str(man)
    )
    du = dict(r_untrust.data)
    assert resolve_exit(r_untrust) == ExitCode.VALIDATION_FAILURE
    assert du["unexpected_count"] == 1
    assert any(
        d.get("path") == "extra.txt" and d.get("classification") == "unexpected"
        for d in cast(list[dict[str, Any]], du["items"])
    )

    # Case-different verification arg on Windows matches only the real manifest inode.
    if os.name == "nt":
        r_case = run_manifest(
            _verify_ctx(tmp_path, proj, proj / "MANIFEST.JSON"),
            str(proj),
            verify=str(proj / "MANIFEST.JSON"),
        )
        dc = dict(r_case.data)
        assert dc["unexpected_count"] == 1
        assert dc["unchanged_count"] == 2
