from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


def expand(value: str, env: dict[str, str] | None = None) -> str:
    env = dict(os.environ if env is None else env)
    env.setdefault("ROOT", str(ROOT))
    return os.path.expandvars(value.replace("${ROOT}", str(ROOT)))


def detect_jobs() -> int:
    try:
        cpu = len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        cpu = os.cpu_count() or 1
    mem_gb = 4.0
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                mem_gb = int(line.split()[1]) / 1024 / 1024
                break
    except OSError:
        pass
    return max(1, min(cpu, int(mem_gb // 2) or 1, 32))


def sample_sysinfo() -> dict[str, str]:
    total = avail = 0
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemTotal:"):
                total = int(line.split()[1]) * 1024
            elif line.startswith("MemAvailable:"):
                avail = int(line.split()[1]) * 1024
    except OSError:
        pass
    used = max(0, total - avail)
    gb = 1024 ** 3
    return {"RAM": f"{used / gb:.1f}/{total / gb:.1f} GiB ({used / total * 100:.0f}%)" if total else "n/a"}


def load_config(path: Path | None = None, env: dict[str, str] | None = None) -> dict[str, Any]:
    env = dict(os.environ if env is None else env)
    cfg = json.loads((path or ROOT / "config.json").read_text())
    for key in ("rom_dir", "toolchain_dir", "clang_cache", "workspace", "out", "ak3_dir"):
        if cfg.get(key):
            cfg[key] = expand(cfg[key], env)
    if env.get("CLANG_DIR"):
        cfg["toolchain_dir"] = env["CLANG_DIR"]
    if env.get("CLANG_VERSION"):
        cfg["clang_version"] = env["CLANG_VERSION"]
    if env.get("KERNEL_NAME"):
        cfg["kernel_name"] = env["KERNEL_NAME"]
    if env.get("MARBLE_WORKSPACE"):
        cfg["workspace"] = env["MARBLE_WORKSPACE"]
    if env.get("ANY_KERNEL_DIR"):
        cfg["ak3_dir"] = env["ANY_KERNEL_DIR"]
    if not cfg.get("ak3_dir"):
        sibling = ROOT.parent / "AnyKernel3"
        if sibling.is_dir():
            cfg["ak3_dir"] = str(sibling)
    jobs = env.get("MARBLE_JOBS") or cfg.get("jobs", "auto")
    cfg["jobs"] = detect_jobs() if jobs in (None, "", 0, "auto") else int(jobs)
    return cfg
