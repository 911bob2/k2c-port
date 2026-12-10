// SPDX-License-Identifier: AGPL-3.0-or-later
//
// The data pack as files in the engine's file system.
//
// This is a "pre-js" file: the linker puts it into the framework script, where it runs in the
// same scope as Emscripten's runtime (FS, MEMFS, HEAPU8, Module).
//
// The engine opens its data files (globalgamemanagers, level*, *.assets, *.resS, ...) with
// ordinary file calls. Unity's own loader would hold every byte of them in memory. Here each
// file is a node whose reads are answered from the pack: the page hands over the pack's index
// and its part files, still compressed, as Module.k2cPack (an object, or a promise of one,
// {index: <parsed JSON>, parts: [Uint8Array, ...]}), and a read decodes just the pieces it
// touches, straight into the engine's buffer where a piece is wanted whole. The format is
// described in k2c/webpack.py, which writes it.
//
// Reads are synchronous, so everything must be in memory before the engine starts: start-up
// waits for the promise (a run dependency). Without Module.k2cPack nothing is mounted; that is
// how a test build with a plain data file still starts.

// One LZ4 block (src[at..end)) decoded into dst[to..to+length). Throws on a damaged block
// instead of writing outside the target.
function k2cLz4Decode(src, at, end, dst, to, length) {
  var start = to, limit = to + length, token, count, value, from, step, done;
  while (at < end) {
    token = src[at++];
    count = token >> 4;
    if (count === 15) {
      do { value = src[at++]; count += value; } while (value === 255);
    }
    if (count) {
      if (at + count > end || to + count > limit) throw new Error('k2c pack: a piece is damaged (literals)');
      if (count < 16) {
        for (value = 0; value < count; value++) dst[to + value] = src[at + value];
      } else {
        dst.set(src.subarray(at, at + count), to);
      }
      at += count;
      to += count;
    }
    if (at >= end) break;                       // the last sequence of a block has no match
    from = to - (src[at] | src[at + 1] << 8);
    at += 2;
    count = (token & 15) + 4;
    if (count === 19) {
      do { value = src[at++]; count += value; } while (value === 255);
    }
    if (from < start || from === to || to + count > limit) throw new Error('k2c pack: a piece is damaged (match)');
    step = to - from;
    if (step >= count) {
      dst.copyWithin(to, from, from + count);
    } else {
      // The match runs into its own output: a pattern of `step` bytes repeated. Write one
      // period, then double what is there until the match is full (pixel art is full of these).
      dst.copyWithin(to, from, to);
      done = step;
      while (done < count) {
        value = Math.min(done, count - done);
        dst.copyWithin(to + done, to, to + value);
        done += value;
      }
    }
    to += count;
  }
  if (to !== limit) throw new Error('k2c pack: a piece decoded to the wrong length');
}

// Answers reads from a pack. `index` is the parsed index, `parts` the part files in order.
function k2cPackReader(index, parts) {
  var piece = index['piece'];
  var recent = [];                              // a few decoded pieces, for runs of small reads
  var stats = { reads: 0, bytes: 0, decoded: 0, mapped: 0 };

  function lengthOf(file, i) {
    return Math.min(piece, file['size'] - i * piece);
  }

  function expand(file, i, dst, to, length) {
    var part = parts[file['part'][i]], at = file['offset'][i], stored = file['stored'][i];
    if (!part || at + stored > part.length) throw new Error('k2c pack: a part file is missing or short');
    if (stored === length) dst.set(part.subarray(at, at + stored), to);
    else k2cLz4Decode(part, at, at + stored, dst, to, length);
    stats.decoded += length;
  }

  function whole(file, i) {
    for (var k = 0; k < recent.length; k++) {
      if (recent[k].file === file && recent[k].i === i) {
        var hit = recent[k];
        if (k) { recent.splice(k, 1); recent.unshift(hit); }
        return hit.data;
      }
    }
    var data = new Uint8Array(lengthOf(file, i));
    expand(file, i, data, 0, data.length);
    recent.unshift({ file: file, i: i, data: data });
    if (recent.length > 8) recent.pop();
    return data;
  }

  // The signature of an Emscripten stream read, with the pack's entry in place of the stream.
  function read(file, buffer, offset, length, position) {
    var size = file['size'];
    if (position >= size || length <= 0) return 0;
    var out = buffer instanceof Uint8Array ? buffer
      : new Uint8Array(buffer.buffer, buffer.byteOffset, buffer.byteLength);
    var end = Math.min(size, position + length), done = 0;
    while (position < end) {
      var i = Math.floor(position / piece), begin = position - i * piece, full = lengthOf(file, i);
      var take = Math.min(full - begin, end - position);
      if (begin === 0 && take === full) expand(file, i, out, offset + done, full);
      else out.set(whole(file, i).subarray(begin, begin + take), offset + done);
      position += take;
      done += take;
    }
    stats.reads++;
    stats.bytes += done;
    return done;
  }

  return { read: read, stats: stats };
}

// Creates one read-only file per pack entry under the file-system root.
function k2cMountPack(pack) {
  var reader = k2cPackReader(pack['index'], pack['parts']);
  var ops = Object.assign({}, MEMFS.stream_ops, {
    read: function (stream, buffer, offset, length, position) {
      return reader.read(stream.node.k2cFile, buffer, offset, length, position);
    },
    mmap: function (stream, length, position, prot, flags) {
      // A mapping is a copy in the engine's memory; counted, so a build that maps its data shows it.
      var ptr = mmapAlloc(length);
      if (!ptr) throw new FS.ErrnoError(48);
      reader.read(stream.node.k2cFile, HEAPU8, ptr, length, position);
      reader.stats.mapped += length;
      return { ptr: ptr, allocated: true };
    }
  });
  pack['index']['files'].forEach(function (entry) {
    var path = '/' + entry['path'], slash = path.lastIndexOf('/');
    if (slash > 0) FS.mkdirTree(path.substring(0, slash));
    var node = FS.create(path, 292);            // 0444
    node.usedBytes = entry['size'];             // what stat and seek-from-end report
    node.k2cFile = entry;
    node.stream_ops = ops;
  });
  Module['k2cPackStats'] = reader.stats;
}

if (!Module['preRun']) Module['preRun'] = [];
else if (typeof Module['preRun'] === 'function') Module['preRun'] = [Module['preRun']];
Module['preRun'].push(function () {
  // The page reads and writes the save files itself (export, import), so it needs the file system.
  Module['k2cFS'] = FS;
  Module['k2cHeapBytes'] = function () { return HEAPU8.length; };
  var pending = Module['k2cPack'];
  if (!pending) return;
  Module['addRunDependency']('k2c-pack');
  Promise.resolve(pending).then(function (pack) {
    k2cMountPack(pack);
    Module['removeRunDependency']('k2c-pack');
  }).catch(function (error) {
    var report = Module['k2cFail'] || function (text) { console.error(text); };
    report('k2c: the data pack could not be mounted: ' + (error && error.message || error));
  });
});
