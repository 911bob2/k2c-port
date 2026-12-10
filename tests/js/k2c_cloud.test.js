// SPDX-License-Identifier: AGPL-3.0-or-later
//
// port/web-shell/page/k2c-cloud.js under Node: the sync rule of docs/services/accounts.md ("Cloud
// saves") against a stand-in of the server's save API that takes a Play host's saves token (without
// a cookie) or the site's session (the cookie, without a token), applies the API's preconditions and
// checks uploads with the page's own archive reader.
//   node k2c_cloud.test.js            runs the scenarios; the last line is {"passed": N, "md5": {...}}
// The md5 values are compared with Python's hashlib by tests/unit/test_web_cloud_js.py.
'use strict';
const assert = require('assert');
const path = require('path');
const zlib = require('zlib');
const PAGE = path.resolve(__dirname, '..', '..', 'port', 'web-shell', 'page');
const archive = require(path.join(PAGE, 'k2c-archive.js'));
const cloud = require(path.join(PAGE, 'k2c-cloud.js'));
const TOKEN = 'A'.repeat(43);

const bytes = (text) => new Uint8Array(Buffer.from(text, 'utf8'));

// A save set the archive accepts: the global save (gzip JSON) with one played campaign.
function saveSet(day, marker, extra) {
  const global = { serializedSaveDataVersion: 16, marker, campaigns: [
    { _islands: [{}], totalGameDays: day + 5, currentReign: { daysSurvived: day - 1 }, currentLand: 2,
      shownOracleHints: extra && extra.cheated ? ['k2c.cheated'] : [] },
    { _islands: [], totalGameDays: 0 },
  ] };
  const files = [{ name: 'global-v35', data: new Uint8Array(zlib.gzipSync(Buffer.from(JSON.stringify(global)))) }];
  files.push({ name: 'island-v35-c0-l2', data: new Uint8Array(zlib.gzipSync(Buffer.from('{"day":' + day + '}'))) });
  return files;
}

function sameFiles(a, b) {
  const key = (files) => files.map((f) => f.name + ':' + archive.sha256(f.data)).sort().join(',');
  return key(a) === key(b);
}

// -- the stand-in API ------------------------------------------------------------------------------

class StandIn {
  constructor(account) {
    this.account = account || 'Tester';
    this.current = null;            // {revision, created, label, summary, archive bytes, files}
    this.next = 1;
    this.forced = [];               // [{when: 'PUT /saves/current', status, headers, body}]
    this.requests = [];
    this.beforePut = null;          // runs once just before a PUT is judged (someone syncs first)
    this.session = true;            // the browser holds a live session cookie
  }

  // Puts a save in the cloud as another device would.
  async upload(files, label) {
    const data = await archive.write(files, { origin: 'android', game_version: '2.4.7' });
    this.current = { revision: this.next++, created: '2026-12-05T20:00:00Z', label: label || 'device: Pixel 8',
                     summary: cloud.summaryOf({ campaigns: [{ _islands: [{}], currentReign: { daysSurvived: 29 }, currentLand: 1 }] }),
                     data, files };
    return this.current.revision;
  }

  view() {
    const c = this.current;
    return c && { revision: c.revision, created: c.created, label: c.label, bytes: c.data.length,
                  sha256: archive.sha256(c.data), summary: c.summary };
  }

  json(status, body, headers) {
    return new Response(JSON.stringify(body), { status, headers: Object.assign({ 'Content-Type': 'application/json; charset=utf-8' }, headers || {}) });
  }

  error(status, code, message, headers) { return this.json(status, { error: code, message }, headers); }

  async fetch(url, init) {
    const method = init.method || 'GET';
    const route = method + ' ' + url.replace(/^\/api\/v1/, '');
    const headers = init.headers || {};
    this.requests.push({ route, headers: Object.assign({}, headers), bytes: init.body && init.body.length, keepalive: !!init.keepalive });
    // A token goes without the cookie; without a token, the session cookie (sent by the browser).
    if (headers.Authorization !== undefined) {
      if (init.credentials !== 'omit') return this.error(400, 'cookie_sent', 'a token goes without the cookie');
      if (headers.Authorization !== 'Bearer ' + TOKEN) return this.error(401, 'unauthorized', 'this device is not linked (any more)');
    } else {
      if (init.credentials !== 'same-origin') return this.error(401, 'unauthorized', 'sign in first');
      if (!this.session) return this.error(401, 'unauthorized', 'the session has ended; sign in again');
    }
    const forced = this.forced.findIndex((f) => f.when === route);
    if (forced >= 0) {
      const f = this.forced.splice(forced, 1)[0];
      if (f.status === 0) throw new TypeError('Failed to fetch');
      return this.json(f.status, f.body || { error: 'forced', message: '' }, f.headers);
    }
    if (route === 'GET /me') return this.json(200, { account: this.account, role: 'external-user', device: { id: 1, name: 'Chrome on Windows' } });
    if (route === 'GET /saves') {
      return this.json(200, { current: this.view(), revisions: this.current ? [this.view()] : [] },
                       this.current ? { ETag: '"' + this.current.revision + '"' } : {});
    }
    if (route === 'GET /saves/current') {
      if (!this.current) return this.error(404, 'not_found', 'there is no save');
      return new Response(this.current.data, { status: 200, headers: {
        'Content-Type': 'application/zip', ETag: '"' + this.current.revision + '"', 'K2C-Revision': String(this.current.revision),
        'K2C-SHA256': archive.sha256(this.current.data) } });
    }
    if (route === 'PUT /saves/current') {
      if (headers['Content-Type'] !== 'application/octet-stream') return this.error(415, 'unsupported_media_type', '');
      const match = headers['If-Match'], none = headers['If-None-Match'];
      if (match === undefined && none === undefined) return this.error(428, 'precondition_required', 'no precondition');
      if (match !== undefined && none !== undefined) return this.error(400, 'bad_precondition', 'both');
      if (this.beforePut) { const run = this.beforePut; this.beforePut = null; await run(); }
      const ok = match !== undefined ? this.current && match === '"' + this.current.revision + '"' : none === '*' && !this.current;
      if (!ok) return this.json(412, { error: 'precondition_failed', message: 'the cloud changed', current: this.view() });
      let read;
      try {
        read = await archive.read(new Uint8Array(init.body));
      } catch (error) {
        return this.error(422, 'invalid_archive', error.message);
      }
      let summary = null;
      if (headers['K2C-Save-Summary']) {
        summary = JSON.parse(Buffer.from(headers['K2C-Save-Summary'], 'base64url').toString('utf8'));
      }
      this.current = { revision: this.next++, created: new Date().toISOString(), label: 'browser: Chrome on Windows',
                       summary, data: new Uint8Array(init.body), files: read.files };
      return this.json(201, this.view(), { ETag: '"' + this.current.revision + '"' });
    }
    return this.error(404, 'not_found', 'unknown path');
  }

  count(route) { return this.requests.filter((r) => r.route === route).length; }
  last(route) { return this.requests.filter((r) => r.route === route).pop(); }
}

// -- the page's side ---------------------------------------------------------------------------------

function browser(server, options) {
  options = options || {};
  const env = {
    server,
    record: options.record === undefined ? null : options.record,
    files: options.files || null,
    backup: null,
    answers: (options.answers || []).slice(),
    asked: [],
    notices: [],
    waits: [],
    timers: [],
    clock: 1000000,
    isHidden: false,
    paceSeconds: options.pace,
  };
  env.token = options.token === undefined ? TOKEN : options.token;
  env.sync = new cloud.Sync({
    fetch: (url, init) => server.fetch(url, init),
    token: () => env.token,
    forget: () => { env.token = null; },
    load: () => (env.record ? JSON.parse(JSON.stringify(env.record)) : null),
    save: (record) => { env.record = JSON.parse(JSON.stringify(record)); },
    local: {
      read: async () => (env.files ? { files: env.files.map((f) => ({ name: f.name, data: f.data })), time: new Date('2026-12-05T21:40:00') } : null),
      replace: async (files) => {
        if (env.files && env.files.some((f) => f.name === 'global-v35')) env.backup = env.files;
        env.files = files.length ? files.map((f) => ({ name: f.name, data: f.data })) : null;
      },
    },
    archive,
    ui: {
      choose: async (cloudText, localText) => { env.asked.push([cloudText, localText]); return env.answers.shift() || ''; },
      notice: (kind, text, link) => { env.notices.push({ kind, text: Array.isArray(text) ? text.join('') : text, link }); },
    },
    meta: () => ({ origin: 'web', game_version: '2.4.7', port_version: 'test' }),
    now: () => env.clock,
    wait: async (ms) => { env.waits.push(ms); },
    schedule: (fn, ms) => { const timer = { fn, ms, at: env.clock + ms }; env.timers.push(timer); return timer; },
    cancel: (timer) => { env.timers = env.timers.filter((t) => t !== timer); },
    hidden: () => env.isHidden,
    pace: () => env.paceSeconds,
  });
  // Runs the timers that are due after `ms`, in order.
  env.advance = async (ms) => {
    env.clock += ms;
    for (;;) {
      const due = env.timers.filter((t) => t.at <= env.clock).sort((a, b) => a.at - b.at)[0];
      if (!due) break;
      env.timers = env.timers.filter((t) => t !== due);
      await due.fn();
      if (env.sync.running) await env.sync.running;
    }
  };
  env.sum = () => cloud.checksum(env.files, archive.sha256);
  return env;
}

// A browser whose save was last synced at the cloud's current revision.
async function synced(server, files, options) {
  const revision = server.current ? server.current.revision : null;
  return browser(server, Object.assign({ files, record: { account: server.account, base: revision, sum: cloud.checksum(files, archive.sha256) } }, options || {}));
}

// -- the scenarios ---------------------------------------------------------------------------------

const tests = [];
const test = (name, fn) => tests.push({ name, fn });

test('row 1: no cloud save, no local save: nothing', async () => {
  const server = new StandIn(), page = browser(server);
  await page.sync.start();
  assert.deepStrictEqual(page.sync.actions, ['nothing']);
  assert.strictEqual(server.count('PUT /saves/current') + server.count('GET /saves/current'), 0);
  assert.strictEqual(page.sync.state, 'ready');
  assert.deepStrictEqual(page.notices, []);
});

test('row 2: no cloud save, a local save never synced: PUT with If-None-Match: *, base from the answer', async () => {
  const server = new StandIn(), page = browser(server, { files: saveSet(12, 'local', { cheated: true }) });
  await page.sync.start();
  const put = server.last('PUT /saves/current');
  assert.strictEqual(put.headers['If-None-Match'], '*');
  assert.strictEqual(put.headers['If-Match'], undefined);
  assert.strictEqual(server.current.revision, 1);
  assert.deepStrictEqual(page.record, { account: 'Tester', base: 1, sum: page.sum() });
  assert.ok(sameFiles(server.current.files, page.files));
  assert.deepStrictEqual(server.current.summary, { kingdoms: [{ slot: 0, kind: 'campaign', day: 12, island: 2, cheated: true }] });
});

test('row 3: cloud at base, local unchanged: nothing', async () => {
  const server = new StandIn();
  const files = saveSet(5, 'same');
  await server.upload(files);
  const page = await synced(server, files);
  await page.sync.start();
  assert.deepStrictEqual(page.sync.actions, ['nothing']);
  assert.strictEqual(server.count('PUT /saves/current') + server.count('GET /saves/current'), 0);
});

test('row 4: cloud at base, local changed: PUT with If-Match "base"; base and checksum move on', async () => {
  const server = new StandIn();
  await server.upload(saveSet(5, 'old'));
  const page = await synced(server, saveSet(5, 'old'));
  page.files = saveSet(9, 'played on');
  await page.sync.start();
  assert.strictEqual(server.last('PUT /saves/current').headers['If-Match'], '"1"');
  assert.strictEqual(server.current.revision, 2);
  assert.deepStrictEqual(page.record, { account: 'Tester', base: 2, sum: page.sum() });
  assert.ok(sameFiles(server.current.files, page.files));
});

test('row 5: cloud moved on, local unchanged: download, install, base set; the replaced set is the backup', async () => {
  const server = new StandIn();
  const mine = saveSet(5, 'mine');
  await server.upload(mine);
  const page = await synced(server, mine);
  const phone = saveSet(30, 'phone');
  await server.upload(phone);
  await page.sync.start();
  assert.deepStrictEqual(page.sync.actions, ['download', 'downloaded 2']);
  assert.ok(sameFiles(page.files, phone));
  assert.ok(sameFiles(page.backup, mine));
  assert.deepStrictEqual(page.record, { account: 'Tester', base: 2, sum: page.sum() });
  assert.strictEqual(server.count('PUT /saves/current'), 0);
});

test('a browser with no save and a cloud save: download', async () => {
  const server = new StandIn();
  const phone = saveSet(30, 'phone');
  await server.upload(phone);
  const page = browser(server);
  await page.sync.start();
  assert.ok(sameFiles(page.files, phone));
  assert.strictEqual(page.record.base, 1);
});

test('row 6: both changed: the player is asked; "cloud" downloads and keeps this browser\'s save as the backup', async () => {
  const server = new StandIn();
  await server.upload(saveSet(5, 'base'));
  const page = await synced(server, saveSet(5, 'base'), { answers: ['cloud'] });
  page.files = saveSet(8, 'browser');
  const browserSet = page.files;
  await server.upload(saveSet(30, 'phone'));
  await page.sync.start();
  assert.strictEqual(page.asked.length, 1);
  assert.match(page.asked[0][0], /^Day XXX, saved .* on Pixel 8$/);
  assert.match(page.asked[0][1], /^Day VIII, saved /);
  assert.ok(sameFiles(page.files, server.current.files));
  assert.ok(sameFiles(page.backup, browserSet));
  assert.deepStrictEqual(page.record, { account: 'Tester', base: 2, sum: page.sum() });
  assert.strictEqual(server.count('PUT /saves/current'), 0);
});

test('row 6: both changed, "keep this browser\'s save": PUT with If-Match set to the cloud\'s current revision', async () => {
  const server = new StandIn();
  await server.upload(saveSet(5, 'base'));
  const page = await synced(server, saveSet(5, 'base'), { answers: ['local'] });
  page.files = saveSet(8, 'browser');
  await server.upload(saveSet(30, 'phone'));
  await page.sync.start();
  assert.strictEqual(server.last('PUT /saves/current').headers['If-Match'], '"2"');
  assert.strictEqual(server.current.revision, 3);
  assert.ok(sameFiles(server.current.files, page.files));
  assert.deepStrictEqual(page.record, { account: 'Tester', base: 3, sum: page.sum() });
  assert.strictEqual(page.backup, null);
});

test('row 6: both changed, Escape: nothing is synced this time and nothing is uploaded later', async () => {
  const server = new StandIn();
  await server.upload(saveSet(5, 'base'));
  const page = await synced(server, saveSet(5, 'base'), { answers: [''] });
  page.files = saveSet(8, 'browser');
  const before = page.files;
  await server.upload(saveSet(30, 'phone'));
  await page.sync.start();
  assert.strictEqual(page.sync.state, 'held');
  assert.strictEqual(page.files, before);
  assert.strictEqual(page.record.base, 1);
  assert.deepStrictEqual(page.notices.map((n) => n.kind), ['held']);
  page.files = saveSet(9, 'browser later');
  await page.sync.stored();
  await page.advance(1e9);
  assert.strictEqual(server.count('PUT /saves/current'), 0);
});

// The cloud save deleted on the site (revision numbers go on after a delete).
function deleteCloud(server) { server.current = null; }

test('row 7: cloud deleted while base is set, local changed: not asked; base forgotten, PUT with If-None-Match: *, base from the answer', async () => {
  const server = new StandIn();
  await server.upload(saveSet(5, 'base'));
  const page = await synced(server, saveSet(5, 'base'), { answers: ['cloud'] });
  deleteCloud(server);
  page.files = saveSet(6, 'browser');
  const mine = page.files;
  await page.sync.start();
  assert.strictEqual(page.asked.length, 0);
  assert.deepStrictEqual(page.sync.actions, ['reupload', 'uploaded 2']);
  const put = server.last('PUT /saves/current');
  assert.strictEqual(put.headers['If-None-Match'], '*');
  assert.strictEqual(put.headers['If-Match'], undefined);
  assert.strictEqual(page.files, mine);
  assert.ok(sameFiles(server.current.files, mine));
  assert.deepStrictEqual(page.record, { account: 'Tester', base: 2, sum: page.sum() });
});

test('row 7: cloud deleted while base is set, local unchanged: uploaded the same way, the local save stays', async () => {
  const server = new StandIn();
  await server.upload(saveSet(5, 'base'));
  const page = await synced(server, saveSet(5, 'base'));
  const mine = page.files;
  deleteCloud(server);
  await page.sync.start();
  assert.deepStrictEqual(page.sync.actions, ['reupload', 'uploaded 2']);
  assert.strictEqual(server.last('PUT /saves/current').headers['If-None-Match'], '*');
  assert.strictEqual(page.files, mine);
  assert.ok(sameFiles(server.current.files, mine));
  assert.strictEqual(page.record.base, 2);
  assert.deepStrictEqual(page.notices, []);
});

test('row 7 with no local save either: base is forgotten, nothing is uploaded or installed', async () => {
  const server = new StandIn();
  await server.upload(saveSet(5, 'base'));
  const page = browser(server, { record: { account: 'Tester', base: 1, sum: 'gone' } });
  deleteCloud(server);
  await page.sync.start();
  assert.deepStrictEqual(page.sync.actions, ['forget']);
  assert.deepStrictEqual(page.record, { account: 'Tester', base: null, sum: null });
  assert.strictEqual(page.files, null);
  assert.strictEqual(server.count('PUT /saves/current') + server.count('GET /saves/current'), 0);
});

test('row 7 while the game runs: an upload with If-Match gets 412 with current null; base forgotten, sent again with If-None-Match: *', async () => {
  const server = new StandIn();
  await server.upload(saveSet(5, 'base'));
  const page = await synced(server, saveSet(5, 'base'));
  await page.sync.start();
  deleteCloud(server);
  page.files = saveSet(6, 'browser');
  await page.sync.stored();
  await page.advance(0);
  const puts = server.requests.filter((r) => r.route === 'PUT /saves/current');
  assert.deepStrictEqual(puts.map((p) => p.headers['If-Match'] || 'none:' + p.headers['If-None-Match']), ['"1"', 'none:*']);
  assert.deepStrictEqual(page.sync.actions.slice(-3), ['412', 'deleted', 'uploaded 2']);
  assert.strictEqual(page.sync.state, 'ready');
  assert.ok(sameFiles(server.current.files, page.files));
  assert.deepStrictEqual(page.record, { account: 'Tester', base: 2, sum: page.sum() });
  assert.deepStrictEqual(page.notices, []);
});

test('row 7 between GET /saves and the PUT before Play: 412 with current null, sent again with If-None-Match: *, not asked', async () => {
  const server = new StandIn();
  await server.upload(saveSet(5, 'base'));
  const page = await synced(server, saveSet(5, 'base'), { answers: ['cloud'] });
  page.files = saveSet(7, 'browser');
  server.beforePut = () => deleteCloud(server);
  await page.sync.start();
  assert.deepStrictEqual(page.sync.actions, ['upload', '412', 'deleted', 'uploaded 2']);
  assert.strictEqual(page.asked.length, 0);
  assert.strictEqual(page.record.base, 2);
});

test('412 after If-None-Match: * whose body names a save: asked, with the cloud side from the body', async () => {
  const server = new StandIn();
  await server.upload(saveSet(5, 'base'));
  const page = await synced(server, saveSet(5, 'base'), { answers: ['local'] });
  deleteCloud(server);
  page.files = saveSet(7, 'browser');
  server.beforePut = () => server.upload(saveSet(40, 'phone first'), 'device: Phone');
  await page.sync.start();
  assert.deepStrictEqual(page.sync.actions, ['reupload', '412', 'chose local', 'uploaded 3']);
  assert.match(page.asked[0][0], /^Day XXX, saved .* on Phone$/);
  assert.strictEqual(server.last('PUT /saves/current').headers['If-Match'], '"2"');
});

test('a record of another account counts as never synced', async () => {
  const server = new StandIn('Other');
  await server.upload(saveSet(30, 'phone'));
  const page = await synced(server, saveSet(5, 'mine'), { answers: [''] });
  page.record.account = 'Tester';
  await page.sync.start();
  assert.strictEqual(page.asked.length, 1, 'the local save of another account must not be overwritten unasked');
});

test('412 on the PUT before Play: a conflict with the current from the 412 body, asked once', async () => {
  const server = new StandIn();
  await server.upload(saveSet(5, 'base'));
  const page = await synced(server, saveSet(5, 'base'), { answers: ['cloud'] });
  page.files = saveSet(7, 'browser');
  server.beforePut = () => server.upload(saveSet(31, 'phone first'), 'device: Phone first');
  await page.sync.start();
  assert.deepStrictEqual(page.sync.actions, ['upload', '412', 'chose cloud', 'downloaded 2']);
  // The dialog's cloud side is the revision in the 412 body (GET /saves had named another device).
  assert.match(page.asked[0][0], /^Day XXX, saved .* on Phone first$/);
  assert.strictEqual(server.count('PUT /saves/current'), 1);
  assert.ok(sameFiles(page.files, server.current.files));
});

test('412 on an upload while the game runs: no retry, the choice waits for the next start', async () => {
  const server = new StandIn();
  await server.upload(saveSet(5, 'base'));
  const page = await synced(server, saveSet(5, 'base'));
  await page.sync.start();
  await server.upload(saveSet(31, 'phone'));
  page.files = saveSet(6, 'browser');
  const mine = page.files;
  await page.sync.stored();
  await page.advance(0);
  assert.strictEqual(server.count('PUT /saves/current'), 1);
  assert.strictEqual(page.sync.state, 'conflict');
  assert.deepStrictEqual(page.notices.map((n) => n.kind), ['changed']);
  page.files = saveSet(7, 'browser later');
  await page.sync.stored();
  await page.advance(1e9);
  assert.strictEqual(server.count('PUT /saves/current'), 1);
  assert.strictEqual(page.record.base, 1);
  // The next start asks.
  const next = browser(server, { files: page.files, record: page.record, answers: ['local'] });
  await next.sync.start();
  assert.strictEqual(next.asked.length, 1);
  assert.strictEqual(server.last('PUT /saves/current').headers['If-Match'], '"2"');
  void mine;
});

test('401 before Play: the token is forgotten, a notice with the Play page link, the local save untouched, no upload', async () => {
  const server = new StandIn();
  server.forced.push({ when: 'GET /me', status: 401, body: { error: 'unauthorized', message: 'sign in' } });
  const files = saveSet(4, 'mine');
  const page = browser(server, { files });
  await page.sync.start();
  assert.strictEqual(page.sync.state, 'signed-out');
  assert.strictEqual(page.files, files);
  assert.deepStrictEqual(page.notices, [{ kind: 'signed-out', text: cloud.WORDS.signedOut.join(''), link: '../' }]);
  assert.strictEqual(page.token, null);
  assert.strictEqual(server.count('PUT /saves/current'), 0);
  await page.sync.stored();
  await page.advance(1e9);
  assert.strictEqual(server.requests.length, 2);
});

test('401 on an upload while the game runs: syncing stops, the local save stays', async () => {
  const server = new StandIn();
  await server.upload(saveSet(5, 'base'));
  const page = await synced(server, saveSet(5, 'base'));
  await page.sync.start();
  server.forced.push({ when: 'PUT /saves/current', status: 401, body: { error: 'unauthorized', message: '' } });
  page.files = saveSet(6, 'browser');
  const mine = page.files;
  await page.sync.stored();
  await page.advance(0);
  assert.strictEqual(page.sync.state, 'signed-out');
  assert.strictEqual(page.files, mine);
  assert.strictEqual(page.notices[0].link, '../');
  assert.strictEqual(page.token, null);
  page.files = saveSet(7, 'later');
  await page.sync.stored();
  await page.advance(1e9);
  assert.strictEqual(server.count('PUT /saves/current'), 1);
});

test('503 before Play: asked again after Retry-After, then the rule goes on', async () => {
  const server = new StandIn();
  server.forced.push({ when: 'GET /saves', status: 503, headers: { 'Retry-After': '2' }, body: { error: 'busy', message: 'busy' } });
  server.forced.push({ when: 'GET /saves', status: 503, headers: { 'Retry-After': '3' }, body: { error: 'busy', message: 'busy' } });
  const page = browser(server, { files: saveSet(3, 'mine') });
  await page.sync.start();
  assert.deepStrictEqual(page.waits, [2000, 3000]);
  assert.strictEqual(server.count('GET /saves'), 3);
  assert.strictEqual(server.current.revision, 1);
  assert.strictEqual(page.sync.state, 'ready');
});

test('503 before Play that does not end: Play is not held up, a notice, synced after the next save', async () => {
  const server = new StandIn();
  for (let i = 0; i < 3; i++) server.forced.push({ when: 'GET /saves', status: 503, headers: { 'Retry-After': '5' }, body: { error: 'busy', message: 'busy' } });
  const page = browser(server, { files: saveSet(3, 'mine') });
  await page.sync.start();
  assert.strictEqual(page.sync.state, 'offline');
  assert.deepStrictEqual(page.notices.map((n) => n.kind), ['busy']);
  await page.sync.stored();
  await page.advance(0);
  assert.strictEqual(server.current && server.current.revision, 1);
  assert.strictEqual(page.sync.state, 'ready');
});

test('503 on an upload while the game runs: tried again after Retry-After', async () => {
  const server = new StandIn();
  await server.upload(saveSet(5, 'base'));
  const page = await synced(server, saveSet(5, 'base'));
  await page.sync.start();
  server.forced.push({ when: 'PUT /saves/current', status: 503, headers: { 'Retry-After': '7' }, body: { error: 'busy', message: '' } });
  page.files = saveSet(6, 'browser');
  await page.sync.stored();
  await page.advance(0);
  assert.strictEqual(server.count('PUT /saves/current'), 1);
  assert.strictEqual(page.timers.length, 1);
  assert.strictEqual(page.timers[0].ms, 7000);
  await page.advance(6999);
  assert.strictEqual(server.count('PUT /saves/current'), 1);
  await page.advance(1);
  assert.strictEqual(server.count('PUT /saves/current'), 2);
  assert.strictEqual(page.record.base, 2);
});

test('422: the server\'s message is shown, the local save stays, the same set is not sent again', async () => {
  const server = new StandIn();
  server.forced.push({ when: 'PUT /saves/current', status: 422, body: { error: 'invalid_archive', message: 'global-v35 is not a save file' } });
  const files = saveSet(3, 'mine');
  const page = browser(server, { files });
  await page.sync.start();
  assert.strictEqual(page.files, files);
  assert.deepStrictEqual(page.notices.map((n) => n.kind), ['refused']);
  assert.ok(page.notices[0].text.includes('Global-v35 is not a save file.'), page.notices[0].text);
  await page.sync.stored();
  await page.advance(1e9);
  assert.strictEqual(server.count('PUT /saves/current'), 1);
  page.files = saveSet(4, 'changed');
  await page.sync.stored();
  await page.advance(1e9);
  assert.strictEqual(server.count('PUT /saves/current'), 2);
});

test('the pace: the first upload of a session at once, then one per pace, at once when the page is hidden', async () => {
  const server = new StandIn();
  await server.upload(saveSet(5, 'base'));
  const page = await synced(server, saveSet(5, 'base'), { pace: 300 });
  await page.sync.start();
  page.files = saveSet(6, 'a');
  await page.sync.stored();
  await page.advance(0);
  assert.strictEqual(server.count('PUT /saves/current'), 1);
  await page.advance(60000);
  page.files = saveSet(7, 'b');
  await page.sync.stored();
  page.files = saveSet(8, 'c');
  await page.sync.stored();
  await page.advance(1000);
  assert.strictEqual(server.count('PUT /saves/current'), 1);
  await page.advance(239000);
  assert.strictEqual(server.count('PUT /saves/current'), 2, 'one upload for both saves, 300 s after the last');
  assert.ok(sameFiles(server.current.files, saveSet(8, 'c')));
  await page.sync.stored();                 // nothing changed since
  await page.advance(1e6);
  assert.strictEqual(server.count('PUT /saves/current'), 2);
  page.files = saveSet(9, 'd');
  await page.sync.stored();
  assert.strictEqual(page.timers.length, 1);
  page.isHidden = true;
  page.sync.hidden();
  if (page.sync.running) await page.sync.running;
  assert.strictEqual(server.count('PUT /saves/current'), 3);
  assert.strictEqual(server.last('PUT /saves/current').keepalive, true);
  page.files = saveSet(10, 'e');
  await page.sync.stored();                 // stored while hidden: no waiting
  await page.advance(0);
  assert.strictEqual(server.count('PUT /saves/current'), 4);
  assert.strictEqual(server.last('PUT /saves/current').headers['If-Match'], '"4"');
});

test('no answer from the server before Play: a notice; synced after the next save', async () => {
  const server = new StandIn();
  server.forced.push({ when: 'GET /me', status: 0 });
  const page = browser(server, { files: saveSet(3, 'mine') });
  await page.sync.start();
  assert.strictEqual(page.sync.state, 'offline');
  assert.deepStrictEqual(page.notices.map((n) => n.kind), ['offline']);
  await page.sync.stored();
  await page.advance(0);
  assert.strictEqual(server.current.revision, 1);
});

test('every upload names a precondition', async () => {
  const server = new StandIn();
  const page = browser(server, { files: saveSet(3, 'a') });
  await page.sync.start();
  for (const day of [4, 5, 6]) {
    page.files = saveSet(day, 'x' + day);
    await page.sync.stored();
    await page.advance(1e9);
  }
  const puts = server.requests.filter((r) => r.route === 'PUT /saves/current');
  assert.strictEqual(puts.length, 4);
  for (const put of puts) assert.ok((put.headers['If-Match'] === undefined) !== (put.headers['If-None-Match'] === undefined), JSON.stringify(put.headers));
});

test('summary header: unpadded base64url of the JSON; too long gives none', () => {
  const header = cloud.summaryHeader({ kingdoms: [{ slot: 0, kind: 'campaign', day: 1 }] });
  assert.ok(!/[=+/]/.test(header));
  assert.deepStrictEqual(JSON.parse(Buffer.from(header, 'base64url').toString()), { kingdoms: [{ slot: 0, kind: 'campaign', day: 1 }] });
  assert.strictEqual(cloud.summaryHeader({ kingdoms: [{ title: 'x'.repeat(5000) }] }), '');
  const many = { campaigns: Array.from({ length: 40 }, () => ({ _islands: [{}], totalGameDays: 1 })) };
  assert.strictEqual(cloud.summaryOf(many).kingdoms.length, 32);
});

test('summary: the day the game shows is the days the reign survived plus one; without a reign, all days plus one', () => {
  const one = (campaign) => cloud.summaryOf({ campaigns: [Object.assign({ _islands: [{}] }, campaign)] }).kingdoms[0];
  assert.strictEqual(one({ currentReign: { daysSurvived: 0 }, totalGameDays: 7 }).day, 1);
  assert.strictEqual(one({ currentReign: { daysSurvived: 41 } }).day, 42);
  assert.strictEqual(one({ totalGameDays: 3 }).day, 4);
  assert.strictEqual(one({}).day, undefined);
  assert.deepStrictEqual(cloud.summaryOf({ campaigns: [{ _islands: [] }, null, 'x'] }), { kingdoms: [] });
});

test('the session of the site: no token, the cookie asks; a save goes up and a 401 ends the sync', async () => {
  const server = new StandIn();
  const page = browser(server, { files: saveSet(3, 'session'), token: '' });
  await page.sync.start();
  assert.strictEqual(page.sync.state, 'ready');
  assert.strictEqual(page.sync.uploads, 1);
  for (const r of server.requests) assert.strictEqual(r.headers.Authorization, undefined, r.route);
  server.session = false;
  page.files = saveSet(4, 'later');
  await page.sync.stored();
  await page.advance(1e9);
  assert.strictEqual(page.sync.state, 'signed-out');
  assert.strictEqual(page.notices[0].kind, 'signed-out');
});

test('decide: the whole table', () => {
  const rows = [
    [null, null, false, false, 'nothing'], [null, 3, false, false, 'forget'], [null, null, true, true, 'upload-first'],
    [null, 3, true, true, 'reupload'], [null, 3, true, false, 'reupload'], [3, 3, true, false, 'nothing'],
    [3, 3, true, true, 'upload'], [4, 3, true, false, 'download'], [4, 3, true, true, 'conflict'],
    [4, null, true, true, 'conflict'], [4, null, false, false, 'download'], [4, 4, false, false, 'download'],
  ];
  for (const [cloudRev, base, local, dirty, action] of rows) assert.strictEqual(cloud.decide(cloudRev, base, local, dirty), action, JSON.stringify([cloudRev, base, local, dirty]));
});

async function main() {
  let passed = 0;
  for (const t of tests) {
    try {
      await t.fn();
      passed++;
      console.log('ok   ' + t.name);
    } catch (error) {
      console.log('FAIL ' + t.name + '\n' + (error.stack || error));
      process.exitCode = 1;
    }
  }
  const inputs = ['', 'a', 'abc', 'message digest', 'x'.repeat(55), 'x'.repeat(56), 'x'.repeat(64), 'y'.repeat(130),
                  'http://127.0.0.1:57561', 'https://k2c.example/play', 'Ünïcode 日本'];
  const md5 = {};
  for (const text of inputs) md5[text] = cloud.md5(bytes(text));
  console.log(JSON.stringify({ passed, total: tests.length, md5 }));
}

main();
