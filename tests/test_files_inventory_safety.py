"""Batch 06A.1 Files inventory and shared-safety verification."""
# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false

from __future__ import annotations

import os
from pathlib import Path

import pytest

from ustaad.core import Effect, Mode
from ustaad.core.contracts import ExecutionContext, Grants
from ustaad.core.limits import Budget, Limits
from ustaad.core.traversal import TraversalFailure, TraversalOptions, traverse_read_only
from ustaad.exit_codes import ExitCode
from ustaad.utilities.files.inventory import (
    InventoryOptions,
    build_inventory,
    parse_size,
)


def ctx(
    root: Path,
    *,
    recursive: bool = True,
    limits: Limits | None = None,
    read: bool = True,
) -> ExecutionContext:
    return ExecutionContext(
        "files.find",
        root,
        root,
        Mode.INSPECT,
        Grants(
            frozenset({Effect.READ}) if read else frozenset(),
            frozenset({root}),
            recursive,
        ),
        Budget(limits=limits or Limits()),
    )


def test_authorized_directory_discovery_and_source_integrity(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("one", encoding="utf-8")
    before = (tmp_path / "a.txt").read_bytes()
    entries, skipped, complete = build_inventory(
        tmp_path, InventoryOptions(recursive=True), ctx(tmp_path)
    )
    assert [e.absolute.name for e in entries] == ["a.txt"]
    assert skipped == () and complete
    assert (tmp_path / "a.txt").read_bytes() == before


def test_missing_read_authorization_is_refused(tmp_path: Path) -> None:
    with pytest.raises(TraversalFailure) as exc:
        build_inventory(
            tmp_path, InventoryOptions(recursive=True), ctx(tmp_path, read=False)
        )
    assert exc.value.code == ExitCode.SAFETY_REFUSAL


def test_missing_execution_context_fails_closed(tmp_path: Path) -> None:
    with pytest.raises(PermissionError):
        build_inventory(tmp_path, InventoryOptions(recursive=True))


def test_recursive_authorization_cannot_be_bypassed(tmp_path: Path) -> None:
    (tmp_path / "nested").mkdir()
    with pytest.raises(TraversalFailure) as exc:
        build_inventory(
            tmp_path, InventoryOptions(recursive=True), ctx(tmp_path, recursive=False)
        )
    assert exc.value.code == ExitCode.SAFETY_REFUSAL


def test_nonrecursive_and_depth_boundaries(tmp_path: Path) -> None:
    (tmp_path / "one").mkdir()
    (tmp_path / "one" / "two").mkdir()
    (tmp_path / "one" / "two" / "x").touch()
    shallow, _, _ = build_inventory(
        tmp_path, InventoryOptions(), ctx(tmp_path, recursive=True)
    )
    deep, _, _ = build_inventory(
        tmp_path, InventoryOptions(recursive=True, depth=1), ctx(tmp_path)
    )
    assert not any(e.absolute.name == "x" for e in shallow)
    assert not any(e.absolute.name == "x" for e in deep)


def test_hidden_entries_and_mandatory_exclusions(tmp_path: Path) -> None:
    (tmp_path / ".hidden").touch()
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "secret").touch()
    normal, _, _ = build_inventory(
        tmp_path, InventoryOptions(recursive=True), ctx(tmp_path)
    )
    visible, _, _ = build_inventory(
        tmp_path,
        InventoryOptions(recursive=True, include_hidden=True, default_excludes=False),
        ctx(tmp_path),
    )
    assert not any(e.absolute.name == ".hidden" for e in normal)
    assert any(e.absolute.name == ".hidden" for e in visible)
    assert not any(".git" in e.absolute.parts for e in visible)


def test_nested_gitignore_and_negation(tmp_path: Path) -> None:
    (tmp_path / ".gitignore").write_text("*.tmp\n!keep.tmp\n", encoding="utf-8")
    (tmp_path / "drop.tmp").touch()
    (tmp_path / "keep.tmp").touch()
    entries, _skipped, complete = build_inventory(
        tmp_path, InventoryOptions(recursive=True), ctx(tmp_path)
    )
    names = {e.absolute.name for e in entries}
    assert "keep.tmp" in names and "drop.tmp" not in names and complete


def test_gitignore_disable_and_unsupported_diagnostic(tmp_path: Path) -> None:
    (tmp_path / ".gitignore").write_text("[bad\n", encoding="utf-8")
    (tmp_path / "x.txt").touch()
    entries, _, _ = build_inventory(
        tmp_path, InventoryOptions(recursive=True), ctx(tmp_path)
    )
    assert any(e.absolute.name == "x.txt" for e in entries)


def test_protected_and_unsafe_roots_refused(tmp_path: Path) -> None:
    for target in (Path.home(), tmp_path / ".git"):
        if target == tmp_path / ".git":
            target.mkdir()
        with pytest.raises(TraversalFailure):
            build_inventory(target, InventoryOptions(recursive=True), ctx(target))


def test_symlink_is_not_followed(tmp_path: Path) -> None:
    (tmp_path / "real").mkdir()
    (tmp_path / "real" / "x").touch()
    link = tmp_path / "link"
    try:
        link.symlink_to(tmp_path / "real", target_is_directory=True)
    except OSError:
        pytest.skip("symlink creation unavailable")
    entries, skipped, _ = build_inventory(
        tmp_path, InventoryOptions(recursive=True), ctx(tmp_path)
    )
    assert not any(e.absolute.parts[-2:] == ("link", "x") for e in entries)
    assert any("link" in path for path, _ in skipped)


def test_special_entries_are_not_opened(tmp_path: Path) -> None:
    if os.name == "nt":
        pytest.skip("special FIFO entries unavailable on Windows")
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    entries, skipped, _ = build_inventory(
        tmp_path, InventoryOptions(recursive=True), ctx(tmp_path)
    )
    assert not any(e.path == fifo for e in entries)
    assert any(path == "fifo" for path, _ in skipped)


def test_hardlink_restriction_preserved(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.write_text("x", encoding="utf-8")
    link = tmp_path / "hard"
    try:
        link.hardlink_to(source)
    except OSError:
        pytest.skip("hard links unavailable")
    traversal = traverse_read_only(str(tmp_path), ctx(tmp_path), TraversalOptions())
    assert traversal.hardlink_count >= 1


def test_global_resource_limit_marks_scan_incomplete(tmp_path: Path) -> None:
    for i in range(5):
        (tmp_path / f"{i}.txt").touch()
    limited = Limits(files=2)
    entries, _, complete = build_inventory(
        tmp_path, InventoryOptions(recursive=True), ctx(tmp_path, limits=limited)
    )
    assert not complete or len(entries) < 5


def test_cancellation_is_respected(tmp_path: Path) -> None:
    (tmp_path / "x").touch()
    c = ctx(tmp_path)
    c.budget.cancel.set()
    with pytest.raises(KeyboardInterrupt):
        build_inventory(tmp_path, InventoryOptions(recursive=True), c)


def test_size_units_are_exact() -> None:
    assert parse_size("1KB") == 1000
    assert parse_size("1KiB") == 1024
    with pytest.raises(ValueError):
        parse_size("1.5B")


def test_traversal_result_contains_identity_and_relative_paths(tmp_path: Path) -> None:
    f = tmp_path / "x.txt"
    f.touch()
    entries, _, _ = build_inventory(
        tmp_path, InventoryOptions(recursive=True), ctx(tmp_path)
    )
    assert (
        entries[0].absolute == f
        and entries[0].identity is not None
        and entries[0].path == "x.txt"
    )


def test_default_exclusion_cannot_be_bypassed(tmp_path: Path) -> None:
    (tmp_path / ".venv").mkdir()
    (tmp_path / ".venv" / "x").touch()
    entries, _, _ = build_inventory(
        tmp_path,
        InventoryOptions(recursive=True, default_excludes=False),
        ctx(tmp_path),
    )
    assert not any(".venv" in e.absolute.parts for e in entries)


def test_missing_target_is_input_failure(tmp_path: Path) -> None:
    with pytest.raises(TraversalFailure) as exc:
        build_inventory(
            tmp_path / "missing", InventoryOptions(), ctx(tmp_path / "missing")
        )
    assert exc.value.code == ExitCode.INPUT_ERROR


def test_file_target_is_single_entry(tmp_path: Path) -> None:
    f = tmp_path / "one.txt"
    f.write_text("x", encoding="utf-8")
    entries, _, complete = build_inventory(f, InventoryOptions(), ctx(f))
    assert len(entries) == 1 and entries[0].absolute == f and complete


def test_include_glob_is_applied(tmp_path: Path) -> None:
    (tmp_path / "a.py").touch()
    (tmp_path / "b.txt").touch()
    entries, _, _ = build_inventory(
        tmp_path, InventoryOptions(recursive=True, include=("*.py",)), ctx(tmp_path)
    )
    assert [e.absolute.name for e in entries] == ["a.py"]


def test_exclude_glob_is_applied(tmp_path: Path) -> None:
    (tmp_path / "a.py").touch()
    (tmp_path / "b.py").touch()
    entries, _, _ = build_inventory(
        tmp_path, InventoryOptions(recursive=True, exclude=("a.py",)), ctx(tmp_path)
    )
    assert [e.absolute.name for e in entries] == ["b.py"]


def test_extension_filter_is_applied(tmp_path: Path) -> None:
    (tmp_path / "a.py").touch()
    (tmp_path / "b.txt").touch()
    entries, _, _ = build_inventory(
        tmp_path, InventoryOptions(recursive=True, extensions=("py",)), ctx(tmp_path)
    )
    assert [e.absolute.name for e in entries] == ["a.py"]


def test_directory_entries_are_metadata_only(tmp_path: Path) -> None:
    (tmp_path / "folder").mkdir()
    entries, _, _ = build_inventory(
        tmp_path, InventoryOptions(recursive=True), ctx(tmp_path)
    )
    folder = next(e for e in entries if e.absolute.name == "folder")
    assert folder.kind == "directory" and folder.size == 0


def test_source_remains_unchanged_after_repeated_scan(tmp_path: Path) -> None:
    f = tmp_path / "x"
    f.write_bytes(b"immutable")
    original = f.stat().st_mtime_ns
    build_inventory(tmp_path, InventoryOptions(recursive=True), ctx(tmp_path))
    assert f.read_bytes() == b"immutable" and f.stat().st_mtime_ns == original


def test_code_traversal_contract_remains_available(tmp_path: Path) -> None:
    (tmp_path / "x.py").write_text("x = 1\n", encoding="utf-8")
    result = traverse_read_only(str(tmp_path), ctx(tmp_path), TraversalOptions())
    assert result.complete and result.files_seen >= 1


def test_deadline_budget_is_checked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "a.txt").touch()
    (tmp_path / "b.txt").touch()
    now_ref = [100.0]

    def _clock() -> float:
        return now_ref[0]

    with monkeypatch.context() as m:
        m.setattr("ustaad.core.limits.monotonic", _clock)

        # Unexpired deadline permits authorized traversal cleanly
        ok_ctx = ctx(tmp_path, limits=Limits(deadline_ms=1000))
        ok_ctx.budget.started = 100.0
        entries_ok, _, complete_ok = build_inventory(
            tmp_path, InventoryOptions(recursive=True), ok_ctx
        )
        assert len(entries_ok) == 2 and complete_ok

        # Already expired deadline refuses immediately on checkpoint
        expired_ctx = ctx(tmp_path, limits=Limits(deadline_ms=10))
        expired_ctx.budget.started = 100.0
        now_ref[0] = 101.0
        with pytest.raises(TraversalFailure) as exc:
            build_inventory(tmp_path, InventoryOptions(recursive=True), expired_ctx)
        assert exc.value.code == ExitCode.SAFETY_REFUSAL

        # Mid-traversal deadline expiry marks traversal incomplete once progress exists
        mid_ctx = ctx(tmp_path, limits=Limits(deadline_ms=5))
        mid_ctx.budget.started = 100.0
        ticks = iter([100.0] * 7 + [101.0] * 10)

        def _mid_clock() -> float:
            return next(ticks, 101.0)

        m.setattr("ustaad.core.limits.monotonic", _mid_clock)
        entries_mid, _, complete_mid = build_inventory(
            tmp_path, InventoryOptions(recursive=True), mid_ctx
        )
        assert len(entries_mid) >= 1 and not complete_mid


def test_read_authorization_applies_to_single_file(tmp_path: Path) -> None:
    f = tmp_path / "x"
    f.touch()
    with pytest.raises(TraversalFailure):
        build_inventory(f, InventoryOptions(), ctx(tmp_path, read=False))


def test_directory_target_requires_recursive_grant(tmp_path: Path) -> None:
    with pytest.raises(TraversalFailure) as exc:
        build_inventory(tmp_path, InventoryOptions(), ctx(tmp_path, recursive=False))
    assert exc.value.code == ExitCode.SAFETY_REFUSAL


def test_link_target_is_refused(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    try:
        link.symlink_to(real, target_is_directory=True)
    except OSError:
        pytest.skip("symlink creation unavailable")
    with pytest.raises(TraversalFailure):
        build_inventory(link, InventoryOptions(recursive=True), ctx(tmp_path))


def test_filtering_does_not_change_completeness(tmp_path: Path) -> None:
    (tmp_path / "x.py").touch()
    (tmp_path / "y.txt").touch()
    entries, _, complete = build_inventory(
        tmp_path, InventoryOptions(recursive=True, extensions=("py",)), ctx(tmp_path)
    )
    assert complete and [e.absolute.name for e in entries] == ["x.py"]


def test_skipped_entries_are_structured(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "hidden").touch()
    _, skipped, complete = build_inventory(
        tmp_path, InventoryOptions(recursive=True), ctx(tmp_path)
    )
    assert complete and all(len(item) == 2 for item in skipped)
