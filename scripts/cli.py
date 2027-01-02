#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import clang
import config
import images as images_mod
import kernel
import ksu as ksu_mod
import pack
import telegram


def _write_progress(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    tmp.replace(path)


def run_build(cfg: dict[str, Any], *, ksu: bool = True, fetch: bool = False,
              skip_pack: bool = False, no_notify: bool = False,
              kernel_name: str | None = None, jobs: int | None = None) -> int:
    if jobs:
        cfg["jobs"] = jobs
    started = datetime.now(timezone.utc)
    ws = Path(cfg["workspace"])
    out_dir = Path(cfg["out"])
    log_path = out_dir / "logs" / "compile.log"
    progress_path = out_dir / "progress.json"
    kernel_src = ws / "marble-kernel"
    log_path.parent.mkdir(parents=True, exist_ok=True)

    kname = kernel_name or cfg.get("kernel_name", "eriprjkt-xms")
    localver = cfg.get("localversion", "-{kernel_name}").format(kernel_name=kname)
    root_variant = "KernelSU-Next + SuSFS" if ksu else "None"
    buttons = list(cfg.get("links", {}).items())[:2]
    notifier = telegram.shared() if not no_notify else None
    meta: dict[str, str] = {"Root": root_variant}
    total = 5

    def update(phase: str, step: int, kind: str = "start", details: str = "") -> None:
        pct = round(step / total * 100, 1)
        print(f"[{step}/{total}] {phase}" + (f" — {details}" if details and kind != "failure" else ""), flush=True)
        _write_progress(progress_path, {
            "phase": phase, "running": kind == "start",
            "done": step, "total": total, "percent": pct,
            "error": details if kind == "failure" else "",
        })
        if notifier and notifier.enabled:
            elapsed = int((datetime.now(timezone.utc) - started).total_seconds())
            card = telegram.card_html(
                kind, phase, elapsed, details, started,
                percent=pct, done=step, total=total,
                summary={**config.sample_sysinfo(), **meta},
                commits=kernel.last_commit(kernel_src),
                device=cfg.get("device", "marble"),
            )
            if notifier.message_id is None:
                notifier.send_now(card, buttons)
            else:
                notifier.edit_now(card, buttons)

    update("queued", 0)
    with log_path.open("w") as log:
        try:
            rom_dir = Path(cfg["rom_dir"]) if cfg.get("rom_dir") else None
            cache_dir = Path(cfg["clang_cache"]) if cfg.get("clang_cache") else None
            clang_dir, compiler = clang.find_aosp_clang(
                Path(cfg["toolchain_dir"]),
                preferred=cfg.get("clang_version", ""),
                rom_dir=rom_dir,
                clang_url=cfg.get("clang_url", ""),
                cache_dir=cache_dir,
            )
            meta["Compiler"] = compiler
            update("aosp clang", 1, details=compiler)

            update("sync kernel", 2)
            kernel.sync_kernel(kernel_src, cfg["kernel_repo"]["url"], cfg["kernel_repo"]["branch"],
                               fetch=fetch, log_file=log)
            kernel.run_cmd(["git", "-C", str(kernel_src), "reset", "--hard", "HEAD"], log_file=log)
            kernel.run_cmd(["git", "-C", str(kernel_src), "clean", "-ffdx", "-e", "out"], log_file=log)
            shutil.rmtree(kernel_src / "out" / "drivers" / "kernelsu", ignore_errors=True)
            (kernel_src / "out" / "fs" / "susfs.o").unlink(missing_ok=True)

            kver = kernel.parse_kernel_version(kernel_src / "Makefile")
            release = f"{kver}{localver}"
            meta["Kernel"] = release

            cfg_dir = kernel_src / "arch" / "arm64" / "configs"
            fragments: list[Path] = []
            for rel in cfg.get("configs", []):
                p = cfg_dir / rel
                if p.exists():
                    fragments.append(p)
                elif rel.endswith("addon.config"):
                    fb = cfg_dir / cfg.get("fallback_extra_config", "vendor/extra.config")
                    if fb.exists():
                        fragments.append(fb)
                    else:
                        raise RuntimeError(f"config fragment not found: {p}")
                else:
                    raise RuntimeError(f"config fragment not found: {p}")

            update("ksu + susfs" if ksu else "skip ksu", 3)
            if ksu:
                ksu_mod.apply_ksu_susfs(kernel_src, cfg.get("ksu", {}), fragments[-1], log)

            env = dict(os.environ)
            path_parts = [str(clang_dir / "bin")]
            if (config.ROOT / "tools").is_dir():
                path_parts.append(str(config.ROOT / "tools"))
            path_parts.append(env.get("PATH", ""))
            env["PATH"] = ":".join(p for p in path_parts if p)
            env["ARCH"] = "arm64"
            env["SUBARCH"] = "arm64"

            update("defconfig", 4)
            (kernel_src / "out").mkdir(parents=True, exist_ok=True)
            kernel.run_cmd(
                ["./scripts/kconfig/merge_config.sh", "-m", "-O", "out",
                 *[str(f.relative_to(kernel_src)) for f in fragments]],
                cwd=kernel_src, env=env, log_file=log,
            )
            kernel.run_cmd(
                ["./scripts/config", "--file", "out/.config",
                 "-d", "LOCALVERSION_AUTO", "--set-str", "LOCALVERSION", localver],
                cwd=kernel_src, env=env, log_file=log,
            )
            kernel.run_cmd(kernel.kmake_args(cfg["jobs"], ["olddefconfig"]),
                           cwd=kernel_src, env=env, log_file=log)

            update("compile Image", 5, details=f"-j{cfg['jobs']} (log: {log_path})")
            kernel.run_cmd(kernel.kmake_args(cfg["jobs"], ["Image", "Image.gz", "KALLSYMS_EXTRA_PASS=1"]),
                           cwd=kernel_src, env=env, log_file=log)

            image_gz = kernel.ensure_image_gz(kernel_src / "out" / "arch" / "arm64" / "boot")
            if skip_pack:
                update("done", total, kind="complete")
                return 0

            ak3_dir = Path(cfg["ak3_dir"]) if cfg.get("ak3_dir") else (out_dir.parent / "AnyKernel3")
            if not ak3_dir.is_dir() and cfg.get("ak3_repo"):
                kernel.sync_kernel(ak3_dir, cfg["ak3_repo"]["url"], cfg["ak3_repo"]["branch"],
                                   fetch=fetch, log_file=log)
            zip_path = pack.pack_ak3(image_gz, ak3_dir, out_dir / "zip", release, ksu=ksu)
            md5 = hashlib.md5(zip_path.read_bytes()).hexdigest()
            meta["Zip"] = zip_path.name
            meta["Size"] = f"{zip_path.stat().st_size / 1048576:.1f} MiB"
            meta["MD5"] = md5
            print(f"zip: {zip_path} (md5: {md5})")
            update("pack", total, kind="complete", details=f"Zip: {zip_path.name}\nMD5: {md5}")
            if notifier and notifier.enabled:
                elapsed = int((datetime.now(timezone.utc) - started).total_seconds())
                card = telegram.card_html(
                    "complete", "pack", elapsed, f"Zip: {zip_path.name}\nMD5: {md5}", started,
                    percent=100.0, done=total, total=total,
                    summary={**config.sample_sysinfo(), **meta},
                    commits=kernel.last_commit(kernel_src),
                    device=cfg.get("device", "marble"),
                )
                notifier.send_file_now(zip_path, card)
            return 0
        except Exception as exc:
            log.write(f"\nFATAL: {exc}\n")
            log.flush()
            update("failed", 0, kind="failure", details=str(exc))
            if notifier and notifier.enabled and log_path.exists():
                elapsed = int((datetime.now(timezone.utc) - started).total_seconds())
                card = telegram.card_html(
                    "failure", "failed", elapsed, str(exc), started,
                    summary={**config.sample_sysinfo(), **meta},
                    commits=kernel.last_commit(kernel_src),
                    device=cfg.get("device", "marble"),
                )
                notifier.send_file_now(log_path, card)
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1


def _find_config_fragment(kernel_src: Path, cfg: dict[str, Any]) -> Path:
    cfg_dir = kernel_src / "arch" / "arm64" / "configs"
    for rel in reversed(cfg.get("configs", [])):
        p = cfg_dir / rel
        if p.exists():
            return p
        if rel.endswith("addon.config"):
            fb = cfg_dir / cfg.get("fallback_extra_config", "vendor/extra.config")
            if fb.exists():
                return fb
    raise RuntimeError(f"config fragment not found under {cfg_dir}")


def run_images_build(cfg: dict[str, Any], *, ksu: bool = True, fetch: bool = False,
                     no_notify: bool = False, jobs: int | None = None,
                     branch: str | None = None) -> int:
    if jobs:
        cfg["jobs"] = jobs
    started = datetime.now(timezone.utc)
    device = cfg.get("device", "marble")
    rom_dir = Path(cfg.get("rom_dir") or "")
    vendor_kroot = rom_dir / "kernel" / "platform" / "kernel-6.6" / "vendor" / "xiaomi"
    rom_kernel = vendor_kroot / "marble-kernel"
    if not (rom_kernel / "Makefile").exists():
        print(f"ERROR: ROM kernel tree not found at {rom_kernel}", file=sys.stderr)
        return 1

    out_dir = Path(cfg["out"])
    img_out = out_dir / "images"
    img_work = out_dir / "images_work"
    zip_dir = out_dir / "zip"
    log_path = out_dir / "logs" / "images.log"
    progress_path = out_dir / "progress.json"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    img_out.mkdir(parents=True, exist_ok=True)
    zip_dir.mkdir(parents=True, exist_ok=True)

    image_files = cfg.get("image_files", [
        "boot.img", "vendor_boot.img", "vendor_dlkm.img", "system_dlkm.img", "dtbo.img",
    ])
    root_variant = "KernelSU-Next + SuSFS" if ksu else "None"
    buttons = list(cfg.get("links", {}).items())[:2]
    notifier = telegram.shared() if not no_notify else None
    meta: dict[str, str] = {"Mode": "Standalone Partition Images (Kleaf)", "Root": root_variant}
    total = 4

    def update(phase: str, step: int, kind: str = "start", details: str = "") -> None:
        pct = round(step / total * 100, 1)
        print(f"[{step}/{total}] {phase}" + (f" — {details}" if details and kind != "failure" else ""), flush=True)
        _write_progress(progress_path, {
            "phase": phase, "running": kind == "start",
            "done": step, "total": total, "percent": pct,
            "error": details if kind == "failure" else "",
        })
        if notifier and notifier.enabled:
            elapsed = int((datetime.now(timezone.utc) - started).total_seconds())
            card = telegram.card_html(
                kind, phase, elapsed, details, started,
                percent=pct, done=step, total=total,
                summary={**config.sample_sysinfo(), **meta},
                commits=kernel.last_commit(rom_kernel),
                device=device,
            )
            if notifier.message_id is None:
                notifier.send_now(card, buttons)
            else:
                notifier.edit_now(card, buttons)

    update("queued", 0)
    ksu_patched = False
    with log_path.open("w") as log:
        try:
            update("sync kernel repos", 1)
            if fetch or branch:
                images_mod.sync_platform_repos(rom_dir, device, branch=branch, log_file=log)

            kver = kernel.parse_kernel_version(rom_kernel / "Makefile")
            meta["Kernel"] = f"{kver}-{cfg.get('kernel_name', 'eriprjkt-xms')}"

            update("ksu + susfs" if ksu else "skip ksu", 2)
            if ksu:
                frag = _find_config_fragment(rom_kernel, cfg)
                ksu_mod.apply_ksu_susfs(rom_kernel, cfg.get("ksu", {}), frag, log)
                ksu_patched = True

            update("build kleaf + images", 3, details=", ".join(image_files))
            built = images_mod.build_all_images(
                rom_dir, device, img_work, img_out, log,
            )
            built_map = {p.name: p for p in built}

            stamp = started.strftime("%Y%m%d-%H%M")
            suffix = "KSUN" if ksu else "NoKSU"
            zip_path = zip_dir / f"MarbleImages-{kver}-{stamp}-{suffix}.zip"
            md5_lines: list[str] = []
            with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for name in image_files:
                    dst = built_map.get(name, img_out / name)
                    if not dst.exists():
                        raise RuntimeError(f"expected image not found: {dst}")
                    digest = hashlib.md5(dst.read_bytes()).hexdigest()
                    md5_lines.append(f"{digest}  {name}")
                    zf.write(dst, arcname=name)
                zf.writestr("MD5SUMS.txt", "\n".join(md5_lines) + "\n")

            zip_md5 = hashlib.md5(zip_path.read_bytes()).hexdigest()
            meta["Zip"] = zip_path.name
            meta["Size"] = f"{zip_path.stat().st_size / 1048576:.1f} MiB"
            meta["MD5"] = zip_md5
            details = f"Zip: {zip_path.name}\nImages: {', '.join(image_files)}\nMD5: {zip_md5}"
            print(f"images zip: {zip_path} (md5: {zip_md5})")
            update("pack images", total, kind="complete", details=details)
            if notifier and notifier.enabled:
                elapsed = int((datetime.now(timezone.utc) - started).total_seconds())
                card = telegram.card_html(
                    "complete", "pack images", elapsed, details, started,
                    percent=100.0, done=total, total=total,
                    summary={**config.sample_sysinfo(), **meta},
                    commits=kernel.last_commit(rom_kernel),
                    device=device,
                )
                notifier.send_file_now(zip_path, card)
            return 0
        except Exception as exc:
            log.write(f"\nFATAL: {exc}\n")
            log.flush()
            update("failed", 0, kind="failure", details=str(exc))
            if notifier and notifier.enabled and log_path.exists():
                elapsed = int((datetime.now(timezone.utc) - started).total_seconds())
                card = telegram.card_html(
                    "failure", "failed", elapsed, str(exc), started,
                    summary={**config.sample_sysinfo(), **meta},
                    commits=kernel.last_commit(rom_kernel),
                    device=device,
                )
                notifier.send_file_now(log_path, card)
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        finally:
            if ksu_patched:
                kernel.run_cmd(["git", "-C", str(rom_kernel), "reset", "--hard", "HEAD"],
                               log_file=log, check=False)
                kernel.run_cmd(["git", "-C", str(rom_kernel), "clean", "-ffdx"],
                               log_file=log, check=False)


def run_sync(cfg: dict[str, Any], *, branch: str | None = None) -> int:
    device = cfg.get("device", "marble")
    rom_dir = Path(cfg.get("rom_dir") or "")
    synced = images_mod.sync_platform_repos(rom_dir, device, branch=branch)
    ws_kernel = Path(cfg["workspace"]) / f"{device}-kernel"
    if (ws_kernel / ".git").exists():
        kernel.sync_kernel(
            ws_kernel,
            cfg["kernel_repo"]["url"],
            branch or cfg["kernel_repo"]["branch"],
            fetch=True,
        )
        synced[f"ws/{device}-kernel"] = "synced"
    if not synced:
        print(f"ERROR: no kernel repos found under {rom_dir}", file=sys.stderr)
        return 1
    for name, summary in synced.items():
        print(f"  {name}: {summary}")
    return 0


def test_notify(cfg: dict[str, Any]) -> int:
    n = telegram.shared()
    if not n.enabled:
        print("Telegram disabled (set BOT_TOKEN / TG_BOT_TOKEN and CHAT_ID / TG_CHAT_ID in .env)")
        return 1
    started = datetime.now(timezone.utc)
    n.send_now(telegram.card_html(
        "start", "compile Image", 12, "", started,
        percent=80.0, done=4, total=5,
        summary={**config.sample_sysinfo(), "Root": "KernelSU-Next + SuSFS",
                 "Kernel": f"6.6-{cfg['kernel_name']}"},
    ), list(cfg.get("links", {}).items())[:2])
    with tempfile.TemporaryDirectory() as td:
        zp = Path(td) / f"MarbleKernel-6.6-{cfg['kernel_name']}-sample.zip"
        with zipfile.ZipFile(zp, "w") as z:
            z.writestr("anykernel.sh", "# sample\n")
        n.send_file_now(zp, telegram.card_html(
            "complete", "pack", 41, "sample preview", started,
            summary={"Zip": zp.name, "Size": "0.0 MiB"},
        ))
    print("sample notification sent")
    return 0


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="cli.py", description="Marble 6.6 standalone kernel builder")
    p.add_argument("-c", "--config", type=Path, default=None, help="Path to config.json")
    p.add_argument("--no-ksu", action="store_true", help="Disable KernelSU-Next + SuSFS")
    p.add_argument("--fetch", action="store_true", help="Fetch latest commits from origin")
    p.add_argument("--skip-pack", action="store_true", help="Skip AnyKernel3 zip")
    p.add_argument("--no-notify", action="store_true", help="Disable Telegram notifications")
    p.add_argument("--name", default=None, help="Override kernel_name / LOCALVERSION suffix")
    p.add_argument("-j", "--jobs", type=int, default=None, help="Override parallel make jobs (default: auto)")
    p.add_argument("--images", action="store_true",
                   help="Build boot, vendor_boot, vendor_dlkm, system_dlkm, dtbo images via Kleaf (no m/Soong)")
    p.add_argument("--sync", action="store_true",
                   help="Sync kernel, modules, devicetrees, and build repos without building")
    p.add_argument("--branch", default=None,
                   help="Checkout branch from remote for kernel/modules (with --images or --sync)")
    p.add_argument("--test-notify", action="store_true", help="Send a sample Bot API card")
    return p


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    cfg = config.load_config(args.config)
    if args.test_notify:
        return test_notify(cfg)
    if args.sync:
        return run_sync(cfg, branch=args.branch)
    if args.images:
        return run_images_build(
            cfg,
            ksu=not args.no_ksu,
            fetch=args.fetch,
            no_notify=args.no_notify,
            jobs=args.jobs,
            branch=args.branch,
        )
    return run_build(
        cfg,
        ksu=not args.no_ksu,
        fetch=args.fetch,
        skip_pack=args.skip_pack,
        no_notify=args.no_notify,
        kernel_name=args.name,
        jobs=args.jobs,
    )


if __name__ == "__main__":
    sys.exit(main())
