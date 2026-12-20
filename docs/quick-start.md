# Quick Start

This guide shows practical everyday commands across USTAAD's core toolkits.

## 1. Inspect Your Workspace

```bash
# Discover files larger than 10KB, sorted by size
ustaad files find . --recursive --type file --min-size 10KB --sort size --descending

# Summarize source code lines and languages
ustaad code stats .

# Extract TODO/FIXME markers from source comments
ustaad code todos .
```

## 2. Work Safely with JSON, CSV, Markdown, and Text

File-transforming commands never overwrite existing files:

```bash
# Pretty-print JSON into a new file
ustaad json format raw.json --output pretty.json

# Validate JSON strictly (including duplicate-key checks)
ustaad json validate config.json

# Inspect CSV schema and sample rows
ustaad csv inspect data.csv

# Check Markdown structure and local links
ustaad md check README.md
ustaad md links README.md --check-local

# Normalize line endings into a new output file
ustaad text normalize notes.txt --output notes_clean.txt
```

## 3. Check Git, Dependencies, Environment, and Secrets (Offline)

```bash
# Read-only Git status and repository overview
ustaad git status
ustaad git overview

# Static project detection and health
ustaad project detect .
ustaad project health .

# Scan for accidental secret patterns (output is redacted)
ustaad secrets scan .

# Inspect environment and dependency diagnostics
ustaad env doctor
ustaad deps licenses .
```

## 4. Preview Cleanup Safely

```bash
# Scan for build/cache cleanup candidates (read-only)
ustaad cleanup scan .

# Preview a cleanup plan without modifying files
ustaad cleanup preview .
```

> **Note:** `cleanup execute`, `cleanup history`, and `cleanup restore` remain disabled in `0.1.0.dev0`.

## 5. Use Interactive Mode

```bash
ustaad interactive
```

## 6. Pipe JSON Output into Scripts

```bash
ustaad system info --format json
```
