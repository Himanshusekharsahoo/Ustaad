"""Bounded, explicitly authorized API inspection and testing."""

# Network responses and test documents are intentionally redacted JSON-shaped data.
# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false, reportArgumentType=false, reportUnknownMemberType=false, reportAttributeAccessIssue=false, reportGeneralTypeIssues=false, reportIndexIssue=false, reportOperatorIssue=false
from __future__ import annotations

import base64
import ipaddress
import json
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx
from jsonschema import Draft202012Validator, validators
from jsonschema.exceptions import SchemaError

from ustaad.core import Effect
from ustaad.core.contracts import (
    Cause,
    CommandResult,
    ExecutionContext,
    Finding,
    Outcome,
)
from ustaad.core.limits import Refused
from ustaad.core.policy import Plan, authorize
from ustaad.core.protection import sanitize_diagnostic_text
from ustaad.core.traversal import (
    TraversalFailure,
    read_traversed_file_bounded,
    traverse_read_only,
)
from ustaad.exit_codes import ExitCode

MAX_BODY_BYTES = 1_048_576
MAX_REQUEST_BYTES = 1_048_576
MAX_TEST_CASES = 100
MAX_BENCHMARK_REQUESTS = 100
MAX_CONCURRENCY = 4
MAX_TIMEOUT_SECONDS = 30.0
MAX_JSON_DEPTH = 20
SENSITIVE_NAMES = {
    "authorization",
    "proxy-authorization",
    "cookie",
    "set-cookie",
    "x-api-key",
    "api-key",
    "password",
    "passwd",
    "secret",
    "token",
    "access-token",
    "refresh-token",
    "client-secret",
}


class ApiFailure(Exception):
    def __init__(self, code: ExitCode, kind: str, message: str) -> None:
        super().__init__(kind)
        self.code = code
        self.kind = kind
        self.message = message


def _safe(value: object, ctx: ExecutionContext, max_chars: int = 512) -> str:
    return sanitize_diagnostic_text(value, ctx.diagnostics, max_chars=max_chars)


def _failure(ctx: ExecutionContext, failure: ApiFailure) -> CommandResult:
    return CommandResult(
        ctx.command_id,
        errors=(Cause(0, 0, failure.code, failure.kind),),
        message=failure.message,
    )


def _url(value: str, allow_hosts: tuple[str, ...]) -> tuple[str, str, str]:
    try:
        parsed = urlsplit(value)
        _ = parsed.port
    except ValueError:
        raise ApiFailure(
            ExitCode.SAFETY_REFUSAL, "invalid-url", "URL could not be parsed safely."
        ) from None
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        raise ApiFailure(
            ExitCode.SAFETY_REFUSAL,
            "unsafe-url",
            "Only HTTP and HTTPS URLs with a host are allowed.",
        )
    if parsed.username is not None or parsed.password is not None:
        raise ApiFailure(
            ExitCode.SAFETY_REFUSAL,
            "embedded-credentials",
            "Embedded URL credentials are not allowed.",
        )
    host = parsed.hostname.casefold()
    try:
        is_loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        is_loopback = host in {"localhost", "localhost.localdomain"}
    allowed = {item.casefold().strip("[]") for item in allow_hosts if item.strip()}
    if not is_loopback and host not in allowed:
        raise ApiFailure(
            ExitCode.SAFETY_REFUSAL,
            "unauthorized-destination",
            "Network destination is not explicitly authorized.",
        )
    safe_query = []
    for key, item in parse_qsl(parsed.query, keep_blank_values=True):
        safe_query.append((key, "[redacted]" if _sensitive(key) else item))
    safe = urlunsplit(
        (parsed.scheme.lower(), parsed.netloc, parsed.path, urlencode(safe_query), "")
    )
    return value, safe, host


def _sensitive(name: str) -> bool:
    lowered = name.casefold().replace("_", "-")
    return lowered in SENSITIVE_NAMES or any(
        part in lowered for part in ("token", "secret", "password", "credential")
    )


def _headers(raw: object, ctx: ExecutionContext) -> dict[str, str]:
    values: list[object]
    if isinstance(raw, (list, tuple)):
        values = list(raw)
    elif raw is None:
        values = []
    else:
        values = [raw]
    result: dict[str, str] = {}
    for item in values:
        if not isinstance(item, str) or ":" not in item:
            raise ApiFailure(
                ExitCode.USAGE_ERROR,
                "invalid-header",
                "Headers must use 'Name: value' syntax.",
            )
        name, value = item.split(":", 1)
        name, value = name.strip(), value.strip()
        if not name or "\r" in value or "\n" in value or ":" in name:
            raise ApiFailure(
                ExitCode.SAFETY_REFUSAL, "unsafe-header", "Header syntax is unsafe."
            )
        result[name] = value
    return result


def _read_file(ctx: ExecutionContext, target: str, max_bytes: int) -> bytes:
    try:
        traversal = traverse_read_only(target, ctx, require_directory=False)
        if not traversal.entries or traversal.entries[0].is_dir:
            raise ApiFailure(
                ExitCode.USAGE_ERROR,
                "file-required",
                "Authorized file input is required.",
            )
        return read_traversed_file_bounded(
            traversal.entries[0], ctx, max_file_bytes=max_bytes
        )
    except ApiFailure:
        raise
    except TraversalFailure as failure:
        raise ApiFailure(
            failure.code, failure.kind, "File input could not be accessed."
        ) from None
    except (OSError, Refused):
        raise ApiFailure(
            ExitCode.SAFETY_REFUSAL,
            "file-input-unavailable",
            "Authorized file input could not be read safely.",
        ) from None


def _request_body(
    ctx: ExecutionContext,
    *,
    body: str | None,
    json_body: str | None,
    body_file: str | None,
) -> tuple[bytes | None, dict[str, str]]:
    supplied = sum(value is not None for value in (body, json_body, body_file))
    if supplied > 1:
        raise ApiFailure(
            ExitCode.USAGE_ERROR,
            "multiple-bodies",
            "Specify only one request body input.",
        )
    if body_file is not None:
        raw = _read_file(ctx, body_file, MAX_REQUEST_BYTES)
        return raw, {}
    if json_body is not None:
        try:
            parsed = json.loads(json_body)
        except (TypeError, ValueError):
            raise ApiFailure(
                ExitCode.USAGE_ERROR,
                "invalid-json-body",
                "JSON request body is malformed.",
            ) from None
        raw = json.dumps(parsed, ensure_ascii=False, separators=(",", ":")).encode(
            "utf-8"
        )
        if len(raw) > MAX_REQUEST_BYTES:
            raise ApiFailure(
                ExitCode.SAFETY_REFUSAL,
                "request-limit",
                "Request body exceeds the bounded size limit.",
            )
        return raw, {"Content-Type": "application/json"}
    if body is not None:
        raw = body.encode("utf-8")
        if len(raw) > MAX_REQUEST_BYTES:
            raise ApiFailure(
                ExitCode.SAFETY_REFUSAL,
                "request-limit",
                "Request body exceeds the bounded size limit.",
            )
        return raw, {}
    return None, {}


def _redact_json(value: object, depth: int = 0) -> object:
    if depth > MAX_JSON_DEPTH:
        return "[depth-limited]"
    if isinstance(value, dict):
        return {
            str(key): "[redacted]"
            if _sensitive(str(key))
            else _redact_json(item, depth + 1)
            for key, item in list(value.items())[:500]
        }
    if isinstance(value, list):
        return [_redact_json(item, depth + 1) for item in value[:500]]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return "[omitted]"


def _redact_headers(values: httpx.Headers | dict[str, str]) -> dict[str, str]:
    return {
        str(name): "[redacted]" if _sensitive(str(name)) else str(value)[:512]
        for name, value in list(values.items())[:200]
    }


def _body_view(raw: bytes, headers: dict[str, str]) -> tuple[object, object]:
    content_type = next(
        (value for name, value in headers.items() if name.casefold() == "content-type"),
        "",
    )
    if "json" in content_type.casefold():
        try:
            parsed = json.loads(raw.decode("utf-8"))
            redacted = _redact_json(parsed)
            return redacted, redacted
        except (UnicodeDecodeError, ValueError):
            pass
    try:
        text = raw.decode("utf-8")
        safe = sanitize_diagnostic_text(text, max_chars=4096)
        return safe, None
    except UnicodeDecodeError:
        return "[binary body omitted]", None


def _http_call(
    ctx: ExecutionContext,
    *,
    url: str,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    params: tuple[str, ...] = (),
    body: bytes | None = None,
    timeout: float = 10.0,
    allow_hosts: tuple[str, ...] = (),
    network: bool = True,
    confirm: bool = False,
    preview: bool = False,
) -> dict[str, object]:
    original, safe_url, host = _url(url, allow_hosts)
    method = method.upper()
    if method not in {"GET", "HEAD", "OPTIONS", "POST", "PUT", "PATCH", "DELETE"}:
        raise ApiFailure(
            ExitCode.USAGE_ERROR, "invalid-method", "HTTP method is not supported."
        )
    if method not in {"GET", "HEAD", "OPTIONS"} and not confirm:
        raise ApiFailure(
            ExitCode.SAFETY_REFUSAL,
            "confirmation-required",
            "State-changing HTTP methods require explicit confirmation.",
        )
    parsed_params: list[tuple[str, str]] = []
    for value in params:
        if "=" not in value:
            raise ApiFailure(
                ExitCode.USAGE_ERROR,
                "invalid-query",
                "Query parameters must use 'name=value' syntax.",
            )
        key, item = value.split("=", 1)
        parsed_params.append((key, item))
    if body is not None and len(body) > MAX_REQUEST_BYTES:
        raise ApiFailure(
            ExitCode.SAFETY_REFUSAL,
            "request-limit",
            "Request body exceeds the bounded size limit.",
        )
    if not 0.1 <= timeout <= MAX_TIMEOUT_SECONDS:
        raise ApiFailure(
            ExitCode.USAGE_ERROR,
            "invalid-timeout",
            "Timeout must be between 0.1 and 30 seconds.",
        )
    if preview:
        return {
            "endpoint": safe_url,
            "method": method,
            "planned": True,
            "network_performed": False,
        }
    if not network:
        raise ApiFailure(
            ExitCode.SAFETY_REFUSAL,
            "network-authorization",
            "Network access was not explicitly authorized.",
        )
    permit = authorize(ctx, Plan(Effect.NETWORK, ctx.root))
    if permit is None:
        raise ApiFailure(
            ExitCode.SAFETY_REFUSAL,
            "network-authorization",
            "Network access was not explicitly authorized.",
        )
    try:
        permit.consume(Effect.NETWORK)
    except Refused:
        raise ApiFailure(
            ExitCode.SAFETY_REFUSAL,
            "network-authorization",
            "Network access was refused by policy.",
        ) from None
    request_headers = dict(headers or {})
    started = time.perf_counter()
    response_headers: dict[str, str] = {}
    chunks: list[bytes] = []
    total = 0
    truncated = False
    try:
        limits = httpx.Timeout(
            timeout, connect=timeout, read=timeout, write=timeout, pool=timeout
        )
        with (
            httpx.Client(
                trust_env=False, follow_redirects=False, timeout=limits
            ) as client,
            client.stream(
                method,
                original,
                headers=request_headers,
                params=parsed_params,
                content=body,
            ) as response,
        ):
            response_headers = _redact_headers(response.headers)
            for chunk in response.iter_bytes():
                ctx.budget.checkpoint()
                if total + len(chunk) > MAX_BODY_BYTES:
                    truncated = True
                    break
                ctx.budget.charge("child_bytes", len(chunk))
                chunks.append(chunk)
                total += len(chunk)
            status = response.status_code
            reason = response.reason_phrase
    except KeyboardInterrupt:
        raise
    except httpx.TimeoutException:
        return {
            "endpoint": safe_url,
            "host": host,
            "method": method,
            "transport_error": "timeout",
            "network_performed": True,
        }
    except httpx.HTTPError:
        return {
            "endpoint": safe_url,
            "host": host,
            "method": method,
            "transport_error": "transport-failure",
            "network_performed": True,
        }
    latency = (time.perf_counter() - started) * 1000
    raw = b"".join(chunks)
    body_view, body_json = _body_view(raw, response_headers)
    data: dict[str, object] = {
        "endpoint": safe_url,
        "host": host,
        "method": method,
        "status": status,
        "reason": _safe(reason, ctx, 120),
        "headers": response_headers,
        "body": body_view,
        "body_json": body_json,
        "body_size_bytes": len(raw),
        "truncated": truncated,
        "latency_ms": round(latency, 3),
        "network_performed": True,
    }
    if 300 <= status < 400:
        data["redirect"] = (
            "not followed; destination change requires explicit reauthorization"
        )
    return data


def _json_value(response: dict[str, object]) -> object:
    body_json = response.get("body_json")
    if body_json is not None:
        return body_json
    body = response.get("body")
    if isinstance(body, str):
        try:
            return json.loads(body)
        except ValueError:
            return None
    return body


def _path_value(value: object, path: str) -> object:
    current = value
    for part in path.split(".") if path else ():
        if isinstance(current, dict) and part in current:
            current = current[part]
        elif isinstance(current, list) and part.isdigit() and int(part) < len(current):
            current = current[int(part)]
        else:
            return None
    return current


def _reject_remote_refs(schema: object, depth: int = 0) -> None:
    if depth > MAX_JSON_DEPTH:
        raise ApiFailure(
            ExitCode.SAFETY_REFUSAL,
            "schema-depth",
            "Schema exceeds the bounded depth limit.",
        )
    if isinstance(schema, dict):
        if any(
            not isinstance(ref, str) or not ref.startswith("#")
            for key, ref in schema.items()
            if key in {"$ref", "$dynamicRef", "$recursiveRef"}
        ):
            raise ApiFailure(
                ExitCode.SAFETY_REFUSAL,
                "remote-schema-ref",
                "Remote schema references are disabled.",
            )
        for value in schema.values():
            _reject_remote_refs(value, depth + 1)
    elif isinstance(schema, list):
        for value in schema:
            _reject_remote_refs(value, depth + 1)


def _check_schema(schema: object) -> None:
    if not isinstance(schema, dict):
        raise ApiFailure(
            ExitCode.USAGE_ERROR, "invalid-schema", "Expected a schema object."
        )
    _reject_remote_refs(schema)
    try:
        validator_cls = validators.validator_for(schema, default=Draft202012Validator)
        validator_cls.check_schema(schema)
    except (SchemaError, TypeError, ValueError):
        raise ApiFailure(
            ExitCode.USAGE_ERROR, "invalid-schema", "Invalid schema."
        ) from None


def _validate_schema(value: object, schema: object) -> list[dict[str, object]]:
    try:
        validator = validators.validator_for(schema, default=Draft202012Validator)(
            schema
        )
        errors: list[dict[str, object]] = []
        for error in sorted(
            validator.iter_errors(value), key=lambda item: list(item.path)
        )[:100]:
            errors.append(
                {
                    "path": ".".join(str(part) for part in error.path),
                    "kind": error.validator or "validation-error",
                }
            )
        return errors
    except (SchemaError, TypeError, ValueError):
        return [{"path": "", "kind": "schema-invalid"}]


def _assertions(
    response: dict[str, object], assertion: object
) -> list[dict[str, object]]:
    if not isinstance(assertion, dict):
        return []
    failures: list[dict[str, object]] = []
    if "status" in assertion and response.get("status") != assertion.get("status"):
        failures.append({"kind": "status", "path": "status"})
    headers = response.get("headers", {})
    if isinstance(assertion.get("headers"), dict) and isinstance(headers, dict):
        for name, expected in assertion["headers"].items():
            actual = next(
                (
                    value
                    for key, value in headers.items()
                    if key.casefold() == str(name).casefold()
                ),
                None,
            )
            if actual != expected:
                failures.append({"kind": "header", "path": f"headers.{name}"})
    body = response.get("body", "")
    if isinstance(assertion.get("body_contains"), str) and assertion[
        "body_contains"
    ] not in str(body):
        failures.append({"kind": "body-contains", "path": "body"})
    json_value = _json_value(response)
    for path, expected in (
        (assertion.get("json", {}) or {}).items()
        if isinstance(assertion.get("json"), dict)
        else ()
    ):
        if _path_value(json_value, str(path)) != expected:
            failures.append({"kind": "json-value", "path": str(path)})
    if "schema" in assertion:
        failures.extend(
            {"kind": "schema", **item}
            for item in _validate_schema(json_value, assertion["schema"])
        )
    maximum = assertion.get("response_time_ms")
    if (
        isinstance(maximum, (int, float))
        and isinstance(response.get("latency_ms"), (int, float))
        and response["latency_ms"] > maximum
    ):
        failures.append({"kind": "response-time", "path": "latency_ms"})
    return failures[:100]


def _read_json_file(ctx: ExecutionContext, target: str) -> object:
    raw = _read_file(ctx, target, MAX_BODY_BYTES)
    try:
        return json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        raise ApiFailure(
            ExitCode.INPUT_ERROR, "invalid-json", "Authorized JSON input is malformed."
        ) from None


def _is_url(value: str) -> bool:
    return value.casefold().startswith(("http://", "https://"))


def _load_response(
    ctx: ExecutionContext,
    target: str,
    *,
    network: bool,
    allow_hosts: tuple[str, ...],
    preview: bool = False,
) -> dict[str, object]:
    if _is_url(target):
        return _http_call(
            ctx, url=target, allow_hosts=allow_hosts, network=network, preview=preview
        )
    parsed = _read_json_file(ctx, target)
    if not isinstance(parsed, dict) or not {
        "body_json",
        "body",
        "headers",
        "status",
    }.intersection(parsed):
        return {
            "body_json": parsed,
            "network_performed": False,
            "body": _redact_json(parsed),
            "status": None,
            "headers": {},
        }
    safe = dict(parsed)
    # A saved response cannot supply lifecycle metadata for this invocation.
    safe.pop("planned", None)
    safe.pop("transport_error", None)
    if "body_json" in safe:
        safe["body_json"] = _redact_json(safe["body_json"])
    if "body" in safe:
        safe["body"] = (
            _redact_json(safe["body"])
            if isinstance(safe["body"], (dict, list))
            else sanitize_diagnostic_text(safe["body"], max_chars=4096)
        )
    safe["headers"] = (
        _redact_headers(safe.get("headers", {}))
        if isinstance(safe.get("headers", {}), dict)
        else {}
    )
    safe["network_performed"] = False
    return safe


def _plan(ctx: ExecutionContext, **details: object) -> CommandResult:
    data = {"planned": True, "network_performed": False, **details}
    return CommandResult(
        ctx.command_id,
        preview=True,
        message="API operation planned. No network request sent.",
        data=tuple(data.items()),
        summary_items=tuple(
            (k, str(v)) for k, v in data.items() if isinstance(v, (str, int, float))
        ),
    )


def _configured(assertion: object) -> list[str]:
    if assertion is None:
        return []
    types = {
        "status": int,
        "headers": dict,
        "json": dict,
        "body_contains": str,
        "schema": dict,
        "response_time_ms": (int, float),
    }
    if not isinstance(assertion, dict) or any(
        k not in types or isinstance(v, bool) or not isinstance(v, types[k])
        for k, v in assertion.items()
    ):
        raise ApiFailure(
            ExitCode.USAGE_ERROR,
            "invalid-assertions",
            "Invalid API assertion configuration.",
        )
    if "schema" in assertion:
        _check_schema(assertion["schema"])
    return sorted(assertion)


def _finish(
    ctx: ExecutionContext,
    message: str,
    data: dict[str, object],
    findings: list[Finding] | None = None,
    *,
    responses: list[dict[str, object]] | None = None,
) -> CommandResult:
    errors = tuple(
        Cause(0, i, ExitCode.EXTERNAL_FAILURE, str(item["transport_error"]))
        for i, item in enumerate(responses or [])
        if item.get("transport_error")
    )
    has_result = not errors or len(errors) < len(responses or [])
    if errors:
        message = "One or more API requests failed during transport."
    return CommandResult(
        ctx.command_id,
        results=(Outcome(0, "api", "read"),) if has_result else (),
        errors=errors,
        findings=tuple(findings or ()),
        message=message,
        data=tuple(data.items()),
        summary_items=tuple(
            (key, str(value))
            for key, value in data.items()
            if isinstance(value, (str, int, bool))
        ),
    )


def _auth_headers(
    bearer: str | None, basic_user: str | None, basic_password: str | None
) -> dict[str, str]:
    if bearer and (basic_user is not None or basic_password is not None):
        raise ApiFailure(
            ExitCode.USAGE_ERROR,
            "multiple-auth",
            "Specify only one authentication mode.",
        )
    if bearer:
        return {"Authorization": f"Bearer {bearer}"}
    if basic_user is not None or basic_password is not None:
        if basic_user is None or basic_password is None:
            raise ApiFailure(
                ExitCode.USAGE_ERROR,
                "incomplete-auth",
                "Basic authentication requires both user and password.",
            )
        encoded = base64.b64encode(f"{basic_user}:{basic_password}".encode()).decode()
        return {"Authorization": f"Basic {encoded}"}
    return {}


def run_request(ctx: ExecutionContext, target: str, **options: object) -> CommandResult:
    try:
        headers = _headers(options.get("headers"), ctx)
        headers.update(
            _auth_headers(
                options.get("bearer")
                if isinstance(options.get("bearer"), str)
                else None,
                options.get("basic_user")
                if isinstance(options.get("basic_user"), str)
                else None,
                options.get("basic_password")
                if isinstance(options.get("basic_password"), str)
                else None,
            )
        )
        body, body_headers = _request_body(
            ctx,
            body=options.get("body") if isinstance(options.get("body"), str) else None,
            json_body=options.get("json_body")
            if isinstance(options.get("json_body"), str)
            else None,
            body_file=options.get("body_file")
            if isinstance(options.get("body_file"), str)
            else None,
        )
        headers.update(body_headers)
        response = _http_call(
            ctx,
            url=target,
            method=str(options.get("method", "GET")),
            headers=headers,
            params=tuple(str(item) for item in options.get("query", ())),
            body=body,
            timeout=float(options.get("timeout", 10.0)),
            allow_hosts=tuple(str(item) for item in options.get("allow_hosts", ())),
            network=bool(options.get("network", False)),
            confirm=bool(options.get("confirm", False)),
            preview=bool(options.get("preview", False)),
        )
        if options.get("preview"):
            return _plan(ctx, response=response, timeout=options.get("timeout", 10.0))
        return _finish(
            ctx,
            "API request completed with redacted response data.",
            {"response": response},
            responses=[response],
        )
    except ApiFailure as failure:
        return _failure(ctx, failure)
    except Refused:
        return _failure(
            ctx,
            ApiFailure(
                ExitCode.SAFETY_REFUSAL,
                "request-refused",
                "API request was refused safely.",
            ),
        )


def run_health(ctx: ExecutionContext, target: str, **options: object) -> CommandResult:
    endpoints = [target, *(str(item) for item in options.get("endpoints", ()))]
    records: list[dict[str, object]] = []
    findings: list[Finding] = []
    try:
        assertion: object = options.get("assertion")
        if isinstance(assertion, str) and assertion:
            try:
                assertion = json.loads(assertion)
            except ValueError:
                raise ApiFailure(
                    ExitCode.USAGE_ERROR,
                    "invalid-assertions",
                    "Health assertions must be valid JSON.",
                ) from None
        if assertion is not None and not isinstance(assertion, dict):
            raise ApiFailure(
                ExitCode.USAGE_ERROR,
                "invalid-assertions",
                "Health assertions must be a JSON object.",
            )
        expected = options.get("expected_status")
        if expected is not None:
            assertion = dict(assertion) if isinstance(assertion, dict) else {}
            assertion.setdefault("status", int(expected))
        configured = _configured(assertion)
        responses: list[dict[str, object]] = []
        for endpoint in endpoints[:20]:
            response = _http_call(
                ctx,
                url=endpoint,
                method="GET",
                timeout=float(options.get("timeout", 10.0)),
                allow_hosts=tuple(str(item) for item in options.get("allow_hosts", ())),
                network=bool(options.get("network", False)),
                preview=bool(options.get("preview", False)),
            )
            responses.append(response)
            if options.get("preview"):
                continue
            record = {
                "endpoint": response.get("endpoint", _safe(endpoint, ctx)),
                "status": "available"
                if "status" in response
                and isinstance(response.get("status"), int)
                and int(response["status"]) < 500
                else "http-failure"
                if "status" in response
                else "transport-failure",
                "response": response,
            }
            assertion_failures = (
                []
                if response.get("transport_error")
                else _assertions(response, assertion)
            )
            if assertion_failures:
                record["assertions"] = assertion_failures
                record["status"] = "assertion-failure"
                findings.append(
                    Finding(
                        "health-assertion",
                        "error",
                        str(record["endpoint"]),
                        ExitCode.VALIDATION_FAILURE,
                    )
                )
            if response.get("transport_error"):
                findings.append(
                    Finding("transport-failure", "error", str(record["endpoint"]))
                )
            elif (
                isinstance(response.get("status"), int)
                and int(response["status"]) >= 400
            ):
                findings.append(
                    Finding("http-failure", "warning", str(record["endpoint"]))
                )
            records.append(record)
        if options.get("preview"):
            return _plan(
                ctx,
                checks=responses,
                planned_requests=len(responses),
                timeout=options.get("timeout", 10.0),
                expected_status=assertion.get("status")
                if isinstance(assertion, dict)
                else None,
                assertions=configured,
                truncated=len(endpoints) > 20,
            )
        return _finish(
            ctx,
            "API health checks completed.",
            {
                "checks": records,
                "count": len(records),
                "truncated": len(endpoints) > 20,
            },
            findings,
            responses=responses,
        )
    except ApiFailure as failure:
        return _failure(ctx, failure)


def run_test(ctx: ExecutionContext, target: str, **options: object) -> CommandResult:
    try:
        document = _read_json_file(ctx, target)
        cases = (
            document.get("tests", document) if isinstance(document, dict) else document
        )
        if not isinstance(cases, list):
            raise ApiFailure(
                ExitCode.INPUT_ERROR,
                "invalid-test-document",
                "API test document must contain a tests array.",
            )
        results: list[dict[str, object]] = []
        responses: list[dict[str, object]] = []
        failures = 0
        for index, case in enumerate(cases[:MAX_TEST_CASES]):
            if not isinstance(case, dict) or not isinstance(case.get("request"), dict):
                raise ApiFailure(
                    ExitCode.INPUT_ERROR,
                    "invalid-case",
                    "Each case needs a request object.",
                )
            request = case["request"]
            if (
                not request.get("url")
                or not isinstance(request.get("query", []), list)
                or ("json" in request and "body" in request)
                or not isinstance(request.get("timeout", 10), (int, float))
            ):
                raise ApiFailure(
                    ExitCode.INPUT_ERROR, "invalid-case", "Invalid test request."
                )
            configured = _configured(case.get("assert"))
            headers = _headers(request.get("headers"), ctx)
            response = _http_call(
                ctx,
                url=str(request.get("url", "")),
                method=str(request.get("method", "GET")),
                headers=headers,
                params=tuple(str(item) for item in request.get("query", ())),
                body=(
                    json.dumps(request["json"], separators=(",", ":")).encode()
                    if "json" in request
                    else str(request.get("body", "")).encode()
                    if "body" in request
                    else None
                ),
                timeout=float(request.get("timeout", 10.0)),
                allow_hosts=tuple(str(item) for item in options.get("allow_hosts", ())),
                network=bool(options.get("network", False)),
                confirm=bool(options.get("confirm", False)),
                preview=bool(options.get("preview", False)),
            )
            if options.get("preview"):
                results.append(
                    {
                        "index": index,
                        "request": response,
                        "timeout": request.get("timeout", 10.0),
                        "assertions": configured,
                    }
                )
                continue
            responses.append(response)
            assertion_failures = (
                []
                if response.get("transport_error")
                else _assertions(response, case.get("assert"))
            )
            passed = not assertion_failures and not response.get("transport_error")
            if not passed:
                failures += 1
            results.append(
                {
                    "name": str(case.get("name", f"case-{index + 1}"))[:120],
                    "passed": passed,
                    "assertions": assertion_failures,
                    "response": response,
                }
            )
        if options.get("preview"):
            return _plan(
                ctx,
                cases=results,
                planned_requests=len(results),
                total=len(cases),
                truncated=len(cases) > MAX_TEST_CASES,
            )
        data = {
            "cases": results,
            "passed": len(results) - failures,
            "failed": failures,
            "total": len(cases),
            "processed": len(results),
            "truncated": len(cases) > MAX_TEST_CASES,
        }
        return _finish(
            ctx,
            "Declarative API tests completed without script execution.",
            data,
            [
                Finding(
                    "assertion-failure",
                    "error",
                    str(item.get("name")),
                    ExitCode.VALIDATION_FAILURE,
                )
                for item in results
                if item.get("assertions")
            ],
            responses=responses,
        )
    except ApiFailure as failure:
        return _failure(ctx, failure)


def run_compare(ctx: ExecutionContext, target: str, **options: object) -> CommandResult:
    try:
        right = str(options.get("other", ""))
        left_response = _load_response(
            ctx,
            target,
            network=bool(options.get("network", False)),
            allow_hosts=tuple(str(item) for item in options.get("allow_hosts", ())),
            preview=bool(options.get("preview", False)),
        )
        right_response = _load_response(
            ctx,
            right,
            network=bool(options.get("network", False)),
            allow_hosts=tuple(str(item) for item in options.get("allow_hosts", ())),
            preview=bool(options.get("preview", False)),
        )
        pair = [left_response, right_response]
        if options.get("preview"):
            return _plan(ctx, targets=[r for r in pair if r.get("planned")])
        if any(r.get("transport_error") for r in pair):
            return _finish(ctx, "Comparison unavailable.", {}, responses=pair)
        differences: list[dict[str, object]] = []
        if left_response.get("status") != right_response.get("status"):
            differences.append({"kind": "status"})
        if left_response.get("headers") != right_response.get("headers"):
            differences.append({"kind": "headers"})
        if (
            left_response.get("body_json") is not None
            and right_response.get("body_json") is not None
        ):
            if left_response["body_json"] != right_response["body_json"]:
                differences.append({"kind": "json"})
        elif left_response.get("body") != right_response.get("body"):
            differences.append({"kind": "text"})
        if (
            left_response.get("latency_ms") is not None
            and right_response.get("latency_ms") is not None
            and left_response.get("latency_ms") != right_response.get("latency_ms")
        ):
            differences.append(
                {
                    "kind": "latency",
                    "left_ms": left_response["latency_ms"],
                    "right_ms": right_response["latency_ms"],
                }
            )
        return _finish(
            ctx,
            "API responses compared with redacted values.",
            {
                "left": _redact_json(left_response),
                "right": _redact_json(right_response),
                "differences": differences,
            },
        )
    except ApiFailure as failure:
        return _failure(ctx, failure)


def run_validate(
    ctx: ExecutionContext, target: str, **options: object
) -> CommandResult:
    try:
        schema: object
        schema_file = options.get("schema_file")
        if isinstance(schema_file, str) and schema_file:
            schema = _read_json_file(ctx, schema_file)
        else:
            raw_schema = options.get("schema")
            if not isinstance(raw_schema, str):
                raise ApiFailure(
                    ExitCode.USAGE_ERROR,
                    "missing-schema",
                    "A schema JSON string or authorized schema file is required.",
                )
            try:
                schema = json.loads(raw_schema)
            except ValueError:
                raise ApiFailure(
                    ExitCode.USAGE_ERROR, "invalid-schema", "Schema JSON is malformed."
                ) from None
        _check_schema(schema)
        response = _load_response(
            ctx,
            target,
            network=bool(options.get("network", False)),
            allow_hosts=tuple(str(item) for item in options.get("allow_hosts", ())),
            preview=bool(options.get("preview", False)),
        )
        if options.get("preview"):
            return _plan(ctx, targets=[response] if response.get("planned") else [])
        if response.get("transport_error"):
            return _finish(ctx, "Validation unavailable.", {}, responses=[response])
        errors = _validate_schema(_json_value(response), schema)
        return _finish(
            ctx,
            "JSON response validation completed without remote schema retrieval.",
            {"valid": not errors, "errors": errors, "response": _redact_json(response)},
            [Finding("schema-mismatch", "error", code=ExitCode.VALIDATION_FAILURE)]
            if errors
            else [],
        )
    except ApiFailure as failure:
        return _failure(ctx, failure)


def run_benchmark(
    ctx: ExecutionContext, target: str, **options: object
) -> CommandResult:
    try:
        method = str(options.get("method", "GET")).upper()
        if method not in {"GET", "HEAD"}:
            raise ApiFailure(
                ExitCode.SAFETY_REFUSAL,
                "benchmark-method",
                "Benchmarks permit only GET and HEAD requests.",
            )
        requested_count = max(1, int(options.get("count", 5)))
        count = min(requested_count, MAX_BENCHMARK_REQUESTS)
        concurrency = max(1, min(int(options.get("concurrency", 1)), MAX_CONCURRENCY))
        allow_hosts = tuple(str(item) for item in options.get("allow_hosts", ()))

        if options.get("preview"):
            timeout = float(options.get("timeout", 10.0))
            plan = _http_call(
                ctx,
                url=target,
                method=method,
                timeout=timeout,
                allow_hosts=allow_hosts,
                preview=True,
            )
            return _plan(
                ctx,
                endpoint=plan["endpoint"],
                method=method,
                planned_requests=count,
                concurrency=concurrency,
                timeout=timeout,
                truncated=requested_count > count,
            )

        def once(_: int) -> dict[str, object]:
            return _http_call(
                ctx,
                url=target,
                method=method,
                timeout=float(options.get("timeout", 10.0)),
                allow_hosts=allow_hosts,
                network=bool(options.get("network", False)),
                preview=bool(options.get("preview", False)),
            )

        started = time.perf_counter()
        if concurrency == 1:
            responses = [once(index) for index in range(count)]
        else:
            with ThreadPoolExecutor(max_workers=concurrency) as executor:
                responses = list(executor.map(once, range(count)))
        elapsed = max(time.perf_counter() - started, 0.000001)
        latencies = sorted(
            float(item["latency_ms"])
            for item in responses
            if isinstance(item.get("latency_ms"), (int, float))
        )
        successes = sum(
            isinstance(item.get("status"), int) and int(item["status"]) < 400
            for item in responses
        )
        p95 = (
            latencies[min(len(latencies) - 1, max(0, int(len(latencies) * 0.95) - 1))]
            if latencies
            else None
        )
        data = {
            "endpoint": responses[0]["endpoint"],
            "method": method,
            "requests": count,
            "requested_requests": requested_count,
            "truncated": requested_count > MAX_BENCHMARK_REQUESTS,
            "concurrency": concurrency,
            "minimum_ms": min(latencies) if latencies else None,
            "maximum_ms": max(latencies) if latencies else None,
            "mean_ms": sum(latencies) / len(latencies) if latencies else None,
            "median_ms": latencies[len(latencies) // 2] if latencies else None,
            "p95_ms": p95,
            "throughput_per_second": count / elapsed,
            "success_rate": successes / count,
            "failures": [
                {"kind": item.get("transport_error", "http-failure")}
                for item in responses
                if item.get("transport_error")
                or not isinstance(item.get("status"), int)
                or int(item["status"]) >= 400
            ],
        }
        return _finish(
            ctx, "Bounded API benchmark completed.", data, responses=responses
        )
    except ApiFailure as failure:
        return _failure(ctx, failure)
    except Refused:
        return _failure(
            ctx,
            ApiFailure(
                ExitCode.SAFETY_REFUSAL,
                "benchmark-refused",
                "API benchmark was refused safely.",
            ),
        )
