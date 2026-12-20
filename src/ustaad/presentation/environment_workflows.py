from __future__ import annotations

from ustaad.presentation.git_workflows import workflow

ENV_WORKFLOW_DISPATCH = {
    "env." + name: workflow(name, "env", True)
    for name in ("check", "compare", "missing", "dependencies", "doctor")
}
