# SPDX-License-Identifier: AGPL-3.0-or-later
"""Optional accounts and cloud saves in headless Chrome, against the relay built from the tree
(docs/services/accounts.md).

The relay runs on loopback with a data folder of its own (a fresh SQLite file, deleted afterwards),
the web root ``python -m k2c sitebuild`` writes, the origin ``http://localhost:<port>``
(``K2C_RELAY_DEV=1`` allows http there) and the Play page at ``/play/`` on the same host. Every
account is made up and lives only in that file. The pages are driven as a person would: fields
filled, buttons pressed.

* FirstVisit: the home page makes no account request; the Play page offers one Sign in link
  before the file; the account page signed out is one panel (Sign in, Create an account in the
  same panel), and its "Play without an account" link, like connect.html's, keeps the choice and
  opens the Play page, which then makes no account request.
* Accounts: registering, a wrong password, signing out and in again; the bootstrap command's link
  sets the first admin's password; the admin creates an account (role External user by default),
  its owner sets the password with the one-time link, the admin disables it (its session ends),
  enables it, and deletes it with the exact name typed; the admin's own account cannot be
  disabled or deleted from the Users page.
* PlayCloud: a player signed in on the site stays signed in (a new tab, Chrome closed and started
  again with the same profile) and the Play page syncs with that session. A save set kept in this
  browser's game storage the way the game kept it before it moved into the sandboxed frame is
  found by the game frame and uploaded when Play is pressed (a made-up build, whose code does not
  run: the Play page syncs before it answers the frame's first request for its storage); a save
  the frame then writes reaches the Play page's IndexedDB, is uploaded and is there again after
  the frame reloads; read back on the site and through the API; a second browser of the same
  account gets it installed. A Play page with a linked token (a Play host's way) still works.
* GameFrame: the session cookie's attributes as Chrome keeps them; the game frame's origin is
  opaque; its script cannot read the cookie, the Play page's storage or document, gets no answer
  from any account endpoint and changes nothing there, cannot open windows or navigate the Play
  page; it reaches the relay's WebSocket, gamepads, full screen and the keyboard.

Screenshots of the pages go to ``K2C_ACCOUNTS_SHOTS`` (default work/public/site-accounts/shots).
Needs Chrome and Go; runs with K2C_RUN_WEB=1.
"""
from __future__ import annotations

import base64
import gzip
import hashlib
import io
import json
import os
import random
import re
import subprocess
import tempfile
import time
import unittest
import zipfile
from pathlib import Path

from k2c import layout, sitebuild, webbundle
from tests.integration.test_site_relay import Relay, free_port, get
from tests.integration.test_web_bundle import Chrome, chrome_problem

ROOT = layout.ROOT
WORK = ROOT / "work" / "public" / "site-accounts"
SHOTS = Path(os.environ.get("K2C_ACCOUNTS_SHOTS") or WORK / "shots")
RUN = os.environ.get("K2C_RUN_WEB") == "1"
PASSWORD = "made up for this test only"         # 26 characters, never a real one


def save_files(day: int) -> dict[str, bytes]:
    """A save set the game and the server accept: the global save with one played campaign."""
    global_save = {"serializedSaveDataVersion": 16, "campaigns": [
        {"_islands": [{}], "totalGameDays": day + 5, "currentReign": {"daysSurvived": day - 1}, "currentLand": 2,
         "shownOracleHints": []}]}
    return {"global-v35": gzip.compress(json.dumps(global_save).encode(), mtime=0),
            "island-v35-c0-l2": gzip.compress(json.dumps({"day": day}).encode(), mtime=0)}


@unittest.skipUnless(RUN, "runs the relay with accounts in Chrome; set K2C_RUN_WEB=1")
class AccountsBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        problem = chrome_problem()
        if problem:
            raise unittest.SkipTest(problem)
        WORK.mkdir(parents=True, exist_ok=True)
        cls.temp = tempfile.TemporaryDirectory(dir=WORK)
        base = Path(cls.temp.name)
        cls.web = base / "web"
        sitebuild.assemble(cls.web)
        cls.data = base / "data"
        cls.data.mkdir()
        port = free_port()
        cls.port = port
        cls.site = f"http://localhost:{port}/"
        cls.relay = Relay(Relay.build(WORK), cls.web, "", port,
                          extra={"K2C_RELAY_DATA": str(cls.data), "K2C_RELAY_ORIGIN": f"http://localhost:{port}",
                                 "K2C_RELAY_DEV": "1", "K2C_RELAY_HASH_CONCURRENCY": "4"},
                          log=base / "relay.log")
        cls.chromes: list[Chrome] = []

    @classmethod
    def tearDownClass(cls):
        for chrome in cls.chromes:
            chrome.close()
        cls.relay.close()
        cls.temp.cleanup()

    def chrome(self, name: str) -> Chrome:
        chrome = Chrome(f"accounts-{name}")
        type(self).chromes.append(chrome)
        return chrome

    def command(self, *args: str) -> str:
        done = subprocess.run([str(Relay.binary), *args], env=self.relay.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return done.stdout

    def open(self, chrome: Chrome, url: str, ready: str = "document.readyState === 'complete'"):
        chrome.page.navigate(url)
        chrome.wait(ready, 30, f"{url} ready")

    def shot(self, chrome: Chrome, name: str):
        """The whole page, not only the window."""
        SHOTS.mkdir(parents=True, exist_ok=True)
        data = chrome.page.call("Page.captureScreenshot", {"format": "png", "captureBeyondViewport": True})["data"]
        (SHOTS / f"{name}.png").write_bytes(base64.b64decode(data))

    def fill(self, chrome: Chrome, values: dict[str, str]):
        for field, value in values.items():
            chrome.run(f"(() => {{ const f = document.getElementById({json.dumps(field)}); f.value = {json.dumps(value)}; "
                       "f.dispatchEvent(new Event('input', {bubbles: true})); })()")

    def press(self, chrome: Chrome, selector: str):
        chrome.run(f"document.querySelector({json.dumps(selector)}).click()")

    def text(self, chrome: Chrome, selector: str) -> str:
        return chrome.run(f"(document.querySelector({json.dumps(selector)}) || {{}}).textContent || ''")

    def visible(self, chrome: Chrome, element_id: str) -> str:
        return f"(() => {{ const e = document.getElementById({json.dumps(element_id)}); return !!e && !e.hidden; }})()"

    def assert_clean(self, chrome: Chrome, allowed: tuple[str, ...] = ()):
        self.assertEqual(chrome.violations(), [])
        # The fonts are fetched by k2c/sitefonts.py and ignored by git: a fresh clone has none.
        fonts = () if any((layout.SITE / "fonts").glob("*.ttf")) else ("/fonts/",)
        errors = [line for line in chrome.errors()
                  if "favicon" not in line and not any(a in line for a in (*allowed, *fonts))]
        self.assertEqual(errors, [])

    def api_requests(self, chrome: Chrome) -> list[str]:
        return chrome.run("performance.getEntriesByType('resource').map(e => e.name).filter(n => n.includes('/api/'))")

    def register(self, chrome: Chrome, name: str):
        self.open(chrome, self.site + "account.html#register", self.visible(chrome, "register"))
        self.fill(chrome, {"register-name": name, "register-password": PASSWORD, "register-again": PASSWORD})
        self.press(chrome, "#register button[type=submit]")
        chrome.wait(self.visible(chrome, "signed-in"), 30, "signed in after registering")

    def sign_in(self, chrome: Chrome, name: str, password: str = PASSWORD):
        self.open(chrome, self.site + "account.html#sign-in", self.visible(chrome, "sign-in"))
        self.fill(chrome, {"sign-in-name": name, "sign-in-password": password})
        self.press(chrome, "#sign-in button[type=submit]")


class FirstVisit(AccountsBase):
    def test_the_home_page_asks_nothing(self):
        chrome = self.chrome("first")
        self.open(chrome, self.site)
        self.assertIsNone(chrome.run("document.getElementById('cloud')"), "no account part on the home page")
        self.assertEqual(self.api_requests(chrome), [])
        self.assert_clean(chrome)
        self.shot(chrome, "home-first-visit")

    def test_the_play_page_offers_sign_in_before_the_file(self):
        chrome = self.chrome("play-first")
        self.open(chrome, self.site + "play/", "!!window.k2cPlay && k2cPlay.cloud.status().mode === 'choose'")
        shown = chrome.run("Array.from(document.querySelectorAll('#play-cloud a, #play-cloud button'))"
                           ".filter(p => !p.hidden).map(p => p.textContent.trim())")
        self.assertEqual(shown, ["Sign in for cloud saves"], "one link, no row of choices")
        # Signing in comes before the file is picked.
        self.assertTrue(chrome.run("!!(document.getElementById('play-cloud').compareDocumentPosition("
                                   "document.getElementById('play-pick')) & Node.DOCUMENT_POSITION_FOLLOWING)"))
        # Only the configuration was asked, without a cookie.
        self.assertEqual(self.api_requests(chrome), [self.site + "api/v1/config"])
        self.assert_clean(chrome)
        self.shot(chrome, "play-first-visit")
        # Sign in leads to the account page's panel; Create an account turns it into the register
        # form, and registering sends the player back to the Play page, signed in.
        self.press(chrome, "#play-cloud-sign-in")
        chrome.wait("location.pathname === '/account.html' && " + self.visible(chrome, "sign-in"), 30, "the sign-in panel")
        self.press(chrome, "#show-register")
        chrome.wait(self.visible(chrome, "register"), 10, "the register form in the same panel")
        self.fill(chrome, {"register-name": "fern", "register-password": PASSWORD, "register-again": PASSWORD})
        self.press(chrome, "#register button[type=submit]")
        chrome.wait("location.pathname === '/play/' && !!window.k2cPlay && k2cPlay.cloud.status().mode === 'session'",
                    30, "back on the Play page, signed in")
        self.assertIn("signed in as fern", self.text(chrome, "#play-cloud-line"))
        self.assertEqual(chrome.run("localStorage.getItem('k2c.accounts')"), "account")
        self.shot(chrome, "play-signed-in")

    def test_the_account_page_is_one_panel(self):
        chrome = self.chrome("account-panel")
        self.open(chrome, self.site + "account.html", self.visible(chrome, "signed-out"))
        self.assertTrue(chrome.run(self.visible(chrome, "sign-in")))
        self.assertFalse(chrome.run(self.visible(chrome, "register")))
        self.assertEqual(self.text(chrome, "#auth-title"), "Sign in")
        self.assertEqual(chrome.run("document.querySelectorAll('#signed-out form:not([hidden])').length"), 1)
        self.assertFalse(chrome.run(self.visible(chrome, "local-chosen")))
        self.shot(chrome, "account-sign-in-panel")
        self.press(chrome, "#show-register")
        chrome.wait(self.visible(chrome, "register") + " && " + "document.getElementById('sign-in').hidden", 10,
                    "the same panel as the register form")
        self.assertEqual(self.text(chrome, "#auth-title"), "Create an account")
        self.assertEqual(chrome.run("document.querySelectorAll('#signed-out form:not([hidden])').length"), 1)
        self.shot(chrome, "account-register")
        self.press(chrome, "#show-sign-in")
        chrome.wait(self.visible(chrome, "sign-in"), 10, "back to Sign in")

    def test_play_without_an_account_from_the_account_page(self):
        # The link keeps the choice and opens the Play page, which then asks nothing.
        chrome = self.chrome("account-local")
        self.open(chrome, self.site + "account.html", self.visible(chrome, "signed-out"))
        self.press(chrome, "#local")
        chrome.wait("location.pathname === '/play/' && !!window.k2cPlay && document.readyState === 'complete'",
                    30, "the Play page after Play without an account")
        self.assertEqual(chrome.run("localStorage.getItem('k2c.accounts')"), "local")
        self.assertEqual(self.api_requests(chrome), [])
        self.assertEqual(chrome.run("k2cPlay.cloud.status().mode"), "off")
        self.assertEqual(chrome.run("k2cPlay.cloud.status().asked"), 0)
        self.assertIn("without an account", self.text(chrome, "#play-cloud-line"))
        self.assert_clean(chrome, allowed=("401",))
        self.shot(chrome, "play-without-account")
        # Opened again, the Play page asks nothing either.
        self.open(chrome, self.site + "play/", "!!window.k2cPlay && document.readyState === 'complete'")
        self.assertEqual(self.api_requests(chrome), [])
        self.assertEqual(chrome.run("k2cPlay.cloud.status().asked"), 0)
        # Back on the account page, the choice is said and signing in is still offered.
        self.open(chrome, self.site + "account.html", self.visible(chrome, "signed-out"))
        self.assertTrue(chrome.run(self.visible(chrome, "local-chosen")))
        self.assertTrue(chrome.run(self.visible(chrome, "sign-in")))
        self.shot(chrome, "account-local-chosen")

    def test_play_without_an_account_from_the_connect_page(self):
        chrome = self.chrome("connect-local")
        self.open(chrome, self.site + "connect.html", self.visible(chrome, "sign-in-first"))
        self.press(chrome, "#go-local")
        chrome.wait("location.pathname === '/play/' && !!window.k2cPlay && document.readyState === 'complete'",
                    30, "the Play page after Play without an account")
        self.assertEqual(chrome.run("localStorage.getItem('k2c.accounts')"), "local")
        self.assertEqual(self.api_requests(chrome), [])
        self.assertEqual(chrome.run("k2cPlay.cloud.status().asked"), 0)


class Accounts(AccountsBase):
    def test_register_sign_out_and_in(self):
        chrome = self.chrome("register")
        self.open(chrome, self.site + "account.html", self.visible(chrome, "signed-out"))
        self.assert_clean(chrome, allowed=("401",))
        self.shot(chrome, "account-signed-out")
        # A password the rules refuse is said under its field, before anything is sent.
        self.open(chrome, self.site + "account.html#register", self.visible(chrome, "register"))
        self.fill(chrome, {"register-name": "erin", "register-password": "too short", "register-again": "too short"})
        self.press(chrome, "#register button[type=submit]")
        self.assertIn("At least 15 characters", self.text(chrome, "#register-password-wrong"))
        self.register(chrome, "erin")
        self.assertEqual(self.text(chrome, "#account-name"), "erin")
        self.assertEqual(self.text(chrome, "#account-role"), "External user")
        self.assertFalse(chrome.run("!document.getElementById('users').hidden"), "no Users page for an external user")
        self.assertTrue(chrome.run("document.cookie === ''"), "the session cookie is HttpOnly")
        self.assert_clean(chrome, allowed=("401",))
        self.shot(chrome, "account-signed-in")
        # The Users page refuses an external user.
        self.open(chrome, self.site + "admin.html", self.visible(chrome, "not-admin"))
        # Sign out, a wrong password, then the right one.
        self.open(chrome, self.site + "account.html", self.visible(chrome, "signed-in"))
        self.press(chrome, "#sign-out")
        chrome.wait(self.visible(chrome, "signed-out"), 15, "signed out")
        self.sign_in(chrome, "erin", "not the password of erin")
        chrome.wait("document.querySelector('#sign-in-notices .notice--failed') !== null", 30, "the refusal")
        self.assertIn("The name or the password is not right", self.text(chrome, "#sign-in-notices"))
        self.sign_in(chrome, "erin")
        chrome.wait(self.visible(chrome, "signed-in"), 30, "signed in")
        self.assertEqual(self.text(chrome, "#account-name"), "erin")

    def test_admin_creates_disables_and_deletes_a_user(self):
        out = self.command("account", "bootstrap", "boss")
        link = re.search(r"http://localhost:\d+/set-password\.html#[A-Za-z0-9_-]{43}", out).group(0)
        # A second bootstrap is refused: there is an admin now.
        refused = subprocess.run([str(Relay.binary), "account", "bootstrap", "boss2"], env=self.relay.env,
                                 capture_output=True, text=True, timeout=60)
        self.assertNotEqual(refused.returncode, 0)

        admin = self.chrome("admin")
        self.open(admin, link, self.visible(admin, "set"))
        self.assertEqual(admin.run("location.hash"), "", "the token left the address at once")
        self.assertIn("boss", self.text(admin, "#set-for"))
        self.fill(admin, {"set-password": PASSWORD, "set-again": PASSWORD})
        self.shot(admin, "set-password")
        self.press(admin, "#set button[type=submit]")
        admin.wait(self.visible(admin, "done"), 30, "the password set")

        self.open(admin, self.site + "account.html", self.visible(admin, "signed-in"))
        self.assertEqual(self.text(admin, "#account-role"), "Admin")
        self.assertTrue(admin.run("!document.getElementById('users').hidden"))
        self.open(admin, self.site + "admin.html", self.visible(admin, "admin"))
        self.assertIn("Registration is open", self.text(admin, "#registration-state"))

        # Create: the role is External user unless chosen otherwise.
        self.press(admin, "#create")
        admin.wait("document.getElementById('create-dialog').open", 10)
        self.assertEqual(admin.run("document.getElementById('create-role').value"), "external-user")
        self.fill(admin, {"create-name": "carol"})
        self.press(admin, "#create-form button[type=submit]")
        admin.wait("document.getElementById('link-dialog').open", 30, "the one-time link")
        carol_link = admin.run("document.getElementById('link-value').value")
        self.assertRegex(carol_link, rf"^http://localhost:{self.port}/set-password\.html#[A-Za-z0-9_-]{{43}}$")
        self.shot(admin, "admin-created-link")
        admin.run("document.getElementById('link-dialog').close('done')")
        self.assertEqual(self.text(admin, "#details-title"), "carol")
        self.assertEqual(self.text(admin, "#details-state"), "Waiting for a password")

        carol = self.chrome("carol")
        self.open(carol, carol_link, self.visible(carol, "set"))
        self.fill(carol, {"set-password": PASSWORD, "set-again": PASSWORD})
        self.press(carol, "#set button[type=submit]")
        carol.wait(self.visible(carol, "done"), 30)
        self.open(carol, self.site + "account.html", self.visible(carol, "signed-in"))
        self.assertEqual(self.text(carol, "#account-role"), "External user")
        # The link worked once.
        self.open(carol, carol_link, "document.querySelector('#notices .notice--failed') !== null")

        # The list: search and filter happen in the page.
        self.open(admin, self.site + "admin.html", self.visible(admin, "admin"))
        self.fill(admin, {"search": "car"})
        names = admin.run("Array.from(document.querySelectorAll('#users tr td:first-child')).map(td => td.firstChild.textContent)")
        self.assertEqual(names, ["carol"])
        self.fill(admin, {"search": ""})
        admin.run("document.getElementById('filter-role').value = 'admin'; "
                  "document.getElementById('filter-role').dispatchEvent(new Event('input'))")
        names = admin.run("Array.from(document.querySelectorAll('#users tr td:first-child')).map(td => td.firstChild.textContent)")
        self.assertEqual(names, ["boss"])
        self.shot(admin, "admin-users-filtered")
        admin.run("document.getElementById('filter-role').value = ''; "
                  "document.getElementById('filter-role').dispatchEvent(new Event('input'))")

        # The admin's own account: no disabling, demoting or deleting it here.
        self.open_details(admin, "boss")
        self.assertTrue(admin.run("document.getElementById('do-disable').disabled && "
                                  "document.getElementById('do-delete').disabled && document.getElementById('do-role').disabled"))
        self.assertTrue(admin.run("!document.getElementById('details-self').hidden"))

        # Disable carol: her browser is signed out.
        self.open_details(admin, "carol")
        self.press(admin, "#do-disable")
        admin.wait("document.getElementById('question').open", 10)
        admin.run("document.getElementById('question').close('yes')")
        admin.wait("document.getElementById('details-state').textContent === 'Disabled'", 30, "carol disabled")
        self.shot(admin, "admin-user-details")
        self.open(carol, self.site + "account.html", self.visible(carol, "signed-out"))
        self.sign_in(carol, "carol")
        carol.wait("document.querySelector('#sign-in-notices .notice--failed') !== null", 30, "a disabled account cannot sign in")

        # Enable, then delete with the exact name typed.
        self.press(admin, "#do-disable")
        admin.wait("document.getElementById('details-state').textContent === 'Active'", 30, "carol enabled")
        self.press(admin, "#do-delete")
        admin.wait("document.getElementById('delete-dialog').open", 10)
        self.fill(admin, {"delete-name": "Carol"})
        self.press(admin, "#delete-form button[type=submit]")
        self.assertIn("exactly", self.text(admin, "#delete-name-wrong"))
        self.fill(admin, {"delete-name": "carol"})
        self.press(admin, "#delete-form button[type=submit]")
        admin.wait("!document.getElementById('delete-dialog').open", 30, "deleted")
        names = admin.run("Array.from(document.querySelectorAll('#users tr td:first-child')).map(td => td.firstChild.textContent)")
        self.assertNotIn("carol", names)
        self.assert_clean(admin)
        self.shot(admin, "admin-users")
        self.sign_in(carol, "carol")
        carol.wait("document.querySelector('#sign-in-notices .notice--failed') !== null", 30, "carol is gone")

    def open_details(self, admin: Chrome, name: str):
        admin.run(f"Array.from(document.querySelectorAll('#users tr')).find(tr => tr.firstChild.firstChild.textContent === "
                  f"{json.dumps(name)}).querySelector('button').click()")
        admin.wait(f"document.getElementById('details-title').textContent === {json.dumps(name)} && "
                   "!document.getElementById('details').hidden", 30, f"details of {name}")


class PlayCloud(AccountsBase):
    def made_up_bundle(self, seed: int = 7) -> Path:
        from tests.unit.test_webbundle import make_build
        build, bundle = Path(self.temp.name) / f"made-up-{seed}", Path(self.temp.name) / f"made-up-{seed}.k2cweb"
        if not bundle.exists():
            make_build(build, random.Random(seed))
            webbundle.make(build, bundle, progress=None)
        return bundle

    def open_play(self, chrome: Chrome, mode: str):
        # K2C_CLOUD_PACE=0: on this machine the Play page uploads at once instead of every five minutes.
        self.open(chrome, self.site + "play/?K2C_CLOUD_PACE=0",
                  f"!!window.k2cPlay && k2cPlay.cloud.status().mode === {json.dumps(mode)}")

    def start_game(self, chrome: Chrome, bundle: Path) -> dict:
        chrome.pick(bundle)
        self.assertEqual(chrome.picked()["phase"], "chosen")
        self.press(chrome, "#play-start")
        chrome.wait("(() => { const s = k2cPlay.cloud.status().sync; return !!s && s.state !== 'starting'; })()", 60,
                    "the start sync done")
        chrome.frame_wait("!!(window.k2cHost && k2cHost.databases)", 30, "the game page in its frame")
        return chrome.run("k2cPlay.cloud.status().sync")

    def folder(self) -> str:
        return "/idbfs/" + hashlib.md5(f"http://localhost:{self.port}/play/game".encode()).hexdigest() + "/Release"

    def put_saves(self, chrome: Chrome, files: dict[str, bytes]):
        """Puts a save set where the engine kept it in this browser before the game moved into the
        sandboxed frame (this origin's IndexedDB "/idbfs", as Emscripten's IDBFS writes it)."""
        entries = {name: base64.b64encode(data).decode() for name, data in files.items()}
        chrome.run("""(async (folder, entries) => {
          const db = await new Promise((resolve, reject) => {
            const r = indexedDB.open('/idbfs', 21);
            r.onupgradeneeded = () => { const s = r.result.createObjectStore('FILE_DATA'); s.createIndex('timestamp', 'timestamp'); };
            r.onsuccess = () => resolve(r.result); r.onerror = () => reject(r.error);
          });
          const tx = db.transaction(['FILE_DATA'], 'readwrite'), store = tx.objectStore('FILE_DATA'), now = new Date();
          const parent = folder.slice(0, folder.lastIndexOf('/'));
          store.put({timestamp: now, mode: 16895}, parent);
          store.put({timestamp: now, mode: 16895}, folder);
          for (const [name, b64] of Object.entries(entries)) {
            store.put({timestamp: now, mode: 33206, contents: Uint8Array.from(atob(b64), c => c.charCodeAt(0))}, folder + '/' + name);
          }
          await new Promise((resolve, reject) => { tx.oncomplete = resolve; tx.onerror = () => reject(tx.error); });
          db.close();
          return true;
        })(%s, %s)""" % (json.dumps(self.folder()), json.dumps(entries)))

    def read_saves(self, chrome: Chrome) -> dict[str, bytes]:
        """The save set in the Play page's IndexedDB."""
        found = chrome.run("""(async (folder) => {
          if (!(await indexedDB.databases()).some(d => d.name === '/idbfs')) return {};   // opening would make it
          const db = await new Promise((resolve, reject) => { const r = indexedDB.open('/idbfs'); r.onsuccess = () => resolve(r.result); r.onerror = () => reject(r.error); });
          const out = {};
          await new Promise((resolve) => {
            const c = db.transaction(['FILE_DATA']).objectStore('FILE_DATA').openCursor(IDBKeyRange.bound(folder + '/', folder + '/￿'));
            c.onsuccess = () => { const at = c.result; if (!at) return resolve();
              const name = at.key.slice(folder.length + 1);
              if (!name.includes('/') && at.value.contents) out[name] = btoa(String.fromCharCode(...at.value.contents));
              at.continue(); };
          });
          db.close();
          return out;
        })(%s)""" % json.dumps(self.folder()))
        return {name: base64.b64decode(data) for name, data in found.items()}

    def frame_saves(self, chrome: Chrome) -> dict[str, bytes]:
        """The save set as the game frame's storage holds it (what the engine mounts)."""
        found = chrome.frame("""((folder) => {
          const store = k2cHost.databases['/idbfs'] && k2cHost.databases['/idbfs'].stores.FILE_DATA;
          const out = {};
          if (!store) return out;
          store.data.forEach((value, key) => {
            if (key.startsWith(folder + '/') && !key.slice(folder.length + 1).includes('/') && value.contents) {
              out[key.slice(folder.length + 1)] = btoa(String.fromCharCode(...value.contents));
            }
          });
          return out;
        })(%s)""" % json.dumps(self.folder()))
        return {name: base64.b64decode(data) for name, data in found.items()}

    def game_writes(self, chrome: Chrome, files: dict[str, bytes]):
        """What Emscripten's IDBFS does when the engine stores its files: one readwrite transaction
        on the frame's IndexedDB, which completes once the Play page stored it."""
        entries = {name: base64.b64encode(data).decode() for name, data in files.items()}
        return chrome.frame("""((folder, entries) => new Promise((resolve, reject) => {
          const r = indexedDB.open('/idbfs', 21);
          r.onsuccess = () => {
            const tx = r.result.transaction(['FILE_DATA'], 'readwrite'), store = tx.objectStore('FILE_DATA'), now = new Date();
            for (const [name, b64] of Object.entries(entries)) {
              store.put({timestamp: now, mode: 33206, contents: Uint8Array.from(atob(b64), c => c.charCodeAt(0))}, folder + '/' + name);
            }
            tx.oncomplete = () => resolve('stored');
            tx.onerror = () => reject(tx.error);
          };
          r.onerror = () => reject(r.error);
        }))(%s, %s)""" % (json.dumps(self.folder()), json.dumps(entries)))

    def cloud_files(self, chrome: Chrome) -> dict[str, bytes]:
        """The current cloud save's files, asked by a page of the site with the session cookie."""
        archive = chrome.run("""(async () => { const r = await fetch('/api/v1/saves/current', {cache: 'no-store'});
          const b = new Uint8Array(await r.arrayBuffer()); return {status: r.status, data: btoa(String.fromCharCode(...b))}; })()""")
        self.assertEqual(archive["status"], 200)
        with zipfile.ZipFile(io.BytesIO(base64.b64decode(archive["data"]))) as z:
            return {name[len("Release/"):]: z.read(name) for name in z.namelist() if name.startswith("Release/")}

    def test_signed_in_once_the_play_page_syncs_the_frames_saves(self):
        bundle = self.made_up_bundle()
        first = self.chrome("play-one")
        self.register(first, "dora")
        # A new tab of the same browser is signed in still: no second sign-in, no page key.
        tab = first.browser.new_page(self.site + "account.html")
        try:
            deadline = time.monotonic() + 30
            while not tab.evaluate("!!document.getElementById('signed-in') && !document.getElementById('signed-in').hidden"):
                self.assertLess(time.monotonic(), deadline, "the new tab is signed in")
                time.sleep(0.2)
            self.assertEqual(tab.evaluate("document.getElementById('account-name').textContent"), "dora")
        finally:
            tab.close()
        # The Play page uses the session: no link, no token, and the save made before is found.
        self.open_play(first, "session")
        self.assertEqual(first.run("k2cPlay.cloud.status().account"), "dora")
        self.assertIsNone(first.run("localStorage.getItem('k2c.cloud.token')"))
        self.assertIn("signed in as dora", self.text(first, "#play-cloud-line"))
        self.shot(first, "play-cloud-on")
        mine = save_files(12)
        self.put_saves(first, mine)
        status = self.start_game(first, bundle)
        self.assertEqual(status["state"], "ready", status)
        self.assertEqual(status["uploads"], 1, status)
        self.assertIn("upload-first", status["actions"])
        self.assertEqual(self.frame_saves(first), mine, "the game frame got the save kept before the change")
        self.assertEqual(self.cloud_files(first), mine)
        # The game stores a newer save: it reaches the Play page's IndexedDB and the cloud.
        newer = save_files(13)
        self.assertEqual(self.game_writes(first, newer), "stored")
        self.assertEqual(self.read_saves(first), newer)
        first.wait("k2cPlay.cloud.status().sync.uploads === 2", 30, "the newer save uploaded")
        self.assertEqual(self.cloud_files(first), newer)
        # The frame loads again (as after "Load from a file"): its storage comes back from the Play page.
        hellos = first.run("k2cPlay.stage.counts.hello")
        first.frame("location.reload()")
        first.wait(f"k2cPlay.stage.counts.hello > {hellos}", 30, "the frame asked again")
        first.frame_wait("!!(window.k2cHost && k2cHost.databases['/idbfs'])", 30, "the frame's storage again")
        self.assertEqual(self.frame_saves(first), newer)
        # Read back on the site: the account page shows it, in the same tab, still signed in.
        self.open(first, self.site + "account.html", self.visible(first, "signed-in") + " && " + self.visible(first, "cloud") +
                  " && document.querySelectorAll('#kingdoms tr').length > 0")
        self.assertEqual(self.text(first, "#kingdoms tr td.day"), "XIII")
        self.assertIn("on Chrome", self.text(first, "#saved"), "saved by this browser's session")
        self.assertEqual(first.run("document.querySelectorAll('#devices tr').length"), 0, "nothing was linked")
        self.shot(first, "account-cloud-save")

        # Chrome closed and started again with the same profile: still signed in, still synced.
        profile = first.profile
        first.browser.close(delete_profile=False)
        from k2c import cdp
        again = cdp.Browser.launch(profile_dir=profile, headless=True, window=(1280, 720))
        try:
            page = again.page()
            page.navigate(self.site + "play/")
            deadline = time.monotonic() + 30
            while page.evaluate("!!window.k2cPlay && k2cPlay.cloud.status().mode") != "session":
                self.assertLess(time.monotonic(), deadline, "the Play page after a restart uses the session")
                time.sleep(0.2)
            self.assertEqual(page.evaluate("k2cPlay.cloud.status().account"), "dora")
        finally:
            again.close(delete_profile=True)

        # A second browser of the same account, with no save: the Play page installs the cloud's.
        second = self.chrome("play-two")
        self.sign_in(second, "dora")
        second.wait(self.visible(second, "signed-in"), 30)
        self.open_play(second, "session")
        self.assertEqual(self.read_saves(second), {})
        status = self.start_game(second, bundle)
        self.assertEqual(status["downloads"], 1, status)
        self.assertEqual(self.read_saves(second), newer)
        self.assertEqual(self.frame_saves(second), newer, "the game frame got the installed save")
        # Signed out on the site: the Play page stops syncing and says so.
        self.open(second, self.site + "account.html", self.visible(second, "signed-in"))
        self.press(second, "#sign-out")
        second.wait(self.visible(second, "signed-out"), 15)
        self.open(second, self.site + "play/", "!!window.k2cPlay && k2cPlay.cloud.status().mode === 'signed-out'")
        self.assertIn("signed out", self.text(second, "#play-cloud-line"))

    def test_a_linked_token_still_reaches_the_saves_only(self):
        # A Play page on a Play host of its own links a token; here one is made on the account page's
        # API the way the connect page's link code makes it, and put where the Play page keeps it.
        chrome = self.chrome("token")
        self.register(chrome, "finn")
        made = chrome.run("""(async () => {
          const code = await (await fetch('/api/v1/link-codes', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}'})).json();
          const link = await (await fetch('/api/v1/devices/link', {method: 'POST', credentials: 'omit',
            headers: {'Content-Type': 'application/json'}, body: JSON.stringify({code: code.code, device_name: 'Play page'})})).json();
          localStorage.setItem('k2c.cloud.token', link.token);
          localStorage.setItem('k2c.cloud.account', link.account);
          return link.account;
        })()""")
        self.assertEqual(made, "finn")
        self.open_play(chrome, "token")
        answers = chrome.run("""(async () => {
          const token = localStorage.getItem('k2c.cloud.token');
          const ask = async (method, path) => (await fetch('/api/v1' + path, {method, credentials: 'omit',
            headers: {Authorization: 'Bearer ' + token, 'Content-Type': 'application/json'}, body: method === 'GET' ? undefined : '{}'})).status;
          return {me: await ask('GET', '/me'), saves: await ask('GET', '/saves'), sessions: await ask('GET', '/sessions'),
                  account: await ask('DELETE', '/account'), users: await ask('GET', '/admin/users'),
                  password: await ask('PUT', '/password')};
        })()""")
        self.assertEqual(answers, {"me": 200, "saves": 200, "sessions": 403, "account": 403, "users": 403, "password": 403})
        status = self.start_game(chrome, self.made_up_bundle())
        self.assertEqual(status["state"], "ready", status)
        # Stop cloud saves: the token is gone here and on the server.
        token = chrome.run("localStorage.getItem('k2c.cloud.token')")
        self.open_play(chrome, "token")
        self.press(chrome, "#play-cloud-stop")
        chrome.wait("k2cPlay.cloud.status().mode !== 'token' && localStorage.getItem('k2c.cloud.token') === null", 15)
        chrome.wait("k2cPlay.lines.length > 0", 15)
        status = chrome.run("""(async (token) => (await fetch('/api/v1/me', {credentials: 'omit',
          headers: {Authorization: 'Bearer ' + token}})).status)(%s)""" % json.dumps(token))
        self.assertEqual(status, 401)


class GameFrame(AccountsBase):
    def test_the_game_frame_reaches_nothing_of_the_account(self):
        from tests.unit.test_webbundle import make_build
        build, bundle = Path(self.temp.name) / "frame-build", Path(self.temp.name) / "frame.k2cweb"
        make_build(build, random.Random(9))
        webbundle.make(build, bundle, progress=None)
        chrome = self.chrome("frame")
        self.register(chrome, "gwen")
        cookies = chrome.page.call("Network.getCookies", {"urls": [self.site + "api/v1/me"]})["cookies"]
        session = [c for c in cookies if c["name"] == "__Secure-k2c"]
        self.assertEqual(len(session), 1, cookies)
        c = session[0]
        self.assertEqual((c["path"], c["httpOnly"], c["secure"], c["sameSite"], c["domain"], c["session"]),
                         ("/api/v1/", True, True, "Strict", "localhost", False), c)
        # Not sent with a page or a file of /play/.
        self.assertEqual(chrome.page.call("Network.getCookies", {"urls": [self.site + "play/"]})["cookies"], [])
        self.assertEqual(chrome.run("document.cookie"), "")
        self.open(chrome, self.site + "play/", "!!window.k2cPlay && k2cPlay.cloud.status().mode === 'session'")
        chrome.run("localStorage.setItem('k2c.secret.for.the.test', 'kept by the Play page')")
        chrome.pick(bundle)
        self.assertEqual(chrome.picked()["phase"], "chosen")
        self.press(chrome, "#play-start")
        chrome.frame_wait("!!(window.k2cHost && k2cHost.active && k2cHost.databases)", 30, "the game page in its frame")
        sessions_before = chrome.run("fetch('/api/v1/sessions').then(r => r.json()).then(d => d.sessions.length)")

        # What a browser file's script could try from the frame.
        reach = chrome.frame("""(async (site) => {
          const out = {origin: self.origin, href: location.href};
          const t = async (name, fn) => { try { out[name] = await fn(); } catch (e) { out[name] = e.name; } };
          await t('cookie', () => document.cookie);
          await t('localStorage', () => localStorage.getItem('k2c.secret.for.the.test'));
          await t('sessionStorage', () => sessionStorage.length);
          await t('parentDocument', () => parent.document.title);
          await t('parentStorage', () => parent.localStorage.length);
          await t('topLocation', () => { top.location.href = site + 'account.html'; return 'navigated'; });
          await t('popup', () => { const w = window.open(site + 'account.html'); return w ? 'opened' : 'blocked'; });
          // The real IndexedDB of an opaque origin is closed; the game's own is the Play page's copy.
          await t('indexedDB', () => indexedDB === Object.getPrototypeOf(indexedDB) ? 'real' : (k2cHost.databases ? 'the game\\'s' : '?'));
          const api = async (path, init) => { try { const r = await fetch(site + 'api/v1' + path, Object.assign({credentials: 'include'}, init || {}));
            return r.type === 'opaque' ? 'opaque' : r.status; } catch (e) { return e.name; } };
          out.me = await api('/me');
          out.meNoCors = await api('/me', {mode: 'no-cors'});
          out.saves = await api('/saves/current');
          out.signOut = await api('/session', {method: 'DELETE'});
          out.linkCode = await api('/link-codes', {method: 'POST', mode: 'no-cors', body: '{}'});
          out.password = await api('/password', {method: 'PUT', headers: {'Content-Type': 'application/json'},
                                                 body: JSON.stringify({current: 'x', new: 'y'})});
          return out;
        })(%s)""" % json.dumps(self.site))
        self.assertEqual(reach["origin"], "null")
        self.assertEqual(reach["href"], self.site + "play/game/")
        for name in ("cookie", "localStorage", "sessionStorage", "parentDocument", "parentStorage", "topLocation"):
            self.assertEqual(reach[name], "SecurityError", (name, reach))
        self.assertEqual(reach["popup"], "blocked", reach)
        self.assertEqual(reach["indexedDB"], "the game's", reach)
        # A cors request gets no readable answer.
        for name in ("me", "saves", "signOut", "password"):
            self.assertEqual(reach[name], "TypeError", (name, reach))
        # A no-cors one is sent without the cookie and its answer is opaque, or refused outright for the
        # API's Cross-Origin-Resource-Policy (Chrome and Firefox now do the latter).
        for name in ("meNoCors", "linkCode"):
            self.assertIn(reach[name], ("opaque", "TypeError"), (name, reach))
        # Nothing happened to the account: the same sessions, no link code, still signed in.
        self.assertEqual(chrome.run("location.pathname"), "/play/")
        self.assertEqual(chrome.run("fetch('/api/v1/sessions').then(r => r.json()).then(d => d.sessions.length)"), sessions_before)
        self.assertEqual(chrome.run("fetch('/api/v1/me').then(r => r.status)"), 200)
        log = (Path(self.temp.name) / "relay.log").read_text(encoding="utf-8", errors="replace")
        self.assertNotIn("link_code_created", log)

        # Hostile messages to the Play page: each one is refused and nothing of it is kept.
        counts = chrome.run("JSON.stringify(k2cPlay.stage.counts)")
        answers = chrome.frame("""(async () => {
          let next = 900000;
          const ask = (message) => new Promise((resolve) => {
            const id = ++next;
            const on = (event) => {
              if (!event.data || event.data.type !== 'reply' || event.data.id !== id) return;
              removeEventListener('message', on);
              resolve(event.data.ok ? 'done' : 'refused');
            };
            addEventListener('message', on);
            parent.postMessage(Object.assign({k2c: 1, id}, message), '*');
            setTimeout(() => resolve('no answer'), 5000);
          });
          return {
            page: await ask({type: 'file', path: '../account.html'}),
            script: await ask({type: 'file', path: 'js/api.js'}),
            otherDb: await ask({type: 'store', db: 'k2c-saves', ops: [['clear', 'FILE_DATA']]}),
            otherStore: await ask({type: 'store', db: '/idbfs', ops: [['put', 'OTHER', '/idbfs/x', {}]]}),
            badKey: await ask({type: 'store', db: '/idbfs', ops: [['put', 'FILE_DATA', 5, {}]]}),
            badRecord: await ask({type: 'store', db: '/idbfs', ops: [['put', 'FILE_DATA', '/idbfs/x', {timestamp: 'now', mode: 'x', contents: 'y'}]]}),
            page2: await ask({type: 'download', name: 'account.html', bytes: new Uint8Array([60])}),
            notBytes: await ask({type: 'download', name: 'kingdom.k2csave', bytes: 'text'}),
            unknown: await ask({type: 'eval', code: 'alert(1)'}),
          };
        })()""")
        self.assertEqual(set(answers.values()), {"refused"}, answers)
        # A message from any other window than the frame (here the Play page itself) is not read at all.
        chrome.run("postMessage({k2c: 1, id: 5, type: 'download', name: 'x.k2csave', bytes: new Uint8Array([1])}, '*')")
        time.sleep(0.5)
        after = json.loads(chrome.run("JSON.stringify(k2cPlay.stage.counts)"))
        self.assertEqual(after["refused"] - json.loads(counts)["refused"], len(answers), after)
        self.assertEqual(after["download"] - json.loads(counts)["download"], 2, after)
        self.assertEqual(chrome.run("localStorage.getItem('k2c.secret.for.the.test')"), "kept by the Play page")
        self.assertEqual(chrome.run("""import('/play/k2c-saves-db.js').then((m) => m.snapshot()).then((s) =>
          !s || !s.stores.FILE_DATA.entries.some(([key]) => key === '/idbfs/x'))"""), True)

        # What the game needs still works in the frame: the relay's WebSocket (Origin: null), gamepads,
        # full screen and the keyboard.
        ws = chrome.frame("""new Promise((resolve) => {
          const ws = new WebSocket(%s);
          ws.onopen = () => { ws.close(); resolve('open'); };
          ws.onerror = () => resolve('error');
          setTimeout(() => resolve('timeout'), 10000);
        })""" % json.dumps(f"ws://localhost:{self.port}/v1/ws"))
        self.assertEqual(ws, "open")
        # The update check: release.json is readable from any origin, the frame's too.
        self.assertEqual(chrome.frame("fetch(%s).then(r => r.json()).then(j => typeof j)" % json.dumps(self.site + "release.json")),
                         "object")
        # The frame's permissions policy allows gamepads and full screen (the allow lists name '*': the
        # frame's origin is opaque). Headless Chrome refuses the full-screen request itself ("not
        # granted") in any frame, sandboxed or not, so only the policy is checked here.
        self.assertEqual(chrome.frame("Array.isArray(Array.from(navigator.getGamepads())) && document.fullscreenEnabled"), True)
        self.assertEqual(chrome.run("document.getElementById('play-game').allow"), "fullscreen *; autoplay *; gamepad *")
        chrome.frame("window.__keys = []; addEventListener('keydown', (e) => __keys.push(e.key)); true")
        chrome.page.mouse_click(640, 360)
        chrome.page.press("ArrowLeft")
        chrome.page.press("a")
        self.assertEqual(chrome.frame("__keys"), ["ArrowLeft", "a"])
        # "Save to a file": the frame may not download; the Play page saves the archive for it, once
        # the player used the page (the click above), and not twice within a few seconds.
        downloads = Path(self.temp.name) / "downloads"
        downloads.mkdir(exist_ok=True)
        chrome.page.call("Browser.setDownloadBehavior", {"behavior": "allow", "downloadPath": str(downloads)})
        save = "k2cHost.download(new Uint8Array([80, 75, 5, 6]), 'kingdom-saves-test.k2csave').then(() => 'done', (e) => e.message)"
        self.assertEqual(chrome.frame(save), "done")
        self.assertNotEqual(chrome.frame(save), "done", "a second download at once is refused")
        deadline = time.monotonic() + 15
        target = downloads / "kingdom-saves-test.k2csave"
        while not (target.is_file() and target.read_bytes() == b"PK\x05\x06"):
            self.assertLess(time.monotonic(), deadline, list(downloads.iterdir()))
            time.sleep(0.2)
        self.assertEqual(chrome.violations(), [])
        # An account page opened from the Play page keeps no hold on it (the opener policy stays).
        hold = """(async (url) => {
          const w = window.open(url, '_blank');
          if (!w) return 'blocked';
          await new Promise(r => setTimeout(r, 1500));
          let held;
          try { held = w.closed ? 'severed' : (typeof w.document.title === 'string' ? 'reachable' : 'severed'); }
          catch (e) { held = 'severed'; }
          try { w.close(); } catch (e) { /* gone */ }
          return held;
        })(%s)"""
        self.open(chrome, self.site + "play/", "!!window.k2cPlay")
        self.assertEqual(chrome.run(hold % json.dumps("/licences.html")), "reachable")
        self.assertEqual(chrome.run(hold % json.dumps("/account.html")), "severed")


def tearDownModule():
    if Relay.binary and Relay.binary.exists():
        Relay.binary.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
