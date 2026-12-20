from __future__ import annotations

# Fixture data is intentionally JSON-shaped and dynamically typed.
# pyright: reportIndexIssue=false, reportArgumentType=false
import json
from pathlib import Path

from typer.testing import CliRunner

from ustaad.cli import app, compose
from ustaad.core import Effect, Mode
from ustaad.core.contracts import ExecutionContext, Grants
from ustaad.core.limits import Budget
from ustaad.utilities.csv import (
    run_convert,
    run_filter,
    run_inspect,
    run_stats,
    run_validate,
)


def _ctx(root: Path, *paths: Path, mode: Mode = Mode.INSPECT) -> ExecutionContext:
    return ExecutionContext(
        "csv.test",
        root,
        root,
        mode,
        Grants(
            frozenset({Effect.READ, Effect.CREATE}), frozenset({root, *paths}), True
        ),
        Budget(),
    )


def test_csv_inspect_handles_quotes_bom_and_multiline(tmp_path: Path):
    source = tmp_path / "data.csv"
    source.write_bytes(
        'name,amount,note\nAlice,2,"hello\nworld"\nBob,3,ok\n'.encode("utf-8-sig")
    )
    data = dict(run_inspect(_ctx(tmp_path, source), str(source)).data)
    assert data["encoding"] == "utf-8-bom"
    assert data["delimiter"] == ","
    assert data["rows"] == 2
    assert data["columns"] == 3


def test_csv_validate_and_stats_report_structure(tmp_path: Path):
    source = tmp_path / "data.csv"
    source.write_text("name,amount\nAlice,2\nBob,\nBad,row,extra\n", encoding="utf-8")
    validation = run_validate(
        _ctx(tmp_path, source),
        str(source),
        required=("amount",),
        types=("amount:number",),
    )
    assert not dict(validation.data)["valid"]
    stats = dict(run_stats(_ctx(tmp_path, source), str(source)).data)
    assert stats["rows"] == 3
    assert stats["columns"]["amount"]["missing"] == 1


def test_csv_filter_and_convert_are_explicit_previews(tmp_path: Path):
    source = tmp_path / "data.csv"
    source.write_text("name,amount\nAlice,2\nBob,3\n", encoding="utf-8")
    filtered = run_filter(
        _ctx(tmp_path, source), str(source), where=("amount>2",), columns=("name",)
    )
    assert dict(filtered.data)["rows"] == [["Bob"]]
    converted = run_convert(_ctx(tmp_path, source), str(source), to="json")
    assert json.loads(dict(converted.data)["content"])[0]["name"] == "Alice"


def test_csv_malformed_and_formula_input_are_not_silently_changed(tmp_path: Path):
    source = tmp_path / "data.csv"
    source.write_text('name,value\nAlice,=1+1\n"broken\n', encoding="utf-8")
    inspected = dict(run_inspect(_ctx(tmp_path, source), str(source)).data)
    assert inspected["malformed_records"]
    assert inspected["formula_cells"] == 1


def test_csv_output_refuses_overwrite_and_preview_writes_nothing(tmp_path: Path):
    source = tmp_path / "data.csv"
    output = tmp_path / "out.json"
    source.write_text("name\nAlice\n", encoding="utf-8")
    output.write_text("existing", encoding="utf-8")
    refused = run_convert(
        _ctx(tmp_path, source, output, mode=Mode.EXECUTE),
        str(source),
        to="json",
        output=str(output),
    )
    assert refused.errors
    preview = run_convert(
        _ctx(tmp_path, source, output, mode=Mode.PREVIEW),
        str(source),
        to="json",
        output=str(tmp_path / "new.json"),
        preview=True,
    )
    assert preview.preview
    assert not (tmp_path / "new.json").exists()


def test_csv_registry_and_cli_help():
    registry = compose()
    assert len(registry.entries) == 115
    assert {key for key in registry.entries if key.startswith("csv.")} == {
        "csv.inspect",
        "csv.validate",
        "csv.stats",
        "csv.filter",
        "csv.sort",
        "csv.dedupe",
        "csv.merge",
        "csv.convert",
    }
    result = CliRunner().invoke(app, ["csv", "convert", "--help"])
    assert result.exit_code == 0
    assert "--reject-formulas" in result.stdout
