from __future__ import annotations

# Workflow orchestration remains offline and read-only in interactive mode.
# pyright: reportReturnType=false
from collections.abc import Callable

from ustaad.core import Effect, Mode
from ustaad.core.contracts import Grants
from ustaad.presentation.text_workflows import FieldPrompt, WorkflowHost, WorkflowReturn


def _variables(raw: str) -> tuple[str, ...]:
    return tuple(item.strip() for item in raw.split(",") if item.strip())


def _workflow(name: str) -> Callable[[WorkflowHost], WorkflowReturn]:
    def run(host: WorkflowHost) -> WorkflowReturn:
        if name == "list":
            fields = (
                FieldPrompt(
                    "Selected local definition paths (comma-separated):", is_path=False
                ),
            )
        else:
            fields = (
                FieldPrompt("Bundled workflow identifier or local JSON path:"),
                FieldPrompt("Variables (comma-separated NAME=VALUE):", is_path=False),
                FieldPrompt(
                    "Explicit allowed target paths (comma-separated):", is_path=False
                ),
            )
        values, code = host.prompt_fields(
            "USTAAD / WORKFLOW",
            name.upper(),
            fields,
            initial=("",) * len(fields),
        )
        if code is not None or values is None:
            return None, code
        if name == "list":
            request = {
                "target": ".",
                "definitions": tuple(
                    item.strip() for item in values[0].split(",") if item.strip()
                ),
            }
            grants = Grants(frozenset({Effect.READ}), frozenset({host.cwd}), True)
            for item in request["definitions"]:
                grants = Grants(
                    grants.effects, frozenset({*grants.targets, host.cwd / item}), True
                )
            mode = Mode.INSPECT
        else:
            request = {"target": values[0], "variables": _variables(values[1])}
            targets = {host.cwd}
            if not values[0].endswith(".json"):
                pass
            else:
                targets.add((host.cwd / values[0]).resolve())
            for item in (item.strip() for item in values[2].split(",") if item.strip()):
                targets.add((host.cwd / item).resolve())
            grants = Grants(frozenset({Effect.READ}), frozenset(targets), True)
            mode = Mode.PREVIEW if name == "preview" else Mode.INSPECT
        result = host.execute("workflow." + name, request, mode, grants)
        nav, exit_code = host.show_result(result, "Run another workflow operation")
        return nav, exit_code

    return run


WORKFLOW_WORKFLOW_DISPATCH = {
    "workflow." + name: _workflow(name)
    for name in ("list", "show", "validate", "preview", "run")
}
