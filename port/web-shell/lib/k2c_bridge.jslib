// SPDX-License-Identifier: AGPL-3.0-or-later
//
// k2c_bridge.jslib: the mod's bridge to the page (linked with --js-library; Emscripten 3.1.39,
// Unity 6000.3). The C# side is port/mod/K2C.Mod/Web/WebNative.cs (only in the web build of the mod),
// reached through port/mod/K2C.Mod/Browser/WebPage.cs. All functions run on the page's main thread.
//
// ---- What the page provides (before createUnityInstance) ------------------------------------------
//
//   config.k2cConfig = { K2C_AUTOMATION: "<port>:sha256=<hex>", K2C_RELAY: "wss://...",
//                        K2C_PLAYER_NAME: "...", K2C_TOUCH: "0" | "1", K2C_FPS: "30",
//                        K2C_MUTE: "1", K2C_NET_PENDING_TIMEOUT: "...", ... }
//       Plain object of strings, the same names the desktop rig uses as environment variables.
//       Read by the mod through ModEnv.Get, so every existing setting works unchanged. A missing
//       name is "not set". K2C_TOUCH: "1" forces the phone look and touch controls, "0" forces
//       the desktop look; unset decides from the device (touch screen with a coarse pointer).
//       K2C_FPS (15..240) sets Application.targetFrameRate; unset leaves the browser's animation
//       frame in charge (the default, and what a page should normally do).
//   config.autoSyncPersistentDataPath = true
//       Unity then copies the data folder to IndexedDB after each file closes. The mod also asks
//       for syncs itself (after saves), so a page without it still keeps the saves.
//   config.k2cOnMessage = function (text) { ... }      (optional; may be set later on Module)
//       Receives the mod's messages, one line each: a word, then a space and a JSON object.
//         state {"where":"menu"|"game","day":N,"save_exists":bool,"data_path":"/idbfs/<hash>",
//                "saves_frozen":bool,"touch":bool}
//             once at start-up (after the "[k2c-web] boot:" log line), whenever the player goes
//             between the menus and a game, and as the answer to "state". day is -1 outside a
//             game. The saves are the files in <data_path>/Release/.
//         saved {"result":"written"|"unchanged"|"skipped"|"failed"|"frozen","reason":"...",
//                "synced":bool,"sync_error":"..."}
//             answer to "save", sent once the IndexedDB copy is written (or failed, or after 15 s).
//             "skipped": the game would not save now (not in a game, a network client, the
//             game's own save under way, a boat leaving, a cave...); reason says which.
//         frozen {"agent":"...","data_path":"..."}
//             answer to "freeze-saves".
//         paused {"result":"menu"|"already"|"no","reason":"..."}
//             answer to "pause": "menu" the pause menu was asked for; "already" the game is not
//             being played just now; "no" no game, or another player is online (it goes on).
//         error {"message":"unknown command","command":"..."}
//         quit
//             the game's own quit (SAVE + QUIT in the pause menu). The page decides what to do
//             (for example reload). Without k2cOnMessage the page is reloaded after a sync.
//
// ---- What the page may call (on the unityInstance.Module object) -----------------------------------
//
//   Module.k2cPost(text)
//       Queues one command; the mod reads the queue once per frame (so not while the tab is
//       hidden). Commands, first word of the text, case-insensitive:
//         save          save the game now under the rules of the Android background save, then
//                       sync; answered by "saved".
//         freeze-saves  from now on nothing the game writes reaches the data folder (for the rest
//                       of this page's life); answered by "frozen". Send it before writing
//                       imported save files into <data_path>/Release/, then sync and reload.
//         state         answered by "state".
//         pause         open the game's pause menu (the page's own menu opened, or a phone was
//                       turned upright); answered by "paused".
//
// ---- What the bridge does by itself ------------------------------------------------------------------
//
//   visibilitychange (hidden), pagehide, freeze: the mod is called at once, inside the event,
//   saves the game if it may (and on a phone opens the pause menu, as the Android port does), and
//   an IndexedDB sync is started. visibilitychange (visible), pageshow, resume: the mod is told.
//
// ---- Functions for the C# side (all prefixed K2C_) -----------------------------------------------------
//
//   (the page may call Module.k2cStorage(): {started, done, pending, error, freshened, held} of the
//   writes to IndexedDB; freshened counts files given a newer time so that they are stored,
//   K2C.freshen; held counts stores that waited for the stored files to finish loading)
//   K2C_ConfigGet(name) -> string|null      Module.k2cConfig[name] as a string, null when absent
//   K2C_FsSync() -> ticket                  start a sync of the data folder to IndexedDB, or join
//                                           the next one when a sync is running
//   K2C_FsSyncStatus(ticket) -> int         0 running or waiting, 1 done, 2 failed, -1 unknown
//   K2C_FsSyncError() -> string|null        the last sync error
//   K2C_PageVisible() -> 0|1                document.visibilityState is not "hidden"
//   K2C_PageHideCount() -> int              hidden / pagehide / freeze events so far
//   K2C_PageNext() -> string|null           next queued page command
//   K2C_PageSend(text) -> 0|1               hand a message to Module.k2cOnMessage (0: none set)
//   K2C_PageQuit()                          "quit" to the page, or sync and reload
//   K2C_SetPageEventCallback(cb)            cb(kind): 1 hidden, 2 pagehide, 3 freeze, 4 visible
//   K2C_MaxTouchPoints() -> int             navigator.maxTouchPoints
//   K2C_PointerCoarse() -> 0|1              matchMedia("(pointer: coarse)")
//   K2C_DevicePixelRatio() -> double        window.devicePixelRatio
//   K2C_CanvasBufferScale() -> double       canvas.width / its CSS width (0 when unknown)
//   K2C_Fullscreen() -> 0|1                 document.fullscreenElement is set

var K2CBridge = {
  $K2C__deps: ['$FS', '$IDBFS', '$lengthBytesUTF8', '$stringToUTF8', 'malloc'],
  $K2C__postset: 'K2C.install();',
  $K2C: {
    commands: [],
    hideCount: 0,
    fire: null,
    installed: false,
    sync: { running: false, again: false, seq: 0, done: 0, results: {}, error: null },
    stores: { started: 0, done: 0, error: null },

    // A new C string for the C# side (il2cpp frees it), or 0 for null.
    str: function (value) {
      if (value === null || value === undefined) return 0;
      value = String(value);
      var size = lengthBytesUTF8(value) + 1;
      var pointer = _malloc(size);
      stringToUTF8(value, pointer, size);
      return pointer;
    },

    install: function () {
      if (K2C.installed) return;
      K2C.installed = true;
      Module.k2cPost = function (text) {
        K2C.commands.push(String(text));
        if (K2C.commands.length > 256) K2C.commands.shift();
      };
      // How far the storing of the data folder in IndexedDB has come, whoever asked for it (this
      // library, or the engine's own "persist when a written file is closed"): writes started
      // and finished so far, whether one is running or waiting to start, the last error. The
      // page shows it; tests wait on it.
      Module.k2cStorage = function () {
        var stores = K2C.stores, mount = Module.__unityIdbfsMount && Module.__unityIdbfsMount.mount;
        return { started: stores.started, done: stores.done, error: stores.error, freshened: K2C.freshened,
                 held: K2C.held,
                 pending: stores.started > stores.done || K2C.sync.running || K2C.waiting.length > 0 ||
                          !!(mount && mount.idbPersistState) };
      };
      if (!Module['preRun']) Module['preRun'] = [];
      else if (typeof Module['preRun'] === 'function') Module['preRun'] = [Module['preRun']];
      Module['preRun'].push(function () {
        if (typeof IDBFS === 'undefined' || !IDBFS.syncfs) return;
        var syncfs = IDBFS.syncfs;
        IDBFS.syncfs = function (mount, populate, callback) {
          if (populate) {
            // Loading the stored files at start. Each file loaded counts as a write for the
            // engine's "persist after a write" (autoSyncPersistentDataPath), which starts a store
            // on a zero timer: run while the loading is half done, that store saw only the files
            // loaded so far and deleted the others from IndexedDB (they stayed in memory, so the
            // game ran on; the stored copy lost the save until the next
            // store). Stores asked for meanwhile wait until the loading is complete.
            K2C.loading++;
            return syncfs.call(IDBFS, mount, populate, function (error) {
              K2C.loading--;
              if (callback) callback(error);
              if (K2C.loading === 0) K2C.waiting.splice(0).forEach(function (store) { store(); });
            });
          }
          if (K2C.loading > 0) {
            K2C.held++;
            K2C.waiting.push(function () { IDBFS.syncfs(mount, populate, callback); });
            return;
          }
          var snapshot = K2C.freshen(mount);
          K2C.stores.started++;
          return syncfs.call(IDBFS, mount, populate, function (error) {
            K2C.stores.done++;
            if (error) K2C.unfreshen(snapshot);
            if (error) K2C.stores.error = String((error && error.message) || error);
            if (callback) callback(error);
          });
        };
      });
      if (typeof document === 'undefined') return;
      document.addEventListener('visibilitychange', function () {
        if (document.visibilityState === 'hidden') K2C.hidden(1);
        else K2C.shown();
      });
      window.addEventListener('pagehide', function () { K2C.hidden(2); });
      document.addEventListener('freeze', function () { K2C.hidden(3); });
      document.addEventListener('resume', function () { K2C.shown(); });
      window.addEventListener('pageshow', function (event) { if (event.persisted) K2C.shown(); });
    },

    // IDBFS stores a file only when its time differs from the stored copy's. The game's save
    // agent copies its file into place (File.Copy), which keeps the time in whole seconds, so a
    // save made within the same second as the stored one kept that time and was not stored (a
    // reload lost it). Before each store: a file whose contents changed since the last store
    // (another node, another buffer or another length) while its time did not move forward gets
    // the current time. Files are compared by path with what the last store saw.
    seen: {},
    freshened: 0,
    loading: 0,      // loads of the stored files (IDBFS populate) running
    waiting: [],     // stores asked for during a load, run when it ends
    held: 0,         // how many stores had to wait so
    freshen: function (mount) {
      var root = mount && mount.mountpoint;
      if (!root || typeof FS === 'undefined' || !FS.lookupPath) return;
      var before = K2C.seen, now = {}, clock = Date.now(), check = [root];
      try {
        while (check.length) {
          var path = check.pop();
          var node = FS.lookupPath(path).node;
          if (FS.isDir(node.mode)) {
            FS.readdir(path).forEach(function (name) {
              if (name !== '.' && name !== '..') check.push(path === '/' ? '/' + name : path + '/' + name);
            });
            continue;
          }
          if (!FS.isFile(node.mode)) continue;
          var time = FS.stat(path).mtime.getTime(), last = before[path];
          if (last && time <= last.time &&
              (last.node !== node || last.contents !== node.contents || last.used !== node.usedBytes)) {
            time = Math.max(clock, last.time + 1);
            FS.utime(path, time, time);
            K2C.freshened++;
          }
          now[path] = { node: node, contents: node.contents, used: node.usedBytes, time: time };
        }
      } catch (error) {
        console.warn('[k2c] could not check the files before storing them: ' + error);
        return null;
      }
      K2C.seen = now;
      return { before: before, now: now };
    },

    // A store that failed: the next one compares with what the last good store saw.
    unfreshen: function (snapshot) {
      if (snapshot && K2C.seen === snapshot.now) K2C.seen = snapshot.before;
    },

    call: function (kind) {
      if (!K2C.fire) return;
      try {
        K2C.fire(kind);
      } catch (error) {
        console.error('[k2c] page event ' + kind + ' failed in the game: ' + error);
      }
    },

    hidden: function (kind) {
      K2C.hideCount++;
      K2C.call(kind);
      K2C.syncRequest();
    },

    shown: function () {
      K2C.call(4);
    },

    syncStart: function () {
      var state = K2C.sync;
      state.running = true;
      state.again = false;
      var seq = ++state.seq;
      var finish = function (error) {
        state.running = false;
        state.done = seq;
        state.results[seq] = error ? 2 : 1;
        delete state.results[seq - 64];
        if (error) {
          state.error = String((error && error.message) || error);
          console.warn('[k2c] IndexedDB sync failed: ' + state.error);
        }
        if (state.again) K2C.syncStart();
      };
      try {
        // Only Unity's /idbfs mount when it is known (IdbFs.js keeps it on Module), else every mount.
        var mount = Module.__unityIdbfsMount;
        if (mount && typeof IDBFS !== 'undefined' && IDBFS.syncfs) IDBFS.syncfs(mount.mount, false, finish);
        else FS.syncfs(false, finish);
      } catch (error) {
        finish(error);
      }
    },

    // Starts a sync now (not on a timer: in pagehide a timer may never run), or marks that one
    // more is needed after the running one. Returns the number of the sync that will cover
    // everything written so far.
    syncRequest: function () {
      var state = K2C.sync;
      if (!state.running) {
        K2C.syncStart();
        return state.seq;
      }
      state.again = true;
      return state.seq + 1;
    }
  },

  K2C_ConfigGet__deps: ['$K2C', '$UTF8ToString'],
  K2C_ConfigGet__sig: 'ii',
  K2C_ConfigGet: function (name) {
    var key = UTF8ToString(name);
    var config = Module.k2cConfig;
    if (!config || typeof config !== 'object' || !Object.prototype.hasOwnProperty.call(config, key)) return 0;
    var value = config[key];
    if (value === null || value === undefined) return 0;
    return K2C.str(String(value));
  },

  K2C_FsSync__deps: ['$K2C'],
  K2C_FsSync__sig: 'i',
  K2C_FsSync: function () {
    return K2C.syncRequest();
  },

  K2C_FsSyncStatus__deps: ['$K2C'],
  K2C_FsSyncStatus__sig: 'ii',
  K2C_FsSyncStatus: function (ticket) {
    var state = K2C.sync;
    if (ticket <= 0 || ticket > state.seq + 1) return -1;
    if (ticket > state.done) return 0;
    var result = state.results[ticket];
    return result === undefined ? -1 : result;
  },

  K2C_FsSyncError__deps: ['$K2C'],
  K2C_FsSyncError__sig: 'i',
  K2C_FsSyncError: function () {
    return K2C.str(K2C.sync.error);
  },

  K2C_PageVisible__deps: ['$K2C'],
  K2C_PageVisible__sig: 'i',
  K2C_PageVisible: function () {
    return typeof document === 'undefined' || document.visibilityState !== 'hidden' ? 1 : 0;
  },

  K2C_PageHideCount__deps: ['$K2C'],
  K2C_PageHideCount__sig: 'i',
  K2C_PageHideCount: function () {
    return K2C.hideCount;
  },

  K2C_PageNext__deps: ['$K2C'],
  K2C_PageNext__sig: 'i',
  K2C_PageNext: function () {
    return K2C.commands.length ? K2C.str(K2C.commands.shift()) : 0;
  },

  K2C_PageSend__deps: ['$K2C', '$UTF8ToString'],
  K2C_PageSend__sig: 'ii',
  K2C_PageSend: function (text) {
    if (typeof Module.k2cOnMessage !== 'function') return 0;
    try {
      Module.k2cOnMessage(UTF8ToString(text));
    } catch (error) {
      console.error('[k2c] k2cOnMessage threw: ' + error);
    }
    return 1;
  },

  K2C_PageQuit__deps: ['$K2C'],
  K2C_PageQuit__sig: 'v',
  K2C_PageQuit: function () {
    if (typeof Module.k2cOnMessage === 'function') {
      try {
        Module.k2cOnMessage('quit');
        return;
      } catch (error) {
        console.error('[k2c] k2cOnMessage threw on quit: ' + error);
      }
    }
    // No page handler: store the data folder, then reload (back to the title screen).
    var ticket = K2C.syncRequest();
    var started = Date.now();
    var timer = setInterval(function () {
      if (K2C.sync.done >= ticket || Date.now() - started > 5000) {
        clearInterval(timer);
        location.reload();
      }
    }, 50);
  },

  K2C_SetPageEventCallback__deps: ['$K2C'],
  K2C_SetPageEventCallback__sig: 'vi',
  K2C_SetPageEventCallback: function (callback) {
    K2C.fire = function (kind) {
      {{{ makeDynCall('vi', 'callback') }}}(kind);
    };
  },

  K2C_MaxTouchPoints__sig: 'i',
  K2C_MaxTouchPoints: function () {
    return (typeof navigator !== 'undefined' && navigator.maxTouchPoints) | 0;
  },

  K2C_PointerCoarse__sig: 'i',
  K2C_PointerCoarse: function () {
    try {
      return typeof matchMedia === 'function' && matchMedia('(pointer: coarse)').matches ? 1 : 0;
    } catch (error) {
      return 0;
    }
  },

  K2C_DevicePixelRatio__sig: 'd',
  K2C_DevicePixelRatio: function () {
    return (typeof window !== 'undefined' && window.devicePixelRatio) || 1;
  },

  K2C_CanvasBufferScale__sig: 'd',
  K2C_CanvasBufferScale: function () {
    var canvas = Module.canvas;
    if (!canvas || !canvas.getBoundingClientRect) return 0;
    var rect = canvas.getBoundingClientRect();
    return rect.width > 0 ? canvas.width / rect.width : 0;
  },

  K2C_Fullscreen__sig: 'i',
  K2C_Fullscreen: function () {
    return typeof document !== 'undefined' && (document.fullscreenElement || document.webkitFullscreenElement) ? 1 : 0;
  }
};

mergeInto(LibraryManager.library, K2CBridge);
