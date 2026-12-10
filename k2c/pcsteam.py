# SPDX-License-Identifier: AGPL-3.0-or-later
"""The PC patcher's Steam sign-in: step 2's third route ("sign in with Steam").

The phone app's plain-Java Steam classes (``SteamSignIn``, ``DepotDownload``, ``JavaSteamBackend``,
``Redactor``, from ``apps/android-patcher/app/src/main/java``) are compiled, unchanged in what they
do, with a small command-line front of their own (``apps/pc-patcher/steam``) into one jar, and run
on the Java runtime the patcher fetches anyway. This module fetches the pinned third-party jars
(``apps/android-patcher/app/steam-libs.json``; the plain-Java counterpart of an Android-only entry
is listed there under ``jvm_libraries``), starts the tool, and talks to it in lines:

    tool -> here   @ask account | password | code app|email [wrong] | approval [waiting]
                   @say TEXT   @log TEXT   @owned {json}   @progress DONE TOTAL downloading
                   @done {json}   @error KIND TEXT
    here -> tool   one line per @ask

Secrets: the password and the Steam Guard codes are read without echo (``getpass``) and go to the
tool on its stdin only: never in its arguments, its environment, a file or a log. Every log line
has passed the tool's ``Redactor``; this side replaces what it typed once more. The sign-in token
is not kept: one sign-in per download.

DLC: what the sign-in's licences name (``@owned``) is written to ``owned.json`` in the same form as
the phone patcher's, and only after the download passed the patcher's file check. A list from an
earlier run is deleted before a new sign-in starts, so it is never used for another download.

    python -m k2c.pcsteam probe       connect to Steam as nobody and read the game's public facts
    python -m k2c.pcsteam compile --out <jar>   compile the tool (packaging does this)

See docs/patchers/pc-patcher.md, "Steam sign-in".
"""
from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from . import layout
from .androidsdk import ToolError

APP_ID = 701160
TOOL_MAIN = "org.k2c.patcher.PcSteamMain"
TOOL_JAR = "k2c-steam.jar"
#: The phone app's Steam classes that the tool is compiled with, from their own folder (no copies).
SHARED_DIR = layout.ANDROID_PATCHER / "app" / "src" / "main" / "java" / "org" / "k2c" / "patcher"
SHARED_SOURCES = ("Redactor.java", "DepotDownload.java", "SteamBackend.java", "SteamSource.java", "SteamSignIn.java",
                  "JavaSteamBackend.java")
TOOL_DIR = layout.PC_STEAM / "src" / "org" / "k2c" / "patcher"
TOOL_SOURCES = ("PcSteamTool.java", "PcSteamMain.java")
#: The tests' front over the made-up Steam: never compiled into what the patcher ships.
FAKE_DIR = layout.PC_STEAM / "test" / "org" / "k2c" / "patcher"
FAKE_MAIN = "org.k2c.patcher.PcSteamFake"
#: In the packaged program: the compiled tool and the pin list (``pcpatcher.package`` puts them there).
PACKAGED = Path(__file__).resolve().parent / "steamtool"
OWNED_FILE = "owned.json"
LOG_FILE = "steam.log"
LOG_LIMIT = 256 << 10
JAVA_HEAP = "-Xmx768m"
#: Kinds of ``@error``: the sign-in or the download ended without a game copy.
KINDS = ("cancelled", "offline", "wrong-password", "wrong-code", "throttled", "expired", "not-owned", "refused",
         "no-space", "failed")

SIGN_IN_TEXT = ("Sign in to Steam. The game is downloaded from Steam with the account that owns Kingdom Two Crowns.\n"
                "Your password goes to Steam only and is not saved.")
WRONG_CODE_TEXT = "Steam did not accept that code. Codes change every 30 seconds; try the current one."
APPROVAL_TEXT = "Approve the sign-in in your Steam app, or type the code it shows."
APPROVAL_WAITING_TEXT = "Steam has not seen the approval yet."
#: The questions, as ``ask`` and ``ask_secret`` get them (the window tells them apart by these).
ACCOUNT_PROMPT = "Steam account name: "
PASSWORD_PROMPT = "Password: "
CODE_PROMPTS = {"app": "Steam Guard code from the Steam app: ", "email": "Steam Guard code from the e-mail Steam sent you: "}
APPROVAL_PROMPT = "Code, or Enter after approving: "


class SteamError(ToolError):
    """The sign-in or the download ended; ``kind`` is one of :data:`KINDS`."""

    def __init__(self, kind: str, text: str):
        super().__init__(text)
        self.kind = kind


# -- the pinned jars ------------------------------------------------------------------------------

def pin_file() -> Path:
    packaged = PACKAGED / "steam-libs.json"
    if packaged.is_file():
        return packaged
    from . import patcherapp
    return patcherapp.STEAM_LIBS


def jvm_libraries(spec: dict) -> list[dict]:
    """The jars for a plain Java runtime: every entry of ``libraries`` except the Android-only ones a
    ``jvm_libraries`` entry replaces, plus those entries. Checked like the phone's list."""
    extra = spec.get("jvm_libraries", [])
    files = {lib["file"] for lib in spec["libraries"]}
    for lib in extra:
        for key in ("group", "module", "version", "file", "sha256", "licence", "platform", "replaces"):
            if not isinstance(lib.get(key), str) or not lib[key]:
                raise ValueError(f"steam-libs.json: '{key}' is missing in {lib.get('file')!r}")
        if not re.fullmatch(r"[0-9a-f]{64}", lib["sha256"]):
            raise ValueError(f"steam-libs.json: {lib['file']} has no SHA-256 sum")
        if "SNAPSHOT" in lib["version"] or not lib["file"].endswith(".jar") or lib["platform"] != "jvm":
            raise ValueError(f"steam-libs.json: {lib['file']} is not a pinned release jar for a plain Java runtime")
        if lib["replaces"] not in files:
            raise ValueError(f"steam-libs.json: {lib['file']} replaces {lib['replaces']}, which is not listed")
    replaced = {lib["replaces"] for lib in extra}
    chosen = [lib for lib in spec["libraries"] if lib["file"] not in replaced] + list(extra)
    left = [lib["file"] for lib in chosen if not lib["file"].endswith(".jar")]
    if left:
        raise ValueError("steam-libs.json: no plain-Java counterpart for " + ", ".join(left))
    return chosen


def load_libraries(path: Path | None = None) -> tuple[dict, list[dict]]:
    from . import patcherapp
    spec = patcherapp.load_steam_libs(path or pin_file())
    return spec, jvm_libraries(spec)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def fetch_libraries(dest: Path, say=print, progress=None, opener=None, pins: Path | None = None) -> list[Path]:
    """Download the pinned jars into ``dest`` (once) and check every sum, also of jars already there.
    A file with another sum is deleted and nothing runs: a changed jar is never used."""
    from . import patcherapp
    spec, libs = load_libraries(pins)
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    opener = opener or (lambda url: urllib.request.urlopen(url, timeout=120))
    missing = [lib for lib in libs if not (dest / lib["file"]).is_file() or _sha256(dest / lib["file"]) != lib["sha256"]]
    if missing:
        total = sum(int(lib.get("bytes") or 0) for lib in missing)
        say(f"getting the Steam library ({len(missing)} files, {total / 2**20:.0f} MB, once)")
        done = 0
        for lib in missing:
            path = dest / lib["file"]
            partial = path.with_name(path.name + ".part")
            try:
                with opener(patcherapp.steam_lib_url(spec, lib)) as response, open(partial, "wb") as handle:
                    while True:
                        block = response.read(1 << 18)
                        if not block:
                            break
                        handle.write(block)
                        done += len(block)
                        if progress:
                            progress(done, total, "the Steam library")
            except OSError as error:
                partial.unlink(missing_ok=True)
                raise ToolError(f"{lib['file']}: the download failed: {error}") from error
            if _sha256(partial) != lib["sha256"]:
                partial.unlink()
                raise ToolError(f"{lib['file']}: the downloaded file does not have the pinned SHA-256 sum")
            os.replace(partial, path)
    return [dest / lib["file"] for lib in libs]


# -- the tool -------------------------------------------------------------------------------------

def tool_sources() -> list[Path]:
    return [SHARED_DIR / name for name in SHARED_SOURCES] + [TOOL_DIR / name for name in TOOL_SOURCES]


def find_javac() -> Path:
    """A JDK's javac, for compiling the tool from source (the packaged patcher brings it compiled)."""
    from . import patcherapp
    try:
        return Path(patcherapp.find_javac())
    except (ToolError, OSError):
        pass
    for candidate in sorted((layout.ROOT / "tools" / "jdk17").glob("*/bin/javac*")):
        return candidate
    raise ToolError("the Steam sign-in tool must be compiled from source here, and that needs a JDK 17 "
                    "(set JAVA_HOME); the packaged patcher brings it compiled")


def write_jar(classes: Path, jar: Path) -> Path:
    """Classes into a jar, in name order and with fixed times (the same sources make the same bytes)."""
    jar.parent.mkdir(parents=True, exist_ok=True)
    partial = jar.with_name(jar.name + ".part")
    with zipfile.ZipFile(partial, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(zipfile.ZipInfo("META-INF/MANIFEST.MF", (1980, 1, 1, 0, 0, 0)),
                         "Manifest-Version: 1.0\r\nCreated-By: k2c.pcsteam\r\n\r\n")
        for path in sorted(classes.rglob("*.class")):
            info = zipfile.ZipInfo(path.relative_to(classes).as_posix(), (1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, path.read_bytes())
    os.replace(partial, jar)
    return jar


def compile_classes(sources: list[Path], classes: Path, classpath: list[Path] = (), javac: Path | None = None) -> Path:
    javac = Path(javac or find_javac())
    shutil.rmtree(classes, ignore_errors=True)
    classes.mkdir(parents=True)
    command = [str(javac), "--release", "17", "-encoding", "UTF-8", "-nowarn", "-d", str(classes)]
    if classpath:
        command += ["-cp", os.pathsep.join(str(path) for path in classpath)]
    result = subprocess.run(command + [str(path) for path in sources], capture_output=True, text=True,
                            encoding="utf-8", errors="replace")
    if result.returncode != 0:
        raise ToolError("the Steam sign-in tool did not compile:\n" + (result.stdout + result.stderr)[-3000:])
    return classes


def compile_tool(jar: Path, libs: list[Path], javac: Path | None = None) -> Path:
    """The shipped tool: the phone's shared classes and the PC front, without the made-up Steam."""
    classes = jar.parent / (jar.stem + "-classes")
    try:
        compile_classes(tool_sources(), classes, libs, javac)
        return write_jar(classes, jar)
    finally:
        shutil.rmtree(classes, ignore_errors=True)


def sources_digest(libs: list[Path] = ()) -> str:
    digest = hashlib.sha256()
    for path in tool_sources():
        digest.update(path.name.encode() + b"\0" + path.read_bytes() + b"\0")
    for lib in libs:
        digest.update(Path(lib).name.encode() + b"\0")
    return digest.hexdigest()


def tool_jar(tools_root: Path, libs: list[Path], say=print) -> Path:
    """The compiled tool: the one the package brings, else compiled from source once per change."""
    packaged = PACKAGED / TOOL_JAR
    if packaged.is_file():
        return packaged
    if getattr(sys, "frozen", False):
        raise ToolError(f"the Steam sign-in tool is missing from this patcher ({packaged})")
    jar = Path(tools_root) / "steam-tool" / sources_digest(libs)[:16] / TOOL_JAR
    if not jar.is_file():
        say("compiling the Steam sign-in tool (from source, once)")
        shutil.rmtree(jar.parent.parent, ignore_errors=True)
        compile_tool(jar, libs)
    return jar


def java_command(java: Path, classpath: list[Path], main: str, arguments: list[str]) -> list[str]:
    """The tool's command line: only folders and the mode, never anything the player typed."""
    return [str(java), JAVA_HEAP, "-Dfile.encoding=UTF-8", "-cp", os.pathsep.join(str(path) for path in classpath),
            main, *arguments]


def real_command(tools_root: Path, say=print, progress=None):
    """A function of the destination folder giving the real tool's command line; fetches what it needs."""
    from . import pctools
    tools_root = Path(tools_root)
    try:
        java = pctools.ensure_java(tools_root, say=say, progress=progress)
    except pctools.ProvisionError as error:
        raise ToolError(str(error)) from error
    libs = fetch_libraries(tools_root / "steam", say, progress)
    jar = tool_jar(tools_root, libs, say)
    return lambda *arguments: java_command(java, [jar, *libs], TOOL_MAIN, list(arguments))


# -- the conversation ------------------------------------------------------------------------------

class Log:
    """``steam.log``: the tool's lines, already cleaned by its Redactor, cleaned here once more; at
    most :data:`LOG_LIMIT` bytes (the older half goes)."""

    def __init__(self, path: Path | None):
        self.path = Path(path) if path else None
        self.lines: list[str] = []
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.path.is_file() and self.path.stat().st_size > LOG_LIMIT:
                data = self.path.read_bytes()[-LOG_LIMIT // 2:]
                self.path.write_bytes(data[data.find(b"\n") + 1:])

    def __call__(self, text: str) -> None:
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {text}"
        self.lines.append(line)
        if self.path:
            with open(self.path, "a", encoding="utf-8") as handle:
                handle.write(line + "\n")


@dataclass
class Result:
    owned: dict | None = None
    summary: str = ""
    done: dict | None = None
    probe: dict | None = None
    depot: Path | None = None
    log: list[str] = field(default_factory=list)


def _clean(text: str, secrets: list[str]) -> str:
    for secret in sorted(secrets, key=len, reverse=True):
        if len(secret) >= 3:
            text = re.sub(re.escape(secret), "[hidden]", text, flags=re.IGNORECASE)
    return text


def converse(command: list[str], ask=input, ask_secret=getpass.getpass, say=print, progress=None, log=None,
             env: dict | None = None) -> Result:
    """Run the tool and answer its questions. Raises :class:`SteamError` when it ends with ``@error``."""
    log = log or Log(None)
    secrets: list[str] = []
    result = Result()
    error = None
    proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0)

    def drain() -> None:
        for raw in proc.stderr:
            text = raw.decode("utf-8", "replace").rstrip("\r\n")
            if text:
                log("stderr: " + _clean(text, secrets))

    reader = threading.Thread(target=drain, daemon=True)
    reader.start()

    def answer(question: str) -> str | None:
        words = question.split()
        what = words[0] if words else ""
        try:
            if what == "account":
                reply = ask(ACCOUNT_PROMPT).strip()
            elif what == "password":
                reply = ask_secret(PASSWORD_PROMPT)
            elif what == "code":
                if "wrong" in words:
                    say(WRONG_CODE_TEXT)
                reply = ask_secret(CODE_PROMPTS["email" if "email" in words else "app"]).strip()
            elif what == "approval":
                say(APPROVAL_WAITING_TEXT if "waiting" in words else APPROVAL_TEXT)
                reply = ask_secret(APPROVAL_PROMPT).strip()
            else:
                reply = ""
        except EOFError:
            return None
        reply = reply.replace("\r", "").replace("\n", "")
        if reply:
            secrets.append(reply)
        return reply

    try:
        for raw in proc.stdout:
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            word, _, rest = line.partition(" ")
            if word == "@ask":
                if proc.stdin.closed:
                    continue
                reply = answer(rest)
                if reply is None:
                    proc.stdin.close()        # the tool reads the end of its input and stops
                    continue
                try:
                    proc.stdin.write(reply.encode("utf-8") + b"\n")
                    proc.stdin.flush()
                except OSError:
                    pass                      # the tool has ended; its last lines say why
                del reply
            elif word == "@say":
                text = _clean(rest, secrets)
                result.summary = text
                say(text)
            elif word == "@log":
                log(_clean(rest, secrets))
            elif word == "@owned":
                result.owned = json.loads(rest)
            elif word == "@progress":
                parts = rest.split(None, 2)
                if progress and len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
                    progress(int(parts[0]), int(parts[1]), parts[2] if len(parts) > 2 else "")
            elif word == "@done":
                result.done = json.loads(rest)
            elif word == "@probe":
                result.probe = json.loads(rest)
            elif word == "@error":
                kind, _, text = rest.partition(" ")
                error = (kind if kind in KINDS else "failed", _clean(text, secrets))
            elif line:
                log("tool: " + _clean(line, secrets))
        proc.wait()
    except BaseException:
        proc.kill()
        proc.wait()
        raise
    finally:
        for stream in (proc.stdin, proc.stdout):
            try:
                stream.close()
            except OSError:
                pass
        reader.join(5)
        try:
            proc.stderr.close()
        except OSError:
            pass
        secrets.clear()
    result.log = list(log.lines)
    if error:
        log(f"ended: {error[0]}")
        raise SteamError(*error)
    if proc.returncode != 0:
        raise SteamError("failed", f"the Steam tool stopped (exit code {proc.returncode})")
    return result


# -- route (c): sign in, download, and the list of owned DLC --------------------------------------

def folder(storage: Path) -> Path:
    """The patcher's Steam folder: ``depot/`` (the downloaded copy), ``owned.json``, ``steam.log``."""
    return Path(storage) / "steam"


def forget_owned(steam_folder: Path) -> None:
    (Path(steam_folder) / OWNED_FILE).unlink(missing_ok=True)


def write_owned(steam_folder: Path, owned: dict) -> list[int]:
    """``owned.json`` as the phone patcher writes it: ``{"app": 701160, "game": true, "dlc": [...]}``.
    App ids only, nothing that names the account. Written whole or not at all. Returns the DLC list."""
    if not isinstance(owned, dict) or owned.get("app") != APP_ID or owned.get("game") is not True:
        raise ToolError("the sign-in did not report that the account owns Kingdom Two Crowns")
    dlc = owned.get("dlc")
    if not isinstance(dlc, list) or not all(isinstance(app, int) and not isinstance(app, bool) and app > 0
                                            for app in dlc):
        raise ToolError("the sign-in reported a DLC list that is not a list of app ids")
    path = Path(steam_folder) / OWNED_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + ".part")
    partial.write_text(json.dumps({"app": APP_ID, "game": True, "dlc": list(dlc)}, indent=1) + "\n", encoding="utf-8")
    os.replace(partial, path)
    return list(dlc)


def read_owned(steam_folder: Path) -> dict | None:
    try:
        return json.loads((Path(steam_folder) / OWNED_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def sign_in_and_download(storage: Path, command=None, tools_root: Path | None = None, ask=input,
                         ask_secret=getpass.getpass, say=print, progress=None, fetch_progress=None,
                         manifest: str | None = None) -> Result:
    """Sign in and download the game into ``<storage>/steam/depot``: ``manifest`` of the macOS depot
    (the game version the patcher supports), else the one Steam's public branch is at. ``command`` maps
    the mode's arguments to a command line (the real tool when None). The DLC list is returned, not written:
    the caller writes it with :func:`write_owned` once the copy passed the file check."""
    steam = folder(storage)
    forget_owned(steam)                       # never carried over to another download
    steam.mkdir(parents=True, exist_ok=True)
    depot = steam / "depot"
    if command is None:
        command = real_command(Path(tools_root or Path(storage) / "tools"), say, fetch_progress)
    from . import pctools
    say(SIGN_IN_TEXT)
    arguments = ["download", "--dest", str(depot)] + (["--manifest", str(int(manifest))] if manifest else [])
    result = converse(command(*arguments), ask, ask_secret, say, progress,
                      Log(steam / LOG_FILE), env=pctools.clean_environment())
    if not result.owned or result.owned.get("game") is not True or result.done is None:
        raise SteamError("failed", "the sign-in ended without a complete download")
    result.depot = depot
    return result


def probe(tools_root: Path, say=print) -> dict:
    """Connect to Steam as nobody and read the game's public facts (the tests' one look at real Steam)."""
    from . import pctools
    command = real_command(tools_root, say)
    result = converse(command("probe"), say=say, log=Log(None), env=pctools.clean_environment())
    return result.probe or {}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m k2c.pcsteam", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    probe_parser = sub.add_parser("probe", help="connect to Steam as nobody and read the game's public facts")
    probe_parser.add_argument("--tools", type=Path, default=layout.ROOT / "tools" / "pc-patcher")
    compile_parser = sub.add_parser("compile", help="compile the tool into a jar")
    compile_parser.add_argument("--out", type=Path, required=True)
    compile_parser.add_argument("--libs", type=Path, default=layout.ROOT / "tools" / "pc-patcher" / "steam")
    args = parser.parse_args(argv)
    try:
        if args.command == "probe":
            print(json.dumps(probe(args.tools), indent=1))
        else:
            print(compile_tool(args.out.resolve(), fetch_libraries(args.libs)))
        return 0
    except ToolError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
