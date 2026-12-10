// SPDX-License-Identifier: AGPL-3.0-or-later
//
// The .k2csave archive in the page: reading, checking and writing (docs/port/saves.md).
//
// This is the third reader of the format, beside k2c/saves.py and the Android app's
// SaveArchive.java, and it applies the same rules: an archive is a file from a stranger and is
// refused unless everything about it is as the format says. It is tested against the Python
// reader on the crafted files the other two are tested on (tests/unit/test_web_archive_js.py).
// Where a rule could be read two ways this reader takes the stricter one. Two differences are
// known, both on files none of the writers produce: a save whose gzip stream has a second
// member or zero padding after it, and an archive in the zip64 form, are refused here and
// read by the Python tool.
//
// No dependencies: the browser's DecompressionStream does the inflating, the rest is here.
// Works under Node as well (the tests run it there).
(function (root) {
  'use strict';

  var FORMAT = 1, MANIFEST = 'k2c-save.json', FOLDER = 'Release', GLOBAL_NAME = 'global-v35';
  var VERSION_MEMBER = 'serializedSaveDataVersion';
  var MiB = 1024 * 1024;
  var LIMITS = {
    saveVersion: 16, files: 64, fileBytes: 16 * MiB, totalBytes: 64 * MiB, unpackedBytes: 128 * MiB,
    manifestBytes: 256 * 1024, archiveBytes: 68 * MiB, jsonDepth: 256,
  };
  var SAVE_NAME = /^(?:(?:demo-)?global-v[0-9]{1,4}|island-v[0-9]{1,4}-(?:c[0-9]{1,4}|ch[0-9]{1,6})-l[0-9]{1,4})$/;
  var WHOLE_NUMBER = /^-?(?:0|[1-9][0-9]*)$/;

  function refuse(message) {
    var error = new Error(message);
    error.name = 'SaveError';
    return error;
  }

  function isSaveName(name) { return typeof name === 'string' && SAVE_NAME.test(name); }

  // -- checksums ----------------------------------------------------------------------------

  var CRC_TABLE = (function () {
    var table = new Uint32Array(256);
    for (var n = 0; n < 256; n++) {
      var c = n;
      for (var k = 0; k < 8; k++) c = c & 1 ? 0xEDB88320 ^ (c >>> 1) : c >>> 1;
      table[n] = c;
    }
    return table;
  })();

  function crc32(bytes) {
    var crc = 0xFFFFFFFF;
    for (var i = 0; i < bytes.length; i++) crc = CRC_TABLE[(crc ^ bytes[i]) & 0xFF] ^ (crc >>> 8);
    return (crc ^ 0xFFFFFFFF) >>> 0;
  }

  var SHA_K = (function () {
    // The first 32 bits of the fractional parts of the cube roots of the first 64 primes.
    var k = new Uint32Array(64), count = 0;
    for (var candidate = 2; count < 64; candidate++) {
      var prime = true;
      for (var d = 2; d * d <= candidate; d++) if (candidate % d === 0) { prime = false; break; }
      if (prime) { var rootValue = Math.cbrt(candidate); k[count++] = Math.floor((rootValue - Math.floor(rootValue)) * 4294967296); }
    }
    return k;
  })();

  function sha256(bytes) {
    var h = new Uint32Array([0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19]);
    var length = bytes.length, padded = new Uint8Array(((length + 9 + 63) >> 6) << 6);
    padded.set(bytes);
    padded[length] = 0x80;
    var view = new DataView(padded.buffer);
    view.setUint32(padded.length - 8, Math.floor(length / 536870912));
    view.setUint32(padded.length - 4, (length * 8) >>> 0);
    var w = new Uint32Array(64);
    for (var block = 0; block < padded.length; block += 64) {
      for (var i = 0; i < 16; i++) w[i] = view.getUint32(block + i * 4);
      for (i = 16; i < 64; i++) {
        var x = w[i - 15], y = w[i - 2];
        var s0 = (x >>> 7 | x << 25) ^ (x >>> 18 | x << 14) ^ (x >>> 3);
        var s1 = (y >>> 17 | y << 15) ^ (y >>> 19 | y << 13) ^ (y >>> 10);
        w[i] = (w[i - 16] + s0 + w[i - 7] + s1) >>> 0;
      }
      var a = h[0], b = h[1], c = h[2], d = h[3], e = h[4], f = h[5], g = h[6], hh = h[7];
      for (i = 0; i < 64; i++) {
        var S1 = (e >>> 6 | e << 26) ^ (e >>> 11 | e << 21) ^ (e >>> 25 | e << 7);
        var t1 = (hh + S1 + ((e & f) ^ (~e & g)) + SHA_K[i] + w[i]) >>> 0;
        var S0 = (a >>> 2 | a << 30) ^ (a >>> 13 | a << 19) ^ (a >>> 22 | a << 10);
        var t2 = (S0 + ((a & b) ^ (a & c) ^ (b & c))) >>> 0;
        hh = g; g = f; f = e; e = (d + t1) >>> 0; d = c; c = b; b = a; a = (t1 + t2) >>> 0;
      }
      h[0] += a; h[1] += b; h[2] += c; h[3] += d; h[4] += e; h[5] += f; h[6] += g; h[7] += hh;
    }
    var hex = '';
    for (i = 0; i < 8; i++) hex += ('0000000' + h[i].toString(16)).slice(-8);
    return hex;
  }

  // -- inflating, with a bound on what comes out ----------------------------------------------

  // The gzip stream's content, at most `limit` bytes of it; null when there is more. Rejects on
  // a damaged stream (the browser checks the stream's own checksum and length).
  function gunzip(bytes, limit) {
    var reader = new Blob([bytes]).stream().pipeThrough(new DecompressionStream('gzip')).getReader();
    var chunks = [], total = 0;
    function next() {
      return reader.read().then(function (step) {
        if (step.done) {
          var out = new Uint8Array(total), at = 0;
          chunks.forEach(function (chunk) { out.set(chunk, at); at += chunk.length; });
          return out;
        }
        total += step.value.length;
        if (total > limit) {
          reader.cancel().catch(function () {});
          return null;
        }
        chunks.push(step.value);
        return next();
      });
    }
    return next();
  }

  // A zip entry's deflate data, read as a gzip stream: the same data between a gzip header and a
  // trailer made of the checksum and size the archive's directory gives. The browser then
  // checks both for us, and "gzip" is a format every browser with DecompressionStream has.
  function inflateEntry(data, crc, size) {
    var wrapped = new Uint8Array(10 + data.length + 8);
    wrapped.set([0x1f, 0x8b, 8, 0, 0, 0, 0, 0, 0, 0xff]);
    wrapped.set(data, 10);
    var view = new DataView(wrapped.buffer);
    view.setUint32(10 + data.length, crc, true);
    view.setUint32(14 + data.length, size >>> 0, true);
    return gunzip(wrapped, size);
  }

  // -- strict JSON ----------------------------------------------------------------------------

  function depthOf(value) {
    var deepest = 0, stack = [[value, 1]];
    while (stack.length) {
      var item = stack.pop(), node = item[0], level = item[1];
      if (node === null || typeof node !== 'object') continue;
      if (level > deepest) deepest = level;
      if (deepest > LIMITS.jsonDepth) return deepest;
      var children = Array.isArray(node) ? node : Object.keys(node).map(function (key) { return node[key]; });
      for (var i = 0; i < children.length; i++) stack.push([children[i], level + 1]);
    }
    return deepest;
  }

  // The members of the top-level object of JSON text that has already parsed, as [name, the
  // value exactly as written]. JSON.parse cannot tell 1 from 1.0, or that a name came twice.
  function topLevelMembers(text) {
    var at = 0, members = [];
    function space() { while (' \t\n\r'.indexOf(text[at]) >= 0 && at < text.length) at++; }
    function string() {
      var start = at++;
      while (text[at] !== '"') at += text[at] === '\\' ? 2 : 1;
      at++;
      return text.slice(start, at);
    }
    function value() {
      var start = at;
      if (text[at] === '"') {
        string();
      } else if (text[at] === '{' || text[at] === '[') {
        var open = 0;
        do {
          if (text[at] === '"') { string(); continue; }
          if (text[at] === '{' || text[at] === '[') open++;
          else if (text[at] === '}' || text[at] === ']') open--;
          at++;
        } while (open);
      } else {
        while (at < text.length && ',} \t\n\r'.indexOf(text[at]) < 0) at++;
      }
      return text.slice(start, at);
    }
    space();
    at++;                                         // the opening brace
    for (;;) {
      space();
      if (text[at] === '}') return members;
      var name = JSON.parse(string());
      space();
      at++;                                       // the colon
      space();
      members.push([name, value()]);
      space();
      if (text[at] === ',') at++;
    }
  }

  // Strict JSON as the other readers judge it: valid UTF-8 (a byte order mark is not JSON), no
  // NaN or Infinity (JSON.parse has none), nesting at most 256 deep. Returns {value, text}.
  function parseJson(bytes) {
    var text, value;
    try {
      text = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(bytes);
      value = JSON.parse(text);
    } catch (error) {
      throw refuse(error instanceof RangeError ? 'nested too deeply' : 'not JSON');
    }
    if (depthOf(value) > LIMITS.jsonDepth) throw refuse('nested too deeply');
    return { value: value, text: text };
  }

  function isObject(value) { return value !== null && typeof value === 'object' && !Array.isArray(value); }

  function lastWritten(members, name) {
    var found;
    members.forEach(function (member) { if (member[0] === name) found = member[1]; });
    return found;
  }

  // -- one save file ----------------------------------------------------------------------------

  // Checks one save file and describes it; rejects with the reason when the game could not load it.
  function inspectFile(name, raw) {
    return Promise.resolve().then(function () {
      if (!isSaveName(name)) throw refuse("'" + name + "' is not one of the game's save files");
      if (!raw.length) throw refuse(name + ' is empty');
      if (raw.length > LIMITS.fileBytes) throw refuse(name + ' is too large');
      var compressed = raw[0] === 0x1f && raw[1] === 0x8b;
      if (!compressed) return { body: raw, compressed: false };
      return gunzip(raw, LIMITS.unpackedBytes).then(function (body) {
        if (body === null) throw refuse(name + ' unpacks to more than ' + LIMITS.unpackedBytes / MiB + ' MiB');
        return { body: body, compressed: true };
      }, function () { throw refuse(name + ' is not a save file of this game (damaged)'); });
    }).then(function (unpacked) {
      var parsed;
      try {
        parsed = parseJson(unpacked.body);
      } catch (error) {
        throw refuse(name + ' is not a save file of this game (' + error.message + ')');
      }
      if (!isObject(parsed.value)) throw refuse(name + ' is not a save file of this game (not an object)');
      var members = topLevelMembers(parsed.text);
      if (members.filter(function (member) { return member[0] === VERSION_MEMBER; }).length > 1) {
        throw refuse(name + " is not a save file of this game (member '" + VERSION_MEMBER + "' appears twice)");
      }
      var described = { name: name, bytes: raw.length, sha256: sha256(raw), compressed: unpacked.compressed };
      if (name === GLOBAL_NAME) {
        var written = lastWritten(members, VERSION_MEMBER);
        if (written === undefined) written = '0';
        if (!WHOLE_NUMBER.test(written)) throw refuse(name + ' has no usable save version');
        if (BigInt(written) > BigInt(LIMITS.saveVersion)) {
          throw refuse(name + ' was written by a newer game version (save version ' + written +
                       ', this game reads up to ' + LIMITS.saveVersion + ')');
        }
        described.save_version = Number(written);
        described.campaigns = Array.isArray(parsed.value.campaigns) ? parsed.value.campaigns.length : 0;
      }
      return described;
    });
  }

  // `files` is a list of {name, data}. Resolves with the descriptions, sorted by name.
  function checkSet(files) {
    if (files.length > LIMITS.files) return Promise.reject(refuse('too many save files'));
    var sorted = files.slice().sort(function (a, b) { return a.name < b.name ? -1 : a.name > b.name ? 1 : 0; });
    var described = [];
    return sorted.reduce(function (before, file) {
      return before.then(function () { return inspectFile(file.name, file.data); })
                   .then(function (one) { described.push(one); });
    }, Promise.resolve()).then(function () {
      var total = files.reduce(function (sum, file) { return sum + file.data.length; }, 0);
      if (total > LIMITS.totalBytes) throw refuse('the saves are too large');
      if (!files.some(function (file) { return file.name === GLOBAL_NAME; })) {
        throw refuse('there is no ' + GLOBAL_NAME + ' among the saves; it is the file the game loads');
      }
      return described;
    });
  }

  // -- the zip container ----------------------------------------------------------------------

  function latin1(bytes) {
    var text = '';
    for (var i = 0; i < bytes.length; i++) text += String.fromCharCode(bytes[i]);
    return text;
  }

  // The archive's directory: a list of {name, method, flags, crc, packed, size, data()}.
  function directory(bytes) {
    var view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    var end = -1;
    for (var at = bytes.length - 22; at >= Math.max(0, bytes.length - 22 - 65535); at--) {
      if (view.getUint32(at, true) === 0x06054b50 && at + 22 + view.getUint16(at + 20, true) === bytes.length) { end = at; break; }
    }
    if (end < 0) throw refuse('not a save archive (no zip directory)');
    var count = view.getUint16(end + 10, true), size = view.getUint32(end + 12, true), start = view.getUint32(end + 16, true);
    if (view.getUint16(end + 4, true) || view.getUint16(end + 6, true) || view.getUint16(end + 8, true) !== count ||
        count === 0xFFFF || size === 0xFFFFFFFF || start === 0xFFFFFFFF || start + size !== end) {
      throw refuse('not a save archive (a zip form this format does not use)');
    }
    if (count > LIMITS.files + 1) throw refuse('the archive holds too many files');
    var entries = [];
    at = start;
    for (var i = 0; i < count; i++) {
      if (at + 46 > end || view.getUint32(at, true) !== 0x02014b50) throw refuse('not a save archive (damaged directory)');
      var nameLength = view.getUint16(at + 28, true);
      var next = at + 46 + nameLength + view.getUint16(at + 30, true) + view.getUint16(at + 32, true);
      if (next > end) throw refuse('not a save archive (damaged directory)');
      entries.push(entry(bytes, view, {
        nameBytes: bytes.subarray(at + 46, at + 46 + nameLength), flags: view.getUint16(at + 8, true),
        method: view.getUint16(at + 10, true), crc: view.getUint32(at + 16, true),
        packed: view.getUint32(at + 20, true), size: view.getUint32(at + 24, true), local: view.getUint32(at + 42, true),
      }, start));
      at = next;
    }
    if (at !== end) throw refuse('not a save archive (damaged directory)');
    return entries;
  }

  function entry(bytes, view, record, directoryStart) {
    record.name = latin1(record.nameBytes);
    // The entry's content, checked against the directory's checksum; at most `limit` bytes.
    record.data = function (limit) {
      if (record.size > limit) return Promise.reject(refuse(record.name + ' is too large'));
      if ((record.method !== 0 && record.method !== 8) || record.flags & 0x61) {
        return Promise.reject(refuse('not a save archive (an entry is packed in a way this format does not use)'));
      }
      var at = record.local;
      if (at + 30 > directoryStart || view.getUint32(at, true) !== 0x04034b50) {
        return Promise.reject(refuse('not a save archive (damaged entry)'));
      }
      var nameLength = view.getUint16(at + 26, true), from = at + 30 + nameLength + view.getUint16(at + 28, true);
      if (latin1(bytes.subarray(at + 30, at + 30 + nameLength)) !== record.name) {
        return Promise.reject(refuse('not a save archive (an entry is named differently in the directory)'));
      }
      if (from + record.packed > directoryStart) return Promise.reject(refuse('not a save archive (damaged entry)'));
      var packed = bytes.subarray(from, from + record.packed);
      if (record.method === 0) {
        if (record.packed !== record.size || crc32(packed) !== record.crc) {
          return Promise.reject(refuse('not a save archive (damaged entry)'));
        }
        return Promise.resolve(packed.slice());
      }
      return inflateEntry(packed, record.crc, record.size).then(function (data) {
        if (data === null || data.length !== record.size) throw refuse('not a save archive (damaged entry)');
        return data;
      }, function () { throw refuse('not a save archive (damaged entry)'); });
    };
    return record;
  }

  // Reads and checks an archive. Resolves with {manifest, files: [{name, data}]} (files sorted
  // by name) or rejects with the reason. Nothing is trusted: sizes are bounded before anything
  // is unpacked, the entries must be exactly the manifest's, every file is checked.
  function read(bytes) {
    return Promise.resolve().then(function () {
      if (bytes.length > LIMITS.archiveBytes) throw refuse('the file is too large to be a save archive');
      var byName = {}, names = [];
      directory(bytes).forEach(function (item) {
        if (Object.prototype.hasOwnProperty.call(byName, item.name)) throw refuse('the archive lists a file twice');
        byName[item.name] = item;
        names.push(item.name);
      });
      if (!Object.prototype.hasOwnProperty.call(byName, MANIFEST)) {
        throw refuse('the archive has no ' + MANIFEST + '; it was not written by this port');
      }
      return byName[MANIFEST].data(LIMITS.manifestBytes).then(function (raw) {
        var parsed;
        try {
          parsed = parseJson(raw);
        } catch (error) {
          throw refuse(MANIFEST + ' is not readable');
        }
        var manifest = parsed.value;
        if (!isObject(manifest)) throw refuse(MANIFEST + ' is not readable');
        var format = lastWritten(topLevelMembers(parsed.text), 'format');
        if (format === undefined || !WHOLE_NUMBER.test(format) || BigInt(format) !== BigInt(FORMAT)) {
          throw refuse('unsupported archive format (this page reads format ' + FORMAT + ')');
        }
        var listed = manifest.files;
        if (!Array.isArray(listed) || !listed.length) throw refuse(MANIFEST + ' lists no files');
        if (listed.length > LIMITS.files) throw refuse('the archive holds too many files');
        var expected = {};
        listed.forEach(function (item) {
          if (!isObject(item) || typeof item.name !== 'string' || typeof item.sha256 !== 'string') {
            throw refuse(MANIFEST + ' has a malformed file entry');
          }
          if (!isSaveName(item.name)) throw refuse("'" + item.name + "' is not one of the game's save files");
          if (Object.prototype.hasOwnProperty.call(expected, item.name)) throw refuse(MANIFEST + ' lists a file twice');
          expected[item.name] = item.sha256.toLowerCase();
        });
        var wanted = Object.keys(expected).sort();
        var present = names.filter(function (name) { return name !== MANIFEST; }).sort();
        if (present.length !== wanted.length || wanted.some(function (name, i) { return FOLDER + '/' + name !== present[i]; })) {
          throw refuse("the archive's contents do not match its manifest");
        }
        var declared = present.reduce(function (sum, name) { return sum + byName[name].size; }, 0);
        if (declared > LIMITS.totalBytes) throw refuse('the saves in the archive are too large');
        var files = [];
        return wanted.reduce(function (before, name) {
          return before.then(function () { return byName[FOLDER + '/' + name].data(LIMITS.fileBytes); }).then(function (data) {
            if (sha256(data) !== expected[name]) throw refuse(name + ' does not match its checksum; the archive is damaged');
            files.push({ name: name, data: data });
          });
        }, Promise.resolve()).then(function () {
          return checkSet(files);
        }).then(function () {
          return { manifest: manifest, files: files };
        });
      });
    });
  }

  // -- writing ---------------------------------------------------------------------------------

  function dosTime(date) {
    return {
      time: date.getUTCHours() << 11 | date.getUTCMinutes() << 5 | date.getUTCSeconds() >> 1,
      date: Math.max(0, date.getUTCFullYear() - 1980) << 9 | (date.getUTCMonth() + 1) << 5 | date.getUTCDate(),
    };
  }

  // Writes an archive holding `files` ([{name, data}]); the files are checked first, as when
  // reading. `details` gives origin, game_version, port_version and optionally created.
  // Resolves with the archive's bytes.
  function write(files, details) {
    return checkSet(files).then(function (described) {
      details = details || {};
      var now = new Date();
      var manifest = {
        format: FORMAT, origin: details.origin || 'web', game_version: details.game_version || '',
        port_version: details.port_version || '',
        created: details.created || now.toISOString().replace(/\.\d+Z$/, 'Z'),
        files: described.map(function (item) { return { name: item.name, bytes: item.bytes, sha256: item.sha256 }; }),
      };
      var byName = {};
      files.forEach(function (file) { byName[file.name] = file.data; });
      var entries = [{ name: MANIFEST, data: new TextEncoder().encode(JSON.stringify(manifest, null, 2) + '\n') }];
      described.forEach(function (item) { entries.push({ name: FOLDER + '/' + item.name, data: byName[item.name] }); });
      var stamp = dosTime(now), encoder = new TextEncoder();
      var size = 22;
      entries.forEach(function (item) {
        item.nameBytes = encoder.encode(item.name);
        item.crc = crc32(item.data);
        size += 30 + 46 + 2 * item.nameBytes.length + item.data.length;
      });
      var out = new Uint8Array(size), view = new DataView(out.buffer), at = 0;
      function header(item, central) {
        view.setUint32(at, central ? 0x02014b50 : 0x04034b50, true);
        at += 4;
        if (central) { view.setUint16(at, 20, true); at += 2; }
        view.setUint16(at, 20, true);                 // version needed
        view.setUint16(at + 2, 0, true);              // flags
        view.setUint16(at + 4, 0, true);              // stored: the saves are gzip already
        view.setUint16(at + 6, stamp.time, true);
        view.setUint16(at + 8, stamp.date, true);
        view.setUint32(at + 10, item.crc, true);
        view.setUint32(at + 14, item.data.length, true);
        view.setUint32(at + 18, item.data.length, true);
        view.setUint16(at + 22, item.nameBytes.length, true);
        at += 26;                                     // the extra field length stays zero
        if (central) { view.setUint32(at + 10, item.offset, true); at += 14; }   // after comment length, disk, attributes
        out.set(item.nameBytes, at);
        at += item.nameBytes.length;
      }
      entries.forEach(function (item) {
        item.offset = at;
        header(item, false);
        out.set(item.data, at);
        at += item.data.length;
      });
      var start = at;
      entries.forEach(function (item) { header(item, true); });
      view.setUint32(at, 0x06054b50, true);
      view.setUint16(at + 8, entries.length, true);
      view.setUint16(at + 10, entries.length, true);
      view.setUint32(at + 12, at - start, true);
      view.setUint32(at + 16, start, true);
      return out;
    });
  }

  var api = {
    read: read, write: write, inspectFile: inspectFile, isSaveName: isSaveName, sha256: sha256, crc32: crc32,
    LIMITS: LIMITS, MANIFEST: MANIFEST, FOLDER: FOLDER, GLOBAL_NAME: GLOBAL_NAME, EXTENSION: '.k2csave',
  };
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.K2CArchive = api;
})(typeof self !== 'undefined' ? self : this);
