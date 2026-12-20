from __future__ import annotations

# Cleanup interactive operations are read-only and mutation paths remain blocked.
# pyright: reportCallIssue=false, reportReturnType=false
from collections.abc import Callable

from ustaad.core import Effect, Mode
from ustaad.core.contracts import Grants
from ustaad.presentation.text_workflows import FieldPrompt, WorkflowHost, WorkflowReturn


def _workflow(name: str) -> Callable[[WorkflowHost], WorkflowReturn]:
    def run(host: WorkflowHost) -> WorkflowReturn:
        fields = (
            FieldPrompt(
                "Workspace path:",
            ),
        )
        if name == "restore":
            fields = (FieldPrompt("Transaction ID:"),)
        values, code = host.prompt_fields(
            "USTAAD / CLEANUP",
            name.upper(),
            fields,
            initial=(".",) if name != "restore" else (),
        )
        if code is not None or values is None:
            return None, code
        data = (
            {"target": values[0]}
            if name != "restore"
            else {"target": ".", "transaction_id": values[0]}
        )
        result = host.execute(
            "cleanup." + name,
            data,
            Mode.INSPECT,
            Grants(frozenset({Effect.READ}), frozenset({host.cwd}), True),
        )
        nav, exit_code = host.show_result(result, "Run another Cleanup operation")
        return nav, exit_code

    return run


CLEANUP_WORKFLOW_DISPATCH = {
    "cleanup." + name: _workflow(name)
    for name in ("scan", "preview", "execute", "history", "restore")
}
