// SPDX-License-Identifier: AGPL-3.0-or-later
//
// port/web-shell/lib/k2c_pad.jslib under Node with a stand-in navigator and Emscripten's heap:
//
//   node k2c_pad.test.js <k2c_pad.jslib> [<file holding k2c/webrun.py's GAMEPAD_STANDIN>]
//
// First against pads of its own (every rule of the comment block at the top of the library), then,
// with the second argument, against the browser tests' gamepad stand-in, read the way the game reads
// it. The last line printed is a JSON report.
'use strict';
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

// The linker's side: collect the library the file registers.
const library = {};
new Function('LibraryManager', 'mergeInto', fs.readFileSync(process.argv[2], 'utf8'))({ library }, (t, s) => Object.assign(t, s));

// Emscripten's side: the heap, a bump allocator and the string helpers the library uses.
const memory = new ArrayBuffer(1 << 20);
const HEAPU8 = new Uint8Array(memory);
const HEAPF32 = new Float32Array(memory);
let top = 16;
const _malloc = (size) => { const at = top; top += (size + 15) & ~15; return at; };
const lengthBytesUTF8 = (text) => Buffer.byteLength(text, 'utf8');
const stringToUTF8 = (text, at, max) => {
  const bytes = Buffer.from(text, 'utf8').subarray(0, max - 1);
  HEAPU8.set(bytes, at);
  HEAPU8[at + bytes.length] = 0;
};
const UTF8ToString = (at) => {
  let end = at;
  while (HEAPU8[end]) end++;
  return Buffer.from(HEAPU8.subarray(at, end)).toString('utf8');
};

// Each function has a signature and its dependencies exist (as the linker would insist).
const runtime = ['$lengthBytesUTF8', '$stringToUTF8', 'malloc'];
for (const name of Object.keys(library)) {
  if (!name.startsWith('K2C_Pad') || name.includes('__')) continue;
  assert.strictEqual(typeof library[name + '__sig'], 'string', name + ' has a signature');
  for (const dep of library[name + '__deps'] || []) assert.ok(dep in library || runtime.includes(dep), name + ': ' + dep);
}

// Link it: the functions see k2cPad, the heap, the helpers and a navigator by name.
const scope = { navigator: undefined };
function link() {
  const names = { k2cPad: null, HEAPF32, _malloc, lengthBytesUTF8, stringToUTF8, isFinite, Math, Number, String };
  const k2cPad = JSON.parse(JSON.stringify(Object.fromEntries(Object.entries(library.$k2cPad).filter(([, v]) => typeof v !== 'function'))));
  names.k2cPad = k2cPad;
  const params = [...Object.keys(names), 'scope'];
  const bind = (fn) => new Function(...params, 'with (scope) { return (' + fn.toString() + '); }')(...Object.values(names), scope);
  for (const [key, value] of Object.entries(library.$k2cPad)) if (typeof value === 'function') k2cPad[key] = bind(value);
  const pad = {};
  for (const [name, value] of Object.entries(library)) if (name.startsWith('K2C_Pad') && typeof value === 'function') pad[name.slice(7)] = bind(value);
  return pad;
}

const BUFFER = _malloc(4 * 64);
function read(pad, slot, capacity = 21) {
  HEAPF32.fill(-7, BUFFER >> 2, (BUFFER >> 2) + 32);
  const generation = pad.Read(slot, BUFFER, capacity);
  return { generation, values: Array.from(HEAPF32.subarray(BUFFER >> 2, (BUFFER >> 2) + 22)).map((v) => Math.round(v * 1000) / 1000) };
}
function info(pad, slot) {
  const at = pad.Info(slot);
  return at ? UTF8ToString(at) : null;
}
const button = (value, pressed) => ({ value, pressed: pressed === undefined ? value > 0.5 : pressed, touched: value > 0 });

// ---- pads of the test's own -----------------------------------------------------------------------
let pad = link();
assert.strictEqual(pad.Poll(), 0, 'no navigator: no pads');
scope.navigator = {};
assert.strictEqual(pad.Poll(), 0, 'no getGamepads: no pads');
scope.navigator = { getGamepads() { throw new Error('not allowed'); } };
assert.strictEqual(pad.Poll(), 0, 'a throwing getGamepads: no pads');

let pads = [null, null, null, null];
scope.navigator = { getGamepads: () => pads };
assert.strictEqual(pad.Poll(), 0);
assert.strictEqual(read(pad, 0).generation, 0, 'an empty slot');
assert.strictEqual(info(pad, 0), null);

const buttons = [];
for (let i = 0; i < 17; i++) buttons.push(button(0));
buttons[0] = button(1);
buttons[7] = button(0.3, false);       // a trigger part way: value, not pressed
buttons[9] = button(0, true);          // pressed with value 0 (some browsers): counts as 1
buttons[12] = { value: NaN, pressed: false };
pads[0] = { id: 'Xbox 360 Controller (XInput STANDARD GAMEPAD)', mapping: 'standard', connected: true,
            axes: [0.5, -2, NaN, 0.25], buttons };
assert.strictEqual(pad.Poll(), 1);
let first = read(pad, 0);
assert.ok(first.generation > 0, 'a pad has a generation');
assert.deepStrictEqual(first.values.slice(0, 4), [0.5, -1, 0, 0.25], 'axes clamped, NaN is 0');
assert.deepStrictEqual(first.values.slice(4, 21), [1, 0, 0, 0, 0, 0, 0, 0.3, 0, 1, 0, 0, 0, 0, 0, 0, 0], 'buttons');
assert.strictEqual(first.values[21], -7, 'nothing written past 21 values');
assert.strictEqual(info(pad, 0), 'standard|Xbox 360 Controller (XInput STANDARD GAMEPAD)');

assert.strictEqual(pad.Poll(), 1);
assert.strictEqual(read(pad, 0).generation, first.generation, 'the same pad keeps its generation');
const short = read(pad, 0, 3);
assert.deepStrictEqual(short.values.slice(0, 4), [0.5, -1, 0, -7], 'capacity respected');

// A pad with fewer axes and buttons than the standard layout, in slot 2, without the standard mapping.
pads[2] = { id: '1234-5678-Odd Pad', mapping: '', axes: [1], buttons: [1, 0.25] };
assert.strictEqual(pad.Poll(), 2);
const odd = read(pad, 2);
assert.deepStrictEqual(odd.values.slice(0, 7), [1, 0, 0, 0, 1, 0.25, 0], 'missing axes and buttons are 0; plain numbers as buttons');
assert.notStrictEqual(odd.generation, first.generation);
assert.strictEqual(info(pad, 2), '|1234-5678-Odd Pad', 'no standard mapping');

// connected: false counts as empty; out-of-range slots are empty.
pads[2] = { ...pads[2], connected: false };
assert.strictEqual(pad.Poll(), 1);
assert.strictEqual(read(pad, 2).generation, 0);
assert.strictEqual(read(pad, 7).generation, 0);
assert.strictEqual(read(pad, -1).generation, 0);
assert.strictEqual(info(pad, 9), null);

// Another pad in the same slot: a new generation. Gone and back: a new generation again.
pads[0] = { ...pads[0], id: 'DualSense Wireless Controller (STANDARD GAMEPAD Vendor: 054c Product: 0ce6)' };
pad.Poll();
const replaced = read(pad, 0).generation;
assert.ok(replaced > 0 && replaced !== first.generation, 'another id: another generation');
pads[0] = null;
pad.Poll();
assert.strictEqual(read(pad, 0).generation, 0);
pads[0] = { id: 'DualSense Wireless Controller (STANDARD GAMEPAD Vendor: 054c Product: 0ce6)', mapping: 'standard', axes: [], buttons: [] };
pad.Poll();
const back = read(pad, 0).generation;
assert.ok(back > 0 && back !== replaced, 'plugged in again: a new generation');

// A getGamepads that returns fewer than four entries (some browsers before a pad is used).
pads = [];
assert.strictEqual(pad.Poll(), 0);
const report = { ok: true, generations: [first.generation, odd.generation, replaced, back] };

// ---- the browser tests' stand-in (k2c/webrun.py GAMEPAD_STANDIN) ----------------------------------
if (process.argv[3]) {
  class Navigator {}
  const window = new EventTarget();
  const context = { window, Navigator, navigator: new Navigator(), Event, EventTarget, performance, Object, Math, Number, String, Date };
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(process.argv[3], 'utf8'), context);
  scope.navigator = context.navigator;
  pad = link();
  const standIn = window.__k2cPad;
  assert.strictEqual(pad.Poll(), 0, 'the stand-in before it is plugged in');
  standIn.connect();
  assert.strictEqual(pad.Poll(), 1);
  const plugged = read(pad, 0);
  assert.ok(plugged.generation > 0);
  assert.strictEqual(info(pad, 0), 'standard|Xbox 360 Controller (XInput STANDARD GAMEPAD)');
  standIn.set({ 0: 1 }, { 0: 1, 13: 1, 7: 0.3 });
  pad.Poll();
  const held = read(pad, 0);
  assert.deepStrictEqual(held.values.slice(0, 4), [1, 0, 0, 0], 'the left stick');
  assert.strictEqual(held.values[4 + 0], 1, 'A');
  assert.strictEqual(held.values[4 + 13], 1, 'd-pad down');
  assert.strictEqual(held.values[4 + 7], 0.3, 'the trigger part way');
  assert.strictEqual(held.generation, plugged.generation);
  standIn.disconnect();
  pad.Poll();
  assert.strictEqual(read(pad, 0).generation, 0, 'unplugged');
  standIn.connect('DualSense Wireless Controller (STANDARD GAMEPAD Vendor: 054c Product: 0ce6)');
  pad.Poll();
  const sony = read(pad, 0);
  assert.ok(sony.generation > 0 && sony.generation !== plugged.generation);
  assert.ok(info(pad, 0).endsWith('Vendor: 054c Product: 0ce6)'));
  report.stand_in = { polls: standIn.state().polls, events: standIn.state().events };
}

console.log(JSON.stringify(report));
