from __future__ import annotations

# Interactive host protocol uses a broader navigation type than this workflow map.
# pyright: reportCallIssue=false, reportReturnType=false
from collections.abc import Callable

from ustaad.core import Effect, Mode
from ustaad.core.contracts import Grants
from ustaad.presentation.text_workflows import FieldPrompt, WorkflowHost, WorkflowReturn


def _workflow(name: str) -> Callable[[WorkflowHost], WorkflowReturn]:
    fields = {
        "create": (
            FieldPrompt("Directory path:"),
            FieldPrompt("Output snapshot path:"),
        ),
        "compare": (
            FieldPrompt("First snapshot path:"),
            FieldPrompt("Second snapshot path:"),
        ),
        "export": (FieldPrompt("Snapshot path:"), FieldPrompt("Output path:")),
        "tree": (FieldPrompt("Snapshot path:"),),
        "inspect": (FieldPrompt("Snapshot path:"),),
    }[name]

    def run(host: WorkflowHost) -> WorkflowReturn:
        initial = (".",) if name in {"create", "tree", "inspect"} else ()
        values, code = host.prompt_fields(
            "USTAAD / SNAPSHOT", name.upper(), fields, initial=initial
        )
        if code is not None or values is None:
            return None, code
        data: dict[str, object] = {"target": values[0]}
        if name == "create":
            data["output"] = values[1]
        elif name == "compare":
            data["other"] = values[1]
        elif name == "export":
            data["output"] = values[1]
        paths = {(host.cwd / value).resolve() for value in values}
        result = host.execute(
            "snapshot." + name,
            data,
            Mode.EXECUTE if name in {"create", "export"} else Mode.INSPECT,
            Grants(frozenset({Effect.READ, Effect.CREATE}), frozenset(paths), True),
        )
        nav, exit_code = host.show_result(result, "Run another Snapshot operation")
        return nav, exit_code

    return run


SNAPSHOT_WORKFLOW_DISPATCH = {
    "snapshot." + name: _workflow(name)
    for name in ("create", "tree", "export", "compare", "inspect")
}
