"""Bounded, read-only host diagnostics backed by psutil."""

# psutil responses are dynamic and platform-dependent; unavailable values stay None.
# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false, reportArgumentType=false, reportUnknownMemberType=false, reportAttributeAccessIssue=false, reportGeneralTypeIssues=false, reportUnknownLambdaType=false
from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
import time
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psutil

from ustaad.core.contracts import CommandResult, ExecutionContext, Finding

MAX_ITEMS = 200
TOOL_SPECS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "python": ((sys.executable,), ("--version",)),
    "node": (("node",), ("--version",)),
    "java": (("java",), ("-version",)),
    "git": (("git",), ("--version",)),
    "docker": (("docker",), ("--version",)),
    "pip": (("pip", "pip3"), ("--version",)),
    "npm": (("npm",), ("--version",)),
    "yarn": (("yarn",), ("--version",)),
    "cargo": (("cargo",), ("--version",)),
    "go": (("go",), ("version",)),
    "rustc": (("rustc",), ("--version",)),
    "psql": (("psql",), ("--version",)),
    "sqlite3": (("sqlite3",), ("--version",)),
    "make": (("make",), ("--version",)),
}


def _result(
    ctx: ExecutionContext,
    message: str,
    data: dict[str, object],
    findings: tuple[Finding, ...] = (),
) -> CommandResult:
    return CommandResult(
        ctx.command_id,
        message=message,
        data=tuple(data.items()),
        findings=findings,
        summary_items=tuple(
            (k, str(v)) for k, v in data.items() if isinstance(v, (str, int, bool))
        ),
    )


def _safe_call(fn: Any, default: object = None) -> object:
    try:
        return fn()
    except (
        psutil.AccessDenied,
        psutil.NoSuchProcess,
        psutil.ZombieProcess,
        OSError,
        ValueError,
        RuntimeError,
    ):
        return default


def _cpu_frequency_mhz() -> float | None:
    cpu_freq = getattr(psutil, "cpu_freq", None)
    if not callable(cpu_freq):
        return None
    freq = _safe_call(cpu_freq)
    if freq is None:
        return None
    current = getattr(freq, "current", None)
    return (
        float(current)
        if isinstance(current, (int, float)) and not isinstance(current, bool)
        else None
    )


def _boot_time() -> float | None:
    value = _safe_call(psutil.boot_time)
    return float(value) if isinstance(value, (int, float)) else None


def run_info(ctx: ExecutionContext, **_: object) -> CommandResult:
    boot = _boot_time()
    indicators: list[str] = []
    if Path("/.dockerenv").exists() or Path("/run/.containerenv").exists():
        indicators.append("container-marker")
    if os.environ.get("WSL_INTEROP"):
        indicators.append("wsl-indicator")
    data = {
        "os": {
            "system": platform.system(),
            "release": platform.release(),
            "version": platform.version(),
            "machine": platform.machine(),
            "architecture": platform.architecture()[0],
        },
        "cpu": {
            "physical_cores": psutil.cpu_count(logical=False),
            "logical_cores": psutil.cpu_count(logical=True),
            "processor": platform.processor(),
            "frequency_mhz": _cpu_frequency_mhz(),
        },
        "uptime_seconds": max(0.0, time.time() - boot) if boot is not None else None,
        "boot_time": datetime.fromtimestamp(boot, UTC).isoformat()
        if boot is not None
        else None,
        "python": {
            "version": platform.python_version(),
            "implementation": platform.python_implementation(),
            "executable": sys.executable,
        },
        "virtualization_indicators": indicators,
    }
    return _result(ctx, "System information collected.", data)


def run_disk(
    ctx: ExecutionContext,
    path_filter: str | None = None,
    low_threshold: float = 10.0,
    **_: object,
) -> CommandResult:
    mounts: list[dict[str, object]] = []
    findings: list[Finding] = []
    try:
        partitions = psutil.disk_partitions(all=False)
    except (OSError, PermissionError):
        partitions = []
    for partition in partitions[:MAX_ITEMS]:
        if (
            path_filter
            and path_filter.casefold() not in partition.mountpoint.casefold()
        ):
            continue
        usage = _safe_call(lambda p=partition.mountpoint: psutil.disk_usage(p))
        if usage is None:
            mounts.append(
                {
                    "mountpoint": partition.mountpoint,
                    "fstype": partition.fstype,
                    "available": False,
                }
            )
            continue
        percent = float(usage.percent)
        item = {
            "mountpoint": partition.mountpoint,
            "fstype": partition.fstype,
            "total_bytes": usage.total,
            "used_bytes": usage.used,
            "free_bytes": usage.free,
            "percent": percent,
            "available": True,
        }
        mounts.append(item)
        if percent >= 100.0 - low_threshold:
            findings.append(Finding("low-storage", "warning", partition.mountpoint))
    return _result(
        ctx,
        "Disk information collected.",
        {
            "mounts": mounts,
            "low_threshold_percent_free": low_threshold,
            "mount_count": len(mounts),
        },
        tuple(findings),
    )


def _process_record(
    proc: psutil.Process, sample_cpu: bool = False
) -> dict[str, object] | None:
    try:
        with proc.oneshot():
            memory = proc.memory_info()
            cpu = proc.cpu_percent(interval=0.01) if sample_cpu else None
            return {
                "pid": proc.pid,
                "name": proc.name(),
                "status": proc.status(),
                "cpu_percent": cpu,
                "cpu_sampled": sample_cpu,
                "memory_rss_bytes": memory.rss,
                "memory_percent": proc.memory_percent(),
            }
    except (psutil.AccessDenied, psutil.NoSuchProcess, psutil.ZombieProcess, OSError):
        return None


def run_memory(ctx: ExecutionContext, limit: int = 10, **_: object) -> CommandResult:
    virtual = _safe_call(psutil.virtual_memory)
    swap = _safe_call(psutil.swap_memory)
    records: list[dict[str, object]] = []
    try:
        for proc in psutil.process_iter():
            record = _process_record(proc)
            if record is not None:
                records.append(record)
    except (OSError, psutil.Error):
        pass
    records.sort(key=lambda item: int(item["memory_rss_bytes"]), reverse=True)
    data = {
        "memory": {
            "total_bytes": virtual.total,
            "available_bytes": virtual.available,
            "used_bytes": virtual.used,
            "percent": virtual.percent,
        }
        if virtual is not None
        else None,
        "swap": {
            "total_bytes": swap.total,
            "used_bytes": swap.used,
            "free_bytes": swap.free,
            "percent": swap.percent,
        }
        if swap is not None
        else None,
        "pressure": "high"
        if virtual is not None and virtual.percent >= 90
        else ("normal" if virtual is not None else None),
        "top_processes": records[: max(1, min(limit, MAX_ITEMS))],
    }
    return _result(ctx, "Memory information collected.", data)


def run_ports(
    ctx: ExecutionContext,
    port: int | None = None,
    protocol: str | None = None,
    **_: object,
) -> CommandResult:
    rows: list[dict[str, object]] = []
    try:
        connections = psutil.net_connections(kind="inet")
    except (psutil.AccessDenied, OSError, RuntimeError):
        return _result(
            ctx,
            "Port information is unavailable due to access restrictions.",
            {"available": False, "listeners": []},
            (Finding("port-access-denied", "warning"),),
        )
    for conn in connections:
        is_tcp = conn.type == __import__("socket").SOCK_STREAM
        is_udp = conn.type == __import__("socket").SOCK_DGRAM
        if not ((is_tcp and conn.status == psutil.CONN_LISTEN) or is_udp):
            continue
        local = conn.laddr
        address = getattr(local, "ip", "") if local else ""
        local_port = getattr(local, "port", None) if local else None
        if port is not None and local_port != port:
            continue
        proto = "tcp" if is_tcp else "udp"
        if protocol and protocol.casefold() != proto:
            continue
        name = None
        if conn.pid:
            with suppress(psutil.Error, OSError):
                name = psutil.Process(conn.pid).name()
        rows.append(
            {
                "protocol": proto,
                "address": address,
                "port": local_port,
                "family": str(conn.family),
                "pid": conn.pid,
                "process": name,
                "binding": "loopback"
                if address in {"127.0.0.1", "::1", "localhost"}
                else "non-loopback",
            }
        )
        if len(rows) >= MAX_ITEMS:
            break
    return _result(
        ctx,
        "Listening ports collected.",
        {
            "available": True,
            "listeners": rows,
            "non_loopback_is_not_public_exposure": True,
        },
    )


def run_processes(
    ctx: ExecutionContext,
    name: str | None = None,
    status: str | None = None,
    sort: str = "pid",
    limit: int = 50,
    **_: object,
) -> CommandResult:
    rows: list[dict[str, object]] = []
    try:
        for proc in psutil.process_iter():
            record = _process_record(proc, sample_cpu=True)
            if record is None:
                continue
            if name and name.casefold() not in str(record["name"]).casefold():
                continue
            if status and record["status"] != status:
                continue
            rows.append(record)
    except (OSError, psutil.Error):
        pass
    key = {
        "pid": lambda x: int(x["pid"]),
        "name": lambda x: str(x["name"]).casefold(),
        "cpu": lambda x: float(x["cpu_percent"] or 0),
        "memory": lambda x: int(x["memory_rss_bytes"]),
    }.get(sort, lambda x: int(x["pid"]))
    rows.sort(key=key, reverse=sort in {"cpu", "memory"})
    return _result(
        ctx,
        "Process inventory collected.",
        {
            "processes": rows[: max(1, min(limit, MAX_ITEMS))],
            "total_observed": len(rows),
            "cpu_measurement": "sampled over a bounded interval",
        },
    )


def _probe(name: str, ctx: ExecutionContext) -> dict[str, object]:
    candidates, args = TOOL_SPECS[name]
    resolved = None
    for candidate in candidates:
        path = candidate if os.path.isabs(candidate) else shutil.which(candidate)
        if path:
            resolved = Path(path).resolve()
            break
    if resolved is None:
        return {"available": False, "version": None}
    if name != "python" and resolved.is_relative_to(ctx.root.resolve()):
        return {
            "available": False,
            "version": None,
            "reason": "project-local executable refused",
        }
    try:
        completed = subprocess.run(
            [str(resolved), *args],
            shell=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=2,
            cwd=str(ctx.root),
            env={
                "PATH": os.environ.get("PATH", ""),
                "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
            },
            check=False,
        )
        output = (
            completed.stdout[:4096].decode("utf-8", errors="replace").splitlines()[0]
            if completed.stdout
            else ""
        )
        return {
            "available": completed.returncode == 0,
            "version": output[:256] if completed.returncode == 0 else None,
        }
    except (OSError, subprocess.TimeoutExpired):
        return {"available": False, "version": None, "reason": "probe-unavailable"}


def run_tools(
    ctx: ExecutionContext, tools: tuple[str, ...] = (), **_: object
) -> CommandResult:
    selected = tools or tuple(TOOL_SPECS)
    data = {name: _probe(name, ctx) for name in selected if name in TOOL_SPECS}
    return _result(
        ctx,
        "Development tools inspected.",
        {"tools": data, "unavailable_are_not_failures": True},
    )


def run_doctor(
    ctx: ExecutionContext, ports: bool = False, **options: object
) -> CommandResult:
    info = run_info(ctx)
    memory = run_memory(ctx, limit=5)
    disk = run_disk(ctx)
    tools = run_tools(ctx)
    findings = list(disk.findings)
    if ports:
        findings.extend(run_ports(ctx).findings)
    recommendations = (
        ["Review low-storage mounts."]
        if any(f.kind == "low-storage" for f in findings)
        else []
    )
    return _result(
        ctx,
        "System doctor report complete.",
        {
            "severity_counts": {
                level: sum(f.severity == level for f in findings)
                for level in ("error", "warning", "info")
            },
            "recommendations": recommendations,
            "info": dict(info.data),
            "memory": dict(memory.data),
            "disk": dict(disk.data),
            "tools": dict(tools.data),
            "ports_checked": ports,
        },
        tuple(findings),
    )
