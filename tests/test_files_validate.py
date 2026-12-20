"""Batch 06A.6 functional and safety tests for files validate (FV001-FV012)."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from ustaad.core import Effect, Mode
from ustaad.core.contracts import ExecutionContext, Grants
from ustaad.core.limits import Budget, Limits
from ustaad.core.reporting import envelope, resolve_exit
from ustaad.core.traversal import (
    SkippedEntry,
    TraversalEntry,
    TraversalResult,
)
from ustaad.exit_codes import ExitCode
from ustaad.utilities.files import (
    DEFAULT_VALIDATE_LIMIT,
    InventoryOptions,
    run_validate,
)
from ustaad.utilities.files._validate import run_validate_command


def _ctx(
    root: Path,
    *targets: Path,
    recursive: bool = True,
    limits: Limits | None = None,
    read: bool = True,
) -> ExecutionContext:
    tset = frozenset(targets) if targets else frozenset({root})
    return ExecutionContext(
        "files.validate",
        root,
        root,
        Mode.INSPECT,
        Grants(frozenset({Effect.READ}) if read else frozenset(), tset, recursive),
        Budget(limits) if limits is not None else Budget(),
    )


def _snapshot(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        out[rel] = "dir" if p.is_dir() else hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def _synth_entry(
    root: Path, rel_path: str, *, is_dir: bool = False, ino: int = 100
) -> TraversalEntry:
    name = rel_path.rsplit("/", 1)[-1]
    return TraversalEntry(
        path=root / rel_path,
        rel_path=rel_path,
        name=name,
        is_dir=is_dir,
        depth=rel_path.count("/") + 1,
        size=0 if is_dir else 4,
        object_id=(1, ino),
        mtime_ns=1_700_000_000_000_000_000,
        nlink=1,
        parent_ids=((1, 1),),
    )


def _to_inv_entry(t: TraversalEntry) -> Any:
    from ustaad.utilities.files.inventory import Entry

    return Entry(
        path=t.rel_path,
        absolute=t.path,
        kind="directory" if t.is_dir else "file",
        size=t.size,
        modified=1_700_000_000.0,
        created=None,
        extension=Path(t.name).suffix,
        category="other",
        identity=t.object_id,
    )


def test_validate_profiles_rules_fv001_to_fv008_and_unicode_units(
    tmp_path: Path,
) -> None:
    """Verify FV001-FV008 across all profiles with simulated cross-platform names."""
    root = tmp_path / "sim_root"
    root.mkdir()

    # Cross-platform names (some cannot be created directly on Windows NTFS)
    names = [
        # Valid near-matches for FV002 that MUST NOT trigger reserved-name errors
        "console.txt",
        "auxiliary.py",
        "printer.md",
        "null.json",
        "com10.txt",
        "lpt0.txt",
        ".con",
        # FV001: Windows forbidden chars + macOS ':'
        "bad<char>.txt",
        "colon:name.txt",
        # FV002: Reserved device names (exact, mixed-case, extension, variants)
        "con",
        "NuL.tar.gz",
        "Com3.log",
        "lpt9",
        "conin$",
        # FV003: Trailing dot and trailing space
        "trail.",
        "space ",
        # FV004: Multibyte Unicode: 65 emojis = 260 UTF-8 bytes, 130 UTF-16 units
        "🚀" * 65,
        # 128 emojis = 256 UTF-16 code units (> 255 even on Windows!)
        "🚀" * 128,
        # FV006: Case-insensitive sibling collisions in sub vs non-colliding in other
        "sub/Foo.txt",
        "sub/foo.txt",
        "other/foo.txt",
        # FV007: Unicode NFC vs NFD sibling collision (distinct code points, same NFC)
        "sub/caf\u00e9.md",
        "sub/cafe\u0301.md",
        # FV008: Control characters (ASCII <0x20, ESC terminal seq, DEL)
        "ctrl\x1b[31m.txt",
        "del\x7f.txt",
    ]
    trav_entries = tuple(
        _synth_entry(root, rel, ino=i + 10) for i, rel in enumerate(names)
    )
    inv_entries = tuple(_to_inv_entry(e) for e in trav_entries)

    # Also simulate a deep relative path for FV005 (>260 units)
    deep_rel = ("a/" * 140) + "leaf.txt"  # 288 chars
    deep_t = _synth_entry(root, deep_rel, ino=999)
    all_t = (*trav_entries, deep_t)
    all_e = (*inv_entries, _to_inv_entry(deep_t))

    trav_res = TraversalResult(
        root=root,
        is_file_target=False,
        entries=all_t,
        skipped=(),
        directories_visited=3,
        complete=True,
    )

    def _fake_trav(
        t: str | Path, opts: InventoryOptions, ctx: ExecutionContext | None
    ) -> tuple[TraversalResult, tuple[Any, ...], tuple[tuple[str, str], ...]]:
        assert opts.include_hidden is True
        assert opts.default_excludes is False
        assert opts.use_gitignore is False
        return trav_res, all_e, ()

    # 1. Windows profile
    res_win = run_validate_command(
        _ctx(root),
        str(root),
        InventoryOptions(recursive=True),
        profile="windows",
        traverse_fn=_fake_trav,
    )
    dw = dict(res_win.data)
    win_findings = cast(list[dict[str, Any]], dw["findings"])
    win_by_rule = {(f["rule_id"], f["path"]): f for f in win_findings}

    assert ("FV001", "bad<char>.txt") in win_by_rule
    assert ("FV001", "colon:name.txt") in win_by_rule
    for res_name in ("con", "NuL.tar.gz", "Com3.log", "lpt9", "conin$"):
        assert win_by_rule[("FV002", res_name)]["severity"] == "error"
    for near in (
        "console.txt",
        "auxiliary.py",
        "printer.md",
        "null.json",
        "com10.txt",
        "lpt0.txt",
        ".con",
    ):
        assert ("FV002", near) not in win_by_rule

    assert win_by_rule[("FV003", "trail.")]["severity"] == "error"
    assert win_by_rule[("FV003", "space ")]["severity"] == "error"
    # 65 emojis = 130 UTF-16 units <= 255 -> allowed on Windows!
    assert ("FV004", "🚀" * 65) not in win_by_rule
    assert win_by_rule[("FV004", "🚀" * 128)]["severity"] == "error"
    # Conventional 260-unit MAX_PATH is warning on default windows
    assert win_by_rule[("FV005", deep_rel)]["severity"] == "warning"
    # Case-insensitive sibling collision only in 'sub' -> error on Windows
    assert win_by_rule[("FV006", "sub/Foo.txt")]["severity"] == "error"
    assert ("FV006", "other/foo.txt") not in win_by_rule
    # Terminal escape sanitized in finding path & observed value
    assert "\x1b" not in json.dumps(dw)
    assert resolve_exit(res_win) == ExitCode.VALIDATION_FAILURE

    # 2. Linux profile: Windows-only names valid; 65 emojis (>255 UTF-8 bytes) fail
    res_lin = run_validate_command(
        _ctx(root),
        str(root),
        InventoryOptions(recursive=True),
        profile="linux",
        traverse_fn=_fake_trav,
    )
    dl = dict(res_lin.data)
    lin_rules = {
        (f["rule_id"], f["path"]): f for f in cast(list[dict[str, Any]], dl["findings"])
    }
    assert ("FV001", "colon:name.txt") not in lin_rules
    assert ("FV002", "con") not in lin_rules
    assert ("FV003", "trail.") not in lin_rules
    assert ("FV006", "sub/Foo.txt") not in lin_rules
    assert ("FV007", "sub/caf\u00e9.md") not in lin_rules
    assert ("FV007", "sub/cafe\u0301.md") not in lin_rules
    assert lin_rules[("FV004", "🚀" * 65)]["severity"] == "error"
    assert ("FV005", deep_rel) not in lin_rules  # 288 < 4096 Linux limit
    # Linux only has FV004 errors on those 2 long emoji files + warnings for ctrl chars
    assert dl["name_length_unit"] == "utf8_bytes"

    # 3. macOS profile: ':' warning, case & Unicode normalization warnings
    res_mac = run_validate_command(
        _ctx(root),
        str(root),
        InventoryOptions(recursive=True),
        profile="macos",
        traverse_fn=_fake_trav,
    )
    dm = dict(res_mac.data)
    mac_rules = {
        (f["rule_id"], f["path"]): f for f in cast(list[dict[str, Any]], dm["findings"])
    }
    assert mac_rules[("FV001", "colon:name.txt")]["severity"] == "warning"
    assert ("FV002", "con") not in mac_rules
    assert mac_rules[("FV006", "sub/Foo.txt")]["severity"] == "warning"
    u_coll = mac_rules.get(("FV007", "sub/cafe\u0301.md")) or mac_rules.get(
        ("FV007", "sub/caf\u00e9.md")
    )
    assert u_coll is not None and u_coll["severity"] == "warning"
    assert u_coll["collision_group"]["form"] == "NFC"

    # 4. Strict vs non-strict with warnings only (case collision on portable)
    warn_only_t = (
        _synth_entry(root, "sub/Abc.txt", ino=1),
        _synth_entry(root, "sub/abc.txt", ino=2),
    )
    warn_trav = TraversalResult(
        root, False, warn_only_t, (), directories_visited=1, complete=True
    )
    warn_e = tuple(_to_inv_entry(x) for x in warn_only_t)

    def _warn_fn(t: str | Path, o: InventoryOptions, c: ExecutionContext | None) -> Any:
        return warn_trav, warn_e, ()

    res_non_strict = run_validate_command(
        _ctx(root), str(root), InventoryOptions(recursive=True), traverse_fn=_warn_fn
    )
    assert resolve_exit(res_non_strict) == ExitCode.SUCCESS
    assert dict(res_non_strict.data)["warning_count"] == 1

    res_strict = run_validate_command(
        _ctx(root),
        str(root),
        InventoryOptions(recursive=True),
        strict=True,
        traverse_fn=_warn_fn,
    )
    assert resolve_exit(res_strict) == ExitCode.VALIDATION_FAILURE
    assert dict(res_strict.data)["error_count"] == 1


def test_validate_real_filesystem_links_hidden_excluded_and_safety(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify native traversal, FV009-FV012, limits, metadata-only, and auth."""
    assert DEFAULT_VALIDATE_LIMIT == 100
    proj = tmp_path / "real_proj"
    (proj / "node_modules").mkdir(parents=True)
    (proj / ".git").mkdir()
    (proj / ".git" / "config").write_bytes(b"[core]\n")
    (proj / ".gitignore").write_text("ignored_*.txt\n", encoding="utf-8")

    # Hidden & default-excluded & gitignored files MUST still be validated!
    (proj / "single.txt").write_bytes(b"ok")
    (proj / ".hidden_long_name_exceeds_limit.txt").write_bytes(b"h")
    (proj / "node_modules" / "nm_long_name_exceeds.txt").write_bytes(b"n")
    (proj / "ignored_long_name_exceeds.txt").write_bytes(b"i")
    (proj / "sub").mkdir()
    (proj / "sub" / "child_long_name_exceeds.txt").write_bytes(b"c")
    # Real hardlink -> FV010
    (proj / "hard_src.txt").write_bytes(b"hl")
    os.link(proj / "hard_src.txt", proj / "hard_dup.txt")

    snap_proj = _snapshot(proj)

    # Missing context, missing READ, regular file target, bad args
    with pytest.raises(PermissionError):
        run_validate(None, str(proj), InventoryOptions())  # type: ignore[arg-type]

    assert (
        run_validate(_ctx(proj, read=False), str(proj), InventoryOptions())
        .errors[0]
        .code
        == ExitCode.SAFETY_REFUSAL
    )
    assert (
        run_validate(
            _ctx(proj / "single.txt", recursive=False),
            str(proj / "single.txt"),
            InventoryOptions(),
        )
        .errors[0]
        .code
        == ExitCode.USAGE_ERROR
    )
    for bad_kw in (
        {"profile": "solaris"},
        {"max_name_length": 0},
        {"max_path_length": -5},
    ):
        r_bad = run_validate(_ctx(proj), str(proj), InventoryOptions(), **bad_kw)  # type: ignore[arg-type]
        assert r_bad.errors[0].code == ExitCode.USAGE_ERROR

    assert (
        run_validate(_ctx(proj), str(proj), InventoryOptions(limit=-1)).errors[0].code
        == ExitCode.USAGE_ERROR
    )

    # Metadata-only check + non-recursive excludes sub/ while validating hidden/ignored
    orig_open: Any = Path.open

    def _no_regular_open(self: Path, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError(f"validate opened {self}")

    with monkeypatch.context() as m:
        m.setattr(Path, "open", _no_regular_open)
        _ = orig_open
        res_nr = run_validate(
            _ctx(proj),
            str(proj),
            InventoryOptions(recursive=False),
            max_name_length=15,
        )
    dnr = dict(res_nr.data)
    found_paths = {f["path"] for f in cast(list[dict[str, Any]], dnr["findings"])}
    assert ".hidden_long_name_exceeds_limit.txt" in found_paths
    assert "ignored_long_name_exceeds.txt" in found_paths
    assert "sub/child_long_name_exceeds.txt" not in found_paths
    assert ".git/config" not in found_paths
    assert any(".git" in lim for lim in res_nr.limitations)
    assert resolve_exit(res_nr) == ExitCode.VALIDATION_FAILURE

    # Recursive with limit=0 hides details yet STILL exits with VALIDATION_FAILURE (1)
    res_l0 = run_validate(
        _ctx(proj),
        str(proj),
        InventoryOptions(recursive=True, limit=0),
        max_name_length=15,
    )
    dl0 = dict(res_l0.data)
    assert dl0["returned_findings"] == 0
    assert dl0["omitted_findings"] == dl0["total_findings"]
    assert dl0["truncated"] is True
    assert resolve_exit(res_l0) == ExitCode.VALIDATION_FAILURE

    # Host tmp_path > 40 chars triggers non-failing warning on short rel_path, not error
    res_p40 = run_validate(
        _ctx(proj),
        str(proj),
        InventoryOptions(recursive=True),
        max_path_length=40,
    )
    assert dict(res_p40.data)["metadata_only"] is True
    p40_by_key = {
        (f["rule_id"], f["path"]): f
        for f in cast(list[dict[str, Any]], dict(res_p40.data)["findings"])
    }
    assert p40_by_key[("FV005", "single.txt")]["severity"] == "warning"
    assert resolve_exit(res_p40) == ExitCode.SUCCESS

    # Relative path > explicit --max-path-length triggers error (exit 1)
    res_p20 = run_validate(
        _ctx(proj),
        str(proj),
        InventoryOptions(recursive=True),
        max_path_length=20,
    )
    p20_by_key = {
        (f["rule_id"], f["path"]): f
        for f in cast(list[dict[str, Any]], dict(res_p20.data)["findings"])
    }
    assert (
        p20_by_key[("FV005", "sub/child_long_name_exceeds.txt")]["severity"] == "error"
    )
    assert resolve_exit(res_p20) == ExitCode.VALIDATION_FAILURE

    # Simulate FV009, FV010 (FIFO/reparse), FV011, and FV012
    skips_sim = (
        SkippedEntry("unsafe\x00.txt", "unsafe-name", "policy"),
        SkippedEntry("broken_sym", "symlink-or-reparse", "link"),
        SkippedEntry("escape_sym", "symlink-or-reparse", "link"),
        SkippedEntry("ok_sym", "symlink-or-reparse", "link"),
        SkippedEntry("reparse_junc", "symlink-or-reparse", "link"),
        SkippedEntry("pipe.fifo", "unsupported-file-type", "unsupported"),
        SkippedEntry("mnt_dir", "mount-boundary", "policy"),
        SkippedEntry("denied_dir", "permission-denied", "error"),
    )
    trav_sim = TraversalResult(
        proj,
        False,
        (_synth_entry(proj, "ok.txt", ino=1),),
        skips_sim,
        directories_visited=1,
        complete=False,
        incomplete_reason=(
            "Directory scan encountered permission-denied on 'denied_dir'."
        ),
        incomplete_code=ExitCode.INPUT_ERROR,
        incomplete_kind="permission-denied",
    )

    real_lstat: Any = Path.lstat

    def _sim_lstat(self: Path) -> Any:
        if self.name in {"broken_sym", "escape_sym", "ok_sym", "chain_sym", "mid_sym"}:
            return SimpleNamespace(
                st_mode=stat.S_IFLNK | 0o777,
                st_ino=500,
                st_dev=1,
                st_nlink=1,
                st_file_attributes=1024,
            )
        if self.name == "reparse_junc":
            return SimpleNamespace(
                st_mode=stat.S_IFDIR | 0o755,
                st_ino=501,
                st_dev=1,
                st_nlink=1,
                st_file_attributes=1024,
            )
        if self.name == "missing_target":
            raise FileNotFoundError("no such target")
        return real_lstat(self)

    def _sim_readlink(p: Path) -> str:
        if p.name == "broken_sym":
            return "missing_target"
        if p.name == "escape_sym":
            return "../outside_secret"
        if p.name == "chain_sym":
            return "mid_sym"
        if p.name == "ok_sym":
            return "ok.txt"
        raise OSError("not a symlink")

    skips_sim2 = (
        *skips_sim,
        SkippedEntry("chain_sym", "symlink-or-reparse", "link"),
    )
    trav_sim2 = TraversalResult(
        proj,
        False,
        trav_sim.entries,
        skips_sim2,
        directories_visited=1,
        complete=False,
        incomplete_reason=(
            "Directory scan encountered permission-denied on 'denied_dir'."
        ),
        incomplete_code=ExitCode.INPUT_ERROR,
        incomplete_kind="permission-denied",
    )

    with monkeypatch.context() as m:
        m.setattr(Path, "lstat", _sim_lstat)
        m.setattr(os, "readlink", _sim_readlink)
        res_sim = run_validate_command(
            _ctx(proj),
            str(proj),
            InventoryOptions(recursive=True),
            traverse_fn=lambda t, o, c: (
                trav_sim2,
                (_to_inv_entry(trav_sim2.entries[0]),),
                (),
            ),
        )
    dsim = dict(res_sim.data)
    counts = cast(dict[str, int], dsim["per_rule_counts"])
    assert counts["FV008"] == 1  # unsafe\x00.txt
    assert counts["FV009"] == 4  # broken_sym, escape_sym, chain_sym, ok_sym (info)
    assert counts["FV010"] == 2  # reparse_junc, pipe.fifo
    assert counts["FV011"] == 1  # mnt_dir
    assert counts["FV012"] == 1  # denied_dir
    # Reconciled indeterminate semantics: pipe.fifo, broken_sym, ok_sym complete;
    # unsafe, escape_sym, chain_sym, reparse_junc, mnt_dir, denied_dir indeterminate
    assert dsim["indeterminate_count"] == 6
    assert dsim["complete"] is False
    assert resolve_exit(res_sim) == ExitCode.PARTIAL_FAILURE
    sim_by_path = {f["path"]: f for f in cast(list[dict[str, Any]], dsim["findings"])}
    assert "broken" in sim_by_path["broken_sym"]["message"]
    assert "outside" in sim_by_path["escape_sym"]["message"]
    assert "chains" in sim_by_path["chain_sym"]["message"]
    assert json.loads(json.dumps(envelope(res_sim)))["command_id"] == "files.validate"

    # Hardlink alone is completely validated (FV010 + naming check), not indeterminate!
    hl_only_res = run_validate(
        _ctx(proj),
        str(proj),
        InventoryOptions(recursive=False),
        max_name_length=5,
    )
    hl_only_d = dict(hl_only_res.data)
    assert hl_only_d["complete"] is True
    assert hl_only_d["indeterminate_count"] == 0
    assert any(
        f["rule_id"] == "FV004" and f["path"] == "hard_src.txt"
        for f in cast(list[dict[str, Any]], hl_only_d["findings"])
    )

    # Windows NTFS junction triggers FV010; POSIX directory symlink triggers FV009
    j_target = tmp_path / "ext_target"
    j_target.mkdir()
    (j_target / "secret.txt").write_bytes(b"s")
    j_root = tmp_path / "junc_proj"
    j_root.mkdir()
    j_link = j_root / "ext_junc"
    if os.name == "nt":
        mk = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(j_link), str(j_target)],
            capture_output=True,
            text=True,
        )
        assert mk.returncode == 0
        expected_link_rule = "FV010"
    else:
        j_link.symlink_to(j_target, target_is_directory=True)
        expected_link_rule = "FV009"
    res_junc = run_validate(_ctx(j_root), str(j_root), InventoryOptions(recursive=True))
    dj = dict(res_junc.data)
    assert dj["complete"] is False
    assert dj["indeterminate_count"] == 1
    assert any(
        f["rule_id"] == expected_link_rule and f["path"] == "ext_junc"
        for f in cast(list[dict[str, Any]], dj["findings"])
    )

    # Shared resource exhaustion marks incomplete
    res_budget = run_validate(
        _ctx(proj, limits=Limits(files=1)), str(proj), InventoryOptions(recursive=True)
    )
    assert res_budget.errors[0].code in {
        ExitCode.SAFETY_REFUSAL,
        ExitCode.PARTIAL_FAILURE,
    }
    assert _snapshot(proj) == snap_proj
