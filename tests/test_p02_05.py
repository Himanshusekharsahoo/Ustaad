from dataclasses import replace
from io import BytesIO
from pathlib import Path

import pytest

from ustaad.core.contracts import Cause, CommandResult, Outcome
from ustaad.core.limits import Budget, Refused
from ustaad.core.reporting import (
    Code,
    deliver,
    encode,
    render_plain,
    resolve_exit,
    status,
)


def test_resolution():
    ok = CommandResult()
    assert status(ok) == "success" and status(replace(ok, preview=True)) == "preview"
    for i in (1, 2, 3, 4, 5, 130):
        cause = Cause(1, 0, Code(i), "test")
        r = replace(ok, errors=(cause,))
        assert resolve_exit(r) == i
        assert status(r) in render_plain(r)
        assert encode(r, Budget()).endswith(b"\n")
    a = Cause(1, 0, Code.SAFETY_REFUSAL, "blocked")
    b = Cause(1, 0, Code.INPUT_ERROR, "missing")
    r = replace(ok, errors=(b, a))
    assert resolve_exit(r) == 4
    assert resolve_exit(replace(r, errors=(a, replace(b, stage=0)))) == 3
    done = replace(r, results=(Outcome(0, "a", "committed"),))
    assert resolve_exit(done) == 6
    assert resolve_exit(replace(done, interrupted=True)) == 130
    assert encode(r, Budget()) == encode(replace(r, errors=(a, b)), Budget())
    sink = BytesIO()
    assert deliver(b"\x1b", sink, raw=True) == 0 and sink.getvalue() == b"\x1b"


class Broken(BytesIO):
    def flush(self) -> None:
        raise BrokenPipeError

    def isatty(self) -> bool:
        return True


def test_delivery():
    sink = Broken()
    with pytest.raises(Refused):
        deliver(b"x", sink, raw=True)
    assert deliver(b"", sink) == 5
    assert deliver(b"", sink, file=True) == 3
    assert deliver(b"x", sink) == 6


class Zero(BytesIO):
    def write(self, b: object, /) -> int:
        return 0


def test_no_prefix():
    assert deliver(b"data", Zero()) == 5
    assert deliver(b"data", Zero(), progress=True) == 6


def test_machine_contract():
    import json

    from ustaad.core.contracts import Finding
    from ustaad.core.limits import Limits
    from ustaad.core.protection import RedactionPolicy

    policy = RedactionPolicy(secrets=("SYNTHETIC",))
    r = CommandResult(
        "fixture.transform",
        results=(
            Outcome(2, "SYNTHETIC", "read"),
            Outcome(1, "a", "committed", ("backup",)),
        ),
        findings=(Finding("check", "error", "SYNTHETIC", Code.VALIDATION_FAILURE),),
        warnings=("SYNTHETIC",),
        limitations=("SYNTHETIC",),
        skipped=(("a", "SYNTHETIC"),),
    )
    data = encode(r, Budget(), policy)
    assert b"SYNTHETIC" not in data and b"\x1b" not in data
    assert data == encode(replace(r, results=r.results[::-1]), Budget(), policy)
    assert json.loads(data)["exit_code"] == 1
    with pytest.raises(Refused):
        encode(r, Budget(Limits(output_bytes=12)), policy)


def test_nine_envelopes():
    import json

    from ustaad.core.contracts import Finding

    examples = [
        ("success", 0, "read"),
        ("validation_failed", 1, ""),
        ("usage_error", 2, ""),
        ("input_error", 3, ""),
        ("refused", 4, ""),
        ("external_failure", 5, ""),
        ("partial", 6, "committed"),
        ("interrupted", 130, "committed"),
        ("preview", 0, "planned"),
    ]
    for name, code, state in examples:
        items: tuple[Outcome, ...] = ()
        if state == "read":
            items = (Outcome(0, "a", "read"),)
        if state == "committed":
            items = (Outcome(0, "a", "committed"),)
        if state == "planned":
            items = (Outcome(0, "a", "planned"),)
        r = CommandResult(
            "fixture.inspect",
            results=items,
            errors=(
                Cause(
                    0,
                    1,
                    Code(4 if code == 6 else code),
                    "refused" if code == 6 else name,
                ),
            )
            if code >= 2
            else (),
            findings=(Finding("check", "error", "a", Code.VALIDATION_FAILURE),)
            if code == 1
            else (),
            skipped=(("b", "cancelled"),) if code == 130 else (),
            preview=name == "preview",
        )
        data = encode(r, Budget())
        assert data == encode(replace(r, results=items[::-1]), Budget())
        obj = json.loads(data)
        assert set(obj) == set(
            [
                "schema_version",
                "command_id",
                "status",
                "exit_code",
                "summary",
                "results",
                "findings",
                "warnings",
                "errors",
                "skipped",
                "limitations",
            ]
        )
        assert (
            obj["schema_version"] == "1.0"
            and obj["status"] == name
            and obj["exit_code"] == code
        )
        assert len(obj["errors"]) == len(r.errors) and len(obj["results"]) == len(items)
        assert data.count(b"\n") == 1 and b"\x1b" not in data


def test_ties_and_progress():
    from itertools import permutations

    causes = tuple(Cause(2, 3, Code(n), "cause") for n in (2, 3, 4, 5))
    for errors in permutations(causes):
        r = CommandResult(errors=errors)
        assert resolve_exit(r) == 4
        for code in (2, 3, 4, 5):
            first = Cause(0, 5, Code(code), "early")
            assert resolve_exit(replace(r, errors=(*errors, first))) == code
        assert resolve_exit(replace(r, delivered=True)) == 6
        assert resolve_exit(replace(r, interrupted=True, delivered=True)) == 130
    for code in (2, 3, 4, 5):
        r = CommandResult(errors=(Cause(0, 0, Code(code), "a"),))
        for state in [
            Outcome(1, "a", "read"),
            Outcome(1, "a", "uncertain"),
            Outcome(1, "a", "failed", ("backup",)),
        ]:
            assert resolve_exit(replace(r, results=(state,))) == 6
        assert resolve_exit(replace(r, results=(Outcome(0, "a", "failed"),))) == code


def test_real_sinks(tmp_path: Path):
    import os

    f = Path(tmp_path) / "readonly"
    f.touch()
    with f.open("rb") as stream:
        assert deliver(b"{}", stream, file=True) == 3
        assert deliver(b"{}", stream, file=True, progress=True) == 6
    read, write = os.pipe()
    os.close(read)
    with os.fdopen(write, "wb", buffering=0) as pipe:
        assert deliver(b"{}", pipe) == 5
