// SPDX-License-Identifier: AGPL-3.0-or-later
//
// The game's storage, kept by the Play page (docs/port/browser-bundle.md, "The game frame").
//
// The game runs in a sandboxed frame with an opaque origin, which has no IndexedDB. Its engine
// keeps its files (the saves, its settings) with Emscripten's IDBFS; in the frame that writes to
// a database in memory (game/k2c-host.js), and this page keeps the real one, in this origin's
// IndexedDB: database "/idbfs", store "FILE_DATA" with the index "timestamp", one entry per path,
// {timestamp, mode, contents}. That is the database the game wrote itself before it moved into
// the frame, under the same keys (the engine names its folder /idbfs/<md5 of the game page's
// folder URL>, and the frame's URL is the same), so saves made before stay where they are.
//
// Here: the whole database for the frame when it starts (snapshot), the writes it sends (apply,
// checked: this store only, string keys, entries of the engine's form, bounded sizes), and the
// save set in the save folder for the cloud saves (readSet, replaceSet).

export const DB_NAME = '/idbfs';
export const DB_STORE = 'FILE_DATA';
export const DB_VERSION = 21;
const MODE_FILE = 33206;            // 0100666, what the engine writes for a file
const MODE_DIR = 16895;             // 040777, for a folder
const BATCH_BYTES = 256 * 1024 * 1024;
const BATCH_OPS = 100000;
const KEY_LENGTH = 4096;

function request(req) {
  return new Promise((resolve, reject) => {
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
}

// The engine's database, or null when there is none and `create` is false.
export function openDatabase(create) {
  return new Promise((resolve, reject) => {
    const req = create ? indexedDB.open(DB_NAME, DB_VERSION) : indexedDB.open(DB_NAME);
    req.onupgradeneeded = (event) => {
      const db = req.result;
      if (!create && event.oldVersion === 0) { req.transaction.abort(); return; }
      // As Emscripten's IDBFS makes it, so that the engine finds what it expects.
      const store = db.objectStoreNames.contains(DB_STORE) ? req.transaction.objectStore(DB_STORE) : db.createObjectStore(DB_STORE);
      if (!store.indexNames.contains('timestamp')) store.createIndex('timestamp', 'timestamp', { unique: false });
    };
    req.onsuccess = () => {
      const db = req.result;
      if (!db.objectStoreNames.contains(DB_STORE)) {
        db.close();
        if (create) reject(new Error('the save store is missing')); else resolve(null);
        return;
      }
      resolve(db);
    };
    req.onerror = (event) => {
      if (!create) { event.preventDefault(); resolve(null); return; }
      if (req.error && req.error.name === 'VersionError') {    // a newer engine made it: open it as it is
        event.preventDefault();
        request(indexedDB.open(DB_NAME)).then(resolve, reject);
        return;
      }
      reject(req.error);
    };
  });
}

// Every entry, for the frame: {version, stores: {FILE_DATA: {indexes, entries: [[key, value]]}}},
// or null when the game has stored nothing in this browser yet.
export async function snapshot() {
  const db = await openDatabase(false);
  if (!db) return null;
  try {
    const store = db.transaction([DB_STORE], 'readonly').objectStore(DB_STORE);
    const [keys, values] = await Promise.all([request(store.getAllKeys()), request(store.getAll())]);
    const indexes = {};
    for (const name of store.indexNames) indexes[name] = store.index(name).keyPath;
    return { version: db.version, stores: { [DB_STORE]: { indexes, entries: keys.map((key, i) => [key, values[i]]) } } };
  } finally {
    db.close();
  }
}

// What the frame may write: entries of the engine's form under string keys, in this store only.
function checked(ops) {
  if (!Array.isArray(ops) || ops.length > BATCH_OPS) throw new Error('not a list of changes');
  let bytes = 0;
  for (const op of ops) {
    if (!Array.isArray(op) || op[1] !== DB_STORE) throw new Error('a change outside the game\'s store');
    if (op[0] === 'clear' && op.length === 2) continue;
    const key = op[2];
    if (typeof key !== 'string' || !key || key.length > KEY_LENGTH) throw new Error('a key that is not a path');
    if (op[0] === 'delete' && op.length === 3) continue;
    if (op[0] !== 'put' || op.length !== 4) throw new Error('an unknown change');
    const value = op[3];
    if (!value || typeof value !== 'object' || !(value.timestamp instanceof Date) || !Number.isInteger(value.mode)) {
      throw new Error('an entry that is not a file or a folder');
    }
    const names = Object.keys(value);
    if (names.some((name) => !['timestamp', 'mode', 'contents'].includes(name))) throw new Error('an entry with other fields');
    if (value.contents !== undefined) {
      if (!(value.contents instanceof Uint8Array)) throw new Error('file contents that are not bytes');
      bytes += value.contents.byteLength;
    }
    if (bytes > BATCH_BYTES) throw new Error('more than 256 MB in one write');
  }
  return ops;
}

// Stores the frame's writes, all or nothing.
export async function apply(ops) {
  checked(ops);
  if (!ops.length) return;
  const db = await openDatabase(true);
  try {
    await new Promise((resolve, reject) => {
      const tx = db.transaction([DB_STORE], 'readwrite');
      const store = tx.objectStore(DB_STORE);
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error);
      tx.onabort = () => reject(tx.error || new Error('the browser did not store the files'));
      for (const op of ops) {
        if (op[0] === 'put') store.put(op[3], op[2]);
        else if (op[0] === 'delete') store.delete(op[2]);
        else store.clear();
      }
    });
  } finally {
    db.close();
  }
}

// Save files directly in `path` (not in folders below it), as [{name, data, time}].
function filesIn(store, path) {
  const prefix = path + '/';
  const found = [];
  return new Promise((resolve, reject) => {
    const cursor = store.openCursor(IDBKeyRange.bound(prefix, prefix + '￿'));
    cursor.onerror = () => reject(cursor.error);
    cursor.onsuccess = () => {
      const at = cursor.result;
      if (!at) { resolve(found); return; }
      const name = String(at.key).slice(prefix.length);
      const entry = at.value;
      if (!name.includes('/') && self.K2CArchive.isSaveName(name) && entry && entry.contents) {
        found.push({ name, data: new Uint8Array(entry.contents), time: entry.timestamp });
      }
      at.continue();
    };
  });
}

// The save set in `release` ({files: [{name, data}], time}), or null.
export async function readSet(release) {
  const db = await openDatabase(false);
  if (!db) return null;
  try {
    const files = await filesIn(db.transaction([DB_STORE], 'readonly').objectStore(DB_STORE), release);
    if (!files.length) return null;
    const time = files.reduce((newest, file) => (file.time instanceof Date && (!newest || file.time > newest) ? file.time : newest), null);
    return { files: files.map((file) => ({ name: file.name, data: file.data })), time };
  } finally {
    db.close();
  }
}

// Puts `files` in place of the save set in `release` (inside `folder`); what was there becomes
// release + '.backup' when the game could load it (a broken set does not replace a good backup),
// as the game page's own import does.
export async function replaceSet(folder, release, files) {
  const Archive = self.K2CArchive;
  const backup = release + '.backup';
  const present = await readSet(release);
  const old = present ? present.files : [];
  let asBackup = old.some((file) => file.name === Archive.GLOBAL_NAME);
  if (asBackup) {
    asBackup = await Promise.all(old.map((file) => Archive.inspectFile(file.name, file.data))).then(() => true, () => false);
  }
  const db = await openDatabase(true);
  try {
    await new Promise((resolve, reject) => {
      const tx = db.transaction([DB_STORE], 'readwrite');
      const store = tx.objectStore(DB_STORE);
      const now = new Date();
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error);
      tx.onabort = () => reject(tx.error || new Error('the browser did not store the save'));
      for (const path of [folder, release].concat(asBackup ? [backup] : [])) store.put({ timestamp: now, mode: MODE_DIR }, path);
      let steps = Promise.resolve();
      if (asBackup) {
        steps = filesIn(store, backup).then((earlier) => {
          for (const file of earlier) store.delete(backup + '/' + file.name);
          for (const file of old) store.put({ timestamp: now, mode: MODE_FILE, contents: file.data }, backup + '/' + file.name);
        });
      }
      steps.then(() => {
        for (const file of old) store.delete(release + '/' + file.name);
        for (const file of files) store.put({ timestamp: now, mode: MODE_FILE, contents: new Uint8Array(file.data) }, release + '/' + file.name);
      }).catch(() => tx.abort());
    });
  } finally {
    db.close();
  }
}
