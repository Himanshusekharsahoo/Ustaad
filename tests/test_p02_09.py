import pytest

from ustaad.core.limits import Budget, Limits, Refused, checkpoint


def test_dimensions():
    b = Budget()
    for key in Limits.caps:
        if key != "deadline_ms":
            size: int = getattr(b.limits, key)
            b.charge(key, size)
            with pytest.raises(Refused):
                b.charge(key, size + 1 if key == "depth" else 1)
    with pytest.raises(ValueError):
        Limits(files=0)
    with pytest.raises(ValueError):
        b.charge("files", -1)
    b.started -= 31
    with pytest.raises(Refused):
        checkpoint(b)
    b.cancel.set()
    with pytest.raises(KeyboardInterrupt):
        checkpoint(b)
    checkpoint(Budget())


def test_fragmented_and_elapsed(monkeypatch: pytest.MonkeyPatch):
    from ustaad.core.contracts import Cause, CommandResult, Outcome
    from ustaad.core.reporting import Code, resolve_exit

    b = Budget()
    for key in (
        "input_bytes",
        "output_bytes",
        "temporary_bytes",
        "child_bytes",
        "files",
        "findings",
    ):
        n: int = getattr(b.limits, key)
        b.charge(key, n - 1)
        b.charge(key, 1)
        with pytest.raises(Refused):
            b.charge(key, 1)
    b.started = 0
    monkeypatch.setattr("ustaad.core.limits.monotonic", lambda: 29.999)
    b.checkpoint()
    monkeypatch.setattr("ustaad.core.limits.monotonic", lambda: 30.0)
    with pytest.raises(Refused):
        b.checkpoint()
    cause = Cause(2, 1, Code.SAFETY_REFUSAL, "deadline")
    for done in (False, True):
        r = CommandResult(
            errors=(cause,), results=(Outcome(0, "first", "committed"),) if done else ()
        )
        assert resolve_exit(r) == (6 if done else 4)
