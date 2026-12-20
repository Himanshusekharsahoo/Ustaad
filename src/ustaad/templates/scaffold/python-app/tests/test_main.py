from {{ package_name }}.main import main


def test_main() -> None:
    assert "{{ project_name }}" in main()
