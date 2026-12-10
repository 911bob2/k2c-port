// SPDX-License-Identifier: AGPL-3.0-or-later
//
// The gamepad stand-in of k2c/webrun.py (GAMEPAD_STANDIN) under Node, with just enough of a
// browser around it: a window that is an EventTarget, a Navigator class and a navigator.
// Usage: node k2c_gamepad.test.js <file holding the stand-in>; prints one JSON line of findings.
'use strict';
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const source = fs.readFileSync(process.argv[2], 'utf8');
class Navigator {}
const window = new EventTarget();
const context = { window, Navigator, navigator: new Navigator(), Event, EventTarget, performance, Object, Math, Number, String, Date };
vm.createContext(context);

// A listener registered before the stand-in is installed is not counted; one after is.
window.addEventListener('gamepadconnected', () => {});
vm.runInContext(source, context);
const events = [];
window.addEventListener('gamepadconnected', (event) => events.push(['connected', event.gamepad.id, event.gamepad.connected]));
window.addEventListener('gamepaddisconnected', (event) => events.push(['disconnected', event.gamepad.connected]));

const pad = window.__k2cPad;
// Arrays made inside the context have that realm's Array, so copy them for deepStrictEqual.
const read = () => Array.from(vm.runInContext('navigator.getGamepads()', context));
const plain = (value) => JSON.parse(JSON.stringify(value));

assert.deepStrictEqual(read(), [null, null, null, null], 'no pad before connect');
const connected = pad.connect();
assert.strictEqual(connected.connected, true);
assert.strictEqual(connected.listeners, 2, 'listeners counted from the install on (connected and disconnected)');
assert.deepStrictEqual(events, [['connected', 'Xbox 360 Controller (XInput STANDARD GAMEPAD)', true]]);

let first = read()[0];
assert.strictEqual(first.mapping, 'standard');
assert.strictEqual(first.index, 0);
assert.strictEqual(first.axes.length, 4);
assert.strictEqual(first.buttons.length, 17);
assert.ok(Object.isFrozen(first) && Object.isFrozen(first.axes) && Object.isFrozen(first.buttons), 'snapshots are read-only');
assert.ok(first.buttons.every((b) => b.pressed === false && b.value === 0));

const before = first.timestamp;
const set = pad.set({ 0: 1, 1: -3, 9: 1 }, { 13: 1, 7: 0.3, 0: true, 40: 1 });
assert.deepStrictEqual(plain(set.axes), [1, -1, 0, 0], 'clamped, unknown axes ignored');
assert.deepStrictEqual(plain(set.pressed), [0, 13], 'a trigger at 0.3 is touched, not pressed');
const now = read()[0];
assert.ok(now.timestamp >= before);
assert.strictEqual(now.buttons[7].value, 0.3);
assert.strictEqual(now.buttons[7].touched, true);
assert.strictEqual(now.buttons[7].pressed, false);
assert.strictEqual(first.axes[0], 0, 'an earlier snapshot does not change');

pad.set([0.5]);
assert.strictEqual(read()[0].axes[0], 0.5, 'an array works as index -> value');
const released = pad.release();
assert.deepStrictEqual(plain([released.axes, released.pressed]), [[0, 0, 0, 0], []]);
const polls = pad.state().polls;
assert.strictEqual(polls, 4, 'every getGamepads call so far is counted');

const gone = pad.disconnect();
assert.strictEqual(gone.connected, false);
assert.deepStrictEqual(events[1], ['disconnected', false]);
assert.strictEqual(read()[0], null);
assert.deepStrictEqual(plain(pad.state().events), ['gamepadconnected', 'gamepaddisconnected']);
pad.disconnect();
assert.strictEqual(pad.state().events.length, 2, 'a second disconnect announces nothing');

const again = pad.connect('Some Pad (STANDARD GAMEPAD Vendor: 1234 Product: 5678)');
assert.strictEqual(again.id, 'Some Pad (STANDARD GAMEPAD Vendor: 1234 Product: 5678)');
assert.deepStrictEqual(plain(again.axes), [0, 0, 0, 0], 'a pad plugged in again starts at rest');

// Installing twice keeps the first stand-in.
vm.runInContext(source, context);
assert.strictEqual(window.__k2cPad, pad);

console.log(JSON.stringify({ ok: true, polls, events: pad.state().events }));
