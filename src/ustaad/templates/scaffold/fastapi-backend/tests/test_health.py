from {{ package_name }}.main import health


def test_health() -> None:
    assert health() == {"status": "ok"}
