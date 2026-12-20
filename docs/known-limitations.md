# Known Limitations

USTAAD fails closed and reports incomplete or unavailable data honestly rather than guessing or fabricating results.

## Product Status & Command Availability

- **Pre-release status:** USTAAD is at version `0.1.0.dev0`. It is not yet published on PyPI.
- **Registered vs. usable commands:** Of the 115 registered toolkit commands, **112** are active and **3** (`cleanup execute`, `cleanup history`, `cleanup restore`) are intentionally disabled.

## Cleanup Toolkit

- `cleanup scan` and `cleanup preview` are active and strictly read-only.
- `cleanup execute`, `cleanup history`, and `cleanup restore` remain disabled pending full transaction and recovery acceptance.
- Internal reversible-relocation helpers are not publicly accessible CLI features.
- USTAAD makes no guaranteed storage reclamation or permanent deletion claims.

## Filesystem & Metadata Behavior

- **Creation timestamps:** Windows (Python 3.11 via `st_ctime`/`st_ctime_ns`; Python 3.12+ via `st_birthtime`) and macOS (`st_birthtime`) expose creation timestamps on supported filesystems. Linux Python's standard `stat` interface does not expose birth timestamps; USTAAD **never** substitutes POSIX `st_ctime` or `mtime` for creation time, and `--created-within` conservatively excludes entries lacking birth metadata while reporting the limitation.
- **Symbolic links and junctions:** `files validate` classifies symbolic links under `FV009` and Windows NTFS junctions / unsupported reparse points under `FV010`. Traversal and mutation commands refuse unsafe links and hard-linked files (`st_nlink != 1`).
- **Protected paths & authorization:** Operations targeting protected system paths or outside authorized roots are refused.
- **Partial traversal:** Resource budgets and unreadable entries produce explicit partial/indeterminate reporting rather than silent omission.

## System Diagnostics

- On platforms where `psutil.cpu_freq` is absent or unavailable (such as certain macOS environments), `system info` reports `frequency_mhz` as `null` rather than fabricating a value.
- `system ports` reports `available: false` if OS permissions deny socket enumeration.

## Git Toolkit

- Strictly read-only (`status`, `overview`, `history`, `branches`, `staged`, `large`, `contributors`, `stats`).
- Requires `git` on `PATH`; subject to repository-layout validation, history-analysis limits, and bounded output caps.

## API Toolkit

- `ustaad api` is the network-dependent exception to USTAAD's offline-first design and requires explicit `--network` authorization for live HTTP requests.
- Use `--preview` for offline request inspection without network calls.
- Bounded timeouts and payload limits apply; sensitive headers/credentials should be handled carefully.

## Offline-First & Cross-Platform Scope

- Installing USTAAD from source or wheel requires access to dependencies (`typer`, `rich`, `platformdirs`, `psutil`, `httpx`) via a package index or local wheelhouse.
- Passing CI across Windows, Ubuntu, and macOS (Python 3.11–3.13) verifies tested workflows on those environments, not unrestricted support for every custom filesystem or OS configuration.
