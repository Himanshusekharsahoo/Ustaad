"""CSV lifecycle regressions using synthetic inputs only."""

import json
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest
from tests._cli_helpers import python_executable
from typer.testing import CliRunner

from ustaad import cli
from ustaad.core import Effect, Mode
from ustaad.core.contracts import ExecutionContext, Finding, Grants
from ustaad.core.limits import Budget, Limits
from ustaad.core.reporting import resolve_exit
from ustaad.utilities import csv


@pytest.mark.parametrize(
    ("args", "key", "expected"),
    [
        ("inspect c.csv --no-header", "rows", 3),
        ("validate c.csv --header --required a --type b:number", "valid", True),
        ("stats c.csv --header", "rows", 2),
        ("filter c.csv --column a --where b>1", "rows", [["x"]]),
        ("sort c.csv --by b:numeric", "rows", [["x", "1"], ["x", "2"]]),
        ("dedupe c.csv --column a --keep last", "rows", [["x", "1"]]),
        ("merge c.csv other.csv -o merged.csv --preview", "row_count", 3),
        ("convert c.csv --to jsonl", "rows", 2),
    ],
)
def test_cli_values(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    args: str,
    key: str,
    expected: object,
) -> None:
    root = tmp_path.resolve()
    monkeypatch.chdir(root)
    monkeypatch.setattr(
        cli, "locations", lambda: (root / "config.toml", root / "state")
    )
    source = root / "c.csv"
    body = b"a,b\nx,2\nx,1\n"
    source.write_bytes(body)
    (root / "other.csv").write_bytes(b"a,b\ny,3\n")
    result = CliRunner().invoke(cli.app, ["csv", *args.split(), "--format", "json"])
    assert result.exit_code == 0 and not result.stderr
    payload = json.loads(result.stdout)
    assert payload["status"] == ("preview" if "--preview" in args else "success")
    assert payload["data"][key] == expected
    assert not (root / "merged.csv").exists()
    assert source.read_bytes() == body


def context(root: Path) -> ExecutionContext:
    return ExecutionContext(
        "csv.test",
        root,
        root,
        Mode.INSPECT,
        Grants(frozenset({Effect.READ}), frozenset(root.iterdir()), True),
        Budget(),
    )


@pytest.mark.parametrize(
    ("body", "required", "types", "expected"),
    [
        ("1,2\n3,4\n", ("a", "b"), ("b:number",), []),
        ("1,2\n3,4\n", ("a", "absent", "absent"), (), ["missing-required-column"]),
        ("", ("absent",), (), ["missing-required-column"]),
        ("", ("a", "b"), (), []),
        ("1, \n", ("b",), (), ["missing-required-value"]),
        ("1,x\n2,y\n", (), ("b:numeric",), ["type-violation"] * 2),
        ("1,x\n", (), ("absent:number",), ["unknown-type-column"]),
        ("1\n", (), (), ["inconsistent-width"]),
        ('1,"unfinished\n', (), (), ["malformed-record"]),
    ],
)
def test_schema(
    tmp_path: Path,
    body: str,
    required: tuple[str, ...],
    types: tuple[str, ...],
    expected: list[str],
) -> None:
    source = tmp_path / "c.csv"
    source.write_bytes(("a,b\n" + body).encode())
    result = csv.run_validate(
        context(tmp_path), str(source), required, types, has_header=True
    )
    data = dict(result.data)
    assert [f.kind for f in result.findings] == expected
    assert all(f.code == 1 for f in result.findings)
    assert data["valid"] is (not expected)
    assert data["columns"] == 2
    assert data["rows"] == (0 if '"' in body else len(body.splitlines()))
    assert data["findings_count"] == len(expected)
    assert resolve_exit(result) == int(bool(expected))


@pytest.mark.parametrize("spec", ["b", "b:", "b:unknown", ":number", "b:number:bad"])
def test_invalid_declaration(tmp_path: Path, spec: str) -> None:
    source = tmp_path / "c.csv"
    source.write_bytes(b"a,b\n1,2\n")
    result = csv.run_validate(context(tmp_path), str(source), types=(spec,))
    assert resolve_exit(result) == 2


def test_analysis_is_not_validation(tmp_path: Path) -> None:
    source = tmp_path / "c.csv"
    source.write_bytes(b"")
    inspected = csv.run_inspect(context(tmp_path), str(source))
    assert resolve_exit(inspected) == 0
    assert dict(inspected.data)["rows"] == 0
    assert resolve_exit(replace(inspected, findings=(Finding("note"),))) == 0
    invalid = csv.run_validate(context(tmp_path), str(source))
    assert resolve_exit(invalid) == 1
    assert dict(invalid.data)["valid"] is False
    source.write_bytes(b"a,b\n" + b"1,2\n" * 55)
    sample = csv.run_inspect(context(tmp_path), str(source), sample=100)
    assert resolve_exit(sample) == 0
    assert dict(sample.data)["sample"] == [["1", "2"]] * 20
    selection = csv.run_filter(context(tmp_path), str(source))
    assert dict(selection.data)["row_count"] == 55
    assert dict(selection.data)["rows"] == [["1", "2"]] * 50
    assert resolve_exit(selection) == 0


def test_no_header_and_limits(tmp_path: Path) -> None:
    p = tmp_path / "c.csv"
    p.write_bytes(b"a;b\n1;2\n")
    result = csv.run_validate(
        context(tmp_path),
        str(p),
        required=("column_1",),
        has_header=False,
        delimiter=";",
    )
    assert resolve_exit(result) == 0 and dict(result.data)["rows"] == 2
    ctx = replace(context(tmp_path), budget=Budget(Limits(findings=1)))
    assert resolve_exit(csv.run_validate(ctx, str(p), required=("x", "y"))) == 4
    ctx = replace(context(tmp_path), budget=Budget(Limits(input_bytes=2)))
    assert resolve_exit(csv.run_stats(ctx, str(p))) == 4
    assert (
        resolve_exit(
            csv.run_filter(replace(context(tmp_path), grants=Grants()), str(p))
        )
        == 4
    )


def test_invalid_options_have_no_implicit_fallback(tmp_path: Path) -> None:
    p = tmp_path / "c.csv"
    p.write_bytes(b"a,b\n1,x\n")
    args = (context(tmp_path), str(p))
    for result in (
        csv.run_filter(*args, mode="maybe"),
        csv.run_filter(*args, columns=("x",)),
        csv.run_filter(*args, columns=("a", "a")),
        csv.run_filter(*args, where=("a>bad",)),
        csv.run_sort(*args, by=("a:bogus",)),
        csv.run_sort(*args, empty="wrong"),
        csv.run_dedupe(*args, keep="wrong"),
        csv.run_merge(*args, mode="wrong"),
        csv.run_merge(*args, source_column="a"),
        csv.run_convert(*args, from_format="bad"),
        csv.run_convert(*args, to="bad"),
    ):
        assert resolve_exit(result) == 2
    assert resolve_exit(csv.run_sort(*args, by=("b:number",))) == 3
    assert resolve_exit(csv.run_filter(*args, where=("b<2",))) == 3


def test_existing_transform_options(tmp_path: Path) -> None:
    p = tmp_path / "c.csv"
    p.write_bytes(b"a,b\n1,x\n1,y\n2,\n")
    q = tmp_path / "other.csv"
    q.write_bytes(b"c,a\nz,3\n")
    args = (context(tmp_path), str(p))
    selected = csv.run_filter(*args, where=("a=2", "b=<EMPTY>"), columns=("a",))
    assert dict(selected.data)["rows"] == [["2"]]
    retained = csv.run_dedupe(*args, columns=("a",), keep="last")
    assert dict(retained.data)["rows"] == [["1", "y"], ["2", ""]]
    assert dict(retained.data)["duplicate_count"] == 1
    paths = (str(p), str(q))
    assert resolve_exit(csv.run_merge(*args, inputs=paths, mode="aligned")) == 3
    merged = csv.run_merge(*args, inputs=paths, mode="aligned", allow_missing=True)
    assert dict(merged.data)["rows"] == [
        ["1", "x", ""],
        ["1", "y", ""],
        ["2", "", ""],
        ["3", "", "z"],
    ]
    assert (
        dict(csv.run_convert(*args, to="tsv").data)["content"]
        == "a\tb\n1\tx\n1\ty\n2\t\n"
    )
    p.write_bytes(b'{"a":"x"}\n{"a":"y"}\n')
    result = csv.run_convert(*args, from_format="jsonl", to="csv")
    assert dict(result.data)["content"] == "a\nx\ny\n"


@pytest.mark.parametrize("ending", ["\n", "\r\n"])
def test_dialect(tmp_path: Path, ending: str) -> None:
    p = tmp_path / "c.csv"
    p.write_bytes(f'a,b{ending}"é,雪","one{ending}two"{ending}'.encode())
    result = csv.run_inspect(context(tmp_path), str(p), has_header=True)
    assert dict(result.data)["sample"] == [["é,雪", f"one{ending}two"]]
    p.write_bytes(b"0;2\n1;3\n")
    result = csv.run_inspect(context(tmp_path), str(p), delimiter=";")
    assert dict(result.data)["rows"] == 2
    assert dict(result.data)["headers"] == ["column_1", "column_2"]


@pytest.mark.parametrize(
    ("args", "code"),
    [
        ("validate --required absent --header", 1),
        ("validate --type b:number", 1),
        ("filter --where absent=1", 2),
        ("filter --where broken", 2),
        ("filter --where a=99 --where absent=1", 2),
        ("sort --by absent", 2),
        ("dedupe --column absent", 2),
        ("merge other.csv -o out", 3),
        ("convert --from json -o out", 3),
        ("validate --type bad", 2),
        ("stats --delimiter xx", 2),
        ("inspect --delimiter xx", 2),
        ("filter --where a=99", 0),
    ],
)
@pytest.mark.parametrize("fmt", ["json", "human"])
def test_process(tmp_path: Path, args: str, code: int, fmt: str) -> None:
    root = tmp_path.resolve()
    body = b"a,b\n1,x\n3,y\n"
    (root / "c.csv").write_bytes(body)
    (root / "other.csv").write_bytes(b"a,c\n1,2\n")
    cmd, *options = args.split()
    # Keep real Typer dispatch and OS exit status, isolate user config and state.
    proc = subprocess.run(
        [
            python_executable(),
            "-B",
            "-c",
            "from pathlib import Path; from ustaad import cli; "
            "cli.locations=lambda:(Path.cwd()/'config.toml',Path.cwd()/'state'); "
            "from ustaad.__main__ import main; main()",
            "csv",
            cmd,
            "c.csv",
            *options,
            "--format",
            fmt,
        ],
        cwd=root,
        capture_output=True,
        timeout=45,
        check=False,
    )
    assert proc.returncode == code, (proc.stdout, proc.stderr)
    assert (root / "c.csv").read_bytes() == body
    assert not (root / "out").exists()
    if fmt == "json":
        result = json.loads(proc.stdout)
        assert result["exit_code"] == code
        assert (
            result["status"]
            == ["success", "validation_failed", "usage_error", "input_error"][code]
        )
        assert bool(proc.stderr) == bool(code)
        if code == 1:
            assert result["data"]["valid"] is False
            assert result["findings"][0]["code"] == 1
        elif code:
            assert result["errors"][0]["code"] == code
        else:
            assert result["data"]["row_count"] == 0
            assert result["data"]["rows"] == []
    else:
        assert bool(proc.stderr) == (code > 1)
        assert b"CSV" in (proc.stdout + proc.stderr)
        if code == 1:
            assert b"failed" in proc.stdout.lower()


@pytest.mark.parametrize(
    "name",
    ["inspect", "validate", "stats", "filter", "sort", "dedupe", "merge", "convert"],
)
def test_missing_file(tmp_path: Path, name: str) -> None:
    run = getattr(csv, "run_" + name)
    assert resolve_exit(run(context(tmp_path), str(tmp_path / "missing"))) == 3


@pytest.mark.parametrize("name", ["filter", "sort", "dedupe", "merge", "convert"])
@pytest.mark.parametrize("bad", [b"", b'a,b\n1,2\n"broken', b"a,b\n1,2,3\n"])
def test_no_partial_file(tmp_path: Path, name: str, bad: bytes) -> None:
    source = tmp_path / "c.csv"
    source.write_bytes(bad)
    out = tmp_path / "out"
    ctx = ExecutionContext(
        "csv." + name,
        tmp_path,
        tmp_path,
        Mode.EXECUTE,
        Grants(frozenset({Effect.READ, Effect.CREATE}), frozenset({source, out}), True),
        Budget(),
    )
    result = getattr(csv, "run_" + name)(ctx, str(source), output=str(out))
    assert resolve_exit(result) == 3
    assert source.read_bytes() == bad and not out.exists()


@pytest.mark.parametrize("name", ["filter", "sort", "dedupe", "merge", "convert"])
def test_preview_create_and_conflict(tmp_path: Path, name: str) -> None:
    p = tmp_path / "c.csv"
    original = b"a,b\n2,z\n1,x\n"
    p.write_bytes(original)
    out = tmp_path / "out"
    run = getattr(csv, "run_" + name)

    def invoke(mode: Mode):
        ctx = ExecutionContext(
            "csv." + name,
            tmp_path,
            tmp_path,
            mode,
            Grants(frozenset({Effect.READ, Effect.CREATE}), frozenset({p, out}), True),
            Budget(),
        )
        return run(ctx, str(p), output=str(out), preview=mode == Mode.PREVIEW)

    preview = invoke(Mode.PREVIEW)
    assert resolve_exit(preview) == 0 and preview.preview and not out.exists()
    assert resolve_exit(invoke(Mode.EXECUTE)) == 0
    if name == "convert":
        assert json.loads(out.read_bytes()) == [
            {"a": "2", "b": "z"},
            {"a": "1", "b": "x"},
        ]
    else:
        assert out.read_bytes() == (b"a,b\n1,x\n2,z\n" if name == "sort" else original)
    out.write_bytes(b"existing")
    assert resolve_exit(invoke(Mode.EXECUTE)) == 4
    assert out.read_bytes() == b"existing" and p.read_bytes() == original


def test_analysis_and_limits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    p = tmp_path / "c.csv"
    p.write_bytes(b'a,b\n1,x\n"broken')
    result = csv.run_inspect(context(tmp_path), str(p))
    assert resolve_exit(result) == 0 and result.findings[0].severity == "warning"
    stats = csv.run_stats(context(tmp_path), str(p))
    assert resolve_exit(stats) == 0 and dict(stats.data)["complete"] is False
    p.write_bytes(b"a,a\n1,2\n")
    assert (
        resolve_exit(csv.run_validate(context(tmp_path), str(p), has_header=True)) == 1
    )
    p.write_bytes(b"a,b\n1,x\n2,y\n")
    monkeypatch.setattr(csv, "MAX_ROWS", 2)
    assert resolve_exit(csv.run_filter(context(tmp_path), str(p))) == 4


def test_safety_and_numeric_order(tmp_path: Path) -> None:
    p = tmp_path / "c.csv"
    p.write_bytes(b"a,b\n1,2\n2,\n3,11\n")
    result = csv.run_sort(context(tmp_path), str(p), by=("b:numeric:desc",))
    assert dict(result.data)["rows"] == [["3", "11"], ["1", "2"], ["2", ""]]
    p.write_bytes(b"a,b\n1,=1+1\n")
    assert (
        resolve_exit(csv.run_filter(context(tmp_path), str(p), reject_formulas=True))
        == 4
    )
    p.write_bytes(b'[{"name":"=1+1"}]')
    result = csv.run_convert(
        context(tmp_path), str(p), from_format="json", to="csv", reject_formulas=True
    )
    assert resolve_exit(result) == 4


@pytest.mark.parametrize(
    ("conditions", "matches"),
    [
        (("a!x=1",), [0]),
        (("a!x!=1",), [1]),
        (("a!x>=1", "a!x<3"), [0]),
        (("item.id=abc!=!?",), [0]),
        (("full name=Sam Lee",), [1]),
        (("量<=2",), [0]),
        (("b>2",), [1]),
        (("b!=4",), [0]),
        (("b=99",), []),
        (("b!!=z",), [1]),
    ],
)
def test_filter_headers(
    tmp_path: Path, conditions: tuple[str, ...], matches: list[int]
) -> None:
    source = tmp_path / "c.csv"
    headers = ["a!x", "item.id", "full name", "量", "b", "b!"]
    rows = [
        ["1", "abc!=!?", "Ali", "2", "2", "z"],
        ["3", "x", "Sam Lee", "4", "4", "y"],
    ]
    body = "".join(",".join(row) + "\n" for row in [headers, *rows]).encode()
    source.write_bytes(body)
    result = csv.run_filter(context(tmp_path), str(source), where=conditions)
    assert resolve_exit(result) == 0
    data = dict(result.data)
    assert data["headers"] == headers
    assert data["rows"] == [rows[i] for i in matches]
    assert data["row_count"] == len(matches)
    assert data["preview"] is True and source.read_bytes() == body


@pytest.mark.parametrize(
    ("by", "empty", "order"),
    [
        (("asc:desc",), "last", [1, 0, 2]),
        (("asc:asc",), "last", [0, 2, 1]),
        (("desc:asc",), "last", [2, 1, 0]),
        (("desc:desc",), "last", [0, 1, 2]),
        (("numeric:number",), "first", [2, 1, 0]),
        (("number:numeric:desc",), "last", [0, 1, 2]),
        (("asc", "desc:asc"), "last", [2, 0, 1]),
    ],
)
def test_sort_headers(
    tmp_path: Path, by: tuple[str, ...], empty: str, order: list[int]
) -> None:
    source = tmp_path / "c.csv"
    body = b"asc,desc,numeric,number\na,c,10,10\nb,b,2,2\na,a,,\n"
    source.write_bytes(body)
    rows = [["a", "c", "10", "10"], ["b", "b", "2", "2"], ["a", "a", "", ""]]
    result = csv.run_sort(context(tmp_path), str(source), by=by, empty=empty)
    assert resolve_exit(result) == 0
    data = dict(result.data)
    assert data["headers"] == ["asc", "desc", "numeric", "number"]
    assert data["rows"] == [rows[i] for i in order]
    assert data["preview"] is True and source.read_bytes() == body


@pytest.mark.parametrize("expr", ["=1", "!=1", "a!x", "missing=1", "a!x>bad"])
def test_filter_invalid_condition(tmp_path: Path, expr: str) -> None:
    source = tmp_path / "c.csv"
    source.write_bytes(b"a!x,b\n1,2\n")
    result = csv.run_filter(
        context(tmp_path), str(source), where=("b=2", expr), mode="or"
    )
    assert resolve_exit(result) == 2


@pytest.mark.parametrize("spec", ["asc:asc:desc", "desc:bad", "absent:asc"])
def test_sort_invalid_spec(tmp_path: Path, spec: str) -> None:
    source = tmp_path / "c.csv"
    source.write_bytes(b"asc,desc\n1,2\n")
    assert resolve_exit(csv.run_sort(context(tmp_path), str(source), by=(spec,))) == 2


@pytest.mark.parametrize("fmt", ["human", "json"])
@pytest.mark.parametrize(
    ("command", "option", "expr", "rows"),
    [
        ("filter", "--where", "a!x=1", [["1", "2"]]),
        ("sort", "--by", "asc:desc", [["3", "4"], ["1", "2"]]),
    ],
)
def test_compatibility_cli(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fmt: str,
    command: str,
    option: str,
    expr: str,
    rows: list[list[str]],
) -> None:
    root = tmp_path.resolve()
    monkeypatch.chdir(root)
    monkeypatch.setattr(
        cli, "locations", lambda: (root / "config.toml", root / "state")
    )
    source = root / "c.csv"
    body = b"a!x,asc\n1,2\n3,4\n"
    source.write_bytes(body)
    result = CliRunner().invoke(
        cli.app, ["csv", command, "c.csv", option, expr, "--format", fmt]
    )
    assert result.exit_code == 0, result.output
    assert not result.stderr and source.read_bytes() == body
    if fmt == "json":
        payload = json.loads(result.stdout)
        assert payload["exit_code"] == 0 and payload["status"] == "success"
        assert payload["data"]["headers"] == ["a!x", "asc"]
        assert payload["data"]["rows"] == rows
        assert payload["data"]["preview"] is True
    else:
        assert "CSV transformation preview generated" in result.stdout
