# SPDX-License-Identifier: AGPL-3.0-or-later
"""Run the build tools on an Android device (spike tooling for the phone patcher).

The per-user build needs three kinds of tools: Unity's IL2CPP tools (managed .NET 8 programs),
a C++ compiler and linker, and our own scripts. This module prepares those tools for an Android
host and measures them there over adb. Nothing here ships Unity or game files: the layouts are
assembled on the user's machine from the user's own Unity install and from public packages.

Commands (``python -m k2c.phonetools <command> --help``):

``dotnet-layout``  merge Unity's tool folder with Microsoft's ``linux-bionic`` .NET runtime pack
                   into one self-contained folder that runs on Android, with a patched host
                   executable for each tool;
``rsp``            rewrite a response file's host paths to device paths;
``measure``        run a command on the device and report wall time and peak memory (VmHWM);
``termux-bundle``  download Termux packages (clang, lld, openssl) with their dependencies and
                   merge them into one tar that unpacks anywhere on a device;
``compile-sample`` compile generated C++ files on the device one at a time, measured;
``hashes``         SHA-256 of every file under a folder, for comparing generated C++;
``phonepatch``     build the device's patch tool (``port/phone-patch/K2C.PhonePatch``) for Android;
``java-tools``     the dexer, a Java compiler, the APK signer and our key maker as files
                   Android's own runtime runs;
``own-dex``        the port's own Java classes as a dex file that can be shipped.

See ``docs/patchers/phone-patcher-tools.md`` for where the packages come from and what was measured.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import layout

#: The SDK patches this placeholder in ``apphost`` with the app's file name (SHA-256 of "foobar").
APPHOST_PLACEHOLDER = b"c3ab8ff13720e8ad9047dd39466b3c8974e592c2fa383d4a3960714caef0c4f2"

#: Files of the desktop runtime that Unity's tool folder carries and Android cannot use.
WINDOWS_ONLY = {
    "coreclr.dll", "clrjit.dll", "clrgc.dll", "clretwrc.dll", "hostfxr.dll", "hostpolicy.dll",
    "mscordaccore.dll", "mscordbi.dll", "mscorrc.dll", "msquic.dll", "createdump.exe",
    "System.IO.Compression.Native.dll", "Microsoft.DiaSymReader.Native.amd64.dll",
}

#: Device-side wrapper: runs a command, samples its peak resident memory, prints one result line.
MEASURE_SH = """#!/system/bin/sh
# usage: measure.sh <label> <command...>
# prints: MEASURE label=.. rc=.. vmhwm_kb=<largest single process> rss_sum_peak_kb=<all at once>
# The command and everything it starts are sampled (Android's sh has 32-bit arithmetic, so
# the wall time is taken by the caller).
label=$1; shift
"$@" &
pid=$!
hwm=0; sumpeak=0
while kill -0 $pid 2>/dev/null; do
  pids="$pid"; frontier="$pid"
  while [ -n "$frontier" ]; do
    next=""
    for p in $frontier; do
      for c in $(pgrep -P $p 2>/dev/null); do next="$next $c"; done
    done
    pids="$pids $next"; frontier="$next"
  done
  sum=0
  for p in $pids; do
    if [ -r /proc/$p/status ]; then
      while read key value unit; do
        case "$key" in
          VmHWM:) if [ "$value" -gt "$hwm" ]; then hwm=$value; fi ;;
          VmRSS:) sum=$((sum + value)) ;;
        esac
      done < /proc/$p/status 2>/dev/null
    fi
  done
  if [ "$sum" -gt "$sumpeak" ]; then sumpeak=$sum; fi
  sleep 0.3
done
wait $pid; rc=$?
echo "MEASURE label=$label rc=$rc vmhwm_kb=$hwm rss_sum_peak_kb=$sumpeak"
exit $rc
"""


def patch_apphost(apphost: Path, out: Path, app_dll: str) -> None:
    """Write a copy of ``apphost`` that starts ``app_dll`` (what ``dotnet publish`` does)."""
    data = apphost.read_bytes()
    at = data.find(APPHOST_PLACEHOLDER)
    if at < 0:
        raise SystemExit(f"{apphost}: the app-name placeholder is missing (not an unpatched apphost?)")
    name = app_dll.encode("utf-8")
    if len(name) >= 1024:
        raise SystemExit("app name too long for apphost")
    patched = data[:at] + name + b"\0" * (len(APPHOST_PLACEHOLDER) - len(name)) + data[at + len(APPHOST_PLACEHOLDER):]
    out.write_bytes(patched)


def dotnet_layout(deploy: Path, runtime_pack: Path, host_pack: Path, out: Path, tools: list[str]) -> dict:
    """Assemble a self-contained .NET folder for Android from Unity's tools and a bionic runtime pack.

    ``runtime_pack`` and ``host_pack`` are the unpacked NuGet packages
    ``Microsoft.NETCore.App.Runtime.linux-bionic-<arch>`` and ``Microsoft.NETCore.App.Host...``.
    Unity's managed assemblies are kept; every framework assembly is replaced by the pack's
    (the desktop ones are built for Windows), and the Windows runtime files are left out.
    """
    rid_dirs = [p for p in (runtime_pack / "runtimes").iterdir() if p.is_dir()]
    if len(rid_dirs) != 1:
        raise SystemExit(f"{runtime_pack}: expected one runtime identifier, found {[p.name for p in rid_dirs]}")
    rid = rid_dirs[0]
    managed = next((rid / "lib").iterdir())
    native = rid / "native"
    apphost = next((host_pack / "runtimes").iterdir()) / "native" / "apphost"

    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    counts = {"unity": 0, "framework": 0, "native": 0, "left_out": 0}
    pack_names = {p.name for p in managed.glob("*.dll")}
    for src in sorted(deploy.iterdir()):
        if src.is_dir() or src.name in WINDOWS_ONLY or src.suffix in {".exe", ".xml", ".pdb"}:
            counts["left_out"] += 1
            continue
        if src.name.endswith(".deps.json") or src.name.startswith("mscordaccore_"):
            counts["left_out"] += 1     # the deps files name the Windows runtime's files
            continue
        if src.name in pack_names or src.name == "System.Private.CoreLib.dll":
            continue                    # comes from the pack below
        shutil.copyfile(src, out / src.name)
        counts["unity"] += 1
    for src in sorted(managed.glob("*.dll")):
        shutil.copyfile(src, out / src.name)
        counts["framework"] += 1
    for src in sorted(native.iterdir()):
        if src.suffix == ".so" or src.name == "System.Private.CoreLib.dll":
            shutil.copyfile(src, out / src.name)
            counts["native"] += 1
    for tool in tools:
        if not (out / f"{tool}.dll").is_file():
            raise SystemExit(f"{tool}.dll is not in {deploy}")
        patch_apphost(apphost, out / tool, f"{tool}.dll")
    counts["rid"] = rid.name
    counts["bytes"] = sum(p.stat().st_size for p in out.iterdir())
    return counts


def rewrite_rsp(src: Path, out: Path, mapping: list[tuple[str, str]], drop: list[str], add: list[str]) -> None:
    """Copy a response file, replacing host path prefixes and dropping or adding options."""
    lines = []
    for line in src.read_text(encoding="utf-8").splitlines():
        if not line.strip() or any(line.startswith(prefix) for prefix in drop):
            continue
        for host, device in mapping:
            line = line.replace(host, device)
        lines.append(line)
    lines += add
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


def adb_path() -> str:
    """adb from PATH, else from the Android SDK the other k2c tools use."""
    found = shutil.which("adb")
    if found:
        return found
    for root in (os.environ.get("ANDROID_SDK_ROOT"), os.environ.get("ANDROID_HOME"),
                 str(Path(os.environ.get("LOCALAPPDATA", "")) / "Android" / "Sdk")):
        candidate = Path(root or "") / "platform-tools" / ("adb.exe" if os.name == "nt" else "adb")
        if root and candidate.is_file():
            return str(candidate)
    raise SystemExit("adb not found (put the Android SDK's platform-tools on PATH)")


def adb(serial: str, *arguments: str, check: bool = True, timeout: float | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([adb_path(), "-s", serial, *arguments], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", check=check, timeout=timeout)


def measure(serial: str, label: str, command: str, device_dir: str, timeout: float | None = None) -> dict:
    """Run ``command`` (a shell line) on the device under the measuring wrapper."""
    wrapper = f"{device_dir}/measure.sh"
    script = f"{device_dir}/.cmd-{label}.sh"
    push_text(serial, MEASURE_SH, wrapper)
    push_text(serial, "#!/system/bin/sh\n" + command + "\n", script)
    started = time.monotonic()
    proc = adb(serial, "shell", f"sh {wrapper} {label} sh {script}", check=False, timeout=timeout)
    result = {"label": label, "command": command, "rc": proc.returncode,
              "seconds": round(time.monotonic() - started, 1),
              "tail": (proc.stdout + proc.stderr).strip().splitlines()[-12:]}
    for line in (proc.stdout + proc.stderr).splitlines():
        if line.startswith("MEASURE "):
            for item in line.split()[1:]:
                key, _, value = item.partition("=")
                result[key] = int(value) if value.lstrip("-").isdigit() else value
    return result


def push_text(serial: str, text: str, device_path: str) -> None:
    proc = subprocess.run([adb_path(), "-s", serial, "shell", f"cat > {device_path} && chmod 755 {device_path}"],
                          input=text.encode("utf-8"), capture_output=True)
    if proc.returncode != 0:
        raise SystemExit(f"could not write {device_path}: {proc.stderr.decode(errors='replace')}")


TERMUX_REPO = "https://packages.termux.dev/apt/termux-main"
TERMUX_PREFIX = "data/data/com.termux/files/usr/"


def deb_cache_name(filename: str) -> str:
    """The name a Termux package file is kept under on this machine. A version with an epoch has
    a colon in its file name ("openssl_1:3.6.5_aarch64.deb"), which Windows reads as a stream of
    the file "openssl_1": every architecture's package then lands in one file, and a stream
    written through a link cannot always be read back. The colon becomes an underscore."""
    return Path(filename).name.replace(":", "_")


def _termux_index(arch: str, cache: Path) -> dict[str, dict[str, str]]:
    """Termux's package index for one architecture: name -> control fields."""
    import urllib.request
    path = cache / f"Packages-{arch}"
    if not path.is_file():
        cache.mkdir(parents=True, exist_ok=True)
        url = f"{TERMUX_REPO}/dists/stable/main/binary-{arch}/Packages"
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "k2c-phonetools"})) as reply:
            path.write_bytes(reply.read())
    packages: dict[str, dict[str, str]] = {}
    for block in path.read_text(encoding="utf-8", errors="replace").split("\n\n"):
        fields = {}
        for line in block.splitlines():
            if line[:1] not in (" ", "\t") and ":" in line:
                key, _, value = line.partition(":")
                fields[key] = value.strip()
        if "Package" in fields:
            packages[fields["Package"]] = fields
    return packages


def _termux_closure(index: dict[str, dict[str, str]], wanted: list[str]) -> list[str]:
    """``wanted`` and everything they depend on (first alternative of each dependency)."""
    seen: list[str] = []
    queue = list(wanted)
    while queue:
        name = queue.pop(0)
        if name in seen:
            continue
        if name not in index:
            raise SystemExit(f"Termux has no package {name!r}")
        seen.append(name)
        for field in ("Depends", "Pre-Depends"):
            for item in index[name].get(field, "").split(","):
                dependency = item.split("|")[0].split("(")[0].strip()
                if dependency:
                    queue.append(dependency)
    return seen


def _deb_data(deb: bytes):
    """The data archive of a .deb (an ``ar`` file) as an open tarfile."""
    import io
    import tarfile
    if deb[:8] != b"!<arch>\n":
        raise SystemExit("not a .deb file")
    at = 8
    while at + 60 <= len(deb):
        name = deb[at:at + 16].decode("ascii").strip().rstrip("/")
        size = int(deb[at + 48:at + 58].decode("ascii").strip())
        body = deb[at + 60:at + 60 + size]
        if name.startswith("data.tar"):
            if name.endswith(".zst"):
                raise SystemExit("zstd-compressed .deb: not supported by this helper")
            return tarfile.open(fileobj=io.BytesIO(body), mode="r:*")
        at += 60 + size + (size & 1)
    raise SystemExit(".deb without a data archive")


def termux_bundle(arch: str, wanted: list[str], out: Path) -> dict:
    """Download Termux packages with their dependencies and merge them into one plain tar.

    The tar's paths are relative to Termux's ``usr`` prefix, so it unpacks anywhere on a
    device (``tar xf``). Nothing is unpacked on the host: the packages hold symbolic links,
    which Windows cannot create without extra rights.
    """
    import tarfile
    import urllib.request
    index = _termux_index(arch, out)
    names = _termux_closure(index, wanted)
    debs = out / "debs"
    debs.mkdir(parents=True, exist_ok=True)
    report = {"arch": arch, "packages": [], "download_bytes": 0, "installed_bytes": 0}
    seen_paths: set[str] = set()
    with tarfile.open(out / "prefix.tar", "w", format=tarfile.PAX_FORMAT) as bundle:
        for name in names:
            fields = index[name]
            target = debs / deb_cache_name(fields["Filename"])
            if not target.is_file():
                request = urllib.request.Request(f"{TERMUX_REPO}/{fields['Filename']}",
                                                 headers={"User-Agent": "k2c-phonetools"})
                with urllib.request.urlopen(request) as reply:
                    target.write_bytes(reply.read())
            data = target.read_bytes()
            if "SHA256" in fields and hashlib.sha256(data).hexdigest() != fields["SHA256"]:
                raise SystemExit(f"{target.name}: checksum differs from Termux's index")
            report["packages"].append({"name": name, "version": fields.get("Version"), "bytes": len(data),
                                       "license": fields.get("License", "see package")})
            report["download_bytes"] += len(data)
            with _deb_data(data) as archive:
                for member in archive:
                    path = member.name.lstrip("./")
                    if not path.startswith(TERMUX_PREFIX) or path == TERMUX_PREFIX.rstrip("/"):
                        continue
                    member.name = path[len(TERMUX_PREFIX):]
                    if member.name in seen_paths and member.isdir():
                        continue
                    seen_paths.add(member.name)
                    if member.issym() and member.linkname.startswith("/" + TERMUX_PREFIX):
                        depth = member.name.count("/")
                        member.linkname = "../" * depth + member.linkname[len(TERMUX_PREFIX) + 1:]
                    if member.islnk():
                        member.linkname = member.linkname.lstrip("./")[len(TERMUX_PREFIX):]
                    member.uid = member.gid = 0
                    member.uname = member.gname = ""
                    source = archive.extractfile(member) if member.isfile() else None
                    bundle.addfile(member, source)
                    report["installed_bytes"] += member.size if member.isfile() else 0
    (out / "bundle.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
    return report


#: The C++ flags Unity's build driver (bee) passes for an Android Release build of generated
#: code, read from its verbose log; the target, sysroot, include folders and output are added.
GENERATED_CXX_FLAGS = (
    "-D__ANDROID_UNAVAILABLE_SYMBOLS_ARE_WEAK__ -faddrsig -DANDROID -DHAVE_INTTYPES_H "
    "-fomit-frame-pointer -std=c++17 -Wswitch -Wno-trigraphs -Wno-tautological-compare -Wno-invalid-offsetof "
    "-Wno-implicitly-unsigned-literal -Wno-integer-overflow -Wno-shift-negative-value -Wno-unknown-attributes "
    "-Wno-implicit-function-declaration -Wno-null-conversion -Wno-missing-declarations -Wno-unused-value "
    "-Wno-pragma-once-outside-header -Wno-unknown-warning-option -Wno-undef-prefix -fvisibility=hidden "
    "-fexceptions -fno-rtti -funwind-tables -g -Os -fPIC -fno-strict-overflow -ffunction-sections "
    "-fdata-sections -fstack-protector -fmessage-length=0 -pipe -DBASELIB_INLINE_NAMESPACE=il2cpp_baselib "
    "-DIL2CPP_MONO_DEBUGGER_DISABLED -DRUNTIME_IL2CPP -DHAVE_BDWGC_GC -DNDEBUG "
    "-mllvm --dse-memoryssa-defs-per-block-limit=0 -fstrict-aliasing"
).split()
TARGET_FLAGS = {
    "aarch64-linux-android25": ["-march=armv8-a", "-DTARGET_ARM64"],
    "x86_64-linux-android25": ["-DTARGET_X64"],   # as bee does for the emulator ABI; check its log before relying on it
}


def compile_line(root: str, cpp_dir: str, source: str, obj: str, target: str, extra: list[str] | None = None) -> str:
    """The device shell line that compiles one generated file with the toolchain under ``root``."""
    il2cpp = f"{root}/unity/il2cpp"
    includes = [cpp_dir, f"{il2cpp}/libil2cpp/pch", f"{il2cpp}/libil2cpp", f"{il2cpp}/external/baselib/Include",
                f"{il2cpp}/libil2cpp/os/ClassLibraryPAL/brotli/include",
                f"{il2cpp}/external/baselib/Platforms/Android/Include"]
    parts = [f"{root}/tc/bin/clang++", f"--sysroot={root}/ndk/sysroot", "-target", target,
             *TARGET_FLAGS.get(target, []), *GENERATED_CXX_FLAGS, *(extra or []),
             *[f"-I{path}" for path in includes], "-o", obj, "-c", "-x", "c++", f"{cpp_dir}/{source}"]
    return (f"export LD_LIBRARY_PATH={root}/tc/lib TMPDIR={root}/tmp && mkdir -p {os.path.dirname(obj)} && exec "
            + " ".join(parts))


def compile_sample(serial: str, root: str, cpp_dir: str, target: str, sources: list[str], out_dir: str,
                   log: Path | None, extra: list[str] | None = None, tag: str = "") -> list[dict]:
    results = []
    for source in sources:
        obj = f"{out_dir}/{Path(source).stem}.o"
        label = "cc-" + target.split("-")[0] + tag + "-" + Path(source).stem.replace(".", "_")
        result = measure(serial, label, compile_line(root, cpp_dir, source, obj, target, extra), root, timeout=7200)
        size = adb(serial, "shell", f"stat -c %s {obj} 2>/dev/null", check=False).stdout.strip()
        result.update({"source": source, "target": target, "object_bytes": int(size) if size.isdigit() else None})
        result.pop("command", None)
        results.append(result)
        print(f"{source:45s} {target.split('-')[0]:8s} rc={result['rc']} {result['seconds']:7.1f} s "
              f"peak {result.get('vmhwm_kb', 0) / 1024:7.0f} MiB  object {(result['object_bytes'] or 0) / 2**20:6.1f} MiB",
              flush=True)
        if log:
            with open(log, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(result) + "\n")
    return results


def hashes(folder: Path) -> dict[str, str]:
    result = {}
    for path in sorted(folder.rglob("*")):
        if path.is_file():
            result[path.relative_to(folder).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


# ---------------------------------------------------------------------------------------------
# Stage 2: the patch step, the Java side and signing on the device (docs/patchers/phone-patcher-tools.md).

ROOT = Path(__file__).resolve().parent.parent
PHONEPATCH_PROJECT = layout.PHONE_PATCH / "K2C.PhonePatch" / "K2C.PhonePatch.csproj"
KEYGEN_SOURCE = layout.PHONE_PATCH / "keygen" / "org" / "k2c" / "phone" / "KeyGen.java"
#: The entry point the build uses: the same key maker, its password from the environment or
#: standard input instead of the command line.
KEYGEN_ENV_SOURCE = layout.ANDROID_PATCHER / "keygen" / "org" / "k2c" / "phone" / "KeyGenEnv.java"
#: Compiler properties that make the mod a file fit to ship: without them the assembly carries the
#: full path of its debug file on the build machine, and differs from one build folder to the next.
PREBUILT_MOD_PROPERTIES = {"DebugType": "none", "DebugSymbols": "false"}
#: The Eclipse compiler release that runs on Android's runtime. Later releases (3.2x) call
#: javax.lang.model, which Android does not have.
ECJ = {"version": "4.6.1",
       "url": "https://repo1.maven.org/maven2/org/eclipse/jdt/core/compiler/ecj/4.6.1/ecj-4.6.1.jar",
       "sha256": "9cddda75f4a1b4469e73f44e7b61a3e897d0f657df4797f9106ffe88c4eeade0"}
JAVA_HEAP = "-Xmx768m"


def _run(cmd: list, what: str, cwd: Path | None = None) -> str:
    proc = subprocess.run([str(part) for part in cmd], cwd=cwd, capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise SystemExit(f"{what} failed:\n{(proc.stdout + proc.stderr)[-3000:]}")
    return proc.stdout + proc.stderr


def publish_phonepatch(arch: str, out: Path) -> dict:
    """Build ``port/phone-patch/K2C.PhonePatch`` as a self-contained folder for Android (``arch``: x64 or arm64).

    ``dotnet publish`` fetches Microsoft's bionic runtime pack by itself. The static libraries and
    debug files the pack brings are of no use on the device and are removed.
    """
    from . import buildpaths
    if arch not in ("x64", "arm64"):
        raise SystemExit("arch must be x64 or arm64")
    shutil.rmtree(out, ignore_errors=True)
    # No debug information: an assembly's debug directory names the folder it was compiled in.
    _run(["dotnet", "publish", PHONEPATCH_PROJECT, "-c", "Release", "-r", f"linux-bionic-{arch}",
          "--self-contained", "true", "--nologo", "-v", "q", *buildpaths.DOTNET_NO_DEBUG, "-o", out],
         "publishing k2c-phonepatch")
    removed = 0
    for path in list(out.iterdir()):
        if path.suffix in {".a", ".pdb"}:
            path.unlink()
            removed += 1
    return {"rid": f"linux-bionic-{arch}", "files": sum(1 for _ in out.iterdir()), "removed": removed,
            "bytes": sum(path.stat().st_size for path in out.iterdir())}


def art_bundle(dex_zip: Path, jar: Path, out: Path) -> dict:
    """One file Android's runtime can run with ``dalvikvm -cp``: the dex files made from ``jar``
    plus the jar's own resources.

    d8 writes only code; a tool such as the Eclipse compiler also reads tables and messages from
    its jar. Class files (now dex) and the jar's signature files are left out.
    """
    import zipfile
    counts = {"dex": 0, "resources": 0}
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as bundle:
        with zipfile.ZipFile(dex_zip) as dex:
            for name in sorted(dex.namelist()):
                if name.endswith(".dex"):
                    bundle.writestr(name, dex.read(name))
                    counts["dex"] += 1
        with zipfile.ZipFile(jar) as source:
            for entry in source.infolist():
                name = entry.filename
                upper = name.upper()
                if entry.is_dir() or name.endswith(".class") or name.endswith(".dex"):
                    continue
                if upper.startswith("META-INF/") and upper.endswith((".SF", ".RSA", ".DSA", ".EC", "MANIFEST.MF")):
                    continue
                bundle.writestr(name, source.read(entry))
                counts["resources"] += 1
    counts["bytes"] = out.stat().st_size
    return counts


def dex_for_art(d8_jar: Path, jar: Path, out: Path, work: Path, java: str = "java", min_api: int = 28) -> dict:
    """Convert a Java tool's jar on the PC into a bundle that runs on the device."""
    work.mkdir(parents=True, exist_ok=True)
    dex_zip = work / (jar.stem + "-dex.zip")
    _run([java, "-Xmx1500m", "-cp", d8_jar, "com.android.tools.r8.D8", "--release", "--min-api", str(min_api),
          "--output", dex_zip, jar], f"converting {jar.name} to dex")
    return art_bundle(dex_zip, jar, out)


def fetch_ecj(folder: Path) -> Path:
    """The Eclipse compiler's jar from Maven Central, checked against its known hash."""
    import urllib.request
    target = folder / f"ecj-{ECJ['version']}.jar"
    if not target.is_file():
        folder.mkdir(parents=True, exist_ok=True)
        request = urllib.request.Request(ECJ["url"], headers={"User-Agent": "k2c-phonetools"})
        with urllib.request.urlopen(request) as reply:
            target.write_bytes(reply.read())
    if hashlib.sha256(target.read_bytes()).hexdigest() != ECJ["sha256"]:
        raise SystemExit(f"{target}: not the Eclipse compiler release this was tested with")
    return target


def java_tools(build_tools: Path, out: Path, work: Path, downloads: Path, java_home: Path | None = None,
               only: tuple[str, ...] | None = None) -> dict:
    """The four Java tools of the device build as dex bundles in ``out``: ``d8.jar`` (dexer),
    ``ecj.jar`` (Java compiler), ``apksigner.jar`` (signer and verifier), ``keygen.jar`` (our key
    maker: ``KeyGen`` and ``KeyGenEnv``, which takes the password from the environment).
    ``only``: make just these (for example ``("keygen",)`` after a change to our own tool)."""
    bin_dir = (Path(java_home) / "bin") if java_home else None
    java = str(bin_dir / "java") if bin_dir else "java"
    javac = str(bin_dir / "javac") if bin_dir else "javac"
    d8_jar = build_tools / "lib" / "d8.jar"
    classes = work / "keygen-classes"
    shutil.rmtree(classes, ignore_errors=True)
    classes.mkdir(parents=True)
    _run([javac, "-source", "8", "-target", "8", "-Xlint:-options", "-encoding", "UTF-8", "-d", classes,
          KEYGEN_SOURCE, KEYGEN_ENV_SOURCE], "compiling KeyGen")
    import zipfile
    keygen_jar = work / "keygen.jar"
    with zipfile.ZipFile(keygen_jar, "w", zipfile.ZIP_STORED) as jar:
        for path in sorted(classes.rglob("*.class")):
            jar.write(path, path.relative_to(classes).as_posix())
    sources = {"d8": d8_jar, "apksigner": build_tools / "lib" / "apksigner.jar", "keygen": keygen_jar}
    if only is None or "ecj" in only:
        sources["ecj"] = fetch_ecj(downloads)
    return {name: dex_for_art(d8_jar, jar, out / f"{name}.jar", work, java) for name, jar in sources.items()
            if only is None or name in only}


def own_classes_dex(android_jar: Path, d8_jar: Path, unity_classes_jar: Path, unity_activity: Path, java_dir: Path,
                    work: Path, out: Path, java_home: Path | None = None, min_sdk: int = 25) -> dict:
    """The port's own Java classes as one dex file, made on the PC and fit to ship.

    They are compiled against Unity's player classes and Unity's activity (the port's activity
    extends it), which leaves only names of Unity's classes in the result; Unity's own class is
    compiled along for that and then left out. The device compiles Unity's activity itself and
    merges the three parts (``d8_line``).
    """
    import zipfile
    bin_dir = (Path(java_home) / "bin") if java_home else None
    java = str(bin_dir / "java") if bin_dir else "java"
    javac = str(bin_dir / "javac") if bin_dir else "javac"
    classes = work / "classes"
    shutil.rmtree(work, ignore_errors=True)
    classes.mkdir(parents=True)
    sources = [unity_activity] + sorted(java_dir.rglob("*.java"))
    _run([javac, "-source", "8", "-target", "8", "-Xlint:-options", "-encoding", "UTF-8", "-nowarn",
          "-bootclasspath", android_jar, "-classpath", unity_classes_jar, "-d", classes, *sources],
         "compiling the port's Java classes")
    own = [path for path in sorted(classes.rglob("*.class"))
           if not path.relative_to(classes).as_posix().startswith("com/unity3d/")]
    own_jar = work / "own-classes.jar"
    with zipfile.ZipFile(own_jar, "w", zipfile.ZIP_STORED) as jar:
        for path in own:
            jar.write(path, path.relative_to(classes).as_posix())
    dex_dir = work / "dex"
    dex_dir.mkdir()
    _run([java, "-cp", d8_jar, "com.android.tools.r8.D8", "--release", "--min-api", str(min_sdk),
          "--lib", android_jar, "--classpath", unity_classes_jar, "--classpath", classes,
          "--output", dex_dir, own_jar], "converting the port's classes to dex")
    out.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(dex_dir / "classes.dex", out)
    return {"classes": len(own), "bytes": out.stat().st_size}


def patch_line(root: str, managed: str, engine: str, mod: str, plans: list[str], out: str,
               owned_dlc: list[int], relay: str | None, game_version: str | None) -> str:
    """The device shell line of the patch step (``k2c-phonepatch patch``)."""
    parts = [f"{root}/phonepatch/k2c-phonepatch", "patch", "--managed", managed, "--engine", engine, "--mod", mod]
    for plan in plans:
        parts += ["--plan", plan]
    parts += ["--out", out, "--owned-dlc", "+".join(str(int(app)) for app in owned_dlc) or "+"]
    if relay is not None:
        parts += ["--relay", relay]
    if game_version is not None:
        parts += ["--game-version", game_version]
    return f"export HOME={root}/tmp TMPDIR={root}/tmp && exec " + " ".join(parts)


def ecj_line(tools: str, sources: list[str], android_jar: str, classpath: str, out_dir: str) -> str:
    """The device shell line that compiles Java sources with the Eclipse compiler (class files into a folder)."""
    return (f"exec dalvikvm {JAVA_HEAP} -cp {tools}/ecj.jar org.eclipse.jdt.internal.compiler.batch.Main "
            f"-source 1.8 -target 1.8 -encoding UTF-8 -nowarn -proc:none -bootclasspath {android_jar} "
            f"-classpath {classpath} -d {out_dir} " + " ".join(sources))


def d8_line(tools: str, inputs: list[str], out_dir: str, android_jar: str | None, min_sdk: int = 25) -> str:
    """The device shell line that merges jars, class files and dex files into ``classes.dex``."""
    library = f"--lib {android_jar} " if android_jar else ""
    return (f"exec dalvikvm {JAVA_HEAP} -cp {tools}/d8.jar com.android.tools.r8.D8 --release --min-api {min_sdk} "
            f"{library}--output {out_dir} " + " ".join(inputs))


def sign_line(tools: str, store: str, unsigned: str, out_apk: str, alias: str = "k2c",
              password_variable: str = "K2C_KS_PASS") -> str:
    """The device shell line that signs an APK as ``k2c/package.py`` does on a PC (schemes v2 and v3).

    The password is read from the environment, never from the command line. The v4 side file is
    switched off: nothing uses it, and making it took four times as long as the signing itself.
    """
    return (f"exec dalvikvm {JAVA_HEAP} -cp {tools}/apksigner.jar com.android.apksigner.ApkSignerTool sign "
            f"--ks {store} --ks-type PKCS12 --ks-key-alias {alias} --ks-pass env:{password_variable} "
            f"--key-pass env:{password_variable} --v1-signing-enabled false --v2-signing-enabled true "
            f"--v3-signing-enabled true --v4-signing-enabled false --alignment-preserved true "
            f"--out {out_apk} {unsigned}")


def dex_members(dexdump: Path, dex: Path) -> dict[str, set]:
    """Classes, methods and fields a dex file defines, for comparing two builds of the same code."""
    return parse_dexdump(subprocess.run([str(dexdump), str(dex)], capture_output=True, text=True,
                                        errors="replace").stdout)


def parse_dexdump(text: str) -> dict[str, set]:
    """The member lists in the output of the SDK's ``dexdump <file>``."""
    import re
    members: dict[str, set] = {"classes": set(), "methods": set(), "fields": set()}
    current, kind, name = None, None, None
    for line in text.splitlines():
        match = re.match(r"\s*Class descriptor\s*:\s*'(.+)'", line)
        if match:
            current = match.group(1)
            members["classes"].add(current)
            continue
        match = re.match(r"\s*(?:Static|Instance|Direct|Virtual) (fields|methods)\s+-\s*$", line)
        if match:
            kind = match.group(1)
            continue
        match = re.match(r"\s*name\s*:\s*'(.+)'", line)
        if match:
            name = match.group(1)
            continue
        match = re.match(r"\s*type\s*:\s*'(.+)'", line)
        if match and name is not None and kind:
            members[kind].add((current, name, match.group(1)))
            name = None
    return members


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m k2c.phonetools", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    publish = sub.add_parser("phonepatch", help="build port/phone-patch/K2C.PhonePatch as a self-contained folder for Android")
    publish.add_argument("--arch", default="x64", choices=["x64", "arm64"])
    publish.add_argument("--out", type=Path, required=True)

    tools = sub.add_parser("java-tools", help="d8, the Eclipse compiler, apksigner and KeyGen as dex bundles for the device")
    tools.add_argument("--build-tools", type=Path, required=True, help="an Android SDK build-tools folder (has lib/d8.jar)")
    tools.add_argument("--out", type=Path, required=True)
    tools.add_argument("--work", type=Path, required=True)
    tools.add_argument("--downloads", type=Path, default=ROOT / "tools" / "phone" / "java")
    tools.add_argument("--java-home", type=Path, help="a JDK 17 (default: java and javac from PATH)")

    own = sub.add_parser("own-dex", help="the port's own Java classes as a dex file to ship")
    own.add_argument("--android-jar", type=Path, required=True)
    own.add_argument("--build-tools", type=Path, required=True)
    own.add_argument("--unity-classes", type=Path, required=True, help="Unity's classes.jar")
    own.add_argument("--unity-activity", type=Path, required=True, help="Unity's UnityPlayerActivity.java")
    own.add_argument("--work", type=Path, required=True)
    own.add_argument("--out", type=Path, required=True)
    own.add_argument("--java-home", type=Path)

    layout = sub.add_parser("dotnet-layout", help="self-contained .NET folder of Unity's tools for Android")
    layout.add_argument("--deploy", type=Path, required=True, help="Unity's il2cpp/build/deploy folder")
    layout.add_argument("--runtime-pack", type=Path, required=True)
    layout.add_argument("--host-pack", type=Path, required=True)
    layout.add_argument("--out", type=Path, required=True)
    layout.add_argument("--tool", action="append", default=[], help="tool to make a host for (default: il2cpp, UnityLinker)")

    rsp = sub.add_parser("rsp", help="rewrite a response file for the device")
    rsp.add_argument("source", type=Path)
    rsp.add_argument("out", type=Path)
    rsp.add_argument("--map", action="append", default=[], metavar="HOST=DEVICE")
    rsp.add_argument("--drop", action="append", default=[], metavar="PREFIX")
    rsp.add_argument("--add", action="append", default=[], metavar="OPTION")

    run = sub.add_parser("measure", help="run a shell line on the device; report time and peak memory")
    run.add_argument("--serial", required=True)
    run.add_argument("--label", required=True)
    run.add_argument("--dir", default="/data/local/tmp/k2c")
    run.add_argument("--timeout", type=float)
    run.add_argument("--json", type=Path, help="append the result to this JSON-lines file")
    run.add_argument("line", help="the shell line to run on the device")

    termux = sub.add_parser("termux-bundle", help="Termux packages and their dependencies as one tar for the device")
    termux.add_argument("--arch", default="x86_64", choices=["x86_64", "aarch64"])
    termux.add_argument("--out", type=Path, required=True)
    termux.add_argument("package", nargs="+")

    sample = sub.add_parser("compile-sample", help="compile generated files on the device, one at a time, measured")
    sample.add_argument("--serial", required=True)
    sample.add_argument("--root", default="/data/local/tmp/k2c")
    sample.add_argument("--cpp-dir", default="/data/local/tmp/k2c/work/cpp")
    sample.add_argument("--target", default="aarch64-linux-android25")
    sample.add_argument("--out-dir", default="/data/local/tmp/k2c/work/obj")
    sample.add_argument("--json", type=Path)
    sample.add_argument("--tag", default="")
    sample.add_argument("--extra", action="append", default=[], help="extra compiler flag (repeatable)")
    sample.add_argument("source", nargs="+")

    digest = sub.add_parser("hashes", help="SHA-256 of every file under a folder, as JSON")
    digest.add_argument("folder", type=Path)
    digest.add_argument("--out", type=Path)

    args = parser.parse_args(argv)
    if args.command == "phonepatch":
        print(json.dumps(publish_phonepatch(args.arch, args.out), indent=1))
        return 0
    if args.command == "java-tools":
        print(json.dumps(java_tools(args.build_tools, args.out, args.work, args.downloads, args.java_home), indent=1))
        return 0
    if args.command == "own-dex":
        print(json.dumps(own_classes_dex(args.android_jar, args.build_tools / "lib" / "d8.jar", args.unity_classes,
                                         args.unity_activity, layout.ANDROID_SHELL / "java", args.work, args.out,
                                         args.java_home), indent=1))
        return 0
    if args.command == "dotnet-layout":
        print(json.dumps(dotnet_layout(args.deploy, args.runtime_pack, args.host_pack, args.out,
                                       args.tool or ["il2cpp", "UnityLinker"]), indent=1))
    elif args.command == "rsp":
        mapping = [tuple(item.split("=", 1)) for item in args.map]
        rewrite_rsp(args.source, args.out, mapping, args.drop, args.add)
    elif args.command == "measure":
        result = measure(args.serial, args.label, args.line, args.dir, args.timeout)
        print(json.dumps(result, indent=1))
        if args.json:
            with open(args.json, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(result) + "\n")
        return 0 if result.get("rc") == 0 else 1
    elif args.command == "termux-bundle":
        report = termux_bundle(args.arch, args.package, args.out)
        print(json.dumps({key: value for key, value in report.items() if key != "packages"}, indent=1))
        for package in report["packages"]:
            print(f"  {package['name']} {package['version']}  {package['bytes'] / 2**20:.1f} MiB")
    elif args.command == "compile-sample":
        results = compile_sample(args.serial, args.root, args.cpp_dir, args.target, args.source, args.out_dir,
                                 args.json, args.extra, args.tag)
        return 0 if all(result["rc"] == 0 for result in results) else 1
    elif args.command == "hashes":
        text = json.dumps(hashes(args.folder), indent=0)
        if args.out:
            args.out.write_text(text, encoding="utf-8")
        else:
            print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
