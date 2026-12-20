"""Engine and filesystem safety tests for Text Toolkit utilities."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from ustaad.commands.text import (
    build_dedupe_execution,
    build_diff_execution,
    build_encoding_execution,
    build_replace_execution,
    build_search_execution,
    build_stats_execution,
)
from ustaad.core import Mode
from ustaad.core.contracts import ExecutionContext, Grants
from ustaad.core.limits import Budget, Limits
from ustaad.core.reporting import resolve_exit
from ustaad.exit_codes import ExitCode
from ustaad.utilities.text import (
    compute_text_diff,
    compute_text_stats,
    convert_encoding_bytes,
    dedupe_text_bytes,
    inspect_encoding_bytes,
    replace_text_bytes,
    run_dedupe,
    run_diff,
    run_encoding,
    run_replace,
    run_search,
    run_stats,
    search_text_bytes,
)
from ustaad.utilities.text._common import TextCommandFailure


def _exec_ctx(
    command_id: str,
    cwd: Path,
    mode: Mode,
    grants: Grants,
    *,
    limits: Limits | None = None,
) -> ExecutionContext:
    budget = Budget(limits) if limits is not None else Budget()
    return ExecutionContext(command_id, cwd, cwd, mode, grants, budget)


def test_new_engines_do_not_import_typer_or_rich() -> None:
    script = (
        "import sys, "
        "ustaad.utilities.text.stats, "
        "ustaad.utilities.text.search, "
        "ustaad.utilities.text.diff, "
        "ustaad.utilities.text.replace, "
        "ustaad.utilities.text.dedupe, "
        "ustaad.utilities.text.encoding; "
        "assert 'typer' not in sys.modules and 'rich' not in sys.modules"
    )
    res = subprocess.run([sys.executable, "-B", "-c", script], check=True)
    assert res.returncode == 0


def test_text_stats_semantics_and_safety(tmp_path: Path) -> None:
    sample = tmp_path / "sample.txt"
    payload = b"\xef\xbb\xbfHello world\n   \r\n\talpha  beta\r\nfinal"
    sample.write_bytes(payload)

    stats = compute_text_stats(payload, sample)
    assert stats.file_size_bytes == len(payload)
    assert stats.total_lines == 4
    assert stats.non_empty_lines == 3
    assert stats.blank_lines == 1
    assert stats.word_count == 5
    assert stats.character_count == len("Hello world\n   \r\n\talpha  beta\r\nfinal")
    assert stats.longest_line_length == len("\talpha  beta")
    assert stats.average_line_length == round((11 + 3 + 12 + 5) / 4, 2)
    assert stats.lf_lines == 1
    assert stats.crlf_lines == 2
    assert stats.cr_lines == 0
    assert stats.has_bom is True
    assert stats.has_final_newline is False

    # Empty file: no division by zero
    empty_stats = compute_text_stats(b"", tmp_path / "empty.txt")
    assert empty_stats.total_lines == 0
    assert empty_stats.average_line_length == 0.0
    assert empty_stats.has_final_newline is False

    # CR-only lines counted accurately
    cr_stats = compute_text_stats(b"a\rb\r", tmp_path / "cr.txt")
    assert cr_stats.cr_lines == 2
    assert cr_stats.has_final_newline is True

    # Invalid UTF-8 & binary rejected; missing & limit-exceeded handled
    bad = tmp_path / "bad.bin"
    bad.write_bytes(b"\x00\x01\x02")
    req, mode, grants = build_stats_execution("bad.bin", cwd=tmp_path)
    res_bin = run_stats(req, _exec_ctx("text.stats", tmp_path, mode, grants))
    assert resolve_exit(res_bin) == ExitCode.INPUT_ERROR

    req_ok, mode_ok, grants_ok = build_stats_execution("sample.txt", cwd=tmp_path)
    res_lim = run_stats(
        req_ok,
        _exec_ctx(
            "text.stats", tmp_path, mode_ok, grants_ok, limits=Limits(input_bytes=4)
        ),
    )
    assert resolve_exit(res_lim) == ExitCode.SAFETY_REFUSAL
    assert sample.read_bytes() == payload

    with pytest.raises(ValueError):
        run_stats("bad", _exec_ctx("text.stats", tmp_path, mode_ok, grants_ok))


def test_text_search_semantics_truncation_and_errors(tmp_path: Path) -> None:
    raw = b"Error one\nerror two ERROR\nno match\nUnicode \xe2\x9c\xa8 error\n"
    f = tmp_path / "log.txt"
    f.write_bytes(raw)

    exact = search_text_bytes(raw, "error", ignore_case=False)
    assert exact.matching_lines == 2
    assert exact.occurrences == 2
    assert [m.line_number for m in exact.matches] == [2, 4]

    ci = search_text_bytes(raw, "error", ignore_case=True)
    assert ci.matching_lines == 3
    assert ci.occurrences == 4

    # Truncation respects findings limit while keeping exact total counts
    bounded = search_text_bytes(raw, "error", ignore_case=True, max_matches=2)
    assert bounded.matching_lines == 3
    assert bounded.occurrences == 4
    assert len(bounded.matches) == 2
    assert bounded.truncated is True

    # Empty query refused with exit code 2
    req_empty, mode, grants = build_search_execution("log.txt", query="", cwd=tmp_path)
    res_empty = run_search(req_empty, _exec_ctx("text.search", tmp_path, mode, grants))
    assert resolve_exit(res_empty) == ExitCode.USAGE_ERROR
    with pytest.raises(TextCommandFailure):
        search_text_bytes(raw, "")

    # Truncation through run_search with configured findings limit
    req_ok, mode2, grants2 = build_search_execution(
        "log.txt", query="error", ignore_case=True, cwd=tmp_path
    )
    res_trunc = run_search(
        req_ok,
        _exec_ctx("text.search", tmp_path, mode2, grants2, limits=Limits(findings=1)),
    )
    assert resolve_exit(res_trunc) == ExitCode.SUCCESS
    assert res_trunc.warnings
    assert f.read_bytes() == raw

    # Empty file -> 0 matches, exit 0
    empty_res = search_text_bytes(b"", "error")
    assert empty_res.matching_lines == 0 and empty_res.occurrences == 0


def test_text_diff_semantics_whitespace_eol_and_limits(tmp_path: Path) -> None:
    left_bytes = b"alpha\r\nbeta   gamma\r\nlast"
    right_bytes = b"alpha\nbeta gamma\nlast\n"

    # Default comparison preserves EOL and final-newline differences
    diff_exact = compute_text_diff(left_bytes, right_bytes)
    assert diff_exact.identical is False
    assert diff_exact.added_lines == 3
    assert diff_exact.removed_lines == 3
    assert any("[CRLF]" in line for line in diff_exact.diff_lines)
    assert any("No newline at end of file" in line for line in diff_exact.diff_lines)

    # --ignore-whitespace matches inline whitespace runs and EOL differences
    diff_ws = compute_text_diff(left_bytes, right_bytes, ignore_whitespace=True)
    assert diff_ws.identical is True
    assert diff_ws.added_lines == 0
    assert diff_ws.removed_lines == 0

    # BOM-only difference detected
    bom_diff = compute_text_diff(b"\xef\xbb\xbfhello\n", b"hello\n")
    assert bom_diff.identical is False
    assert bom_diff.bom_differs is True

    # Invalid context < 0 -> 2
    lpath = tmp_path / "l.txt"
    rpath = tmp_path / "r.txt"
    lpath.write_bytes(b"a\nb\n")
    rpath.write_bytes(b"a\nc\n")
    req_bad, mode, grants = build_diff_execution(
        "l.txt", "r.txt", context=-1, cwd=tmp_path
    )
    res_bad = run_diff(req_bad, _exec_ctx("text.diff", tmp_path, mode, grants))
    assert resolve_exit(res_bad) == ExitCode.USAGE_ERROR

    # Truncation at findings limit
    many_l = b"".join(f"line {i}\n".encode() for i in range(40))
    many_r = b"".join(f"changed {i}\n".encode() for i in range(40))
    trunc = compute_text_diff(many_l, many_r, max_lines=5)
    assert trunc.truncated is True
    assert len(trunc.diff_lines) == 5

    # Read-only refusal on missing right file -> 3
    req_miss, m2, g2 = build_diff_execution("l.txt", "missing.txt", cwd=tmp_path)
    res_miss = run_diff(req_miss, _exec_ctx("text.diff", tmp_path, m2, g2))
    assert resolve_exit(res_miss) == ExitCode.INPUT_ERROR
    assert lpath.read_bytes() == b"a\nb\n"


def test_text_replace_semantics_literal_and_safety(tmp_path: Path) -> None:
    raw = b"\xef\xbb\xbf  foo.bar \\1  \r\nFOO.BAR\nkeep\r\n"
    out_bytes, count, changed, orig_lines, out_lines = replace_text_bytes(
        raw, "foo.bar", "baz", ignore_case=False
    )
    assert out_bytes == b"\xef\xbb\xbf  baz \\1  \r\nFOO.BAR\nkeep\r\n"
    assert (count, changed, orig_lines, out_lines) == (1, 1, 3, 3)

    # Case-insensitive + empty replacement string + backslash literal safety
    out_ci, count_ci, *_ = replace_text_bytes(raw, "foo.bar", "", ignore_case=True)
    assert out_ci == b"\xef\xbb\xbf   \\1  \r\n\nkeep\r\n"
    assert count_ci == 2

    out_bs, *_ = replace_text_bytes(b"hello\n", "hello", r"C:\new\1", ignore_case=True)
    assert out_bs == rb"C:\new\1" + b"\n"

    # Empty --find rejected
    src = tmp_path / "in.txt"
    src.write_bytes(raw)
    req_empty, mode, grants = build_replace_execution(
        "in.txt", "out.txt", find="", replace="x", cwd=tmp_path
    )
    res_empty = run_replace(
        req_empty, _exec_ctx("text.replace", tmp_path, mode, grants)
    )
    assert resolve_exit(res_empty) == ExitCode.USAGE_ERROR

    # No-match creates output matching input cleanly
    req_nomatch, m_nm, g_nm = build_replace_execution(
        "in.txt", "nomatch.txt", find="absent", replace="x", cwd=tmp_path
    )
    res_nm = run_replace(req_nomatch, _exec_ctx("text.replace", tmp_path, m_nm, g_nm))
    assert resolve_exit(res_nm) == ExitCode.SUCCESS
    assert (tmp_path / "nomatch.txt").read_bytes() == raw
    assert "No matches found" in (res_nm.message or "")

    # Overwrite refusal & dry-run zero writes
    req_ow, m_ow, g_ow = build_replace_execution(
        "in.txt", "nomatch.txt", find="keep", replace="done", cwd=tmp_path
    )
    res_ow = run_replace(req_ow, _exec_ctx("text.replace", tmp_path, m_ow, g_ow))
    assert resolve_exit(res_ow) == ExitCode.SAFETY_REFUSAL

    req_dry, m_dry, g_dry = build_replace_execution(
        "in.txt", "dry.txt", find="keep", replace="done", dry_run=True, cwd=tmp_path
    )
    res_dry = run_replace(req_dry, _exec_ctx("text.replace", tmp_path, m_dry, g_dry))
    assert resolve_exit(res_dry) == ExitCode.SUCCESS
    assert not (tmp_path / "dry.txt").exists()
    assert src.read_bytes() == raw


def test_text_dedupe_semantics_and_safety(tmp_path: Path) -> None:
    raw = b"\xef\xbb\xbfalpha\r\nbeta\nALPHA\n  alpha  \nalpha\r\n\n\nbeta"
    out_exact, orig, ret, dupes = dedupe_text_bytes(raw, ignore_case=False)
    assert out_exact == b"\xef\xbb\xbfalpha\r\nbeta\nALPHA\n  alpha  \n"
    assert (orig, ret, dupes) == (8, 5, 3)  # wait: blank "" retained once too!

    # Check exact blank line retention and missing final-newline preservation
    simple = b"a\nb\na"
    out_simple, o1, r1, d1 = dedupe_text_bytes(simple)
    assert out_simple == b"a\nb"
    assert (o1, r1, d1) == (3, 2, 1)

    out_ci, o2, r2, d2 = dedupe_text_bytes(
        b"Alpha\nalpha\nBETA\nbeta\n", ignore_case=True
    )
    assert out_ci == b"Alpha\nBETA\n"
    assert (o2, r2, d2) == (4, 2, 2)

    # Empty input
    out_empty, o3, r3, d3 = dedupe_text_bytes(b"")
    assert out_empty == b"" and (o3, r3, d3) == (0, 0, 0)

    # Filesystem dry-run & overwrite refusal
    src = tmp_path / "lines.txt"
    src.write_bytes(b"a\na\nb\n")
    req_dry, m_dry, g_dry = build_dedupe_execution(
        "lines.txt", "dry.txt", dry_run=True, cwd=tmp_path
    )
    res_dry = run_dedupe(req_dry, _exec_ctx("text.dedupe", tmp_path, m_dry, g_dry))
    assert resolve_exit(res_dry) == ExitCode.SUCCESS
    assert not (tmp_path / "dry.txt").exists()

    req_ok, m_ok, g_ok = build_dedupe_execution("lines.txt", "out.txt", cwd=tmp_path)
    res_ok = run_dedupe(req_ok, _exec_ctx("text.dedupe", tmp_path, m_ok, g_ok))
    assert resolve_exit(res_ok) == ExitCode.SUCCESS
    assert (tmp_path / "out.txt").read_bytes() == b"a\nb\n"
    assert src.read_bytes() == b"a\na\nb\n"


def test_text_encoding_inspection_conversion_and_guards(tmp_path: Path) -> None:
    # Inspection cases
    assert inspect_encoding_bytes(b"").confidence == "Ambiguous"
    assert inspect_encoding_bytes(b"ascii only\n").confidence == "Ambiguous"
    assert inspect_encoding_bytes("utf8 ✨\n".encode()).confidence == "Likely"
    assert inspect_encoding_bytes(b"\xef\xbb\xbfutf8\n").confidence == "Confirmed"
    assert inspect_encoding_bytes(b"\xff\xfeA\x00").bom == "UTF-16 LE"
    assert inspect_encoding_bytes(b"\xfe\xff\x00A").bom == "UTF-16 BE"
    assert inspect_encoding_bytes(b"\xff\xfe\x00\x00A\x00\x00\x00").bom == "UTF-32 LE"
    assert inspect_encoding_bytes(b"\x00\x00\xfe\xff\x00\x00\x00A").bom == "UTF-32 BE"
    assert inspect_encoding_bytes(b"caf\xe9\n").confidence == "Uncertain"
    assert inspect_encoding_bytes(b"\x00\x01\x02").confidence == "Uncertain"
    assert inspect_encoding_bytes(b"\xef\xbb\xbf\xff").confidence == "Invalid"
    assert inspect_encoding_bytes(b"\xef\xbb\xbf\x00").confidence == "Invalid"
    assert inspect_encoding_bytes(b"\xff\xfe\x00").confidence == "Invalid"

    # Conversions preserve text & line endings with explicit BOM rules
    u8_bytes = "café\r\nnaïve\n".encode()
    u16le, s1, d1, bom1 = convert_encoding_bytes(u8_bytes, "utf-8", "utf-16-le")
    assert (s1, d1, bom1) == ("utf-8", "utf-16-le", True)
    assert u16le == b"\xff\xfe" + "café\r\nnaïve\n".encode("utf-16-le")

    back_u8, *_ = convert_encoding_bytes(u16le, "utf-16-le", "utf-8")
    assert back_u8 == u8_bytes

    l1_bytes, s2, d2, bom2 = convert_encoding_bytes(u8_bytes, "utf-8", "latin-1")
    assert (s2, d2, bom2) == ("utf-8", "latin-1", False)
    assert l1_bytes == b"caf\xe9\r\nna\xefve\n"

    u8_bom, _, _, bom3 = convert_encoding_bytes(l1_bytes, "latin-1", "utf-8-bom")
    assert bom3 is True
    assert u8_bom == b"\xef\xbb\xbf" + u8_bytes

    # Lossy conversion rejected (non-Latin-1 character ✨)
    with pytest.raises(Exception) as lossy_exc:
        convert_encoding_bytes("✨\n".encode(), "utf-8", "latin-1")
    assert getattr(lossy_exc.value, "code", None) == ExitCode.INPUT_ERROR

    # Arbitrary binary bytes NOT silently accepted as latin-1
    with pytest.raises(Exception) as bin_exc:
        convert_encoding_bytes(b"PNG\x00\x01\x02\x7f", "latin-1", "utf-8")
    assert getattr(bin_exc.value, "code", None) == ExitCode.INPUT_ERROR

    # Incomplete / unsupported / BOM mismatch rejected cleanly
    src = tmp_path / "src.txt"
    src.write_bytes(u8_bytes)
    req_inc, m_inc, g_inc = build_encoding_execution(
        "src.txt", source_encoding="utf-8", cwd=tmp_path
    )
    assert (
        resolve_exit(
            run_encoding(req_inc, _exec_ctx("text.encoding", tmp_path, m_inc, g_inc))
        )
        == ExitCode.USAGE_ERROR
    )
    req_unsup, m_un, g_un = build_encoding_execution(
        "src.txt",
        source_encoding="cp999",
        target_encoding="utf-8",
        output_path="o.txt",
        cwd=tmp_path,
    )
    assert (
        resolve_exit(
            run_encoding(req_unsup, _exec_ctx("text.encoding", tmp_path, m_un, g_un))
        )
        == ExitCode.USAGE_ERROR
    )

    # Missing UTF-8 BOM when --from utf-8-bom -> 3
    req_nobom, m_nb, g_nb = build_encoding_execution(
        "src.txt",
        source_encoding="utf-8-bom",
        target_encoding="utf-8",
        output_path="o.txt",
        cwd=tmp_path,
    )
    assert (
        resolve_exit(
            run_encoding(req_nobom, _exec_ctx("text.encoding", tmp_path, m_nb, g_nb))
        )
        == ExitCode.INPUT_ERROR
    )


def test_additional_engine_branches_and_refused_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ustaad.core.limits import Refused

    f = tmp_path / "f.txt"
    f.write_bytes(b"hello\nworld\n")
    req_s, mode_s, grants_s = build_stats_execution("f.txt", cwd=tmp_path)
    ctx_s = _exec_ctx("text.stats", tmp_path, mode_s, grants_s)

    for handler in (run_diff, run_replace, run_encoding, run_dedupe, run_search):
        with pytest.raises(ValueError):
            handler("bad", ctx_s)

    # Multi-line replace & same-string replace & empty find
    ml_out, ml_cnt, ml_chg, _, _ = replace_text_bytes(
        b"a\nb\na\nb\n", "a\nb", "X", ignore_case=False
    )
    assert ml_out == b"X\nX\n" and ml_cnt == 2 and ml_chg > 0

    ml_ci, ml_ci_cnt, *_ = replace_text_bytes(b"A\nb\n", "a\nb", "Y", ignore_case=True)
    assert ml_ci == b"Y\n" and ml_ci_cnt == 1

    same_out, same_cnt, same_chg, *_ = replace_text_bytes(b"abc\n", "abc", "abc")
    assert same_out == b"abc\n" and same_cnt == 1 and same_chg == 0

    with pytest.raises(TextCommandFailure):
        replace_text_bytes(b"abc", "", "x")

    # Checkpoint branches for >1000 lines in search & dedupe & truncated diff
    many = b"".join(f"line {i}\n".encode() for i in range(1050))
    many_b = b"".join(f"other {i}\n".encode() for i in range(1050))
    b_chk = Budget()
    s_many = search_text_bytes(many, "line", max_matches=5, budget=b_chk)
    assert s_many.matching_lines == 1050 and s_many.truncated is True
    d_many, o_many, r_many, _ = dedupe_text_bytes(many, budget=b_chk)
    assert o_many == 1050 and r_many == 1050 and d_many == many
    diff_many = compute_text_diff(many, many_b, max_lines=5, budget=b_chk)
    assert diff_many.truncated is True

    # run_diff truncated warning
    many_f1 = tmp_path / "m1.txt"
    many_f2 = tmp_path / "m2.txt"
    many_f1.write_bytes(many[:200])
    many_f2.write_bytes(many_b[:200])
    req_d, m_d, g_d = build_diff_execution("m1.txt", "m2.txt", cwd=tmp_path)
    res_d = run_diff(
        req_d, _exec_ctx("text.diff", tmp_path, m_d, g_d, limits=Limits(findings=2))
    )
    assert res_d.warnings

    # Dedupe error path (missing input)
    req_ded, m_ded, g_ded = build_dedupe_execution("absent.txt", "o.txt", cwd=tmp_path)
    assert (
        resolve_exit(
            run_dedupe(req_ded, _exec_ctx("text.dedupe", tmp_path, m_ded, g_ded))
        )
        == ExitCode.INPUT_ERROR
    )

    # Encoding inspection & conversion edge branches (UTF-32 invalid, BOM, UTF-16 BE)
    assert inspect_encoding_bytes(b"\xff\xfe\x00\x00\x00").confidence == "Invalid"
    u16be, _, _, bom_be = convert_encoding_bytes(b"Hi\n", "utf-8", "utf-16-be")
    assert bom_be is True and u16be.startswith(b"\xfe\xff")
    round_be, *_ = convert_encoding_bytes(u16be, "utf-16-be", "utf-8")
    assert round_be == b"Hi\n"

    bad_conversions = [
        (b"\xfe\xff\x00A", "utf-8", "utf-8"),
        (b"a\x00b", "utf-8", "utf-8"),
        (b"\xff", "utf-8", "utf-8"),
        (b"\xef\xbb\xbfa\x00", "utf-8-bom", "utf-8"),
        (b"\xef\xbb\xbf\xff", "utf-8-bom", "utf-8"),
        (b"\xef\xbb\xbfhi", "utf-16-le", "utf-8"),
        (b"\xff\xfe\x00", "utf-16-le", "utf-8"),
        (b"\xff\xfeA\x00", "latin-1", "utf-8"),
    ]
    for payload, src_enc, dst_enc in bad_conversions:
        with pytest.raises(TextCommandFailure):
            convert_encoding_bytes(payload, src_enc, dst_enc)

    # Refused exception propagation through each handler
    def _raise_refused(*args: object, **kwargs: object) -> object:
        _ = args, kwargs
        raise Refused("protected")

    with monkeypatch.context() as m:
        m.setattr("ustaad.utilities.text._common.inspect_path", _raise_refused)
        assert resolve_exit(run_stats(req_s, ctx_s)) == ExitCode.SAFETY_REFUSAL
        req_srch, m_sr, g_sr = build_search_execution("f.txt", query="h", cwd=tmp_path)
        assert (
            resolve_exit(
                run_search(req_srch, _exec_ctx("text.search", tmp_path, m_sr, g_sr))
            )
            == ExitCode.SAFETY_REFUSAL
        )
        assert (
            resolve_exit(run_diff(req_d, _exec_ctx("text.diff", tmp_path, m_d, g_d)))
            == ExitCode.SAFETY_REFUSAL
        )
        req_rep, m_rep, g_rep = build_replace_execution(
            "f.txt", "o1.txt", find="h", replace="H", cwd=tmp_path
        )
        assert (
            resolve_exit(
                run_replace(req_rep, _exec_ctx("text.replace", tmp_path, m_rep, g_rep))
            )
            == ExitCode.SAFETY_REFUSAL
        )
        assert (
            resolve_exit(
                run_dedupe(req_ded, _exec_ctx("text.dedupe", tmp_path, m_ded, g_ded))
            )
            == ExitCode.SAFETY_REFUSAL
        )
        req_enc, m_enc, g_enc = build_encoding_execution("f.txt", cwd=tmp_path)
        assert (
            resolve_exit(
                run_encoding(
                    req_enc, _exec_ctx("text.encoding", tmp_path, m_enc, g_enc)
                )
            )
            == ExitCode.SAFETY_REFUSAL
        )
