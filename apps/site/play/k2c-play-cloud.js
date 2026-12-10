// SPDX-License-Identifier: AGPL-3.0-or-later
//
// Cloud saves on the Play page (optional, docs/services/accounts.md, "The Play page and cloud
// saves"). The Play page syncs the game's saves itself, with the sync rule of game/k2c-cloud.js;
// the game, in its sandboxed frame, never talks to the account API.
//
// How it asks the API:
//  * on this site's own host, with the site's session: a player signed in on the site (and
//    who chose accounts there: localStorage "k2c.accounts" is "account") is synced as long as
//    the session lasts. A player who chose no account makes no account request at all;
//  * on a Play host of its own, with a saves-only token: "Use cloud saves" leads to the site's
//    connect page, which comes back here with a one-use link code in the fragment
//    (#link=XXXX-XXXX); the code leaves the address at once and is redeemed for the token, kept
//    in this origin's localStorage ("k2c.cloud.token"). A token, when there is one, is used.
//
// The choice dialog and the notices are this page's (dialog.parchment and .notice of the site's
// design); while the game runs the notices stand over its frame. Text from the server goes in as
// text.
import { choice, choose, config, returnAfterSignIn } from '../js/api.js';
import * as savesDb from './k2c-saves-db.js';

const TOKEN = 'k2c.cloud.token';
const ACCOUNT = 'k2c.cloud.account';
const LINK = /^#link=([0-9A-Za-z-]{8,12})$/;
const TOKEN_FORM = /^[A-Za-z0-9_-]{43}$/;
const LOOPBACK = /^(localhost|127\.0\.0\.1|\[::1\])$/.test(location.hostname);

const $ = (id) => document.getElementById(id);

function stored(key) {
  try { return localStorage.getItem(key) || ''; } catch { return ''; }
}

function keep(key, value) {
  try {
    if (value) localStorage.setItem(key, value); else localStorage.removeItem(key);
    return true;
  } catch {
    return false;
  }
}

// The engine's save folder: /idbfs/<md5 of the game page's folder URL>, as the engine names it.
function saveFolder() {
  const page = new URL('game/', location.href);
  const url = page.origin + page.pathname.replace(/\/$/, '');
  return '/idbfs/' + self.K2CCloud.md5(new TextEncoder().encode(url));
}

export class Cloud {
  // show(lines, failed): the page's own notices (before the game runs).
  constructor(show) {
    this.show = show;
    this.mode = 'off';          // off, choose, none, signed-out, session, token
    this.register = false;      // the server takes new accounts (shown in "choose")
    this.account = '';
    this.asked = 0;             // account requests made (for the tests)
    this.sync = null;
    this.meta = null;
    this.folder = '';
    this.ended = '';            // the way the page asked when a 401 ended it
  }

  async call(method, path, body, token) {
    this.asked += 1;
    const headers = { 'Content-Type': 'application/json' };
    if (token) headers.Authorization = `Bearer ${token}`;
    const init = { method, headers, credentials: token ? 'omit' : 'same-origin', cache: 'no-store', redirect: 'error' };
    if (method !== 'GET') init.body = body === undefined ? '' : JSON.stringify(body);
    try {
      const response = await fetch(`/api/v1${path}`, init);
      let data = null;
      try { data = await response.json(); } catch { data = null; }
      return { status: response.status, ok: response.ok, data };
    } catch {
      return { status: 0, ok: false, data: null };
    }
  }

  // Which way the page asks, and the section's words.
  async find() {
    if (TOKEN_FORM.test(stored(TOKEN))) {
      this.mode = 'token';
      this.account = stored(ACCOUNT);
    } else if (choice() === '') {
      // No choice made yet: the server's configuration, without a cookie, says whether it has
      // accounts. With a Play host of its own the connect page links this page instead.
      this.asked += 1;
      const settings = await config();
      if (settings.failed || settings.play_link) {
        this.mode = 'off';
      } else if (!settings.accounts) {
        this.mode = 'none';
      } else {
        this.mode = 'choose';
        this.register = settings.registration === 'open';
      }
      this.account = '';
    } else if (choice() === 'account') {
      const me = await this.call('GET', '/me');
      if (me.ok && me.data && typeof me.data.account === 'string') {
        this.mode = 'session';
        this.account = me.data.account;
      } else {
        this.mode = me.status === 401 ? 'signed-out' : 'off';
        this.account = '';
      }
    } else {
      this.mode = 'off';
      this.account = '';
    }
    this.draw();
  }

  draw() {
    const local = choice() === 'local';
    const words = {
      choose: 'Optional. Sign in or create an account to keep your kingdoms on this server as cloud saves too, so another phone or browser can carry on. Without an account they are saved in this browser only.',
      none: '',
      token: `On, for the account ${this.account || 'you linked'}. The game loads the newest cloud save when it starts and uploads your kingdoms when it saves.`,
      session: `On: signed in as ${this.account}. The game loads the newest cloud save when it starts and uploads your kingdoms when it saves. Sign out on the account page to stop.`,
      'signed-out': 'Off: you are signed out. Your kingdoms are saved in this browser; sign in again to keep them as cloud saves too.',
      off: local
        ? 'Off: you play without an account, so your kingdoms are saved in this browser only.'
        : 'Optional. Your kingdoms are saved in this browser. With an account on this server the game also keeps them as cloud saves, so another phone or browser can carry on.',
    };
    $('play-cloud').hidden = this.mode === 'none';
    $('play-cloud-line').textContent = words[this.mode];
    $('play-cloud-sign-in').hidden = this.mode !== 'choose' && this.mode !== 'signed-out';
    $('play-cloud-register').hidden = this.mode !== 'choose' || !this.register;
    $('play-cloud-local').hidden = this.mode !== 'choose';
    $('play-cloud-use').hidden = this.mode !== 'off';
    $('play-cloud-stop').hidden = this.mode !== 'token';
    const row = $('play-cloud-stop').parentElement;
    row.hidden = Array.from(row.children).every((child) => child.hidden);
  }

  // The section's own buttons: signing in comes back to this page; "Play without an account" is
  // kept as the site's choice, and nothing more is asked.
  wire() {
    const back = () => returnAfterSignIn('play/');
    $('play-cloud-sign-in').addEventListener('click', back);
    $('play-cloud-register').addEventListener('click', back);
    $('play-cloud-local').addEventListener('click', () => {
      choose('local');
      this.mode = 'off';
      this.draw();
    });
  }

  // A link code in the address (a Play host's connect flow): redeemed for a token.
  async link() {
    const found = LINK.exec(location.hash);
    if (!location.hash.startsWith('#link=')) return;
    history.replaceState(null, '', location.pathname);
    if (!found) {
      this.show(['This link to cloud saves is not complete. Press Use cloud saves again.'], true);
      return;
    }
    const answer = await this.call('POST', '/devices/link', { code: found[1], device_name: '' });
    if (answer.ok && answer.data && TOKEN_FORM.test(String(answer.data.token))) {
      if (!keep(TOKEN, answer.data.token)) {
        this.show(['This browser does not let the page keep anything, so cloud saves cannot be used here. Use a normal window (not a private one).'], true);
        return;
      }
      keep(ACCOUNT, String(answer.data.account || ''));
      await this.find();
      this.show([`Cloud saves are on for ${answer.data.account}. The game syncs your kingdoms when it starts and whenever it saves.`]);
      return;
    }
    const words = {
      0: 'The server did not answer, so cloud saves are not on. Press Use cloud saves again.',
      404: 'The link code ran out or was used already. Press Use cloud saves again.',
      429: 'Too many tries. Wait a few minutes, then press Use cloud saves again.',
    };
    this.show([words[answer.status] || 'Cloud saves could not be turned on. Press Use cloud saves again.'], true);
  }

  async stop() {
    const token = stored(TOKEN);
    const account = stored(ACCOUNT);
    // Removed here at once; the server is told so the link ends there too (a 401 means it had ended).
    keep(TOKEN, '');
    keep(ACCOUNT, '');
    await this.find();
    const answer = token ? await this.call('DELETE', '/device', undefined, token) : { ok: true, status: 204 };
    const ended = answer.ok || answer.status === 401;
    this.show([ended
      ? `Cloud saves are off in this browser. The kingdoms stay here, and the cloud saves of ${account || 'the account'} stay on the server.`
      : 'Cloud saves are off in this browser. The server did not answer; remove this Play page under Linked games and Play pages on the account page.'], !ended);
  }

  // -- while a game is on the stage -------------------------------------------------------------------

  // Before the frame gets its stored files: the whole rule (never rejects). `bundle` gives the
  // build's description for the archive's manifest.
  async start(bundle) {
    if (this.mode === 'signed-out' || this.mode === 'off') {
      // Signed in meanwhile (another tab)? Asked only of a player who chose accounts.
      if (this.mode === 'signed-out') await this.find();
      if (this.mode !== 'session' && this.mode !== 'token') { this.sync = null; return; }
    }
    this.folder = saveFolder();
    this.meta = buildMeta(bundle);
    const release = this.folder + '/' + self.K2CArchive.FOLDER;
    const cloud = this;
    const pace = LOOPBACK ? new URLSearchParams(location.search).get('K2C_CLOUD_PACE') : null;
    this.sync = new self.K2CCloud.Sync({
      fetch: (url, init) => { cloud.asked += 1; return fetch(url, init); },
      token: () => (cloud.mode === 'token' ? stored(TOKEN) : ''),
      forget: () => {
        cloud.ended = cloud.mode;
        if (cloud.mode === 'token') { keep(TOKEN, ''); keep(ACCOUNT, ''); }
        cloud.mode = cloud.mode === 'token' ? 'off' : 'signed-out';
        cloud.draw();
      },
      load: () => { try { return JSON.parse(localStorage.getItem(self.K2CCloud.RECORD_KEY + cloud.folder.slice(7)) || 'null'); } catch { return null; } },
      save: (record) => { try { localStorage.setItem(self.K2CCloud.RECORD_KEY + cloud.folder.slice(7), JSON.stringify(record)); } catch { /* full or off */ } },
      local: { read: () => savesDb.readSet(release), replace: (files) => savesDb.replaceSet(cloud.folder, release, files) },
      archive: self.K2CArchive,
      ui: { choose: (cloudText, localText) => this.choose(cloudText, localText), notice: (kind, text) => this.notice(kind, text) },
      meta: () => cloud.meta,
      now: () => Date.now(),
      wait: (ms) => new Promise((resolve) => { setTimeout(resolve, ms); }),
      schedule: (fn, ms) => setTimeout(fn, ms),
      cancel: (handle) => clearTimeout(handle),
      hidden: () => document.visibilityState === 'hidden',
      pace: () => pace,
    });
    await this.sync.start();
  }

  // The engine stored files (the frame's write reached this origin's IndexedDB).
  stored() { if (this.sync) this.sync.stored(); }

  hidden() { if (this.sync) this.sync.hidden(); }

  // The engine said where it keeps its saves: if a future engine names another folder, stop
  // rather than sync a folder the game does not use.
  state(dataPath) {
    if (!this.sync || this.sync.state === 'off' || dataPath === this.folder) return;
    this.sync.state = 'off';
    this.sync.cancel();
    console.warn(`k2c: the game keeps its saves in ${dataPath}, not ${this.folder}; cloud saves are off`);
  }

  end() {
    if (this.sync) this.sync.cancel();
    this.sync = null;
    const region = $('play-cloud-notices');
    if (region) region.replaceChildren();
  }

  status() {
    return { mode: this.mode, account: this.account, asked: this.asked, folder: this.folder,
             sync: this.sync ? this.sync.status() : null };
  }

  // -- the dialog and the notices ---------------------------------------------------------------------

  choose(cloudText, localText) {
    const dialog = $('play-cloud-choice');
    $('play-cloud-choice-cloud').textContent = cloudText;
    $('play-cloud-choice-local').textContent = localText;
    dialog.returnValue = '';
    return new Promise((resolve) => {
      dialog.addEventListener('close', () => resolve(dialog.returnValue), { once: true });
      dialog.showModal();
      $('play-cloud-choice-use').focus();
    });
  }

  // One notice at a time over the game, until it is closed or replaced.
  notice(kind, text) {
    const region = $('play-cloud-notices');
    const p = document.createElement('p');
    p.className = kind === 'held' ? 'notice' : 'notice notice--failed';
    p.dataset.kind = kind;
    const words = document.createElement('span');
    if (kind === 'signed-out') {
      words.append((this.ended || this.mode) === 'token'
        ? 'This browser is no longer linked to an account. The kingdoms stay in this browser; link it again on the Play page to sync them.'
        : 'You are signed out, so the kingdoms are not synced. They stay in this browser; sign in again on the account page to sync them.');
    } else {
      words.textContent = Array.isArray(text) ? text.join('') : String(text);
    }
    const close = document.createElement('button');
    close.className = 'plank';
    close.type = 'button';
    close.textContent = 'Close';
    close.addEventListener('click', () => {
      region.replaceChildren();
      const frame = $('play-game');
      if (frame) frame.focus();
    });
    p.append(words, close);
    region.replaceChildren(p);
  }
}

// What the archive's manifest says about the game, from the build's description in the file.
function buildMeta(bundle) {
  const Bundle = self.K2CBundle;
  const found = Bundle.lookup(bundle.entries, 'k2c-build.json');
  if (!found) return Promise.resolve({ origin: 'web' });
  return Bundle.dataStart(bundle, found.name).then((start) => {
    let body = bundle.file.slice(start, start + bundle.entries[found.name].size).stream();
    if (found.gzip) body = body.pipeThrough(new DecompressionStream('gzip'));
    return new Response(body).json();
  }).then((build) => ({ origin: 'web', game_version: build.game_version, port_version: build.port_version }),
    () => ({ origin: 'web' }));
}
