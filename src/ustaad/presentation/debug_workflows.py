from __future__ import annotations

# Interactive diagnostics use the same structured requests as CLI dispatch.
# pyright: reportCallIssue=false, reportReturnType=false
from collections.abc import Callable

from ustaad.core import Effect, Mode
from ustaad.core.contracts import Grants
from ustaad.presentation.text_workflows import FieldPrompt, WorkflowHost, WorkflowReturn


def _workflow(name: str) -> Callable[[WorkflowHost], WorkflowReturn]:
    fields = {
        "jwt": (FieldPrompt("JWT token:"),),
        "regex": (FieldPrompt("Pattern:"), FieldPrompt("Text:")),
        "url": (FieldPrompt("URL:"),),
        "timestamp": (FieldPrompt("Timestamp:"),),
        "encode": (FieldPrompt("Value:"),),
        "headers": (FieldPrompt("Header text:"),),
    }[name]

    def run(host: WorkflowHost) -> WorkflowReturn:
        values, code = host.prompt_fields("USTAAD / DEBUG", name.upper(), fields)
        if code is not None or values is None:
            return None, code
        data: dict[str, object] = {"target": values[0]}
        if name == "regex":
            data.update({"pattern": values[0], "text": values[1]})
            data["target"] = ""
        elif name == "url":
            data["url"] = values[0]
            data["target"] = ""
        elif name == "jwt":
            data["token"] = values[0]
            data["target"] = ""
        elif name == "encode" or name == "headers":
            data["value"] = values[0]
            data["target"] = ""
        result = host.execute(
            "debug." + name,
            data,
            Mode.INSPECT,
            Grants(frozenset({Effect.READ}), frozenset({host.cwd}), True),
        )
        nav, exit_code = host.show_result(result, "Run another Debug operation")
        return nav, exit_code

    return run


DEBUG_WORKFLOW_DISPATCH = {
    "debug." + name: _workflow(name)
    for name in ("jwt", "regex", "url", "timestamp", "encode", "headers")
}
