from __future__ import annotations

# Interactive secret workflows never request or display secret values.
# pyright: reportCallIssue=false, reportReturnType=false
from collections.abc import Callable

from ustaad.core import Effect, Mode
from ustaad.core.contracts import Grants
from ustaad.presentation.text_workflows import FieldPrompt, WorkflowHost, WorkflowReturn


def _workflow(name: str) -> Callable[[WorkflowHost], WorkflowReturn]:
    def run(host: WorkflowHost) -> WorkflowReturn:
        values, code = host.prompt_fields(
            "USTAAD / SECRETS",
            name.upper(),
            (FieldPrompt("Project or repository path:"),),
            initial=(".",),
        )
        if code is not None or values is None:
            return None, code
        target = (host.cwd / values[0]).absolute()
        result = host.execute(
            "secrets." + name,
            {"target": values[0]},
            Mode.INSPECT,
            Grants(frozenset({Effect.READ}), frozenset({target}), True),
        )
        nav, exit_code = host.show_result(result, "Run another Secrets operation")
        return nav, exit_code

    return run


SECRETS_WORKFLOW_DISPATCH = {
    "secrets." + name: _workflow(name) for name in ("scan", "staged", "report")
}
