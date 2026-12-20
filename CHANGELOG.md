# Changelog

All notable changes to USTAAD will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- Core CLI architecture (`ustaad` console entry point and `python -m ustaad` module entry point) with `Typer` + `Rich`, non-TTY ANSI suppression, and standardized 8-code `ExitCode` contract (`0..6`, `130`).
- Safety-first filesystem and execution core (`src/ustaad/core/`): read-only defaults, path identity and link/junction checks, protected-path guards, resource budgets, and transaction journals.
- Layered TOML configuration (`src/ustaad/config/`) supporting user, project, explicit, and CLI overrides without allowing configuration files to grant mutation or network authority.
- **19 registered toolkit groups (115 commands)** plus **`interactive`** mode:
  - `api` (6), `cleanup` (5; `scan` and `preview` active, `execute`/`history`/`restore` disabled), `code` (5), `csv` (8), `debug` (6), `deps` (6), `env` (5), `files` (13), `git` (8), `json` (6), `logs` (5), `md` (5), `project` (5), `scaffold` (5), `secrets` (3), `snapshot` (5), `system` (7), `text` (7), `workflow` (5).
- Cross-platform GitHub Actions CI matrix across Windows, Ubuntu, and macOS on Python 3.11, 3.12, and 3.13.
- Official product documentation structure under `docs/` and updated root documentation (`README.md`, `CONTRIBUTING.md`, `SECURITY.md`, `CHANGELOG.md`).
