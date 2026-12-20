"""Comprehensive engine and safety tests for all Markdown Toolkit utilities."""

from __future__ import annotations

import os
import socket
import sys
from pathlib import Path
from typing import cast

import pytest

from ustaad.commands.markdown import (
    build_md_check_execution,
    build_md_clean_execution,
    build_md_links_execution,
    build_md_stats_execution,
    build_md_toc_execution,
)
from ustaad.core import Mode
from ustaad.core.contracts import ExecutionContext, Grants
from ustaad.core.limits import Budget, Limits
from ustaad.core.reporting import resolve_exit
from ustaad.exit_codes import ExitCode
from ustaad.utilities.markdown import (
    MarkdownCleanOptions,
    analyze_markdown_links,
    build_toc_markdown,
    clean_markdown_bytes,
    compute_markdown_stats,
    ensure_markdown_check_request,
    ensure_markdown_clean_request,
    ensure_markdown_links_request,
    ensure_markdown_stats_request,
    ensure_markdown_toc_request,
    inspect_markdown_issues,
    parse_markdown,
    run_markdown_check,
    run_markdown_clean,
    run_markdown_links,
    run_markdown_stats,
    run_markdown_toc,
    slugify_heading,
)
from ustaad.utilities.markdown._common import TextCommandFailure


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


def test_front_matter_recognition_and_limits(tmp_path: Path) -> None:
    # Closed YAML front matter with block scalar, comments, quotes, lists
    valid_fm = (
        b"---\n"
        b"# metadata comment\n"
        b'title: "Quoted: # value"\n'
        b"tags: [cli, docs]\n"
        b"summary: |\n"
        b"  freeform indented text: still okay\n"
        b"notes: 'it''s fine'\n"
        b"---\n\n"
        b"# Body Heading\n"
    )
    parsed = parse_markdown(valid_fm)
    assert parsed.front_matter.present is True
    assert parsed.front_matter.closed is True
    assert parsed.front_matter.malformed_reason is None
    assert parsed.front_matter.end_line == 7
    assert [h.text for h in parsed.headings] == ["Body Heading"]
    assert parsed.headings[0].line == 10

    # Empty front matter with ... terminator
    empty_fm = parse_markdown(b"---\n...\n# Next\n")
    assert empty_fm.front_matter.present is True
    assert empty_fm.front_matter.closed is True
    assert empty_fm.front_matter.end_line == 1
    assert empty_fm.headings[0].line == 3

    # Front-matter-only document (no body lines after delimiter)
    only_fm = parse_markdown(b"---\ntitle: Only\n---\n")
    assert only_fm.front_matter.present is True
    assert only_fm.tokens == ()

    # Horizontal rules must NOT be misclassified as front matter
    hr_doc = parse_markdown(b"---\n\n# Section One\n\n---\n")
    assert hr_doc.front_matter.present is False
    assert [h.text for h in hr_doc.headings] == ["Section One"]

    hr_para = parse_markdown(b"---\nJust plain prose after thematic break.\n")
    assert hr_para.front_matter.present is False

    # Tab indentation, unclosed bracket, invalid key, and unclosed front matter
    tab_fm = parse_markdown(b"---\nmeta:\n\tbad: 1\n---\n")
    assert tab_fm.front_matter.malformed_reason is not None
    unclosed_q = parse_markdown(b'---\ntitle: "unclosed\n---\n')
    assert unclosed_q.front_matter.malformed_reason is not None
    unclosed_b = parse_markdown(b"---\ntags: [a, b\n---\n")
    assert unclosed_b.front_matter.malformed_reason is not None
    bad_top = parse_markdown(b"---\nbad top line without colon\n---\n")
    assert bad_top.front_matter.malformed_reason is not None
    bad_seq = parse_markdown(b"---\n- [unclosed\n---\n")
    assert bad_seq.front_matter.malformed_reason is not None
    unclosed_fm = parse_markdown(b"---\ntitle: Never Closed\ntags:\n  - a\n")
    assert unclosed_fm.front_matter.present is True
    assert unclosed_fm.front_matter.closed is False
    assert unclosed_fm.front_matter.malformed_reason is not None

    # Nesting depth & token ceiling enforcement
    deep_md = ("> " * 70 + "leaf\n").encode("utf-8")
    with pytest.raises(TextCommandFailure) as deep_exc:
        parse_markdown(deep_md)
    assert deep_exc.value.code == ExitCode.SAFETY_REFUSAL

    with pytest.raises(TextCommandFailure) as tok_exc:
        parse_markdown(b"a\n\nb\n\nc\n", max_tokens=2)
    assert tok_exc.value.code == ExitCode.SAFETY_REFUSAL

    # Empty, BOM, binary NUL, invalid UTF-8
    assert parse_markdown(b"").lines == ()
    assert parse_markdown(b"\xef\xbb\xbf# Bom\n").has_bom is True
    with pytest.raises(TextCommandFailure) as bin_exc:
        parse_markdown(b"# Title\n\x00binary")
    assert bin_exc.value.code == ExitCode.INPUT_ERROR
    with pytest.raises(TextCommandFailure) as utf_exc:
        parse_markdown(b"\xff\xfe# Invalid")
    assert utf_exc.value.code == ExitCode.INPUT_ERROR

    _ = tmp_path


def test_markdown_clean_semantics_and_safety(tmp_path: Path) -> None:
    sample = (
        b"\xef\xbb\xbf"
        b"---\r\n"
        b"title: Keep   \r\n"
        b"\r\n"
        b"\r\n"
        b"---\r\n"
        b"# Heading   \r\n"
        b"\r\n\r\n\r\n"
        b"First line  \r\n"
        b"Second line\\\r\n"
        b"Third line   \r\n"
        b"- item 1   \r\n"
        b"  - nested item   \r\n"
        b"> quoted   \r\n"
        b"\r\n"
        b"```py\r\n"
        b"trailing_in_code = 1   \r\n"
        b"\r\n\r\n"
        b"```\r\n"
        b"\r\n"
        b"    indented_code()   \r\n"
        b"\r\n"
        b"<div>raw   \r\n\r\nhtml   </div>\r\n"
        b"\r\n"
        b"| A   | B |\r\n"
        b"| --- | --- |\r\n"
        b"| 1   | 2 |\r\n"
        b"\r\n"
        b"No trailing newline  "
    )
    out_bytes, stats = clean_markdown_bytes(
        sample,
        MarkdownCleanOptions(
            trim_trailing_whitespace=True,
            collapse_blank_lines=True,
            line_ending="lf",
        ),
    )
    assert out_bytes.startswith(b"\xef\xbb\xbf")
    text = out_bytes[3:].decode("utf-8")
    # Front matter, code, html, and tables stay intact (including spaces/blanks)
    assert "title: Keep   \n" in text
    assert "\n\n\n---\n" in text  # protected front matter internal blanks preserved
    assert "trailing_in_code = 1   \n\n\n```" in text
    assert "    indented_code()   \n" in text
    assert "<div>raw   \n\nhtml   </div>\n" in text
    assert "| A   | B |\n" in text
    # Hard line breaks (2+ spaces and trailing \) preserved inside prose
    assert "First line  \nSecond line\\\nThird line\n" in text
    # Unnecessary trailing ws trimmed & triple blanks collapsed outside protected ranges
    assert "# Heading\n\nFirst line" in text
    assert "- item 1\n  - nested item\n> quoted\n" in text
    assert text.endswith("No trailing newline")
    assert stats.has_bom is True
    assert stats.trailing_ws_trimmed >= 5
    assert stats.blank_lines_collapsed >= 2
    assert stats.hard_breaks_preserved >= 1
    assert stats.protected_lines_skipped >= 3
    assert stats.line_endings_changed > 0

    # Mixed line ending preservation when line_ending='preserve'
    mixed = b"Line 1   \r\rLine 2   \n"
    preserved_bytes, p_stats = clean_markdown_bytes(
        mixed,
        MarkdownCleanOptions(trim_trailing_whitespace=True, line_ending="preserve"),
    )
    assert preserved_bytes == b"Line 1\r\rLine 2\n"
    assert p_stats.line_endings_changed == 0

    # CRLF normalization
    crlf_bytes, _ = clean_markdown_bytes(
        b"A\nB\n", MarkdownCleanOptions(line_ending="crlf")
    )
    assert crlf_bytes == b"A\r\nB\r\n"

    # Execution contracts: usage error, overwrite refusal, same file, dry run, limits
    src = tmp_path / "doc ✨.md"
    src.write_bytes(b"Alpha   \n\n\nBeta\n")
    existing = tmp_path / "exists.md"
    existing.write_bytes(b"keep")
    dst = tmp_path / "cleaned.md"

    req_noop, m_noop, g_noop = build_md_clean_execution(
        str(src), str(dst), MarkdownCleanOptions(), cwd=tmp_path
    )
    assert (
        resolve_exit(
            run_markdown_clean(req_noop, _ctx("md.clean", tmp_path, m_noop, g_noop))
        )
        == ExitCode.USAGE_ERROR
    )

    req_bad_eol, m_be, g_be = build_md_clean_execution(
        str(src),
        str(dst),
        MarkdownCleanOptions(line_ending="invalid"),  # type: ignore[arg-type]
        cwd=tmp_path,
    )
    assert (
        resolve_exit(
            run_markdown_clean(req_bad_eol, _ctx("md.clean", tmp_path, m_be, g_be))
        )
        == ExitCode.USAGE_ERROR
    )

    req_over, m_ov, g_ov = build_md_clean_execution(
        str(src),
        str(existing),
        MarkdownCleanOptions(trim_trailing_whitespace=True),
        cwd=tmp_path,
    )
    assert (
        resolve_exit(
            run_markdown_clean(req_over, _ctx("md.clean", tmp_path, m_ov, g_ov))
        )
        == ExitCode.SAFETY_REFUSAL
    )
    assert existing.read_bytes() == b"keep"

    req_same, m_sm, g_sm = build_md_clean_execution(
        str(src),
        str(src),
        MarkdownCleanOptions(trim_trailing_whitespace=True),
        cwd=tmp_path,
    )
    assert (
        resolve_exit(
            run_markdown_clean(req_same, _ctx("md.clean", tmp_path, m_sm, g_sm))
        )
        == ExitCode.SAFETY_REFUSAL
    )

    req_dry, m_dry, g_dry = build_md_clean_execution(
        str(src),
        str(dst),
        MarkdownCleanOptions(trim_trailing_whitespace=True, dry_run=True),
        cwd=tmp_path,
    )
    dry_res = run_markdown_clean(req_dry, _ctx("md.clean", tmp_path, m_dry, g_dry))
    assert resolve_exit(dry_res) == ExitCode.SUCCESS
    assert dry_res.preview is True
    assert not dst.exists()

    req_ok, m_ok, g_ok = build_md_clean_execution(
        str(src),
        str(dst),
        MarkdownCleanOptions(trim_trailing_whitespace=True, collapse_blank_lines=True),
        cwd=tmp_path,
    )
    assert (
        resolve_exit(run_markdown_clean(req_ok, _ctx("md.clean", tmp_path, m_ok, g_ok)))
        == ExitCode.SUCCESS
    )
    assert dst.read_bytes() == b"Alpha\n\nBeta\n"
    assert src.read_bytes() == b"Alpha   \n\n\nBeta\n"

    # Byte limit enforced cleanly
    lim_res = run_markdown_clean(
        req_ok,
        _ctx("md.clean", tmp_path, m_ok, g_ok, limits=Limits(input_bytes=4)),
    )
    assert resolve_exit(lim_res) == ExitCode.SAFETY_REFUSAL


def test_markdown_check_rules_strict_and_bounds(tmp_path: Path) -> None:
    # Warnings only: duplicate anchor, skipped level, blank runs, trailing ws
    warn_doc = (
        b"# Intro\n"
        b"### Jumped\n"
        b"# Intro\n"
        b"Hard break  \n"
        b"Continuation\n"
        b"Bad trailing   \n"
        b"\n\n\n"
        b"```py\n"
        b"code_trailing = 1   \n\n\n"
        b"```\n"
        b"\\[escaped\\][nope]\n"
        b"`[inline_code][nope]`\n"
    )
    warn_file = tmp_path / "warn.md"
    warn_file.write_bytes(warn_doc)
    req_def, m_def, g_def = build_md_check_execution(
        str(warn_file), strict=False, cwd=tmp_path
    )
    res_def = run_markdown_check(req_def, _ctx("md.check", tmp_path, m_def, g_def))
    assert resolve_exit(res_def) == ExitCode.SUCCESS
    rule_ids = {d["rule_id"] for d in dict(res_def.data)["findings_detail"]}  # type: ignore[index]
    assert rule_ids == {"MD004", "MD005", "MD006", "MD007"}

    req_strict, m_st, g_st = build_md_check_execution(
        str(warn_file), strict=True, cwd=tmp_path
    )
    res_strict = run_markdown_check(req_strict, _ctx("md.check", tmp_path, m_st, g_st))
    assert resolve_exit(res_strict) == ExitCode.VALIDATION_FAILURE

    # Structural errors: MD001 unclosed fence, MD002 front matter, MD003 ref
    err_doc = (
        b"---\n"
        b"title: Broken\n"
        b"missing_colon\n"
        b"---\n"
        b"See [link][missing-id] and ![img][missing-img].\n"
        b"```bash\n"
        b"echo never closed\n"
    )
    err_file = tmp_path / "err.md"
    err_file.write_bytes(err_doc)
    req_err, m_er, g_er = build_md_check_execution(str(err_file), cwd=tmp_path)
    res_err = run_markdown_check(req_err, _ctx("md.check", tmp_path, m_er, g_er))
    assert resolve_exit(res_err) == ExitCode.VALIDATION_FAILURE
    err_rules = {d["rule_id"] for d in dict(res_err.data)["findings_detail"]}  # type: ignore[index]
    assert {"MD001", "MD002", "MD003"} <= err_rules

    # Truncation prioritizes failing error findings so exit code 1 is preserved
    truncated_file = tmp_path / "trunc.md"
    truncated_file.write_bytes(b"# A\n### B  \n\n\n# A\n[u][missing]\n")
    req_tr, m_tr, g_tr = build_md_check_execution(str(truncated_file), cwd=tmp_path)
    res_tr = run_markdown_check(
        req_tr,
        _ctx("md.check", tmp_path, m_tr, g_tr, limits=Limits(findings=2)),
    )
    assert resolve_exit(res_tr) == ExitCode.VALIDATION_FAILURE
    data_map = dict(res_tr.data)
    assert data_map["truncated"] is True
    assert data_map["returned_count"] == 2
    assert res_tr.warnings

    # Clean doc succeeds cleanly
    clean_file = tmp_path / "clean.md"
    clean_file.write_bytes(b"# Title\n\n## Section\n\nAll good.\n")
    req_cl, m_cl, g_cl = build_md_check_execution(str(clean_file), cwd=tmp_path)
    res_cl = run_markdown_check(req_cl, _ctx("md.check", tmp_path, m_cl, g_cl))
    assert resolve_exit(res_cl) == ExitCode.SUCCESS
    assert res_cl.findings == ()

    # Missing file gives INPUT_ERROR
    req_miss, m_ms, g_ms = build_md_check_execution(
        str(tmp_path / "missing.md"), cwd=tmp_path
    )
    assert (
        resolve_exit(
            run_markdown_check(req_miss, _ctx("md.check", tmp_path, m_ms, g_ms))
        )
        == ExitCode.INPUT_ERROR
    )

    assert len(inspect_markdown_issues(parse_markdown(b""))) == 0


def test_markdown_toc_generation_and_export(tmp_path: Path) -> None:
    doc = (
        b"---\n"
        b"title: Metadata\n"
        b"# Ignored Front Matter\n"
        b"---\n"
        b"# Intro `Code` & **Bold** [Tag]\n\n"
        b"Setext H2\n"
        b"---------\n\n"
        b"### Unicode \xc3\xa9 Section\n\n"
        b"### Unicode \xc3\xa9 Section\n\n"
        b"#### Deep Detail\n\n"
        b"```md\n"
        b"# Heading inside fence ignored\n"
        b"```\n"
    )
    src = tmp_path / "headings.md"
    src.write_bytes(doc)

    parsed = parse_markdown(doc)
    toc_sub, selected = build_toc_markdown(parsed.headings, min_level=2, max_level=3)
    assert [h.style for h in parsed.headings[:2]] == ["atx", "setext"]
    assert toc_sub == (
        "- [Setext H2](#setext-h2)\n"
        "  - [Unicode é Section](#unicode-é-section)\n"
        "  - [Unicode é Section](#unicode-é-section-1)\n"
    )
    assert len(selected) == 3

    # Bracket escaping in labels + fallback slug for punctuation-only heading
    p_punc = parse_markdown(b"# [A] & ???\n# ???\n")
    assert slugify_heading("???") == "section"
    punc_toc, _ = build_toc_markdown(p_punc.headings)
    assert "\\[A\\]" in punc_toc

    # Display read-only, invalid ranges, dry-run without output, export, overwrite
    req_disp, m_d, g_d = build_md_toc_execution(str(src), cwd=tmp_path)
    res_disp = run_markdown_toc(req_disp, _ctx("md.toc", tmp_path, m_d, g_d))
    assert resolve_exit(res_disp) == ExitCode.SUCCESS
    assert src.read_bytes() == doc

    for lo, hi in ((0, 3), (1, 7), (4, 2)):
        req_bad, m_b, g_b = build_md_toc_execution(
            str(src), min_level=lo, max_level=hi, cwd=tmp_path
        )
        assert (
            resolve_exit(run_markdown_toc(req_bad, _ctx("md.toc", tmp_path, m_b, g_b)))
            == ExitCode.USAGE_ERROR
        )

    req_dry_no_out, m_dn, g_dn = build_md_toc_execution(
        str(src), dry_run=True, cwd=tmp_path
    )
    assert (
        resolve_exit(
            run_markdown_toc(req_dry_no_out, _ctx("md.toc", tmp_path, m_dn, g_dn))
        )
        == ExitCode.USAGE_ERROR
    )

    out_toc = tmp_path / "TOC.md"
    req_dry, m_dy, g_dy = build_md_toc_execution(
        str(src),
        min_level=2,
        max_level=4,
        output_path=str(out_toc),
        dry_run=True,
        cwd=tmp_path,
    )
    assert (
        resolve_exit(run_markdown_toc(req_dry, _ctx("md.toc", tmp_path, m_dy, g_dy)))
        == ExitCode.SUCCESS
    )
    assert not out_toc.exists()

    req_exp, m_ex, g_ex = build_md_toc_execution(
        str(src), min_level=2, max_level=4, output_path=str(out_toc), cwd=tmp_path
    )
    assert (
        resolve_exit(run_markdown_toc(req_exp, _ctx("md.toc", tmp_path, m_ex, g_ex)))
        == ExitCode.SUCCESS
    )
    assert out_toc.is_file()
    assert src.read_bytes() == doc

    # Overwrite refusal
    assert (
        resolve_exit(run_markdown_toc(req_exp, _ctx("md.toc", tmp_path, m_ex, g_ex)))
        == ExitCode.SAFETY_REFUSAL
    )


def test_markdown_links_classification_local_safety_and_no_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _deny_network(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("network call is forbidden in md.links")

    monkeypatch.setattr(socket, "create_connection", _deny_network)
    monkeypatch.setattr(socket, "getaddrinfo", _deny_network)

    sub = tmp_path / "docs"
    sub.mkdir()
    (sub / "my note.md").write_text("# Target", encoding="utf-8")
    (tmp_path / "top.md").write_text("# Top", encoding="utf-8")
    (sub / "dir").mkdir()
    outside = tmp_path.parent / f"outside-{os.getpid()}.txt"

    src = sub / "index.md"
    src.write_bytes(
        (
            "# Guide Section\n\n"
            "[ext](https://example.org)\n"
            "<https://example.org>\n"
            "[ok local](my%20note.md#part)\n"
            "[parent local](../top.md)\n"
            "[missing](absent.md)\n"
            "[dir](dir)\n"
            "[anchor ok](#guide-section)\n"
            "[anchor bad](#no-such-heading)\n"
            "[anchor empty](#)\n"
            "[escape root](../../etc/passwd)\n"
            "[mail](mailto:dev@example.com)\n"
            f"[abs]({outside})\n"
            "![logo](https://cdn.example.org/logo.png)\n"
            "![local img](missing.png)\n"
            "[broken][unresolved-id]\n"
        ).encode()
    )

    # Filter checks and local verification offline
    req_all, m_all, g_all = build_md_links_execution(
        str(src), link_type="all", check_local=True, cwd=tmp_path
    )
    res_all = run_markdown_links(req_all, _ctx("md.links", tmp_path, m_all, g_all))
    assert resolve_exit(res_all) == ExitCode.SUCCESS
    data = dict(res_all.data)
    assert data["external_count"] == 3
    assert data["image_count"] == 2
    assert data["anchor_count"] == 3
    assert data["other_count"] == 1
    assert cast(int, data["broken_local_count"]) >= 4
    assert len(cast(list[object], data["unresolved_references"])) == 1
    assert len(cast(list[object], data["duplicate_destinations"])) == 1

    statuses = {
        (lnk["destination"], lnk.get("local_status"))
        for lnk in cast(list[dict[str, object]], data["links"])
    }
    assert ("https://example.org", "unverified-external") in statuses
    assert ("my%20note.md#part", "ok") in statuses
    assert ("../top.md", "ok") in statuses
    assert ("absent.md", "missing") in statuses
    assert ("dir", "directory") in statuses
    assert ("#guide-section", "ok") in statuses
    assert ("#no-such-heading", "missing-anchor") in statuses
    assert ("#", "invalid-anchor") in statuses
    assert ("../../etc/passwd", "unsafe") in statuses
    assert ("mailto:dev@example.com", "unverified-scheme (mailto)") in statuses

    # Symlink / junction check inside allowed tree fails closed as unsafe
    sym = sub / "sym.md"
    try:
        sym.symlink_to(tmp_path / "top.md")
    except (OSError, NotImplementedError):
        sym_created = False
    else:
        sym_created = True
    if sym_created:
        parsed_sym = parse_markdown(b"[s](sym.md)\n")
        sym_rep = analyze_markdown_links(
            parsed_sym,
            check_local=True,
            source_path=src,
            ctx=_ctx("md.links", tmp_path, m_all, g_all),
        )
        assert sym_rep.items[0].local_status == "unsafe"

    # Independent image filter keeps external + internal images
    req_img, m_i, g_i = build_md_links_execution(
        str(src), link_type="image", cwd=tmp_path
    )
    res_img = run_markdown_links(req_img, _ctx("md.links", tmp_path, m_i, g_i))
    assert dict(res_img.data)["matching_count"] == 2

    # Invalid filter returns USAGE_ERROR
    req_bad, m_b, g_b = build_md_links_execution(
        str(src), link_type="invalid", cwd=tmp_path
    )
    assert (
        resolve_exit(run_markdown_links(req_bad, _ctx("md.links", tmp_path, m_b, g_b)))
        == ExitCode.USAGE_ERROR
    )

    # Truncation honored via budget limit
    res_trunc = run_markdown_links(
        req_all,
        _ctx("md.links", tmp_path, m_all, g_all, limits=Limits(findings=3)),
    )
    assert dict(res_trunc.data)["truncated"] is True


def test_markdown_stats_semantics_and_requests(tmp_path: Path) -> None:
    empty_stats = compute_markdown_stats(b"")
    assert empty_stats.total_lines == 0
    assert empty_stats.prose_word_count == 0
    assert empty_stats.reading_time_minutes == 0.0

    doc = (
        b"\xef\xbb\xbf"
        b"---\n"
        b"title: Front matter words must not count\n"
        b"---\n"
        b"# Main Heading\r\n"
        b"## Sub Heading\n\n"
        b"Prose **one** `inline_skip` [two three](https://example.org).\r"
        b"1. Ordered item\n"
        b"- Bullet item\n"
        b"> Blockquote words\n\n"
        b"---\n\n"
        b"| Col |\n| --- |\n| cell |\n\n"
        b"```python\n"
        b"ignored = 'code block words'\n"
        b"```\n\n"
        b"    indented code block\n"
    )
    st = compute_markdown_stats(doc)
    assert st.has_bom is True
    assert st.has_final_newline is True
    assert st.front_matter_present is True
    assert st.total_headings == 2
    assert dict(st.heading_counts)["h1"] == 1
    assert dict(st.heading_counts)["h2"] == 1
    assert st.paragraph_count >= 1
    assert st.ordered_list_count == 1
    assert st.unordered_list_count == 1
    assert st.list_item_count == 2
    assert st.blockquote_count == 1
    assert st.fenced_code_block_count == 1
    assert st.indented_code_block_count == 1
    assert st.inline_code_count == 1
    assert st.table_count == 1
    assert st.link_count == 1
    assert st.image_count == 0
    assert st.horizontal_rule_count == 1
    assert dict(st.code_languages) == {"python": 1}
    # Code blocks + front matter + URL excluded from visible prose count
    assert st.prose_word_count < 25
    assert st.reading_time_minutes > 0.0

    # End-to-end handler test
    f = tmp_path / "stats.md"
    f.write_bytes(doc)
    req, mode, grants = build_md_stats_execution(str(f), cwd=tmp_path)
    res = run_markdown_stats(req, _ctx("md.stats", tmp_path, mode, grants))
    assert resolve_exit(res) == ExitCode.SUCCESS
    assert f.read_bytes() == doc

    # Ensure request validator functions reject wrong objects
    for fn in (
        ensure_markdown_clean_request,
        ensure_markdown_check_request,
        ensure_markdown_toc_request,
        ensure_markdown_links_request,
        ensure_markdown_stats_request,
    ):
        with pytest.raises(ValueError):
            fn(object())

    _ = sys.platform


def test_markdown_parser_and_links_edge_branches(tmp_path: Path) -> None:
    # YAML escaped double quote, inline # comment, block scalar ending, indented map
    fm_edges = parse_markdown(
        b"---\n"
        b'escaped: "say \\"hi\\"" # trailing comment\n'
        b"body: |\n"
        b"  line inside scalar\n"
        b"nested:\n"
        b"  child: ok\n"
        b"---\n"
        b"# ![Heading Alt](pic.png)\n"
        b"[![Linked Img\nbreak](pic.png)](https://example.org) and [Ref Label][r]\n\n"
        b"[r]: https://ref.example\n"
        b"```py"
    )
    assert fm_edges.front_matter.present is True
    assert fm_edges.front_matter.malformed_reason is None
    assert fm_edges.headings[0].text == "Heading Alt"
    assert fm_edges.unclosed_fences == (13,)
    assert any(lnk.kind == "reference" for lnk in fm_edges.links)

    # Mismatched bracket and indented fence/blockquote non-front-matter edge cases
    assert parse_markdown(b"---\narr: a]\n---\n").front_matter.malformed_reason
    assert parse_markdown(b"---\nkey: 1\n  bad: [\n---\n").front_matter.malformed_reason
    assert parse_markdown(b"---\n\n  non-yaml\n\n---\n").front_matter.present is False

    # Link edge branches: ?query, %00 null escape, protected target, missing input
    prot = tmp_path / "secret.toml"
    prot.write_text("k = 1\n", encoding="utf-8")
    lnk_file = tmp_path / "edges.md"
    lnk_file.write_bytes(
        b"[q](?a=1)\n[nul](bad%00path.md)\n[ctrl](bad\x01.md)\n[prot](secret.toml)\n"
    )
    req, mode, grants = build_md_links_execution(
        str(lnk_file), check_local=True, cwd=tmp_path
    )
    res = run_markdown_links(
        req, _ctx("md.links", tmp_path, mode, grants, protected=(prot,))
    )
    assert resolve_exit(res) == ExitCode.SUCCESS
    st = {
        (lnk["destination"], lnk.get("local_status"))
        for lnk in cast(list[dict[str, object]], dict(res.data)["links"])
    }
    assert ("?a=1", "unverifiable") in st
    assert ("bad%00path.md", "unsafe") in st
    assert ("secret.toml", "unsafe") in st

    # Invalid link_type via analyze_markdown_links directly and missing input file
    with pytest.raises(TextCommandFailure):
        analyze_markdown_links(parse_markdown(b""), link_type="bad")
    req_m, m_m, g_m = build_md_links_execution(
        str(tmp_path / "absent.md"), cwd=tmp_path
    )
    assert (
        resolve_exit(run_markdown_links(req_m, _ctx("md.links", tmp_path, m_m, g_m)))
        == ExitCode.INPUT_ERROR
    )
