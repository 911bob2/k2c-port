// SPDX-License-Identifier: AGPL-3.0-or-later
//
// The game frame and what the Play page does for it (docs/port/browser-bundle.md, "The game
// frame").
//
// The game page (play/game/, port/web-shell/page) runs in an iframe with
// sandbox="allow-scripts allow-pointer-lock allow-orientation-lock", without allow-same-origin,
// and the server sends it with a sandbox policy too: it has an opaque origin. A browser file the
// player picked runs there with no cookie, storage or account of this site and cannot read this
// page. It reaches this page only by postMessage, and this page answers only messages whose
// source is that frame's window, of the protocol of game/k2c-host.js:
//
//   hello                    -> welcome {saves}: the game's stored files (k2c-saves-db.js), once
//                               `before()` is done (the cloud saves' start), on every load
//   file {id, path}          -> reply {found, blob, gzip, mime}: one of the game's own files, a
//                               slice of the picked file (no copy), decompressed in the frame
//   store {id, db, ops}      -> reply {}: the engine's writes, stored in this origin's IndexedDB;
//                               then `stored()` (the cloud saves upload)
//   download {id, name, bytes} -> reply {}: "Save to a file"; saved by this page, as a .k2csave
//                               file, only after the player used the page, one every few seconds
//   state {data_path}        -> `state(dataPath)`: where the engine keeps its saves
//
// What goes to the frame is what the game is meant to have anyway (its own files and its own
// stored files); nothing of the account, no token, no cookie. Messages are posted with target
// "*", as a frame of an opaque origin can be reached no other way; should the game navigate its
// frame elsewhere, those messages hold nothing more than the game had.
import * as savesDb from './k2c-saves-db.js';

const PROTOCOL = 1;
const OWN = /^(?:k2c-build\.json$|code\/|data\/|audio\/|StreamingAssets\/)/;
const SAVE_NAME = /^[A-Za-z0-9 ._-]{1,120}\.k2csave$/;
const DOWNLOAD_BYTES = 64 * 1024 * 1024;
const DOWNLOAD_PACE = 5000;          // milliseconds between two downloads

export const SANDBOX = 'allow-scripts allow-pointer-lock allow-orientation-lock';
export const ALLOW = 'fullscreen *; autoplay *; gamepad *';

export class Stage {
  // bundle: {file, entries, manifest} (k2c-bundle.js). hooks: before() -> promise, stored(),
  // state(dataPath), unreadable(detail), downloaded(name).
  constructor(bundle, src, hooks) {
    this.bundle = bundle;
    this.hooks = hooks;
    this.counts = { hello: 0, file: 0, store: 0, download: 0, refused: 0 };   // for the tests
    this.lastDownload = -Infinity;
    const frame = this.frame = document.createElement('iframe');
    frame.id = 'play-game';
    frame.title = 'Kingdom';
    frame.setAttribute('sandbox', SANDBOX);
    frame.allow = ALLOW;
    frame.src = src;
    frame.addEventListener('load', () => frame.focus());
    this.listener = (event) => this.message(event);
    window.addEventListener('message', this.listener);
  }

  close() {
    window.removeEventListener('message', this.listener);
    this.frame.remove();
  }

  send(message, transfer = []) {
    const target = this.frame.contentWindow;
    if (target) target.postMessage({ ...message, k2c: PROTOCOL }, '*', transfer);
  }

  reply(id, answer, transfer) {
    this.send({ type: 'reply', id, ok: true, ...answer }, transfer);
  }

  refuse(id, error) {
    this.counts.refused += 1;
    this.send({ type: 'reply', id, ok: false, error: String(error && error.message || error) });
  }

  message(event) {
    if (!this.frame.contentWindow || event.source !== this.frame.contentWindow) return;
    const data = event.data;
    if (!data || typeof data !== 'object' || data.k2c !== PROTOCOL || typeof data.type !== 'string') return;
    const id = Number.isSafeInteger(data.id) ? data.id : 0;
    switch (data.type) {
      case 'hello': this.hello(); break;
      case 'file': this.file(id, data.path); break;
      case 'store': this.store(id, data.db, data.ops); break;
      case 'download': this.download(id, data.name, data.bytes); break;
      case 'state':
        if (typeof data.data_path === 'string' && data.data_path.length < 512) this.hooks.state(data.data_path);
        break;
      default:
        if (id) this.refuse(id, 'unknown request');
    }
  }

  async hello() {
    this.counts.hello += 1;
    try {
      await this.hooks.before();
    } catch {
      // The cloud saves report their own trouble; the game starts with what is stored here.
    }
    let saves = null;
    try {
      saves = await savesDb.snapshot();
    } catch (error) {
      console.warn('k2c: the stored files could not be read:', error);
    }
    this.send({ type: 'welcome', saves });
  }

  async file(id, path) {
    this.counts.file += 1;
    if (typeof path !== 'string' || !OWN.test(path)) { this.refuse(id, 'not one of the game\'s files'); return; }
    const Bundle = self.K2CBundle;
    const held = this.bundle;
    const found = Bundle.lookup(held.entries, path);
    if (!found) { this.reply(id, { found: false }); return; }
    try {
      const start = await Bundle.dataStart(held, found.name);
      const entry = held.entries[found.name];
      // One byte read now turns a file that moved or changed into an answer, not a broken stream.
      await Bundle.read(held.file, start, start + Math.min(1, entry.size));
      this.reply(id, { found: true, blob: held.file.slice(start, start + entry.size), gzip: found.gzip,
                       mime: Bundle.contentType(path) });
    } catch (error) {
      this.refuse(id, error);
      if (error && error.kind === 'unreadable') this.hooks.unreadable(error.detail);
    }
  }

  async store(id, db, ops) {
    this.counts.store += 1;
    if (db !== savesDb.DB_NAME) { this.refuse(id, 'only the engine\'s saves are kept'); return; }
    try {
      await savesDb.apply(ops);
    } catch (error) {
      this.refuse(id, error);
      return;
    }
    this.reply(id, {});
    this.hooks.stored();
  }

  download(id, name, bytes) {
    this.counts.download += 1;
    // Only once the player used the page (a click or key in the frame counts here too), and not
    // in a stream: a game cannot fill the downloads folder.
    const used = !navigator.userActivation || navigator.userActivation.hasBeenActive;
    const fresh = used && performance.now() - this.lastDownload >= DOWNLOAD_PACE;
    if (typeof name !== 'string' || !SAVE_NAME.test(name)) { this.refuse(id, 'not the name of a save file'); return; }
    if (!(bytes instanceof Uint8Array) || !bytes.length || bytes.length > DOWNLOAD_BYTES) { this.refuse(id, 'not a save file'); return; }
    if (!fresh) { this.refuse(id, 'wait a moment, then press Save to a file again'); return; }
    this.lastDownload = performance.now();
    const link = document.createElement('a');
    link.href = URL.createObjectURL(new Blob([bytes], { type: 'application/octet-stream' }));
    link.download = name;
    document.body.appendChild(link);
    link.click();
    setTimeout(() => { URL.revokeObjectURL(link.href); link.remove(); }, 1000);
    this.reply(id, {});
    this.hooks.downloaded(name);
  }
}
