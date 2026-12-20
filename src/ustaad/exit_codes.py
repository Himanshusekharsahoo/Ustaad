"""Standardized exit codes for the Ustaad CLI."""

from enum import IntEnum


class ExitCode(IntEnum):
    """Approved eight-code CLI exit contract."""

    SUCCESS = 0
    VALIDATION_FAILURE = 1
    USAGE_ERROR = 2
    INPUT_ERROR = 3
    SAFETY_REFUSAL = 4
    EXTERNAL_FAILURE = 5
    PARTIAL_FAILURE = 6
    USER_INTERRUPTED = 130


__all__ = ["ExitCode"]
