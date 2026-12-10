// SPDX-License-Identifier: AGPL-3.0-or-later
//
// Runs port/web-shell/lib/k2c_ws.jslib under Node (its global WebSocket stands in for the browser's)
// against a WebSocket server run by tests/unit/test_web_ws_js.py:
//
//   node k2c_ws.test.js <k2c_ws.jslib> <ws-url of the echo server> <ws-url nobody listens on>
//
// The server answers "echo:<text>" with <text>, "bin:<n>" with n binary bytes (byte i is
// (i * 7 + 3) & 255), a binary message with "got <length> <sum>" and the same bytes back,
// "close:<code>:<reason>" by closing with that code and reason, "flood:<count>:<size>" with
// count binary messages of size bytes. The last line printed is a JSON report.
'use strict';
const fs = require('fs');
const assert = require('assert');

// The linker's side: collect the library the file registers.
const library = {};
const LibraryManager = { library };
const mergeInto = (target, source) => Object.assign(target, source);
new Function('LibraryManager', 'mergeInto', fs.readFileSync(process.argv[2], 'utf8'))(LibraryManager, mergeInto);
const [, , , url, deadUrl] = process.argv;

// Emscripten's side: the heap, a bump allocator and the string helpers the library uses.
const HEAPU8 = new Uint8Array(8 << 20);
let top = 16;
const _malloc = (size) => { const at = top; top += (size + 15) & ~15; assert.ok(top <= HEAPU8.length, 'heap'); return at; };
const lengthBytesUTF8 = (text) => Buffer.byteLength(text, 'utf8');
const stringToUTF8 = (text, at, max) => {
  const bytes = Buffer.from(text, 'utf8').subarray(0, max - 1);
  HEAPU8.set(bytes, at);
  HEAPU8[at + bytes.length] = 0;
  return bytes.length;
};
const UTF8ToString = (at) => {
  let end = at;
  while (HEAPU8[end]) end++;
  return Buffer.from(HEAPU8.subarray(at, end)).toString('utf8');
};
const str = (text) => { const at = _malloc(lengthBytesUTF8(text) + 1); stringToUTF8(text, at, lengthBytesUTF8(text) + 1); return at; };

// Link the library the way the linker would: its functions see each other and the runtime by name.
for (const [name, value] of Object.entries(library)) {
  if (!name.startsWith('K2C_Ws') || name.includes('__')) continue;
  assert.strictEqual(typeof library[name + '__sig'], 'string', name + ' has a signature');
  for (const dep of library[name + '__deps'] || []) assert.ok(dep in library || dep === '$UTF8ToString', name + ': ' + dep);
}
const k2cWs = library.$k2cWs;
const scope = { k2cWs, HEAPU8, UTF8ToString, WebSocket, TextEncoder, console };
const bind = (fn) => new Function(...Object.keys(scope), 'return (' + fn.toString() + ');')(...Object.values(scope));
for (const key of Object.keys(k2cWs)) if (typeof k2cWs[key] === 'function') k2cWs[key] = bind(k2cWs[key]);
const ws = {};
for (const [name, value] of Object.entries(library)) {
  if (name.startsWith('K2C_Ws') && typeof value === 'function') ws[name.slice(6)] = bind(value);
}

// The C# side's view: poll, take into a buffer, decode.
const KIND = { 1: 'open', 2: 'text', 3: 'binary', 4: 'error', 5: 'close', 6: 'overflow' };
const buffer = _malloc(2 << 20);
function take(id) {
  const kind = ws.NextKind(id);
  if (kind <= 0) return null;
  const length = ws.NextLength(id), code = ws.NextCode(id);
  assert.strictEqual(ws.Take(id, buffer, length - 1 < 0 ? 0 : length - 1), length > 0 ? -2 : 0, 'a too small buffer is refused');
  if (length > 0) assert.strictEqual(ws.Take(id, buffer, 2 << 20), length);
  const data = Buffer.from(HEAPU8.subarray(buffer, buffer + length));
  return { kind: KIND[kind], data, text: data.toString('utf8'), code };
}
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
async function next(id, ms = 5000) {
  const end = Date.now() + ms;
  for (;;) {
    const event = take(id);
    if (event) return event;
    if (Date.now() > end) throw new Error('no event from socket ' + id + ' within ' + ms + ' ms');
    await sleep(2);
  }
}
const pattern = (n) => { const b = Buffer.alloc(n); for (let i = 0; i < n; i++) b[i] = (i * 7 + 3) & 255; return b; };
const sum = (b) => { let s = 0; for (const x of b) s = (s * 31 + x) >>> 0; return s; };
function sendBinary(id, bytes) {
  const at = _malloc(bytes.length);
  HEAPU8.set(bytes, at);
  const ok = ws.SendBinary(id, at, bytes.length);
  HEAPU8.fill(0xEE, at, at + bytes.length);   // the library must have copied them
  return ok;
}

async function main() {
  const report = {};

  // Text and binary both ways, a 1 MiB message each way, close started here.
  const a = ws.Open(str(url), 0);
  assert.ok(a > 0);
  assert.strictEqual(ws.State(a), 0, 'connecting');
  assert.strictEqual(ws.SendText(a, str('too early')), 0, 'nothing is sent before the socket is open');
  assert.strictEqual((await next(a)).kind, 'open');
  assert.strictEqual(ws.State(a), 1);
  assert.strictEqual(ws.SendText(a, str('echo:héllo wörld')), 1);
  let event = await next(a);
  assert.deepStrictEqual([event.kind, event.text], ['text', 'héllo wörld']);
  assert.strictEqual(ws.SendText(a, str('bin:1048576')), 1);
  event = await next(a);
  assert.strictEqual(event.kind, 'binary');
  assert.ok(event.data.equals(pattern(1048576)), '1 MiB from the server arrived intact');
  const mine = Buffer.alloc(1048576);
  for (let i = 0; i < mine.length; i++) mine[i] = (i * 13 + 1) & 255;
  assert.strictEqual(sendBinary(a, mine), 1);
  assert.ok(ws.BufferedAmount(a) >= 0);
  event = await next(a);
  assert.deepStrictEqual([event.kind, event.text], ['text', 'got 1048576 ' + sum(mine)]);
  event = await next(a);
  assert.ok(event.kind === 'binary' && event.data.equals(mine), '1 MiB echoed back intact');
  assert.strictEqual(sendBinary(a, Buffer.alloc(0)), 1);
  assert.strictEqual((await next(a)).text, 'got 0 0');
  assert.strictEqual((await next(a)).data.length, 0, 'an empty binary message');
  assert.strictEqual(ws.Close(a, 4001, str('bye from js')), 1);
  assert.strictEqual(ws.Close(a, 4001, str('again')), 0, 'one close');
  assert.strictEqual(ws.State(a), 2, 'closing');
  event = await next(a);
  assert.strictEqual(event.kind, 'close');
  assert.strictEqual(event.code, 4001, 'the server answered with the same code');
  assert.strictEqual(ws.State(a), -1, 'freed once the close event was taken');
  assert.strictEqual(ws.NextKind(a), -1);
  report.closeHere = event.code;

  // Close started by the server, with a code and a reason; a code the browser refuses here.
  const b = ws.Open(str(url), 0);
  assert.strictEqual((await next(b)).kind, 'open');
  ws.SendText(b, str('close:4321:server says bye'));
  event = await next(b);
  assert.deepStrictEqual([event.kind, event.code, event.text], ['close', 4321, 'server says bye']);
  assert.strictEqual(ws.State(b), -1);
  report.closeThere = [event.code, event.text];

  const c = ws.Open(str(url), 0);
  assert.strictEqual((await next(c)).kind, 'open');
  assert.strictEqual(ws.Close(c, 1002, str('not for browsers')), 1, 'a code browsers may not send still closes');
  event = await next(c);
  assert.strictEqual(event.kind, 'close');
  report.refusedCode = event.code;

  // Nobody listening: an error, then a close with 1006.
  const d = ws.Open(str(deadUrl), 0);
  const kinds = [];
  for (;;) {
    event = await next(d);
    kinds.push(event.kind);
    if (event.kind === 'close') break;
  }
  assert.deepStrictEqual(kinds, ['error', 'close']);
  assert.strictEqual(event.code, 1006);
  assert.strictEqual(ws.State(d), -1);

  // A URL the WebSocket constructor refuses: the same two events.
  const e = ws.Open(str('http//not a url'), 0);
  assert.strictEqual(ws.State(e), 3);
  assert.strictEqual((await next(e)).kind, 'error');
  event = await next(e);
  assert.deepStrictEqual([event.kind, event.code], ['close', 1006]);
  assert.ok(event.text.length > 0, 'the reason says why');

  // The queue bound: nobody takes anything while the server floods.
  const f = ws.Open(str(url), 100000);
  assert.strictEqual((await next(f)).kind, 'open');
  ws.SendText(f, str('flood:10:20000'));
  const until = Date.now() + 5000;
  while (ws.NextKind(f) !== -1 && Date.now() < until) {
    // wait for the close without taking anything (the queue is the bound under test)
    const queue = k2cWs.sockets[f] && k2cWs.sockets[f].queue;
    if (queue && queue.some((ev) => ev && ev.kind === 5)) break;
    await sleep(5);
  }
  assert.ok(ws.Queued(f) <= 100000, 'queued bytes stay within the bound: ' + ws.Queued(f));
  const flood = [];
  for (;;) {
    event = await next(f);
    flood.push(event.kind);
    if (event.kind === 'close') break;
  }
  assert.deepStrictEqual(flood, ['binary', 'binary', 'binary', 'binary', 'binary', 'overflow', 'close']);
  assert.strictEqual(event.code, 4009);
  report.flood = flood;

  // Free while open: the socket goes away at once, without a close event to take.
  const g = ws.Open(str(url), 0);
  assert.strictEqual((await next(g)).kind, 'open');
  ws.SendText(g, str('echo:x'));
  await sleep(50);
  ws.Free(g);
  assert.strictEqual(ws.State(g), -1);
  assert.strictEqual(ws.NextKind(g), -1);
  assert.strictEqual(Object.keys(k2cWs.sockets).length, 0, 'no socket left behind');
  assert.ok(g > f && f > e, 'ids are not reused');
  await sleep(200);

  report.ok = true;
  console.log(JSON.stringify(report));
}

main().then(() => process.exit(0), (error) => {
  console.error(error && error.stack || error);
  process.exit(1);
});
