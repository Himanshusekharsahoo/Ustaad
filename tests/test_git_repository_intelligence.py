import subprocess
from pathlib import Path

# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownMemberType=false, reportUnknownParameterType=false, reportIndexIssue=false
from ustaad.core import Effect, Mode
from ustaad.core.contracts import ExecutionContext, Grants
from ustaad.core.limits import Budget
from ustaad.utilities.git import (
    run_branches,
    run_large,
    run_overview,
    run_staged,
    run_status,
)


def ctx(root: Path) -> ExecutionContext:
    return ExecutionContext(
        "git.status",
        root,
        root,
        Mode.INSPECT,
        Grants(frozenset({Effect.READ}), frozenset({root}), True),
        Budget(),
    )


def repo(tmp_path: Path) -> Path:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(
        ["git", "-C", str(tmp_path), "config", "user.name", "Test"], check=True
    )
    subprocess.run(
        ["git", "-C", str(tmp_path), "config", "user.email", "test@example.com"],
        check=True,
    )
    (tmp_path / "a.txt").write_text("a", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "a.txt"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-qm", "initial"], check=True)
    return tmp_path


def test_status_structured_counts_and_branch(tmp_path: Path):
    root = repo(tmp_path)
    (root / "a.txt").write_text("b", encoding="utf-8")
    (root / "u.txt").write_text("u", encoding="utf-8")
    data = dict(run_status(ctx(root), str(root)).data)
    assert data["branch"] == "master" or data["branch"] == "main"
    assert data["unstaged"] == 1 and data["untracked"] == 1


def test_overview_and_health(tmp_path: Path):
    root = repo(tmp_path)
    data = dict(run_overview(ctx(root), str(root), health=True).data)
    assert data["head"] and data["commit_count"] == "1" and "health" in data


def test_branches_structured_and_compare(tmp_path: Path):
    root = repo(tmp_path)
    result = run_branches(ctx(root), str(root), compare="HEAD...HEAD")
    data = dict(result.data)
    assert data["branches"] and data["compare"]["commits"] == "0\t0"


def test_staged_and_large_structured(tmp_path: Path):
    root = repo(tmp_path)
    (root / "big.bin").write_bytes(b"x" * 32)
    subprocess.run(["git", "-C", str(root), "add", "big.bin"], check=True)
    staged = dict(run_staged(ctx(root), str(root), review=True, threshold=1).data)
    large = dict(
        run_large(
            ctx(root), str(root), limit=5, minimum=1, extension=".bin", storage=True
        ).data
    )
    assert staged["files"] and large["files"] and "object_database_bytes" in large
