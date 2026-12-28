from __future__ import annotations

import time
import zipfile
from pathlib import Path

SKIP_NAMES = {"anykernel.sh", "LICENSE", "placeholder"}
SKIP_DIRS = {".git", "modules", "patch", "ramdisk"}


def pack_ak3(image_gz: Path, ak3_dir: Path, zip_dir: Path, release: str, ksu: bool = True) -> Path:
    if not image_gz.is_file():
        raise RuntimeError(f"kernel image not found: {image_gz}")
    if not ak3_dir.is_dir():
        raise RuntimeError(f"AnyKernel3 dir not found: {ak3_dir} (set ANY_KERNEL_DIR)")
    zip_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M")
    suffix = "-KSUN" if ksu else ""
    tag = release.replace("/", "_")
    out_path = zip_dir / f"MarbleKernel-{tag}-{stamp}{suffix}.zip"
    ak_sh = ((ak3_dir / "anykernel.sh").read_text()
             .replace("@KERNEL_VERSION@", tag)
             .replace("@BUILD_DATE@", time.strftime("%Y-%m-%d")))
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as z:
        for src in sorted(ak3_dir.rglob("*")):
            rel = src.relative_to(ak3_dir)
            if (src.is_dir()
                    or src.suffix.lower() == ".md"
                    or src.name in SKIP_NAMES
                    or any(part in SKIP_DIRS for part in rel.parts)):
                continue
            z.write(src, rel)
        info = zipfile.ZipInfo("anykernel.sh")
        info.external_attr = 0o100755 << 16
        info.compress_type = zipfile.ZIP_DEFLATED
        z.writestr(info, ak_sh)
        z.write(image_gz, "Image.gz")
    return out_path
