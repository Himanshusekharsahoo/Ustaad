# Troubleshooting

Use this guide to diagnose common setup, runtime, and platform issues safely without bypassing USTAAD's safety guards.

## Installation & Environment

### Python not found / Incorrect Python version
- Verify Python `3.11+` is installed (`python --version` on Windows, `python3 --version` on Linux/macOS).
- On Windows, check available versions with `py -0p`.

### `pip` not available / `--group dev` fails
- Ensure `venv` and `pip` are available (`python -m ensurepip --upgrade` if needed).
- `--group dev` requires `pip >= 25.1`; run `python -m pip install --upgrade pip` first.

### Virtual environment activation fails
- **Windows PowerShell:** Run `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass` before `.\.venv\Scripts\Activate.ps1`, or invoke `.\.venv\Scripts\python.exe` directly.
- **Linux:** Install `python3-venv` if `python3 -m venv .venv` fails.

### `ustaad` command not found
- Confirm `.venv` is activated, or run `python -m ustaad --version`.

### Dependency installation failures / Permission denied
- Never use `sudo pip` or `--break-system-packages` on Linux. Install inside a user-owned `.venv` using a package index or local wheelhouse.

---

## Filesystem, Safety & Usage Refusals (`ExitCode 2, 3, 4`)

### Missing files or directories (`ExitCode 3`)
- Verify the target path exists and is spelled accurately. USTAAD does not create missing input files.

### Invalid arguments (`ExitCode 2`)
- Run `ustaad <toolkit> <command> --help` to inspect required arguments, option types, and valid ranges.

### Authorization refusals & Protected-path refusals (`ExitCode 4`)
- USTAAD refuses operations targeting system/protected directories or mutations without explicit confirmation. Target a project or disposable workspace directory and supply required confirmation flags where applicable.

### Existing destination / Overwrite refusal (`ExitCode 4`)
- File-writing commands (`json format`, `text normalize`, `md clean`, `scaffold create`, etc.) never overwrite existing paths. Specify a new `--output` path.

### Unsupported symbolic links, hard links, or junctions (`ExitCode 4`)
- USTAAD refuses to traverse or write through unsafe symbolic links, hard-linked regular files (`st_nlink != 1`), or Windows NTFS junctions. Point the command at the canonical, unlinked directory or file.

### Disabled Cleanup commands (`ExitCode 4`)
- `cleanup execute`, `cleanup history`, and `cleanup restore` are intentionally disabled. Use `cleanup scan` and `cleanup preview` for read-only analysis.

---

## Platform, Metadata & Toolkit Issues

### Unavailable filesystem metadata (`--created-within` on Linux)
- Standard Linux Python `os.stat_result` does not expose file birth timestamps, and USTAAD never substitutes POSIX `st_ctime` or `mtime`. Entries without birth metadata are conservatively excluded and reported under `limitations` and `warnings`.

### Invalid JSON or CSV input (`ExitCode 1` or `3`)
- Run `ustaad json validate <file>` or `ustaad csv validate <file>` to see exact line/column or structural diagnostics.

### Missing `git` executable or unsupported Git layout (`ExitCode 5` or `4`)
- Ensure `git` is installed and on `PATH` (`git --version`), and run `ustaad git` inside a valid, non-linked repository working tree.

### API connectivity failures or timeouts (`ExitCode 5` or `4`)
- `ustaad api` requires `--network` (and `--allow-host` where applicable) for live requests; use `--preview` to inspect requests offline. Increase `--timeout` within allowed bounds if a slow endpoint times out.

### Partial results (`ExitCode 6`)
- Commands that hit resource budgets (`--limit`, file/byte caps) or encounter unreadable entries report partial completion in `limitations` and `warnings`. Narrow the target directory or filter scope.

### Terminal display limitations
- Set `NO_COLOR=1` or pass `--format plain` if your terminal does not render ANSI styling cleanly. `ustaad interactive` requires a real TTY (`stdin` and `stdout`).
