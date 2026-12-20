from __future__ import annotations

# Interactive host requests use the same structured data as CLI dispatch.
# pyright: reportCallIssue=false, reportReturnType=false
from collections.abc import Callable

from ustaad.core import Effect, Mode
from ustaad.core.contracts import Grants
from ustaad.presentation.text_workflows import FieldPrompt, WorkflowHost, WorkflowReturn


def _workflow(name: str) -> Callable[[WorkflowHost], WorkflowReturn]:
    writes = name in {"filter", "sort", "dedupe", "merge", "convert"}
    fields = (
        FieldPrompt("CSV path:"),
        FieldPrompt("Output path:") if writes else None,
    )
    prompts = tuple(field for field in fields if field is not None)

    def run(host: WorkflowHost) -> WorkflowReturn:
        values, code = host.prompt_fields("USTAAD / CSV", name.upper(), prompts)
        if code is not None or values is None:
            return None, code
        data: dict[str, object] = {"target": values[0]}
        paths = {(host.cwd / values[0]).resolve()}
        if writes and len(values) > 1:
            data["output"] = values[1]
            paths.add((host.cwd / values[1]).resolve())
        result = host.execute(
            "csv." + name,
            data,
            Mode.EXECUTE if writes else Mode.INSPECT,
            Grants(
                frozenset({Effect.READ, Effect.CREATE})
                if writes
                else frozenset({Effect.READ}),
                frozenset(paths),
                True,
            ),
        )
        nav, exit_code = host.show_result(result, "Run another CSV operation")
        return nav, exit_code

    return run


CSV_WORKFLOW_DISPATCH = {
    "csv." + name: _workflow(name)
    for name in (
        "inspect",
        "validate",
        "stats",
        "filter",
        "sort",
        "dedupe",
        "merge",
        "convert",
    )
}
