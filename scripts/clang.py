from __future__ import annotations

import os
import re
import shutil
import subprocess
import tarfile
import urllib.request
from pathlib import Path


def download(url: str, dest: Path, timeout: int = 60) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    headers = {"User-Agent": "marble-kernel-builds"}
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp, dest.open("wb") as out:
        shutil.copyfileobj(resp, out)


def rom_clang_version(rom_dir: Path | None) -> str:
    if not rom_dir:
        return ""
    global_go = rom_dir / "build" / "soong" / "cc" / "config" / "global.go"
    if not global_go.is_file():
        return ""
    m = re.search(r'ClangDefaultVersion\s*=\s*"(clang-r\d+)"', global_go.read_text())
    return m.group(1) if m else ""


def find_aosp_clang(
    toolchain_dir: Path,
    preferred: str = "",
    rom_dir: Path | None = None,
    clang_url: str = "",
    cache_dir: Path | None = None,
) -> tuple[Path, str]:
    def _ok(d: Path) -> bool:
        b = d / "bin" / "clang"
        return b.is_file() and os.access(b, os.X_OK)

    target_tag = preferred or rom_clang_version(rom_dir)
    chosen: Path | None = None
    if _ok(toolchain_dir):
        chosen = toolchain_dir
    elif toolchain_dir.is_dir():
        for tag in (preferred, rom_clang_version(rom_dir)):
            if tag and _ok(toolchain_dir / tag):
                chosen = toolchain_dir / tag
                break
        if chosen is None:
            cands = sorted(
                (p for p in toolchain_dir.iterdir()
                 if p.is_dir() and p.name.startswith("clang-r") and _ok(p)),
                key=lambda p: p.name,
            )
            if cands:
                chosen = cands[-1]
    if chosen is None and cache_dir:
        cached = cache_dir / (target_tag or "aosp-clang")
        if _ok(cached):
            chosen = cached
        elif clang_url:
            if cached.exists():
                shutil.rmtree(cached)
            cached.mkdir(parents=True, exist_ok=True)
            archive = cache_dir / f"{cached.name}.tar.gz"
            download(clang_url, archive, timeout=600)
            try:
                with tarfile.open(archive, "r:gz") as tf:
                    tf.extractall(cached)
            finally:
                archive.unlink(missing_ok=True)
            if _ok(cached):
                chosen = cached
    if chosen is None:
        raise RuntimeError(f"AOSP clang not found in {toolchain_dir} (set CLANG_DIR or clang_url)")
    ver = subprocess.run([str(chosen / "bin" / "clang"), "--version"], capture_output=True, text=True)
    first = (ver.stdout.splitlines() or [chosen.name])[0]
    first = re.sub(r"[<>]", "", re.sub(r"\s+", " ", first)).strip()
    return chosen, first
