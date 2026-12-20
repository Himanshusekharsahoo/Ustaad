from __future__ import annotations

# Interactive scaffolding never installs, executes, or initializes generated projects.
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
            values: list[str] | None = []
            fields: tuple[FieldPrompt, ...] = ()
        elif name == "inspect":
            fields = (FieldPrompt("Template identifier:", is_path=False),)
        elif name in {"preview", "create"}:
            fields = (
                FieldPrompt("Template identifier:", is_path=False),
                FieldPrompt("Destination directory:"),
                FieldPrompt("Variables (comma-separated NAME=VALUE):", is_path=False),
            )
        else:
            fields = (
                FieldPrompt("Generated project path or template identifier:"),
                FieldPrompt("Expected template identifier (optional):", is_path=False),
                FieldPrompt("Variables (comma-separated NAME=VALUE):", is_path=False),
            )
        if name == "create":
            fields = (*fields, FieldPrompt("Type CREATE to confirm:", is_path=False))
        if fields:
            prompted, code = host.prompt_fields(
                "USTAAD / SCAFFOLD",
                name.upper(),
                fields,
                initial=("",) * len(fields),
            )
            if code is not None or prompted is None:
                return None, code
            values = prompted
        else:
            values = []
        if name == "list":
            request: dict[str, object] = {"target": "."}
            grants = Grants(frozenset({Effect.READ}), frozenset({host.cwd}), True)
            mode = Mode.INSPECT
        elif name == "inspect":
            request = {"target": values[0]}
            grants = Grants(frozenset({Effect.READ}), frozenset({host.cwd}), True)
            mode = Mode.INSPECT
        elif name in {"preview", "create"}:
            request = {
                "target": values[0],
                "destination": values[1],
                "variables": _variables(values[2]),
            }
            if name == "create":
                request["confirm"] = values[3].strip().casefold() == "create"
            destination = (host.cwd / values[1]).resolve()
            grants = Grants(
                frozenset({Effect.READ, Effect.CREATE}),
                frozenset({host.cwd, destination}),
                True,
            )
            mode = Mode.PREVIEW if name == "preview" else Mode.EXECUTE
        else:
            request = {
                "target": values[0],
                "template": values[1] or None,
                "variables": _variables(values[2]),
            }
            target = host.cwd / values[0]
            grants = Grants(
                frozenset({Effect.READ}), frozenset({host.cwd, target}), True
            )
            mode = Mode.INSPECT
        result = host.execute("scaffold." + name, request, mode, grants)
        nav, exit_code = host.show_result(result, "Run another scaffolding operation")
        return nav, exit_code

    return run


SCAFFOLD_WORKFLOW_DISPATCH = {
    "scaffold." + name: _workflow(name)
    for name in ("list", "inspect", "preview", "create", "validate")
}
