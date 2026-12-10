# SPDX-License-Identifier: AGPL-3.0-or-later
"""The PC patcher's version check (docs/patchers/patcher-versions.md, "The version check").

The phone patcher's check (``Updates.kt``, ``ReleaseCheck``) with the same rules, for the console
program: one ordinary HTTPS GET of ``release.json``, at most once in 24 hours, with the stored ETag
so an unchanged file costs nothing. It sends nothing about the player or the computer (no version,
no identifier: the User-Agent is the same words for every copy), is silent when it fails, and only
ever tells: it downloads nothing itself (a patch bundle only on the player's request, ``k2c.pcpatches``).

Where it asks, in order (a self-hoster decides which versions their players are offered):

1. the configured release address, when one is set (``updates url``; :data:`RELEASE_URL` is the
   built-in one, none in the project's builds);
2. ``https://<host of the server the patcher builds for>/release.json``: the server of the last
   build (the wizard's or the window's step 4, ``build --server``), ``pcpatcher.DEFAULT_SERVER``
   before the first. A build without a server (``--server none``) leaves only the first.

What it tells: a newer PC patcher (``patcher.pc.version``, else ``patcher.version``, only when the
release has a PC download at all) with its page (``patcher.page``, else ``patcher.pc.url``), and a
newer patch for the game version this patcher builds (``games.<game>.patch``) than the patch it
builds now (its own, or a downloaded one: ``k2c.pcpatches.current``). A newer patch that this
patcher can apply (``games.<game>.min_patcher``) and whose signed bundle it can check (a key built
in) is offered: ``updates patch``, the window's Update and the wizard's question download it, only
then (``k2c.pcpatches``). One that needs a newer patcher says so ("Patch X needs patcher Y or
newer."); without a key the line says to get a newer PC patcher, as before.

What it refuses: a build by a patcher older than the oldest one still allowed to build
(``patcher.pc.min_version``, else ``patcher.min_version``): :func:`too_old`. Only an answer that
came from the release file counts (fresh or kept from the daily check); offline, no answer, an
unreadable one or the check switched off never refuse anything. Versions compare as
in the game and the phone patcher (``VersionRules.cs``, ``Versions``): numeric parts, ``v``
optional, a missing part is 0, a version with a suffix (``0.1.1-dev``) is older than the release of
its number.

State: ``settings.json`` (``update_check``, ``release_url``, ``server``) and ``updates.json`` (the
last good answer, its address and ETag, when it came) in the patcher's own folder
(``pcpatcher.home()``). Off (``updates off``, or ``--no-update-check`` for one run) means no request.

    k2c-patcher updates                    on or off, the addresses asked, what the last answer says
    k2c-patcher updates on | off           the daily check
    k2c-patcher updates check              ask now (when it is on)
    k2c-patcher updates url <address|none> ask this release file first
    k2c-patcher updates patch              download and install the newer patch on offer
"""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import pcpatcher
from . import version as versions
from .androidsdk import ToolError

#: The release address built into this patcher, asked before the server's. None in the project's
#: own builds: they ask the server's host (a self-hoster's patcher asks the self-hoster's server).
RELEASE_URL = ""
#: Seconds between two checks that got an answer.
DAY = 24 * 60 * 60
#: Largest release file read, in bytes (the game's limit); a larger answer is ignored.
MAX_BYTES = 256 * 1024
#: Seconds each address gets to answer.
TIMEOUT = 10.0
#: How long the console waits for the check before the wizard or the build goes on without it.
CONSOLE_WAIT = 8.0
#: The same words for every copy: no version, nothing of the computer.
USER_AGENT = "K2C-Patcher"
SETTINGS_FILE = "settings.json"
STATE_FILE = "updates.json"


# -- versions (VersionRules.cs VersionOrder, the phone's Versions) --------------------------------

def parse_version(text) -> list[int] | None:
    """The numeric parts of ``v0.1.1`` or ``0.1``; None for anything else (``0.1-dev``, ``latest``)."""
    if not isinstance(text, str):
        return None
    s = text.strip()
    if s[:1] in ("v", "V"):
        s = s[1:]
    if not s or len(s) > 64:
        return None
    numbers = []
    for part in s.split("."):
        if not part or len(part) > 9 or any(c < "0" or c > "9" for c in part):
            return None
        numbers.append(int(part))
    return numbers


def parse_own(text) -> tuple[list[int], bool] | None:
    """This program's own version: its numbers, and whether it carries a suffix after ``-`` or ``+``."""
    if not isinstance(text, str):
        return None
    s = text.strip()
    cut = min((s.find(sign) for sign in "-+" if sign in s), default=-1)
    if cut == 0:
        return None
    numbers = parse_version(s[:cut] if cut > 0 else s)
    return (numbers, cut > 0) if numbers is not None else None


def compare(a: list[int], b: list[int]) -> int:
    for index in range(max(len(a), len(b))):
        x = a[index] if index < len(a) else 0
        y = b[index] if index < len(b) else 0
        if x != y:
            return -1 if x < y else 1
    return 0


def is_newer(offered, own) -> bool:
    """Whether the released ``offered`` is later than ``own``; never when either does not parse."""
    released, mine = parse_version(offered), parse_own(own)
    if released is None or mine is None:
        return False
    order = compare(released, mine[0])
    return order > 0 or (order == 0 and mine[1])


def shown(text: str) -> str:
    """``v0.1.1`` as shown: ``0.1.1``."""
    s = str(text).strip()
    return s[1:] if s[:1] in ("v", "V") else s


# -- what the release file says ----------------------------------------------------------------------

def read_release(body) -> dict | None:
    """The release file in ``body`` (bytes or text): a JSON object with a ``games`` object, at most
    :data:`MAX_BYTES`. None for anything else. Never raises: the bytes come from the network."""
    if isinstance(body, str):
        body = body.encode("utf-8")
    if not isinstance(body, (bytes, bytearray)) or not body or len(body) > MAX_BYTES:
        return None
    try:
        release = json.loads(bytes(body).decode("utf-8"))
    except (ValueError, RecursionError):
        return None
    if not isinstance(release, dict) or not isinstance(release.get("games"), dict):
        return None
    return release


def _https(address) -> str:
    """``address`` when it is an https:// link a person may be sent to, else ""."""
    if not isinstance(address, str) or len(address) > 400:
        return ""
    try:
        parts = urllib.parse.urlsplit(address.strip())
    except ValueError:
        return ""
    if parts.scheme != "https" or not parts.hostname or parts.username or any(c.isspace() for c in address.strip()):
        return ""
    return address.strip()


def min_version(release) -> str:
    """The oldest PC patcher still allowed to build, as the release file says it
    (``patcher.pc.min_version``, else ``patcher.min_version``), or "" when it names none or none
    that reads as a version (never a reason to refuse)."""
    if not isinstance(release, dict) or not isinstance(release.get("patcher"), dict):
        return ""
    patcher = release["patcher"]
    pc = patcher.get("pc") if isinstance(patcher.get("pc"), dict) else {}
    least = pc.get("min_version") if "min_version" in pc else patcher.get("min_version")
    return shown(least) if parse_version(least) is not None else ""


def too_old_text(need: str, get: str, own: str) -> str:
    """The refusal: the same words as the phone patcher's (``Compat.tooOldLine``)."""
    wanted = get if get and not is_newer(need, get) else f"{need} or newer"
    return f"This patcher is too old. Get patcher {wanted} to build; you have {own}."


def too_old(release, own_patcher: str = pcpatcher.PATCHER_VERSION) -> dict | None:
    """When this patcher may no longer build: ``{"need", "get", "page", "text"}``, else None."""
    need = min_version(release)
    if not need or not is_newer(need, own_patcher):
        return None
    patcher = release["patcher"]
    pc = patcher.get("pc") if isinstance(patcher.get("pc"), dict) else None
    offered = (pc.get("version") or patcher.get("version") or "") if pc is not None else ""
    get = shown(offered) if parse_version(offered) is not None else ""
    page = _https(patcher.get("page")) or _https(pc.get("url") if pc else None)
    return {"need": need, "get": get, "page": page, "text": too_old_text(need, get, own_patcher)}


#: A bundle larger than this is not offered (a bundle is a few megabytes).
MAX_BUNDLE_BYTES = 64 * 2**20
BASE64_CHARACTERS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/=")


def bundle_offer(entry, game: str, key_id: str | None) -> dict | None:
    """The download a release file's ``games.<game>`` entry offers, when this patcher can take it:
    ``{"game", "patch", "url", "bytes", "sha256", "signature", "min_patcher", "note"}``. None when
    there is no key (``key_id`` None), the entry names no bundle or one that is not an https://
    address with a size and a SHA-256, or the bundle was signed with another key (``key_id``)."""
    if not key_id or not isinstance(entry, dict) or not isinstance(entry.get("bundle"), dict):
        return None
    bundle = entry["bundle"]
    url, size, digest = _https(bundle.get("url")), bundle.get("bytes"), bundle.get("sha256")
    signature = bundle.get("signature") if isinstance(bundle.get("signature"), str) else ""
    signed_by = bundle.get("key_id")
    if not url or not isinstance(size, int) or isinstance(size, bool) or not 0 < size <= MAX_BUNDLE_BYTES:
        return None
    if not isinstance(digest, str) or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        return None
    if signature and (len(signature) > 1024 or any(c not in BASE64_CHARACTERS for c in signature)):
        return None
    if isinstance(signed_by, str) and signed_by and signed_by != key_id:
        return None
    note = entry.get("note") if isinstance(entry.get("note"), str) else ""
    return {"game": game, "patch": shown(entry.get("patch")), "url": url, "bytes": size, "sha256": digest,
            "signature": signature, "min_patcher": shown(entry.get("min_patcher") or ""), "note": note[:300]}


def needs_patcher_text(patch: str, need: str, own: str) -> str:
    """A patch this patcher cannot apply: the phone patcher's words (``Compat.needsPatcherLine``)."""
    return f"Patch {patch} needs patcher {need} or newer. You have {own}."


def notice(release: dict | None, own_patcher: str = pcpatcher.PATCHER_VERSION,
           own_patch: str = versions.PATCH_VERSION, game: str = pcpatcher.GAME_VERSION,
           key_id: str | None = None) -> dict | None:
    """What to tell from a release file, or None when nothing is newer and this patcher may build:
    ``{"patcher", "page", "patch", "game", "have_patcher", "have_patch", "too_old", "needs_patcher",
    "offer", "update", "text"}`` (``patcher`` and ``patch`` are "" when not newer, ``page`` "" without
    an https:// link, ``too_old`` True when this patcher may no longer build, ``needs_patcher`` the
    least patcher a newer patch needs when this one is older, ``offer`` the bundle to download
    (:func:`bundle_offer`) when this patcher can apply the newer patch and check its signature
    (``key_id``: the built-in key's id, None without one), ``update`` whether there is one; ``text``
    says what matters most). Pure: the console, the window and the tests ask the same function."""
    if not isinstance(release, dict):
        return None
    patcher = release.get("patcher") if isinstance(release.get("patcher"), dict) else {}
    pc = patcher.get("pc") if isinstance(patcher.get("pc"), dict) else None
    offered = ""
    if pc is not None:                    # a release without a PC download has nothing for this patcher
        offered = pc.get("version") or patcher.get("version") or ""
    newer_patcher = shown(offered) if is_newer(offered, own_patcher) else ""
    page = _https(patcher.get("page")) or _https(pc.get("url") if pc else None)
    games = release.get("games") if isinstance(release.get("games"), dict) else {}
    entry = games.get(game) if isinstance(games.get(game), dict) else {}
    patch = entry.get("patch")
    newer_patch = shown(patch) if parse_version(patch) is not None and is_newer(patch, own_patch) else ""
    refused = too_old(release, own_patcher)
    if not newer_patcher and not newer_patch and refused is None:
        return None
    least = entry.get("min_patcher")
    needs = shown(least) if newer_patch and parse_version(least) is not None and is_newer(least, own_patcher) else ""
    offer = bundle_offer(entry, game, key_id) if newer_patch and not needs and refused is None else None
    if refused is not None:
        text = refused["text"]
    elif needs:
        text = needs_patcher_text(newer_patch, needs, own_patcher)
    elif offer is not None:
        text = f"Patch {newer_patch} is available. You have {own_patch}." + (
            f" Patcher {newer_patcher} is available too." if newer_patcher else "")
    elif newer_patcher and newer_patch:
        text = (f"Patcher {newer_patcher} is available, with patch {newer_patch}. You have patcher {own_patcher} "
                f"(patch {own_patch}).")
    elif newer_patcher:
        text = f"Patcher {newer_patcher} is available. You have {own_patcher}."
    else:
        # No bundle this patcher can take (no key built in, or none listed): a newer patch comes
        # only with a newer PC patcher, and none is out.
        text = (f"Patch {newer_patch} is available for game {game}. This PC patcher builds patch {own_patch}; "
                f"no newer PC patcher is out yet.")
    return {"patcher": newer_patcher, "page": page, "patch": newer_patch, "game": game,
            "have_patcher": own_patcher, "have_patch": own_patch, "too_old": refused is not None,
            "needs_patcher": needs, "offer": offer, "update": offer is not None, "text": text}


def console_line(told: dict | None, hint: bool = True) -> str:
    """The wizard's and the build's one line at start, or "". ``hint``: with a patch on offer, name
    the command that downloads it."""
    if not told:
        return ""
    line = told["text"]
    if told.get("update") and hint:
        line += f" To download it: {pcpatcher.program_name()} updates patch"
    shows_page = told.get("page") and (not told.get("update") or told.get("patcher"))
    return line + (f" Download: {told['page']}" if shows_page else "")


# -- where it asks ----------------------------------------------------------------------------------

def http_address(text) -> str | None:
    """A configured release address: an http or https address with a host and no user part."""
    if not isinstance(text, str):
        return None
    text = text.strip()
    if not text or len(text) > 400 or any(c.isspace() for c in text):
        return None
    try:
        parts = urllib.parse.urlsplit(text)
        parts.port
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname or "@" in parts.netloc:
        return None
    return text


def server_address(server) -> str | None:
    """``/release.json`` on the host of a server address as step 4 takes it (``ws`` becomes
    ``http``, ``wss`` ``https``; a key in front is left out). None without a server."""
    if server is None or not str(server).strip() or str(server).strip().lower() == "none":
        return None
    try:
        relay, _ = pcpatcher.split_server(str(server))
    except ToolError:
        return None
    if not relay:
        return None
    parts = urllib.parse.urlsplit(relay)
    scheme = {"ws": "http", "wss": "https"}.get(parts.scheme)
    if not scheme or not parts.hostname:
        return None
    return f"{scheme}://{parts.netloc}/release.json"


def addresses(release_url, server) -> list[str]:
    """The addresses asked, in order: the configured one, then the server's. Duplicates dropped."""
    found = []
    for address in (http_address(release_url), server_address(server)):
        if address and address not in found:
            found.append(address)
    return found


# -- the request ---------------------------------------------------------------------------------------

def http_get(address: str, etag: str | None) -> tuple[int, bytes, str | None]:
    """One GET: ``(status, body, ETag)``. The body is read up to one byte past :data:`MAX_BYTES`, so
    an oversized answer is seen as such and never held whole. Raises on no answer."""
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    if etag:
        headers["If-None-Match"] = etag
    request = urllib.request.Request(address, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as answer:      # noqa: S310 - http(s) only
            return answer.status, answer.read(MAX_BYTES + 1), answer.headers.get("ETag")
    except urllib.error.HTTPError as error:
        error.close()
        return error.code, b"", None


# -- settings and the state ------------------------------------------------------------------------------

def _read_object(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _write_object(path: Path, value: dict) -> None:
    """Written whole or not at all (a second program reading it sees the old or the new)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    temporary.write_text(json.dumps(value, indent=1) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def load_settings(home: Path | None = None) -> dict:
    return _read_object(Path(home or pcpatcher.home()) / SETTINGS_FILE)


def save_settings(home: Path | None = None, **changes) -> dict:
    """Change some of the patcher's settings; the others stay. Returns them all."""
    path = Path(home or pcpatcher.home()) / SETTINGS_FILE
    settings = _read_object(path)
    settings.update(changes)
    _write_object(path, settings)
    return settings


def remember_server(server, home: Path | None = None) -> None:
    """The server a build is made for, which the next check asks (``none``: a build without one).
    Never stops a build: a folder that cannot be written only means the default is asked."""
    text = "none" if server is None or not str(server).strip() else str(server).strip()
    try:
        if load_settings(home).get("server") != text:
            save_settings(home, server=text)
    except OSError:
        pass


class Check:
    """The check for one patcher folder. ``fetch(address, etag)`` and ``now()`` are replaced by tests."""

    def __init__(self, home: Path | None = None, fetch=http_get, now=time.time):
        self.home = Path(home or pcpatcher.home())
        self.fetch, self.now = fetch, now

    # -- the settings --
    def settings(self) -> dict:
        return load_settings(self.home)

    def enabled(self) -> bool:
        return self.settings().get("update_check", True) is not False

    def release_url(self) -> str:
        value = self.settings().get("release_url", RELEASE_URL)
        return value if isinstance(value, str) else ""

    def server(self):
        value = self.settings().get("server", pcpatcher.DEFAULT_SERVER)
        return value if isinstance(value, str) else pcpatcher.DEFAULT_SERVER

    def addresses(self, server=...) -> list[str]:
        return addresses(self.release_url(), self.server() if server is ... else server)

    # -- the state --
    def _state(self) -> dict:
        return _read_object(self.home / STATE_FILE)

    def _save(self, state: dict) -> None:
        try:
            _write_object(self.home / STATE_FILE, state)
        except OSError:
            pass

    def cached(self, asked: list[str] | None = None) -> dict | None:
        """The last good answer, without asking anybody; only one from an address still asked (a
        changed server or release address does not show the old one's notice)."""
        state = self._state()
        if asked is not None and state.get("url") not in asked:
            return None
        body = state.get("body")
        return read_release(body) if isinstance(body, str) else None

    def due(self, asked: list[str]) -> bool:
        """Never answered, the last answer 24 hours old or more, a stored time after now (the clock
        was set back), or the last answer came from an address no longer asked."""
        state = self._state()
        at = state.get("at")
        if not isinstance(at, (int, float)) or isinstance(at, bool) or state.get("url") not in asked:
            return True
        now = self.now()
        return at > now or now - at >= DAY

    def run(self, server=..., force: bool = False) -> dict | None:
        """Ask if it is time (or ``force``); the release file known afterwards, or None. Off: no
        request, None. Blocks up to :data:`TIMEOUT` per address."""
        if not self.enabled():
            return None
        asked = self.addresses(server)
        if not asked:
            return None
        if not force and not self.due(asked):
            return self.cached(asked)
        state = self._state()
        for address in asked:
            etag = state.get("etag") if state.get("url") == address and isinstance(state.get("body"), str) else None
            etag = etag if isinstance(etag, str) and etag else None
            try:
                status, body, tag = self.fetch(address, etag)
            except Exception:                              # offline, refused, a timeout: the next address
                continue
            if status == 304 and etag:
                known = self.cached([address])
                if known is not None:
                    self._save(dict(state, at=self.now()))
                    return known
                continue
            if status == 200:
                release = read_release(body)
                if release is None:
                    continue
                text = bytes(body).decode("utf-8") if not isinstance(body, str) else body
                tag = tag if isinstance(tag, str) and 0 < len(tag) <= 200 else ""
                self._save({"at": self.now(), "url": address, "etag": tag, "body": text})
                return release
        return self.cached(asked)

    def notice(self, server=..., force: bool = False) -> dict | None:
        return self.notice_of(self.run(server, force))

    def notice_of(self, release) -> dict | None:
        """:func:`notice` for this patcher as it is now: the patch it builds (a downloaded one counts)
        and whether it can take a bundle (its built-in key)."""
        from . import pcpatches
        if release is None:
            return None
        return notice(release, own_patch=pcpatches.current_version(self.home), key_id=pcpatches.key_id())


def at_start(server=..., home: Path | None = None, say=print, wait: float = CONSOLE_WAIT,
             check: Check | None = None, hint: bool = True) -> dict | None:
    """The console's check at the start of the wizard or a build: one line when something is newer,
    nothing otherwise; returns the notice (None: nothing to tell, no answer in time, or off). Waits
    at most ``wait`` seconds; a slower answer is kept for the next start."""
    check = check or Check(home)
    if not check.enabled():
        return None
    told: dict = {}

    def ask() -> None:
        try:
            told["notice"] = check.notice(server)
        except Exception:                                  # never stops the wizard or the build
            pass
    worker = threading.Thread(target=ask, daemon=True, name="k2c-update-check")
    worker.start()
    worker.join(wait)
    line = console_line(told.get("notice"), hint)
    if line and not told["notice"].get("too_old"):
        say(line)
    return told.get("notice")


def refuse_if_too_old(told: dict | None) -> None:
    """Stop the wizard or a build before it starts when the notice says this patcher may no longer
    build (:func:`too_old`); a ToolError with the line and the link."""
    if told and told.get("too_old"):
        raise ToolError(console_line(told))


def kept_refusal(server=..., home: Path | None = None) -> dict | None:
    """The refusal the last kept answer gives, without asking anybody: for the window's build job
    (the window's start screen asked already). None when the check is off or nothing is kept from
    an address it asks now."""
    check = Check(home)
    if not check.enabled():
        return None
    return too_old(check.cached(check.addresses(server)))


def command(what: str | None, value: str | None = None, home: Path | None = None, say=print,
            check: Check | None = None) -> int:
    """``k2c-patcher updates [on | off | check | url <address|none>]``."""
    check = check or Check(home)
    if what == "on" or what == "off":
        save_settings(check.home, update_check=what == "on")
        say("The daily check for a new patcher is " + ("on." if what == "on" else "off: it asks nobody."))
        return 0
    if what == "url":
        if not value:
            raise ToolError("give the address of release.json (https://...), or none")
        if value.strip().lower() == "none":
            save_settings(check.home, release_url="")
            say("No release address of its own: the check asks the server's /release.json.")
            return 0
        if not http_address(value):
            raise ToolError(f"'{value}' is not an http:// or https:// address")
        save_settings(check.home, release_url=value.strip())
        say(f"The check asks {value.strip()} first.")
        return 0
    if what == "patch":
        return patch_command(check, say)
    if what not in (None, "check"):
        raise ToolError(f"unknown: updates {what} (on, off, check, url, patch)")
    on = check.enabled()
    asked = check.addresses()
    say(f"The daily check for a new patcher is {'on' if on else 'off'}."
        + (f" It asks: {', then '.join(asked)}." if on and asked else " It asks nobody." if on else ""))
    if what == "check":
        if not on:
            say("Nothing was asked. Turn it on with: updates on")
            return 1
        release = check.run(force=True)
        if release is None:
            say("No answer: the check is silent and tries again at the next start.")
            return 1
    else:
        release = check.cached(asked)
    at = check._state().get("at")
    if what is None and isinstance(at, (int, float)) and release is not None:
        say("Last answer: " + time.strftime("%Y-%m-%d %H:%M", time.localtime(at)) + ".")
    from . import pcpatches
    say(patch_state_line(check.home))
    told = check.notice_of(release)
    if told:
        say(console_line(told))
        if told.get("too_old"):
            say("Settings, this check and what was built before still work; a new build is refused.")
    elif release is not None:
        say(f"This patcher ({pcpatcher.PATCHER_VERSION}, patch {pcpatches.current_version(check.home)}) is the "
            "newest.")
    return 0


def patch_state_line(home: Path) -> str:
    """Which patch builds use, and whether this patcher can take patch downloads."""
    from . import pcpatches
    now = pcpatches.current(home)
    used = (f"Builds use the downloaded patch {now['version']}." if now["source"] == "downloaded"
            else f"Builds use this patcher's own patch {now['version']}.")
    if now.get("unused"):
        used += f" ({now['unused']})"
    return used + (" Patch downloads: on, only when you ask." if pcpatches.key_id() else
                   " Patch downloads: off (this patcher has no key to check patches with).")


def install_offer(told: dict, home: Path, say=print, progress=None, fetch=None) -> dict:
    """Download and install the patch ``told`` offers (the player asked); returns the manifest.
    A ToolError with the reason and the patch that stays in use otherwise."""
    from . import pcpatches
    offer = told["offer"]
    say(f"Downloading patch {offer['patch']} ({pcpatches.size_text(offer['bytes'])}) from {offer['url']}")
    extra = {"fetch": fetch} if fetch is not None else {}
    try:
        manifest = pcpatches.fetch_and_install(offer, home, progress=progress, **extra)
    except pcpatches.PatchRefused as refused:
        raise ToolError(f"{refused} The patcher keeps building patch {pcpatches.current_version(home)}.") from refused
    say(pcpatches.installed_text(manifest))
    return manifest


def patch_command(check: Check, say=print, fetch=None) -> int:
    """``updates patch``: the newer patch on offer, downloaded and installed now. The release file is
    the daily check's (asked now only when the kept answer is a day old); off asks nobody."""
    from . import pcpatches
    if not check.enabled():
        say("The daily check is off, so nothing is asked and no patch is offered. Turn it on with: updates on")
        return 1
    told = check.notice_of(check.run())
    if told is None or not told.get("patch"):
        if check.cached(check.addresses()) is None:
            say("No answer from the release file: nothing to download. Try again later.")
            return 1
        say(f"No newer patch: builds use patch {pcpatches.current_version(check.home)}.")
        return 0
    if not told.get("update"):
        say(console_line(told, hint=False))
        return 1
    if told["offer"].get("note"):
        say(told["offer"]["note"])
    install_offer(told, check.home, say, fetch=fetch)
    return 0


def offer_in_wizard(told: dict | None, ask=input, say=print, home: Path | None = None) -> None:
    """The wizard's question when a patch is on offer: download it now and build with it? A refusal
    is said and the wizard goes on with the patch it has."""
    if not told or not told.get("update"):
        return
    from . import pcpatches
    offer = told["offer"]
    answer = ask(f"Download patch {offer['patch']} ({pcpatches.size_text(offer['bytes'])}) now and build with it? "
                 "[Y/n] ").strip().lower()
    if answer not in ("", "y", "yes"):
        say(f"Building with patch {pcpatches.current_version(home)}.")
        return
    try:
        install_offer(told, Path(home or pcpatcher.home()), say)
    except ToolError as error:
        say(f"error: {error}")
