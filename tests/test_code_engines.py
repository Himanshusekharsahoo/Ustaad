"""Comprehensive unit and engine tests for Code Toolkit."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import pytest

from ustaad.cli import compose, execute_command
from ustaad.core import Effect, Mode
from ustaad.core.contracts import ExecutionContext, Grants
from ustaad.core.limits import Budget, Limits
from ustaad.core.protection import RedactionPolicy
from ustaad.exit_codes import ExitCode
from ustaad.utilities.code import (
    ALL_LANGUAGES,
    CONFIG_BUILD_LANGUAGES,
    DEFAULT_TODO_TAGS,
    PRIMARY_LANGUAGES,
    CodeScanFilters,
    CodeTreeOptions,
    CodeUsageError,
    SkippedSourceError,
    build_code_read_grants,
    classify_source_bytes,
    detect_language,
    normalize_todo_tags,
    resolve_language_filters,
    run_code_languages,
    run_code_largest,
    run_code_stats,
    run_code_todos,
    run_code_tree,
)
from ustaad.utilities.text._common import UTF8_BOM


def _ctx(
    cmd_id: str,
    root: Path,
    *,
    limits: Limits | None = None,
    secrets: tuple[str, ...] = (),
) -> ExecutionContext:
    return ExecutionContext(
        cmd_id,
        root,
        root,
        Mode.INSPECT,
        Grants(frozenset({Effect.READ}), frozenset({root}), True),
        Budget(limits=limits or Limits()),
        diagnostics=RedactionPolicy(secrets=secrets),
    )


def test_language_registry_all_30_categories_and_filters() -> None:
    assert len(PRIMARY_LANGUAGES) == 25
    assert len(CONFIG_BUILD_LANGUAGES) == 5
    assert len(ALL_LANGUAGES) == 30

    samples: dict[str, str] = {
        "a.py": "python",
        "b.pyi": "python",
        "c.mjs": "javascript",
        "d.cts": "typescript",
        "e.jsx": "jsx",
        "f.tsx": "tsx",
        "g.java": "java",
        "h.c": "c",
        "h.h": "c",
        "i.cpp": "cpp",
        "i.hpp": "cpp",
        "j.cs": "csharp",
        "k.go": "go",
        "l.rs": "rust",
        "m.kts": "kotlin",
        "n.swift": "swift",
        "o.php": "php",
        "p.rb": "ruby",
        "Rakefile": "ruby",
        "q.dart": "dart",
        "r.lua": "lua",
        "s.sh": "shell",
        "t.ps1": "powershell",
        "u.sql": "sql",
        "v.html": "html",
        "w.css": "css",
        "x.scss": "scss",
        "y.xml": "xml",
        "z.md": "markdown",
        "cfg.json": "json",
        "cfg.yml": "yaml",
        "cfg.toml": "toml",
        "Dockerfile": "dockerfile",
        "Dockerfile.prod": "dockerfile",
        "Makefile": "makefile",
        "Makefile.inc": "makefile",
        "rules.mk": "makefile",
    }
    for filename, expected_id in samples.items():
        detected = detect_language(Path(filename))
        assert detected is not None, filename
        assert detected.canonical_id == expected_id

    assert detect_language(Path("README.unknownext")) is None
    assert detect_language(Path("README")) is None
    assert resolve_language_filters(["Python", "C++", "csharp", "DOCKERFILE"]) == {
        "python",
        "cpp",
        "csharp",
        "dockerfile",
    }
    with pytest.raises(CodeUsageError):
        resolve_language_filters(["not-a-language"])
    with pytest.raises(CodeUsageError):
        resolve_language_filters(["   "])


def test_python_tokenizer_strings_mixed_eols_and_fallback() -> None:
    py_lang = detect_language(Path("demo.py"))
    assert py_lang is not None

    # Empty file -> 0 physical lines
    empty_cls = classify_source_bytes(b"", py_lang)
    assert empty_cls.physical_lines == 0
    assert empty_cls.code_lines == 0
    assert empty_cls.comment_lines == 0
    assert empty_cls.blank_lines == 0

    # BOM + shebang + encoding + docstring + inline comment + mixed EOL + no final NL
    src = (
        "#!/usr/bin/env python3\r\n"
        "# -*- coding: utf-8 -*-\r"
        "# pure comment with Unicode ✓\n"
        "def greet():\n"
        '    """Docstring is NOT a comment.\n'
        "    # TODO inside docstring must not match\n"
        "\n"
        '    """\n'
        '    msg = "# also not a comment"  # TODO: inline real\n'
        "   \t \n"
        "    return msg"
    )
    raw = UTF8_BOM + src.encode("utf-8")
    cls = classify_source_bytes(raw, py_lang)
    assert cls.has_bom is True
    assert cls.classification_method == "python-tokenize"
    assert cls.fallback_used is False
    assert cls.physical_lines == 11
    assert cls.code_lines + cls.comment_lines + cls.blank_lines == cls.physical_lines
    assert cls.comment_lines == 3  # shebang, coding, pure comment
    assert cls.blank_lines == 2  # empty line in docstring + whitespace-only line
    assert cls.code_lines == 6
    assert cls.inline_comment_lines == 1
    assert 9 in cls.comment_segments_by_line
    assert 6 not in cls.comment_segments_by_line

    # Malformed Python falls back safely with explicit metadata
    bad_py = b'# header comment\ndef broken(:\n    "unterminated\n'
    fb = classify_source_bytes(bad_py, py_lang)
    assert fb.classification_method == "python-fallback-heuristic"
    assert fb.fallback_used is True
    assert fb.physical_lines == 3
    assert fb.code_lines + fb.comment_lines + fb.blank_lines == 3

    # Binary, invalid UTF-8, and line-too-long
    with pytest.raises(SkippedSourceError) as bin_exc:
        classify_source_bytes(b"a = 1\x00\n", py_lang)
    assert bin_exc.value.reason == "binary"

    with pytest.raises(SkippedSourceError) as utf_exc:
        classify_source_bytes(b"\xff\xfe", py_lang)
    assert utf_exc.value.reason == "invalid_encoding"

    with pytest.raises(SkippedSourceError) as len_exc:
        classify_source_bytes(b"x = 1\n", py_lang, max_line_bytes=3)
    assert len_exc.value.reason == "line_too_long"


@pytest.mark.parametrize(
    ("filename", "source", "exp_code", "exp_comment", "exp_blank"),
    [
        (
            "app.js",
            "// lead comment\nconst t = `// in template`; /* block\ncomment */\n",
            1,
            2,
            0,
        ),
        (
            "lib.rs",
            "/* outer /* inner */ still */\n"
            "fn f<'a>(c: char) -> &'a str { 'x'; \"//\" }\n",
            1,
            1,
            0,
        ),
        (
            "query.sql",
            "-- SQL comment\nSELECT 'it''s -- ok' FROM t;\n/* multi */\n",
            1,
            2,
            0,
        ),
        (
            "run.sh",
            '# shell comment\ncount=${#items[@]}\necho "# not comment" # inline\n',
            2,
            1,
            0,
        ),
        (
            "script.ps1",
            '<#\nblock ps\n#>\n$x = "escaped quote `" # not comment"\n# trailing\n',
            1,
            4,
            0,
        ),
        (
            "app.rb",
            "=begin\ndoc\n=end\nputs '#ok' # ruby inline\n",
            1,
            3,
            0,
        ),
        (
            "mod.lua",
            "--[[ long\nlua comment ]]\nlocal s = [[-- keep]]\n",
            1,
            2,
            0,
        ),
        (
            "page.html",
            "<!-- top -->\n<p>It's working</p>\n<!-- bottom -->\n",
            1,
            2,
            0,
        ),
        (
            "README.md",
            "<!-- real TODO -->\n```python\n# code inside fence\n```\nText\n",
            4,
            1,
            0,
        ),
        (
            "cfg.yaml",
            "color: #fff\n# full comment\nname: app # inline\n",
            2,
            1,
            0,
        ),
        (
            "data.json",
            '{\n  "key": "value"\n}\n',
            3,
            0,
            0,
        ),
        (
            "index.php",
            "<?php\n# hash\n// slash\n/* block */\necho 'hi';\n",
            2,
            3,
            0,
        ),
        (
            "style.css",
            "/* style */\nbody { color: red; }\n\n",
            1,
            1,
            1,
        ),
    ],
)
def test_lexical_heuristics_and_invariants(
    filename: str,
    source: str,
    exp_code: int,
    exp_comment: int,
    exp_blank: int,
) -> None:
    lang = detect_language(Path(filename))
    assert lang is not None
    cls = classify_source_bytes(source.encode("utf-8"), lang)
    assert (cls.code_lines, cls.comment_lines, cls.blank_lines) == (
        exp_code,
        exp_comment,
        exp_blank,
    )
    assert cls.physical_lines == exp_code + exp_comment + exp_blank


def test_stats_languages_largest_tree_and_todos_engines(tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.mkdir()
    (src / "zeta.py").write_text(
        "# TODO: fix timeout FIXME: urgent\n"
        "def f():\n"
        "    # Authorization: Bearer tok999 TODO: hide secret\n"
        "    x = 'TODO: string only'\n"
        "    return 1\n",
        encoding="utf-8",
    )
    (src / "alpha.py").write_text(
        "# pure comment\nprint(1)\nprint(2)\nprint(3)\nprint(4)\n",
        encoding="utf-8",
    )
    (src / "empty.go").write_text("", encoding="utf-8")
    (src / "notes.unknown").write_text("not source\n", encoding="utf-8")
    (src / "bin.py").write_bytes(b"\x00\x01\x02")
    (src / "bad.py").write_bytes(b"\xff\xfe")
    (src / "broken.py").write_text('# bad\ndef f(:\n  "oops\n', encoding="utf-8")

    # 1. stats
    stats_res = run_code_stats(
        ".", CodeScanFilters(), _ctx("code.stats", tmp_path, secrets=("secret",))
    )
    stats_data = dict(stats_res.data)
    assert stats_data["analyzed_files"] == 4  # zeta.py, alpha.py, empty.go, broken.py
    assert stats_data["empty_files"] == 1
    assert stats_data["unknown_files"] == 1
    skipped = cast(dict[str, int], stats_data["skipped_counts"])
    assert skipped["binary"] == 1
    assert skipped["invalid_encoding"] == 1
    assert skipped["unknown"] == 1
    assert stats_data["complete"] is True
    assert any("fallback" in lim.lower() for lim in stats_res.limitations)

    # 2. languages ranking by files vs size vs lines
    langs_files = run_code_languages(
        ".", "files", CodeScanFilters(), _ctx("code.languages", tmp_path)
    )
    lang_rows = cast(list[dict[str, object]], dict(langs_files.data)["languages"])
    assert [r["id"] for r in lang_rows] == ["python", "go"]
    assert dict(langs_files.data)["unknown_files"] == 1

    # Zero-denominator percentage safety when only an empty file matches --lang go
    go_only = run_code_languages(
        ".",
        "lines",
        CodeScanFilters(languages=("go",)),
        _ctx("code.languages", tmp_path),
    )
    go_data = dict(go_only.data)
    assert go_data["denominator_zero"] is True
    assert cast(list[dict[str, object]], go_data["languages"])[0]["percentage"] is None

    # 3. largest with top=1, tie-breaking, and empty result
    largest_tie = run_code_largest(
        ".",
        "lines",
        1,
        0,
        CodeScanFilters(languages=("python",)),
        _ctx("code.largest", tmp_path),
    )
    l_data = dict(largest_tie.data)
    assert l_data["qualifying_files"] == 3
    assert l_data["returned_files"] == 1
    assert l_data["truncated"] is True
    # alpha.py & zeta.py both have 5 physical lines -> alpha.py wins alphabetically!
    assert cast(list[dict[str, object]], l_data["files"])[0]["path"] == "src/alpha.py"

    largest_empty = run_code_largest(
        ".", "lines", 10, 500, CodeScanFilters(), _ctx("code.largest", tmp_path)
    )
    assert dict(largest_empty.data)["returned_files"] == 0
    assert largest_empty.errors == ()

    # 4. tree: depth, ascii, code-only, show-size, show-lines
    sub = src / "nested" / "deep"
    sub.mkdir(parents=True)
    (sub / "leaf.py").write_text("x = 1\n", encoding="utf-8")
    (src / "empty_dir").mkdir()

    tree_res = run_code_tree(
        ".",
        CodeTreeOptions(
            depth=2,
            show_size=True,
            show_lines=True,
            ascii_tree=True,
            code_only=True,
        ),
        CodeScanFilters(),
        _ctx("code.tree", tmp_path),
    )
    t_data = dict(tree_res.data)
    assert t_data["depth_truncated"] is True
    tree_section = "\n".join(dict(tree_res.sections)["TREE"])
    assert "|-- " in tree_section or "`-- " in tree_section
    assert "empty_dir" not in tree_section
    assert "notes.unknown" not in tree_section
    assert "[depth limit]" in tree_section
    assert "[binary]" in tree_section

    # 5. todos: multiple tags on a line, zero match in string, secret redacted, limit
    assert normalize_todo_tags([]) == DEFAULT_TODO_TAGS
    todos_all = run_code_todos(
        ".", (), 10, CodeScanFilters(), _ctx("code.todos", tmp_path)
    )
    td = dict(todos_all.data)
    assert td["matched"] == 3  # TODO, FIXME on line 1 + TODO on line 3
    assert td["returned"] == 3
    assert cast(dict[str, int], td["counts_by_tag"]) == {"FIXME": 1, "TODO": 2}
    items = cast(list[dict[str, object]], td["items"])
    assert all("tok999" not in str(it["text"]) for it in items)
    assert all("string only" not in str(it["text"]) for it in items)

    todos_lim = run_code_todos(
        ".", ("todo",), 1, CodeScanFilters(), _ctx("code.todos", tmp_path)
    )
    tl_data = dict(todos_lim.data)
    assert tl_data["matched"] == 2
    assert tl_data["returned"] == 1
    assert tl_data["truncated"] is True

    # Invalid options cleanly return exit code 2
    registry = compose()
    bad_opt, code_bad = execute_command(
        registry,
        "code.largest",
        {"target": ".", "top": 999},
        cwd=tmp_path,
        root=tmp_path,
        grants=build_code_read_grants(".", tmp_path),
    )
    assert code_bad == ExitCode.USAGE_ERROR
    assert bad_opt.errors[0].code == ExitCode.USAGE_ERROR


def test_code_engines_edge_cases_and_preflight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ustaad.utilities.code import (
        preflight_code_target,
        supported_language_ids,
    )

    assert "python" in supported_language_ids()
    # Lexical edge cases: YAML mid-word hash, Kotlin triple/nested, PS escape,
    # Python fallback with blank/code/comment, long TODO excerpt truncation.
    toml_lang = detect_language(Path("pyproject.toml"))
    yaml_lang = detect_language(Path("cfg.yaml"))
    kt_lang = detect_language(Path("Main.kt"))
    ps_lang = detect_language(Path("s.ps1"))
    rs_lang = detect_language(Path("lib.rs"))
    assert toml_lang and yaml_lang and kt_lang and ps_lang and rs_lang

    ym = classify_source_bytes(b"url: http://x#anchor\nname: app # tail\n", yaml_lang)
    assert (ym.code_lines, ym.comment_lines) == (2, 0)

    kt = classify_source_bytes(
        b'/* out /* in */ */\nval s = """multi\n// not\n"""\n', kt_lang
    )
    assert kt.code_lines == 3 and kt.comment_lines == 1

    tm = classify_source_bytes(b"desc = '''# not comment\nline2'''\n", toml_lang)
    assert tm.code_lines == 2 and tm.comment_lines == 0

    ps = classify_source_bytes(b"$x = 'can''t # comment'\n# real\n", ps_lang)
    assert (ps.code_lines, ps.comment_lines) == (1, 1)

    rs = classify_source_bytes(rb"let c = '\n'; let x = 'x';", rs_lang)
    assert rs.code_lines == 1

    # Markdown nested code block + Windows bare CR fallback on Python
    py_lang = detect_language(Path("f.py"))
    assert py_lang is not None
    fb_py = classify_source_bytes(b"# c\n\nx = 1\ndef oops(:\n  '\n", py_lang)
    assert fb_py.fallback_used is True and fb_py.blank_lines == 1

    # Multi-language project covering size ranking, depth 0 tree, long todos, errors.
    proj = tmp_path / "edges"
    proj.mkdir()
    sub = proj / "sub"
    sub.mkdir()
    long_todo = "A" * 220
    (sub / "a.py").write_text(
        f"# TODO: {long_todo}\n# BUG: second\nprint(1)\n", encoding="utf-8"
    )
    (sub / "b.rs").write_text("fn main() {}\n// HACK: quick\n", encoding="utf-8")

    lg_size = run_code_languages(
        ".", "size", CodeScanFilters(), _ctx("code.languages", proj)
    )
    assert lg_size.errors == ()
    assert len(cast(list[object], dict(lg_size.data)["languages"])) == 2

    lg_bad = run_code_languages(
        ".", cast(Any, "bad"), CodeScanFilters(), _ctx("code.languages", proj)
    )
    assert lg_bad.errors[0].code == ExitCode.USAGE_ERROR
    lg_bad_lang = run_code_languages(
        ".", "lines", CodeScanFilters(languages=("nope",)), _ctx("code.languages", proj)
    )
    assert lg_bad_lang.errors[0].code == ExitCode.USAGE_ERROR

    big_code = run_code_largest(
        ".", "code", 0, 0, CodeScanFilters(), _ctx("code.largest", proj)
    )
    assert (
        dict(big_code.data)["returned_files"] == 0
        and dict(big_code.data)["truncated"] is True
    )
    big_size = run_code_largest(
        ".", "size", 5, 0, CodeScanFilters(), _ctx("code.largest", proj)
    )
    assert dict(big_size.data)["returned_files"] == 2
    assert (
        run_code_largest(
            ".",
            cast(Any, "bad"),
            5,
            0,
            CodeScanFilters(),
            _ctx("code.largest", proj),
        )
        .errors[0]
        .code
        == ExitCode.USAGE_ERROR
    )
    assert (
        run_code_largest(
            ".", "lines", 5, -1, CodeScanFilters(), _ctx("code.largest", proj)
        )
        .errors[0]
        .code
        == ExitCode.USAGE_ERROR
    )

    # Tree: depth 0 with children, dirs_only, display cap truncation, bad depth/lang
    t0 = run_code_tree(
        ".", CodeTreeOptions(depth=0), CodeScanFilters(), _ctx("code.tree", proj)
    )
    assert "[depth limit]" in "\n".join(dict(t0.sections)["TREE"])
    t_dirs = run_code_tree(
        ".", CodeTreeOptions(dirs_only=True), CodeScanFilters(), _ctx("code.tree", proj)
    )
    assert dict(t_dirs.data)["displayed_directories"] == 1
    assert dict(t_dirs.data)["displayed_files"] == 0
    assert (
        run_code_tree(
            ".", CodeTreeOptions(depth=-1), CodeScanFilters(), _ctx("code.tree", proj)
        )
        .errors[0]
        .code
        == ExitCode.USAGE_ERROR
    )
    assert (
        run_code_tree(
            ".",
            CodeTreeOptions(),
            CodeScanFilters(languages=("bad",)),
            _ctx("code.tree", proj),
        )
        .errors[0]
        .code
        == ExitCode.USAGE_ERROR
    )

    with monkeypatch.context() as m:
        m.setattr("ustaad.utilities.code.engine.MAX_TREE_DISPLAY_NODES", 1)
        t_cap = run_code_tree(
            ".", CodeTreeOptions(depth=3), CodeScanFilters(), _ctx("code.tree", proj)
        )
        assert dict(t_cap.data)["entries_truncated"] is True

    # Todos excerpt cap + limit/tag errors
    td_long = run_code_todos(".", (), 10, CodeScanFilters(), _ctx("code.todos", proj))
    td_items = cast(list[dict[str, object]], dict(td_long.data)["items"])
    assert any(str(it["text"]).endswith("...") for it in td_items)
    assert (
        run_code_todos(".", (), -1, CodeScanFilters(), _ctx("code.todos", proj))
        .errors[0]
        .code
        == ExitCode.USAGE_ERROR
    )
    assert (
        run_code_todos(
            ".", ("123bad",), 10, CodeScanFilters(), _ctx("code.todos", proj)
        )
        .errors[0]
        .code
        == ExitCode.USAGE_ERROR
    )

    # Preflight branches
    assert preflight_code_target("", tmp_path)[1] is not None
    assert preflight_code_target("a\x00b", tmp_path)[1] is not None
    if Path("C:/").exists():
        assert preflight_code_target("C:rel", tmp_path)[1] is not None
    assert preflight_code_target("CON", tmp_path)[1] is not None
    assert preflight_code_target(str(Path.home()), tmp_path)[1] is not None
    assert preflight_code_target("missing", tmp_path)[1] is not None
    assert (
        preflight_code_target(str(sub / "a.py"), tmp_path, require_directory=True)[1]
        is not None
    )
    assert preflight_code_target(f'"{proj}"', tmp_path)[0] == proj

    # Preflight error branches (permission, OSError, symlink, FIFO, boundary)
    import stat
    from types import SimpleNamespace

    from ustaad.core.limits import Refused

    def _raise_lstat(exc: BaseException) -> Any:
        def _fn(_self: Path) -> Any:
            raise exc

        return _fn

    def _raise_arg(exc: BaseException) -> Any:
        def _fn(_p: Path) -> Any:
            raise exc

        return _fn

    def _always_true(_st: Any) -> bool:
        return True

    def _fake_fifo(_self: Path) -> Any:
        return SimpleNamespace(st_mode=stat.S_IFIFO | 0o600, st_file_attributes=0)

    with monkeypatch.context() as m:
        m.setattr(Path, "lstat", _raise_lstat(PermissionError()))
        assert preflight_code_target(str(proj), tmp_path)[1] is not None
    with monkeypatch.context() as m:
        m.setattr(Path, "lstat", _raise_lstat(OSError()))
        assert preflight_code_target(str(proj), tmp_path)[1] is not None
    with monkeypatch.context() as m:
        m.setattr("ustaad.core.paths.linked", _always_true)
        assert preflight_code_target(str(proj), tmp_path)[1] is not None
    with monkeypatch.context() as m:
        m.setattr(Path, "lstat", _fake_fifo)
        assert preflight_code_target(str(proj), tmp_path)[1] is not None
    with monkeypatch.context() as m:
        m.setattr("ustaad.core.paths.directory", _raise_arg(Refused("x")))
        assert preflight_code_target(str(proj), tmp_path)[1] is not None
    with monkeypatch.context() as m:
        m.setattr("ustaad.core.paths.directory", _raise_arg(OSError()))
        assert preflight_code_target(str(proj), tmp_path)[1] is not None

    # Additional engine branches: single file filtered, invalid descriptor payload,
    # mid-scan deadline, mid-scan file PermissionError, size_limit file skip.
    unknown_f = proj / "plain.txt"
    unknown_f.write_text("hi\n", encoding="utf-8")
    filt_single = run_code_stats(
        unknown_f.name,
        CodeScanFilters(languages=("python",)),
        ExecutionContext(
            "code.stats",
            proj,
            proj,
            Mode.INSPECT,
            Grants(frozenset({Effect.READ}), frozenset({unknown_f}), True),
        ),
    )
    assert dict(filt_single.data)["filtered_out_files"] == 1

    _, bad_req_code = execute_command(
        compose(),
        "code.stats",
        "not-a-dict",
        cwd=proj,
        root=proj,
        grants=build_code_read_grants(".", proj),
    )
    assert bad_req_code == ExitCode.USAGE_ERROR

    orig_open: Any = Path.open

    def _deny_b(self: Path, *args: Any, **kwargs: Any) -> Any:
        if self.name in {"a.py", "b.rs"} and args and args[0] == "rb":
            raise PermissionError("locked")
        return orig_open(self, *args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(Path, "open", _deny_b)
        st_unr = run_code_stats(".", CodeScanFilters(), _ctx("code.stats", proj))
        assert st_unr.errors[0].code == ExitCode.INPUT_ERROR
        assert dict(st_unr.data)["complete"] is False
        tr_unr = run_code_tree(
            ".",
            CodeTreeOptions(show_lines=True),
            CodeScanFilters(),
            _ctx("code.tree", proj),
        )
        assert tr_unr.errors[0].code == ExitCode.INPUT_ERROR

    with monkeypatch.context() as m:
        m.setattr("ustaad.utilities.code.engine.MAX_SOURCE_FILE_BYTES", 5)
        st_sz = run_code_stats(".", CodeScanFilters(), _ctx("code.stats", proj))
        assert (
            cast(dict[str, int], dict(st_sz.data)["skipped_counts"])["size_limit"] >= 1
        )

    dl_ctx = _ctx("code.stats", proj, limits=Limits(deadline_ms=10))
    dl_ctx.budget.started = 0.0
    expired = [False]
    orig_classify = classify_source_bytes

    def _classify_then_expire(raw: bytes, lang: Any, **kw: Any) -> Any:
        res = orig_classify(raw, lang, **kw)
        expired[0] = True
        return res

    def _always_expire() -> float:
        return 100.0 if expired[0] else 0.0

    with monkeypatch.context() as m:
        m.setattr("ustaad.core.limits.monotonic", _always_expire)
        m.setattr(
            "ustaad.utilities.code.engine.classify_source_bytes",
            _classify_then_expire,
        )
        mid_dl = run_code_stats(".", CodeScanFilters(), dl_ctx)
    assert mid_dl.errors[0].code == ExitCode.SAFETY_REFUSAL
    assert dict(mid_dl.data)["complete"] is False

    # Redaction with policy.secrets + tag deduplication + limit=0 todos + 0-file stats
    assert normalize_todo_tags(["todo", "TODO"]) == ("TODO",)
    empty_dir = tmp_path / "empty_only"
    empty_dir.mkdir()
    st_empty = run_code_stats(".", CodeScanFilters(), _ctx("code.stats", empty_dir))
    assert dict(st_empty.data)["analyzed_files"] == 0
    assert dict(st_empty.data)["comment_density"] == 0.0
    lg_emp = run_code_languages(
        ".", "lines", CodeScanFilters(), _ctx("code.languages", empty_dir)
    )
    assert dict(lg_emp.data)["recognized_languages"] == 0

    td_zero = run_code_todos(".", (), 0, CodeScanFilters(), _ctx("code.todos", proj))
    assert dict(td_zero.data)["returned"] == 0
    assert dict(td_zero.data)["truncated"] is True
    td_none = run_code_todos(
        ".", (), 10, CodeScanFilters(), _ctx("code.todos", empty_dir)
    )
    assert dict(td_none.data)["matched"] == 0

    sec_f = proj / "sec.py"
    sec_f.write_text("# TODO: s3cret_token value\nx = 1\n", encoding="utf-8")
    sec_ctx = _ctx("code.todos", proj, secrets=("", "s3cret_token"))
    td_sec = run_code_todos(".", (), 10, CodeScanFilters(), sec_ctx)
    td_items_sec = cast(list[dict[str, object]], dict(td_sec.data)["items"])
    assert any("[redacted]" in str(i["text"]) for i in td_items_sec)

    (sub / "c.py").write_text("z = 1\n", encoding="utf-8")
    (sub / "d.py").write_text("y = 1\n", encoding="utf-8")
    st_tie = run_code_stats(
        ".", CodeScanFilters(languages=("python",)), _ctx("code.stats", proj)
    )
    assert dict(st_tie.data)["largest_file"] is not None
    lg_heap = run_code_largest(
        ".", "lines", 1, 0, CodeScanFilters(), _ctx("code.largest", proj)
    )
    assert dict(lg_heap.data)["returned_files"] == 1

    f_one = sub / "c.py"
    single_ctx = ExecutionContext(
        "code.stats",
        proj,
        proj,
        Mode.INSPECT,
        Grants(frozenset({Effect.READ}), frozenset({f_one}), True),
    )
    with monkeypatch.context() as m:
        m.setattr("ustaad.utilities.code.engine.MAX_SOURCE_FILE_BYTES", 2)
        res_sf = run_code_stats(str(f_one), CodeScanFilters(), single_ctx)
        assert res_sf.errors[0].code == ExitCode.SAFETY_REFUSAL

    def _deny_open(*_a: Any, **_k: Any) -> Any:
        raise PermissionError("locked")

    with monkeypatch.context() as m:
        m.setattr(Path, "open", _deny_open)
        res_so = run_code_stats(str(f_one), CodeScanFilters(), single_ctx)
        assert res_so.errors[0].code == ExitCode.INPUT_ERROR

    tr_py = run_code_tree(
        ".",
        CodeTreeOptions(code_only=True, show_size=True),
        CodeScanFilters(languages=("python",)),
        _ctx("code.tree", proj),
    )
    assert "b.rs" not in "\n".join(dict(tr_py.sections)["TREE"])

    # Single-file binary/encoding/line-too-long + tree --show-lines limits
    for bad_name, content, exp_code in (
        ("bin.py", b"\x00\x01", ExitCode.INPUT_ERROR),
        ("badutf.py", b"\xff\xfe", ExitCode.INPUT_ERROR),
        ("toolong.py", b"# " + b"z" * 300_000 + b"\n", ExitCode.SAFETY_REFUSAL),
    ):
        bf = proj / bad_name
        bf.write_bytes(content)
        b_ctx = ExecutionContext(
            "code.stats",
            proj,
            proj,
            Mode.INSPECT,
            Grants(frozenset({Effect.READ}), frozenset({bf}), True),
        )
        assert (
            run_code_stats(str(bf), CodeScanFilters(), b_ctx).errors[0].code == exp_code
        )

    # Directory tree with --show-lines hitting input_bytes budget & line_too_long skip
    tr_line_skip = run_code_tree(
        ".",
        CodeTreeOptions(show_lines=True),
        CodeScanFilters(),
        _ctx("code.tree", proj),
    )
    assert "[line_too_long]" in "\n".join(dict(tr_line_skip.sections)["TREE"])

    tr_tight = run_code_tree(
        ".",
        CodeTreeOptions(show_lines=True),
        CodeScanFilters(),
        _ctx("code.tree", proj, limits=Limits(input_bytes=10)),
    )
    assert tr_tight.errors[0].code == ExitCode.SAFETY_REFUSAL
    assert dict(tr_tight.data)["complete"] is False

    # Usage & missing-target error branches on largest and todos
    assert (
        run_code_largest(
            ".",
            "lines",
            5,
            0,
            CodeScanFilters(languages=("nope",)),
            _ctx("code.largest", proj),
        )
        .errors[0]
        .code
        == ExitCode.USAGE_ERROR
    )
    assert (
        run_code_largest(
            str(proj / "missing_dir"),
            "lines",
            5,
            0,
            CodeScanFilters(),
            _ctx("code.largest", proj / "missing_dir"),
        )
        .errors[0]
        .code
        == ExitCode.INPUT_ERROR
    )
    assert (
        run_code_todos(
            ".", (), 10, CodeScanFilters(languages=("nope",)), _ctx("code.todos", proj)
        )
        .errors[0]
        .code
        == ExitCode.USAGE_ERROR
    )
    assert (
        run_code_todos(
            str(proj / "missing_dir"),
            (),
            10,
            CodeScanFilters(),
            _ctx("code.todos", proj / "missing_dir"),
        )
        .errors[0]
        .code
        == ExitCode.INPUT_ERROR
    )
    assert (
        run_code_languages(
            str(proj / "missing_dir"),
            "lines",
            CodeScanFilters(),
            _ctx("code.languages", proj / "missing_dir"),
        )
        .errors[0]
        .code
        == ExitCode.INPUT_ERROR
    )
    assert (
        run_code_tree(
            str(proj / "missing_dir"),
            CodeTreeOptions(),
            CodeScanFilters(),
            _ctx("code.tree", proj / "missing_dir"),
        )
        .errors[0]
        .code
        == ExitCode.INPUT_ERROR
    )
    t_dirs_code = run_code_tree(
        ".",
        CodeTreeOptions(dirs_only=True, code_only=True),
        CodeScanFilters(),
        _ctx("code.tree", proj),
    )
    assert dict(t_dirs_code.data)["displayed_files"] == 0
