import json
import socket
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from ustaad import cli
from ustaad.utilities import api

SEND = httpx.Client.send
URL = "http://localhost"


@pytest.fixture(autouse=True)
def offline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    root = tmp_path.resolve()
    monkeypatch.chdir(root)
    monkeypatch.setattr(cli, "locations", lambda: (root / "config", root / "state"))
    calls: list[str] = []

    def blocked(*args: object, **kwargs: object) -> None:
        calls.append("attempt")
        raise AssertionError("unexpected network or worker")

    monkeypatch.setattr(socket, "getaddrinfo", blocked)
    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(httpx.Client, "send", blocked)
    monkeypatch.setattr(api, "ThreadPoolExecutor", blocked)
    yield
    assert not calls


@pytest.mark.parametrize(
    "command", ["request", "health", "benchmark", "test", "compare", "validate"]
)
@pytest.mark.parametrize("fmt", ["human", "json"])
def test_plan(command: str, fmt: str) -> None:
    secret = "CANARY_X"
    url = URL + "?token=" + secret
    args = [command, url]
    if command == "test":
        case = {
            "request": {"url": url, "json": {"value": secret}},
            "assert": {"status": 200},
        }
        Path("cases.json").write_text(json.dumps([case, case]))
        args = [command, "cases.json"]
    elif command == "health":
        args += [
            "--endpoint",
            URL + "/b",
            "--expected-status",
            "204",
            "--assert-json",
            '{"json":{"ok":true}}',
            "--timeout",
            "2",
        ]
    elif command == "request":
        args += [
            "--bearer",
            secret,
            "--header",
            "X-Api-Key: " + secret,
            "--body",
            secret,
        ]
    elif command == "benchmark":
        args += [
            "--count",
            "100",
            "--concurrency",
            "4",
            "--method",
            "HEAD",
            "--timeout",
            "30",
        ]
    elif command == "compare":
        args += ["--other", URL + "/b"]
    else:
        args += ["--schema", '{"type":"object"}']
    r = CliRunner().invoke(cli.app, ["api", *args, "--preview", "--format", fmt])
    assert r.exit_code == 0 and not r.stderr
    assert secret not in r.output
    assert "transport-failure" not in r.output and "throughput" not in r.output
    if fmt == "human":
        assert "planned" in r.stdout.lower()
        return
    j = json.loads(r.stdout)
    assert j["status"] == "preview" and j["exit_code"] == 0
    assert not j["findings"] and not j["results"]
    data = j["data"]
    assert data["network_performed"] is False and data["planned"]
    assert not set(data).intersection(
        {
            "passed",
            "failed",
            "valid",
            "differences",
            "p95_ms",
            "requests",
            "success_rate",
            "failures",
        }
    )
    if command == "health":
        assert len(data["checks"]) == 2
        assert all("status" not in check for check in data["checks"])
        assert data["expected_status"] == 204 and data["timeout"] == 2
    if command == "test":
        assert len(data["cases"]) == 2
        assert all("passed" not in item for item in data["cases"])
    if command == "benchmark":
        assert data["planned_requests"] == 100 and data["concurrency"] == 4
        assert data["method"] == "HEAD" and data["timeout"] == 30


@pytest.mark.parametrize(
    "args,code",
    [
        ("request http://localhost", 4),
        ("request http://localhost --preview --method POST", 4),
        ("request http://localhost --preview --query bad", 2),
        ("request http://localhost --preview --body a --json-body {}", 2),
        ("health https://example.invalid --preview", 4),
        ("health http://localhost --preview --assert-json bad", 2),
        ("benchmark http://localhost --preview --method POST", 4),
        ("benchmark http://localhost --preview --count 101", 2),
        ("benchmark http://localhost --preview --concurrency 0", 2),
        ("benchmark http://localhost --preview --timeout 31", 2),
        ("benchmark http://localhost --preview --timeout 0.1 --count 1", 0),
        ("test bad.json --preview", 3),
        ("validate bad.json --schema-file missing", 3),
    ],
)
def test_controls(args: str, code: int) -> None:
    Path("bad.json").write_text("[{}]")
    r = CliRunner().invoke(cli.app, ["api", *args.split(), "--format", "json"])
    assert r.exit_code == code
    if r.stdout:
        assert json.loads(r.stdout)["exit_code"] == code


def test_local_json() -> None:
    p = Path("café file.json")
    p.write_text('{"token":"CANARY_X","a":1}')
    Path("other").write_text('{"a":2}')
    runner = CliRunner()
    r = runner.invoke(
        cli.app, ["api", "compare", str(p), "--other", "other", "--format", "json"]
    )
    assert r.exit_code == 0 and "CANARY_X" not in r.output
    assert json.loads(r.stdout)["data"]["differences"]
    Path("schema").write_text('{"required":["missing"]}')
    r = runner.invoke(
        cli.app,
        ["api", "validate", str(p), "--schema-file", "schema", "--format", "json"],
    )
    assert r.exit_code == 1 and "CANARY_X" not in r.output
    assert not json.loads(r.stdout)["data"]["valid"]


@pytest.mark.parametrize(
    ("path", "expected", "kind"),
    [
        ("ok", 0, "available"),
        ("wrong", 1, "assertion-failure"),
        ("bad", 1, "assertion-failure"),
        ("timeout", 5, "timeout"),
        ("offline", 5, "transport-failure"),
        ("mixed", 6, "timeout"),
    ],
)
def test_mock_health(
    monkeypatch: pytest.MonkeyPatch, path: str, expected: int, kind: str
) -> None:
    calls: list[str] = []

    def handle(req: httpx.Request) -> httpx.Response:
        calls.append(req.url.path)
        if req.url.path in {"/timeout", "/mixed"}:
            raise httpx.ReadTimeout("CANARY_X")
        if path == "offline":
            raise httpx.ConnectError("CANARY_X")
        return httpx.Response(
            302 if path == "wrong" else 200,
            json={"ok": path != "bad"},
            headers={"Location": "https://other.invalid/"},
        )

    monkeypatch.setattr(httpx.Client, "send", SEND)
    original = httpx.Client

    def client(
        *, trust_env: bool, follow_redirects: bool, timeout: httpx.Timeout
    ) -> httpx.Client:
        assert not trust_env and not follow_redirects
        return original(
            transport=httpx.MockTransport(handle), timeout=timeout, trust_env=False
        )

    monkeypatch.setattr(httpx, "Client", client)
    extra = ["--endpoint", URL + "/ok"] if path == "mixed" else []
    r = CliRunner().invoke(
        cli.app,
        [
            "api",
            "health",
            URL + "/" + path,
            *extra,
            "--network",
            "--expected-status",
            "200",
            "--assert-json",
            '{"json":{"ok":true}}',
            "--format",
            "json",
        ],
    )
    assert calls == ["/" + path] + (["/ok"] if extra else [])
    assert r.exit_code == expected and "CANARY_X" not in r.output
    result = json.loads(r.stdout)
    assert result["exit_code"] == expected
    check = result["data"]["checks"][0]
    assert check["response"].get("transport_error", check["status"]) == kind


@pytest.mark.parametrize(
    "schema,code",
    [
        ('{"type":"object"}', 0),
        ('{"type":"wrong"}', 2),
        ('{"$ref":"https://example.invalid"}', 4),
        ('{"$dynamicRef":"other.json"}', 4),
    ],
)
def test_local_schema(schema: str, code: int) -> None:
    p = Path("Sample.json")
    p.write_text('{"ok":true}')
    name = p.name.lower() if Path(p.name.lower()).exists() else p.name
    r = CliRunner().invoke(
        cli.app, ["api", "validate", name, "--schema", schema, "--format", "json"]
    )
    assert r.exit_code == code and json.loads(r.stdout)["exit_code"] == code
    assert p.read_text() == '{"ok":true}'


def test_authorized_preview() -> None:
    r = CliRunner().invoke(
        cli.app,
        [
            "api",
            "request",
            "https://example.invalid",
            "--allow-host",
            "example.invalid",
            "--network",
            "--preview",
            "--method",
            "POST",
            "--confirm",
            "--basic-user",
            "user",
            "--basic-password",
            "CANARY_X",
            "--format",
            "json",
        ],
    )
    assert r.exit_code == 0 and "CANARY_X" not in r.output
    assert json.loads(r.stdout)["data"]["response"]["method"] == "POST"


def test_local_data_cannot_impersonate_transport() -> None:
    p = Path("capture.json")
    p.write_text(
        json.dumps(
            {"body_json": {"a": 1}, "planned": True, "transport_error": "CANARY_X"}
        )
    )
    for flags in ([], ["--preview"]):
        r = CliRunner().invoke(
            cli.app,
            ["api", "validate", p.name, "--schema", "{}", *flags, "--format", "json"],
        )
        assert r.exit_code == 0 and "CANARY_X" not in r.output
        data = json.loads(r.stdout)["data"]
        if flags:
            assert data["targets"] == []
        else:
            assert data["valid"] and not data["response"]["network_performed"]


@pytest.mark.parametrize(
    "name,code", [("large", 4), (".git/config", 4), ("bad", 3), ("equal", 0)]
)
def test_local_limits(name: str, code: int) -> None:
    p = Path(name)
    p.parent.mkdir(exist_ok=True)
    p.write_bytes(
        {"large": b" " * (api.MAX_BODY_BYTES + 1), "bad": b"{"}.get(name, b"{}")
    )
    Path("other").write_bytes(b"{}")
    r = CliRunner().invoke(
        cli.app, ["api", "compare", name, "--other", "other", "--format", "json"]
    )
    assert r.exit_code == code
    result = json.loads(r.stdout)
    assert result["exit_code"] == code
    if code == 0:
        assert result["data"]["differences"] == []


def test_case_host_scope() -> None:
    Path("cases").write_text(
        json.dumps(
            [{"request": {"url": url}} for url in [URL, "https://other.invalid"]]
        )
    )
    r = CliRunner().invoke(
        cli.app, ["api", "test", "cases", "--preview", "--format", "json"]
    )
    assert r.exit_code == 4 and json.loads(r.stdout)["status"] == "refused"
