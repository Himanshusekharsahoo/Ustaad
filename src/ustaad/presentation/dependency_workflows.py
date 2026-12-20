from __future__ import annotations

# pyright: reportCallIssue=false, reportReturnType=false
from collections.abc import Callable

from ustaad.core import Effect, Mode
from ustaad.core.contracts import Grants
from ustaad.presentation.text_workflows import FieldPrompt, WorkflowHost, WorkflowReturn


def _workflow(name: str) -> Callable[[WorkflowHost], WorkflowReturn]:
    def run(host: WorkflowHost) -> WorkflowReturn:
        fields = [FieldPrompt("Project path:")]
        initial = ["."]
        if name == "compare":
            fields.append(FieldPrompt("Other project or source path:"))
            initial.append(".")
        values, code = host.prompt_fields(
            "USTAAD / DEPENDENCIES", name.upper(), tuple(fields), initial=tuple(initial)
        )
        if code is not None or values is None:
            return None, code
        target = (host.cwd / values[0]).resolve()
        data = {"target": values[0]}
        targets = {target}
        if name == "compare":
            data["other"] = values[1]
            targets.add((host.cwd / values[1]).resolve())
        result = host.execute(
            "deps." + name,
            data,
            Mode.INSPECT,
            Grants(frozenset({Effect.READ}), frozenset({*targets, host.cwd}), True),
        )
        nav, exit_code = host.show_result(result, "Run another Dependency operation")
        return nav, exit_code

    return run


DEPENDENCY_WORKFLOW_DISPATCH = {
    "deps." + name: _workflow(name)
    for name in ("tree", "compare", "conflicts", "licenses", "unused", "outdated")
}
