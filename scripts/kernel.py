from __future__ import annotations

import gzip
import re
import shutil
import subprocess
from pathlib import Path


def run_cmd(cmd: list[str], cwd: Path | None = None, env: dict[str, str] | None = None,
            log_file=None, check: bool = True, input_bytes: bytes | None = None,
            echo: bool = False) -> int:
    if input_bytes is not None:
        res = subprocess.run(cmd, cwd=cwd, env=env, input=input_bytes,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        if res.stdout:
            text = res.stdout.decode("utf-8", errors="replace")
            if log_file:
                log_file.write(text)
                log_file.flush()
            if echo:
                print(text, end="", flush=True)
        rc = res.returncode
    else:
        proc = subprocess.Popen(cmd, cwd=cwd, env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, bufsize=1)
        assert proc.stdout is not None
        for line in proc.stdout:
            if log_file:
                log_file.write(line)
                log_file.flush()
            if echo:
                print(line, end="", flush=True)
        rc = proc.wait()
    if check and rc != 0:
        raise RuntimeError(f"command exited {rc}: {' '.join(cmd)}")
    return rc


def sync_kernel(target: Path, url: str, branch: str, fetch: bool = False, log_file=None) -> None:
    need_clone = not (target / ".git").is_dir()
    if not need_clone:
        cur = subprocess.run(
            ["git", "-C", str(target), "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True, text=True).stdout.strip()
        if cur and cur != "HEAD" and cur != branch:
            need_clone = True
    if need_clone:
        if target.exists():
            shutil.rmtree(target)
        target.parent.mkdir(parents=True, exist_ok=True)
        print(f"  -> cloning {url} ({branch}) into {target}", flush=True)
        run_cmd(["git", "clone", "--progress", "--depth", "1", "-b", branch, url, str(target)],
                log_file=log_file, echo=True)
        return
    if not fetch:
        print(f"  -> using existing {target} (pass --fetch to pull)", flush=True)
        return
    print(f"  -> fetching origin/{branch} in {target}", flush=True)
    run_cmd(["git", "-C", str(target), "fetch", "--progress", "origin", branch, "--depth", "1"],
            log_file=log_file, check=False, echo=True)
    local = subprocess.run(["git", "-C", str(target), "rev-parse", "HEAD"],
                           capture_output=True, text=True).stdout.strip()
    remote = subprocess.run(["git", "-C", str(target), "rev-parse", "FETCH_HEAD"],
                            capture_output=True, text=True).stdout.strip()
    if remote and local != remote:
        run_cmd(["git", "-C", str(target), "reset", "--hard", "FETCH_HEAD"], log_file=log_file)


def last_commit(repo: Path) -> dict[str, dict[str, str]]:
    if not (repo / ".git").is_dir():
        return {}
    def _g(*args: str) -> str:
        r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
        return r.stdout.strip() if r.returncode == 0 else ""
    sha = _g("log", "-1", "--format=%h")
    if not sha:
        return {}
    return {"Kernel": {
        "sha": sha,
        "subject": _g("log", "-1", "--format=%s"),
        "author": _g("log", "-1", "--format=%an"),
        "date": _g("log", "-1", "--format=%cs"),
    }}


def parse_kernel_version(makefile: Path) -> str:
    vals: dict[str, str] = {}
    for line in makefile.read_text().splitlines()[:15]:
        m = re.match(r"^(VERSION|PATCHLEVEL|SUBLEVEL)\s*=\s*(\d+)", line)
        if m:
            vals[m.group(1)] = m.group(2)
    return f"{vals.get('VERSION', '6')}.{vals.get('PATCHLEVEL', '6')}.{vals.get('SUBLEVEL', '0')}"


def kmake_args(jobs: int, extra: list[str]) -> list[str]:
    return [
        "make", f"-j{jobs}", "O=out", "ARCH=arm64",
        "CC=clang", "LD=ld.lld", "AR=llvm-ar", "NM=llvm-nm",
        "OBJCOPY=llvm-objcopy", "OBJDUMP=llvm-objdump", "STRIP=llvm-strip",
        "LLVM=1", "LLVM_IAS=1", "TARGET_PRODUCT=marble",
        *extra,
    ]


def ensure_image_gz(boot_dir: Path) -> Path:
    image_gz = boot_dir / "Image.gz"
    if not image_gz.exists() and (boot_dir / "Image").exists():
        with (boot_dir / "Image").open("rb") as fi, gzip.open(image_gz, "wb") as fo:
            shutil.copyfileobj(fi, fo)
    return image_gz
