from ustaad.core.protection import RedactionPolicy, redact, terminal_text


def test_redaction():
    policy = RedactionPolicy(secrets=("FAKE",))
    for field in ("argv", "url", "header", "traceback", "env", "kind"):
        assert "FAKE" not in redact(field, "FAKE", policy)
    assert redact("stage", "plan") == "plan"
    assert redact("kind", "a@b") == "[redacted]"
    assert redact("kind", ValueError("FAKE")) == "[redacted]"
    assert (
        terminal_text("a\x1b]x\n\u202e[red]")
        == r"a\u001b\u005dx\u000a\u202e\u005bred\u005d"
    )

    class Broken(str):
        def __hash__(self) -> int:
            raise ValueError("FAKE")

    assert redact(Broken("stage"), "FAKE") == "diagnostic-unavailable"
