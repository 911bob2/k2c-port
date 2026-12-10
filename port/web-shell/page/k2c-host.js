// SPDX-License-Identifier: AGPL-3.0-or-later
//
// The game page inside the site's Play page (docs/port/browser-bundle.md, "The game frame").
//
// The Play page (apps/site/play) shows this page at /play/game/ in a frame with the sandbox
// attribute and without allow-same-origin, and the server sends the page with
// "Content-Security-Policy: sandbox ...": the page has an opaque origin. Whatever runs here (the
// game, from a browser file the player picked) has no cookie, no storage and no account of the
// site, cannot read the Play page and reaches it only by the messages below. This script runs
// first and gives the rest of the page what a normal origin would have:
//
//  * the game's own files: fetch() of k2c-build.json, code/, data/, audio/ and StreamingAssets/
//    under this folder is answered from the picked file, which the Play page holds (a Blob per
//    file, decompressed here when the file keeps it as .gz); k2cHost.scriptUrl() makes a blob:
//    URL of a script for a <script> element, and a media element given one of those files (the
//    audio library's long clips) gets a blob: URL of it;
//  * the engine's persistent storage: window.indexedDB is replaced by a small database in memory
//    that holds what the Play page keeps for the game. The Play page sends the stored entries
//    first; every transaction that writes is sent to the Play page, which stores it in its own
//    IndexedDB (the very database and keys the game used before it moved into this frame, so
//    the saves stay where they were), and completes only once the Play page stored it;
//  * downloads (the menu's "Save to a file"): the bytes go to the Play page, which saves them.
//
// Everything else (the relay's WebSocket, WebRTC, the release file, full screen, pointer lock,
// gamepads, sound, the keyboard) works in the frame as on any page.
//
// The protocol: every message is an object with k2c: 1 and a type. From here: hello (once per
// load; the answer is welcome, with the stored entries), and requests with an id, answered by
// reply {id, ok, ...}: file {path}, store {db, ops}, download {name, bytes}; and state
// {data_path} (where the engine keeps its saves, for the Play page's cloud saves). Messages
// are taken only from the parent window with this page's own scheme, host and port.
//
// Elsewhere (python -m k2c web serve, the build's own folder at /) this script does nothing.
'use strict';
(function () {
  var PROTOCOL = 1;
  var OWN = /^(?:k2c-build\.json$|code\/|data\/|audio\/|StreamingAssets\/)/;
  var SAVES_DB = '/idbfs';              // Emscripten's IDBFS database: the one the Play page keeps
  var WELCOME_SECONDS = 30;

  if (!/^\/play\/game\/(?:index\.html)?$/.test(location.pathname)) return;
  var host = window.k2cHost = { active: false, problem: null };
  if (window.parent === window) {
    // Opened alone, outside the Play page: there is no file to play from.
    host.problem = 'alone';
    location.replace('../');
    return;
  }
  if (self.origin !== 'null') {
    // The frame is not sandboxed (a page that framed this one without the sandbox attribute, in
    // a browser that ignores the policy's sandbox): the game does not run with the site's rights.
    host.problem = 'This page runs the game only inside the Play page.';
    return;
  }
  host.active = true;

  var page = new URL(location.href);
  var base = new URL('.', page);
  var parentWindow = window.parent;
  var nextId = 1, waiting = {};

  function post(message, transfer) {
    message.k2c = PROTOCOL;
    parentWindow.postMessage(message, '*', transfer || []);
  }

  function ask(message, transfer) {
    return new Promise(function (resolve, reject) {
      var id = nextId++;
      waiting[id] = { resolve: resolve, reject: reject };
      message.id = id;
      post(message, transfer);
    });
  }

  var welcomed;
  var welcome = new Promise(function (resolve, reject) {
    welcomed = resolve;
    setTimeout(function () { reject(new Error('the Play page did not answer')); }, WELCOME_SECONDS * 1000);
  });
  welcome.catch(function () {});
  host.ready = welcome;

  window.addEventListener('message', function (event) {
    if (event.source !== parentWindow || event.origin !== page.origin) return;
    var data = event.data;
    if (!data || typeof data !== 'object' || data.k2c !== PROTOCOL) return;
    if (data.type === 'welcome') {
      welcomed(data);
    } else if (data.type === 'reply' && waiting[data.id]) {
      var entry = waiting[data.id];
      delete waiting[data.id];
      if (data.ok) entry.resolve(data); else entry.reject(new Error(String(data.error || 'the Play page refused')));
    }
  });
  post({ type: 'hello' });

  // -- the game's files ---------------------------------------------------------------------------

  var realFetch = window.fetch;

  // The path of one of the game's own files under this folder, or null.
  function ownPath(url) {
    if (url.origin !== page.origin || url.pathname.indexOf(base.pathname) !== 0) return null;
    var path;
    try {
      path = decodeURIComponent(url.pathname.slice(base.pathname.length));
    } catch (error) {
      return null;
    }
    return OWN.test(path) ? path : null;
  }

  function plain(status, text) {
    return new Response(text, { status: status, headers: { 'Content-Type': 'text/plain; charset=utf-8' } });
  }

  // A Range header for a body of `size` bytes: null (send it all), 'unsatisfiable', or
  // {start, end} with end exclusive. One range only; several are answered with the whole body.
  function parseRange(header, size) {
    var match = /^\s*bytes\s*=\s*(\d*)\s*-\s*(\d*)\s*$/i.exec(header || '');
    if (!match || (match[1] === '' && match[2] === '')) return null;
    var start, end;
    if (match[1] === '') {
      if (Number(match[2]) === 0) return 'unsatisfiable';
      start = Math.max(0, size - Number(match[2]));
      end = size;
    } else {
      start = Number(match[1]);
      end = match[2] === '' ? size : Math.min(size, Number(match[2]) + 1);
      if (match[2] !== '' && Number(match[2]) < start) return null;
    }
    return start >= size ? 'unsatisfiable' : { start: start, end: end };
  }

  // The answer for one of the game's files, as a server would send it: the whole entry
  // (decompressed when the file keeps it as .gz), or the range asked for of a stored entry.
  function answer(path, head, rangeHeader) {
    return welcome.then(function () { return ask({ type: 'file', path: path }); }).then(function (got) {
      if (!got.found) return plain(404, path + ' is not in the browser file.');
      var headers = { 'Content-Type': String(got.mime || 'application/octet-stream') };
      if (got.gzip) {
        var unpacked = head ? null : got.blob.stream().pipeThrough(new DecompressionStream('gzip'));
        return new Response(unpacked, { status: 200, headers: headers });
      }
      var size = got.blob.size, range = parseRange(rangeHeader, size);
      if (range === 'unsatisfiable') {
        return new Response('range not satisfiable', { status: 416, headers: { 'Content-Range': 'bytes */' + size } });
      }
      var first = range ? range.start : 0, end = range ? range.end : size;
      headers['Accept-Ranges'] = 'bytes';
      headers['Content-Length'] = String(end - first);
      if (range) headers['Content-Range'] = 'bytes ' + first + '-' + (end - 1) + '/' + size;
      return new Response(head ? null : got.blob.slice(first, end), { status: range ? 206 : 200, headers: headers });
    }, function (error) {
      throw new TypeError(path + ': ' + (error && error.message || error));
    });
  }

  window.fetch = function (input, init) {
    var url;
    try {
      url = new URL(typeof input === 'object' && input && 'url' in input ? input.url : String(input), page);
    } catch (error) {
      return realFetch.apply(window, arguments);
    }
    var path = ownPath(url);
    if (path === null) return realFetch.apply(window, arguments);
    var request;
    try {
      request = new Request(input, init);
    } catch (error) {
      return Promise.reject(error);
    }
    if (request.method !== 'GET' && request.method !== 'HEAD') {
      return Promise.reject(new TypeError(path + ': the game\'s files are read-only'));
    }
    return answer(path, request.method === 'HEAD', request.headers.get('Range'));
  };

  // A blob: URL for a script of the game (the framework), which a <script> element loads.
  host.scriptUrl = function (url) {
    return window.fetch(url).then(function (response) {
      if (!response.ok) throw new Error(url + ': HTTP ' + response.status);
      return response.blob();
    }).then(function (blob) {
      return URL.createObjectURL(new Blob([blob], { type: 'text/javascript' }));
    });
  };

  // -- media elements ---------------------------------------------------------------------------------
  // Unity's audio library streams long clips with media elements: `element.src = 'audio/…'`. Such a
  // request would go to the server, which has no game files, and a clip from another origin would
  // play silent through the audio graph. So an element given one of the game's files gets a blob:
  // URL of that file (made here, so it is this frame's own); play() and load() wait for it. A
  // stored entry is a slice of the picked file: nothing is copied.
  var mediaSrc = Object.getOwnPropertyDescriptor(HTMLMediaElement.prototype, 'src');
  var mediaPlay = HTMLMediaElement.prototype.play;
  var mediaLoad = HTMLMediaElement.prototype.load;
  var mediaUrls = {};                   // path -> Promise of its blob: URL, kept for the next play
  var mediaPending = new WeakMap();     // element -> Promise, while its blob: URL is on the way

  function mediaUrl(path) {
    if (!mediaUrls[path]) {
      mediaUrls[path] = welcome.then(function () { return ask({ type: 'file', path: path }); }).then(function (got) {
        if (!got.found) throw new Error(path + ' is not in the browser file');
        var type = String(got.mime || '');
        if (!got.gzip) return got.blob.slice(0, got.blob.size, type);
        return new Response(got.blob.stream().pipeThrough(new DecompressionStream('gzip'))).blob()
          .then(function (blob) { return blob.slice(0, blob.size, type); });
      }).then(function (blob) {
        return URL.createObjectURL(blob);
      });
      mediaUrls[path].catch(function () { delete mediaUrls[path]; });
    }
    return mediaUrls[path];
  }

  Object.defineProperty(HTMLMediaElement.prototype, 'src', {
    configurable: true,
    enumerable: mediaSrc.enumerable,
    get: function () { return mediaSrc.get.call(this); },
    set: function (value) {
      var path = null;
      try {
        path = ownPath(new URL(String(value), document.baseURI));
      } catch (error) {
        path = null;
      }
      if (path === null) {
        mediaPending.delete(this);
        mediaSrc.set.call(this, value);
        return;
      }
      var element = this;
      var ready = mediaUrl(path).then(function (url) {
        if (mediaPending.get(element) === ready) mediaSrc.set.call(element, url);
      }, function (error) {
        console.warn('k2c: ' + path + ': ' + (error && error.message || error));
        if (mediaPending.get(element) === ready) mediaSrc.set.call(element, value);   // the element reports the error
      }).then(function () {
        if (mediaPending.get(element) === ready) mediaPending.delete(element);
      });
      mediaPending.set(element, ready);
    },
  });

  HTMLMediaElement.prototype.play = function () {
    var ready = mediaPending.get(this), element = this;
    if (!ready) return mediaPlay.call(this);
    return ready.then(function () { return mediaPlay.call(element); });
  };

  HTMLMediaElement.prototype.load = function () {
    var ready = mediaPending.get(this), element = this;
    if (!ready) return mediaLoad.call(this);
    ready.then(function () { mediaLoad.call(element); });
  };

  // -- downloads and the engine's save folder -------------------------------------------------------

  host.download = function (bytes, name) {
    var copy = new Uint8Array(bytes);           // a buffer of its own, handed over whole
    return ask({ type: 'download', name: String(name), bytes: copy }, [copy.buffer]);
  };

  var toldPath = null;
  window.addEventListener('k2c-message', function (event) {
    var text = String(event.detail || '');
    if (text.indexOf('state ') !== 0) return;
    var data;
    try { data = JSON.parse(text.slice(6)); } catch (error) { return; }
    if (data && typeof data.data_path === 'string' && data.data_path !== toldPath) {
      toldPath = data.data_path;
      post({ type: 'state', data_path: toldPath });
    }
  });

  // -- IndexedDB in memory, kept by the Play page ----------------------------------------------------
  //
  // What Emscripten's IDBFS (and anything else of the engine) uses of IndexedDB: open with an
  // upgrade, object stores with out-of-line keys, an index, get/put/add/delete/clear/count/getAll,
  // cursors and key cursors with ranges, and transactions that complete or abort. Requests run in
  // order, one microtask after another; a transaction completes when no request is left after
  // the callbacks of the last one. Values are cloned in and out, as the real thing does.

  function domError(name, message) {
    try { return new DOMException(message, name); } catch (error) { var e = new Error(message); e.name = name; return e; }
  }

  function clone(value) { return typeof structuredClone === 'function' ? structuredClone(value) : value; }

  function typeRank(key) {
    if (typeof key === 'number') return 1;
    if (key instanceof Date) return 2;
    if (typeof key === 'string') return 3;
    if (key instanceof ArrayBuffer || ArrayBuffer.isView(key)) return 4;
    if (Array.isArray(key)) return 5;
    throw domError('DataError', 'not a valid key');
  }

  function cmp(a, b) {
    var ta = typeRank(a), tb = typeRank(b);
    if (ta !== tb) return ta < tb ? -1 : 1;
    if (ta === 1 || ta === 2) { var x = +a, y = +b; return x < y ? -1 : x > y ? 1 : 0; }
    if (ta === 3) return a < b ? -1 : a > b ? 1 : 0;
    if (ta === 4) {
      var u = new Uint8Array(a.buffer || a, a.byteOffset || 0, a.byteLength), v = new Uint8Array(b.buffer || b, b.byteOffset || 0, b.byteLength);
      for (var i = 0; i < Math.min(u.length, v.length); i++) if (u[i] !== v[i]) return u[i] < v[i] ? -1 : 1;
      return u.length - v.length < 0 ? -1 : u.length > v.length ? 1 : 0;
    }
    for (var j = 0; j < Math.min(a.length, b.length); j++) { var c = cmp(a[j], b[j]); if (c) return c; }
    return a.length < b.length ? -1 : a.length > b.length ? 1 : 0;
  }

  // A key range (an IDBKeyRange or anything with its fields), a single key, or undefined.
  function inRange(range, key) {
    if (range === undefined || range === null) return true;
    if (typeof range !== 'object' || range instanceof Date || Array.isArray(range) || !('lower' in range || 'upper' in range)) {
      return cmp(range, key) === 0;
    }
    if (range.lower !== undefined) { var lo = cmp(key, range.lower); if (lo < 0 || (lo === 0 && range.lowerOpen)) return false; }
    if (range.upper !== undefined) { var hi = cmp(key, range.upper); if (hi > 0 || (hi === 0 && range.upperOpen)) return false; }
    return true;
  }

  function names(list) {
    var out = list.slice().sort();
    out.contains = function (name) { return out.indexOf(name) >= 0; };
    out.item = function (i) { return out[i] === undefined ? null : out[i]; };
    return out;
  }

  function Target() { this.listeners = {}; }
  Target.prototype.addEventListener = function (type, fn) { (this.listeners[type] = this.listeners[type] || []).push(fn); };
  Target.prototype.removeEventListener = function (type, fn) {
    this.listeners[type] = (this.listeners[type] || []).filter(function (one) { return one !== fn; });
  };
  Target.prototype.fire = function (type, extra) {
    var target = this, event = { type: type, target: target, currentTarget: target, defaultPrevented: false,
      preventDefault: function () { event.defaultPrevented = true; }, stopPropagation: function () {} };
    Object.keys(extra || {}).forEach(function (name) { event[name] = extra[name]; });
    var handler = target['on' + type];
    if (typeof handler === 'function') handler.call(target, event);
    (target.listeners[type] || []).slice().forEach(function (fn) { fn.call(target, event); });
    return event;
  };

  function Req(source, transaction) {
    Target.call(this);
    this.source = source || null;
    this.transaction = transaction || null;
    this.readyState = 'pending';
    this.result = undefined;
    this.error = null;
    this.onsuccess = this.onerror = null;
  }
  Req.prototype = Object.create(Target.prototype);

  var databases = {};       // name -> {name, version, stores: {name: {data: Map, indexes: {name: keyPath}}}, kept}

  function databaseNamed(name) {
    return databases[name] || (databases[name] = { name: name, version: 0, stores: {}, kept: name === SAVES_DB });
  }

  function Transaction(connection, storeNames, mode) {
    Target.call(this);
    this.db = connection;
    this.mode = mode;
    this.objectStoreNames = names(storeNames);
    this.error = null;
    this.oncomplete = this.onerror = this.onabort = null;
    this.queue = [];
    this.ops = [];          // what is sent to the Play page: ['put', store, key, value] / ['delete', ...] / ['clear', store]
    this.undo = [];         // functions that put the memory back as it was
    this.finished = false;
    this.running = false;
    this.kick();
  }
  Transaction.prototype = Object.create(Target.prototype);

  Transaction.prototype.objectStore = function (name) {
    if (this.finished) throw domError('InvalidStateError', 'the transaction has finished');
    if (this.objectStoreNames.indexOf(name) < 0 || !this.db.database.stores[name]) throw domError('NotFoundError', 'no object store ' + name);
    return new ObjectStore(this, name);
  };

  Transaction.prototype.request = function (source, work, request) {
    if (this.finished) throw domError('TransactionInactiveError', 'the transaction has finished');
    request = request || new Req(source, this);
    request.readyState = 'pending';
    this.queue.push({ request: request, work: work });
    this.kick();
    return request;
  };

  Transaction.prototype.kick = function () {
    if (this.running || this.finished) return;
    this.running = true;
    var self = this;
    Promise.resolve().then(function () { self.step(); });
  };

  Transaction.prototype.step = function () {
    this.running = false;
    if (this.finished) return;
    var next = this.queue.shift();
    if (!next) return this.commit();
    var request = next.request;
    try {
      request.result = next.work();
      request.error = null;
      request.readyState = 'done';
      request.fire('success');
    } catch (error) {
      request.result = undefined;
      request.error = error;
      request.readyState = 'done';
      var event = request.fire('error');
      if (!event.defaultPrevented) {
        var shown = this.fire('error', { target: request });
        void shown;
        return this.abort(error);
      }
    }
    this.kick();
  };

  Transaction.prototype.commit = function () {
    if (this.finished) return;
    this.finished = true;
    var self = this, database = this.db.database;
    var done = function () { self.fire('complete'); if (self.whenDone) self.whenDone(true); };
    if (!database.kept || !this.ops.length) return Promise.resolve().then(done);
    var ops = this.ops;
    this.ops = [];
    welcome.then(function () { return ask({ type: 'store', db: database.name, ops: ops }); }).then(done, function (error) {
      self.rollback();
      self.error = domError('UnknownError', 'the Play page did not store the files: ' + (error && error.message || error));
      self.fire('error', { target: self });
      self.fire('abort');
      if (self.whenDone) self.whenDone(false);
    });
  };

  Transaction.prototype.rollback = function () {
    while (this.undo.length) this.undo.pop()();
  };

  Transaction.prototype.abort = function (error) {
    if (this.finished) throw domError('InvalidStateError', 'the transaction has finished');
    this.finished = true;
    this.rollback();
    this.error = error || domError('AbortError', 'the transaction was aborted');
    var self = this;
    this.queue.forEach(function (pending) {
      pending.request.readyState = 'done';
      pending.request.error = domError('AbortError', 'the transaction was aborted');
      pending.request.fire('error');
    });
    this.queue = [];
    Promise.resolve().then(function () {
      self.fire('abort');
      if (self.whenDone) self.whenDone(false);
    });
  };

  Transaction.prototype.writable = function () {
    if (this.mode === 'readonly') throw domError('ReadOnlyError', 'the transaction is read-only');
  };

  function ObjectStore(transaction, name) {
    this.transaction = transaction;
    this.name = name;
    this.keyPath = null;
    this.autoIncrement = false;
    this.store = transaction.db.database.stores[name];
    this.indexNames = names(Object.keys(this.store.indexes));
  }

  ObjectStore.prototype.entries = function (range) {
    var list = [];
    this.store.data.forEach(function (value, key) { if (inRange(range, key)) list.push({ key: key, primaryKey: key, value: value }); });
    return list.sort(function (a, b) { return cmp(a.key, b.key); });
  };

  ObjectStore.prototype.get = function (key) {
    var store = this.store;
    return this.transaction.request(this, function () { return store.data.has(key) ? clone(store.data.get(key)) : undefined; });
  };

  ObjectStore.prototype.write = function (key, value, adding) {
    var tx = this.transaction, store = this.store, name = this.name;
    tx.writable();
    if (key === undefined) throw domError('DataError', 'the store has no key path: a key is required');
    typeRank(key);
    var kept = clone(value);
    if (kept && typeof kept === 'object' && ArrayBuffer.isView(kept.contents)) {
      kept.contents = new Uint8Array(kept.contents.buffer, kept.contents.byteOffset, kept.contents.byteLength).slice();
    }
    return tx.request(this, function () {
      if (adding && store.data.has(key)) throw domError('ConstraintError', 'the key exists');
      var had = store.data.has(key), before = store.data.get(key);
      store.data.set(key, kept);
      tx.undo.push(function () { if (had) store.data.set(key, before); else store.data.delete(key); });
      tx.ops.push(['put', name, key, kept]);
      return key;
    });
  };

  ObjectStore.prototype.put = function (value, key) { return this.write(key, value, false); };
  ObjectStore.prototype.add = function (value, key) { return this.write(key, value, true); };

  ObjectStore.prototype['delete'] = function (range) {
    var tx = this.transaction, store = this.store, name = this.name, self = this;
    tx.writable();
    return tx.request(this, function () {
      self.entries(range).forEach(function (entry) {
        var before = store.data.get(entry.key);
        store.data.delete(entry.key);
        tx.undo.push(function () { store.data.set(entry.key, before); });
        tx.ops.push(['delete', name, entry.key]);
      });
      return undefined;
    });
  };

  ObjectStore.prototype.clear = function () {
    var tx = this.transaction, store = this.store, name = this.name;
    tx.writable();
    return tx.request(this, function () {
      var before = new Map(store.data);
      store.data.clear();
      tx.undo.push(function () { store.data = before; });
      tx.ops.push(['clear', name]);
      return undefined;
    });
  };

  ObjectStore.prototype.count = function (range) {
    var self = this;
    return this.transaction.request(this, function () { return self.entries(range).length; });
  };

  ObjectStore.prototype.getAll = function (range, limit) {
    var self = this;
    return this.transaction.request(this, function () {
      return self.entries(range).slice(0, limit || undefined).map(function (entry) { return clone(entry.value); });
    });
  };

  ObjectStore.prototype.getAllKeys = function (range, limit) {
    var self = this;
    return this.transaction.request(this, function () {
      return self.entries(range).slice(0, limit || undefined).map(function (entry) { return entry.key; });
    });
  };

  ObjectStore.prototype.openCursor = function (range, direction) { return openCursor(this, this, range, direction, true); };
  ObjectStore.prototype.openKeyCursor = function (range, direction) { return openCursor(this, this, range, direction, false); };

  ObjectStore.prototype.createIndex = function (name, keyPath) {
    if (this.transaction.mode !== 'versionchange') throw domError('InvalidStateError', 'not in an upgrade');
    if (name in this.store.indexes) throw domError('ConstraintError', 'the index exists');
    this.store.indexes[name] = keyPath;
    this.indexNames = names(Object.keys(this.store.indexes));
    return this.index(name);
  };

  ObjectStore.prototype.deleteIndex = function (name) {
    if (this.transaction.mode !== 'versionchange') throw domError('InvalidStateError', 'not in an upgrade');
    delete this.store.indexes[name];
    this.indexNames = names(Object.keys(this.store.indexes));
  };

  ObjectStore.prototype.index = function (name) {
    if (!(name in this.store.indexes)) throw domError('NotFoundError', 'no index ' + name);
    return new Index(this, name, this.store.indexes[name]);
  };

  function Index(objectStore, name, keyPath) {
    this.objectStore = objectStore;
    this.transaction = objectStore.transaction;
    this.name = name;
    this.keyPath = keyPath;
  }

  Index.prototype.entries = function (range) {
    var keyPath = this.keyPath, list = [];
    this.objectStore.store.data.forEach(function (value, key) {
      var indexKey = value && typeof value === 'object' ? value[keyPath] : undefined;
      if (indexKey === undefined) return;
      try { typeRank(indexKey); } catch (error) { return; }
      if (inRange(range, indexKey)) list.push({ key: indexKey, primaryKey: key, value: value });
    });
    return list.sort(function (a, b) { return cmp(a.key, b.key) || cmp(a.primaryKey, b.primaryKey); });
  };

  Index.prototype.get = function (range) {
    var self = this;
    return this.transaction.request(this, function () { var first = self.entries(range)[0]; return first ? clone(first.value) : undefined; });
  };
  Index.prototype.getKey = function (range) {
    var self = this;
    return this.transaction.request(this, function () { var first = self.entries(range)[0]; return first ? first.primaryKey : undefined; });
  };
  Index.prototype.count = function (range) {
    var self = this;
    return this.transaction.request(this, function () { return self.entries(range).length; });
  };
  Index.prototype.getAll = ObjectStore.prototype.getAll;
  Index.prototype.getAllKeys = function (range, limit) {
    var self = this;
    return this.transaction.request(this, function () {
      return self.entries(range).slice(0, limit || undefined).map(function (entry) { return entry.primaryKey; });
    });
  };
  Index.prototype.openCursor = function (range, direction) { return openCursor(this, this.objectStore, range, direction, true); };
  Index.prototype.openKeyCursor = function (range, direction) { return openCursor(this, this.objectStore, range, direction, false); };

  // A cursor over a list taken when it opens; continue() asks the same request again.
  function openCursor(source, objectStore, range, direction, withValues) {
    var tx = objectStore.transaction, list = source.entries(range), at = 0, request;
    if (direction === 'prev' || direction === 'prevunique') list.reverse();
    function current() {
      if (at >= list.length) return null;
      var entry = list[at], cursor = {
        source: source, direction: direction || 'next', key: entry.key, primaryKey: entry.primaryKey, request: request,
        'continue': function () { at++; tx.request(source, current, request); },
        advance: function (count) { at += Math.max(1, count | 0); tx.request(source, current, request); },
        update: function (value) { return objectStore.put(value, entry.primaryKey); },
        'delete': function () { return objectStore['delete'](entry.primaryKey); },
      };
      if (withValues) cursor.value = clone(entry.value);
      return cursor;
    }
    request = tx.request(source, current);
    return request;
  }

  function Connection(database) {
    Target.call(this);
    this.database = database;
    this.name = database.name;
    this.version = database.version;
    this.objectStoreNames = names(Object.keys(database.stores));
    this.onversionchange = this.onclose = this.onabort = this.onerror = null;
    this.upgrade = null;
  }
  Connection.prototype = Object.create(Target.prototype);

  Connection.prototype.transaction = function (storeNames, mode) {
    var list = typeof storeNames === 'string' ? [storeNames] : Array.prototype.slice.call(storeNames);
    var stores = this.database.stores;
    list.forEach(function (name) { if (!stores[name]) throw domError('NotFoundError', 'no object store ' + name); });
    return new Transaction(this, list, mode === 'readwrite' ? 'readwrite' : 'readonly');
  };

  Connection.prototype.createObjectStore = function (name) {
    if (!this.upgrade) throw domError('InvalidStateError', 'not in an upgrade');
    if (this.database.stores[name]) throw domError('ConstraintError', 'the object store exists');
    var database = this.database;
    database.stores[name] = { data: new Map(), indexes: {} };
    this.upgrade.undo.push(function () { delete database.stores[name]; });
    this.objectStoreNames = names(Object.keys(database.stores));
    this.upgrade.objectStoreNames = names(this.upgrade.objectStoreNames.concat([name]));
    return new ObjectStore(this.upgrade, name);
  };

  Connection.prototype.deleteObjectStore = function (name) {
    if (!this.upgrade) throw domError('InvalidStateError', 'not in an upgrade');
    delete this.database.stores[name];
    this.objectStoreNames = names(Object.keys(this.database.stores));
  };

  Connection.prototype.close = function () {};

  var factory = {
    open: function (name, version) {
      var request = new Req(null, null);
      request.onupgradeneeded = request.onblocked = null;
      name = String(name);
      if (version !== undefined && !(version >= 1)) throw new TypeError('the version must be a positive number');
      welcome.then(function () {
        var database = databaseNamed(name);
        var wanted = version === undefined ? Math.max(1, database.version) : Math.floor(version);
        if (wanted < database.version) {
          request.readyState = 'done';
          request.error = domError('VersionError', 'the database is at version ' + database.version);
          request.fire('error');
          return;
        }
        var connection = new Connection(database);
        request.result = connection;
        if (wanted === database.version) {
          request.readyState = 'done';
          request.fire('success');
          return;
        }
        var old = database.version;
        database.version = connection.version = wanted;
        var upgrade = new Transaction(connection, Object.keys(database.stores), 'versionchange');
        upgrade.undo.push(function () { database.version = old; });
        connection.upgrade = upgrade;
        request.transaction = upgrade;
        upgrade.whenDone = function (ok) {
          connection.upgrade = null;
          request.transaction = null;
          request.readyState = 'done';
          if (ok) {
            request.fire('success');
          } else {
            request.result = undefined;
            request.error = domError('AbortError', 'the upgrade was aborted');
            request.fire('error');
          }
        };
        request.readyState = 'done';
        request.fire('upgradeneeded', { oldVersion: old, newVersion: wanted });
      }, function (error) {
        request.readyState = 'done';
        request.error = domError('UnknownError', String(error && error.message || error));
        request.fire('error');
      });
      return request;
    },
    deleteDatabase: function (name) {
      var request = new Req(null, null);
      welcome.then(function () {
        delete databases[String(name)];
        request.readyState = 'done';
        request.fire('success', { oldVersion: 0, newVersion: null });
      });
      return request;
    },
    cmp: function (a, b) { return cmp(a, b); },
    databases: function () {
      return welcome.then(function () {
        return Object.keys(databases).map(function (name) { return { name: name, version: databases[name].version }; });
      });
    },
  };

  // The stored entries, as the Play page sends them: {version, stores: {name: {indexes, entries: [[key, value]]}}}.
  welcome.then(function (data) {
    var kept = data.saves;
    if (!kept || typeof kept !== 'object' || !(kept.version >= 1)) return;
    var database = databaseNamed(SAVES_DB);
    database.version = Math.floor(kept.version);
    Object.keys(kept.stores || {}).forEach(function (name) {
      var store = kept.stores[name], data = new Map();
      (store.entries || []).forEach(function (pair) { data.set(pair[0], pair[1]); });
      database.stores[name] = { data: data, indexes: Object.assign({}, store.indexes || {}) };
    });
  });

  Object.defineProperty(window, 'indexedDB', { value: factory, configurable: true, writable: true });
  host.databases = databases;           // for the tests
})();
