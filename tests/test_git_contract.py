import json
import os
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from ustaad.cli import app


@pytest.fixture
def tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    p = tmp_path.resolve()
    assert not any((x / ".git").exists() for x in (p, *p.parents))
    monkeypatch.chdir(p)

    def git(*args: str) -> None:
        subprocess.run(
            [
                "git",
                "-c",
                "core.hooksPath=" + os.devnull,
                "-c",
                "commit.gpgSign=false",
                *args,
            ],
            check=True,
            env={
                "PATH": os.environ["PATH"],
                "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
                "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_ALLOW_PROTOCOL": "",
                "GIT_AUTHOR_NAME": "Fixture",
                "GIT_AUTHOR_EMAIL": "test@example.invalid",
                "GIT_COMMITTER_NAME": "Fixture",
                "GIT_COMMITTER_EMAIL": "test@example.invalid",
            },
        )

    git("init", "-q", "-b", "main")
    (p / "old.bin").write_bytes(b"x" * 51)
    (p / "same.bin").write_bytes(b"x" * 51)
    (p / "a.txt").write_bytes(b"hello\n")
    git("add", ".")
    git("commit", "-qm", "first")
    git("branch", "older")
    (p / "old.bin").unlink()
    (p / "same.bin").write_bytes(b"y")
    git("add", ".")
    git("commit", "-qm", "second", "--author=Second <two@example.invalid>")
    (p / "a.txt").rename(p / "new file.txt")
    (p / "stage").write_bytes(b"s" * 32)
    git("add", ".")
    (p / "stage").write_bytes(b"s")
    return p


@pytest.mark.parametrize(
    ("args", "field", "expected"),
    [
        ("large --history --minimum 50", "files", 2),
        ("staged --threshold 32", "warnings", 1),
        ("status", "staged", 2),
        ("history", "commits", 2),
        ("contributors --limit 1", "contributors", 1),
        ("branches --stale", "stale_evaluated", True),
        ("overview", "commit_count", "2"),
        ("stats --group month", "additions", 4),
    ],
)
def test_git_contract(tree: Path, args: str, field: str, expected: object) -> None:
    def snapshot() -> dict[Path, bytes]:
        return {p: p.read_bytes() for p in tree.rglob("*") if p.is_file()}

    before = snapshot()
    result = CliRunner().invoke(app, ["git", *args.split(), "--format", "json"])
    assert snapshot() == before
    assert result.exit_code == 0
    data = json.loads(result.stdout)["data"]
    value = data[field]
    assert (len(data[field]) if isinstance(value, list) else value) == expected
    if field == "files":
        assert {item["path"] for item in data["files"]} == {"old.bin", "same.bin"}
        assert all(item["bytes"] == 51 for item in data["files"])
    if field == "staged":
        assert data["unstaged"] == 1


@pytest.mark.parametrize(
    ("args", "code"),
    [
        ("history --revision absent", 3),
        ("branches --compare bad", 2),
        ("history --blame stage", 0),
        ("status --health", 0),
        ("status .git", 4),
        ("status absent", 3),
    ],
)
def test_options(tree: Path, args: str, code: int) -> None:
    r = CliRunner().invoke(app, ["git", *args.split(), "--format", "json"])
    assert r.exit_code == code
    j = json.loads(r.stdout)
    assert j["exit_code"] == code
    if "blame" in args:
        assert len(j["data"]["blame"][0]["hash"]) == 40
    if "health" in args:
        assert j["warnings"]


def test_stats_rejects_invalid_group(tree: Path) -> None:
    result = CliRunner().invoke(
        app, ["git", "stats", "--group", "invalid", "--format", "json"]
    )
    assert result.exit_code == 2
    assert "day, month" in result.output


@pytest.mark.parametrize(
    "cmd",
    [
        "status",
        "overview",
        "history",
        "contributors",
        "stats",
        "large",
        "branches",
        "staged",
    ],
)
def test_unborn(tree: Path, cmd: str, monkeypatch: pytest.MonkeyPatch) -> None:
    # Use an independent, empty sibling.
    empty = tree.parent / (tree.name + "-empty")
    empty.mkdir()
    monkeypatch.chdir(empty)
    subprocess.run(
        ["git", "init", "-q", "-b", "main", "--template="],
        env={
            "PATH": os.environ["PATH"],
            "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
        },
        check=True,
    )
    r = CliRunner().invoke(app, ["git", cmd, "--format", "json"])
    assert r.exit_code == 0
    if cmd == "status":
        assert json.loads(r.stdout)["data"]["branch"] == "main"


def native(*args: str, age: int = 0, stream: bytes = b"") -> str:
    stamp = f"{1800000000 - age * 86400} +0000"
    return (
        subprocess.check_output(
            ["git", *args],
            input=stream,
            timeout=20,
            env={
                "PATH": os.environ["PATH"],
                "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
                "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_ALLOW_PROTOCOL": "",
                "GIT_TERMINAL_PROMPT": "0",
                "GIT_AUTHOR_NAME": "Fixture",
                "GIT_AUTHOR_EMAIL": "test@example.invalid",
                "GIT_COMMITTER_NAME": "Fixture",
                "GIT_COMMITTER_EMAIL": "test@example.invalid",
                "GIT_AUTHOR_DATE": stamp,
                "GIT_COMMITTER_DATE": stamp,
                "GIT_CONFIG_COUNT": "2",
                "GIT_CONFIG_KEY_0": "core.hooksPath",
                "GIT_CONFIG_VALUE_0": os.devnull,
                "GIT_CONFIG_KEY_1": "commit.gpgSign",
                "GIT_CONFIG_VALUE_1": "false",
            },
        )
        .decode()
        .strip()
    )


def test_ages(tree: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from ustaad.utilities import git

    monkeypatch.setattr(git, "_now", lambda: 1800000000, raising=False)
    native("commit", "-qm", "base", age=200)
    for age in (0, 1, 30, 60, 89, 90, 91, 181, -1):
        native("switch", "-qc", f"age{age}", "main")
        native("commit", "--allow-empty", "-qm", "dated", age=age)
    native("switch", "-q", "main")
    native("merge", "--no-ff", "-qm", "merge", "age90", age=190)
    native("branch", "--set-upstream-to=main", "age1")
    for args, expected in [
        ([], {"age90", "age91", "age181"}),
        (
            ["--stale-days", "30"],
            {"age30", "age60", "age89", "age90", "age91", "age181"},
        ),
    ]:
        r = CliRunner().invoke(
            app, ["git", "branches", "--stale", *args, "--format", "json"]
        )
        assert r.exit_code == 0
        data = json.loads(r.stdout)["data"]
        assert set(data["stale_candidates"]) == expected
        assert any(b["current"] and b["inactive"] for b in data["branches"])
    native("switch", "--detach", "-q")
    for cmd in (
        "status",
        "overview",
        "history",
        "branches",
        "staged",
        "large --history",
        "contributors",
        "stats",
    ):
        r = CliRunner().invoke(app, ["git", *cmd.split(), "--format", "json"])
        assert r.exit_code == 0
        data = json.loads(r.stdout)["data"]
        if cmd == "status":
            assert data["branch"] is None
        if cmd == "branches":
            assert not any(b["current"] for b in data["branches"])
        if cmd == "large --history":
            assert data["commits_inspected"] == 5


@pytest.mark.parametrize("depth", [1, 64, 65, 1000])
def test_depth(tree: Path, depth: int) -> None:
    stream = b"".join(
        (
            "commit refs/heads/bulk\ncommitter Fixture <a@example.invalid> "
            f"{1600000000 + i} +0000\ndata 1\nx\nM 100644 inline file\ndata 1\nx\n\n"
        ).encode()
        for i in range(depth)
    )
    native("fast-import", "--quiet", stream=stream)
    native("commit", "-qam", "clean")
    native("switch", "-q", "bulk")
    for args, n in [([], 64), (["--history-limit", "1000"], 1000)]:
        r = CliRunner().invoke(
            app,
            [
                "git",
                "large",
                "--history",
                *args,
                "--minimum",
                "1",
                "--limit",
                "0",
                "--format",
                "json",
            ],
        )
        assert r.exit_code == 0
        data = json.loads(r.stdout)["data"]
        assert data["commits_inspected"] == min(n, depth)
        assert data["complete"] == (depth <= n)
        assert data["truncated"] and not data["files"]


@pytest.mark.parametrize(
    "args",
    [
        "branches --stale-days 90",
        "branches --stale --stale-days 0",
        "branches --stale --stale-days -1",
        "branches --stale --stale-days x",
        "large --history-limit 64",
        "large --history --history-limit 1001",
        "large --history --history-limit 0",
    ],
)
def test_rejected(args: str) -> None:
    assert CliRunner().invoke(app, ["git", *args.split()]).exit_code == 2


@pytest.mark.parametrize(
    "fault",
    ["missing", "startup", "nonzero", "malformed", "timeout", "cancel", "output"],
)
def test_process(tree: Path, monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
    import io
    from unittest.mock import MagicMock

    from ustaad.utilities import git

    proc = MagicMock()
    proc.__enter__.return_value = proc
    proc.stdout = io.BytesIO(b"x" * 1100000 if fault == "output" else b"\xff")
    proc.returncode = 128 if fault == "nonzero" else 0
    proc.poll.return_value = None if fault in {"timeout", "cancel"} else 0
    if fault in {"timeout", "cancel"}:
        proc.wait.side_effect = KeyboardInterrupt if fault == "cancel" else TimeoutError
    if fault == "missing":
        monkeypatch.setattr(git.shutil, "which", MagicMock(return_value=None))
    monkeypatch.setattr(
        subprocess,
        "Popen",
        MagicMock(
            return_value=proc,
            side_effect=FileNotFoundError if fault == "startup" else None,
        ),
    )
    for fmt in ["json", "human"]:
        proc.stdout.seek(0)
        r = CliRunner().invoke(app, ["git", "status", "--format", fmt])
        assert r.exit_code == {"cancel": 130, "output": 4}.get(fault, 5)
        if fmt == "json":
            assert json.loads(r.stdout)["exit_code"] == r.exit_code
        if fault in {"timeout", "cancel"}:
            assert proc.kill.called


@pytest.mark.parametrize("fault", ["budget", "missing", "malformed"])
def test_incomplete_tree(
    tree: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    from ustaad.core.contracts import ExecutionContext
    from ustaad.core.limits import Refused
    from ustaad.utilities import git

    calls = 0

    def query(
        ctx: ExecutionContext, root: Path, *args: str, optional: bool = False
    ) -> str:
        nonlocal calls
        if args[0] == "ls-tree":
            calls += 1
            if calls == 2:
                if fault == "budget":
                    raise Refused("child_bytes")
                if fault == "missing":
                    raise OSError("missing")
                return "invalid"
        assert root == tree
        return native(*args)

    monkeypatch.setattr(git, "_query", query)
    r = CliRunner().invoke(
        app, ["git", "large", "--history", "--minimum", "1", "--format", "json"]
    )
    assert r.exit_code == 6
    data = json.loads(r.stdout)["data"]
    assert data["commits_inspected"] == 1 and not data["complete"]
    assert data["execution_limit"] == (fault == "budget")
