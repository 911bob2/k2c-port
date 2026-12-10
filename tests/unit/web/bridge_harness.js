// SPDX-License-Identifier: AGPL-3.0-or-later
// Runs port/web-shell/lib/k2c_bridge.jslib under Node without Emscripten or a page: the library object is
// evaluated with stand-ins for the runtime helpers it uses (strings, malloc, FS.syncfs, the
// function table), and its functions are called as the mod would. Prints "ok <name>" or
// "FAIL <name>: why" per test and a summary; exit code 1 on failure.
// Usage: node bridge_harness.js <path of k2c_bridge.jslib>
'use strict';
var fs = require('fs');

var source = fs.readFileSync(process.argv[2], 'utf8')
  .replace(/\{\{\{\s*makeDynCall\('vi',\s*'callback'\)\s*\}\}\}/g, 'getWasmTableEntry(callback)');

var passed = 0, failed = 0;
function test(name, body) {
  try {
    body();
    passed++;
    console.log('ok ' + name);
  } catch (error) {
    failed++;
    console.log('FAIL ' + name + ': ' + (error && error.message || error));
  }
}
function equal(expected, actual, what) {
  if (expected !== actual) throw new Error(what + ': expected <' + expected + '>, got <' + actual + '>');
}

// A fresh bridge with its own runtime stand-ins.
function bridge() {
  var lib = {};
  var heap = {}, next = 8;
  var env = {
    LibraryManager: { library: lib },
    mergeInto: function (target, object) { Object.assign(target, object); },
    Module: {},
    pendingSyncs: [],
    table: {},
    freed: [],
  };
  env.FS = { syncfs: function (populate, callback) { env.pendingSyncs.push(callback); } };
  env.lengthBytesUTF8 = function (text) { return Buffer.byteLength(text, 'utf8'); };
  env._malloc = function (size) { var pointer = next; next += size + 8; return pointer; };
  env.stringToUTF8 = function (text, pointer) { heap[pointer] = text; };
  env.UTF8ToString = function (pointer) { return pointer ? heap[pointer] : ''; };
  env.getWasmTableEntry = function (index) { return env.table[index]; };
  env.text = function (pointer) { return pointer === 0 ? null : heap[pointer]; };
  env.string = function (text) { var pointer = next; next += 8; heap[pointer] = text; return pointer; };

  // The library is evaluated in a scope that has the runtime names, as in the framework script.
  var factory = new Function('LibraryManager', 'mergeInto', 'Module', 'FS', 'lengthBytesUTF8', '_malloc',
                             'stringToUTF8', 'UTF8ToString', 'getWasmTableEntry',
                             source + '\nvar K2C = LibraryManager.library.$K2C;\n' +
                             'var out = {}; for (var key in LibraryManager.library) {\n' +
                             '  if (key.indexOf("__") < 0 && key[0] !== "$") out[key] = LibraryManager.library[key];\n' +
                             '}\nK2C.install(); out.K = K2C; return out;');
  var api = factory(env.LibraryManager, env.mergeInto, env.Module, env.FS, env.lengthBytesUTF8, env._malloc,
                    env.stringToUTF8, env.UTF8ToString, env.getWasmTableEntry);
  api.env = env;
  return api;
}

test('config values come back as strings, absent names as null', function () {
  var b = bridge();
  b.env.Module.k2cConfig = { K2C_TOUCH: '1', K2C_FPS: 30, K2C_EMPTY: null };
  equal('1', b.env.text(b.K2C_ConfigGet(b.env.string('K2C_TOUCH'))), 'string');
  equal('30', b.env.text(b.K2C_ConfigGet(b.env.string('K2C_FPS'))), 'number');
  equal(null, b.env.text(b.K2C_ConfigGet(b.env.string('K2C_EMPTY'))), 'null value');
  equal(null, b.env.text(b.K2C_ConfigGet(b.env.string('K2C_RELAY'))), 'absent');
  equal(null, b.env.text(b.K2C_ConfigGet(b.env.string('toString'))), 'inherited names are not config');
  delete b.env.Module.k2cConfig;
  equal(null, b.env.text(b.K2C_ConfigGet(b.env.string('K2C_TOUCH'))), 'no config');
});

test('page commands queue in order', function () {
  var b = bridge();
  equal('function', typeof b.env.Module.k2cPost, 'Module.k2cPost installed');
  equal(null, b.env.text(b.K2C_PageNext()), 'empty');
  b.env.Module.k2cPost('save');
  b.env.Module.k2cPost('state');
  equal('save', b.env.text(b.K2C_PageNext()), 'first');
  equal('state', b.env.text(b.K2C_PageNext()), 'second');
  equal(null, b.env.text(b.K2C_PageNext()), 'drained');
  for (var i = 0; i < 300; i++) b.env.Module.k2cPost('c' + i);
  equal('c44', b.env.text(b.K2C_PageNext()), 'only the last 256 are kept');
});

test('messages reach k2cOnMessage, and say when there is none', function () {
  var b = bridge();
  equal(0, b.K2C_PageSend(b.env.string('state {}')), 'no handler');
  var got = [];
  b.env.Module.k2cOnMessage = function (text) { got.push(text); };
  equal(1, b.K2C_PageSend(b.env.string('state {"where":"menu"}')), 'handler');
  equal('state {"where":"menu"}', got[0], 'text');
  b.env.Module.k2cOnMessage = function () { throw new Error('page bug'); };
  equal(1, b.K2C_PageSend(b.env.string('x')), 'a throwing handler does not reach the game');
});

test('syncs run one at a time and requests in between share the next one', function () {
  var b = bridge();
  var first = b.K2C_FsSync();
  equal(1, first, 'first ticket');
  equal(0, b.K2C_FsSyncStatus(first), 'running');
  equal(2, b.K2C_FsSync(), 'joins the next sync');
  equal(2, b.K2C_FsSync(), 'still the next sync');
  equal(1, b.env.pendingSyncs.length, 'one in flight');
  b.env.pendingSyncs.shift()(null);
  equal(1, b.K2C_FsSyncStatus(first), 'first done');
  equal(1, b.env.pendingSyncs.length, 'the next one started by itself');
  equal(0, b.K2C_FsSyncStatus(2), 'second running');
  b.env.pendingSyncs.shift()(new Error('QuotaExceededError'));
  equal(2, b.K2C_FsSyncStatus(2), 'second failed');
  equal('QuotaExceededError', b.env.text(b.K2C_FsSyncError()), 'error text');
  equal(0, b.env.pendingSyncs.length, 'idle');
  equal(-1, b.K2C_FsSyncStatus(9), 'unknown ticket');
  equal(-1, b.K2C_FsSyncStatus(0), 'no ticket');
});

test('the Unity data mount is synced when it is known', function () {
  var b = bridge();
  var synced = [];
  b.env.Module.__unityIdbfsMount = { mount: 'idbfs-mount' };
  global.IDBFS = { syncfs: function (mount, populate, callback) { synced.push([mount, populate]); callback(null); } };
  try {
    var ticket = b.K2C_FsSync();
    equal(1, b.K2C_FsSyncStatus(ticket), 'done');
    equal('idbfs-mount', synced[0][0], 'mount');
    equal(false, synced[0][1], 'persist, not populate');
    equal(0, b.env.pendingSyncs.length, 'FS.syncfs not used');
  } finally {
    delete global.IDBFS;
  }
});

test('page events call the game at once, then sync', function () {
  var b = bridge();
  var kinds = [];
  b.env.table[77] = function (kind) { kinds.push(kind); };
  b.K2C_SetPageEventCallback(77);
  b.K.hidden(2);
  equal('2', kinds.join(','), 'called');
  equal(1, b.K2C_PageHideCount(), 'counted');
  equal(1, b.env.pendingSyncs.length, 'sync started without a timer');
  b.K.shown();
  equal('2,4', kinds.join(','), 'visible again');
  b.env.table[77] = function () { throw new Error('game failed'); };
  b.K.hidden(1);
  equal(2, b.K2C_PageHideCount(), 'a failing game call does not stop the sync request');
});

// A stand-in of Emscripten's in-memory file system: just what K2C.freshen uses.
function memoryFs() {
  var nodes = {};
  var fsys = {
    nodes: nodes,
    dir: function (path) { nodes[path] = { mode: 'dir' }; },
    // A write as MEMFS does it: a new buffer, the time of the write (or the one given).
    write: function (path, text, time) {
      var node = nodes[path] || (nodes[path] = { mode: 'file' });
      node.contents = Buffer.from(text);
      node.usedBytes = node.contents.length;
      node.timestamp = time;
    },
    lookupPath: function (path) {
      if (!nodes[path]) throw new Error('ENOENT ' + path);
      return { node: nodes[path] };
    },
    isDir: function (mode) { return mode === 'dir'; },
    isFile: function (mode) { return mode === 'file'; },
    readdir: function (path) {
      var prefix = path + '/';
      return ['.', '..'].concat(Object.keys(nodes).filter(function (key) {
        return key.indexOf(prefix) === 0 && key.slice(prefix.length).indexOf('/') < 0;
      }).map(function (key) { return key.slice(prefix.length); }));
    },
    stat: function (path) { return { mtime: new Date(fsys.lookupPath(path).node.timestamp) }; },
    utime: function (path, atime, mtime) { fsys.lookupPath(path).node.timestamp = Math.max(atime, mtime); },
  };
  return fsys;
}

test('a file rewritten within the same second gets a newer time before it is stored', function () {
  var b = bridge();
  var memory = memoryFs();
  Object.assign(b.env.FS, memory);
  var mount = { mountpoint: '/idbfs' };
  memory.dir('/idbfs');
  memory.dir('/idbfs/abc');
  memory.dir('/idbfs/abc/Release');
  memory.write('/idbfs/abc/PlayerPrefs', 'prefs', 5000123);
  memory.write('/idbfs/abc/Release/global-v35', 'day 1', 7000000);   // File.Copy: whole seconds
  b.K.freshen(mount);
  equal(7000000, memory.nodes['/idbfs/abc/Release/global-v35'].timestamp, 'first sight: left as it is');
  equal(0, b.K.freshened, 'nothing changed yet');

  // The next save lands in the same second: same time, other contents.
  memory.write('/idbfs/abc/Release/global-v35', 'day 2', 7000000);
  var snapshot = b.K.freshen(mount);
  var time = memory.nodes['/idbfs/abc/Release/global-v35'].timestamp;
  if (!(time > 7000000)) throw new Error('rewritten file: expected a time after 7000000, got ' + time);
  equal(5000123, memory.nodes['/idbfs/abc/PlayerPrefs'].timestamp, 'unchanged file keeps its time');
  equal(1, b.K.freshened, 'one file freshened');
  equal(1, b.env.Module.k2cStorage().freshened, 'counted for the page');

  // Nothing written since: nothing to do.
  b.K.freshen(mount);
  equal(time, memory.nodes['/idbfs/abc/Release/global-v35'].timestamp, 'stable after the store');
  equal(1, b.K.freshened, 'still one');

  // A file replaced by a new node with an older time (copied over) is freshened as well.
  memory.nodes['/idbfs/abc/Release/global-v35'] = null;
  delete memory.nodes['/idbfs/abc/Release/global-v35'];
  memory.write('/idbfs/abc/Release/global-v35', 'day 3', 7000000);
  b.K.freshen(mount);
  if (!(memory.nodes['/idbfs/abc/Release/global-v35'].timestamp > time)) throw new Error('new node not freshened');
  equal(2, b.K.freshened, 'two');

  // A newer time by itself is enough: left alone.
  memory.write('/idbfs/abc/PlayerPrefs', 'prefs 2', 9000456);
  b.K.freshen(mount);
  equal(9000456, memory.nodes['/idbfs/abc/PlayerPrefs'].timestamp, 'moved forward by itself');
  equal(2, b.K.freshened, 'still two');
  equal('object', typeof snapshot, 'freshen tells what it saw');
});

test('after a failed store the next one compares with the last good one', function () {
  var b = bridge();
  var memory = memoryFs();
  Object.assign(b.env.FS, memory);
  var mount = { mountpoint: '/idbfs' };
  memory.dir('/idbfs');
  memory.write('/idbfs/save', 'a', 7000000);
  b.K.freshen(mount);
  memory.write('/idbfs/save', 'b', 7000000);
  var failed = b.K.freshen(mount);           // this store fails
  var bumped = memory.nodes['/idbfs/save'].timestamp;
  b.K.unfreshen(failed);
  memory.write('/idbfs/save', 'c', 7000000);  // written again in the same second as the good store
  b.K.freshen(mount);
  if (!(memory.nodes['/idbfs/save'].timestamp > 7000000)) throw new Error('not freshened after the failure');
  equal(2, b.K.freshened, 'freshened both times');
  equal('number', typeof bumped, 'time read');
});

test('stores asked for while the stored files load wait until the load is complete', function () {
  var b = bridge();
  var calls = [];
  global.IDBFS = { syncfs: function (mount, populate, callback) { calls.push({ populate: populate, done: callback }); } };
  try {
    b.env.Module.preRun.forEach(function (run) { run(); });   // the wrapper, as the engine installs it
    var mount = { mountpoint: '/idbfs' }, loaded = [], stored = [];
    IDBFS.syncfs(mount, true, function (error) { loaded.push(error); });
    equal(1, calls.length, 'the load started');
    IDBFS.syncfs(mount, false, function (error) { stored.push(error); });
    equal(1, calls.length, 'a store asked for during the load waits');
    equal(true, b.env.Module.k2cStorage().pending, 'pending while it waits');
    equal(1, b.env.Module.k2cStorage().held, 'counted');
    calls[0].done(null);
    equal(1, loaded.length, 'the load finished');
    equal(2, calls.length, 'the store runs once the load is complete');
    equal(false, calls[1].populate, 'as a store');
    calls[1].done(null);
    equal(1, stored.length, 'its caller is told');
    IDBFS.syncfs(mount, false, function () {});
    equal(3, calls.length, 'later stores run at once');
    equal(1, b.env.Module.k2cStorage().held, 'and are not counted as held');
  } finally {
    delete global.IDBFS;
  }
});

test('freshening a mount without the file system is a no-op', function () {
  var b = bridge();
  equal(null, b.K.freshen({ mountpoint: '/idbfs' }) || null, 'no FS.lookupPath');
  equal(undefined, b.K.freshen(null), 'no mount');
});

console.log('summary: ' + passed + ' passed, ' + failed + ' failed');
process.exit(failed === 0 ? 0 : 1);
