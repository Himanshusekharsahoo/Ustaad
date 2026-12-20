from __future__ import annotations

from ustaad.presentation.git_workflows import workflow

PROJECT_WORKFLOW_DISPATCH = {
    "project." + name: workflow(name, "project", True)
    for name in ("detect", "structure", "dependencies", "health", "audit")
}
