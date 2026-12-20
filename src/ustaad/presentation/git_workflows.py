"""Interactive workflows for read-only Git Toolkit commands."""
# ruff: noqa
# pyright: reportCallIssue=false, reportReturnType=false, reportUnusedImport=false

from __future__ import annotations
from collections.abc import Callable
from ustaad.commands.git import GIT_DESCRIPTORS
from ustaad.presentation.text_workflows import FieldPrompt, WorkflowHost, WorkflowReturn


def workflow(
    command: str, prefix: str = "git", recursive: bool = False
) -> Callable[[WorkflowHost], WorkflowReturn]:
    def run(host: WorkflowHost) -> WorkflowReturn:
        values, code = host.prompt_fields(
            f"USTAAD / {prefix.upper()}",
            command.upper(),
            (FieldPrompt("Repository path:"),),
            initial=(".",),
        )
        if code is not None or values is None:
            return None, code
        from pathlib import Path
        from ustaad.core import Effect, Mode
        from ustaad.core.contracts import Grants

        target = (host.cwd / values[0]).resolve()
        result = host.execute(
            prefix + "." + command,
            {"target": values[0]},
            Mode.INSPECT,
            Grants(frozenset({Effect.READ}), frozenset({target}), recursive),
        )
        nav, exit_code = host.show_result(
            result, f"Run another {prefix.title()} operation"
        )
        return nav, exit_code

    return run


GIT_WORKFLOW_DISPATCH = {"git." + d.name: workflow(d.name) for d in GIT_DESCRIPTORS}
