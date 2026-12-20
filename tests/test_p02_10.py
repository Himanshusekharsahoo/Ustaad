import sys
from pathlib import Path
from threading import Timer

import pytest

from ustaad.core import Mode
from ustaad.core.contracts import ExecutionContext
from ustaad.core.limits import Refused
from ustaad.core.process import ProcessSpec, run_allowed


def test_children(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("FAKE_MARKER", "sensitive")
    ctx = ExecutionContext("a", tmp_path, tmp_path, Mode.EXECUTE)

    def command(script: str, timeout: int = 5000) -> ProcessSpec:
        return ProcessSpec(
            Path(sys.executable).resolve(),
            ("-I", "-B", "-c", script, "a & b"),
            tmp_path,
            timeout,
        )

    good = command(
        "import os,sys;assert 'FAKE_MARKER' not in os.environ;print(sys.argv[-1])"
    )
    assert run_allowed(ctx, good, (good,)).stdout.strip() == b"a & b"
    with pytest.raises(Refused):
        run_allowed(ctx, good, ())
    missing = ProcessSpec(tmp_path / "absent.exe", (), tmp_path, 1000)
    assert run_allowed(ctx, missing, (missing,)).code == 5
    for spec, code in [
        (command("raise SystemExit(9)"), 5),
        (command("import time;time.sleep(3)", 50), 5),
        (command("import sys;sys.stderr.write('x'*1200000)"), 4),
    ]:
        assert run_allowed(ctx, spec, (spec,)).code == code
    sleep = command("import time;time.sleep(5)")
    timer = Timer(0.25, ctx.budget.cancel.set)
    timer.start()
    assert run_allowed(ctx, sleep, (sleep,)).code == 130
    timer.join()


@pytest.mark.parametrize(
    "script,timeout", [("pass", 5000), ("import time;time.sleep(2)", 50)]
)
def test_reap_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: str, timeout: int
):
    """Inject an unconfirmed wait only after the real child is reaped."""
    import subprocess

    ctx = ExecutionContext("fixture", tmp_path, tmp_path, Mode.EXECUTE)
    spec = ProcessSpec(
        Path(sys.executable).resolve(), ("-I", "-B", "-c", script), tmp_path, timeout
    )
    wait = subprocess.Popen[bytes].wait

    def stalled(proc: subprocess.Popen[bytes], timeout: float | None = None) -> int:
        wait(proc, timeout=timeout)
        raise subprocess.TimeoutExpired("fixture", 2)

    monkeypatch.setattr(subprocess.Popen, "wait", stalled)
    result = run_allowed(ctx, spec, (spec,))
    assert result.code == 5 and result.returncode is not None and not result.stdout


def test_both_pipes_and_wrappers(tmp_path: Path):
    ctx = ExecutionContext("test", tmp_path, tmp_path, Mode.EXECUTE)

    def child(data: str) -> ProcessSpec:
        return ProcessSpec(
            Path(sys.executable).resolve(), ("-B", "-I", "-c", data), tmp_path, 7000
        )

    for suffix in [".bat", ".CMD"]:
        wrapper = ProcessSpec(tmp_path / ("tool" + suffix), (), tmp_path, 1000)
        with pytest.raises(Refused):
            run_allowed(ctx, wrapper, (wrapper,))
    flood = child(
        "import os\nfor i in range(200):\n"
        " os.write(1,b'x'*4096)\n os.write(2,b'y'*4096)"
    )
    result = run_allowed(ctx, flood, (flood,))
    assert result.code == 4 and result.returncode is not None and not result.stdout
    secret = child("import sys;sys.stderr.write('SYNTHETIC');sys.exit(2)")
    failure = run_allowed(
        ExecutionContext("test", tmp_path, tmp_path, Mode.EXECUTE), secret, (secret,)
    )
    assert failure.code == 5 and "SYNTHETIC" not in repr(failure) + repr(secret)


def test_cancel_before_launch(tmp_path: Path):
    ctx = ExecutionContext("test", tmp_path, tmp_path, Mode.EXECUTE)
    job = ProcessSpec(
        Path(sys.executable).resolve(), ("-I", "-c", "raise SystemExit"), tmp_path, 1000
    )
    ctx.budget.cancel.set()
    with pytest.raises(KeyboardInterrupt):
        run_allowed(ctx, job, (job,))
