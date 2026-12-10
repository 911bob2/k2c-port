// SPDX-License-Identifier: AGPL-3.0-or-later
// "Get the patcher": fills in each patcher's file, version, size and SHA-256 from release.json
// (docs/patchers/patcher-versions.md), so the page and the released file never disagree. The
// only request is that file, from this site. Without JavaScript, or when the file does not
// load, the page keeps its line that points to release.json.
import { https, say, size } from './site.js';

const notice = document.getElementById('release-notice');
const VERSION = /^v?[0-9A-Za-z.+-]{1,32}$/;
const SHA256 = /^[0-9a-f]{64}$/;
const FILE = /^[0-9A-Za-z._+-]{1,128}$/;

// One download's entry, or null when a member is missing or not what it should be.
function entry(release, kind) {
  const item = release && release.patcher && release.patcher[kind];
  if (!item || typeof item !== 'object') return null;
  const version = String(item.version || release.patcher.version || '');
  const ok = VERSION.test(version) && FILE.test(String(item.file || '')) && Number.isSafeInteger(item.bytes)
    && item.bytes > 0 && SHA256.test(String(item.sha256 || '')) && https(item.url);
  return ok ? { version, file: item.file, bytes: item.bytes, sha256: item.sha256, url: https(item.url) } : null;
}

function show(kind, item, offer) {
  document.getElementById(`${kind}-file`).textContent = item.file;
  document.getElementById(`${kind}-version`).textContent = item.version;
  document.getElementById(`${kind}-size`).textContent = size(item.bytes);
  document.getElementById(`${kind}-sha256`).textContent = item.sha256;
  document.getElementById(`${kind}-figures`).hidden = false;
  document.getElementById(`${kind}-none`).hidden = true;
  if (offer) {
    document.getElementById(`${kind}-link`).href = item.url;
    document.getElementById(`${kind}-actions`).hidden = false;
  }
}

// "Patch 0.1.0 for Kingdom Two Crowns 2.5.0." for each game version the file lists.
function patches(release) {
  const games = release && release.games && typeof release.games === 'object' ? release.games : {};
  const lines = Object.keys(games).filter((game) => VERSION.test(game) && games[game]
    && VERSION.test(String(games[game].patch || ''))).sort()
    .map((game) => `Patch ${games[game].patch} for Kingdom Two Crowns ${game}.`);
  if (!lines.length) return;
  const p = document.getElementById('patches');
  p.textContent = `Current: ${lines.join(' ')}`;
  p.hidden = false;
}

function draw(release) {
  const sample = release && release.sample === true;
  let missing = 0;
  for (const kind of ['android', 'pc']) {
    const item = entry(release, kind);
    if (item) show(kind, item, !sample);
    else missing += 1;
  }
  patches(release);
  if (sample) {
    say(notice, 'No patcher has been released yet. The figures below come from a sample file and are placeholders.');
  } else if (release && (release.experimental === true || release.prerelease === true)) {
    say(notice, 'Experimental: K2C Port is early and still changing, so expect rough edges. It is free software, and its source code is on GitHub.');
  } else if (missing) {
    say(notice, 'release.json does not list every patcher yet. What it lists is shown below.', true);
  }
}

fetch('release.json', { cache: 'no-cache', credentials: 'omit' })
  .then((response) => (response.ok ? response.json() : Promise.reject(new Error(String(response.status)))))
  .then(draw)
  .catch(() => say(notice, 'release.json did not load, so the version, size and SHA-256 are not shown. Reload the page.', true));
