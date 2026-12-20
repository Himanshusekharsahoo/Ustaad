"""Run only exact, composition-reviewed offline leaf jobs. No descendant sandbox."""

import os
import subprocess
import threading
from dataclasses import dataclass, field
from pathlib import Path
from time import monotonic
from typing import BinaryIO

from . import IssueKind as Code
from . import Mode
from .limits import Budget, Refused
from .policy import ExecutionContext
from .protection import redact


@dataclass(frozen=True)
class ProcessSpec:
    executable: Path
    args: tuple[str, ...] = field(repr=False)
    cwd: Path
    timeout_ms: int


@dataclass(frozen=True)
class ProcessOutcome:
    code: Code
    returncode: int | None
    diagnostic: str
    stdout: bytes = field(default=b"", repr=False)


def run_allowed(
    ctx: ExecutionContext, spec: ProcessSpec, reviewed: tuple[ProcessSpec, ...]
) -> ProcessOutcome:
    """Only trusted composition may provide reviewed exact argv and cwd tuples."""
    b = ctx.budget
    exe = spec.executable
    if (
        spec not in reviewed
        or ctx.mode != Mode.EXECUTE
        or not exe.is_absolute()
        or exe.suffix.lower() in (".bat", ".cmd")
        or exe.drive.startswith("\\")
        or not spec.cwd.is_relative_to(ctx.root)
        or spec.cwd.resolve() != spec.cwd
        or not 0 < spec.timeout_ms <= b.limits.deadline_ms
        or exe.is_symlink()
    ):
        raise Refused("child policy")
    b.checkpoint()
    env = {"LANG": "C", "HOME": str(spec.cwd)}
    if os.name == "nt":
        env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
    try:
        proc = subprocess.Popen(
            [str(exe), *spec.args],
            shell=False,
            bufsize=0,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=spec.cwd,
            env=env,
        )
    except OSError:
        return ProcessOutcome(Code.EXTERNAL_FAILURE, None, "launch")
    stop = threading.Event()
    output = bytearray()
    lock = threading.Lock()

    def drain(pipe: BinaryIO, keep: bool, budget: Budget) -> None:
        try:
            with pipe:
                while data := pipe.read(8192):
                    with lock:
                        budget.charge("child_bytes", len(data))
                        if keep:
                            output.extend(data)
        except (OSError, Refused, KeyboardInterrupt):
            stop.set()

    assert proc.stdout and proc.stderr
    threads = [
        threading.Thread(target=drain, args=(pipe, keep, b), daemon=True)
        for pipe, keep in ((proc.stdout, True), (proc.stderr, False))
    ]
    deadline = monotonic() + spec.timeout_ms / 1000
    code = Code.SUCCESS
    try:
        for worker in threads:
            worker.start()
        while proc.poll() is None:
            b.checkpoint()
            if stop.wait(0.01):
                raise Refused("output")
            if monotonic() >= deadline:
                code = Code.EXTERNAL_FAILURE
                break
    except KeyboardInterrupt:
        code = Code.USER_INTERRUPTED
    except Refused:
        code = Code.SAFETY_REFUSAL
    finally:
        if proc.poll() is None:
            proc.kill()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            if not code:
                code = Code.EXTERNAL_FAILURE
        for worker in threads:
            if worker.is_alive():
                worker.join(timeout=1)
    if b.cancel.is_set():
        code = Code.USER_INTERRUPTED
    elif stop.is_set() or any(t.is_alive() for t in threads):
        code = Code.SAFETY_REFUSAL
    elif proc.returncode and not code:
        code = Code.EXTERNAL_FAILURE
    return ProcessOutcome(
        code,
        proc.returncode,
        redact("status", code.name),
        bytes(output) if not code else b"",
    )
