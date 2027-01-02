"""Standalone partition image builder (Kleaf + host tools, zero Soong/m)."""
from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Any

import kernel

PLATFORM_REPOS = (
    "{device}-kernel",
    "{device}-modules",
    "{device}-devicetrees",
    "{device}-build",
)


def _pick_remote(repo_dir: Path) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo_dir), "remote"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
    )
    remotes = [r.strip() for r in proc.stdout.splitlines() if r.strip()]
    for pref in ("xms", "origin"):
        if pref in remotes:
            return pref
    return remotes[0] if remotes else ""


def _remote_has_branch(repo_dir: Path, remote: str, branch: str) -> bool:
    proc = subprocess.run(
        ["git", "-C", str(repo_dir), "ls-remote", "--heads", remote, branch],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
    )
    return proc.returncode == 0 and bool(proc.stdout.strip())


def sync_platform_repos(
    rom_dir: Path,
    device: str,
    *,
    branch: str | None = None,
    log_file: Any = None,
    kernel_ver: str = "6.6",
) -> dict[str, str]:
    """Fetch & fast-forward all platform kernel/modules/dt/build repos."""
    vendor_root = rom_dir / "kernel" / "platform" / f"kernel-{kernel_ver}" / "vendor" / "xiaomi"
    synced: dict[str, str] = {}
    for tmpl in PLATFORM_REPOS:
        name = tmpl.format(device=device)
        rpath = vendor_root / name
        if not (rpath / ".git").exists():
            continue
        remote = _pick_remote(rpath)
        if not remote:
            continue
        if branch and _remote_has_branch(rpath, remote, branch):
            kernel.run_cmd(["git", "-C", str(rpath), "fetch", remote, branch],
                           log_file=log_file)
            kernel.run_cmd(["git", "-C", str(rpath), "checkout", "-B", branch, f"{remote}/{branch}"],
                           log_file=log_file)
        else:
            kernel.run_cmd(["git", "-C", str(rpath), "fetch", remote],
                           log_file=log_file, check=False)
            kernel.run_cmd(["git", "-C", str(rpath), "pull", "--ff-only"],
                           log_file=log_file, check=False)
        head = subprocess.run(
            ["git", "-C", str(rpath), "log", "-1", "--format=%h %s"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
        ).stdout.strip()
        br = subprocess.run(
            ["git", "-C", str(rpath), "rev-parse", "--abbrev-ref", "HEAD"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
        ).stdout.strip()
        synced[name] = f"[{br}] {head}"
    return synced


def parse_misc_info(path: Path) -> dict[str, str]:
    info: dict[str, str] = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        info[k.strip()] = v.strip()
    return info


def parse_int_size(val: str) -> int:
    return int(val.strip(), 0)


def rewrite_modules_dep(dep_text: str) -> str:
    out_lines: list[str] = []
    for line in dep_text.splitlines():
        line = re.sub(r"(.*modules.*):", r"/\1:", line)
        line = re.sub(r" ([^ ]*modules[^ ]*)", r" /\1", line)
        out_lines.append(line)
    return "\n".join(out_lines) + ("\n" if out_lines else "")


def replace_mkbootimg_args(
    args: list[str],
    *,
    kernel_img: Path | None = None,
    dtb_img: Path | None = None,
    dlkm_ramdisk: Path | None = None,
) -> list[str]:
    result = list(args)
    current_ramdisk_name = ""
    i = 0
    while i < len(result):
        tok = result[i]
        if tok == "--kernel" and kernel_img is not None and i + 1 < len(result):
            result[i + 1] = str(kernel_img)
            i += 2
            continue
        if tok == "--dtb" and dtb_img is not None and i + 1 < len(result):
            result[i + 1] = str(dtb_img)
            i += 2
            continue
        if tok == "--ramdisk_name" and i + 1 < len(result):
            current_ramdisk_name = result[i + 1]
            i += 2
            continue
        if tok == "--vendor_ramdisk_fragment" and i + 1 < len(result):
            if dlkm_ramdisk is not None and current_ramdisk_name == "dlkm":
                result[i + 1] = str(dlkm_ramdisk)
            current_ramdisk_name = ""
            i += 2
            continue
        i += 1
    return result


def _host_env(host_bin: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["PATH"] = f"{host_bin}:{env.get('PATH', '')}"
    return env


def build_kleaf_dist(
    rom_dir: Path,
    device: str,
    dist_dir: Path,
    bazel_out: Path,
    log_file: Any,
    *,
    kernel_ver: str = "6.6",
) -> Path:
    kroot = rom_dir / "kernel" / "platform" / f"kernel-{kernel_ver}"
    if dist_dir.exists():
        shutil.rmtree(dist_dir)
    dist_dir.mkdir(parents=True, exist_ok=True)
    bazel_out.mkdir(parents=True, exist_ok=True)

    manifest_script = rom_dir / "vendor" / "lineage" / "build" / "tools" / "kernel_kleaf_manifest.py"
    manifest_xml = dist_dir / "manifest.xml"
    proc = subprocess.run(
        ["python3", str(manifest_script), kernel_ver],
        cwd=str(rom_dir),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=True,
    )
    manifest_xml.write_text(proc.stdout)

    cmd = [
        "./tools/bazel",
        f"--output_user_root={bazel_out}",
        f"--output_root={bazel_out}",
        "run",
        "--experimental_convenience_symlinks=ignore",
        "--cpu=arm64",
        "--repo_manifest", f"{kroot}:{manifest_xml}",
        "--config=stamp",
        f"//vendor/xiaomi/{device}-build:{device}_dist",
        "--",
        f"--destdir={dist_dir}",
    ]
    kernel.run_cmd(cmd, cwd=kroot, log_file=log_file)

    for req in ("Image", "System.map", "system_dlkm.modules.load"):
        if not (dist_dir / req).exists():
            raise RuntimeError(f"Kleaf dist missing expected file: {dist_dir / req}")
    return dist_dir


def stage_modules(
    kos: list[Path],
    target_dir: Path,
    mountpoint: str,
    depmod_dir: Path,
    load_list: list[str],
    system_map: Path,
    host_bin: Path,
    log_file: Any,
    *,
    blocklist: Path | None = None,
    extra_depmod_dir: Path | None = None,
) -> None:
    mod_out = target_dir / "lib" / "modules"
    mod_out.mkdir(parents=True, exist_ok=True)
    if depmod_dir.exists():
        shutil.rmtree(depmod_dir)
    dep_mod_dir = depmod_dir / "lib" / "modules" / "0.0" / mountpoint / "lib" / "modules"
    dep_mod_dir.mkdir(parents=True, exist_ok=True)

    for ko in kos:
        if not ko.exists():
            raise RuntimeError(f"kernel module not found in Kleaf dist: {ko}")
        shutil.copy2(ko, mod_out / ko.name)
        shutil.copy2(ko, dep_mod_dir / ko.name)

    if extra_depmod_dir is not None and extra_depmod_dir.is_dir():
        shutil.copytree(
            extra_depmod_dir,
            depmod_dir / "lib" / "modules" / "0.0" / extra_depmod_dir.name,
            dirs_exist_ok=True,
        )

    depmod_bin = host_bin / "depmod"
    proc = subprocess.run(
        [str(depmod_bin), "-ae", "-F", str(system_map), "-b", str(depmod_dir), "0.0"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    if log_file is not None:
        if proc.stdout:
            log_file.write(proc.stdout)
        if proc.stderr:
            log_file.write(proc.stderr)
        log_file.flush()
    if proc.returncode != 0 or "needs unknown symbol" in proc.stderr:
        raise RuntimeError(f"depmod failed for {mountpoint or 'ramdisk'}: {proc.stderr.strip()}")

    dep_base = depmod_dir / "lib" / "modules" / "0.0"
    (mod_out / "modules.dep").write_text(rewrite_modules_dep((dep_base / "modules.dep").read_text()))
    shutil.copy2(dep_base / "modules.softdep", mod_out / "modules.softdep")
    shutil.copy2(dep_base / "modules.alias", mod_out / "modules.alias")

    load_entries: list[str] = []
    for entry in load_list:
        name = Path(entry).name
        stem = name[:-3] if name.endswith(".ko") else name
        if not (mod_out / f"{stem}.ko").exists():
            raise RuntimeError(f"module {stem}.ko missing from staged dir {mod_out}")
        load_entries.append(stem)
    (mod_out / "modules.load").write_text("\n".join(load_entries) + ("\n" if load_entries else ""))

    if blocklist is not None and blocklist.exists():
        shutil.copy2(blocklist, mod_out / "modules.blocklist")


def _unpack_args(unpack_bin: Path, img: Path, out_dir: Path) -> list[str]:
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [str(unpack_bin), "--boot_img", str(img), "--out", str(out_dir), "--format=mkbootimg"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=True,
    )
    return shlex.split(proc.stdout.strip())


def _add_hash_footer(
    avbtool: Path,
    img: Path,
    partition_name: str,
    partition_size: int,
    extra_args: str,
    log_file: Any,
) -> None:
    cmd = [
        str(avbtool), "add_hash_footer",
        "--image", str(img),
        "--partition_size", str(partition_size),
        "--partition_name", partition_name,
        *shlex.split(extra_args),
    ]
    kernel.run_cmd(cmd, log_file=log_file)


def _pack_lz4_ramdisk(stage_dir: Path, out_file: Path, host_bin: Path) -> None:
    mkbootfs = host_bin / "mkbootfs"
    lz4 = host_bin / "lz4"
    p1 = subprocess.Popen([str(mkbootfs), str(stage_dir)], stdout=subprocess.PIPE)
    with out_file.open("wb") as fout:
        p2 = subprocess.Popen(
            [str(lz4), "-l", "-12", "--favor-decSpeed"],
            stdin=p1.stdout,
            stdout=fout,
        )
        assert p1.stdout is not None
        p1.stdout.close()
        rc2 = p2.wait()
        rc1 = p1.wait()
    if rc1 != 0 or rc2 != 0:
        raise RuntimeError(f"ramdisk pack failed (mkbootfs={rc1}, lz4={rc2})")


def build_all_images(
    rom_dir: Path,
    device: str,
    work_dir: Path,
    out_dir: Path,
    log_file: Any,
    *,
    kernel_ver: str = "6.6",
    dist_dir: Path | None = None,
) -> list[Path]:
    """Build boot, vendor_boot, vendor_dlkm, system_dlkm, dtbo images without Soong/m."""
    prod_out = rom_dir / "out" / "target" / "product" / device
    host_bin = rom_dir / "out" / "host" / "linux-x86" / "bin"
    device_dir = rom_dir / "device" / "xiaomi" / device
    pkg_dir = prod_out / "obj" / "PACKAGING"

    for req in (
        prod_out / "misc_info.txt",
        prod_out / "boot.img",
        prod_out / "vendor_boot.img",
        host_bin / "mkbootimg",
        host_bin / "unpack_bootimg",
        host_bin / "build_image",
        host_bin / "avbtool",
        host_bin / "depmod",
        host_bin / "mkbootfs",
        host_bin / "lz4",
        host_bin / "mkdtboimg",
    ):
        if not req.exists():
            raise RuntimeError(f"required ROM artifact/tool missing: {req}")

    misc = parse_misc_info(prod_out / "misc_info.txt")
    env = _host_env(host_bin)
    work_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    if dist_dir is None:
        warm_bazel = prod_out / "obj" / "KERNEL_BAZEL_OUT"
        bazel_out = warm_bazel if warm_bazel.is_dir() else (work_dir / "bazel_out")
        dist_dir = build_kleaf_dist(
            rom_dir, device, work_dir / "dist", bazel_out, log_file, kernel_ver=kernel_ver,
        )

    system_map = dist_dir / "System.map"
    avbtool = host_bin / "avbtool"
    mkbootimg = host_bin / "mkbootimg"
    unpack_bootimg = host_bin / "unpack_bootimg"

    # 1. dtb.img + dtbo.img
    dtb_img = work_dir / "dtb.img"
    if (dist_dir / "dtb.img").exists():
        shutil.copy2(dist_dir / "dtb.img", dtb_img)
    else:
        dtbs = sorted(dist_dir.glob("*.dtb"))
        if not dtbs:
            raise RuntimeError(f"no *.dtb found in {dist_dir}")
        with dtb_img.open("wb") as fout:
            for d in dtbs:
                fout.write(d.read_bytes())

    dtbo_img = out_dir / "dtbo.img"
    if (dist_dir / "dtbo.img").exists():
        shutil.copy2(dist_dir / "dtbo.img", dtbo_img)
    else:
        dtbos = sorted(dist_dir.glob("*.dtbo"))
        if not dtbos:
            raise RuntimeError(f"no *.dtbo found in {dist_dir}")
        kernel.run_cmd(
            [str(host_bin / "mkdtboimg"), "create", str(dtbo_img), "--page_size=4096",
             *[str(d) for d in dtbos]],
            log_file=log_file,
        )
    _add_hash_footer(
        avbtool, dtbo_img, "dtbo",
        parse_int_size(misc["dtbo_size"]),
        misc.get("avb_dtbo_add_hash_footer_args", ""),
        log_file,
    )

    # 2. boot.img
    boot_args = _unpack_args(unpack_bootimg, prod_out / "boot.img", work_dir / "unpack_boot")
    boot_args = replace_mkbootimg_args(boot_args, kernel_img=dist_dir / "Image")
    boot_img = out_dir / "boot.img"
    kernel.run_cmd([str(mkbootimg), *boot_args, "--output", str(boot_img)], log_file=log_file)
    _add_hash_footer(
        avbtool, boot_img, "boot",
        parse_int_size(misc["boot_size"]),
        misc.get("avb_boot_add_hash_footer_args", ""),
        log_file,
    )

    # 3. vendor_boot.img (new dtb + new dlkm ramdisk fragment)
    dlkm_stage = work_dir / "stage_vendor_ramdisk_dlkm"
    if dlkm_stage.exists():
        shutil.rmtree(dlkm_stage)
    vboot_load = (device_dir / "modules.load.vendor_boot").read_text().split()
    stage_modules(
        [dist_dir / m for m in vboot_load],
        dlkm_stage, "", work_dir / "depmod_vboot",
        vboot_load, system_map, host_bin, log_file,
        blocklist=device_dir / "modules.blocklist.vendor_boot",
    )
    dlkm_lz4 = work_dir / "dlkm.cpio.lz4"
    _pack_lz4_ramdisk(dlkm_stage, dlkm_lz4, host_bin)

    vboot_args = _unpack_args(unpack_bootimg, prod_out / "vendor_boot.img", work_dir / "unpack_vboot")
    vboot_args = replace_mkbootimg_args(vboot_args, dtb_img=dtb_img, dlkm_ramdisk=dlkm_lz4)
    vboot_img = out_dir / "vendor_boot.img"
    kernel.run_cmd([str(mkbootimg), *vboot_args, "--vendor_boot", str(vboot_img)], log_file=log_file)
    _add_hash_footer(
        avbtool, vboot_img, "vendor_boot",
        parse_int_size(misc["vendor_boot_size"]),
        misc.get("avb_vendor_boot_add_hash_footer_args", ""),
        log_file,
    )

    # 4. system_dlkm.img
    sys_stage = work_dir / "stage_system_dlkm"
    if sys_stage.exists():
        shutil.rmtree(sys_stage)
    shutil.copytree(prod_out / "system_dlkm" / "etc", sys_stage / "etc")
    sys_load = [
        Path(ln.strip()).name
        for ln in (dist_dir / "system_dlkm.modules.load").read_text().splitlines()
        if ln.strip()
    ]
    sys_depmod = work_dir / "depmod_system_dlkm"
    stage_modules(
        [dist_dir / m for m in sys_load],
        sys_stage, "system_dlkm", sys_depmod,
        sys_load, system_map, host_bin, log_file,
        blocklist=device_dir / "modules.blocklist.system_dlkm",
    )
    sys_img = out_dir / "system_dlkm.img"
    sys_info = pkg_dir / "system_dlkm_intermediates" / "system_dlkm_image_info.txt"
    kernel.run_cmd(
        [str(host_bin / "build_image"), str(sys_stage), str(sys_info), str(sys_img), str(prod_out / "system")],
        cwd=rom_dir, env=env, log_file=log_file,
    )

    # 5. vendor_dlkm.img
    vnd_stage = work_dir / "stage_vendor_dlkm"
    if vnd_stage.exists():
        shutil.rmtree(vnd_stage)
    shutil.copytree(prod_out / "vendor_dlkm" / "etc", vnd_stage / "etc")
    sys_set = set(sys_load)
    vnd_kos = sorted(p for p in dist_dir.glob("*.ko") if p.name not in sys_set)
    vnd_load = (device_dir / "modules.load").read_text().split()
    stage_modules(
        vnd_kos,
        vnd_stage, "vendor_dlkm", work_dir / "depmod_vendor_dlkm",
        vnd_load, system_map, host_bin, log_file,
        blocklist=device_dir / "modules.blocklist",
        extra_depmod_dir=sys_depmod / "lib" / "modules" / "0.0" / "system_dlkm",
    )
    vnd_img = out_dir / "vendor_dlkm.img"
    vnd_info = pkg_dir / "vendor_dlkm_intermediates" / "vendor_dlkm_image_info.txt"
    kernel.run_cmd(
        [str(host_bin / "build_image"), str(vnd_stage), str(vnd_info), str(vnd_img), str(prod_out / "system")],
        cwd=rom_dir, env=env, log_file=log_file,
    )

    return [boot_img, vboot_img, vnd_img, sys_img, dtbo_img]
