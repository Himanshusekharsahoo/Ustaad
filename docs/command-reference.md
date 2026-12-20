# Command Reference & Interactive Mode

USTAAD exposes **19 toolkit groups (115 registered commands)** plus **`ustaad interactive`**.

---

## Global Options

| Option | Description |
|---|---|
| `-V`, `--version` | Show the installed USTAAD version (`0.1.0.dev0`) and exit |
| `--help` | Display help information and exit |

---

## Interactive Mode (`ustaad interactive`)

Launch menu-driven interactive mode from an interactive terminal:

```bash
ustaad interactive
```

### Terminal Requirements

- Requires both `stdin` and `stdout` to be attached to an interactive TTY.
- If invoked in a non-interactive pipe or redirected stream, USTAAD prints `Interactive mode requires an interactive terminal.` to `stderr` and exits with `ExitCode.INPUT_ERROR` (`3`).

### Navigation & Controls

| Key | Action |
|---|---|
| `Up` / `Down` | Move selection cursor up or down |
| `Home` / `End` | Jump to first or last menu item |
| `Enter` | Select toolkit, command, or action |
| `Esc` | Return to the previous screen |
| `Page Up` / `Page Down` | Scroll overflowing review or result views |
| `Q` | Quit interactive mode (`ExitCode.SUCCESS` = `0`) |
| `Ctrl+C` | Cancel immediately (`ExitCode.USER_INTERRUPTED` = `130`) |

### Interactive Workflow

1. **Root menu:** Choose one of the 19 toolkits, `Help`, `About Ustaad`, or `Exit`.
2. **Command selection:** Choose a command within the selected toolkit.
3. **Argument and option entry:** Enter required arguments and toggle or edit supported options via guided prompts.
4. **Execution review & confirmation:** Review the resolved parameters before execution; confirm to run or return (`Esc`) to adjust options.
5. **Output presentation:** View formatted results, warnings, and exit status, then repeat, return to the toolkit, or return to the root menu.
6. **Disabled commands:** Disabled commands (`cleanup execute`, `cleanup history`, `cleanup restore`) remain unavailable in interactive mode.

---

## Shared Options Reference

Not every shared option applies to every command; check `ustaad <toolkit> <command> --help` for exact per-command support:

- `--format [plain|human|json]`: Supported across toolkit commands (`human` default). Automatically suppresses ANSI color when `NO_COLOR` is set or output is non-TTY.
- `--dry-run` / `--preview`: Supported on file-writing, mutation, or network-capable commands (`json format`, `json minify`, `text normalize`, `text replace`, `text dedupe`, `md clean`, `files organize`, `files rename`, `files undo`, `api *`) to preview without side effects.
- `-o, --output <path>`: Supported on commands that produce new output files; always refuses to overwrite existing files.
- `--help`: Available on the root CLI, every toolkit group, every command, and `interactive`.

---

## Exit Codes and Error Handling

| Code | Name | Typical Causes | Recommended Action | Retry? |
|---:|---|---|---|---|
| `0` | `SUCCESS` | Operation completed cleanly | Proceed normally | N/A |
| `1` | `VALIDATION_FAILURE` | Schema, rule, checksum, or manifest check failed | Inspect findings and fix input/target | After fixing input |
| `2` | `USAGE_ERROR` | Unknown command, invalid flag, missing required option | Check `ustaad <toolkit> <command> --help` | After fixing syntax |
| `3` | `INPUT_ERROR` | Missing file/directory, unreadable input, non-TTY `interactive` | Verify path exists and is readable | After fixing input |
| `4` | `SAFETY_REFUSAL` | Existing `--output`, symlink/junction, protected path, missing `--network`/auth, disabled command | Use a safe target, new output path, or explicit authorization | After changing target/flags |
| `5` | `EXTERNAL_FAILURE` | Missing `git` binary, HTTP/network failure in `api` | Verify `git` installation or endpoint connectivity | Yes, once external issue is resolved |
| `6` | `PARTIAL_FAILURE` | Completed with skipped/unreadable entries or budget limits reached | Review `limitations`, `warnings`, and `indeterminate` items | After narrowing scope |
| `130` | `USER_INTERRUPTED` | User pressed `Ctrl+C` | None | As needed |

---

## Toolkit Index

| Toolkit | Commands | Reference |
|---|---:|---|
| `api` | 6 | [toolkits/api.md](toolkits/api.md) |
| `cleanup` | 5 | [toolkits/cleanup.md](toolkits/cleanup.md) |
| `code` | 5 | [toolkits/code.md](toolkits/code.md) |
| `csv` | 8 | [toolkits/csv.md](toolkits/csv.md) |
| `debug` | 6 | [toolkits/debug.md](toolkits/debug.md) |
| `deps` | 6 | [toolkits/deps.md](toolkits/deps.md) |
| `env` | 5 | [toolkits/env.md](toolkits/env.md) |
| `files` | 13 | [toolkits/files.md](toolkits/files.md) |
| `git` | 8 | [toolkits/git.md](toolkits/git.md) |
| `json` | 6 | [toolkits/json.md](toolkits/json.md) |
| `logs` | 5 | [toolkits/logs.md](toolkits/logs.md) |
| `md` | 5 | [toolkits/md.md](toolkits/md.md) |
| `project` | 5 | [toolkits/project.md](toolkits/project.md) |
| `scaffold` | 5 | [toolkits/scaffold.md](toolkits/scaffold.md) |
| `secrets` | 3 | [toolkits/secrets.md](toolkits/secrets.md) |
| `snapshot` | 5 | [toolkits/snapshot.md](toolkits/snapshot.md) |
| `system` | 7 | [toolkits/system.md](toolkits/system.md) |
| `text` | 7 | [toolkits/text.md](toolkits/text.md) |
| `workflow` | 5 | [toolkits/workflow.md](toolkits/workflow.md) |
