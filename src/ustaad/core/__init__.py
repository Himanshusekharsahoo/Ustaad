"""Shared invocation vocabulary. No adapters load at import."""

from enum import StrEnum

from ustaad.exit_codes import ExitCode as IssueKind

__all__ = ["Effect", "IssueKind", "Mode"]


class Mode(StrEnum):
    INSPECT = "inspect"
    PREVIEW = "preview"
    EXECUTE = "execute"


class Effect(StrEnum):
    READ = "M0"
    RAW = "M1"
    CREATE = "M2"
    REPLACE = "M3"
    BATCH = "M4"
    CLEANUP = "M5"
    RESTORE = "M6"
    NETWORK = "N1"
