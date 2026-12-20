"""Exit-code contract tests."""

from __future__ import annotations

from ustaad.exit_codes import ExitCode


def test_exit_codes_match_approved_contract() -> None:
    """All eight approved numeric exit codes exist without duplicates."""
    expected = {
        "SUCCESS": 0,
        "VALIDATION_FAILURE": 1,
        "USAGE_ERROR": 2,
        "INPUT_ERROR": 3,
        "SAFETY_REFUSAL": 4,
        "EXTERNAL_FAILURE": 5,
        "PARTIAL_FAILURE": 6,
        "USER_INTERRUPTED": 130,
    }
    actual = {member.name: int(member) for member in ExitCode}
    assert actual == expected
    assert len(set(actual.values())) == 8
