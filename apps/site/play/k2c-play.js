// SPDX-License-Identifier: AGPL-3.0-or-later
//
// The play page (docs/port/browser-bundle.md, "The play page"). The player picks the browser
// file (file chooser, drag and drop, the last file again where the browser remembers files, or
// the copy kept in this site's storage); the page reads its manifest and directory, says what it
// is or what is wrong with it, and on Play shows the game page (play/game/) in a sandboxed frame
// with an opaque origin (k2c-stage.js): the game answers to this page for its files, which this
// page reads from the picked file, and for its stored files, which this page keeps. Cloud saves,
// when the player wants them, are synced by this page (k2c-play-cloud.js), never by the game.
//
// Nothing of the file leaves the computer. Text from the file goes in with textContent only.
import { size } from '../js/site.js';
import { Cloud } from './k2c-play-cloud.js';
import { Stage } from './k2c-stage.js';

const Bundle = self.K2CBundle;
const LOOPBACK = /^(localhost|127\.0\.0\.1|\[::1\])$/.test(location.hostname);
const MARGIN = 256 * 1000 * 1000;           // room left free beside a kept copy

const $ = (id) => document.getElementById(id);
const status = $('play-status');

// What the tests read (tests/integration/test_web_bundle.py).
const state = window.k2cPlay = {
  phase: 'start',           // start, reading, chosen, working, playing
  lines: [],                // the notices shown last
  failed: false,
  bundle: null,             // {file, manifest, entries, names}
  stage: null,              // the game frame (k2c-stage.js) while a game is on
  cloud: null,              // cloud saves (k2c-play-cloud.js); status() for the tests
};

// -- notices --------------------------------------------------------------------------------

function show(lines, failed = false, detail = '') {
  state.lines = lines.slice();
  state.failed = failed;
  const items = lines.map((line) => {
    const p = document.createElement('p');
    p.className = failed ? 'notice notice--failed' : 'notice';
    p.textContent = line;
    return p;
  });
  if (detail) {
    const p = document.createElement('p');
    p.className = 'quiet';
    p.textContent = detail;
    items.push(p);
  }
  status.replaceChildren(...items);
}

function clear() { show([]); }

function progress(done, total, text) {
  const share = total ? Math.min(1, done / total) : 0;
  $('play-reading').hidden = false;
  $('play-fill').style.width = (share * 100).toFixed(1) + '%';
  $('play-bar').setAttribute('aria-valuenow', String(Math.round(share * 100)));
  $('play-reading-text').textContent = total ? `${text} ${Math.floor(share * 100)}%` : text;
}

function idle() { $('play-reading').hidden = true; }

// The one gold button of the screen.
function coin(button) {
  for (const id of ['play-pick-button', 'play-kept-start', 'play-start']) {
    $(id).classList.toggle('plank--coin', $(id) === button);
  }
}

// -- what this browser can do ---------------------------------------------------------------

function unsupported() {
  if (!window.isSecureContext) return 'This page plays only from a secure address (https).';
  if (typeof DecompressionStream === 'undefined' || !Blob.prototype.stream || typeof indexedDB === 'undefined') {
    return 'This browser is too old for the game. Use a current Chrome, Edge, Firefox or Safari.';
  }
  return null;
}

const blocked = unsupported();
if (blocked) {
  show([blocked], true);
  $('play-pick-button').disabled = true;
}

// Earlier versions of this page served the game through a service worker; it is not needed any
// more, and a worker left registered would answer for /play/game/.
if (!blocked && navigator.serviceWorker && navigator.serviceWorker.getRegistrations) {
  navigator.serviceWorker.getRegistrations()
    .then((all) => Promise.all(all.map((registration) => registration.unregister())))
    .catch(() => {});
}

// -- picking ----------------------------------------------------------------------------------

async function choose(file) {
  if (!file || state.phase === 'playing' || state.phase === 'working') return;
  state.phase = 'reading';
  state.bundle = null;
  $('play-chosen').hidden = true;
  clear();
  progress(0, 2, 'Reading the file');
  try {
    const bundle = await Bundle.open(file);
    progress(2, 2, 'Reading the file');
    state.bundle = bundle;
    await showChosen(bundle);
  } catch (error) {
    state.phase = 'start';
    const problems = error && error.all ? error.all : [error];
    const lines = problems.map((problem) => (problem && problem.kind
      ? problem.message : `The file could not be read: ${problem && problem.message || problem}`));
    const said = error && error.manifest && error.manifest.format === Bundle.MAGIC
      ? `The file says: ${Bundle.versionLine(error.manifest)}. ` : '';
    const detail = problems.map((problem) => problem && problem.detail).filter(Boolean).join('; ');
    show(lines, true, said + (detail ? `Details: ${detail}.` : ''));
    coin($('play-pick-button'));
  } finally {
    idle();
  }
}

async function showChosen(bundle) {
  $('play-name').textContent = bundle.file.name;
  $('play-what').textContent = Bundle.versionLine(bundle.manifest);
  $('play-size').textContent = size(bundle.file.size);
  $('play-keep').hidden = !(await roomToKeep(bundle.file.size));
  $('play-chosen').hidden = false;
  state.phase = 'chosen';
  coin($('play-start'));
  $('play-start').focus();
}

$('play-pick-button').addEventListener('click', async () => {
  if (typeof window.showOpenFilePicker !== 'function') {
    $('play-file').click();
    return;
  }
  let handle;
  try {
    [handle] = await window.showOpenFilePicker({
      id: 'k2c-browser-file',
      types: [{ description: 'K2C Port browser file', accept: { 'application/octet-stream': ['.k2cweb'] } }],
    });
  } catch (error) {
    if (error && error.name === 'AbortError') return;
    $('play-file').click();
    return;
  }
  const file = await handle.getFile();
  remember(handle, file.name);
  choose(file);
});

$('play-file').addEventListener('change', () => {
  const file = $('play-file').files[0];
  $('play-file').value = '';
  choose(file);
});

// The whole page takes a dropped file.
function holdsFiles(event) {
  return event.dataTransfer && Array.prototype.indexOf.call(event.dataTransfer.types || [], 'Files') >= 0;
}
document.addEventListener('dragover', (event) => {
  if (!holdsFiles(event) || state.phase === 'playing') return;
  event.preventDefault();
  event.dataTransfer.dropEffect = 'copy';
  document.body.dataset.dragging = '';
});
document.addEventListener('dragleave', (event) => {
  if (!event.relatedTarget) delete document.body.dataset.dragging;
});
document.addEventListener('drop', (event) => {
  delete document.body.dataset.dragging;
  if (!holdsFiles(event) || state.phase === 'playing') return;
  event.preventDefault();
  const file = event.dataTransfer.files[0];
  const item = Array.prototype.find.call(event.dataTransfer.items || [], (one) => one.kind === 'file');
  if (item && typeof item.getAsFileSystemHandle === 'function' && file) {
    item.getAsFileSystemHandle().then((handle) => {
      if (handle && handle.kind === 'file') remember(handle, file.name);
    }).catch(() => {});
  }
  choose(file);
});

// -- the last file, where the browser can remember it (File System Access) -------------------

function database() {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open('k2c-play', 1);
    request.onupgradeneeded = () => request.result.createObjectStore('handles');
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
}

async function store(action) {
  const db = await database();
  try {
    return await new Promise((resolve, reject) => {
      const transaction = db.transaction('handles', 'readwrite');
      const request = action(transaction.objectStore('handles'));
      transaction.oncomplete = () => resolve(request && request.result);
      transaction.onerror = () => reject(transaction.error);
    });
  } finally {
    db.close();
  }
}

function remember(handle, name) {
  store((handles) => handles.put({ handle, name }, 'last')).catch(() => {});
}

async function showLast() {
  if (typeof window.FileSystemFileHandle !== 'function' || !FileSystemFileHandle.prototype.queryPermission) return;
  let last = null;
  try {
    last = await store((handles) => handles.get('last'));
  } catch (error) {
    return;
  }
  if (!last || !last.handle) return;
  $('play-again-name').textContent = last.name;
  $('play-again').hidden = false;
  $('play-again-open').onclick = async () => {
    let permission = await last.handle.queryPermission({ mode: 'read' });
    if (permission !== 'granted') permission = await last.handle.requestPermission({ mode: 'read' });
    if (permission !== 'granted') {
      show(['The browser did not allow reading the file. Pick it again.'], true);
      return;
    }
    let file;
    try {
      file = await last.handle.getFile();
    } catch (error) {
      show(['The file is no longer where it was. Pick it again.'], true);
      store((handles) => handles.delete('last')).catch(() => {});
      $('play-again').hidden = true;
      return;
    }
    choose(file);
  };
}

// -- a copy kept in this site's storage (origin private file system) --------------------------

async function bundlesFolder(create = false) {
  if (!navigator.storage || typeof navigator.storage.getDirectory !== 'function') return null;
  const root = await navigator.storage.getDirectory();
  return root.getDirectoryHandle('bundles', { create });
}

async function keptRecord() {
  try {
    const folder = await bundlesFolder();
    if (!folder) return null;
    const marker = await folder.getFileHandle('kept.json');
    const record = JSON.parse(await (await marker.getFile()).text());
    const file = await (await folder.getFileHandle(record.name)).getFile();
    if (file.size !== record.bytes) return null;
    return { record, file };
  } catch (error) {
    return null;
  }
}

async function roomToKeep(bytes) {
  if (!navigator.storage || typeof navigator.storage.estimate !== 'function' || typeof Worker !== 'function' ||
      typeof navigator.storage.getDirectory !== 'function') return false;
  try {
    const kept = await keptRecord();
    if (kept && kept.record.bytes === bytes && kept.record.picked === (state.bundle && state.bundle.file.name)) return false;
    const { quota, usage } = await navigator.storage.estimate();
    return quota - usage >= bytes + MARGIN;
  } catch (error) {
    return false;
  }
}

async function showKept() {
  const kept = await keptRecord();
  $('play-kept').hidden = !kept;
  if (!kept) return;
  $('play-kept-line').textContent = kept.record.line;
  if (state.phase === 'start') coin($('play-kept-start'));
}

$('play-kept-start').addEventListener('click', async () => {
  const kept = await keptRecord();
  if (!kept) {
    show(['The kept file is gone: the browser may have cleared this site\'s data. Pick the browser file.'], true);
    showKept();
    return;
  }
  try {
    play(await Bundle.open(kept.file));
  } catch (error) {
    show([error.message || String(error)], true, error.detail ? `Details: ${error.detail}.` : '');
  }
});

const dialog = $('play-remove-dialog');
$('play-kept-remove').addEventListener('click', () => {
  dialog.showModal();
  $('play-remove-no').focus();
});
$('play-remove-no').addEventListener('click', () => dialog.close('keep'));
$('play-remove-yes').addEventListener('click', () => dialog.close('remove'));
dialog.addEventListener('close', async () => {
  $('play-kept-remove').focus();
  if (dialog.returnValue !== 'remove') return;
  dialog.returnValue = '';
  try {
    const folder = await bundlesFolder();
    const kept = await keptRecord();
    if (folder) {
      await folder.removeEntry('kept.json').catch(() => {});
      if (kept) await folder.removeEntry(kept.record.name);
    }
    show(['The kept file is removed. Your kingdoms stay.']);
  } catch (error) {
    show(['The kept file could not be removed.'], true, String(error && error.message || error));
  }
  await showKept();
  if (!$('play-kept').hidden) return;
  coin(state.phase === 'chosen' ? $('play-start') : $('play-pick-button'));
  status.focus();
});

// -- long jobs in a worker: keep, check ----------------------------------------------------------

function job(name, file, words) {
  return new Promise((resolve) => {
    const worker = new Worker('k2c-import.js');
    state.phase = 'working';
    $('play-chosen').hidden = true;
    worker.onmessage = (event) => {
      const data = event.data || {};
      if (data.type === 'progress') {
        progress(data.done, data.total, words[data.stage] || words.check);
        return;
      }
      worker.terminate();
      idle();
      state.phase = 'chosen';
      $('play-chosen').hidden = false;
      resolve(data);
    };
    worker.onerror = (event) => {
      worker.terminate();
      idle();
      state.phase = 'chosen';
      $('play-chosen').hidden = false;
      resolve({ type: 'failed', text: 'The job stopped with an error.', detail: event.message });
    };
    progress(0, 1, words.check);
    worker.postMessage({ job: name, file });
  });
}

$('play-check').addEventListener('click', async () => {
  if (!state.bundle) return;
  clear();
  const result = await job('check', state.bundle.file, { check: 'Checking the file' });
  if (result.type === 'failed') {
    show([result.text], true, result.detail ? `Details: ${result.detail}.` : '');
  } else if (result.wrong.length) {
    const count = result.wrong.length === 1 ? '1 part differs' : `${result.wrong.length} parts differ`;
    show([`The file is damaged: ${count} from what the patcher wrote. Copy it again, or make it again.`],
         true, `Details: ${result.wrong.slice(0, 5).join(', ')}.`);
  } else {
    show(['Every part of the file is as the patcher wrote it.']);
  }
  $('play-check').focus();
});

$('play-keep').addEventListener('click', async () => {
  if (!state.bundle) return;
  clear();
  const result = await job('keep', state.bundle.file, { copy: 'Copying to this computer', check: 'Checking the copy' });
  if (result.type === 'failed') {
    show([result.text], true, result.detail ? `Details: ${result.detail}.` : '');
    return;
  }
  if (navigator.storage && navigator.storage.persist) await navigator.storage.persist().catch(() => false);
  $('play-keep').hidden = true;
  await showKept();
  show(['The file is kept on this computer. Next time, play it from Kept on this computer.']);
  coin($('play-start'));
  $('play-start').focus();
});

// -- playing ---------------------------------------------------------------------------------------

const cloud = state.cloud = new Cloud(show);

function play(bundle) {
  if (state.stage) return;
  state.bundle = bundle;
  clear();
  // Settings for the tests reach the game page only on this machine, as the game page reads them.
  const stage = state.stage = new Stage(bundle, 'game/' + (LOOPBACK ? location.search : ''), {
    before: () => cloud.start(bundle),
    stored: () => cloud.stored(),
    state: (dataPath) => cloud.state(dataPath),
    unreadable: () => { if (state.phase === 'playing') stop([Bundle.LINES.unreadable], true); },
    downloaded: () => {},
  });
  const place = $('play-stage');
  place.prepend(stage.frame);
  place.hidden = false;
  document.body.dataset.playing = '';
  state.phase = 'playing';
}

function stop(lines, failed) {
  const place = $('play-stage');
  if (state.stage) state.stage.close();
  state.stage = null;
  cloud.end();
  place.hidden = true;
  delete document.body.dataset.playing;
  state.bundle = null;
  state.phase = 'start';
  $('play-chosen').hidden = true;
  show(lines, failed);
  coin($('play-pick-button'));
  status.focus();
}

document.addEventListener('visibilitychange', () => {
  if (document.visibilityState === 'hidden') cloud.hidden();
});

$('play-start').addEventListener('click', () => { if (state.bundle) play(state.bundle); });

// -- cloud saves (optional, docs/services/accounts.md) -----------------------------------------------

$('play-cloud-stop').addEventListener('click', async () => {
  await cloud.stop();
  $('play-cloud-use').focus();
});

cloud.wire();
cloud.find().then(() => cloud.link());

if (!blocked) {
  showKept();
  showLast();
}
