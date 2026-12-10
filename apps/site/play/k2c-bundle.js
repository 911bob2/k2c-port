// SPDX-License-Identifier: AGPL-3.0-or-later
//
// Reads a K2C browser file (docs/port/browser-bundle.md) without unpacking it: a zip of stored
// entries whose first entry, at offset 0, is the manifest k2c-bundle.json. Every entry is a range
// of the file, read with File.slice when it is needed; nothing is copied.
//
// A classic script, so that the play page (a <script> element) and its keep-and-check worker
// (importScripts) share it; it puts one object on the global scope, K2CBundle. Pure functions
// (findEnd, parseDirectory, parseRange, contentType, versionLine, ...) take bytes and numbers
// and are tested in tests/integration/test_web_bundle.py.
'use strict';
(function (scope) {
  var FORMAT = 1;                 // the bundle format this page reads ("bundle" in the manifest)
  var BUILD_FORMAT = 1;           // the k2c-build.json format the game page's loader reads
  var MAGIC = 'k2c-browser-bundle';
  var MANIFEST = 'k2c-bundle.json';
  var END_SIZE = 22, LOCAL_SIZE = 30, CENTRAL_SIZE = 46;
  var MAX_TAIL = END_SIZE + 0xFFFF;
  var MAX_DIRECTORY = 64 * 1024 * 1024;
  var MAX_MANIFEST = 16 * 1024 * 1024;

  // A problem with a picked file. kind: 'not-bundle', 'damaged', 'newer', 'older', 'unreadable'.
  function Problem(kind, text, detail) {
    var error = new Error(text);
    error.kind = kind;
    error.detail = detail || '';
    return error;
  }

  var LINES = {
    'not-bundle': 'This is not a K2C Port browser file. Pick the file that ends in .k2cweb.',
    damaged: 'The file is damaged. Copy it again from where the patcher saved it, or make it again.',
    newer: 'This browser file was made by a newer patcher than this page knows. Reload the page; if this stays, the site has not been updated yet.',
    older: 'This browser file is older than this page reads. Make a new one with the patcher.',
    unreadable: 'The browser file can no longer be read. Pick it again.',
  };

  function u16(view, at) { return view.getUint16(at, true); }
  function u32(view, at) { return view.getUint32(at, true); }
  function u64(view, at) {
    var low = view.getUint32(at, true), high = view.getUint32(at + 4, true);
    if (high >= 0x200000) throw Problem('damaged', LINES.damaged, 'a 64-bit field past 2^53');
    return high * 4294967296 + low;
  }
  function viewOf(bytes) { return new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength); }
  function text(bytes) { return new TextDecoder('utf-8').decode(bytes); }

  // -- pure parts ------------------------------------------------------------------------------

  // The end of central directory record in the last bytes of a file. tail: the bytes, tailAt: the
  // file offset of tail[0]. Returns {count, size, at, endAt, zip64}; null when there is none.
  function findEnd(tail, tailAt) {
    var view = viewOf(tail);
    for (var i = tail.length - END_SIZE; i >= 0; i--) {
      if (tail[i] !== 0x50 || tail[i + 1] !== 0x4b || tail[i + 2] !== 5 || tail[i + 3] !== 6) continue;
      if (i + END_SIZE + u16(view, i + 20) !== tail.length) continue;
      var end = { count: u16(view, i + 10), size: u32(view, i + 12), at: u32(view, i + 16), endAt: tailAt + i,
                  disk: u16(view, i + 4) };
      end.zip64 = end.count === 0xFFFF || end.size === 0xFFFFFFFF || end.at === 0xFFFFFFFF;
      return end;
    }
    return null;
  }

  // The Zip64 locator (20 bytes before the end record) -> where the Zip64 end record is.
  function parseLocator(bytes) {
    var view = viewOf(bytes);
    if (u32(view, 0) !== 0x07064b50) return null;
    return u64(view, 8);
  }

  // The Zip64 end record -> {count, size, at}.
  function parseEnd64(bytes) {
    var view = viewOf(bytes);
    if (bytes.length < 56 || u32(view, 0) !== 0x06064b50) return null;
    return { count: u64(view, 32), size: u64(view, 40), at: u64(view, 48) };
  }

  // Values a Zip64 extra field gives for the fields that hold 0xFFFFFFFF, in the order of `wanted`.
  function zip64Values(view, at, length, wanted) {
    var end = at + length, out = {};
    while (at + 4 <= end) {
      var kind = u16(view, at), size = u16(view, at + 2), pos = at + 4;
      if (kind === 1) {
        for (var i = 0; i < wanted.length; i++) {
          if (pos + 8 > at + 4 + size) throw Problem('damaged', LINES.damaged, 'a Zip64 field is too short');
          out[wanted[i]] = u64(view, pos);
          pos += 8;
        }
        return out;
      }
      at += 4 + size;
    }
    if (wanted.length) throw Problem('damaged', LINES.damaged, 'a Zip64 field is missing');
    return out;
  }

  function safeName(name) {
    if (!name || name[0] === '/' || name.indexOf('\\') >= 0 || name.indexOf(':') >= 0) return false;
    return name.split('/').every(function (part) { return part && part !== '.' && part !== '..'; });
  }

  // The central directory -> {names: [...], entries: {name: {offset, size, crc}}}. Refuses what a
  // browser file may not hold: compressed or encrypted entries, data descriptors, unsafe or
  // repeated names.
  function parseDirectory(bytes, count) {
    var view = viewOf(bytes), at = 0, names = [], entries = Object.create(null);
    for (var n = 0; n < count; n++) {
      if (at + CENTRAL_SIZE > bytes.length || u32(view, at) !== 0x02014b50) {
        throw Problem('damaged', LINES.damaged, 'the central directory is damaged at entry ' + n);
      }
      var flags = u16(view, at + 8), method = u16(view, at + 10), crc = u32(view, at + 16);
      var csize = u32(view, at + 20), usize = u32(view, at + 24);
      var nameLength = u16(view, at + 28), extraLength = u16(view, at + 30), commentLength = u16(view, at + 32);
      var offset = u32(view, at + 42);
      var name = text(bytes.subarray(at + CENTRAL_SIZE, at + CENTRAL_SIZE + nameLength));
      var wanted = [];
      if (usize === 0xFFFFFFFF) wanted.push('usize');
      if (csize === 0xFFFFFFFF) wanted.push('csize');
      if (offset === 0xFFFFFFFF) wanted.push('offset');
      var big = zip64Values(view, at + CENTRAL_SIZE + nameLength, extraLength, wanted);
      if ('usize' in big) usize = big.usize;
      if ('csize' in big) csize = big.csize;
      if ('offset' in big) offset = big.offset;
      if (method !== 0 || csize !== usize) throw Problem('damaged', LINES.damaged, name + ': compressed entry');
      if (flags & 0x9) throw Problem('damaged', LINES.damaged, name + ': encrypted or with a data descriptor');
      if (!safeName(name)) throw Problem('damaged', LINES.damaged, 'an unsafe name: ' + name);
      if (name in entries) throw Problem('damaged', LINES.damaged, name + ': twice in the directory');
      entries[name] = { offset: offset, size: usize, crc: crc };
      names.push(name);
      at += CENTRAL_SIZE + nameLength + extraLength + commentLength;
    }
    return { names: names, entries: entries };
  }

  // A local header's fixed part -> {nameLength, extraLength, crc, size, method, flags}.
  function parseLocal(bytes) {
    var view = viewOf(bytes);
    if (bytes.length < LOCAL_SIZE || u32(view, 0) !== 0x04034b50) return null;
    return { flags: u16(view, 6), method: u16(view, 8), crc: u32(view, 14), size: u32(view, 22),
             nameLength: u16(view, 26), extraLength: u16(view, 28) };
  }

  // The manifest's checks, as problems; [] when the page can play the file.
  function checkManifest(manifest) {
    if (!manifest || typeof manifest !== 'object' || manifest.format !== MAGIC) {
      return [Problem('not-bundle', LINES['not-bundle'], 'the first entry is not a K2C manifest')];
    }
    var problems = [];
    if (typeof manifest.bundle !== 'number' || manifest.bundle > FORMAT) {
      problems.push(Problem('newer', LINES.newer, 'bundle format ' + manifest.bundle + '; this page reads ' + FORMAT));
    } else if (manifest.bundle < FORMAT) {
      problems.push(Problem('older', LINES.older, 'bundle format ' + manifest.bundle + '; this page reads ' + FORMAT));
    }
    if (manifest.build_format !== BUILD_FORMAT) {
      var newer = typeof manifest.build_format === 'number' && manifest.build_format > BUILD_FORMAT;
      problems.push(Problem(newer ? 'newer' : 'older', newer ? LINES.newer : LINES.older,
                            'build format ' + manifest.build_format + '; this page plays ' + BUILD_FORMAT));
    }
    if (!Array.isArray(manifest.entries) || typeof manifest.file_bytes !== 'number') {
      problems.push(Problem('damaged', LINES.damaged, 'the manifest has no entry list or size'));
    }
    return problems;
  }

  // The manifest's entry list against the central directory.
  function compare(manifest, directory) {
    var problems = [];
    if (directory.names[0] !== MANIFEST || directory.entries[MANIFEST].offset !== 0) {
      problems.push('the first entry is not the manifest');
    }
    var listed = Object.create(null);
    manifest.entries.forEach(function (row) {
      listed[row.path] = true;
      var entry = directory.entries[row.path];
      if (!entry) problems.push(row.path + ' is missing');
      else if (entry.size !== row.bytes) problems.push(row.path + ' has ' + entry.size + ' bytes, not ' + row.bytes);
    });
    directory.names.forEach(function (name) {
      if (name !== MANIFEST && !listed[name]) problems.push(name + ' is not in the manifest');
    });
    return problems;
  }

  // Which entry answers a request for `path`: the file itself, or its .gz (decompressed on the way).
  function lookup(entries, path) {
    if (path in entries && path !== MANIFEST) return { name: path, gzip: false };
    if ((path + '.gz') in entries) return { name: path + '.gz', gzip: true };
    return null;
  }

  var TYPES = {
    wasm: 'application/wasm', js: 'text/javascript; charset=utf-8', json: 'application/json; charset=utf-8',
    ogg: 'audio/ogg', opus: 'audio/ogg', mp3: 'audio/mpeg', wav: 'audio/wav', m4a: 'audio/mp4',
    png: 'image/png', jpg: 'image/jpeg', jpeg: 'image/jpeg', txt: 'text/plain; charset=utf-8',
  };
  function contentType(path) {
    var match = /\.([a-z0-9]+)$/i.exec(path);
    return (match && TYPES[match[1].toLowerCase()]) || 'application/octet-stream';
  }

  // A Range header for a body of `size` bytes: null (send it all), 'unsatisfiable', or
  // {start, end} with end exclusive. One range only; several are answered with the whole body.
  function parseRange(header, size) {
    if (!header) return null;
    var match = /^\s*bytes\s*=\s*(\d*)\s*-\s*(\d*)\s*$/i.exec(header);
    if (!match || (match[1] === '' && match[2] === '')) return null;
    var start, end;
    if (match[1] === '') {
      var suffix = Number(match[2]);
      if (suffix === 0) return 'unsatisfiable';
      start = Math.max(0, size - suffix);
      end = size;
    } else {
      start = Number(match[1]);
      end = match[2] === '' ? size : Math.min(size, Number(match[2]) + 1);
      if (match[2] !== '' && Number(match[2]) < start) return null;
    }
    if (start >= size) return 'unsatisfiable';
    return { start: start, end: end };
  }

  function sizeText(bytes) {
    if (bytes >= 1e9) return (bytes / 1e9).toFixed(2) + ' GB';
    if (bytes >= 1e6) return (bytes / 1e6).toFixed(1) + ' MB';
    if (bytes >= 1e3) return Math.round(bytes / 1e3) + ' kB';
    return bytes + ' bytes';
  }

  function serverName(address) {
    try { return new URL(String(address)).host; } catch (error) { return ''; }
  }

  // "Kingdom Two Crowns 2.5.0, patch 0.1.0, protocol 1, server k2c.911bob.dev, 1.77 GB"
  function versionLine(manifest, size) {
    var words = ['Kingdom Two Crowns ' + (manifest.game_version || '?'), 'patch ' + (manifest.patch_version || '?')];
    if (manifest.protocol !== null && manifest.protocol !== undefined) words.push('protocol ' + manifest.protocol);
    var server = manifest.server ? serverName(manifest.server) : '';
    if (server) words.push('server ' + server);
    if (size) words.push(sizeText(size));
    return words.join(', ');
  }

  // CRC-32 (the zip one), for the manifest entry.
  var CRC_TABLE = null;
  function crc32(bytes, crc) {
    if (!CRC_TABLE) {
      CRC_TABLE = new Uint32Array(256);
      for (var n = 0; n < 256; n++) {
        var c = n;
        for (var k = 0; k < 8; k++) c = c & 1 ? 0xEDB88320 ^ (c >>> 1) : c >>> 1;
        CRC_TABLE[n] = c >>> 0;
      }
    }
    crc = (crc ^ 0xFFFFFFFF) >>> 0;
    for (var i = 0; i < bytes.length; i++) crc = CRC_TABLE[(crc ^ bytes[i]) & 0xFF] ^ (crc >>> 8);
    return (crc ^ 0xFFFFFFFF) >>> 0;
  }

  function hex(buffer) {
    return Array.prototype.map.call(new Uint8Array(buffer), function (b) { return (b < 16 ? '0' : '') + b.toString(16); }).join('');
  }

  // -- reading a file ----------------------------------------------------------------------------

  function read(file, start, end) {
    return file.slice(start, end).arrayBuffer().then(function (buffer) { return new Uint8Array(buffer); }, function (error) {
      throw Problem('unreadable', LINES.unreadable, String(error && error.message || error));
    });
  }

  // The manifest from the first bytes of the file.
  function readManifest(file) {
    return read(file, 0, Math.min(file.size, 4096)).then(function (head) {
      var local = parseLocal(head);
      if (!local) throw Problem('not-bundle', LINES['not-bundle'], 'the file does not start as a zip');
      var name = text(head.subarray(LOCAL_SIZE, LOCAL_SIZE + local.nameLength));
      if (name !== MANIFEST) throw Problem('not-bundle', LINES['not-bundle'], 'the first entry is ' + name);
      var at = LOCAL_SIZE + local.nameLength + local.extraLength, size = local.size;
      if (size === 0xFFFFFFFF) {
        size = zip64Values(viewOf(head), LOCAL_SIZE + local.nameLength, local.extraLength, ['usize']).usize;
      }
      if (size > MAX_MANIFEST) throw Problem('damaged', LINES.damaged, 'the manifest is too large');
      return read(file, at, at + size).then(function (data) {
        if (data.length !== size || crc32(data) !== local.crc) {
          throw Problem('damaged', LINES.damaged, 'the manifest is damaged');
        }
        try {
          return JSON.parse(text(data));
        } catch (error) {
          throw Problem('damaged', LINES.damaged, 'the manifest is not JSON');
        }
      });
    });
  }

  // The central directory from the end of the file.
  function readDirectory(file) {
    var tailAt = Math.max(0, file.size - MAX_TAIL);
    return read(file, tailAt, file.size).then(function (tail) {
      var end = findEnd(tail, tailAt);
      if (!end) throw Problem('damaged', LINES.damaged, 'the end of the zip is missing');
      if (end.disk !== 0) throw Problem('damaged', LINES.damaged, 'a zip split over several files');
      if (!end.zip64) return end;
      return read(file, end.endAt - 20, end.endAt).then(function (locator) {
        var at = parseLocator(locator);
        if (at === null) throw Problem('damaged', LINES.damaged, 'the Zip64 locator is missing');
        return read(file, at, at + 56).then(function (record) {
          var end64 = parseEnd64(record);
          if (!end64) throw Problem('damaged', LINES.damaged, 'the Zip64 end record is damaged');
          return end64;
        });
      });
    }).then(function (end) {
      if (end.size > MAX_DIRECTORY || end.at + end.size > file.size) {
        throw Problem('damaged', LINES.damaged, 'the central directory runs past the end of the file');
      }
      return read(file, end.at, end.at + end.size).then(function (bytes) { return parseDirectory(bytes, end.count); });
    });
  }

  // Opens a picked file: {file, manifest, entries, names}; rejects with a Problem whose .all holds
  // every problem found (the first is the one to say first).
  function open(file) {
    return readManifest(file).then(function (manifest) {
      var problems = checkManifest(manifest);
      if (problems.length && problems[0].kind === 'not-bundle') throw problems[0];
      if (manifest.file_bytes !== file.size && typeof manifest.file_bytes === 'number') {
        var short = file.size < manifest.file_bytes;
        problems.push(Problem('damaged', short
          ? 'The file is incomplete: it has ' + sizeText(file.size) + ' of ' + sizeText(manifest.file_bytes) + '. Copy it again.'
          : 'The file is larger than the patcher wrote it. Copy it again.', 'size ' + file.size + ', manifest ' + manifest.file_bytes));
      }
      if (problems.length) {
        problems[0].all = problems;
        problems[0].manifest = manifest;
        throw problems[0];
      }
      return readDirectory(file).then(function (directory) {
        var differences = compare(manifest, directory);
        if (differences.length) throw Problem('damaged', LINES.damaged, differences.slice(0, 5).join('; '));
        return { file: file, manifest: manifest, entries: directory.entries, names: directory.names };
      }, function (error) {
        error.manifest = manifest;
        throw error;
      });
    });
  }

  // Where an entry's bytes start, from its local header (cached on the bundle).
  function dataStart(bundle, name) {
    bundle.starts = bundle.starts || Object.create(null);
    if (name in bundle.starts) return Promise.resolve(bundle.starts[name]);
    var entry = bundle.entries[name];
    return read(bundle.file, entry.offset, entry.offset + LOCAL_SIZE).then(function (bytes) {
      var local = parseLocal(bytes);
      if (!local) throw Problem('damaged', LINES.damaged, name + ': the local header is damaged');
      var start = entry.offset + LOCAL_SIZE + local.nameLength + local.extraLength;
      if (start + entry.size > bundle.file.size) throw Problem('damaged', LINES.damaged, name + ': runs past the end');
      bundle.starts[name] = start;
      return start;
    });
  }

  scope.K2CBundle = {
    FORMAT: FORMAT, BUILD_FORMAT: BUILD_FORMAT, MAGIC: MAGIC, MANIFEST: MANIFEST, LINES: LINES,
    Problem: Problem, findEnd: findEnd, parseLocator: parseLocator, parseEnd64: parseEnd64,
    parseDirectory: parseDirectory, parseLocal: parseLocal, checkManifest: checkManifest, compare: compare,
    lookup: lookup, contentType: contentType, parseRange: parseRange, sizeText: sizeText, versionLine: versionLine,
    crc32: crc32, hex: hex, read: read, readManifest: readManifest, readDirectory: readDirectory, open: open,
    dataStart: dataStart,
  };
})(typeof self !== 'undefined' ? self : this);
