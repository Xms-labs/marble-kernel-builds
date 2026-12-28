# marble-kernel-builds

Modular standalone kernel builder for Xiaomi marble 6.6 (AOSP Clang + KernelSU-Next/SuSFS + AnyKernel3 + Telethon MTProto rich cards).

## Usage

```bash
cmake --preset marble
cmake --build --preset ksu      # build + KSU-Next + SuSFS + AK3 + Telethon
cmake --build --preset noksu    # build without KSU-Next/SuSFS
cmake --build --preset check    # unit tests
cmake --build --preset notify   # sample Telethon rich card
```

Options:
```bash
cmake --preset marble -DFETCH=ON                      # fetch latest kernel commits
cmake --preset marble -DJOBS=16                       # custom make -j (default: auto)
cmake --preset marble -DKERNEL_NAME=eriprjkt-xms -DNO_NOTIFY=ON
```

## Layout

- `CMakeLists.txt` + `CMakePresets.json` — CMake targets & short presets.
- `config.json` — kernel repo, AOSP Clang (`clang-r614150` / 23.0.1 + official AOSP tarball fallback for GitHub Actions), KSU/SuSFS URLs, links.
- `scripts/` — modular Python (`config.py`, `clang.py`, `ksu.py`, `kernel.py`, `pack.py`, `telegram.py`, `cli.py`).
- `tools/` — statically linked AOSP host prebuilts (`dtc`, `fdtoverlaymerge`, `ufdt_apply_overlay`, `merge_dtbs.py`).
- `tests/` — unit tests.
