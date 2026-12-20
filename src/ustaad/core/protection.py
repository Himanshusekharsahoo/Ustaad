"""Diagnostic fields are deny-by-default. Raw content uses a separate channel."""

import re
import unicodedata
from dataclasses import dataclass, field


@dataclass(frozen=True)
class RedactionPolicy:
    allowed: frozenset[str] = frozenset({"status", "stage", "kind"})
    secrets: tuple[str, ...] = field(default=(), repr=False)


_BEARER_RE = re.compile(r"(?i)\b(Bearer)\s+\S+")
_AUTH_SCHEME_RE = re.compile(
    r"(?i)\b(Authorization\s*:\s*(?:Bearer|Basic|Token)\s+)\S+"
)
_KV_SECRET_RE = re.compile(
    r"(?i)\b(password|passwd|secret|api[_-]?key|secret[_-]?key|"
    r"private[_-]?key|access[_-]?token|auth[_-]?token|token)\s*([:=])\s*\S+"
)
_URL_CRED_RE = re.compile(r"(https?://)[^/\s:@]+:[^/\s@]+@")
_USER_DIR_RE = re.compile(
    r"(?i)([A-Za-z]:[\\/]+Users[\\/]+|(?<![A-Za-z0-9_.-])(?:/Users|/home)/)"
    r"([^\\/\s:;\"'<>|\]]+)"
)
_SENSITIVE_SEGMENT_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_.-])(?:\.ssh|\.aws|\.gnupg|\.netrc|\.npmrc|\.pypirc|"
    r"\.git-credentials|id_rsa|id_dsa|id_ed25519|\.env(?:\.[A-Za-z0-9._-]+)?)"
    r"(?=$|[/\\\s:;\"',)\]])"
)
_MAX_DIAGNOSTIC_TEXT_CHARS = 512


def _escape_terminal_text(text: str, *, escape_brackets: bool) -> str:
    blocked = "[]\u2028\u2029" if escape_brackets else "\u2028\u2029"
    return "".join(
        f"\\u{ord(c):04x}"
        if unicodedata.category(c).startswith("C") or c in blocked
        else c
        for c in text
    )


def terminal_text(text: str) -> str:
    return _escape_terminal_text(text, escape_brackets=True)


def sanitize_terminal_text(text: str) -> str:
    """Escape control and bidi characters while preserving literal brackets."""
    return _escape_terminal_text(text, escape_brackets=False)


class Unavailable(str):
    """Distinguish a failed redactor from an ordinary label."""


def redact(
    field: str, value: object, policy: RedactionPolicy = RedactionPolicy()
) -> str:
    """Only trusted labels are eligible for display. Never stringify exceptions."""
    try:
        if (
            field not in policy.allowed
            or type(value) is not str
            or not value
            or len(value) > 128
            or any(secret in value for secret in policy.secrets)
        ):
            return "[redacted]"
        if not value.isascii() or not all(c.isalnum() or c in "-_." for c in value):
            return "[redacted]"
        return value
    except Exception:
        return Unavailable("diagnostic-unavailable")


def sanitize_diagnostic_text(
    value: object,
    policy: RedactionPolicy = RedactionPolicy(),
    *,
    max_chars: int = _MAX_DIAGNOSTIC_TEXT_CHARS,
) -> str:
    """Redact secrets, credentials, and sensitive path segments in diagnostic text."""
    try:
        if type(value) is not str or not value:
            return "[redacted]"
        cleaned = value
        for secret in policy.secrets:
            if secret:
                cleaned = cleaned.replace(secret, "[redacted]")
        cleaned = _URL_CRED_RE.sub(r"\1[redacted]@", cleaned)
        cleaned = _AUTH_SCHEME_RE.sub(r"\1[redacted]", cleaned)
        cleaned = _BEARER_RE.sub(r"\1 [redacted]", cleaned)
        cleaned = _KV_SECRET_RE.sub(r"\1\2[redacted]", cleaned)
        cleaned = _USER_DIR_RE.sub(r"\1[redacted]", cleaned)
        cleaned = _SENSITIVE_SEGMENT_RE.sub("[redacted]", cleaned)
        safe = sanitize_terminal_text(cleaned)
        if len(safe) > max_chars:
            return safe[: max(0, max_chars - 3)] + "..."
        return safe
    except Exception:
        return Unavailable("diagnostic-unavailable")
