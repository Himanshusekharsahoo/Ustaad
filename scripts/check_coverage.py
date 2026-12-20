"""Enforce independent DEC-043 coverage gates from coverage.py JSON."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

CRITICAL_MODULES = {
    "src/ustaad/__init__.py",
    "src/ustaad/__main__.py",
    "src/ustaad/cli.py",
    "src/ustaad/commands/__init__.py",
    "src/ustaad/commands/code.py",
    "src/ustaad/commands/json.py",
    "src/ustaad/commands/logs.py",
    "src/ustaad/commands/markdown.py",
    "src/ustaad/commands/text.py",
    "src/ustaad/config/__init__.py",
    "src/ustaad/core/__init__.py",
    "src/ustaad/core/contracts.py",
    "src/ustaad/core/files.py",
    "src/ustaad/core/json_codec.py",
    "src/ustaad/core/limits.py",
    "src/ustaad/core/paths.py",
    "src/ustaad/core/policy.py",
    "src/ustaad/core/process.py",
    "src/ustaad/core/protection.py",
    "src/ustaad/core/registry.py",
    "src/ustaad/core/reporting.py",
    "src/ustaad/core/traversal.py",
    "src/ustaad/exit_codes.py",
    "src/ustaad/utilities/__init__.py",
    "src/ustaad/utilities/code/__init__.py",
    "src/ustaad/utilities/code/classification.py",
    "src/ustaad/utilities/code/engine.py",
    "src/ustaad/utilities/code/languages.py",
    "src/ustaad/utilities/logs/__init__.py",
    "src/ustaad/utilities/logs/engine.py",
    "src/ustaad/utilities/json/__init__.py",
    "src/ustaad/utilities/json/_common.py",
    "src/ustaad/utilities/json/diff.py",
    "src/ustaad/utilities/json/format.py",
    "src/ustaad/utilities/json/minify.py",
    "src/ustaad/utilities/json/query.py",
    "src/ustaad/utilities/json/stats.py",
    "src/ustaad/utilities/json/validate.py",
    "src/ustaad/utilities/markdown/__init__.py",
    "src/ustaad/utilities/markdown/_common.py",
    "src/ustaad/utilities/markdown/check.py",
    "src/ustaad/utilities/markdown/clean.py",
    "src/ustaad/utilities/markdown/links.py",
    "src/ustaad/utilities/markdown/stats.py",
    "src/ustaad/utilities/markdown/toc.py",
    "src/ustaad/utilities/text/__init__.py",
    "src/ustaad/utilities/text/_common.py",
    "src/ustaad/utilities/text/dedupe.py",
    "src/ustaad/utilities/text/diff.py",
    "src/ustaad/utilities/text/encoding.py",
    "src/ustaad/utilities/text/normalize.py",
    "src/ustaad/utilities/text/replace.py",
    "src/ustaad/utilities/text/search.py",
    "src/ustaad/utilities/text/stats.py",
}


def _ratio(covered: int, total: int, threshold: int, label: str) -> bool:
    if total == 0:
        raise SystemExit(f"{label}: empty denominator")
    print(f"{label}: {covered}/{total} ({covered / total:.3%})")
    if covered * 100 < threshold * total:
        print(f"{label}: below {threshold}% threshold")
        return False
    return True


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("coverage_json", type=Path)
    args = parser.parse_args()
    data = json.loads(args.coverage_json.read_text(encoding="utf-8"))
    files = {name.replace("\\", "/"): value for name, value in data["files"].items()}
    if not files:
        raise SystemExit("coverage: no measured files")
    missing = sorted(CRITICAL_MODULES - files.keys())
    if missing:
        raise SystemExit("coverage: missing critical modules: " + ", ".join(missing))

    def totals(names: set[str]) -> tuple[int, int, int, int]:
        statements = covered_statements = branches = covered_branches = 0
        for name in names:
            summary = files[name]["summary"]
            statements += summary["num_statements"]
            covered_statements += summary["covered_lines"]
            branches += summary["num_branches"]
            covered_branches += summary["covered_branches"]
        return statements, covered_statements, branches, covered_branches

    all_totals = totals(set(files))
    critical_totals = totals(CRITICAL_MODULES)
    results = (
        _ratio(all_totals[1], all_totals[0], 80, "overall statements"),
        _ratio(all_totals[3], all_totals[2], 70, "overall branches"),
        _ratio(critical_totals[1], critical_totals[0], 90, "critical statements"),
        _ratio(critical_totals[3], critical_totals[2], 80, "critical branches"),
    )
    if not all(results):
        raise SystemExit("coverage: one or more thresholds were not met")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
