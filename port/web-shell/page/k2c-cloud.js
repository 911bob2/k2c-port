// SPDX-License-Identifier: AGPL-3.0-or-later
//
// Cloud saves of the browser game: the sync rule (docs/services/accounts.md: "The Play page and
// cloud saves" and "Cloud saves", whose table this follows), without a page of its own.
//
// The Play page (apps/site/play/k2c-play-cloud.js) runs it, never the game page: the game runs in
// a sandboxed frame with an opaque origin (docs/port/browser-bundle.md, "The game frame"), which
// has no storage, cookie or account of the site. The Play page keeps the game's save files in
// this origin's IndexedDB (in the form Emscripten's IDBFS keeps them: database "/idbfs", store
// "FILE_DATA", one entry per path, the folder /idbfs/<md5 of the game page's folder URL>/Release)
// and hands them to the frame; it gives Sync below what it needs: the account's API (with the
// site's session cookie on the site's own host, or a saves-only token on a Play host of its own),
// the save set, the choice dialog and the notices.
//
// Before the game starts (the Play page answers the frame's first request for its storage only
// afterwards, so the engine's file system is not mounted yet): GET /me and GET /saves, then the
// table: upload this browser's save, or download the cloud's and install it, or ask the player
// when both changed. What an installed save replaces is kept in Release.backup, as the game
// page's own import does.
//
// While the game runs: when the engine has stored files and the save set differs from the one
// last synced, it is uploaded with If-Match. The game stores at every daybreak and on every way
// out of a game, and the server keeps only the newest 10 revisions, so uploads are paced: the
// first of a session at once, then at most one every PACE_SECONDS, and at once whenever the page
// is hidden (the player puts the browser away, which is when another device may take over). A
// save not uploaded yet is not lost: the set differs from the synced one, so the next start
// uploads it.
//
// What "changed" means is decided from a checksum of the save files (names and SHA-256), kept
// in localStorage with the revision last synced and the account; a flag could be lost in a
// crash, a checksum cannot disagree with the files.
//
// A 401 (signed out, the session or the token ended: the device was removed on the account page,
// the password was changed or reset, the account was disabled or deleted) stops the sync, and
// the player is told so. Co-op changes nothing here: every player's game syncs only its own
// save set, never another player's (a guest keeps no copy of the host's kingdom,
// docs/port/coop-saves-and-players.md).
(function (root) {
  'use strict';

  var API = '/api/v1';
  var PACE_SECONDS = 300;
  var START_TRIES = 3;              // a busy server (503) is asked this often before Play
  var LONGEST_WAIT = 30;            // seconds of Retry-After honoured before Play
  var KEEPALIVE_BYTES = 60000;      // a request that may outlive the page carries at most 64 KiB
  var RECORD_KEY = 'k2c.cloud.';    // + the save folder's hash
  var PLAY_PAGE = '../';             // the Play page, from the game page at /play/game/
  var GLOBAL_LIMIT = 32 * 1024 * 1024;
  var SUMMARY_BYTES = 4096, SUMMARY_ENTRIES = 32;
  var CHEAT_MARK = 'k2c.cheated', CHEAT_MEMBER = 'shownOracleHints';

  // -- MD5 (the engine names the save folder by the MD5 of the page's folder URL) ---------------

  var MD5_S = [7, 12, 17, 22, 5, 9, 14, 20, 4, 11, 16, 23, 6, 10, 15, 21];
  var MD5_K = (function () {
    var k = new Uint32Array(64);
    for (var i = 0; i < 64; i++) k[i] = Math.floor(Math.abs(Math.sin(i + 1)) * 4294967296);
    return k;
  })();

  function md5(bytes) {
    var length = bytes.length, padded = new Uint8Array((((length + 8) >>> 6) + 1) << 6);
    padded.set(bytes);
    padded[length] = 0x80;
    var view = new DataView(padded.buffer);
    view.setUint32(padded.length - 8, (length * 8) >>> 0, true);
    view.setUint32(padded.length - 4, Math.floor(length / 0x20000000), true);
    var h = [0x67452301, 0xefcdab89, 0x98badcfe, 0x10325476], m = new Uint32Array(16);
    for (var at = 0; at < padded.length; at += 64) {
      for (var j = 0; j < 16; j++) m[j] = view.getUint32(at + j * 4, true);
      var a = h[0], b = h[1], c = h[2], d = h[3];
      for (var i = 0; i < 64; i++) {
        var f, g, round = i >> 4;
        if (round === 0) { f = (b & c) | (~b & d); g = i; }
        else if (round === 1) { f = (d & b) | (~d & c); g = (5 * i + 1) & 15; }
        else if (round === 2) { f = b ^ c ^ d; g = (3 * i + 5) & 15; }
        else { f = c ^ (b | ~d); g = (7 * i) & 15; }
        f = ((f >>> 0) + a + MD5_K[i] + m[g]) >>> 0;
        var s = MD5_S[(round << 2) | (i & 3)];
        a = d; d = c; c = b;
        b = (b + ((f << s) | (f >>> (32 - s)))) >>> 0;
      }
      h[0] = (h[0] + a) >>> 0; h[1] = (h[1] + b) >>> 0; h[2] = (h[2] + c) >>> 0; h[3] = (h[3] + d) >>> 0;
    }
    var out = '';
    h.forEach(function (word) {
      for (var byte = 0; byte < 4; byte++) out += ((word >>> (byte * 8)) & 0xff).toString(16).padStart(2, '0');
    });
    return out;
  }

  function utf8(text) { return new TextEncoder().encode(text); }

  // -- the rule of section 5 ---------------------------------------------------------------------

  // cloud: the cloud's current revision or null; base: the revision this browser last synced
  // with, or null; local: whether this browser has a save; dirty: whether it changed since.
  // No cloud save while `base` is set: the save was deleted on the site and there is nothing to
  // choose from, so `base` is forgotten and the local save, changed or not, is uploaded with
  // If-None-Match: * ('reupload'). Two cases the table leaves open are decided here:
  //  - no local save either: `base` is forgotten, and then the row "none, none" says nothing;
  //  - no local save and a cloud save: download, also when the cloud is at `base` (there is
  //    nothing here to lose, and a browser whose storage was cleared gets its kingdoms back).
  function decide(cloud, base, local, dirty) {
    if (cloud === null) {
      if (!local) return base === null ? 'nothing' : 'forget';
      return base === null ? 'upload-first' : 'reupload';
    }
    if (!local) return 'download';
    if (cloud === base) return dirty ? 'upload' : 'nothing';
    return dirty ? 'conflict' : 'download';
  }

  // The checksum of a save set: SHA-256 over "name sha256" lines, sorted by name.
  function checksum(files, sha256) {
    var lines = files.map(function (file) { return file.name + ' ' + sha256(file.data); }).sort();
    return sha256(utf8(lines.join('\n')));
  }

  // The summary the API takes in K2C-Save-Summary, from the global save's parsed JSON: one entry
  // per campaign that has been played (its slot is its place in the list), with the day the game
  // shows (the days the current reign has survived, plus one: the automation's day, the director's
  // TotalDaysInReign, is that number), the island it is on (0 is the first) and whether the
  // port's debug console was used in it.
  function summaryOf(global) {
    var kingdoms = [];
    var campaigns = global && Array.isArray(global.campaigns) ? global.campaigns : [];
    campaigns.forEach(function (campaign, slot) {
      if (!campaign || typeof campaign !== 'object' || !Array.isArray(campaign._islands) || !campaign._islands.length) return;
      if (kingdoms.length >= SUMMARY_ENTRIES || slot > 999) return;
      var entry = { slot: slot, kind: 'campaign' };
      var reign = campaign.currentReign, island = campaign.currentLand;
      var survived = reign && typeof reign === 'object' ? reign.daysSurvived : undefined;
      if (!Number.isInteger(survived)) survived = campaign.totalGameDays;
      var day = Number.isInteger(survived) ? survived + 1 : undefined;
      if (Number.isInteger(day) && day >= 1 && day <= 1000000) entry.day = day;
      if (Number.isInteger(island) && island >= 0 && island <= 99) entry.island = island;
      var hints = campaign[CHEAT_MEMBER];
      entry.cheated = Array.isArray(hints) && hints.indexOf(CHEAT_MARK) >= 0;
      kingdoms.push(entry);
    });
    return { kingdoms: kingdoms };
  }

  // Unpadded base64url of the summary's JSON, or '' when it would be too long for the header.
  function summaryHeader(summary) {
    if (!summary) return '';
    var bytes = utf8(JSON.stringify(summary));
    if (bytes.length > SUMMARY_BYTES) return '';
    var text = '';
    for (var i = 0; i < bytes.length; i++) text += String.fromCharCode(bytes[i]);
    return btoa(text).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  }

  function gunzip(bytes) {
    if (!(bytes[0] === 0x1f && bytes[1] === 0x8b)) return Promise.resolve(bytes);
    var stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream('gzip'));
    return new Response(stream).arrayBuffer().then(function (buffer) {
      if (buffer.byteLength > GLOBAL_LIMIT) throw new Error('the global save is too large');
      return new Uint8Array(buffer);
    });
  }

  // -- words (as the site's pages write them: apps/site/js/api.js) ---------------------------------

  var ROMAN = [[1000, 'M'], [900, 'CM'], [500, 'D'], [400, 'CD'], [100, 'C'], [90, 'XC'], [50, 'L'], [40, 'XL'],
               [10, 'X'], [9, 'IX'], [5, 'V'], [4, 'IV'], [1, 'I']];
  var MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October',
                'November', 'December'];

  function roman(n) {
    if (!Number.isInteger(n) || n < 1 || n > 3999) return Number.isInteger(n) ? String(n) : '';
    var out = '';
    ROMAN.forEach(function (pair) { while (n >= pair[0]) { out += pair[1]; n -= pair[0]; } });
    return out;
  }

  function clock(d) { return String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0'); }
  function dayNumber(d) { return Math.round(new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime() / 86400000); }

  function when(value, now) {
    var d = value instanceof Date ? value : new Date(value);
    now = now || new Date();
    if (Number.isNaN(d.getTime())) return '';
    var days = dayNumber(d) - dayNumber(now);
    if (days === 0) return 'Today ' + clock(d);
    if (days === -1) return 'Yesterday ' + clock(d);
    var date = d.getDate() + ' ' + MONTHS[d.getMonth()];
    if (d.getFullYear() !== now.getFullYear()) date += ' ' + d.getFullYear();
    return date;
  }

  function savedBy(label) {
    var text = String(label || ''), cut = text.indexOf(': ');
    return cut >= 0 ? text.slice(cut + 2) : text;
  }

  function sentence(text) {
    var t = String(text || '').trim();
    if (!t) return '';
    return t[0].toUpperCase() + t.slice(1) + (/[.!?]$/.test(t) ? '' : '.');
  }

  // "Day XII, " from a summary: its first kingdom by slot, as the Kingdoms page shows a save.
  function dayOf(summary) {
    var list = summary && Array.isArray(summary.kingdoms) ? summary.kingdoms.slice() : [];
    list.sort(function (a, b) { return a.slot - b.slot; });
    return list.length && roman(list[0].day) ? 'Day ' + roman(list[0].day) + ', ' : '';
  }

  function describeCloud(revision) {
    if (!revision) return 'No save: it was deleted.';
    return dayOf(revision.summary) + 'saved ' + when(revision.created) + ' on ' + savedBy(revision.label);
  }

  function describeLocal(local) {
    if (!local) return 'No save.';
    var text = dayOf(local.summary) + (local.time ? 'saved ' + when(local.time) : 'saved');
    return text.charAt(0).toUpperCase() + text.slice(1);
  }

  var WORDS = {
    signedOut: ['This browser is no longer linked to an account. The kingdoms stay in this browser; ',
                'link it again on the Play page', ' to sync them.'],
    changed: 'The cloud save changed on another device. Reload the page to choose which save stays.',
    newer: 'The cloud save changed on another device. Reload the page to load it.',
    held: 'Nothing was synced. The game asks again when it starts next.',
    busy: 'The server is busy, so the kingdoms are not synced yet. They are synced after the next save.',
    offline: 'The server did not answer, so the kingdoms are not synced yet. They are synced after the next save.',
    refused: function (message) {
      return 'The cloud refused this browser\'s save: ' + (sentence(message) || 'it is not a save archive.') +
             ' It stays in this browser.';
    },
    unreadable: function (message) {
      return 'The cloud save could not be loaded: ' + (sentence(message) || 'it is damaged.') + ' This browser\'s save stays.';
    },
    failed: function (status) { return 'The server failed (' + status + '). The kingdoms stay in this browser.'; },
  };

  // -- the sync ------------------------------------------------------------------------------------
  //
  // env: fetch(url, init), token() / forget() (a Play host's saves token; '' for the site's
  // session cookie, which the browser sends itself), load() / save(record),
  // local: {read(), replace(files)}, archive
  // (k2c-archive.js), ui: {choose(cloudText, localText), notice(kind, text, link)}, meta() (what
  // the archive's manifest says), now(), wait(ms), schedule(fn, ms) -> handle, cancel(handle),
  // hidden(), pace() (seconds).

  function Sync(env) {
    this.env = env;
    this.state = 'starting';       // starting, ready, held, conflict, signed-out, offline, off
    this.account = null;
    this.record = { account: null, base: null, sum: null };
    this.refused = null;           // the checksum of a set the server refused
    this.lastUpload = -Infinity;
    this.timer = null;
    this.running = null;           // the upload or sync under way
    this.actions = [];             // what was done, in order (for the tests)
    this.uploads = 0;
    this.downloads = 0;
  }

  Sync.prototype.did = function (what) { this.actions.push(what); };

  Sync.prototype.status = function () {
    return { state: this.state, account: this.account, base: this.record.base, sum: this.record.sum,
             uploads: this.uploads, downloads: this.downloads, actions: this.actions.slice() };
  };

  // One API call: {status, ok, data, headers, bytes}; status 0 when no answer came.
  Sync.prototype.call = function (method, path, options) {
    options = options || {};
    // A token goes without the cookie; without a token the session cookie does the asking.
    var token = this.env.token() || '';
    var init = { method: method, headers: token ? { Authorization: 'Bearer ' + token } : {},
                 credentials: token ? 'omit' : 'same-origin', cache: 'no-store' };
    Object.keys(options.headers || {}).forEach(function (name) { init.headers[name] = options.headers[name]; });
    if (method !== 'GET' && method !== 'HEAD') {
      init.headers['Content-Type'] = options.type || 'application/json';
      init.body = options.body !== undefined ? options.body : '';
    }
    if (options.keepalive) init.keepalive = true;
    var none = { get: function () { return null; } };
    return Promise.resolve().then(function () { return this.env.fetch(API + path, init); }.bind(this)).then(function (response) {
      var type = response.headers.get('Content-Type') || '';
      var body = type.indexOf('application/json') === 0 ? response.json().then(function (data) { return { data: data }; }, function () { return {}; })
        : options.bytes && response.ok ? response.arrayBuffer().then(function (buffer) { return { bytes: new Uint8Array(buffer) }; })
        : Promise.resolve({});
      return body.then(function (read) {
        return { status: response.status, ok: response.ok, headers: response.headers, data: read.data || null, bytes: read.bytes || null };
      });
    }).catch(function () { return { status: 0, ok: false, headers: none, data: null, bytes: null }; });
  };

  function retryAfter(answer) {
    var seconds = parseInt(answer.headers.get('Retry-After') || '', 10);
    return Number.isFinite(seconds) && seconds > 0 ? seconds : 5;
  }

  // The same, asked again while the server says it is busy (before Play only).
  Sync.prototype.callPatiently = function (method, path, options) {
    var self = this, tries = 0;
    function attempt() {
      tries++;
      return self.call(method, path, options).then(function (answer) {
        if (answer.status !== 503 || tries >= START_TRIES) return answer;
        return self.env.wait(Math.min(retryAfter(answer), LONGEST_WAIT) * 1000).then(attempt);
      });
    }
    return attempt();
  };

  Sync.prototype.remember = function (base, sum) {
    this.record = { account: this.account, base: base, sum: sum };
    this.env.save(this.record);
  };

  // This browser's save set: {files, time, sum, summary}, or null when it has no global save
  // (then the game has no save to continue either).
  Sync.prototype.localSet = function () {
    var env = this.env;
    return env.local.read().then(function (found) {
      if (!found) return null;
      var global = found.files.filter(function (file) { return file.name === env.archive.GLOBAL_NAME; })[0];
      if (!global) return null;
      var set = { files: found.files, time: found.time || null, sum: checksum(found.files, env.archive.sha256), summary: null };
      return gunzip(global.data).then(function (body) {
        set.summary = summaryOf(JSON.parse(new TextDecoder().decode(body)));
      }).catch(function () { /* no summary: the upload goes without one */ }).then(function () { return set; });
    });
  };

  Sync.prototype.notice = function (kind, text, link) { this.env.ui.notice(kind, text, link); };

  Sync.prototype.signedOut = function () {
    this.state = 'signed-out';
    this.cancel();
    this.did('signed-out');
    this.env.forget();
    this.notice('signed-out', WORDS.signedOut, PLAY_PAGE);
  };

  // A failure that is not one of the cases the rule names.
  Sync.prototype.trouble = function (answer, before) {
    this.did('trouble ' + answer.status);
    if (answer.status === 0) { if (before) this.state = 'offline'; this.notice('offline', WORDS.offline); return; }
    if (answer.status === 503) { if (before) this.state = 'offline'; this.notice('busy', WORDS.busy); return; }
    if (answer.status === 401) return this.signedOut();
    var told = sentence(answer.data && answer.data.message);
    this.notice('failed', told ? told + ' The kingdoms stay in this browser.' : WORDS.failed(answer.status));
    if (before) this.state = 'offline';
  };

  // Before Play: the whole rule. Never rejects.
  Sync.prototype.start = function () {
    var self = this;
    return Promise.all([this.callPatiently('GET', '/me'), this.callPatiently('GET', '/saves')]).then(function (answers) {
      var me = answers[0], saves = answers[1];
      if (me.status === 401 || saves.status === 401) return self.signedOut();
      if (!me.ok || !me.data) return self.trouble(me, true);
      if (!saves.ok || !saves.data) return self.trouble(saves, true);
      self.account = me.data.account;
      var record = self.env.load();
      if (!record || record.account !== self.account) record = { account: self.account, base: null, sum: null };
      self.record = record;
      return self.localSet().then(function (local) { return self.follow(saves.data.current, local, true); });
    }).catch(function (error) {
      self.did('error ' + (error && error.message || error));
      self.notice('failed', WORDS.unreadable(error && error.message));
    }).then(function () {
      if (self.state === 'starting') self.state = 'ready';
    });
  };

  // The table for what the cloud and this browser hold now. Before Play (`before`) a download
  // is installed and a conflict is asked; while the game runs neither can be (the engine holds
  // the save in memory and would write it back), so both wait for the next start.
  Sync.prototype.follow = function (current, local, before, chosen) {
    var base = this.record.base === undefined ? null : this.record.base;
    var dirty = !!local && local.sum !== this.record.sum;
    var action = decide(current ? current.revision : null, base, !!local, dirty);
    this.did(action);
    switch (action) {
      case 'nothing': return Promise.resolve();
      case 'forget': this.remember(null, local ? this.record.sum : null); return Promise.resolve();
      case 'upload-first': return this.upload(local, null, before, chosen);
      case 'reupload':
        this.remember(null, this.record.sum);
        return this.upload(local, null, before, chosen);
      case 'upload': return this.upload(local, base, before, chosen);
      case 'download':
        if (before) return this.download(current);
        this.state = 'conflict';
        this.notice('changed', WORDS.newer);
        return Promise.resolve();
      default:
        if (before && !chosen) return this.choose(current, local);
        this.state = 'conflict';
        this.notice('changed', WORDS.changed);
        return Promise.resolve();
    }
  };

  Sync.prototype.choose = function (current, local) {
    var self = this;
    return Promise.resolve(this.env.ui.choose(describeCloud(current), describeLocal(local))).then(function (answer) {
      self.did('chose ' + (answer || 'nothing'));
      if (answer === 'cloud') return self.download(current);
      if (answer === 'local') return self.upload(local, current ? current.revision : null, true, true);
      self.state = 'held';
      self.notice('held', WORDS.held);
    });
  };

  Sync.prototype.install = function (files, revision) {
    var self = this;
    return this.env.local.replace(files).then(function () {
      self.remember(revision, files.length ? checksum(files, self.env.archive.sha256) : null);
    });
  };

  Sync.prototype.download = function (current) {
    var self = this, archive = this.env.archive;
    return this.callPatiently('GET', '/saves/current', { bytes: true }).then(function (answer) {
      if (answer.status === 401) return self.signedOut();
      if (answer.status === 404) { self.did('gone'); self.remember(null, self.record.sum); return; }
      if (!answer.ok || !answer.bytes) return self.trouble(answer, true);
      var revision = parseInt(answer.headers.get('K2C-Revision') || '', 10);
      if (!Number.isInteger(revision)) revision = current.revision;
      var expected = String(answer.headers.get('K2C-SHA256') || '').toLowerCase();
      if (expected && archive.sha256(answer.bytes) !== expected) throw new Error('the download was damaged');
      return archive.read(answer.bytes).then(function (result) {
        return self.install(result.files, revision);
      }).then(function () {
        self.downloads++;
        self.did('downloaded ' + revision);
      });
    }).catch(function (error) {
      self.did('unreadable');
      self.notice('failed', WORDS.unreadable(error && error.message));
    });
  };

  Sync.prototype.upload = function (local, base, before, chosen) {
    var self = this, env = this.env, bytes;
    if (local.sum === this.refused) return Promise.resolve();
    return Promise.resolve(env.meta()).then(function (meta) {
      return env.archive.write(local.files, meta);
    }).then(function (written) {
      bytes = written;
      var headers = base === null ? { 'If-None-Match': '*' } : { 'If-Match': '"' + base + '"' };
      var summary = summaryHeader(local.summary);
      if (summary) headers['K2C-Save-Summary'] = summary;
      var options = { body: bytes, type: 'application/octet-stream', headers: headers,
                      keepalive: env.hidden() && bytes.length <= KEEPALIVE_BYTES };
      return before ? self.callPatiently('PUT', '/saves/current', options) : self.call('PUT', '/saves/current', options);
    }).then(function (answer) {
      if (answer.status === 201 && answer.data) {
        self.remember(answer.data.revision, local.sum);
        self.uploads++;
        self.lastUpload = env.now();
        self.did('uploaded ' + answer.data.revision);
        return;
      }
      if (answer.status === 412) {
        // Someone synced first: a conflict with what the cloud holds now (the body's `current`,
        // the whole revision as GET /saves gives it), never a blind retry.
        self.did('412');
        var now = answer.data && answer.data.current && typeof answer.data.current === 'object' ? answer.data.current : null;
        if (!now) {
          // The cloud holds no save. After If-Match it was deleted on the site meanwhile: the row
          // for a deleted save (forget `base`, upload with If-None-Match: *), once. After
          // If-None-Match: * a save would be there; without one in the answer it is a failure.
          if (base === null) return self.trouble(answer, before);
          self.did('deleted');
          self.remember(null, self.record.sum);
          return self.upload(local, null, before, chosen);
        }
        if (before && !chosen) return self.choose(now, local);
        self.state = 'conflict';
        self.notice('changed', WORDS.changed);
        return;
      }
      if (answer.status === 401) return self.signedOut();
      if (answer.status === 422 || answer.status === 413 || answer.status === 400) {
        self.refused = local.sum;
        self.did('refused ' + answer.status);
        self.notice('refused', WORDS.refused(answer.data && answer.data.message));
        return;
      }
      if (answer.status === 503 && !before) {
        self.did('busy');
        self.plan(retryAfter(answer) * 1000);
        return;
      }
      if (answer.status === 0 && !before) { self.did('no answer'); self.plan(self.pace()); return; }
      return self.trouble(answer, before);
    }, function (error) {
      // The set could not be packed (a save file the game could not load either).
      self.refused = local.sum;
      self.did('unpackable');
      self.notice('refused', WORDS.refused(error && error.message));
    });
  };

  Sync.prototype.pace = function () {
    var seconds = Number(this.env.pace());
    return (Number.isFinite(seconds) && seconds >= 0 ? seconds : PACE_SECONDS) * 1000;
  };

  Sync.prototype.cancel = function () {
    if (this.timer !== null) this.env.cancel(this.timer);
    this.timer = null;
  };

  // Runs `step` in `ms` (once; an earlier plan stands).
  Sync.prototype.plan = function (ms) {
    var self = this;
    if (this.timer !== null) return;
    this.timer = this.env.schedule(function () { self.timer = null; self.flush(); }, Math.max(0, ms));
  };

  // While the game runs: the engine stored files.
  Sync.prototype.stored = function () {
    if (this.state !== 'ready' && this.state !== 'offline') return Promise.resolve();
    var self = this;
    return this.localSet().then(function (local) {
      if (!local || local.sum === self.record.sum || local.sum === self.refused) return;
      var wait = self.env.hidden() ? 0 : self.lastUpload + self.pace() - self.env.now();
      self.plan(wait);
    });
  };

  // The page is being hidden: what is planned goes now.
  Sync.prototype.hidden = function () {
    if (this.timer === null) return;
    this.cancel();
    this.flush();
  };

  // Uploads the set as it is now (or, when the start could not reach the server, syncs).
  Sync.prototype.flush = function () {
    var self = this;
    if (this.running) return this.running.then(function () { return self.stored(); });
    if (this.state !== 'ready' && this.state !== 'offline') return Promise.resolve();
    var work = this.state === 'offline' ? this.sync() : this.localSet().then(function (local) {
      if (!local || local.sum === self.record.sum || local.sum === self.refused) return;
      return self.upload(local, self.record.base === undefined ? null : self.record.base, false, false);
    });
    this.running = work.catch(function (error) { self.did('error ' + (error && error.message || error)); })
      .then(function () { self.running = null; });
    return this.running;
  };

  // A whole sync while the game runs (asked for, or after a start that did not reach the server).
  Sync.prototype.sync = function () {
    var self = this;
    if (this.state === 'signed-out' || this.state === 'off' || this.state === 'held' || this.state === 'conflict') {
      return Promise.resolve();
    }
    return Promise.all([this.call('GET', '/me'), this.call('GET', '/saves')]).then(function (answers) {
      var me = answers[0], saves = answers[1];
      if (me.status === 401 || saves.status === 401) return self.signedOut();
      if (!me.ok || !me.data || !saves.ok || !saves.data) {
        var bad = me.ok ? saves : me;
        if (bad.status === 503) { self.plan(retryAfter(bad) * 1000); return; }
        if (bad.status === 0) { self.plan(self.pace()); return; }
        return self.trouble(bad, false);
      }
      if (self.account !== me.data.account) {
        self.account = me.data.account;
        var record = self.env.load();
        self.record = record && record.account === self.account ? record : { account: self.account, base: null, sum: null };
      }
      self.state = 'ready';
      return self.localSet().then(function (local) { return self.follow(saves.data.current, local, false); });
    });
  };

  var api = {
    md5: md5, decide: decide, checksum: checksum, summaryOf: summaryOf, summaryHeader: summaryHeader, Sync: Sync,
    roman: roman, describeCloud: describeCloud, describeLocal: describeLocal, WORDS: WORDS, PACE_SECONDS: PACE_SECONDS,
    RECORD_KEY: RECORD_KEY,
  };
  if (typeof module === 'object' && module.exports) { module.exports = api; return; }
  root.K2CCloud = api;
})(typeof self !== 'undefined' ? self : this);
