// SPDX-License-Identifier: AGPL-3.0-or-later
//
// Runs port/web-shell/lib/k2c_fs.jspre under Node against a pack written by k2c/webpack.py:
//   node k2c_fs.test.js <k2c_fs.jspre> <pack index .json> <folder with the original files>
// Every file must read back identical, whole and in ranges, through the reader and through
// a mount on a small stand-in for Emscripten's file system. Prints one JSON line of numbers.
'use strict';
const fs = require('fs');
const path = require('path');
const zlib = require('zlib');
const assert = require('assert');

const [script, indexPath, sourceDir] = process.argv.slice(2);

// A stand-in for the parts of Emscripten the file touches.
const nodes = {};
const FS = {
  mkdirTree(dir) { nodes[dir] = { dir: true }; },
  create(file, mode) { return (nodes[file] = { mode, stream_ops: MEMFS.stream_ops }); },
  ErrnoError: class extends Error {},
};
const MEMFS = { stream_ops: { llseek() {}, read() { throw new Error('the plain reader was used'); } } };
const HEAPU8 = new Uint8Array(1 << 22);
let cursor = 1 << 16;
const mmapAlloc = (length) => { const at = cursor; cursor += length; return at; };
const dependencies = [];
const Module = {
  preRun: [],
  addRunDependency: (name) => dependencies.push('+' + name),
  removeRunDependency: (name) => dependencies.push('-' + name),
};
const load = new Function('Module', 'FS', 'MEMFS', 'HEAPU8', 'mmapAlloc',
  fs.readFileSync(script, 'utf8') + '\nreturn { k2cLz4Decode, k2cPackReader, k2cMountPack };');
const lib = load(Module, FS, MEMFS, HEAPU8, mmapAlloc);

const index = JSON.parse(fs.readFileSync(indexPath, 'utf8'));
const parts = index.parts.map((part) => {
  const plain = path.join(path.dirname(indexPath), part.name);
  const data = fs.existsSync(plain) ? fs.readFileSync(plain) : zlib.gunzipSync(fs.readFileSync(plain + '.gz'));
  assert.strictEqual(data.length, part.bytes, part.name);
  return new Uint8Array(data.buffer, data.byteOffset, data.length);
});

// 1. The reader, into a signed view at an offset (what Emscripten passes is HEAP8).
const reader = lib.k2cPackReader(index, parts);
let seed = 12345;
const random = (below) => { seed = (seed * 1103515245 + 12345) & 0x7fffffff; return seed % below; };
let checked = 0;
for (const entry of index.files) {
  const original = fs.readFileSync(path.join(sourceDir, entry.path.replace(/\//g, '_')));
  assert.strictEqual(entry.size, original.length, entry.path);
  const target = new Int8Array(entry.size + 64);
  assert.strictEqual(reader.read(entry, target, 32, entry.size + 100, 0), entry.size, entry.path);
  assert.ok(Buffer.from(target.buffer, 32, entry.size).equals(original), entry.path + ': whole file');
  assert.ok(target.subarray(0, 32).every((value) => value === 0), entry.path + ': nothing before the target');
  assert.ok(target.subarray(32 + entry.size).every((value) => value === 0), entry.path + ': nothing after it');
  for (let round = 0; round < 60 && entry.size; round++) {
    const position = random(entry.size), length = 1 + random(Math.min(entry.size, 3 * index.piece));
    const want = original.subarray(position, position + length);
    const got = new Uint8Array(length + 2);
    assert.strictEqual(reader.read(entry, got, 1, length, position), want.length);
    assert.ok(Buffer.from(got.buffer, 1, want.length).equals(want), `${entry.path}: ${length} bytes at ${position}`);
    checked++;
  }
  assert.strictEqual(reader.read(entry, new Uint8Array(4), 0, 4, entry.size), 0, 'a read at the end returns nothing');
}

// 2. The mount: a promise of the pack holds start-up until the files exist.
Module.k2cPack = Promise.resolve({ index, parts });
assert.strictEqual(Module.preRun.length, 1);
Module.preRun[0]();
assert.deepStrictEqual(dependencies, ['+k2c-pack']);
setImmediate(() => {
  assert.deepStrictEqual(dependencies, ['+k2c-pack', '-k2c-pack']);
  for (const entry of index.files) {
    const node = nodes['/' + entry.path];
    assert.ok(node, entry.path + ' is mounted');
    assert.strictEqual(node.usedBytes, entry.size);
    assert.strictEqual(node.mode, 0o444);
    const original = fs.readFileSync(path.join(sourceDir, entry.path.replace(/\//g, '_')));
    const length = Math.min(entry.size, 5000);
    const view = new Int8Array(HEAPU8.buffer);
    assert.strictEqual(node.stream_ops.read({ node }, view, 100, length, 0), length);
    assert.ok(Buffer.from(HEAPU8.buffer, 100, length).equals(original.subarray(0, length)), entry.path + ': mounted read');
    if (entry.size) {
      const mapped = node.stream_ops.mmap({ node }, length, 0, 1, 2);
      assert.ok(mapped.allocated && Buffer.from(HEAPU8.buffer, mapped.ptr, length).equals(original.subarray(0, length)));
    }
  }
  if (index.files.some((entry) => entry.path.includes('/'))) {
    assert.ok(Object.values(nodes).some((node) => node.dir), 'folders are created for nested paths');
  }
  assert.ok(Module.k2cPackStats.mapped > 0);

  // 3. A damaged piece is refused, not written past its target.
  const victim = index.files.find((entry) => entry.stored.some((stored, i) =>
    stored !== Math.min(index.piece, entry.size - i * index.piece)));
  if (victim) {
    const broken = parts.map((part) => part.slice());
    const i = victim.stored.findIndex((stored, n) => stored !== Math.min(index.piece, victim.size - n * index.piece));
    broken[victim.part[i]].fill(0xff, victim.offset[i], victim.offset[i] + victim.stored[i]);
    const guard = new Uint8Array(victim.size + 16);
    assert.throws(() => lib.k2cPackReader(index, broken).read(victim, guard, 0, victim.size, 0), /damaged|wrong length/);
    assert.ok(guard.subarray(victim.size).every((value) => value === 0), 'nothing written past the target');
  }

  // 4. Speed of a whole-file read, when the pack holds a file large enough to time (for the
  // record, not asserted).
  const report = { files: index.files.length, ranges: checked, mounted: Object.keys(nodes).length };
  const big = index.files.reduce((a, b) => (a.size > b.size ? a : b));
  if (big.size >= 8 << 20) {
    const target = new Uint8Array(big.size);
    const begin = process.hrtime.bigint();
    lib.k2cPackReader(index, parts).read(big, target, 0, big.size, 0);
    const seconds = Number(process.hrtime.bigint() - begin) / 1e9;
    report.decode_mib_per_second = Math.round(big.size / (1 << 20) / seconds);
    report.stored_ratio = +(big.stored.reduce((a, b) => a + b, 0) / big.size).toFixed(4);
  }
  console.log(JSON.stringify(report));
});
