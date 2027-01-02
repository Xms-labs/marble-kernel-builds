from __future__ import annotations

import stat
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import clang
import cli
import config
import images
import ksu
import pack
import telegram


class BuildTests(unittest.TestCase):
    def test_load_config_and_env_overrides(self):
        cfg = config.load_config(env={
            "HOME": "/tmp",
            "CLANG_DIR": "/tmp/aosp-clang",
            "CLANG_VERSION": "clang-r596125",
            "KERNEL_NAME": "custom-xms",
        })
        self.assertEqual(cfg["toolchain_dir"], "/tmp/aosp-clang")
        self.assertEqual(cfg["clang_version"], "clang-r596125")
        self.assertEqual(cfg["kernel_name"], "custom-xms")
        self.assertEqual(cfg["localversion"], "-{kernel_name}")

    def test_find_aosp_clang_prefers_configured_version_else_rom_global_go(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            tc = root / "clang"
            for name in ("clang-r510928", "clang-r596125", "clang-r614150"):
                b = tc / name / "bin" / "clang"
                b.parent.mkdir(parents=True)
                b.write_text(f"#!/bin/sh\necho 'Android ({name}) clang 23.0.1'\n")
                b.chmod(b.stat().st_mode | stat.S_IXUSR)
            rom = root / "rom"
            gg = rom / "build" / "soong" / "cc" / "config" / "global.go"
            gg.parent.mkdir(parents=True)
            gg.write_text('\tClangDefaultVersion = "clang-r596125"\n')
            chosen, ver = clang.find_aosp_clang(tc, preferred="clang-r614150", rom_dir=rom)
            self.assertEqual(chosen.name, "clang-r614150")
            self.assertIn("clang-r614150", ver)
            chosen_rom, _ = clang.find_aosp_clang(tc, preferred="", rom_dir=rom)
            self.assertEqual(chosen_rom.name, "clang-r596125")

    def test_find_aosp_clang_uses_cache_when_rom_absent(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cache = root / "cache"
            b = cache / "clang-r596125" / "bin" / "clang"
            b.parent.mkdir(parents=True)
            b.write_text("#!/bin/sh\necho 'Android (r596125) clang 22.0'\n")
            b.chmod(b.stat().st_mode | stat.S_IXUSR)
            chosen, ver = clang.find_aosp_clang(
                root / "missing-rom-clang", preferred="clang-r596125", cache_dir=cache)
            self.assertEqual(chosen, cache / "clang-r596125")
            self.assertIn("r596125", ver)

    def test_inject_ksu_config_idempotent(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "addon.config"
            p.write_text('CONFIG_LOCALVERSION="-eriprjkt-xms"\n')
            self.assertTrue(ksu.inject_ksu_config(p))
            self.assertIn("CONFIG_KSU=y", p.read_text())
            self.assertIn("CONFIG_KSU_SUSFS=y", p.read_text())
            self.assertFalse(ksu.inject_ksu_config(p))

    def test_fix_susfs_reboot(self):
        with tempfile.TemporaryDirectory() as td:
            rb = Path(td) / "reboot.c"
            rb.write_text(
                "int ret = 0;\n"
                "#ifdef CONFIG_KSU_SUSFS\n"
                "\tret = ksu_handle_sys_reboot(magic1, magic2, cmd, &arg);\n"
                "\tif (ret) {\n"
                "\tgoto orig_flow;\n"
                "\t}\n"
                "\treturn ret;\n"
                "orig_flow:\n"
                "#endif\n"
                "\treturn 0;\n"
            )
            self.assertTrue(ksu.fix_susfs_reboot(rb))
            self.assertIn("#ifdef CONFIG_KSU\n\tksu_handle_sys_reboot", rb.read_text())
            self.assertNotIn("orig_flow:", rb.read_text())

    def test_pack_ak3_clean_zip(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ak3 = root / "ak3"
            (ak3 / "tools").mkdir(parents=True)
            for d in ("patch", "ramdisk", "modules", ".git"):
                (ak3 / d).mkdir()
                (ak3 / d / "placeholder").write_text("")
            (ak3 / "README.md").write_text("# readme\n")
            (ak3 / "LICENSE").write_text("GPL\n")
            (ak3 / "banner").write_text("EriPrjkt\n\nby pavelc4 · marble\n")
            (ak3 / "tools" / "ak3-core.sh").write_text("# core\n")
            (ak3 / "anykernel.sh").write_text(
                "properties() { '\nkernel.string=EriPrjkt @KERNEL_VERSION@ (@BUILD_DATE@)\n"
                "do.modules=0\n'; }\nsplit_boot;\nflash_boot;\n"
            )
            img = root / "Image.gz"
            img.write_bytes(b"FAKEGZ")
            out = pack.pack_ak3(img, ak3, root / "zips", "6.6.144-eriprjkt-xms", ksu=True)
            self.assertTrue(out.exists())
            self.assertIn("-KSUN.zip", out.name)
            with zipfile.ZipFile(out) as z:
                names = set(z.namelist())
                self.assertIn("Image.gz", names)
                self.assertIn("banner", names)
                self.assertIn("anykernel.sh", names)
                for junk in ("README.md", "LICENSE", ".git/placeholder",
                             "patch/placeholder", "ramdisk/placeholder", "modules/placeholder"):
                    self.assertNotIn(junk, names)

    def test_telegram_mtproto_card_and_cli_parser(self):
        n = telegram.Notifier(env={"TG_API_ID": "12345", "TG_API_HASH": "abc", "CHAT_ID": "-100123"})
        self.assertTrue(n.enabled)
        n_off = telegram.Notifier(env={})
        self.assertFalse(n_off.enabled)

        html_out = telegram.card_html(
            "complete", "pack", 125, "Zip: test.zip",
            done=5, total=5, summary={"Root": "KernelSU-Next + SuSFS"},
            commits={"Kernel": {"sha": "048a550", "subject": "futex", "author": "pavelc4", "date": "2026-12-28"}},
        )
        self.assertIn("<table>", html_out)
        self.assertIn("2m 5s", html_out)
        self.assertIn("Last commits", html_out)
        self.assertIn("KernelSU-Next + SuSFS", html_out)

        args = cli.parser().parse_args(["--no-ksu", "--fetch", "--name", "eriprjkt-xms", "-j", "16"])
        self.assertTrue(args.no_ksu)
        self.assertTrue(args.fetch)
        self.assertEqual(args.name, "eriprjkt-xms")
        self.assertEqual(args.jobs, 16)
        sync_args = cli.parser().parse_args(["--sync", "--branch", "touch-display-fixes"])
        self.assertTrue(sync_args.sync)
        self.assertEqual(sync_args.branch, "touch-display-fixes")

    def test_images_helpers_parse_rewrite_and_replace(self):
        with tempfile.TemporaryDirectory() as td:
            misc = Path(td) / "misc_info.txt"
            misc.write_text("boot_size=0x0C000000\n# comment\navb_boot_add_hash_footer_args=--prop a:b\n")
            parsed = images.parse_misc_info(misc)
            self.assertEqual(images.parse_int_size(parsed["boot_size"]), 201326592)
            self.assertEqual(parsed["avb_boot_add_hash_footer_args"], "--prop a:b")

        dep = images.rewrite_modules_dep(
            "vendor_dlkm/lib/modules/a.ko: vendor_dlkm/lib/modules/b.ko system_dlkm/lib/modules/c.ko\n"
        )
        self.assertEqual(
            dep,
            "/vendor_dlkm/lib/modules/a.ko: /vendor_dlkm/lib/modules/b.ko /system_dlkm/lib/modules/c.ko\n",
        )

        vboot_args = [
            "--header_version", "4",
            "--dtb", "/old/dtb",
            "--ramdisk_type", "platform", "--ramdisk_name", "", "--vendor_ramdisk_fragment", "/old/vr0",
            "--ramdisk_type", "dlkm", "--ramdisk_name", "dlkm", "--vendor_ramdisk_fragment", "/old/vr1",
        ]
        updated = images.replace_mkbootimg_args(
            vboot_args, dtb_img=Path("/new/dtb.img"), dlkm_ramdisk=Path("/new/dlkm.cpio.lz4"),
        )
        self.assertEqual(updated[updated.index("--dtb") + 1], "/new/dtb.img")
        self.assertIn("/old/vr0", updated)
        self.assertIn("/new/dlkm.cpio.lz4", updated)
        self.assertNotIn("/old/vr1", updated)


if __name__ == "__main__":
    unittest.main()
