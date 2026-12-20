# Security Policy

## Security-First Principles

USTAAD is designed as an offline-first, safety-first command-line toolkit:

- **No telemetry or hidden network calls:** Local toolkits operate offline. Network access is restricted to explicitly authorized `ustaad api` operations.
- **Read-only by default:** Inspection and analysis commands do not modify user files.
- **Non-overwriting outputs:** File-writing commands (such as `json format`, `text normalize`, and `scaffold create`) refuse to overwrite existing destinations.
- **Link and boundary protection:** Operations check path identity, refuse unsafe symbolic links or junctions, and block traversal into protected system directories.
- **Redacted secret scanning:** The `secrets` toolkit masks matched secret material in its output rather than printing raw credentials.
- **Stream separation:** Structured data is written to `stdout`; errors and diagnostics are written to `stderr`.

## Current Safety Boundaries

- Public `cleanup execute`, `cleanup history`, and `cleanup restore` commands remain disabled.
- Configuration files cannot grant mutation, subprocess, or network permissions.
- No arbitrary code execution is performed when inspecting projects, templates, or workflows.

## Reporting a Vulnerability

This repository is currently in pre-release (`0.1.0.dev0`) development. If you discover a security concern or unsafe filesystem behavior:

1. Do **not** open a public issue or share sensitive reproduction material publicly.
2. Document the affected command or module, minimal reproduction steps, and observed impact.
3. Report the finding privately to the repository maintainer through direct project communication channels.

## Sensitive Data Handling

- Never commit `.env` files, private keys (`*.pem`, `*.key`), or real credentials.
- Use clearly synthetic dummy values in test fixtures and examples.
