"""Comprehensive unit, safety, precision, and engine tests for JSON Toolkit."""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from pathlib import Path
from typing import cast

import pytest

from ustaad.commands.json import (
    build_json_diff_execution,
    build_json_format_execution,
    build_json_minify_execution,
    build_json_query_execution,
    build_json_stats_execution,
    build_json_validate_execution,
)
from ustaad.core import Mode
from ustaad.core.contracts import CommandResult, ExecutionContext, Grants
from ustaad.core.json_codec import (
    format_json_number,
    format_json_string,
    iterencode_json,
)
from ustaad.core.limits import Budget, Limits
from ustaad.core.reporting import encode, resolve_exit
from ustaad.exit_codes import ExitCode
from ustaad.utilities.json import (
    DEFAULT_INDENT,
    JsonFormatOptions,
    JsonFormatRequest,
    JsonMinifyOptions,
    JsonMinifyRequest,
    JsonQueryRequest,
    JsonStatsRequest,
    JsonValidateRequest,
    JsonValidationError,
    compare_json_values,
    compute_json_stats,
    ensure_json_diff_request,
    ensure_json_format_request,
    ensure_json_minify_request,
    ensure_json_query_request,
    ensure_json_stats_request,
    ensure_json_validate_request,
    evaluate_query,
    format_json_bytes,
    minify_json_bytes,
    parse_json_bytes,
    parse_json_strict,
    parse_query_path,
    run_json_diff,
    run_json_format,
    run_json_minify,
    run_json_query,
    run_json_stats,
    run_json_validate,
    serialize_json,
)
from ustaad.utilities.json._common import (
    UTF8_BOM,
    TextCommandFailure,
    canonical_decimal,
    numbers_equal,
)


def _ctx(
    cmd: str,
    cwd: Path,
    mode: Mode,
    grants: Grants,
    *,
    limits: Limits | None = None,
    protected: tuple[Path, ...] = (),
) -> ExecutionContext:
    budget = Budget(limits) if limits is not None else Budget()
    return ExecutionContext(cmd, cwd, cwd, mode, grants, budget, protected=protected)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_strict_parser_root_types_and_bom() -> None:
    cases: tuple[tuple[bytes, str, object], ...] = (
        (b"{}", "object", {}),
        (b"[]", "array", []),
        (b'"hello"', "string", "hello"),
        (b"42", "number", 42),
        (b"true", "boolean", True),
        (b"false", "boolean", False),
        (b"null", "null", None),
    )
    for raw, expected_type, expected_val in cases:
        parsed = parse_json_bytes(UTF8_BOM + raw)
        assert parsed.has_bom is True
        assert parsed.root_type == expected_type
        assert parsed.value == expected_val
        assert type(parsed.value) is type(expected_val)

    no_bom = parse_json_bytes(b"\n  [1, 2]\r\n")
    assert no_bom.has_bom is False
    assert no_bom.physical_lines == 2


def test_dec006_numeric_precision_and_codec_bounds() -> None:
    big_int = 900719925474099312345678901234567890
    high_prec = "123456789012345678901234567890.000000000000000000000000000000123456789"
    src = (
        f'{{"big": {big_int}, "hp": {high_prec}, '
        f'"neg_zero": -0, "tiny": 1e-35, "flag": true, "num_one": 1}}'
    ).encode()
    parsed = parse_json_bytes(src)
    obj = cast(dict[str, object], parsed.value)
    assert type(obj["big"]) is int
    assert obj["big"] == big_int
    assert isinstance(obj["hp"], Decimal)
    assert str(obj["hp"]) == high_prec
    assert obj["neg_zero"] == 0
    assert numbers_equal(1, Decimal("1.000"))
    assert numbers_equal(1, Decimal("1e0"))
    assert numbers_equal(Decimal("-0"), 0)
    assert canonical_decimal(Decimal(high_prec)) == Decimal(high_prec)

    # Codec round-trip without quoting or float rounding
    formatted, root_type, _, _ = format_json_bytes(src, JsonFormatOptions(indent=2))
    assert root_type == "object"
    reparsed = parse_json_bytes(formatted)
    assert reparsed.value == parsed.value
    assert f'"hp": {high_prec}' in formatted.decode("utf-8")
    assert f'"{high_prec}"' not in formatted.decode("utf-8")

    # Envelope reporting serialization preserves Decimal numbers cleanly
    ok_res = encode(
        CommandResult(
            "json.query",
            data=(("precise", Decimal("0.1")), ("flag", True)),
        ),
        Budget(),
    )
    decoded_env = json.loads(ok_res.decode("utf-8"), parse_float=Decimal)
    assert decoded_env["data"]["precise"] == Decimal("0.1")

    # Reject non-finite values and codec boundaries
    for bad in (b"NaN", b"Infinity", b"-Infinity", b"[NaN]", b'{"x": -Infinity}'):
        with pytest.raises(JsonValidationError, match="Non-standard"):
            parse_json_bytes(bad)

    with pytest.raises(TextCommandFailure) as len_exc:
        parse_json_strict("1" * 257)
    assert len_exc.value.code == ExitCode.SAFETY_REFUSAL

    with pytest.raises(TextCommandFailure) as exp_exc:
        parse_json_strict("1e10001")
    assert exp_exc.value.code == ExitCode.SAFETY_REFUSAL

    with pytest.raises(ValueError, match="unpaired-surrogate"):
        format_json_string("\ud800")
    with pytest.raises(ValueError, match="non-finite-number"):
        format_json_number(float("nan"))
    with pytest.raises(ValueError, match="non-finite-number"):
        format_json_number(Decimal("Infinity"))
    with pytest.raises(ValueError, match="number-token-limit"):
        format_json_number(10**400, max_number_len=320)
    with pytest.raises(ValueError, match="indent"):
        list(iterencode_json({}, indent=-1))
    with pytest.raises(ValueError, match="indent"):
        list(iterencode_json({}, indent=True))
    with pytest.raises(TypeError, match="strings"):
        list(iterencode_json({1: "a"}))
    with pytest.raises(TypeError, match="JSON serializable"):
        list(iterencode_json(object()))
    assert "".join(iterencode_json(1.5)) == "1.5"
    assert "".join(iterencode_json({"b": 1, "a": 2}, sort_keys=True)) == '{"a":2,"b":1}'
    assert (
        "".join(iterencode_json({"k": "héllo"}, ensure_ascii=True))
        == '{"k":"h\\u00e9llo"}'
    )


def test_dec007_duplicate_key_detection_and_strict_syntax() -> None:
    # Escaped equivalent key ("\u0061" == "a") must fail at every nesting depth
    nested = '{\n  "outer": [\n    {\n      "a": 1,\n      "\\u0061": 2\n    }\n  ]\n}'
    with pytest.raises(JsonValidationError) as dup_exc:
        parse_json_strict(nested)
    assert dup_exc.value.kind == "duplicate-key"
    assert dup_exc.value.line == 5
    assert dup_exc.value.column == 7
    assert dup_exc.value.path == "$.outer[0].a"

    # Valid surrogate pair decodes properly; unpaired surrogates rejected
    pair = parse_json_strict('{"rocket": "\\uD83D\\uDE80"}')
    assert pair.value == {"rocket": "\U0001f680"}

    for bad_text, expected_kind in (
        ("", "empty-json"),
        ("01", "json-syntax"),
        ("1.", "json-syntax"),
        ("1e+", "json-syntax"),
        ("-", "json-syntax"),
        ("-x", "json-syntax"),
        ('{"a": 1,}', "trailing-comma"),
        ("[1,]", "trailing-comma"),
        ("]", "trailing-comma"),
        ("// comment\n{}", "json-comment"),
        ("{} /* c */", "json-comment"),
        ("{/* c */ }", "json-comment"),
        ("{}{}", "trailing-data"),
        ('"unterminated', "unterminated-string"),
        ('"\\', "unterminated-string"),
        ('"bad\nctrl"', "invalid-string"),
        ('"\\x41"', "invalid-escape"),
        ('"\\u12"', "invalid-escape"),
        ('"\\u123G"', "invalid-escape"),
        ('"\\uD800"', "unpaired-surrogate"),
        ('"\\uDC00"', "unpaired-surrogate"),
        ('"\ud800"', "unpaired-surrogate"),
        ("{1: 2}", "json-syntax"),
        ('{"a" 1}', "json-syntax"),
        ('{"a": 1 "b": 2}', "json-syntax"),
        ("[1 2]", "json-syntax"),
        ('{"a": [1', "unterminated-container"),
        ("nul", "json-syntax"),
    ):
        with pytest.raises(JsonValidationError) as err:
            parse_json_strict(bad_text)
        assert err.value.kind == expected_kind


def test_resource_limits_prevent_deep_recursion_and_large_structures(
    tmp_path: Path,
) -> None:
    # Iterative nesting depth check prevents Python stack overflow
    deep_json = "[" * 500 + "1" + "]" * 500
    with pytest.raises(TextCommandFailure) as depth_exc:
        parse_json_strict(deep_json, max_depth=32)
    assert depth_exc.value.code == ExitCode.SAFETY_REFUSAL

    # Node, member, and element limits enforced deterministically
    with pytest.raises(TextCommandFailure) as node_exc:
        parse_json_strict("[1, 2, 3, 4, 5]", max_nodes=4)
    assert node_exc.value.code == ExitCode.SAFETY_REFUSAL

    with pytest.raises(TextCommandFailure) as arr_exc:
        parse_json_strict("[1, 2, 3, 4]", max_elements=3)
    assert arr_exc.value.code == ExitCode.SAFETY_REFUSAL

    with pytest.raises(TextCommandFailure) as obj_exc:
        parse_json_strict('{"a": 1, "b": 2, "c": 3}', max_members=2)
    assert obj_exc.value.code == ExitCode.SAFETY_REFUSAL

    # Output byte limit enforced cleanly during serialization
    with pytest.raises(TextCommandFailure) as out_exc:
        serialize_json({"text": "x" * 200}, max_output_bytes=64)
    assert out_exc.value.code == ExitCode.SAFETY_REFUSAL

    # Validate respects execution budget limits
    src = tmp_path / "deep.json"
    src.write_text("{" + '"a":' * 40 + "1" + "}" * 40, encoding="utf-8")
    ctx = _ctx(
        "json.validate",
        tmp_path,
        Mode.INSPECT,
        Grants(frozenset()),
        limits=Limits(depth=8),
    )
    res = run_json_validate(JsonValidateRequest(str(src)), ctx)
    assert resolve_exit(res) == ExitCode.SAFETY_REFUSAL


def test_format_and_minify_engines_safety_and_semantics(tmp_path: Path) -> None:
    raw = UTF8_BOM + '{"b": 1, "a": "caf\u00e9", "big": 9007199254740993}\r\n'.encode()
    inp = tmp_path / "source ✨.json"
    inp.write_bytes(raw)
    before_sha = _sha256(inp)

    out_fmt = tmp_path / "formatted.json"
    _, write_mode, write_grants = build_json_format_execution(
        str(inp), str(out_fmt), JsonFormatOptions(), cwd=tmp_path
    )

    # Invalid indent rejected cleanly (usage error)
    bad_opt_0 = run_json_format(
        JsonFormatRequest(str(inp), str(out_fmt), JsonFormatOptions(indent=0)),
        _ctx("json.format", tmp_path, write_mode, write_grants),
    )
    assert resolve_exit(bad_opt_0) == ExitCode.USAGE_ERROR
    bad_opt_9 = run_json_format(
        JsonFormatRequest(str(inp), str(out_fmt), JsonFormatOptions(indent=9)),
        _ctx("json.format", tmp_path, write_mode, write_grants),
    )
    assert resolve_exit(bad_opt_9) == ExitCode.USAGE_ERROR

    # Dry-run creates no file
    _, dry_mode, dry_grants = build_json_format_execution(
        str(inp),
        str(out_fmt),
        JsonFormatOptions(indent=4, sort_keys=True, ensure_ascii=True, dry_run=True),
        cwd=tmp_path,
    )
    dry_ctx = _ctx("json.format", tmp_path, dry_mode, dry_grants)
    dry_res = run_json_format(
        JsonFormatRequest(
            str(inp),
            str(out_fmt),
            JsonFormatOptions(
                indent=4, sort_keys=True, ensure_ascii=True, dry_run=True
            ),
        ),
        dry_ctx,
    )
    assert resolve_exit(dry_res) == ExitCode.SUCCESS
    assert dry_res.preview is True
    assert not out_fmt.exists()
    assert _sha256(inp) == before_sha

    # Actual write creates LF + single final newline formatted output
    ctx = _ctx("json.format", tmp_path, write_mode, write_grants)
    res = run_json_format(
        JsonFormatRequest(
            str(inp),
            str(out_fmt),
            JsonFormatOptions(
                indent=DEFAULT_INDENT, sort_keys=True, ensure_ascii=False
            ),
        ),
        ctx,
    )
    assert resolve_exit(res) == ExitCode.SUCCESS
    out_bytes = out_fmt.read_bytes()
    assert b"\r\n" not in out_bytes
    assert out_bytes.endswith(b"\n") and not out_bytes.endswith(b"\n\n")
    assert out_bytes.decode("utf-8") == (
        '{\n  "a": "café",\n  "b": 1,\n  "big": 9007199254740993\n}\n'
    )
    assert _sha256(inp) == before_sha

    # Overwrite refusal & same-path refusal
    dup_res = run_json_format(
        JsonFormatRequest(str(inp), str(out_fmt), JsonFormatOptions()),
        ctx,
    )
    assert resolve_exit(dup_res) == ExitCode.SAFETY_REFUSAL

    same_res = run_json_format(
        JsonFormatRequest(str(inp), str(inp), JsonFormatOptions()),
        ctx,
    )
    assert resolve_exit(same_res) == ExitCode.SAFETY_REFUSAL

    # Minify compact no final newline + size expansion edge case
    min_out = tmp_path / "min.json"
    _, min_mode, min_grants = build_json_minify_execution(
        str(inp), str(min_out), JsonMinifyOptions(), cwd=tmp_path
    )
    min_res = run_json_minify(
        JsonMinifyRequest(str(inp), str(min_out), JsonMinifyOptions(ensure_ascii=True)),
        _ctx("json.minify", tmp_path, min_mode, min_grants),
    )
    assert resolve_exit(min_res) == ExitCode.SUCCESS
    assert min_out.read_bytes() == (b'{"b":1,"a":"caf\\u00e9","big":9007199254740993}')

    # Size-increase reporting when ASCII escaping expands input
    tiny = tmp_path / "tiny.json"
    tiny.write_text('{"k":"é"}', encoding="utf-8")
    tiny_out = tmp_path / "tiny.min.json"
    _, exp_mode, exp_grants = build_json_minify_execution(
        str(tiny),
        str(tiny_out),
        JsonMinifyOptions(ensure_ascii=True),
        cwd=tmp_path,
    )
    exp_res = run_json_minify(
        JsonMinifyRequest(
            str(tiny), str(tiny_out), JsonMinifyOptions(ensure_ascii=True)
        ),
        _ctx("json.minify", tmp_path, exp_mode, exp_grants),
    )
    assert resolve_exit(exp_res) == ExitCode.SUCCESS
    assert any(k == "Size increase" for k, _ in exp_res.summary_items)
    assert (
        minify_json_bytes(b'{"b": 1, "a": 2}', JsonMinifyOptions(sort_keys=True))[0]
        == b'{"a":2,"b":1}'
    )


def test_diff_engine_ordered_unordered_and_bounds(tmp_path: Path) -> None:
    # Semantically identical modulo formatting, key order, and numeric spelling
    same_report = compare_json_values(
        {"b": 1, "a": [1, Decimal("2.0"), {"x": True}]},
        {"a": [Decimal("1e0"), 2, {"x": True}], "b": Decimal("1.0")},
    )
    assert same_report.equal is True
    assert same_report.total_differences == 0

    # Booleans and integers remain strictly distinct
    bool_vs_int = compare_json_values({"v": True}, {"v": 1})
    assert bool_vs_int.equal is False
    assert bool_vs_int.entries[0].kind == "type_changed"

    # Ordered arrays treat reordered elements as element-level diffs
    left_arr: list[object] = [1, {"k": [10, 20]}, 2, 2]
    right_arr: list[object] = [2, 1, {"k": [20, 10]}, 3]
    ordered = compare_json_values(left_arr, right_arr, unordered_arrays=False)
    assert ordered.equal is False
    assert ordered.total_differences > 0

    # Multiset unordered arrays treat duplicates cleanly & nested arrays consistently
    equiv_unordered = compare_json_values(
        left_arr, [2, 2, {"k": [20, 10]}, 1], unordered_arrays=True
    )
    assert equiv_unordered.equal is True

    # Unmatched duplicates emit array-level diffs without positional indices
    mismatch_unordered = compare_json_values(
        [1, 1, 2], [1, 2, 2], unordered_arrays=True
    )
    assert mismatch_unordered.equal is False
    assert any(
        e.path == "$" and e.detail is not None and "unordered" in e.detail
        for e in mismatch_unordered.entries
    )
    assert mismatch_unordered.removed_count == 1
    assert mismatch_unordered.added_count == 1

    # Bounded diff operations & truncated findings
    with pytest.raises(TextCommandFailure) as work_exc:
        compare_json_values(list(range(50)), list(range(50)), max_ops=10)
    assert work_exc.value.code == ExitCode.SAFETY_REFUSAL

    many = compare_json_values(list(range(20)), list(range(100, 120)), max_entries=5)
    assert many.truncated is True
    assert many.total_differences == 20
    assert len(many.entries) == 5

    # Run through file command handler
    a_file = tmp_path / "a.json"
    b_file = tmp_path / "b.json"
    a_file.write_text('{"x": [1, 2]}', encoding="utf-8")
    b_file.write_text('{"x": [2, 1]}', encoding="utf-8")
    req, mode, grants = build_json_diff_execution(
        str(a_file), str(b_file), unordered_arrays=False, cwd=tmp_path
    )
    diff_res = run_json_diff(req, _ctx("json.diff", tmp_path, mode, grants))
    assert resolve_exit(diff_res) == ExitCode.SUCCESS
    assert diff_res.message is not None
    assert "differ" in diff_res.message.lower()


def test_query_engine_grammar_null_vs_missing_and_limits(tmp_path: Path) -> None:
    doc: dict[str, object] = {
        "name": "Ustaad",
        "users": [{"name": "Ada", "role": "admin"}, {"name": "Grace", "role": "dev"}],
        "app.version": "0.1.0",
        "settings": {"api.url": "https://localhost"},
        "": "empty-key",
        "empty_null": None,
        "flag": False,
        "pi": Decimal("3.1415926535897932384626"),
        'quote"key': {"nested\nline": "ok"},
    }

    cases: tuple[tuple[str, object], ...] = (
        ("$", doc),
        ("name", "Ustaad"),
        ("$.name", "Ustaad"),
        ("users[0]", {"name": "Ada", "role": "admin"}),
        ("users[0].name", "Ada"),
        ("$.users[1].role", "dev"),
        ('["app.version"]', "0.1.0"),
        ('settings["api.url"]', "https://localhost"),
        ('[""]', "empty-key"),
        ("empty_null", None),
        ("flag", False),
        ("pi", Decimal("3.1415926535897932384626")),
        ('["quote\\"key"]["nested\\nline"]', "ok"),
        ('$["\\u006eame"]', "Ustaad"),
    )
    for path, expected in cases:
        segs = parse_query_path(path)
        found, val, _ = evaluate_query(doc, segs)
        assert found is True
        assert val == expected

    # Missing or type-mismatched segments return unresolved (found=False)
    for unresolved in ("missing", "users[5]", "name.sub", "name[0]", "users.name"):
        segs = parse_query_path(unresolved)
        found, _, reason = evaluate_query(doc, segs)
        assert found is False
        assert reason != ""

    # Malformed syntax fails with USAGE_ERROR (2)
    for bad_q in (
        "",
        "   ",
        "..",
        "$foo",
        "a..b",
        "a.",
        "a[-1]",
        "a[01]",
        "a[*]",
        "$..b",
        "a[?(@.x)]",
        "a['single']",
        'a["bad\\x"]',
        "a[1",
        'a["unterminated',
        "a[1]x",
    ):
        with pytest.raises(TextCommandFailure) as syn_exc:
            parse_query_path(bad_q)
        assert syn_exc.value.code == ExitCode.USAGE_ERROR

    # Bounded query length, segment count, index magnitude -> SAFETY_REFUSAL (4)
    for over_q in (
        "a" * 513,
        ".".join(["a"] * 65),
        "users[1000001]",
    ):
        with pytest.raises(TextCommandFailure) as lim_exc:
            parse_query_path(over_q)
        assert lim_exc.value.code == ExitCode.SAFETY_REFUSAL

    # Null scalar returns exit code 0 via command execution; missing key returns 1
    q_file = tmp_path / "q.json"
    q_file.write_text('{"n": null, "a": "ok"}', encoding="utf-8")
    req_null, q_mode, q_grants = build_json_query_execution(
        str(q_file), query="n", cwd=tmp_path
    )
    res_null = run_json_query(req_null, _ctx("json.query", tmp_path, q_mode, q_grants))
    assert resolve_exit(res_null) == ExitCode.SUCCESS

    res_miss = run_json_query(
        JsonQueryRequest(str(q_file), "missing"),
        _ctx("json.query", tmp_path, q_mode, q_grants),
    )
    assert resolve_exit(res_miss) == ExitCode.VALIDATION_FAILURE


def test_stats_and_shared_validation_safety_contracts(tmp_path: Path) -> None:
    parsed = parse_json_bytes(
        b'{"a": [1, 2.5, true, false, null, "h\xc3\xa9llo"], "b": {"a": "nested"}}'
    )
    stats = compute_json_stats(parsed)
    assert stats.total_nodes == 10
    assert stats.object_count == 2
    assert stats.array_count == 1
    assert stats.string_count == 2
    assert stats.number_count == 2
    assert stats.boolean_count == 2
    assert stats.null_count == 1
    assert stats.object_members == 3
    assert stats.array_elements == 6
    assert stats.unique_key_count == 2
    assert stats.max_depth == 2
    assert stats.max_object_size == 2
    assert stats.max_array_length == 6

    scalar_stats = compute_json_stats(parse_json_bytes(b'"single"'))
    assert scalar_stats.total_nodes == 1
    assert scalar_stats.max_depth == 0
    assert scalar_stats.root_type == "string"

    # Protected path, missing file, invalid encoding / binary NUL bytes
    miss = tmp_path / "missing.json"
    bad_utf8 = tmp_path / "bad.bin"
    bad_utf8.write_bytes(b"\xff\xfe\x00\x01")
    protected = tmp_path / "secret.json"
    protected.write_text("{}", encoding="utf-8")

    s_req, s_mode, s_grants = build_json_stats_execution(str(miss), cwd=tmp_path)
    miss_res = run_json_stats(s_req, _ctx("json.stats", tmp_path, s_mode, s_grants))
    assert resolve_exit(miss_res) == ExitCode.INPUT_ERROR

    _, b_mode, b_grants = build_json_stats_execution(str(bad_utf8), cwd=tmp_path)
    bin_res = run_json_stats(
        JsonStatsRequest(str(bad_utf8)),
        _ctx("json.stats", tmp_path, b_mode, b_grants),
    )
    assert resolve_exit(bin_res) == ExitCode.INPUT_ERROR

    # Protected output path refusal
    f_req, f_mode, f_grants = build_json_format_execution(
        str(protected),
        str(protected.parent / "out.json"),
        JsonFormatOptions(),
        cwd=tmp_path,
    )
    prot_res = run_json_format(
        f_req,
        _ctx("json.format", tmp_path, f_mode, f_grants, protected=(protected.parent,)),
    )
    assert resolve_exit(prot_res) == ExitCode.SAFETY_REFUSAL

    # Directory input refusal
    _, d_mode, d_grants = build_json_stats_execution(str(tmp_path), cwd=tmp_path)
    dir_res = run_json_stats(
        JsonStatsRequest(str(tmp_path)),
        _ctx("json.stats", tmp_path, d_mode, d_grants),
    )
    assert resolve_exit(dir_res) == ExitCode.SAFETY_REFUSAL

    # Direct builders and request types work cleanly
    req_v, m_v, g_v = build_json_validate_execution(str(protected), cwd=tmp_path)
    val_res = run_json_validate(req_v, _ctx("json.validate", tmp_path, m_v, g_v))
    assert resolve_exit(val_res) == ExitCode.SUCCESS

    req_m, _, _ = build_json_minify_execution(
        str(protected), str(tmp_path / "m.json"), JsonMinifyOptions(), cwd=tmp_path
    )
    assert isinstance(req_m, JsonMinifyRequest)


def test_critical_branch_completeness_across_json_utilities(tmp_path: Path) -> None:
    # Request type guards
    for fn in (
        ensure_json_format_request,
        ensure_json_validate_request,
        ensure_json_minify_request,
        ensure_json_diff_request,
        ensure_json_query_request,
        ensure_json_stats_request,
    ):
        with pytest.raises(ValueError):
            fn(object())

    # Pretty-printing non-empty lists (json_codec array indent branch)
    arr_fmt, _, _, _ = format_json_bytes(
        b'[1, {"x": 2}, []]', JsonFormatOptions(indent=2)
    )
    assert "[\n  1,\n" in arr_fmt.decode("utf-8")

    # Empty object & array stats + scalar root boolean/null + invalid/refused handlers
    empty_stats = compute_json_stats(parse_json_bytes(b'{"o": {}, "a": []}'))
    assert empty_stats.empty_object_count == 1
    assert empty_stats.empty_array_count == 1
    assert compute_json_stats(parse_json_bytes(b"null")).null_count == 1
    assert compute_json_stats(parse_json_bytes(b"false")).boolean_count == 1

    bad_json = tmp_path / "broken.json"
    bad_json.write_text('{"x": 1, "x": 2}', encoding="utf-8")
    valid_json = tmp_path / "valid.json"
    valid_json.write_text(
        '{"a": "long_' + ("x" * 80) + '", "b": null, "arr": [1, 2, 3]}',
        encoding="utf-8",
    )
    out_fmt = tmp_path / "o1.json"
    out_min = tmp_path / "o2.json"

    f_req, f_m, f_g = build_json_format_execution(
        str(bad_json), str(out_fmt), JsonFormatOptions(), cwd=tmp_path
    )
    assert (
        resolve_exit(run_json_format(f_req, _ctx("json.format", tmp_path, f_m, f_g)))
        == ExitCode.VALIDATION_FAILURE
    )
    m_req, m_m, m_g = build_json_minify_execution(
        str(bad_json), str(out_min), JsonMinifyOptions(), cwd=tmp_path
    )
    assert (
        resolve_exit(run_json_minify(m_req, _ctx("json.minify", tmp_path, m_m, m_g)))
        == ExitCode.VALIDATION_FAILURE
    )
    q_req, q_m, q_g = build_json_query_execution(str(bad_json), query="x", cwd=tmp_path)
    assert (
        resolve_exit(run_json_query(q_req, _ctx("json.query", tmp_path, q_m, q_g)))
        == ExitCode.VALIDATION_FAILURE
    )
    s_req, s_m, s_g = build_json_stats_execution(str(bad_json), cwd=tmp_path)
    assert (
        resolve_exit(run_json_stats(s_req, _ctx("json.stats", tmp_path, s_m, s_g)))
        == ExitCode.VALIDATION_FAILURE
    )

    # Budget input_bytes refusals through all command handlers
    tiny_lim = Limits(input_bytes=4)
    _, fv_m, fv_g = build_json_validate_execution(str(valid_json), cwd=tmp_path)
    assert (
        resolve_exit(
            run_json_validate(
                JsonValidateRequest(str(valid_json)),
                _ctx("json.validate", tmp_path, fv_m, fv_g, limits=tiny_lim),
            )
        )
        == ExitCode.SAFETY_REFUSAL
    )
    assert (
        resolve_exit(
            run_json_format(
                JsonFormatRequest(
                    str(valid_json), str(out_fmt), JsonFormatOptions(dry_run=True)
                ),
                _ctx("json.format", tmp_path, f_m, f_g, limits=tiny_lim),
            )
        )
        == ExitCode.SAFETY_REFUSAL
    )
    assert (
        resolve_exit(
            run_json_minify(
                JsonMinifyRequest(
                    str(valid_json), str(out_min), JsonMinifyOptions(dry_run=True)
                ),
                _ctx("json.minify", tmp_path, m_m, m_g, limits=tiny_lim),
            )
        )
        == ExitCode.SAFETY_REFUSAL
    )
    assert (
        resolve_exit(
            run_json_query(
                JsonQueryRequest(str(valid_json), "b"),
                _ctx("json.query", tmp_path, q_m, q_g, limits=tiny_lim),
            )
        )
        == ExitCode.SAFETY_REFUSAL
    )
    assert (
        resolve_exit(
            run_json_stats(
                s_req,
                _ctx("json.stats", tmp_path, s_m, s_g, limits=tiny_lim),
            )
        )
        == ExitCode.SAFETY_REFUSAL
    )

    # Diff added/removed keys, array length diffs, truncation, invalid JSON inputs
    left = {"drop": "old_" + ("y" * 70), "mod": "a", "arr1": [1, 2, 3], "arr2": [1]}
    right = {"add": "new_" + ("z" * 70), "mod": "b", "arr1": [1], "arr2": [1, 2, 3]}
    d_rep = compare_json_values(left, right)
    assert d_rep.added_count >= 3
    assert d_rep.removed_count >= 3
    assert d_rep.changed_count == 1
    u_trunc = compare_json_values(
        [None, "x", 1, 2], ["y", 3, 4], unordered_arrays=True, max_entries=1
    )
    assert u_trunc.truncated is True and len(u_trunc.entries) == 1

    d_req1, d_m, d_g = build_json_diff_execution(
        str(bad_json), str(valid_json), cwd=tmp_path
    )
    assert (
        resolve_exit(run_json_diff(d_req1, _ctx("json.diff", tmp_path, d_m, d_g)))
        == ExitCode.VALIDATION_FAILURE
    )
    d_req2, _, _ = build_json_diff_execution(
        str(valid_json), str(bad_json), cwd=tmp_path
    )
    assert (
        resolve_exit(run_json_diff(d_req2, _ctx("json.diff", tmp_path, d_m, d_g)))
        == ExitCode.VALIDATION_FAILURE
    )
    assert (
        resolve_exit(
            run_json_diff(
                d_req1, _ctx("json.diff", tmp_path, d_m, d_g, limits=tiny_lim)
            )
        )
        == ExitCode.SAFETY_REFUSAL
    )

    # Query bracket surrogate pairs, bad escapes/control chars, canonical paths
    s_doc = {"\U0001f680": "launch", "app.ver": "1"}
    found_s, val_s, _ = evaluate_query(s_doc, parse_query_path('["\\uD83D\\uDE80"]'))
    assert found_s and val_s == "launch"
    found_b, val_b, _ = evaluate_query(s_doc, parse_query_path('["app.ver"]'))
    assert found_b and val_b == "1"
    for bad_br in (
        '["\x01"]',
        '["\\uD800"]',
        '["\\uDC00"]',
        '["\\uD800\\u0041"]',
        '["\\u123G"]',
        '["abc\\',
        '["no_close"',
        '["x"1]',
    ):
        with pytest.raises(TextCommandFailure) as br_exc:
            parse_query_path(bad_br)
        assert br_exc.value.code == ExitCode.USAGE_ERROR

    b_file = tmp_path / "bkey.json"
    b_file.write_text('{"app.ver": "2.0"}', encoding="utf-8")
    bq_req, bq_m, bq_g = build_json_query_execution(
        str(b_file), query='["app.ver"]', cwd=tmp_path
    )
    assert (
        resolve_exit(run_json_query(bq_req, _ctx("json.query", tmp_path, bq_m, bq_g)))
        == ExitCode.SUCCESS
    )
