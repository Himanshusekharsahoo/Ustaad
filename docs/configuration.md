# Configuration

USTAAD supports layered TOML configuration for output preferences, traversal exclusions, and resource limits. Configuration files **cannot** grant mutation, subprocess, or network permissions.

## Configuration Layers and Precedence

Settings are merged in increasing order of precedence (later layers override earlier ones):

1. **Built-in defaults**
2. **User configuration** (resolved via `platformdirs` user config directory)
3. **Project configuration** (`.ustaad.toml`, discovered upward up to 8 directory levels and bounded by `.git` or `pyproject.toml`)
4. **Explicit configuration file** (if provided)
5. **CLI flags** (for example `--format json`)

## Supported TOML Keys

Only the following tables and keys are accepted:

```toml
[output]
format = "human"   # "human" or "json"
color = "auto"     # "auto" or "never"
quiet = false      # true or false

[traversal]
exclude = ["build", "dist"]  # relative directory/file names (no wildcards)

[limits]
files = 10000      # positive integer within safety cap
```

## Safety Constraints

- Configuration files must be regular, non-linked files (`st_nlink == 1`, not symbolic links or junctions) within `64 KiB`.
- Any attempt to set authority-bypassing keys (such as `apply`, `allow_network`, `allow_write`, `execute`, `recursive`, `yes`, or `shell`) is rejected with `ExitCode.SAFETY_REFUSAL` (`4`).
- `NO_COLOR` in the environment disables ANSI color output.
