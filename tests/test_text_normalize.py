"""Comprehensive transformation and filesystem safety tests for text normalization."""

from __future__ import annotations

import os
import subprocess
import sys
from io import BufferedWriter, FileIO
from pathlib import Path
from typing import BinaryIO

import pytest

from ustaad.cli import compose, execute_command
from ustaad.commands.text import build_normalize_execution
from ustaad.core import Effect, Mode
from ustaad.core.contracts import ExecutionContext, Grants
from ustaad.core.limits import Budget, Limits
from ustaad.exit_codes import ExitCode
from ustaad.utilities.text import (
    NormalizeOptions,
    NormalizeRequest,
    clean_interactive_path,
    format_byte_size,
    normalize_text_bytes,
    preflight_input_path,
    preflight_output_path,
    run_normalize,
)


def _run_file(
    cwd: Path,
    input_arg: str,
    output_arg: str,
    options: NormalizeOptions,
    *,
    limits: Limits | None = None,
) -> tuple[int, str]:
    request, mode, grants = build_normalize_execution(
        input_arg, output_arg, options, cwd=cwd
    )
    budget = Budget(limits) if limits is not None else Budget()
    ctx = ExecutionContext(
        "text.normalize",
        cwd,
        cwd,
        mode,
        grants,
        budget,
    )
    result = run_normalize(request, ctx)
    from ustaad.core.reporting import resolve_exit
    from ustaad.presentation.results import render_result_text

    return int(resolve_exit(result)), render_result_text(result)


def test_engine_does_not_import_typer_or_rich() -> None:
    script = (
        "import sys, ustaad.utilities.text.normalize; "
        "assert 'typer' not in sys.modules and 'rich' not in sys.modules"
    )
    res = subprocess.run(
        [sys.executable, "-B", "-c", script],
        capture_output=True,
        check=True,
    )
    assert res.returncode == 0


def test_blank_line_removal_semantics_preserves_indentation_and_unicode() -> None:
    sample = (
        "Hello World\n"
        "\n"
        "\n"
        "Welcome to Ustaad.\n"
        "   \n"
        "\t\t\n"
        "    This line is indented.\n"
        "\n"
        "  Internal   spaces  &  नमस्ते ✨\n"
        "\n"
        "Thank you.\n"
    ).encode()
    out, orig_lines, out_lines, blanks, trailing = normalize_text_bytes(
        sample, NormalizeOptions(remove_blank_lines=True)
    )
    assert out.decode("utf-8") == (
        "Hello World\n"
        "Welcome to Ustaad.\n"
        "    This line is indented.\n"
        "  Internal   spaces  &  नमस्ते ✨\n"
        "Thank you.\n"
    )
    assert orig_lines == 11
    assert out_lines == 5
    assert blanks == 6
    assert trailing == 0


def test_empty_and_all_blank_inputs() -> None:
    out, orig_lines, out_lines, blanks, trailing = normalize_text_bytes(
        b"", NormalizeOptions(remove_blank_lines=True)
    )
    assert out == b""
    assert (orig_lines, out_lines, blanks, trailing) == (0, 0, 0, 0)

    only_blanks = b"\n   \n\t\r\n"
    out2, orig2, out2_lines, blanks2, trailing2 = normalize_text_bytes(
        only_blanks, NormalizeOptions(remove_blank_lines=True)
    )
    assert out2 == b""
    assert (orig2, out2_lines, blanks2, trailing2) == (3, 0, 3, 0)


def test_trailing_whitespace_preserves_leading_internal_and_blank_lines() -> None:
    raw = b"  alpha   \t \n\n    \n\tbeta\t \r\ngamma\n"
    out, orig, out_lines, blanks, trailing = normalize_text_bytes(
        raw, NormalizeOptions(trim_trailing_whitespace=True)
    )
    assert out == b"  alpha\n\n\n\tbeta\r\ngamma\n"
    assert (orig, out_lines, blanks, trailing) == (5, 5, 0, 3)

    # Without final newline and single whitespace-only line trimmed to empty
    out_single, o1, o2, b1, t1 = normalize_text_bytes(
        b"   ", NormalizeOptions(trim_trailing_whitespace=True)
    )
    assert out_single == b""
    assert (o1, o2, b1, t1) == (1, 0, 0, 1)


def test_line_ending_modes_and_mixed_and_final_newline() -> None:
    mixed = b"one\r\ntwo\nthree\rfour"
    out_preserve, *_ = normalize_text_bytes(
        mixed, NormalizeOptions(trim_trailing_whitespace=True, line_ending="preserve")
    )
    assert out_preserve == mixed

    out_lf, *_ = normalize_text_bytes(mixed, NormalizeOptions(line_ending="lf"))
    assert out_lf == b"one\ntwo\nthree\nfour"

    out_crlf, *_ = normalize_text_bytes(mixed, NormalizeOptions(line_ending="crlf"))
    assert out_crlf == b"one\r\ntwo\r\nthree\r\nfour"

    # File without final newline whose last blank line is removed keeps no final newline
    no_eof_nl = b"first\n\n   "
    out_no_nl, orig, out_lines, blanks, _ = normalize_text_bytes(
        no_eof_nl, NormalizeOptions(remove_blank_lines=True)
    )
    assert out_no_nl == b"first"
    assert (orig, out_lines, blanks) == (3, 1, 2)

    # File with final newline keeps final newline for surviving content
    with_eof_nl = b"first\r\n\n   \n"
    out_with_nl, *_ = normalize_text_bytes(
        with_eof_nl, NormalizeOptions(remove_blank_lines=True, line_ending="crlf")
    )
    assert out_with_nl == b"first\r\n"


def test_utf8_bom_preserved_and_invalid_encoding_or_binary_rejected(
    tmp_path: Path,
) -> None:
    bom_input = tmp_path / "bom.txt"
    bom_out = tmp_path / "bom_out.txt"
    bom_bytes = b"\xef\xbb\xbf\n\nHello \xe2\x9c\xa8  \n\n"
    bom_input.write_bytes(bom_bytes)
    code, rendered = _run_file(
        tmp_path,
        "bom.txt",
        "bom_out.txt",
        NormalizeOptions(
            remove_blank_lines=True,
            trim_trailing_whitespace=True,
            line_ending="crlf",
        ),
    )
    assert code == ExitCode.SUCCESS
    assert bom_out.read_bytes() == b"\xef\xbb\xbfHello \xe2\x9c\xa8\r\n"
    assert bom_input.read_bytes() == bom_bytes
    assert "Blank lines removed" in rendered

    # BOM only
    bom_only = b"\xef\xbb\xbf"
    out_bom_only, *_ = normalize_text_bytes(
        bom_only, NormalizeOptions(remove_blank_lines=True)
    )
    assert out_bom_only == b"\xef\xbb\xbf"

    # Invalid UTF-8
    bad_utf8 = tmp_path / "latin1.txt"
    bad_utf8.write_bytes(b"caf\xe9\n")
    code, msg = _run_file(
        tmp_path,
        "latin1.txt",
        "latin1_out.txt",
        NormalizeOptions(remove_blank_lines=True),
    )
    assert code == ExitCode.INPUT_ERROR
    assert "valid UTF-8" in msg
    assert not (tmp_path / "latin1_out.txt").exists()

    # Binary with NUL
    binary_file = tmp_path / "bin.dat"
    binary_file.write_bytes(b"PNG\x00\x01\x02")
    code, msg = _run_file(
        tmp_path,
        "bin.dat",
        "bin_out.txt",
        NormalizeOptions(remove_blank_lines=True),
    )
    assert code == ExitCode.INPUT_ERROR
    assert "Binary input" in msg
    assert not (tmp_path / "bin_out.txt").exists()


def test_relative_absolute_spaces_and_unicode_paths(tmp_path: Path) -> None:
    sub = tmp_path / "folder with spaces"
    sub.mkdir()
    src = sub / "input file ✨.txt"
    dst = tmp_path / "other dir" / "output file नमस्ते.txt"
    dst.parent.mkdir()
    original = b"line1  \r\n\r\nline2\r\n"
    src.write_bytes(original)

    # Relative paths from sub
    code, _ = _run_file(
        sub,
        "input file ✨.txt",
        "rel out.txt",
        NormalizeOptions(remove_blank_lines=True, trim_trailing_whitespace=True),
    )
    assert code == ExitCode.SUCCESS
    assert (sub / "rel out.txt").read_bytes() == b"line1\r\nline2\r\n"
    assert src.read_bytes() == original

    # Absolute paths across different directories
    code2, _ = _run_file(
        tmp_path,
        str(src),
        str(dst),
        NormalizeOptions(remove_blank_lines=True, line_ending="lf"),
    )
    assert code2 == ExitCode.SUCCESS
    assert dst.read_bytes() == b"line1  \nline2\n"
    assert src.read_bytes() == original


def test_filesystem_safety_refusals_and_missing_paths(tmp_path: Path) -> None:
    src = tmp_path / "input.txt"
    src.write_bytes(b"a\n\nb\n")

    # Missing input -> 3
    code, _ = _run_file(
        tmp_path, "missing.txt", "out.txt", NormalizeOptions(remove_blank_lines=True)
    )
    assert code == ExitCode.INPUT_ERROR

    # Missing output parent -> 3, parent NOT created
    code, _ = _run_file(
        tmp_path,
        "input.txt",
        "no_such_dir/out.txt",
        NormalizeOptions(remove_blank_lines=True),
    )
    assert code == ExitCode.INPUT_ERROR
    assert not (tmp_path / "no_such_dir").exists()

    # Existing output -> 4, preserved
    existing = tmp_path / "existing.txt"
    existing.write_bytes(b"keep me")
    code, _ = _run_file(
        tmp_path,
        "input.txt",
        "existing.txt",
        NormalizeOptions(remove_blank_lines=True),
    )
    assert code == ExitCode.SAFETY_REFUSAL
    assert existing.read_bytes() == b"keep me"

    # Identical input & output -> 4
    code, _ = _run_file(
        tmp_path, "input.txt", "input.txt", NormalizeOptions(remove_blank_lines=True)
    )
    assert code == ExitCode.SAFETY_REFUSAL
    assert src.read_bytes() == b"a\n\nb\n"

    # Case-alias on Windows -> 4
    if os.name == "nt":
        code, _ = _run_file(
            tmp_path,
            "input.txt",
            "INPUT.TXT",
            NormalizeOptions(remove_blank_lines=True),
        )
        assert code == ExitCode.SAFETY_REFUSAL

    # Unsafe spelling (parent escape / reserved name / NUL / drive-relative) -> 4
    for bad in ("../escape.txt", "NUL.txt", "a\x00b.txt"):
        code, _ = _run_file(
            tmp_path, "input.txt", bad, NormalizeOptions(remove_blank_lines=True)
        )
        assert code == ExitCode.SAFETY_REFUSAL

    if os.name == "nt":
        code, _ = _run_file(
            tmp_path,
            "input.txt",
            "C:relative.txt",
            NormalizeOptions(remove_blank_lines=True),
        )
        assert code == ExitCode.SAFETY_REFUSAL

    # Empty path -> 2
    code, _ = _run_file(
        tmp_path, "input.txt", "  ", NormalizeOptions(remove_blank_lines=True)
    )
    assert code == ExitCode.USAGE_ERROR


def test_symlink_and_hardlink_safety(tmp_path: Path) -> None:
    real = tmp_path / "real.txt"
    real.write_bytes(b"hello\n\nworld\n")

    # Hardlink test
    hard = tmp_path / "hard.txt"
    try:
        hard.hardlink_to(real)
    except PermissionError:
        pytest.skip("hard links unavailable")
    code, _ = _run_file(
        tmp_path, "real.txt", "out.txt", NormalizeOptions(remove_blank_lines=True)
    )
    assert code == ExitCode.SAFETY_REFUSAL
    hard.unlink()

    # Symlink test
    sym = tmp_path / "sym.txt"
    try:
        sym.symlink_to(real)
    except OSError:
        pytest.skip("symlinks unavailable")
    code, _ = _run_file(
        tmp_path, "sym.txt", "out.txt", NormalizeOptions(remove_blank_lines=True)
    )
    assert code == ExitCode.SAFETY_REFUSAL
    code, _ = _run_file(
        tmp_path, "real.txt", "sym.txt", NormalizeOptions(remove_blank_lines=True)
    )
    assert code == ExitCode.SAFETY_REFUSAL


def test_dry_run_performs_zero_writes(tmp_path: Path) -> None:
    src = tmp_path / "input.txt"
    src.write_bytes(b"a\n\nb\n")
    out = tmp_path / "preview_out.txt"
    code, rendered = _run_file(
        tmp_path,
        "input.txt",
        "preview_out.txt",
        NormalizeOptions(remove_blank_lines=True, dry_run=True),
    )
    assert code == ExitCode.SUCCESS
    assert not out.exists()
    assert list(tmp_path.iterdir()) == [src]
    assert "[DRY RUN]" in rendered
    assert "PLANNED OUTPUT" in rendered
    assert "No files were created or modified." in rendered


def test_resource_limits_and_failure_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = tmp_path / "big.txt"
    src.write_bytes(b"line\n\n" * 50)

    # input_bytes limit exceeded -> 4
    code, _ = _run_file(
        tmp_path,
        "big.txt",
        "out1.txt",
        NormalizeOptions(remove_blank_lines=True),
        limits=Limits(input_bytes=16),
    )
    assert code == ExitCode.SAFETY_REFUSAL
    assert not (tmp_path / "out1.txt").exists()

    # output_bytes limit exceeded -> 4
    code, _ = _run_file(
        tmp_path,
        "big.txt",
        "out2.txt",
        NormalizeOptions(remove_blank_lines=True),
        limits=Limits(output_bytes=16),
    )
    assert code == ExitCode.SAFETY_REFUSAL
    assert not (tmp_path / "out2.txt").exists()

    # Short write / I/O failure cleans up incomplete output file
    out3 = tmp_path / "out3.txt"

    class _FailWriter(BufferedWriter):
        def write(self, buffer: object, /) -> int:
            super().write(b"part")
            self.flush()
            raise OSError(28, "disk full")

    def _open_fail(fd: int, mode: str) -> BinaryIO:
        return _FailWriter(FileIO(fd, mode))

    monkeypatch.setattr(os, "fdopen", _open_fail)
    code, msg = _run_file(
        tmp_path,
        "big.txt",
        "out3.txt",
        NormalizeOptions(remove_blank_lines=True),
    )
    assert code == ExitCode.INPUT_ERROR
    assert "Failed to write" in msg
    assert not out3.exists()


def test_permission_failures_and_preflight_helpers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = tmp_path / "in.txt"
    src.write_bytes(b"a\n\nb\n")

    assert (
        clean_interactive_path('  "C:\\temp\\my file.txt"  ') == r"C:\temp\my file.txt"
    )
    assert clean_interactive_path("  'rel.txt' ") == "rel.txt"
    assert format_byte_size(512) == "512 B"
    assert format_byte_size(2048) == "2.0 KB"
    assert format_byte_size(2 * 1024 * 1024) == "2.0 MB"

    path_in, err_in = preflight_input_path("in.txt", tmp_path)
    assert path_in == src and err_in is None
    path_missing, err_missing = preflight_input_path("nope.txt", tmp_path)
    assert path_missing is None and err_missing is not None

    path_out, err_out = preflight_output_path("out.txt", "in.txt", tmp_path)
    assert path_out == tmp_path / "out.txt" and err_out is None
    path_same, err_same = preflight_output_path("in.txt", "in.txt", tmp_path)
    assert path_same is None and err_same is not None

    def _deny_access(*args: object, **kwargs: object) -> bool:
        _ = args, kwargs
        return False

    monkeypatch.setattr(os, "access", _deny_access)
    code, msg = _run_file(
        tmp_path, "in.txt", "out.txt", NormalizeOptions(remove_blank_lines=True)
    )
    assert code == ExitCode.INPUT_ERROR
    assert "not writable" in msg


def test_validation_errors_and_shared_command_dispatch(tmp_path: Path) -> None:
    src = tmp_path / "in.txt"
    src.write_bytes(b"x\n\ny\n")

    # No operation selected -> 2
    code, msg = _run_file(tmp_path, "in.txt", "out.txt", NormalizeOptions())
    assert code == ExitCode.USAGE_ERROR
    assert "No normalization operation" in msg

    # Invalid line ending -> 2
    code, msg = _run_file(
        tmp_path,
        "in.txt",
        "out.txt",
        NormalizeOptions(line_ending="mac"),  # type: ignore[arg-type]
    )
    assert code == ExitCode.USAGE_ERROR
    assert "Invalid line ending" in msg

    # Invalid request object rejected by descriptor validation
    reg = compose()
    res, code_exec = execute_command(
        reg,
        "text.normalize",
        "not-a-request",
        cwd=tmp_path,
        root=tmp_path,
        mode=Mode.EXECUTE,
        grants=Grants(effects=frozenset({Effect.READ, Effect.CREATE})),
    )
    assert code_exec == ExitCode.USAGE_ERROR
    assert res.errors

    # Shared execute_command works end-to-end
    req = NormalizeRequest(
        "in.txt", "out_shared.txt", NormalizeOptions(remove_blank_lines=True)
    )
    _, mode, grants = build_normalize_execution(
        "in.txt", "out_shared.txt", req.options, cwd=tmp_path
    )
    res2, code2 = execute_command(
        reg,
        "text.normalize",
        req,
        cwd=tmp_path,
        root=tmp_path,
        mode=mode,
        grants=grants,
    )
    assert code2 == ExitCode.SUCCESS
    assert (tmp_path / "out_shared.txt").read_bytes() == b"x\ny\n"
    assert res2.outputs == (str(tmp_path / "out_shared.txt"),)


def test_safety_edge_cases_and_fault_injection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ustaad.commands import discover_toolkits
    from ustaad.core.contracts import CommandResult
    from ustaad.core.paths import PathFacts
    from ustaad.core.registry import CommandDescriptor, Registry
    from ustaad.utilities.text.normalize import validate_normalize_request

    with pytest.raises(ValueError):
        validate_normalize_request("bad")

    # discover_toolkits handles custom groups not in TOOLKIT_CATALOG
    custom_reg = Registry(
        [
            CommandDescriptor(
                "custom",
                "tool",
                "Custom tool.",
                str,
                lambda d, c: CommandResult(c.command_id),
            )
        ]
    )
    toolkits = discover_toolkits(custom_reg)
    assert toolkits[0].title == "Custom Toolkit"

    src = tmp_path / "in.txt"
    src.write_bytes(b"a\n\nb\n")

    # Protected output path
    protected_target = tmp_path / "prot.txt"
    req_prot = NormalizeRequest(
        "in.txt", "prot.txt", NormalizeOptions(remove_blank_lines=True)
    )
    ctx_prot = ExecutionContext(
        "text.normalize",
        tmp_path,
        tmp_path,
        Mode.EXECUTE,
        Grants(
            frozenset({Effect.READ, Effect.CREATE}), frozenset({src, protected_target})
        ),
        protected=(protected_target,),
    )
    res_prot = run_normalize(req_prot, ctx_prot)
    assert res_prot.errors and res_prot.errors[0].code == ExitCode.SAFETY_REFUSAL

    # PermissionError / OSError on inspect_path for input & output
    def _raise_perm(*args: object, **kwargs: object) -> PathFacts:
        _ = args, kwargs
        raise PermissionError("denied")

    def _raise_oserror(*args: object, **kwargs: object) -> PathFacts:
        _ = args, kwargs
        raise OSError("io")

    with monkeypatch.context() as m:
        m.setattr("ustaad.utilities.text._common.inspect_path", _raise_perm)
        code, _ = _run_file(
            tmp_path, "in.txt", "out.txt", NormalizeOptions(remove_blank_lines=True)
        )
        assert code == ExitCode.INPUT_ERROR
        m.setattr("ustaad.utilities.text._common.inspect_path", _raise_oserror)
        code, _ = _run_file(
            tmp_path, "in.txt", "out.txt", NormalizeOptions(remove_blank_lines=True)
        )
        assert code == ExitCode.INPUT_ERROR

    # Input PermissionError/OSError during read and input modified during read
    orig_open = Path.open

    def _perm_on_open(
        self: Path, mode: str = "r", *args: object, **kwargs: object
    ) -> object:
        if self == src and "b" in mode:
            raise PermissionError("no read")
        return orig_open(self, mode, *args, **kwargs)  # type: ignore[arg-type]

    with monkeypatch.context() as m:
        m.setattr(Path, "open", _perm_on_open)
        code, _ = _run_file(
            tmp_path, "in.txt", "out.txt", NormalizeOptions(remove_blank_lines=True)
        )
        assert code == ExitCode.INPUT_ERROR

    def _os_on_open(
        self: Path, mode: str = "r", *args: object, **kwargs: object
    ) -> object:
        if self == src and "b" in mode:
            raise OSError("read err")
        return orig_open(self, mode, *args, **kwargs)  # type: ignore[arg-type]

    with monkeypatch.context() as m:
        m.setattr(Path, "open", _os_on_open)
        code, _ = _run_file(
            tmp_path, "in.txt", "out.txt", NormalizeOptions(remove_blank_lines=True)
        )
        assert code == ExitCode.INPUT_ERROR

    orig_lstat = Path.lstat
    lstat_calls = 0

    def _changed_after_read(self: Path) -> os.stat_result:
        nonlocal lstat_calls
        if self == src:
            lstat_calls += 1
            if lstat_calls == 2:
                st = orig_lstat(self)
                seq = list(st)
                seq[6] = st.st_size + 5
                return os.stat_result(seq)
        return orig_lstat(self)

    with monkeypatch.context() as m:
        m.setattr(Path, "lstat", _changed_after_read)
        code, msg = _run_file(
            tmp_path, "in.txt", "out.txt", NormalizeOptions(remove_blank_lines=True)
        )
        assert code == ExitCode.SAFETY_REFUSAL
        assert "changed" in msg

    # Missing READ grant during preview refused
    ctx_no_grant = ExecutionContext(
        "text.normalize",
        tmp_path,
        tmp_path,
        Mode.PREVIEW,
        Grants(),
    )
    res_ng = run_normalize(
        NormalizeRequest(
            "in.txt", "out.txt", NormalizeOptions(remove_blank_lines=True, dry_run=True)
        ),
        ctx_no_grant,
    )
    assert res_ng.errors and res_ng.errors[0].code == ExitCode.SAFETY_REFUSAL

    # Interrupt from create_new is propagated cleanly
    def _interrupted_create(*args: object, **kwargs: object) -> CommandResult:
        _ = args, kwargs
        return CommandResult("text.normalize", interrupted=True)

    with monkeypatch.context() as m:
        m.setattr(
            "ustaad.utilities.text._common.create_new",
            _interrupted_create,
        )
        code, msg = _run_file(
            tmp_path, "in.txt", "out_int.txt", NormalizeOptions(remove_blank_lines=True)
        )
        assert code == ExitCode.USER_INTERRUPTED
        assert "interrupted" in msg

    # Output collision detected in dry-run revalidation
    out_race = tmp_path / "race.txt"
    with monkeypatch.context() as m:

        def _race_exists(self: Path) -> bool:
            return self == out_race

        m.setattr(Path, "exists", _race_exists)
        code, _ = _run_file(
            tmp_path,
            "in.txt",
            "race.txt",
            NormalizeOptions(remove_blank_lines=True, dry_run=True),
        )
        assert code == ExitCode.SAFETY_REFUSAL

    # Same object_id detected even with different spelling
    alias_out = tmp_path / "alias.txt"
    with monkeypatch.context() as m:
        orig_inspect = __import__(
            "ustaad.utilities.text._common", fromlist=["inspect_path"]
        ).inspect_path

        def _same_id_inspect(
            root: Path,
            path: Path,
            budget: Budget,
            *,
            missing: bool = False,
            content: bool = False,
        ) -> PathFacts:
            facts = orig_inspect(root, path, budget, missing=missing, content=content)
            if path == alias_out:
                in_facts = orig_inspect(root, src, budget, missing=False, content=False)
                return PathFacts(path, facts.parents, in_facts.object_id)
            return facts

        m.setattr("ustaad.utilities.text._common.inspect_path", _same_id_inspect)
        code, msg = _run_file(
            tmp_path, "in.txt", "alias.txt", NormalizeOptions(remove_blank_lines=True)
        )
        assert code == ExitCode.SAFETY_REFUSAL
        assert "same file" in msg

    # Deadline refusal mapped to limit-exceeded
    budget_expired = Budget(Limits(deadline_ms=1))
    budget_expired.started -= 10
    ctx_exp = ExecutionContext(
        "text.normalize",
        tmp_path,
        tmp_path,
        Mode.EXECUTE,
        Grants(
            frozenset({Effect.READ, Effect.CREATE}),
            frozenset({src, tmp_path / "exp.txt"}),
        ),
        budget_expired,
    )
    res_exp = run_normalize(
        NormalizeRequest(
            "in.txt", "exp.txt", NormalizeOptions(remove_blank_lines=True)
        ),
        ctx_exp,
    )
    assert res_exp.errors and res_exp.errors[0].kind == "limit-exceeded"

    # Output path inspection PermissionError / OSError
    orig_inspect2 = __import__(
        "ustaad.utilities.text._common", fromlist=["inspect_path"]
    ).inspect_path

    def _out_perm(
        root: Path,
        path: Path,
        budget: Budget,
        *,
        missing: bool = False,
        content: bool = False,
    ) -> PathFacts:
        if missing:
            raise PermissionError("out denied")
        return orig_inspect2(root, path, budget, missing=missing, content=content)

    def _out_os(
        root: Path,
        path: Path,
        budget: Budget,
        *,
        missing: bool = False,
        content: bool = False,
    ) -> PathFacts:
        if missing:
            raise OSError("out io")
        return orig_inspect2(root, path, budget, missing=missing, content=content)

    with monkeypatch.context() as m:
        m.setattr("ustaad.utilities.text._common.inspect_path", _out_perm)
        code, _ = _run_file(
            tmp_path, "in.txt", "out.txt", NormalizeOptions(remove_blank_lines=True)
        )
        assert code == ExitCode.INPUT_ERROR
        m.setattr("ustaad.utilities.text._common.inspect_path", _out_os)
        code, _ = _run_file(
            tmp_path, "in.txt", "out.txt", NormalizeOptions(remove_blank_lines=True)
        )
        assert code == ExitCode.INPUT_ERROR
