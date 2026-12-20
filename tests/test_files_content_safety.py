"""Batch 06A.2 bounded content-access and identity regression tests."""
# pyright: reportUnknownParameterType=false, reportMissingParameterType=false, reportUnknownVariableType=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportAttributeAccessIssue=false

from __future__ import annotations

import pytest

from ustaad.core import Effect, Mode
from ustaad.core.contracts import ExecutionContext, Grants
from ustaad.core.limits import Budget, Limits, Refused
from ustaad.core.traversal import (
    TraversalFailure,
    read_traversed_file_bounded,
    traverse_read_only,
)
from ustaad.exit_codes import ExitCode
from ustaad.utilities.files.inventory import (
    InventoryOptions,
    build_inventory,
    run_diff,
    run_inspect,
)


def _ctx(path, *, read=True, limits=None, recursive=False):
    return ExecutionContext(
        "files.inspect",
        path,
        path,
        Mode.INSPECT,
        Grants(
            frozenset({Effect.READ}) if read else frozenset(),
            frozenset({path}),
            recursive,
        ),
        Budget(limits=limits or Limits()),
    )


def test_authorized_bounded_prefix_and_exact_bytes(tmp_path):
    path = tmp_path / "data.bin"
    path.write_bytes(bytes(range(32)))
    ctx = _ctx(path)
    traversal = traverse_read_only(str(path), ctx)
    assert read_traversed_file_bounded(
        traversal.entries[0], ctx, max_file_bytes=32
    ) == bytes(range(32))


def test_missing_context_fails_closed(tmp_path):
    with pytest.raises(PermissionError):
        build_inventory(tmp_path, InventoryOptions(recursive=True))


def test_missing_read_authorization_refused(tmp_path):
    path = tmp_path / "x"
    path.write_bytes(b"x")
    with pytest.raises(TraversalFailure) as exc:
        traverse_read_only(str(path), _ctx(path, read=False))
    assert exc.value.code == ExitCode.SAFETY_REFUSAL


def test_prefix_limit_rejects_oversized_request(tmp_path):
    path = tmp_path / "x"
    path.write_bytes(b"x")
    ctx = _ctx(path)
    entry = traverse_read_only(str(path), ctx).entries[0]
    with pytest.raises((Refused, TraversalFailure)):
        read_traversed_file_bounded(entry, ctx, max_file_bytes=0)


def test_empty_and_short_files(tmp_path):
    empty = tmp_path / "empty"
    empty.touch()
    short = tmp_path / "short"
    short.write_bytes(b"ab")
    for path, expected in ((empty, b""), (short, b"ab")):
        ctx = _ctx(path)
        entry = traverse_read_only(str(path), ctx).entries[0]
        assert read_traversed_file_bounded(entry, ctx, max_file_bytes=16) == expected


def test_identity_replacement_is_rejected(tmp_path):
    path = tmp_path / "x"
    path.write_bytes(b"before")
    ctx = _ctx(path)
    entry = traverse_read_only(str(path), ctx).entries[0]
    path.write_bytes(b"after")
    with pytest.raises((Refused, TraversalFailure)):
        read_traversed_file_bounded(entry, ctx, max_file_bytes=64)


def test_prefix_metadata_change_is_rejected(tmp_path):
    path = tmp_path / "x"
    path.write_bytes(b"before")
    ctx = _ctx(path)
    entry = traverse_read_only(str(path), ctx).entries[0]
    path.write_bytes(b"changed-size")
    from ustaad.core.traversal import read_traversed_file_prefix

    with pytest.raises((Refused, TraversalFailure)):
        read_traversed_file_prefix(entry, ctx, max_bytes=2)


def test_content_diff_uses_verified_reader(tmp_path):
    left = tmp_path / "left"
    right = tmp_path / "right"
    left.write_bytes(b"same")
    right.write_bytes(b"same")
    context = ExecutionContext(
        "files.diff",
        tmp_path,
        tmp_path,
        Mode.INSPECT,
        Grants(frozenset({Effect.READ}), frozenset({left, right}), False),
        Budget(),
    )
    result = run_diff(context, str(left), str(right), "content")
    assert result.errors == () and result.summary_items[0][1] == "0"


def test_content_diff_detects_binary_difference(tmp_path):
    left = tmp_path / "left"
    right = tmp_path / "right"
    left.write_bytes(b"same")
    right.write_bytes(b"diff")
    context = ExecutionContext(
        "files.diff",
        tmp_path,
        tmp_path,
        Mode.INSPECT,
        Grants(frozenset({Effect.READ}), frozenset({left, right}), False),
        Budget(),
    )
    result = run_diff(context, str(left), str(right), "content")
    assert result.summary_items[0][1] == "1"


def test_metadata_inventory_does_not_read_content(tmp_path):
    path = tmp_path / "x"
    path.write_bytes(b"content")
    entries, _, complete = build_inventory(
        tmp_path,
        InventoryOptions(recursive=True),
        _ctx(tmp_path, read=True, limits=Limits(), recursive=True),
    )
    assert entries and complete


def test_source_unchanged_after_prefix_and_inspection(tmp_path):
    path = tmp_path / "x"
    path.write_bytes(b"stable")
    before = path.read_bytes()
    run_inspect(_ctx(path), str(path), hex_bytes=3)
    assert path.read_bytes() == before
