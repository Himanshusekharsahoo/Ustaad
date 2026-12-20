from {{ package_name }}.cli import main


def test_main_is_callable() -> None:
    assert callable(main)
