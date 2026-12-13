# SPDX-License-Identifier: AGPL-3.0-or-later
"""Patch bundles: make one, sign it, check it, and write the ``release.json`` that offers it.

A patch bundle is what changes when the patch changes and the compilers do not: the build's
Python, the prebuilt mod, the port's own classes, its manifest and resources, the patch plans. One
bundle per game version serves both patchers: the phone patcher and the PC patcher read the same
``parts/`` and ``k2c/`` (``k2c/pcpatches.py``; docs/patchers/patcher-versions.md, "Patch bundles in
the PC patcher"). It is a zip of a few megabytes::

    patch.json      the manifest: patch version, the game versions it is for, the least patcher it
                    needs, the protocol version, notes for the player, the SHA-256 of every other file
    parts/...       the "parts" folder k2c/phonebuild.py reads
    k2c/...         the build's Python (it shadows the copy in the patcher's tool archive)

The bundle is signed as a whole: a detached ECDSA signature (P-256, SHA-256, DER, base64) that
travels in ``release.json`` (``games.<game version>.bundle.signature``, with ``key_id``, the
SHA-256 of the signing key's public half; the form is in docs/patchers/patcher-versions.md). Both
patchers hold the public key (``--patch-key`` of ``python -m k2c release``) and use no bundle whose
signature does not verify: the bundle's scripts run in the patcher and its code is built into the
game. Nothing of the game or of Unity is in a bundle.

    python -m k2c.patchbundle keygen --out work/patch-key           a key pair (keep the private half out of the tree)
    python -m k2c.patchbundle make --key work/patch-key/private.pem --out work/patch-release \\
        --base-url https://example.org/k2c [--patcher-page URL] [--android APK --pc ZIP --download-url URL]
        [--min-patcher V] [--min-version V] [--min-version-android V] [--min-version-pc V]
                                                                    the bundle, its signature and release.json
    python -m k2c.patchbundle verify BUNDLE --signature SIG --key PUBLIC.pem
    python -m k2c.patchbundle check release.json                    the release file's form

``make`` and ``verify`` refuse a bundle whose files name the build machine's home folder or the
repository's folder (``k2c/buildpaths.py``: a compiled library that kept its source paths).
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import re
import sys
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
#: The form of a bundle's manifest. A patcher refuses a form it does not know.
MANIFEST_VERSION = 1
#: A fixed time for every entry, so the same input gives the same bytes.
ZIP_TIME = (2020, 1, 1, 0, 0, 0)
VERSION = re.compile(r"^\d+(\.\d+){0,3}(-[0-9A-Za-z.]+)?$")


class PatchError(RuntimeError):
    pass


def _crypto():
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
    except ImportError as error:                               # pragma: no cover - depends on the PC
        raise PatchError("the Python package 'cryptography' is needed to sign and check patch bundles") from error
    return ec, hashes, serialization, InvalidSignature


def keygen(folder: Path) -> tuple[Path, Path]:
    """Make an ECDSA P-256 key pair: ``private.pem`` (PKCS#8, not encrypted) and ``public.pem``.

    The private half signs releases and belongs outside the repository and outside any backup that
    is shared. A key that exists is never replaced.
    """
    ec, _, serialization, _ = _crypto()
    private, public = folder / "private.pem", folder / "public.pem"
    if private.exists():
        raise PatchError(f"{private} exists; a signing key is not replaced")
    folder.mkdir(parents=True, exist_ok=True)
    key = ec.generate_private_key(ec.SECP256R1())
    private.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                          serialization.NoEncryption()))
    public.write_bytes(key.public_key().public_bytes(serialization.Encoding.PEM,
                                                     serialization.PublicFormat.SubjectPublicKeyInfo))
    return private, public


def sign(data: bytes, private_key: Path) -> str:
    """The detached signature of ``data``: ECDSA P-256 with SHA-256, DER, base64."""
    ec, hashes, serialization, _ = _crypto()
    key = serialization.load_pem_private_key(private_key.read_bytes(), password=None)
    if not isinstance(key, ec.EllipticCurvePrivateKey) or key.curve.name != "secp256r1":
        raise PatchError(f"{private_key} is not an ECDSA P-256 key")
    return base64.b64encode(key.sign(data, ec.ECDSA(hashes.SHA256()))).decode("ascii")


def verify(data: bytes, signature: str, public_key: Path) -> bool:
    ec, hashes, serialization, invalid = _crypto()
    key = serialization.load_pem_public_key(public_key.read_bytes())
    try:
        key.verify(base64.b64decode(signature, validate=True), data, ec.ECDSA(hashes.SHA256()))
    except (invalid, ValueError):
        return False
    return True


def bundle_name(game_version: str, patch_version: str) -> str:
    return f"k2c-patch-{game_version}-{patch_version}.zip"


def manifest(files: dict[str, bytes], patch_version: str, game_versions: list[str], min_patcher: str,
             protocol: int, notes: str) -> dict:
    for name, value in (("patch version", patch_version), ("least patcher version", min_patcher)):
        if not VERSION.match(value):
            raise PatchError(f"the {name} {value!r} is not a version")
    if not game_versions:
        raise PatchError("a patch is made for at least one game version")
    for path in files:
        parts = path.split("/")
        if path == "patch.json" or path.startswith("/") or "\\" in path or any(part in ("", ".", "..") for part in parts):
            raise PatchError(f"{path!r} cannot be a file of a patch bundle")
    return {"version": MANIFEST_VERSION, "patch_version": patch_version, "game_versions": list(game_versions),
            "min_patcher": min_patcher, "protocol": int(protocol), "notes": notes,
            "files": {path: hashlib.sha256(files[path]).hexdigest() for path in sorted(files)}}


def pack(files: dict[str, bytes], patch_version: str, game_versions: list[str], min_patcher: str,
         protocol: int, notes: str = "") -> bytes:
    """The bundle's bytes. The same input gives the same bytes."""
    listing = manifest(files, patch_version, game_versions, min_patcher, protocol, notes)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        def put(path: str, data: bytes) -> None:
            info = zipfile.ZipInfo(path, ZIP_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, data)
        put("patch.json", (json.dumps(listing, indent=1) + "\n").encode("utf-8"))
        for path in sorted(files):
            put(path, files[path])
    return buffer.getvalue()


def read(data: bytes) -> tuple[dict, dict[str, bytes]]:
    """Open a bundle and check it against its own manifest; returns (manifest, files)."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = [info.filename for info in archive.infolist() if not info.is_dir()]
            if len(names) != len(set(names)):
                raise PatchError("the bundle names a file twice")
            if "patch.json" not in names:
                raise PatchError("the bundle has no manifest")
            listing = json.loads(archive.read("patch.json").decode("utf-8"))
            files = {name: archive.read(name) for name in names if name != "patch.json"}
    except (zipfile.BadZipFile, ValueError, KeyError) as error:
        raise PatchError(f"not a patch bundle: {error}") from error
    if not isinstance(listing, dict) or listing.get("version") != MANIFEST_VERSION:
        raise PatchError("the bundle's manifest is of a form this tool does not know")
    wanted = listing.get("files")
    if not isinstance(wanted, dict) or set(wanted) != set(files):
        raise PatchError("the bundle's files are not the ones its manifest lists")
    for name, digest in wanted.items():
        if hashlib.sha256(files[name]).hexdigest() != digest:
            raise PatchError(f"{name} is not what the manifest says")
    return listing, files


def patch_files(parts: dict | None = None) -> dict[str, bytes]:
    """The files of the patch as this checkout and ``work/patcher-app/parts`` have them."""
    from . import patcherbundle
    found, missing = patcherbundle.patch_files(parts if parts is not None else patcherbundle.default_parts())
    if missing:
        raise PatchError("the patch's parts are not complete (python -m k2c.patcherbundle parts): " + ", ".join(missing))
    files: dict[str, bytes] = {}
    for _, path, data in found:
        if path.startswith("python/app/k2c/"):
            files["k2c/" + path[len("python/app/k2c/"):]] = data
        elif path.startswith("parts/"):
            files[path] = data
        else:
            raise PatchError(f"{path} has no place in a patch bundle")
    # One bundle for both patchers: the PC patcher builds from the same files (k2c/pcpatches.py).
    from . import pcpatches
    lacking = pcpatches.missing_for_pc(files)
    if lacking:
        raise PatchError("the PC patcher could not build from this bundle; it lacks " + ", ".join(lacking))
    return files


#: The members a release file holds (docs/patchers/patcher-versions.md, "The release file").
SHA256 = re.compile(r"^[0-9a-f]{64}$")
BASE64 = re.compile(r"^[A-Za-z0-9+/]+={0,2}$")
FILE_NAME = re.compile(r"^[0-9A-Za-z._+-]{1,128}$")
DOWNLOADS = ("android", "pc")
#: The oldest patcher still allowed to build: ``patcher.min_version`` for every patcher, and
#: ``patcher.android.min_version`` / ``patcher.pc.min_version`` in place of it for one of them.
MIN_VERSION = "min_version"


def release_version(value) -> bool:
    """A version a reader compares: numeric parts, no suffix (``1.0.0``, not ``1.0.0-rc``)."""
    return isinstance(value, str) and bool(VERSION.match(value)) and "-" not in value


def _numbers(value: str) -> list[int]:
    return [int(part) for part in value.split("-")[0].split(".")]


def newer_than(a: str, b: str) -> bool:
    """Whether version ``a`` is later than ``b`` by their numeric parts (a missing part is 0)."""
    x, y = _numbers(a), _numbers(b)
    width = max(len(x), len(y))
    return x + [0] * (width - len(x)) > y + [0] * (width - len(y))


def key_id(key: Path) -> str:
    """The id of a signing key: the SHA-256 of its public half (DER, SubjectPublicKeyInfo), hex.
    ``key`` is either half (PEM)."""
    _, _, serialization, _ = _crypto()
    text = key.read_bytes()
    if b"PRIVATE KEY" in text:
        public = serialization.load_pem_private_key(text, password=None).public_key()
    else:
        public = serialization.load_pem_public_key(text)
    der = public.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return hashlib.sha256(der).hexdigest()


def download(path: Path, url: str, version: str) -> dict:
    """A patcher download as ``patcher.android`` or ``patcher.pc`` lists it."""
    data = path.read_bytes()
    return {"version": version, "file": path.name, "url": url, "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest()}


def release_json(games: dict[str, dict], patcher_version: str, patcher_page: str = "",
                 downloads: dict[str, dict] | None = None, min_version: str = "",
                 min_versions: dict[str, str] | None = None) -> dict:
    """The release file: the newest patcher (``patcher``) and, per game version, the newest patch
    and its bundle (``games``). ``min_version`` (``patcher.min_version``) is the oldest patcher
    still allowed to build; ``min_versions`` the same for one platform (``android``, ``pc``:
    ``patcher.<platform>.min_version``, only beside that platform's download). The form is checked
    before it is returned."""
    patcher: dict = {"version": patcher_version}
    if patcher_page:
        patcher["page"] = patcher_page
    if min_version:
        patcher[MIN_VERSION] = min_version
    for kind, item in (downloads or {}).items():
        patcher[kind] = dict(item)
    for kind, value in (min_versions or {}).items():
        if not value:
            continue
        if kind not in DOWNLOADS:
            raise PatchError(f"no platform {kind!r} (one of: {', '.join(DOWNLOADS)})")
        if kind not in patcher:
            raise PatchError(f"a least {kind} patcher needs the {kind} download listed (--{kind})")
        patcher[kind][MIN_VERSION] = value
    release = {"patcher": patcher, "games": games}
    problems = check_release(release)
    if problems:
        raise PatchError("the release file would not be readable: " + "; ".join(problems))
    return release


def offer(data: bytes, signature: str, url: str, key: str) -> dict:
    """One game version's entry in ``games``: the patch of the bundle ``data`` and where it is."""
    listing, _ = read(data)
    return {"patch": listing["patch_version"], "protocol": listing["protocol"], "min_patcher": listing["min_patcher"],
            "note": listing["notes"],
            "bundle": {"url": url, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
                       "signature": signature, "key_id": key}}


def check_release(release) -> list[str]:
    """What is wrong with a release file's content (parsed JSON), as sentences; empty when it is
    one. Unknown members are allowed (``about``, ``sample`` and later additions): readers ignore
    them."""
    problems: list[str] = []

    def https(value) -> bool:
        return isinstance(value, str) and value.startswith("https://") and len(value) <= 2048 and not any(
            c.isspace() for c in value)

    def count(value) -> bool:
        return isinstance(value, int) and not isinstance(value, bool) and value > 0

    if not isinstance(release, dict):
        return ["it is not a JSON object"]
    patcher = release.get("patcher")
    if not isinstance(patcher, dict):
        problems.append("no \"patcher\" object")
    else:
        if not VERSION.match(str(patcher.get("version", ""))):
            problems.append("patcher.version is not a version")
        if "page" in patcher and not https(patcher["page"]):
            problems.append("patcher.page is not an https:// address")
        # The oldest patcher still allowed to build: a release version that a patcher of this
        # release reaches (else every patcher of that platform would be refused for good).
        newest = str(patcher.get("version", ""))
        least = patcher.get(MIN_VERSION)
        if MIN_VERSION in patcher:
            if not release_version(least):
                problems.append("patcher.min_version is not a release version")
                least = None
            elif VERSION.match(newest) and newer_than(least, newest):
                problems.append(f"patcher.min_version {least} is newer than patcher.version {newest}")
        for kind in DOWNLOADS:
            item = patcher.get(kind)
            if item is None:
                continue
            where = f"patcher.{kind}"
            if not isinstance(item, dict):
                problems.append(f"{where} is not an object")
                continue
            if not VERSION.match(str(item.get("version", ""))):
                problems.append(f"{where}.version is not a version")
            if not FILE_NAME.match(str(item.get("file", ""))):
                problems.append(f"{where}.file is not a plain file name")
            if not https(item.get("url")):
                problems.append(f"{where}.url is not an https:// address")
            if not count(item.get("bytes")):
                problems.append(f"{where}.bytes is not a positive whole number")
            if not SHA256.match(str(item.get("sha256", ""))):
                problems.append(f"{where}.sha256 is not 64 lower-case hex digits")
            offered = str(item.get("version", ""))
            if MIN_VERSION in item:
                own = item[MIN_VERSION]
                if not release_version(own):
                    problems.append(f"{where}.min_version is not a release version")
                elif VERSION.match(offered) and newer_than(own, offered):
                    problems.append(f"{where}.min_version {own} is newer than {where}.version {offered}")
            elif isinstance(least, str) and release_version(least) and VERSION.match(offered) \
                    and newer_than(least, offered):
                problems.append(f"patcher.min_version {least} is newer than {where}.version {offered}: give "
                                f"{where}.min_version")
    games = release.get("games")
    if not isinstance(games, dict):
        problems.append("no \"games\" object")
        games = {}
    for game, entry in games.items():
        where = f"games.{game}"
        if not VERSION.match(game):
            problems.append(f"{where}: the game version is not a version")
        if not isinstance(entry, dict):
            problems.append(f"{where} is not an object")
            continue
        if not VERSION.match(str(entry.get("patch", ""))) or "-" in str(entry.get("patch", "")):
            problems.append(f"{where}.patch is not a release version")
        protocol = entry.get("protocol")
        if not isinstance(protocol, int) or isinstance(protocol, bool) or not 0 <= protocol < 100000:
            problems.append(f"{where}.protocol is not a whole number from 0")
        if not VERSION.match(str(entry.get("min_patcher", ""))):
            problems.append(f"{where}.min_patcher is not a version")
        elif isinstance(patcher, dict) and VERSION.match(str(patcher.get("version", ""))) \
                and newer_than(str(entry["min_patcher"]), str(patcher["version"])):
            problems.append(f"{where}.min_patcher {entry['min_patcher']} is newer than patcher.version "
                            f"{patcher['version']}: no released patcher could apply it")
        if "note" in entry and not isinstance(entry["note"], str):
            problems.append(f"{where}.note is not text")
        bundle = entry.get("bundle")
        if not isinstance(bundle, dict):
            problems.append(f"{where}.bundle is not an object")
            continue
        if not https(bundle.get("url")):
            problems.append(f"{where}.bundle.url is not an https:// address")
        if not count(bundle.get("bytes")):
            problems.append(f"{where}.bundle.bytes is not a positive whole number")
        if not SHA256.match(str(bundle.get("sha256", ""))):
            problems.append(f"{where}.bundle.sha256 is not 64 lower-case hex digits")
        # Written by make() every time; a reader that finds no signature fetches <url>.sig.
        if "signature" in bundle and not BASE64.match(str(bundle["signature"])):
            problems.append(f"{where}.bundle.signature is not base64")
        if "key_id" in bundle and not SHA256.match(str(bundle["key_id"])):
            problems.append(f"{where}.bundle.key_id is not 64 lower-case hex digits")
    return problems


def make(out: Path, private_key: Path, base_url: str, patch_version: str | None = None,
         game_versions: list[str] | None = None, min_patcher: str | None = None, protocol: int | None = None,
         notes: str = "", files: dict[str, bytes] | None = None, patcher_version: str | None = None,
         patcher_page: str = "", downloads: dict[str, Path] | None = None, download_url: str = "",
         min_version: str = "", min_versions: dict[str, str] | None = None) -> dict:
    """Write the bundle, its signature and ``release.json`` into ``out``; returns the release file's
    content. ``downloads`` names the patcher files (``android``: the APK, ``pc``: the zip) that
    ``download_url`` serves; their size and SHA-256 go into ``patcher``.

    ``min_patcher`` (the oldest patcher that can apply the patch) goes into the bundle's manifest,
    and ``games.<V>.min_patcher`` is read back from that manifest: one input, the same value in
    both. ``min_version`` and ``min_versions`` are the oldest patcher still allowed to build
    (``patcher.min_version``, ``patcher.<platform>.min_version``); none by default."""
    from . import patcherapp
    from . import version
    patch_version = patch_version or version.PATCH_VERSION
    patcher_version = patcher_version or patcherapp.VERSION_NAME
    if game_versions is None:
        depot = json.loads((patcherapp.DATA_DIR / f"depot-{patcherapp.GAME_MANIFEST}.json").read_text(encoding="utf-8"))
        game_versions = [depot["game_version"]]
    files = files if files is not None else patch_files()
    check_parts(files, patch_version)
    named = build_path_problems(files)
    if named:
        raise PatchError("the bundle's files name this PC's folders (k2c/buildpaths.py): " + "; ".join(named))
    if downloads and not download_url:
        raise PatchError("the patcher files need the address they are served from (--download-url)")
    listed = {kind: download(Path(path), download_url.rstrip("/") + "/" + Path(path).name, patcher_version)
              for kind, path in (downloads or {}).items()}
    min_patcher = min_patcher or patcherapp.VERSION_NAME
    # The patcher's part of the release file, and the patch's least patcher against it, before
    # anything is written.
    release_json({}, patcher_version, patcher_page, listed, min_version, min_versions)
    if VERSION.match(min_patcher) and VERSION.match(patcher_version) and newer_than(min_patcher, patcher_version):
        raise PatchError(f"the patch needs patcher {min_patcher} (--min-patcher), newer than the release's patcher "
                         f"{patcher_version}: no released patcher could apply it")
    data = pack(files, patch_version, game_versions,
                min_patcher, mod_protocol() if protocol is None else protocol, notes)
    signature = sign(data, private_key)
    key = key_id(private_key)
    out.mkdir(parents=True, exist_ok=True)
    games = {}
    for game in game_versions:
        name = bundle_name(game, patch_version)
        (out / name).write_bytes(data)
        (out / (name + ".sig")).write_text(signature + "\n", encoding="ascii", newline="\n")
        games[game] = offer(data, signature, base_url.rstrip("/") + "/" + name, key)
    release = release_json(games, patcher_version, patcher_page, listed, min_version, min_versions)
    (out / "release.json").write_text(json.dumps(release, indent=1) + "\n", encoding="utf-8", newline="\n")
    return release


def build_path_problems(files: dict[str, bytes], folders: list[str] | None = None) -> list[str]:
    """The files (archives among them opened) that name the build machine's home folder or the
    repository's folder (default ``buildpaths.private_roots()``); empty when none does."""
    from . import buildpaths
    wanted = buildpaths.needles(folders)
    scan = buildpaths.Scan([])
    for path, data in sorted(files.items()):
        buildpaths.scan_data(path, data, wanted, scan)
    return buildpaths.problems(scan)


def check_parts(files: dict[str, bytes], patch_version: str) -> None:
    """Refuse parts made for another patch: the shell's record (``parts/shell.json``, the Android
    version name ``GAME-PATCH`` and the version code linked into ``parts/shell.apk``) must name
    this patch version, its version code and this co-op protocol."""
    from . import version
    record = files.get(f"parts/{version.SHELL_RECORD}")
    if record is None:
        if "parts/shell.apk" in files:
            raise PatchError(f"parts/shell.apk has no parts/{version.SHELL_RECORD} beside it: make the parts again "
                             "(python -m k2c.patcherbundle parts)")
        return
    try:
        problems, _ = version.check_shell_record(json.loads(record), None, patch_version, copy=False)
    except ValueError as error:
        raise PatchError(f"parts/{version.SHELL_RECORD} is not JSON: {error}") from error
    if problems:
        raise PatchError("the parts were made for another patch: " + "; ".join(problems))


def mod_protocol() -> int:
    """The co-op protocol version the patch speaks: ``k2c/version.py``'s, which a unit test holds
    equal to ``Session.ModNetVersion`` in the mod."""
    from . import version
    return version.PROTOCOL_VERSION


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="k2c.patchbundle", description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    one = commands.add_parser("keygen", help="make a signing key pair")
    one.add_argument("--out", type=Path, required=True)
    one = commands.add_parser("make", help="make and sign a bundle, and write release.json")
    one.add_argument("--key", type=Path, required=True, help="the private key (PEM)")
    one.add_argument("--out", type=Path, required=True)
    one.add_argument("--base-url", required=True, help="where the bundle will be served from")
    one.add_argument("--patch-version")
    one.add_argument("--min-patcher", help="the oldest patcher that can apply this patch (default: this tree's); "
                                            "written to the bundle's manifest and to games.<V>.min_patcher")
    one.add_argument("--min-version", default="",
                     help="the oldest patcher still allowed to build (patcher.min_version); an older one refuses "
                          "to start a build")
    one.add_argument("--min-version-android", default="",
                     help="the same for the phone patcher alone (patcher.android.min_version; needs --android)")
    one.add_argument("--min-version-pc", default="",
                     help="the same for the PC patcher alone (patcher.pc.min_version; needs --pc)")
    one.add_argument("--notes", default="", help="the note for the player")
    one.add_argument("--patcher-version", help="the newest patcher (default: this tree's)")
    one.add_argument("--patcher-page", default="", help="the patcher's release page (https://)")
    one.add_argument("--android", type=Path, help="the patcher APK, listed with its size and SHA-256")
    one.add_argument("--pc", type=Path, help="the PC patcher's zip, listed with its size and SHA-256")
    one.add_argument("--download-url", default="", help="where the APK and the zip are served from")
    one = commands.add_parser("check", help="check a release file's form")
    one.add_argument("release", type=Path)
    one = commands.add_parser("verify", help="check a bundle against its manifest and its signature")
    one.add_argument("bundle", type=Path)
    one.add_argument("--signature", type=Path, required=True)
    one.add_argument("--key", type=Path, required=True, help="the public key (PEM)")
    args = parser.parse_args(argv)
    try:
        if args.command == "keygen":
            private, public = keygen(args.out)
            print(f"private key: {private}\npublic key:  {public}")
        elif args.command == "make":
            downloads = {kind: path for kind, path in (("android", args.android), ("pc", args.pc)) if path}
            least = {kind: value for kind, value in (("android", args.min_version_android),
                                                     ("pc", args.min_version_pc)) if value}
            release = make(args.out, args.key, args.base_url, patch_version=args.patch_version,
                           min_patcher=args.min_patcher, notes=args.notes, patcher_version=args.patcher_version,
                           patcher_page=args.patcher_page, downloads=downloads, download_url=args.download_url,
                           min_version=args.min_version, min_versions=least)
            print(json.dumps(release, indent=1))
        elif args.command == "check":
            try:
                problems = check_release(json.loads(args.release.read_text(encoding="utf-8")))
            except ValueError as error:
                problems = [f"not JSON: {error}"]
            if problems:
                raise PatchError(f"{args.release}: " + "; ".join(problems))
            print(f"{args.release}: a release file")
        else:
            data = args.bundle.read_bytes()
            listing, files = read(data)
            if not verify(data, args.signature.read_text(encoding="ascii").strip(), args.key):
                raise PatchError("the signature does not verify")
            named = build_path_problems(files)
            if named:
                raise PatchError("the bundle's files name this PC's folders (k2c/buildpaths.py): " + "; ".join(named))
            from . import pcpatches
            lacking = pcpatches.missing_for_pc(files)
            print(f"patch {listing['patch_version']} for {', '.join(listing['game_versions'])}: "
                  f"{len(files)} files, signature good; "
                  + ("the PC patcher's build files are there" if not lacking else
                     "the PC patcher could not build from it, it lacks " + ", ".join(lacking)))
    except (PatchError, OSError) as error:
        print(f"k2c.patchbundle: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
