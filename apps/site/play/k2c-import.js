// SPDX-License-Identifier: AGPL-3.0-or-later
//
// A dedicated worker of the play page for the two long jobs on a browser file:
//
//   {job: 'check', file}   read every entry and compare its SHA-256 with the manifest;
//   {job: 'keep', file}    copy the file into this site's private storage (the origin private
//                          file system, bundles/<name>), check the copy as above, then write
//                          bundles/kept.json, which marks the copy as complete. Older copies go.
//
// It posts {type: 'progress', done, total, stage} and ends with {type: 'done', ...} or
// {type: 'failed', kind, text, detail}. createSyncAccessHandle exists only in workers; it writes
// at an offset without holding the file in memory (8 MiB at a time).
'use strict';
importScripts('k2c-bundle.js');

var SLICE = 8 * 1024 * 1024;

function post(message) { self.postMessage(message); }

function failed(kind, text, detail) {
  post({ type: 'failed', kind: kind, text: text, detail: String(detail || '') });
}

// SHA-256 of every entry the manifest lists, read from `file`; the names that do not match.
function check(bundle, stage, base, total) {
  var rows = bundle.manifest.entries.slice().sort(function (a, b) {
    return bundle.entries[a.path].offset - bundle.entries[b.path].offset;
  });
  var wrong = [], done = 0, said = 0, index = 0;
  function next() {
    if (index >= rows.length) return Promise.resolve(wrong);
    var row = rows[index++];
    return K2CBundle.dataStart(bundle, row.path).then(function (start) {
      return K2CBundle.read(bundle.file, start, start + row.bytes);
    }).then(function (data) {
      return crypto.subtle.digest('SHA-256', data);
    }).then(function (digest) {
      if (K2CBundle.hex(digest) !== row.sha256) wrong.push(row.path);
      done += row.bytes;
      var now = Date.now();
      if (now - said > 200) {
        said = now;
        post({ type: 'progress', done: base + done, total: total, stage: stage });
      }
      return next();
    });
  }
  return next();
}

function opened(file) {
  return K2CBundle.open(file);
}

function runCheck(file) {
  return opened(file).then(function (bundle) {
    var total = bundle.manifest.entries.reduce(function (sum, row) { return sum + row.bytes; }, 0);
    return check(bundle, 'check', 0, total);
  }).then(function (wrong) {
    post({ type: 'done', job: 'check', wrong: wrong });
  });
}

function storageName(manifest) {
  var line = [manifest.game_version, manifest.patch_version, manifest.file_bytes].join('-');
  return 'kingdom-' + line.replace(/[^0-9A-Za-z.-]/g, '_') + '.k2cweb';
}

function runKeep(file) {
  var bundle, folder, name, handle, access;
  return opened(file).then(function (opened) {
    bundle = opened;
    name = storageName(bundle.manifest);
    return navigator.storage.getDirectory();
  }).then(function (root) {
    return root.getDirectoryHandle('bundles', { create: true });
  }).then(function (dir) {
    folder = dir;
    // A copy that was never finished (no kept.json names it) is removed first.
    return folder.removeEntry(name).catch(function () {});
  }).then(function () {
    return folder.getFileHandle(name, { create: true });
  }).then(function (fileHandle) {
    handle = fileHandle;
    return handle.createSyncAccessHandle();
  }).then(function (syncHandle) {
    access = syncHandle;
    access.truncate(0);
    var total = file.size * 2, at = 0;
    function copy() {
      if (at >= file.size) return Promise.resolve();
      var end = Math.min(file.size, at + SLICE);
      return K2CBundle.read(file, at, end).then(function (data) {
        var written = access.write(data, { at: at });
        if (written !== data.length) throw new Error('wrote ' + written + ' of ' + data.length + ' bytes');
        at = end;
        post({ type: 'progress', done: at, total: total, stage: 'copy' });
        return copy();
      });
    }
    return copy().then(function () {
      access.flush();
      access.close();
      access = null;
      return handle.getFile();
    });
  }).then(function (copied) {
    return opened(copied).then(function (kept) {
      return check(kept, 'check', file.size, file.size * 2);
    });
  }).then(function (wrong) {
    if (wrong.length) {
      return folder.removeEntry(name).then(function () {
        failed('damaged', 'The copy does not match the file. Nothing was kept.', wrong.slice(0, 5).join(', '));
      });
    }
    return folder.getFileHandle('kept.json', { create: true }).then(function (marker) {
      return marker.createSyncAccessHandle();
    }).then(function (markerAccess) {
      var record = { name: name, bytes: file.size, picked: file.name,
                     line: K2CBundle.versionLine(bundle.manifest, file.size), kept: Date.now() };
      var data = new TextEncoder().encode(JSON.stringify(record));
      markerAccess.truncate(0);
      markerAccess.write(data, { at: 0 });
      markerAccess.flush();
      markerAccess.close();
      return removeOthers(folder, name).then(function () {
        post({ type: 'done', job: 'keep', record: record });
      });
    });
  }).catch(function (error) {
    if (access) {
      try { access.close(); } catch (ignored) { /* closed already */ }
    }
    var quota = error && error.name === 'QuotaExceededError';
    var cleanup = folder && name ? folder.removeEntry(name).catch(function () {}) : Promise.resolve();
    return cleanup.then(function () { throw quota ? Object.assign(error, { kind: 'quota' }) : error; });
  });
}

function removeOthers(folder, keep) {
  var names = [];
  var iterator = folder.keys();
  function next() {
    return iterator.next().then(function (step) {
      if (step.done) return;
      if (step.value !== keep && step.value !== 'kept.json') names.push(step.value);
      return next();
    });
  }
  return next().then(function () {
    return Promise.all(names.map(function (other) { return folder.removeEntry(other).catch(function () {}); }));
  });
}

self.onmessage = function (event) {
  var data = event.data || {};
  var job = data.job === 'keep' ? runKeep(data.file) : runCheck(data.file);
  job.catch(function (error) {
    if (error && error.kind === 'quota') {
      failed('quota', 'There is not enough room to keep the file on this computer.', error.message);
    } else if (error && error.kind) {
      failed(error.kind, error.message, error.detail);
    } else {
      failed('other', 'The file could not be kept on this computer.', error && error.message || error);
    }
  });
};
