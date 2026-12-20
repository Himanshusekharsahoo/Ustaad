from pathlib import Path

import pytest

from ustaad.core import Effect
from ustaad.core.contracts import ExecutionContext, Grants
from ustaad.core.limits import Refused


def test_context(tmp_path: Path):
    a = ExecutionContext("a", tmp_path, tmp_path)
    b = ExecutionContext("b", tmp_path, tmp_path)
    assert a.run_id != b.run_id
    a.child("c", Grants()).budget.cancel.set()
    assert a.budget.cancel.is_set() and not b.budget.cancel.is_set()
    for e in (Effect.NETWORK, Effect.CREATE):
        with pytest.raises(Refused):
            a.child("c", Grants(frozenset({e})))
    with pytest.raises(ValueError):
        ExecutionContext("", tmp_path, tmp_path)


def test_invalid_scope_and_freeze(tmp_path: Path):
    with pytest.raises(ValueError):
        Grants(targets=frozenset({Path("relative")}))
    first = Grants(frozenset({Effect.READ}), frozenset({tmp_path}))
    second = Grants(frozenset({Effect.CREATE}), frozenset({tmp_path / "new"}))
    left = ExecutionContext("a", tmp_path, tmp_path, grants=first)
    right = ExecutionContext("b", tmp_path, tmp_path, grants=second)
    assert left.grants.effects.isdisjoint(right.grants.effects)
    with pytest.raises(Refused):
        left.child("b", second)
