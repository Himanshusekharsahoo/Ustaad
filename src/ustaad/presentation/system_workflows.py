from __future__ import annotations

# Interactive system diagnostics use read-only host collection.
# pyright: reportCallIssue=false, reportReturnType=false
from collections.abc import Callable

from ustaad.core import Effect, Mode
from ustaad.core.contracts import Grants
from ustaad.presentation.text_workflows import FieldPrompt, WorkflowHost, WorkflowReturn


def _workflow(name: str) -> Callable[[WorkflowHost], WorkflowReturn]:
    def run(host: WorkflowHost) -> WorkflowReturn:
        fields = (FieldPrompt("Port (optional):"),) if name == "ports" else ()
        values, code = host.prompt_fields("USTAAD / SYSTEM", name.upper(), fields)
        if code is not None or values is None:
            return None, code
        data = (
            {"port": int(values[0])}
            if name == "ports" and values[0].strip().isdigit()
            else {}
        )
        result = host.execute(
            "system." + name,
            data,
            Mode.INSPECT,
            Grants(frozenset({Effect.READ}), frozenset({host.cwd}), True),
        )
        nav, exit_code = host.show_result(result, "Run another System operation")
        return nav, exit_code

    return run


SYSTEM_WORKFLOW_DISPATCH = {
    "system." + name: _workflow(name)
    for name in ("info", "disk", "memory", "ports", "processes", "tools", "doctor")
}
