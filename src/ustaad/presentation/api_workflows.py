from __future__ import annotations

# Interactive API workflows never enable network access implicitly.
# pyright: reportCallIssue=false, reportReturnType=false
from collections.abc import Callable

from ustaad.core import Effect, Mode
from ustaad.core.contracts import Grants
from ustaad.presentation.text_workflows import FieldPrompt, WorkflowHost, WorkflowReturn


def _workflow(name: str) -> Callable[[WorkflowHost], WorkflowReturn]:
    def run(host: WorkflowHost) -> WorkflowReturn:
        prompt = "Authorized URL or local input path:"
        if name == "test":
            prompt = "API test definition JSON path:"
        values, code = host.prompt_fields(
            "USTAAD / API",
            name.upper(),
            (FieldPrompt(prompt),),
            initial=("",),
        )
        if code is not None or values is None:
            return None, code
        target = values[0]
        network = False
        if target.casefold().startswith(("http://", "https://")):
            consent, code = host.prompt_fields(
                "USTAAD / API",
                "NETWORK AUTHORIZATION",
                (
                    FieldPrompt(
                        "Type YES to authorize a localhost request:", is_path=False
                    ),
                ),
                initial=("",),
            )
            if code is not None or consent is None:
                return None, code
            network = consent[0].strip().casefold() in {"yes", "y"}
        path = (
            host.cwd
            if target.casefold().startswith(("http://", "https://"))
            else (host.cwd / target).resolve()
        )
        effects = {Effect.READ}
        if network:
            effects.add(Effect.NETWORK)
        result = host.execute(
            "api." + name,
            {"target": target},
            Mode.EXECUTE if network else Mode.INSPECT,
            Grants(frozenset(effects), frozenset({path}), True),
        )
        nav, exit_code = host.show_result(result, "Run another API operation")
        return nav, exit_code

    return run


API_WORKFLOW_DISPATCH = {
    "api." + name: _workflow(name)
    for name in ("request", "test", "health", "compare", "validate", "benchmark")
}
