# The build's Python on Android

A spike for the phone patcher (2026-12-07). Question: can the Python part of the per-user build
(shader translation, data conversion, the APK zip writer, the compile driver `k2c/nativebuild.py`)
run on the phone as it is, instead of being rewritten? Answer: yes. The same code ran under
CPython 3.14.5 on an Android 16 emulator and produced the PC's output.

Everything here ran as the adb shell user in `/data/local/tmp/k2c/py/`, not inside an app. What an
app needs on top is in "Inside an app" below. The tooling is `k2c/devicepy.py`.

## The interpreter

| Option | Runs under adb shell | arm64 twin | Why (not) |
|---|---|---|---|
| **python.org's Android build** (chosen) | yes, with a 10-line launcher | yes, same version, same site | Official since 3.13, binaries since 3.14. The PC build uses 3.14.5 too, so the scripts see the same Python. It is a library (`libpython3.14.so`) plus the standard library; python.org ships no `python` program for Android, so `devicepy` compiles one (`Py_BytesMain`). |
| Termux's `python` package | yes, with `PYTHONHOME` and `LD_LIBRARY_PATH` | yes | Works like Termux's clang, but carries Termux's paths, is one minor version behind the PC's, and its add-on packages are Termux packages of their own. Not tried. |
| Chaquopy's runtime | no | yes | A Gradle plugin's runtime, started from Java inside an app; nothing to start from a shell, and the patcher app is built without Gradle. Its package index has no UnityPy and an old lz4. |

## What the Android target imports

`requirements.txt` names UnityPy, lz4 and texture2ddecoder. Loading them on the PC pulls in more;
only part of that is called by the Android conversion.

| Package | Used by | On the phone | Size | Licence |
|---|---|---|---:|---|
| UnityPy 1.25.4 (Python part) | `k2c/unitytypes.py`: type layouts (`Tpk`, `TypeTreeHelper`), binary reader and writer | copied from the source package | 1.2 MiB | MIT |
| `UnityPy.UnityPyBoost` (C++) | UnityPy's type-tree reader | **compiled with the NDK** | 0.9 MiB | MIT |
| lz4 4.4.5: `_version`, `block._block`, `frame._frame` (C) | `k2c/shaders/blob.py` (shader blobs), UnityPy on load | **compiled with the NDK**, bundled lz4 sources | 0.3 MiB | BSD-3-Clause |
| texture2ddecoder 1.0.6 (C++) | `k2c/textures.py`: desktop-compressed textures to RGBA32 | **compiled with the NDK** | 1.0 MiB | MIT |
| tpk_ar 0.2.4, attrs 26.1.0, fsspec 2026.9.0 | imported by UnityPy | pure Python, copied | 0.6 MiB | MIT, MIT, BSD-3-Clause |
| brotli | imported by UnityPy when it loads (`helpers/CompressionHelper.py`); **never called** by the conversion | a stand-in module: imports, and raises if anything in it is called | 1 KB | ours |
| Pillow 13.0.0: the Python part and the core module `PIL._imaging` (C) | browser target: `k2c/webtextures.py` measures each ASTC texture against its original with Pillow's image operations (also imported by UnityPy on load) | **compiled with the NDK**, core only: no zlib, JPEG or other optional library, so no file formats that need one | 1.7 MiB | MIT-CMU |
| astc-encoder-py 0.1.12 with Arm's astc-encoder (C++) | browser target: `k2c/webtextures.py` writes the ASTC texture pack | **compiled with the NDK**: one module per ABI (`_encoder_sse41` on x86_64, `_encoder_neon` on arm64); `archspec` is a stand-in that names that one | 0.5 MiB | MIT; Apache-2.0 |
| etcpak, fmod_toolkit, pyfmodex | UnityPy imports them only inside functions the conversion does not reach | left out | | |
| psutil | the PC test tooling only | left out | | |

No package has an Android wheel on PyPI (checked 2026-12-07), so the four native modules are
built from the source packages with the PC's NDK 27.2.12479018 against python.org's headers:
`--target=<triple>24`, `-O2`, linked to `libpython3.14.so`, C++ with a static libc++, 16 KB page
alignment. The same commands build the arm64 set (built here, not run: the emulator is x86_64).
`-ffile-prefix-map` writes the PC's folders as neutral names (`python-src/...`, `ndk/...`), so the
modules' `__FILE__` strings name no folder of the PC that built them (`k2c/buildpaths.py`; the
release checks it).

Downloads, all pinned by SHA-256 in `devicepy.DOWNLOADS`:

| File | From | Size | Licence |
|---|---|---:|---|
| `python-3.14.5-x86_64-linux-android.tar.gz` | python.org | 20.8 MiB | PSF-2.0 (bundles OpenSSL 3.0 Apache-2.0, SQLite public domain, and others) |
| `python-3.14.5-aarch64-linux-android.tar.gz` | python.org | 20.5 MiB | the same |
| `unitypy-1.25.4.tar.gz`, `lz4-4.4.5.tar.gz`, `texture2ddecoder-1.0.6.tar.gz`, `tpk_ar-0.2.4.tar.gz` | PyPI source packages | 0.65 MiB | MIT, BSD-3-Clause, MIT, MIT |
| `attrs-26.1.0-py3-none-any.whl`, `fsspec-2026.9.0-py3-none-any.whl` | PyPI | 0.28 MiB | MIT, BSD-3-Clause |
| `astc_encoder_py-0.1.12.tar.gz`, `pillow-13.0.0.tar.gz` (browser target) | PyPI source packages | 0.2 MiB, 44.9 MiB (mostly Pillow's test images; only `src/` is used) | MIT with Apache-2.0 inside; MIT-CMU |
| glslang 16.7.0 and libc++ for x86_64 | Termux main repository | 3.0 MiB | BSD-3-Clause, MIT, Apache-2.0 and others (glslang, upstream); Apache-2.0 with LLVM exception (libc++) |

The bundle for one ABI is 32.8 MiB unpacked (35 MiB as the tar that is pushed): standard library
17.1, `libpython` with its OpenSSL and SQLite 10.5, extension modules 2.2, packages 1.9, `k2c` 1.0.
The standard library is copied whole except its tests, IDLE, tkinter and `ensurepip`; it could be
trimmed further or shipped as a zip.

## Results

Device: emulator AVD `test_patcher` as the low-end profile (x86_64, Android 16, 4 cores, 4 GB RAM,
2.9 GiB zram). Its cores are the PC's, so the times are not a phone's. Peak memory is `VmHWM` of the
Python process, read from `/proc/self/status` when the step ends; child processes (glslang) are small
and not included. PC column: the same script under the
PC's build environment.

| Step | Emulator | Peak memory | PC | Same output as the PC? |
|---|---:|---:|---:|---|
| Shader translation, OpenGL ES 3 (99 shaders, 566 programs) | 5.6 s | 298 MiB | 3.0 s | **identical** (digest of all 99 replaced objects) |
| Shader translation, Vulkan too (the programs also compiled to SPIR-V by glslang, 8 at a time) | 40.8 s | 310 MiB | 30.2 s | 8 of 99 objects identical; 91 differ in their SPIR-V (252 bytes more in all). Different glslang: 16.7.0 on the emulator, 14.3.0 on the PC |
| Data conversion, OpenGL ES 3 (41 files, 2.9 GB out) | 250 s (other tests were running on the emulator) | 452 MiB | 4.2 s | **identical: 41 of 41 files** |
| Data conversion, Vulkan | 85.6 s | 454 MiB | 4.2 s | 36 of 41 files identical; the other 5 are exactly the files that hold shaders |
| Zip writer: one 417 MB file three times (stored and 16 KB aligned, stored, deflated) | 31.3 s | 23 MiB | 20.5 s | alignment check passes on both; the archive differs only in the deflated entry (see below) |
| Zip writer, nothing deflated (a 70 MB file twice, one copy 16 KB aligned) | | | | **identical** archive, byte for byte |
| glslang on one program (inside the Vulkan run above: every program) | ran | | | |
| `k2c.nativebuild`: 7 generated files and the 409 runtime sources, 3 compilers at a time, arm64 target | about 70 s | 181 MiB for one generated file (the driver's own figure) | | all 416 compiled; a second run compiled nothing; the link needs one change (see below) |

- The conversion needs under 0.5 GB: it is no memory problem on any phone.
- **The time is copying.** On the PC the 14 files that pass through unchanged (2.6 GB) are hard
  links; `/data/local/tmp` refuses hard links (`linked 0, copied 14`), so the emulator copies them.
  In an app the output can go straight into the APK instead (see "Changes" below).
- **Storage:** the copy means the depot's data exists twice during the step (2.6 GB in, 2.9 GB out).
- **Deflate is not the same everywhere.** The PC's Python compresses with zlib-ng 1.3.1, Android's
  with the system's zlib (1.3.0.1-motley): the same 8 MiB come out as 922,383 and 934,503 bytes.
  Both are valid; an APK made on a phone is therefore not byte-identical to the PC's wherever an
  entry is compressed (the dex, small text files). Stored entries, which is all the game data and
  the libraries, are identical.
- **Vulkan programs** depend on the glslang version in the same way. To get the PC's bytes the phone
  would need the PC's glslang version; nothing requires that.

## The compile driver on the device

`python -m k2c.nativebuild` ran unchanged under this Python against the Termux clang 21.1.8 that
`docs/patchers/phone-patcher-tools.md` left in `/data/local/tmp/k2c/tc`:

```
LD_LIBRARY_PATH=<tc>/lib sh run -m k2c.nativebuild --cpp nb/cpp --il2cpp-root <unity>/il2cpp \
    --out nb/out/libil2cpp.so --work nb/work --clang <tc>/bin/clang++ --sysroot <ndk>/sysroot \
    --abi arm64-v8a --jobs 3 --link-threads 1 --library nb/lib/baselib.a \
    --tool-flag=-resource-dir=<a folder with clang's headers and the NDK's builtins> \
    --tool-flag=-L<ndk>/rt/aarch64
```

- **Compiling works:** 416 of 416 files (7 generated files picked from the 785, and the whole
  libil2cpp runtime), three compilers at a time, about 70 s on the emulator's desktop-speed cores.
  One `@progress <done> <total> <name>` line per file.
- **Resuming works:** the same command again reports "416 files, 0 to compile" in under a second.
- **Measuring works:** the driver's `run_measured` (it uses `os.wait4`, not `/proc`) gave 1.26 s
  and 181 MiB for `Assembly-CSharp__13.cpp`. `os.cpu_count()` is 4, `sys.platform` is `android`,
  `os.name` is `posix`. The driver's JSON report is only written after a successful link, so there is
  none from this run.
- **The link stops for a reason that is the toolchain's, not Python's:** the driver passes
  `-static-libstdc++`, and Termux's clang answers that with `-lc++_shared` in static mode
  (`ld.lld: error: unable to find library -lc++_shared`). With `-nostdlib++ -l:libc++_static.a
  -l:libc++abi.a` and `-L<sysroot>/usr/lib/aarch64-linux-android` in its place the linker gets as
  far as the symbols of the 778 generated files that were left out, which is where a subset has to
  stop. The full link on the device is measured in `docs/patchers/phone-patcher-tools.md`.
- Termux's clang also needs a resource folder that holds the NDK's
  `lib/linux/libclang_rt.builtins-aarch64-android.a` beside clang's own headers; a folder with a
  link to the headers and a copy of that file did it.

## Reproduce

```
python -m k2c.devicepy fetch                      # downloads, checked against their hashes
python -m k2c.devicepy build  --abi x86_64        # launcher and extension modules, with the NDK
python -m k2c.devicepy bundle --abi x86_64        # tools/phone/python/bundle/x86_64
python -m k2c.devicepy push   --abi x86_64 --serial <serial> --root /data/local/tmp/k2c/py
python -m k2c.phonetools termux-bundle --arch x86_64 --out tools/phone/python/termux-glslang-x86_64 glslang
adb shell sh /data/local/tmp/k2c/py/run -c "import UnityPy, lz4.block, texture2ddecoder"
```

On the device, `run` sets `PYTHONHOME`, `PYTHONPATH` (`site` for packages, `app` for `k2c`),
`LD_LIBRARY_PATH`, `HOME`, `TMPDIR` and a writable bytecode cache, then starts `bin/python3`.
Termux's glslang needs its `lib` folder on `LD_LIBRARY_PATH`; a two-line wrapper named
`glslangValidator` does that, and `K2C_GLSLANG` (or the `vulkan_compiler` argument) points at it.
(`--abi arm64-v8a` builds and bundles the arm64 set the same way.)

## Changes the existing modules need

None of them was edited. To run on a phone:

1. `k2c/androiddata.py`, `_place()`: where a hard link fails it copies the file (2.6 GB, most of the
   85 s). On a phone, either pass the unchanged files to the zip writer from where they are (the
   converter returns a list of "take this file from the depot" instead of placing it), or try
   `os.symlink` before copying.
2. `k2c/build.py`, `build()`: it locates an Android SDK and NDK (`AndroidSdk.locate()`, `sdk.ndk()`)
   and a Steam library (`steam.find_copy()`) before anything else. A phone has neither; the depot
   folder, the toolchain (`nativebuild.Toolchain(clang, sysroot, ...)`) and the DLC list have to come
   in as arguments. `ensure_python_packages()` must be skipped (it would try to create a venv with pip).
3. `k2c/unity.py`: `UnityEditor.locate()` already takes `K2C_UNITY_EDITOR` and works with a folder
   that keeps the editor's sub-paths. `deploy_tool()` returns `il2cpp.exe`; on a phone the tools are
   started through a .NET host (`docs/patchers/phone-patcher-tools.md`).
4. `k2c/shaders/validate.py`, `find_glslang()`: no change; set `K2C_GLSLANG`.
5. `k2c/package.py`, `sign()` and `verify()` call `apksigner` through the SDK; `k2c/androidshell.py`
   calls `javac`, `d8`, `aapt2`. Those are the Java stage's, not Python's.
6. `k2c/nativebuild.py`: nothing in it assumes Windows (the Windows-only memory accounting is behind
   `os.name == "nt"`; `Toolchain.from_ndk` looks for `clang++.exe` first and then `clang++`). Two
   things for a phone's toolchain: the C++ runtime flag of the link (`-static-libstdc++` in `_LINK`)
   has to be a `Toolchain` setting, so a non-NDK clang can name `libc++_static.a` and `libc++abi.a`
   itself; and the JSON report should be written when the link fails too, so a front end still gets
   the per-file figures.

## Inside an app

- **Starting it.** An app may only start programs from its native library folder. The launcher goes
  into the APK as `lib/<abi>/libk2cpython.so` (with `android:extractNativeLibs="true"`), next to
  `libpython3.14.so`, `libcrypto_python.so`, `libssl_python.so` and `libsqlite3_python.so`. The
  launcher is linked with `-rpath $ORIGIN`, so it finds `libpython` beside itself. Not tested here.
- **The rest is data.** The standard library, the packages and `k2c` are unpacked from the APK's
  assets into the app's files folder on first start; `PYTHONHOME` and `PYTHONPATH` point there.
- **Extension modules** (`lib-dynload/*.so`, lz4, texture2ddecoder, UnityPyBoost) are loaded with
  `dlopen` from that folder. Android allows that today; from target API 37 the files must be
  read-only when loaded, so the unpacker should `chmod 444` them.
- **The settings file.** The app writes one JSON file that both builds read (`k2c.phonebuild`, and
  `k2c.phoneweb` through `from_app`); its keys are in phone-patcher-build.md, "The configuration".
  `use_anyway` is `true` only when the player chose to build with a copy that did not pass the
  check; without it a copy of another game version than the parts' stops the first stage
  (phone-patcher-build.md, "The copy's version").
- **Environment:** `PYTHONHOME`, `PYTHONPATH`, `HOME`, `TMPDIR` in the app's storage,
  `LD_LIBRARY_PATH` set to the native library folder, `K2C_GLSLANG`.
- **glslang** needs the same treatment as clang: an executable named `lib*.so` in the native library
  folder. Termux's build links four shared libraries; a static build with the NDK (CMake) would be
  one file per ABI and is the better thing to ship. Not built here.
- **arm64:** `devicepy build --abi arm64-v8a` and `bundle` work (32.6 MiB); nothing of it was run.
