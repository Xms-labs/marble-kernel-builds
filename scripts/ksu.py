from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Any

from clang import download
from kernel import run_cmd

KSU_SUSFS_CONFIG = """
CONFIG_KSU=y
CONFIG_KPM=y
CONFIG_KSU_MANUAL_HOOK=y
CONFIG_KSU_TRACEPOINT_HOOK=n
CONFIG_KSU_KPROBES_HOOK=n
CONFIG_KSU_LSM_SECURITY_HOOKS=y
CONFIG_KSU_SUSFS=y
CONFIG_KSU_SUSFS_HAS_MAGIC_MOUNT=y
CONFIG_KSU_SUSFS_SUS_PATH=y
CONFIG_KSU_SUSFS_SUS_MOUNT=y
CONFIG_KSU_SUSFS_AUTO_ADD_SUS_KSU_DEFAULT_MOUNT=y
CONFIG_KSU_SUSFS_AUTO_ADD_SUS_BIND_MOUNT=y
CONFIG_KSU_SUSFS_SUS_KSTAT=y
CONFIG_KSU_SUSFS_TRY_UMOUNT=y
CONFIG_KSU_SUSFS_AUTO_ADD_TRY_UMOUNT_FOR_BIND_MOUNT=y
CONFIG_KSU_SUSFS_SPOOF_UNAME=y
CONFIG_KSU_SUSFS_ENABLE_LOG=y
CONFIG_KSU_SUSFS_HIDE_KSU_SUSFS_SYMBOLS=y
CONFIG_KSU_SUSFS_SPOOF_CMDLINE_OR_BOOTCONFIG=y
CONFIG_KSU_SUSFS_OPEN_REDIRECT=y
CONFIG_KSU_SUSFS_SUS_SU=n
"""

_REBOOT_SUSFS_BLOCK = re.compile(
    r"#ifdef\s+CONFIG_KSU_SUSFS\s*\n"
    r"\s*ret\s*=\s*ksu_handle_sys_reboot\(magic1,\s*magic2,\s*cmd,\s*&arg\);\s*\n"
    r"\s*if\s*\(ret\)\s*\{\s*\n"
    r"\s*goto\s+orig_flow;\s*\n"
    r"\s*\}\s*\n"
    r"\s*return\s+ret;\s*\n"
    r"orig_flow:\s*\n"
    r"#endif",
    re.MULTILINE,
)


def inject_ksu_config(config_path: Path) -> bool:
    text = config_path.read_text() if config_path.exists() else ""
    if re.search(r"^CONFIG_KSU=", text, re.MULTILINE):
        return False
    config_path.write_text(text.rstrip() + "\n" + KSU_SUSFS_CONFIG.lstrip())
    return True


def fix_susfs_reboot(reboot_c: Path) -> bool:
    if not reboot_c.exists():
        return False
    text = reboot_c.read_text()
    replacement = "#ifdef CONFIG_KSU\n\tksu_handle_sys_reboot(magic1, magic2, cmd, &arg);\n#endif"
    new_text, count = _REBOOT_SUSFS_BLOCK.subn(replacement, text, count=1)
    if count:
        reboot_c.write_text(new_text)
        return True
    return False


def apply_ksu_susfs(kernel_src: Path, ksu_cfg: dict[str, Any], extra_cfg: Path, log_file=None) -> None:
    setup_sh = kernel_src / ".ksu_setup.sh"
    download(ksu_cfg["setup_url"], setup_sh, timeout=60)
    try:
        run_cmd(["bash", str(setup_sh), ksu_cfg.get("branch", "dev-susfs")],
                cwd=kernel_src, log_file=log_file)
    finally:
        setup_sh.unlink(missing_ok=True)

    ksu_link = kernel_src / "drivers" / "kernelsu"
    if not ksu_link.is_symlink():
        ksu_link.symlink_to("../KernelSU-Next/kernel")
    if not (kernel_src / "KernelSU-Next" / "kernel").is_dir():
        raise RuntimeError("KernelSU-Next symlink verification failed")

    drv_mk = kernel_src / "drivers" / "Makefile"
    if "kernelsu" not in drv_mk.read_text():
        drv_mk.write_text(drv_mk.read_text() + "\nobj-$(CONFIG_KSU) += kernelsu/\n")
    drv_kc = kernel_src / "drivers" / "Kconfig"
    kc_text = drv_kc.read_text()
    if 'source "drivers/kernelsu/Kconfig"' not in kc_text:
        drv_kc.write_text(kc_text.replace("endmenu", 'source "drivers/kernelsu/Kconfig"\nendmenu', 1))

    susfs_dir = kernel_src / ".susfs"
    if susfs_dir.exists():
        shutil.rmtree(susfs_dir)
    run_cmd(["git", "clone", "--depth", "1", "-b", ksu_cfg["susfs_branch"],
             ksu_cfg["susfs_repo"], str(susfs_dir)], log_file=log_file)
    try:
        kpatches = susfs_dir / "kernel_patches"
        for sub in ("fs", "include"):
            if (kpatches / sub).is_dir():
                shutil.copytree(kpatches / sub, kernel_src / sub, dirs_exist_ok=True)
        patches = sorted(kpatches.glob("*.patch"))
        if not patches:
            raise RuntimeError(f"no susfs patch found in {kpatches}")
        for p in patches:
            run_cmd(["patch", "-p1", "-N"], cwd=kernel_src, input_bytes=p.read_bytes(), log_file=log_file)
        rejs = list(kernel_src.rglob("*.rej"))
        if rejs:
            raise RuntimeError("SuSFS patch produced .rej: " + ", ".join(str(r) for r in rejs[:5]))
    finally:
        shutil.rmtree(susfs_dir, ignore_errors=True)
        for junk in kernel_src.rglob("*.orig"):
            junk.unlink(missing_ok=True)

    inject_ksu_config(extra_cfg)
    fix_susfs_reboot(kernel_src / "kernel" / "reboot.c")

    if ksu_cfg.get("manager_patch_url"):
        mgr = kernel_src / ".manager.patch"
        download(ksu_cfg["manager_patch_url"], mgr, timeout=60)
        try:
            run_cmd(["git", "-C", str(kernel_src / "KernelSU-Next"), "checkout", "--", "kernel/Kbuild"],
                    log_file=log_file, check=False)
            run_cmd(["patch", "-d", str(kernel_src / "KernelSU-Next"), "-p1"],
                    input_bytes=mgr.read_bytes(), log_file=log_file)
        finally:
            mgr.unlink(missing_ok=True)
            for junk in (kernel_src / "KernelSU-Next").rglob("*.orig"):
                junk.unlink(missing_ok=True)
