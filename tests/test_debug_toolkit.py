from __future__ import annotations

# Debug payloads are intentionally dynamic JSON-shaped values.
# pyright: reportIndexIssue=false, reportArgumentType=false, reportGeneralTypeIssues=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportOperatorIssue=false
import base64
from pathlib import Path

from typer.testing import CliRunner

from ustaad.cli import app, compose
from ustaad.core import Effect, Mode
from ustaad.core.contracts import ExecutionContext, Grants
from ustaad.core.limits import Budget
from ustaad.utilities.debug import (
    run_encode,
    run_headers,
    run_jwt,
    run_regex,
    run_url,
)


def _ctx(root: Path, *targets: Path, mode: Mode = Mode.INSPECT) -> ExecutionContext:
    return ExecutionContext(
        "debug.test",
        root,
        root,
        mode,
        Grants(
            frozenset({Effect.READ, Effect.CREATE}), frozenset({root, *targets}), True
        ),
        Budget(),
    )


def test_debug_jwt_is_offline_and_marks_claims_unverified(tmp_path: Path):
    header = (
        base64.urlsafe_b64encode(b'{"alg":"none","typ":"JWT"}').decode().rstrip("=")
    )
    claims = (
        base64.urlsafe_b64encode(b'{"iss":"issuer","token":"secret","exp":1}')
        .decode()
        .rstrip("=")
    )
    data = dict(run_jwt(_ctx(tmp_path), token=f"{header}.{claims}.sig").data)
    assert data["signature_verified"] is False
    assert data["claims_unverified"]["token"] == "[redacted]"


def test_debug_regex_matches_and_terminates_timeout(tmp_path: Path):
    matched = dict(
        run_regex(_ctx(tmp_path), pattern="a+", text="caa", timeout_ms=1_000).data
    )
    assert matched["match_count"] == 1
    timed = run_regex(
        _ctx(tmp_path), pattern="(a+)+$", text="a" * 5_000 + "!", timeout_ms=25
    )
    assert any(f.kind == "regex-timeout" for f in timed.findings)


def test_debug_url_and_headers_redact_sensitive_values(tmp_path: Path):
    url = dict(
        run_url(
            _ctx(tmp_path), url="https://u:p@example.com/?token=secret&x=1&x=2"
        ).data
    )
    assert url["username"] == "[redacted]"
    assert (
        next(item for item in url["query_parameters"] if item[0] == "token")[1]
        == "[redacted]"
    )
    headers = dict(
        run_headers(
            _ctx(tmp_path),
            value="GET / HTTP/1.1\nAuthorization: Bearer secret\nX-X: a\nX-X: b",
        ).data
    )
    assert headers["fields"][0][1] == "[redacted]"
    assert "x-x" in headers["duplicates"]


def test_debug_encode_binary_round_trip_and_cli_registry(tmp_path: Path):
    encoded = dict(run_encode(_ctx(tmp_path), value="\x00\xff", encoding="base64").data)
    assert encoded["text"] == "AMO/"
    decoded = dict(
        run_encode(
            _ctx(tmp_path), value=encoded["text"], encoding="base64", operation="decode"
        ).data
    )
    assert decoded["bytes"] == 3
    assert len(compose().entries) == 115
    result = CliRunner().invoke(app, ["debug", "jwt", "--help"])
    assert result.exit_code == 0
    assert "--stdin" in result.stdout
