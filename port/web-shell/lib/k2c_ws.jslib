// SPDX-License-Identifier: AGPL-3.0-or-later
//
// The browser's WebSocket for the mod's C# code, read by polling.
//
// This is a JavaScript library for the linker (--js-library). C# calls the functions below
// through [DllImport("__Internal")] (port/mod/K2C.Mod/Web/Net/WsNative.cs). The game has one thread
// and C# is never called back: every event of a socket (opened, a message, an error, closed)
// is put into that socket's queue, and the game takes the events out once per frame. Two users:
// the relay link (port/mod/K2C.Mod/Net/PolledRelayTransport.cs) and the automation channel, which
// dials the test runner (port/mod/K2C.Mod/Automation/DialTransport.cs); both see a socket as
// K2C.Mod.Net.IPolledSocket (port/mod/K2C.Mod/Web/Net/BrowserSocket.cs).
//
// A socket is a small integer (1, 2, ...; never reused). Functions:
//
//   K2C_WsOpen(url, maxQueued) -> id      opens ws:// or wss:// url, binaryType "arraybuffer".
//                                         Always returns an id: a URL the browser refuses (bad
//                                         syntax, ws:// from an https page) gives a socket whose
//                                         queue holds an error and a close (1006). maxQueued
//                                         bounds the payload bytes held in the queue (<= 0: 64
//                                         MiB); a message that would pass it is dropped, an
//                                         overflow event is queued and the socket is closed
//                                         with 4009; later messages are dropped.
//   K2C_WsState(id) -> 0 connecting, 1 open, 2 closing, 3 closed, -1 no such socket
//   K2C_WsSendText(id, text) -> 1 queued by the browser, 0 not open or no such socket
//   K2C_WsSendBinary(id, ptr, length) -> 1 / 0   (the bytes are copied out of the heap)
//   K2C_WsBufferedAmount(id) -> bytes the browser holds to send, -1 no such socket
//   K2C_WsClose(id, code, reason) -> 1 close started, 0 already closing or closed. The code
//                                         must be 1000 or 3000-4999 (the browser refuses
//                                         others; then the socket is closed without a code).
//   K2C_WsNextKind(id) -> kind of the oldest queued event: 1 open, 2 text, 3 binary, 4 error,
//                                         5 close, 6 overflow; 0 queue empty; -1 no such socket
//   K2C_WsNextLength(id) -> its payload in bytes (text as UTF-8; the reason of a close; the
//                                         message of an error or overflow); -1 when none
//   K2C_WsNextCode(id) -> the close code of a close event, else 0
//   K2C_WsTake(id, buffer, capacity) -> copies the oldest event's payload to buffer and
//                                         removes the event; returns the length, -1 when the
//                                         queue is empty or there is no such socket, -2 when
//                                         capacity is too small (the event stays)
//   K2C_WsSkip(id) -> removes the oldest event without copying it; returns its kind or 0
//   K2C_WsQueued(id) -> message bytes queued (what maxQueued bounds), -1 no such socket
//   K2C_WsFree(id)                        forgets the socket (closing it with 1000 if needed);
//                                         queued events are dropped
//
// A socket's entry is removed by itself once its close event has been taken (Take or Skip);
// after that every function answers "no such socket". Each socket has exactly one close event,
// always last. Messages are queued in the order the browser delivered them.

var LibraryK2cWs = {
  $k2cWs: {
    sockets: {},
    next: 1,
    defaultMax: 64 * 1024 * 1024,
    encoder: null,

    bytes: function (text) {
      if (!k2cWs.encoder) k2cWs.encoder = new TextEncoder();
      return k2cWs.encoder.encode(String(text));
    },

    // Only messages count against the bound; an error, an overflow and the close always fit.
    push: function (entry, kind, data, code) {
      var counted = (kind === 2 || kind === 3) && data ? data.length : 0;
      entry.queue.push({ kind: kind, data: data, code: code | 0, counted: counted });
      entry.queued += counted;
    },

    peek: function (entry) {
      return entry && entry.head < entry.queue.length ? entry.queue[entry.head] : null;
    },

    shift: function (id, entry) {
      var event = entry.queue[entry.head];
      entry.queue[entry.head++] = null;
      entry.queued -= event.counted;
      if (entry.head > 64 && entry.head * 2 > entry.queue.length) {
        entry.queue = entry.queue.slice(entry.head);
        entry.head = 0;
      }
      if (event.kind === 5) delete k2cWs.sockets[id];
      return event;
    },

    message: function (entry, data) {
      if (entry.overflowed) return;
      var bytes = typeof data === 'string' ? k2cWs.bytes(data) : new Uint8Array(data);
      var kind = typeof data === 'string' ? 2 : 3;
      if (entry.queued + bytes.length > entry.max) {
        entry.overflowed = true;
        k2cWs.push(entry, 6, k2cWs.bytes('more than ' + entry.max + ' bytes received and not yet taken'), 0);
        try { entry.ws.close(4009, 'receive queue full'); } catch (e) { }
        return;
      }
      k2cWs.push(entry, kind, bytes, 0);
    },

    detach: function (ws) {
      ws.onopen = ws.onmessage = ws.onerror = ws.onclose = null;
    }
  },

  K2C_WsOpen__deps: ['$k2cWs', '$UTF8ToString'],
  K2C_WsOpen__sig: 'iii',
  K2C_WsOpen: function (url, maxQueued) {
    url = UTF8ToString(url);
    var id = k2cWs.next++;
    var entry = { ws: null, queue: [], head: 0, queued: 0, overflowed: false, closed: false,
                  max: maxQueued > 0 ? maxQueued : k2cWs.defaultMax };
    k2cWs.sockets[id] = entry;
    var ws;
    try {
      ws = new WebSocket(url);
      ws.binaryType = 'arraybuffer';
    } catch (error) {
      var why = String(error && error.message || error);
      k2cWs.push(entry, 4, k2cWs.bytes(why), 0);
      k2cWs.push(entry, 5, k2cWs.bytes(why), 1006);
      entry.closed = true;
      return id;
    }
    entry.ws = ws;
    ws.onopen = function () { k2cWs.push(entry, 1, null, 0); };
    ws.onmessage = function (event) { k2cWs.message(entry, event.data); };
    ws.onerror = function () { k2cWs.push(entry, 4, k2cWs.bytes('WebSocket error'), 0); };
    ws.onclose = function (event) {
      entry.closed = true;
      k2cWs.detach(ws);
      k2cWs.push(entry, 5, k2cWs.bytes(event.reason || ''), event.code || 1005);
    };
    return id;
  },

  K2C_WsState__deps: ['$k2cWs'],
  K2C_WsState__sig: 'ii',
  K2C_WsState: function (id) {
    var entry = k2cWs.sockets[id];
    if (!entry) return -1;
    if (entry.closed || !entry.ws) return 3;
    return entry.ws.readyState;
  },

  K2C_WsSendText__deps: ['$k2cWs', '$UTF8ToString'],
  K2C_WsSendText__sig: 'iii',
  K2C_WsSendText: function (id, text) {
    var entry = k2cWs.sockets[id];
    if (!entry || !entry.ws || entry.closed || entry.ws.readyState !== 1) return 0;
    try {
      entry.ws.send(UTF8ToString(text));
    } catch (e) {
      return 0;
    }
    return 1;
  },

  K2C_WsSendBinary__deps: ['$k2cWs'],
  K2C_WsSendBinary__sig: 'iiii',
  K2C_WsSendBinary: function (id, ptr, length) {
    var entry = k2cWs.sockets[id];
    if (!entry || !entry.ws || entry.closed || entry.ws.readyState !== 1 || length < 0) return 0;
    ptr >>>= 0;
    try {
      entry.ws.send(HEAPU8.slice(ptr, ptr + length));
    } catch (e) {
      return 0;
    }
    return 1;
  },

  K2C_WsBufferedAmount__deps: ['$k2cWs'],
  K2C_WsBufferedAmount__sig: 'ii',
  K2C_WsBufferedAmount: function (id) {
    var entry = k2cWs.sockets[id];
    if (!entry) return -1;
    return entry.ws ? Math.min(entry.ws.bufferedAmount, 0x7fffffff) : 0;
  },

  K2C_WsClose__deps: ['$k2cWs', '$UTF8ToString'],
  K2C_WsClose__sig: 'iiii',
  K2C_WsClose: function (id, code, reason) {
    var entry = k2cWs.sockets[id];
    if (!entry || !entry.ws || entry.closed || entry.ws.readyState >= 2) return 0;
    reason = reason ? UTF8ToString(reason) : '';
    try {
      entry.ws.close(code, reason);
    } catch (e) {
      try { entry.ws.close(); } catch (e2) { return 0; }
    }
    return 1;
  },

  K2C_WsNextKind__deps: ['$k2cWs'],
  K2C_WsNextKind__sig: 'ii',
  K2C_WsNextKind: function (id) {
    var entry = k2cWs.sockets[id];
    if (!entry) return -1;
    var event = k2cWs.peek(entry);
    return event ? event.kind : 0;
  },

  K2C_WsNextLength__deps: ['$k2cWs'],
  K2C_WsNextLength__sig: 'ii',
  K2C_WsNextLength: function (id) {
    var event = k2cWs.peek(k2cWs.sockets[id]);
    if (!event) return -1;
    return event.data ? event.data.length : 0;
  },

  K2C_WsNextCode__deps: ['$k2cWs'],
  K2C_WsNextCode__sig: 'ii',
  K2C_WsNextCode: function (id) {
    var event = k2cWs.peek(k2cWs.sockets[id]);
    return event ? event.code : 0;
  },

  K2C_WsTake__deps: ['$k2cWs'],
  K2C_WsTake__sig: 'iiii',
  K2C_WsTake: function (id, buffer, capacity) {
    var entry = k2cWs.sockets[id];
    var event = k2cWs.peek(entry);
    if (!event) return -1;
    var length = event.data ? event.data.length : 0;
    if (length > capacity) return -2;
    if (length > 0) HEAPU8.set(event.data, buffer >>> 0);
    k2cWs.shift(id, entry);
    return length;
  },

  K2C_WsSkip__deps: ['$k2cWs'],
  K2C_WsSkip__sig: 'ii',
  K2C_WsSkip: function (id) {
    var entry = k2cWs.sockets[id];
    if (!k2cWs.peek(entry)) return 0;
    return k2cWs.shift(id, entry).kind;
  },

  K2C_WsQueued__deps: ['$k2cWs'],
  K2C_WsQueued__sig: 'ii',
  K2C_WsQueued: function (id) {
    var entry = k2cWs.sockets[id];
    return entry ? entry.queued : -1;
  },

  K2C_WsFree__deps: ['$k2cWs'],
  K2C_WsFree__sig: 'vi',
  K2C_WsFree: function (id) {
    var entry = k2cWs.sockets[id];
    if (!entry) return;
    delete k2cWs.sockets[id];
    if (entry.ws) {
      k2cWs.detach(entry.ws);
      if (entry.ws.readyState < 2) {
        try { entry.ws.close(1000, ''); } catch (e) { }
      }
    }
  }
};

mergeInto(LibraryManager.library, LibraryK2cWs);
