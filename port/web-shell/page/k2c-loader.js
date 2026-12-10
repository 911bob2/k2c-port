// SPDX-License-Identifier: AGPL-3.0-or-later
//
// Loads and starts the browser build.
//
// The build folder holds k2c-build.json, which names everything else (docs/port/web-port.md,
// "Formats"). This script downloads the code and the data pack with one progress bar, hands
// the engine what it expects from a page (the fields Unity's JavaScript libraries read from
// the module object), and starts it when the player presses Play: browsers allow sound and
// full screen only after a gesture.
//
// Everything the tests and the benchmark need from outside is on window.k2c.
'use strict';
(function () {
  var LOOPBACK = /^(localhost|127\.0\.0\.1|\[::1\])$/.test(location.hostname);
  var MAX_HEIGHT = { desktop: 1440, mobile: 900 };    // drawing-buffer height the canvas is capped at
  var PART_FETCHES = 4;
  var LOG_LINES = 500;

  var element = function (id) { return document.getElementById(id); };
  var canvas = element('k2c-canvas');
  var k2c = window.k2c = {
    state: 'loading',          // loading, ready (waiting for Play), starting, running, failed
    marks: {},                 // milliseconds since navigation start
    log: [],                   // the last console lines of the page and the engine
    build: null,
    config: {},
    module: null,
    error: null,
    messages: [],              // what the game sent through Module.k2cOnMessage
    before: [],                // promises the engine waits for before it starts (other page scripts)
  };

  function mark(name) { k2c.marks[name] = Math.round(performance.now()); }

  // The state is also on the document element (data-k2c-state), for the style sheet: the
  // "turn your phone" overlay shows only over a running game.
  function setState(state) {
    k2c.state = state;
    document.documentElement.setAttribute('data-k2c-state', state);
  }
  setState('loading');

  function remember(level, text) {
    k2c.log.push(level + ': ' + text);
    if (k2c.log.length > LOG_LINES) k2c.log.shift();
  }

  function status(text) { element('k2c-status').textContent = text; }

  // An error with a kind: 'browser' (this browser cannot run the game), 'download' (a file of
  // the game did not arrive). Anything else is the game's own failure.
  function problem(kind, message) {
    var error = new Error(message);
    error.k2cKind = kind;
    return error;
  }

  // What the player reads when the game cannot go on: one sentence of what happened, what to do,
  // a Reload button where reloading can help, and the technical text folded away under Details.
  var FAILURES = {
    browser: { advice: 'Open the game in a current Chrome, Edge, Firefox or Safari.', reload: false },
    download: { said: 'The game\'s files could not be downloaded.',
                advice: 'Check the connection and reload. If it keeps failing, the game on this server may be in ' +
                        'the middle of an update: try again in a few minutes.', reload: true },
    start: { said: 'The game could not start.',
             advice: 'Reload the page. If it keeps failing, open Details below and send what it says with a bug report.',
             reload: true },
    stopped: { said: 'The game stopped because of an error.',
               advice: 'Reload the page; the game continues from its last save. If it keeps happening, open Details ' +
                       'below and send what it says with a bug report.', reload: true },
  };

  // The engine's libraries report what they were given as text (the data pack's mount says why
  // the pack did not arrive), so a download's failure is known by its words too.
  var DOWNLOAD_WORDS = /: HTTP \d{3}\b|bytes arrived|more than the expected|could not be loaded|failed to fetch|networkerror|network error/i;

  function failureKind(error) {
    if (error && error.k2cKind) return error.k2cKind;
    if (DOWNLOAD_WORDS.test(String(error && error.message || error))) return 'download';
    return k2c.state === 'running' ? 'stopped' : 'start';
  }

  function fail(error) {
    var text = String(error && error.message || error);
    if (k2c.state === 'failed') return;
    var kind = failureKind(error);
    var failure = FAILURES[kind];
    setState('failed');
    k2c.error = text;
    k2c.failure = kind;
    remember('error', text);
    console.error('k2c: ' + text);
    var cover = element('k2c-cover');
    cover.hidden = false;
    cover.classList.add('k2c-failed');
    element('k2c-play-row').hidden = true;
    element('k2c-bar').hidden = true;
    element('k2c-menu-button').hidden = true;
    status(failure.said || text);
    element('k2c-advice').textContent = failure.advice;
    element('k2c-reload-row').hidden = !failure.reload;
    element('k2c-failure').hidden = false;
    // The details: the error, then the last lines of the log without the ones that only say it
    // again (the line just remembered, the same rejection seen as unhandled).
    var log = k2c.log.filter(function (line) {
      var said = line.replace(/^\w+: (unhandled: )?/, '');
      return said && text.indexOf(said) < 0;
    }).slice(-12);
    var box = element('k2c-error');
    box.hidden = false;
    box.textContent = text + (log.length ? '\n\n' + log.join('\n') : '');
    if (failure.reload && keyboardUsed) element('k2c-reload').focus({ preventScroll: true });
  }

  element('k2c-reload').addEventListener('click', function () { location.reload(); });

  window.addEventListener('error', function (event) { remember('error', event.message || 'script error'); });
  window.addEventListener('unhandledrejection', function (event) {
    remember('error', 'unhandled: ' + (event.reason && event.reason.message || event.reason));
  });

  // -- what this browser is and can do ------------------------------------------------------

  function wasmFeature(bytes) {
    try { return WebAssembly.validate(new Uint8Array(bytes)); } catch (error) { return false; }
  }

  function supportProblem() {
    if (typeof WebAssembly !== 'object' || !WebAssembly.compileStreaming) return 'WebAssembly is not available.';
    // Smallest modules that use each feature the build is compiled with: exception handling,
    // 128-bit SIMD, bulk memory operations.
    var head = [0, 97, 115, 109, 1, 0, 0, 0];
    if (!wasmFeature(head.concat([1, 4, 1, 96, 0, 0, 3, 2, 1, 0, 10, 8, 1, 6, 0, 6, 64, 25, 11, 11])) ||
        !wasmFeature(head.concat([1, 5, 1, 96, 0, 1, 123, 3, 2, 1, 0, 10, 10, 1, 8, 0, 65, 0, 253, 15, 253, 98, 11])) ||
        !wasmFeature(head.concat([1, 4, 1, 96, 0, 0, 3, 2, 1, 0, 5, 3, 1, 0, 1, 10, 14, 1, 12, 0, 65, 0, 65, 0, 65, 0, 252, 10, 0, 0, 11])) ||
        typeof BigInt64Array === 'undefined') {
      return 'This browser is too old for the game (it needs Chrome 91, Firefox 89, Safari 16.4 or newer).';
    }
    var probe = document.createElement('canvas').getContext('webgl2');
    if (!probe) return 'WebGL 2 is not available in this browser (it may be switched off, or the graphics driver is blocked).';
    k2c.gpu = '';
    var info = probe.getExtension('WEBGL_debug_renderer_info');
    if (info) k2c.gpu = String(probe.getParameter(info.UNMASKED_RENDERER_WEBGL) || '');
    // Whether this WebGL samples ASTC textures (the build may have a data pack that uses them).
    k2c.astc = (probe.getSupportedExtensions() || []).indexOf('WEBGL_compressed_texture_astc') >= 0;
    var lose = probe.getExtension('WEBGL_lose_context');
    if (lose) lose.loseContext();
    return null;
  }

  function systemInfo() {
    var agent = navigator.userAgent, match;
    var browser = 'Unknown', version = '';
    var browsers = [['Edge', /Edg(?:e|A|iOS)?\/([\d.]+)/], ['Opera', /OPR\/([\d.]+)/], ['Firefox', /Firefox\/([\d.]+)/],
                    ['Chrome', /(?:Chrome|CriOS)\/([\d.]+)/], ['Safari', /Version\/([\d.]+).*Safari/]];
    for (var i = 0; i < browsers.length; i++) {
      match = agent.match(browsers[i][1]);
      if (match) { browser = browsers[i][0]; version = match[1]; break; }
    }
    var os = 'Unknown', osVersion = '';
    var systems = [['Android', /Android ([\d.]+)/], ['iPhoneOS', /iPhone OS ([\d_]+)/], ['iPadOS', /iPad.*OS ([\d_]+)/],
                   ['Windows', /Windows NT ([\d.]+)/], ['MacOS', /Mac OS X ([\d_.]+)/], ['Linux', /(?:Linux|X11)()/]];
    for (i = 0; i < systems.length; i++) {
      match = agent.match(systems[i][1]);
      if (match) { os = systems[i][0]; osVersion = match[1].replace(/_/g, '.'); break; }
    }
    if (os === 'MacOS' && navigator.maxTouchPoints > 1) os = 'iPadOS';    // iPads present themselves as Macs
    var mobile = /Android|iPhone|iPad|iPod|Mobile/.test(agent) || os === 'iPadOS';
    return {
      width: screen.width, height: screen.height, userAgent: agent, browser: browser, browserVersion: version,
      mobile: mobile, os: os, osVersion: osVersion, gpu: k2c.gpu || 'Unknown', language: navigator.language || 'en',
      hasWebGL: 2, hasWebGPU: false, hasCursorLock: !!document.body.requestPointerLock,
      hasFullscreen: !!(document.body.requestFullscreen || document.body.webkitRequestFullscreen),
      hasThreads: false, hasWasm: true, hasWasm2023: true, hasWasmThreads: false,
    };
  }

  // -- settings ---------------------------------------------------------------------------

  // The build's defaults, and K2C_* query parameters when the page is served from this machine.
  // A page on any other host ignores the query, so a link cannot change somebody's relay or
  // point their game at a test controller.
  function settings(build) {
    var config = {};
    var defaults = build.config || {};
    Object.keys(defaults).forEach(function (name) { config[name] = String(defaults[name]); });
    if (LOOPBACK) {
      new URLSearchParams(location.search).forEach(function (value, name) {
        if (/^K2C_[A-Z0-9_]+$/.test(name)) config[name] = value;
      });
    }
    return config;
  }

  // Which data pack to load: the build's plain one, or its ASTC one (textures stored as ASTC 4x4,
  // a quarter of the graphics memory) when this browser's WebGL has WEBGL_compressed_texture_astc.
  // The setting K2C_TEXTURES=plain|astc forces the choice; asked for a pack the build does not
  // have, the page takes the plain one.
  function texturePack(build) {
    var packs = build.packs || {};
    var wanted = k2c.config.K2C_TEXTURES;
    var choice = wanted === 'plain' || wanted === 'astc' ? wanted : (packs.astc && k2c.astc ? 'astc' : 'plain');
    if (choice === 'astc' && !packs.astc) {
      remember('log', 'k2c: this build has no ASTC data pack; the plain one is loaded');
      choice = 'plain';
    }
    k2c.textures = choice;
    return choice === 'astc' ? packs.astc : build.pack;
  }

  // -- downloads ---------------------------------------------------------------------------

  var progress = { total: 0, done: 0, said: '' };
  var MB = 1000 * 1000;

  // "Loading 43%, 41 of 95 MB": the download as the bar shows it. The total grows once the data
  // pack's index has arrived (it names the pack's parts).
  function loadingText(done, total) {
    if (!total) return 'Loading';
    var share = Math.min(1, done / total);
    var whole = Math.max(1, Math.round(total / MB));
    return 'Loading ' + Math.floor(share * 100) + '%, ' + Math.min(whole, Math.round(done / MB)) + ' of ' + whole + ' MB';
  }
  k2c.loadingText = loadingText;          // for the tests

  function advance(bytes) {
    progress.done += bytes;
    var share = progress.total ? Math.min(1, progress.done / progress.total) : 0;
    element('k2c-fill').style.width = (share * 100).toFixed(1) + '%';
    element('k2c-bar').setAttribute('aria-valuenow', Math.round(share * 100));
    var said = loadingText(progress.done, progress.total);
    if (said !== progress.said && k2c.state === 'loading') {
      progress.said = said;
      status(said);
    }
  }

  function request(url) {
    return fetch(url).catch(function (error) {
      throw problem('download', url + ': ' + (error && error.message || error));
    }).then(function (response) {
      if (!response.ok) throw problem('download', url + ': HTTP ' + response.status);
      return response;
    });
  }

  // The response's bytes, counted as they arrive, in a buffer of the size the build recorded.
  function download(url, bytes) {
    return request(url).then(function (response) {
      var reader = response.body.getReader(), data = new Uint8Array(bytes), at = 0;
      function next() {
        return reader.read().then(function (step) {
          if (step.done) {
            if (at !== bytes) throw problem('download', url + ': ' + at + ' bytes arrived, ' + bytes + ' expected');
            return data;
          }
          if (at + step.value.length > bytes) throw problem('download', url + ': more than the expected ' + bytes + ' bytes');
          data.set(step.value, at);
          at += step.value.length;
          advance(step.value.length);
          return next();
        });
      }
      return next();
    });
  }

  function downloadPack(base, indexUrl) {
    return request(base + indexUrl).then(function (response) { return response.json(); }).then(function (index) {
      if (index.format !== 1) throw new Error('unknown data pack format ' + index.format);
      var folder = (base + indexUrl).replace(/[^/]*$/, '');
      var parts = new Array(index.parts.length), next = 0;
      index.parts.forEach(function (part) { progress.total += part.bytes; });
      advance(0);
      function worker() {
        if (next >= index.parts.length) return Promise.resolve();
        var number = next++;
        return download(folder + index.parts[number].name, index.parts[number].bytes).then(function (data) {
          parts[number] = data;
          return worker();
        });
      }
      var workers = [];
      for (var i = 0; i < PART_FETCHES; i++) workers.push(worker());
      return Promise.all(workers).then(function () {
        mark('pack');
        return { index: index, parts: parts };
      });
    });
  }

  // The code, compiled while it downloads, with its bytes counted for the bar.
  function compile(url) {
    return request(url).then(function (response) {
      var counted = response.body.pipeThrough(new TransformStream({
        transform: function (chunk, controller) { advance(chunk.length); controller.enqueue(chunk); },
      }));
      return WebAssembly.compileStreaming(new Response(counted, { headers: { 'Content-Type': 'application/wasm' } }));
    }).then(function (module) { mark('code'); return module; });
  }

  // In the Play page's frame the framework comes from the picked file as a blob: URL (k2c-host.js).
  function script(url) {
    var host = window.k2cHost;
    var source = host && host.active ? host.scriptUrl(url).catch(function (error) {
      throw problem('download', url + ': ' + (error && error.message || error));
    }) : Promise.resolve(url);
    return source.then(function (src) { return new Promise(function (resolve, reject) {
      var tag = document.createElement('script');
      tag.src = src;
      tag.onload = resolve;
      tag.onerror = function () { reject(problem('download', url + ' could not be loaded')); };
      document.body.appendChild(tag);
    }); });
  }

  // -- the canvas ---------------------------------------------------------------------------

  // The engine draws at the canvas's CSS size times Module.devicePixelRatio. Phones report
  // ratios of 2 to 4; pixel art gains nothing from that and the fill rate pays for it, so the
  // drawing buffer's short side (its height in landscape; a phone held upright counts the same)
  // is kept within the limit. Under the limit the buffer is drawn at the device's own pixels;
  // over it, the buffer is the device's pixels divided by a whole number, so that the browser
  // stretches each buffer pixel over 2, 3, ... device pixels alike: a stretch by 1.2, say,
  // draws the game's pixel strokes 4 and 5 device pixels wide by turns.
  function chooseRatio(device, shortSide, limit) {
    device = device > 0 ? device : 1;
    shortSide = Math.max(1, shortSide);
    if (device * shortSide <= limit + 0.5) return device;
    var steps = Math.ceil(device * shortSide / limit - 1e-9);
    return device / steps;
  }
  k2c.chooseRatio = chooseRatio;          // for the tests

  function pixelRatio(mobile) {
    var forced = Number(k2c.config.K2C_PIXEL_RATIO);
    if (forced > 0) return forced;
    var limit = Number(k2c.config.K2C_MAX_HEIGHT) || (mobile ? MAX_HEIGHT.mobile : MAX_HEIGHT.desktop);
    var width = canvas.clientWidth || window.innerWidth, height = canvas.clientHeight || window.innerHeight;
    return chooseRatio(window.devicePixelRatio || 1, Math.min(width, height), limit);
  }

  // -- start ---------------------------------------------------------------------------------

  function moduleFor(build, base, code, pack, audio, released) {
    var info = systemInfo();
    var intervals = {};
    var module = {
      canvas: canvas,
      webglContextAttributes: { preserveDrawingBuffer: false, powerPreference: 'high-performance' },
      devicePixelRatio: pixelRatio(info.mobile),
      matchWebGLToCanvasSize: true,
      streamingAssetsUrl: new URL('StreamingAssets', document.baseURI).href,
      companyName: build.company || 'k2c',
      productName: build.product || 'k2c',
      productVersion: build.game_version || '0',
      autoSyncPersistentDataPath: true,
      wasmFileSize: build.wasm_bytes,
      SystemInfo: info,
      preRun: [],
      postRun: [function () { mark('runtime'); }],
      deinitializers: [],
      print: function (text) { remember('log', text); console.log(text); },
      printErr: function (text) { remember('error', text); console.error(text); },
      locateFile: function (name) { return /\.wasm$/.test(name) ? base + build.wasm : base + name; },
      // The code is compiled already; the runtime only has to instantiate it with its imports.
      instantiateWasm: function (imports, received) {
        code.then(function (compiled) { return WebAssembly.instantiate(compiled, imports); })
            .then(function (instance) { mark('instance'); received(instance); })
            .catch(fail);
        return {};
      },
      setInterval: function (callback, delay) {
        var id = window.setInterval(callback, delay);
        intervals[id] = true;
        return id;
      },
      clearInterval: function (id) { delete intervals[id]; window.clearInterval(id); },
      errorHandler: function (error) { fail(error); return true; },
      abortHandler: function (message) { fail(message); return true; },
      startupErrorHandler: fail,
      // The port's own fields (port/web-shell/lib/*.js and the mod's bridge read them).
      k2cConfig: k2c.config,
      k2cPack: pack,
      k2cAudio: audio,
      k2cFail: fail,
      k2cOnMessage: function (text) {
        k2c.messages.push(text);
        if (k2c.messages.length > 200) k2c.messages.shift();
        window.dispatchEvent(new CustomEvent('k2c-message', { detail: text }));
      },
    };
    // The engine's main function waits for Play.
    module.preRun.push(function () {
      module.addRunDependency('k2c-play');
      released.then(function () { module.removeRunDependency('k2c-play'); });
    });
    window.addEventListener('resize', function () { module.devicePixelRatio = pixelRatio(info.mobile); });
    ['contextmenu', 'dragstart'].forEach(function (name) {
      canvas.addEventListener(name, function (event) { event.preventDefault(); });
    });
    return module;
  }

  // What other scripts of the page put in k2c.before is done before the engine mounts its file
  // system; every script of the document has run once the document is parsed. (In the Play page's
  // frame the stored files arrive with k2c-host.js's welcome, which IndexedDB's open waits for.)
  function stepsBefore() {
    var parsed = document.readyState !== 'loading' ? Promise.resolve()
      : new Promise(function (resolve) { document.addEventListener('DOMContentLoaded', resolve, { once: true }); });
    return parsed.then(function () { return Promise.all(k2c.before); });
  }

  function begin() {
    mark('script');
    var host = window.k2cHost;
    if (host && host.problem === 'alone') return;           // on its way to the Play page
    if (host && host.problem) return fail(problem('browser', host.problem));
    var unsupported = supportProblem();
    if (unsupported) return fail(problem('browser', unsupported));
    var base = new URL('.', document.baseURI).href;
    var release;
    var released = new Promise(function (resolve) { release = resolve; });

    request(base + 'k2c-build.json?' + Date.now()).then(function (response) { return response.json(); }).then(function (build) {
      if (build.format !== 1) throw new Error('unknown build format ' + build.format);
      k2c.build = build;
      k2c.config = settings(build);
      progress.total += build.wasm_bytes;
      var code = compile(base + build.wasm);
      var pack = downloadPack(base, texturePack(build));
      var audio = !build.audio ? Promise.resolve(null)
        : request(base + build.audio).then(function (response) { return response.json(); }).then(function (list) {
            list.base = (base + build.audio).replace(/[^/]*$/, '');
            if (Number(k2c.config.K2C_AUDIO_DECODE_LIMIT) >= 0 && k2c.config.K2C_AUDIO_DECODE_LIMIT !== undefined) {
              list.decodeLimit = Number(k2c.config.K2C_AUDIO_DECODE_LIMIT);
            }
            return list;
          });
      return Promise.all([audio, script(base + build.framework), stepsBefore()]).then(function (loaded) {
        if (typeof unityFramework !== 'function') throw new Error('the framework script did not define its entry point');
        var module = k2c.module = moduleFor(build, base, code, pack, loaded[0], released);
        unityFramework(module);                 // runs the pre-run steps now; main waits for the pack and for Play
        return Promise.all([code, pack]).then(function () { return module; });
      });
    }).then(function (module) {
      mark('downloaded');
      setState('ready');
      status('');
      element('k2c-bar').hidden = true;
      var play = element('k2c-play'), row = element('k2c-play-row');
      var start = function () {
        if (k2c.state !== 'ready') return;
        setState('starting');
        mark('play');
        row.hidden = true;
        status('Starting');
        if (navigator.storage && navigator.storage.persist) navigator.storage.persist().catch(function () {});
        release();
        module.WebPlayer.WaitForInitialization().then(function () {
          if (k2c.state === 'failed') return;
          mark('running');
          setState('running');
          element('k2c-cover').hidden = true;
          element('k2c-menu-button').hidden = false;
          canvas.focus();
          window.dispatchEvent(new Event('k2c-running'));
        });
      };
      if (k2c.config.K2C_AUTOSTART === '1') return start();
      row.hidden = false;
      play.addEventListener('click', start);
      // Play takes the keyboard focus only for a player who uses the keyboard: focused by the
      // page before any key, the browser would draw its focus ring around it for a mouse or a
      // finger too. Enter or Space on the cover starts the game as a click would.
      if (keyboardUsed) play.focus();
      window.addEventListener('keydown', function onKey(event) {
        if (k2c.state !== 'ready') return window.removeEventListener('keydown', onKey, true);
        if (document.activeElement === play) return;
        if (event.key === 'Enter' || event.key === ' ' || event.key === 'Tab') {
          event.preventDefault();
          play.focus();
          if (event.key !== 'Tab') start();
        }
      }, true);
    }).catch(fail);
  }

  var keyboardUsed = false;
  window.addEventListener('keydown', function onFirstKey(event) {
    if (event.key === 'Tab' || event.key === 'Enter' || event.key === ' ' || /^Arrow/.test(event.key)) {
      keyboardUsed = true;
      window.removeEventListener('keydown', onFirstKey, true);
    }
  }, true);

  // -- for tests and the benchmark ---------------------------------------------------------------

  // Resolves when the engine has loaded its first scene.
  k2c.running = new Promise(function (resolve) { window.addEventListener('k2c-running', resolve, { once: true }); });

  // Frame times over `seconds`, in milliseconds, from the browser's own frame clock.
  k2c.frames = function (seconds) {
    return new Promise(function (resolve) {
      var times = [], last = 0, end = performance.now() + seconds * 1000;
      function frame(now) {
        if (last) times.push(Math.round((now - last) * 100) / 100);
        last = now;
        if (now < end) requestAnimationFrame(frame); else resolve(times);
      }
      requestAnimationFrame(frame);
    });
  };

  // How long the page's frame callbacks run, in milliseconds per frame, over `seconds`. The
  // engine's whole frame is one such callback, so this is the processor time a frame costs
  // whatever the display's rate is (frame intervals say nothing about that on a display that
  // caps them). Callbacks of one frame get the same time stamp and are added up.
  k2c.work = function (seconds) {
    return new Promise(function (resolve) {
      var times = [], original = window.requestAnimationFrame, frame = -1, total = 0;
      window.requestAnimationFrame = function (callback) {
        return original.call(window, function (now) {
          if (now !== frame) {
            if (frame >= 0) times.push(Math.round(total * 100) / 100);
            frame = now;
            total = 0;
          }
          var started = performance.now();
          try {
            return callback(now);
          } finally {
            total += performance.now() - started;
          }
        });
      };
      setTimeout(function () {
        window.requestAnimationFrame = original;
        resolve(times);
      }, seconds * 1000);
    });
  };

  // Sends a command to the game (port/web-shell/lib/k2c_bridge.jslib) and resolves with its next message
  // that `accept` returns true for.
  k2c.ask = function (command, accept, seconds) {
    return new Promise(function (resolve, reject) {
      if (!k2c.module || typeof k2c.module.k2cPost !== 'function') return reject(new Error('the game is not running'));
      var timer = setTimeout(function () {
        window.removeEventListener('k2c-message', heard);
        reject(new Error('the game did not answer "' + command + '"'));
      }, (seconds || 10) * 1000);
      function heard(event) {
        if (!accept(event.detail)) return;
        clearTimeout(timer);
        window.removeEventListener('k2c-message', heard);
        resolve(event.detail);
      }
      window.addEventListener('k2c-message', heard);
      k2c.module.k2cPost(command);
    });
  };

  k2c.numbers = function () {
    var module = k2c.module || {};
    return {
      state: k2c.state, marks: k2c.marks, gpu: k2c.gpu,
      textures: k2c.textures || null, astc: k2c.astc === undefined ? null : k2c.astc,
      heap_bytes: typeof module.k2cHeapBytes === 'function' ? module.k2cHeapBytes() : null,
      js_heap_bytes: performance.memory ? performance.memory.usedJSHeapSize : null,
      pack: module.k2cPackStats || null, audio: module.k2cAudioStats || null,
      storage: typeof module.k2cStorage === 'function' ? module.k2cStorage() : null,
      canvas: [canvas.width, canvas.height], pixel_ratio: module.devicePixelRatio || null,
    };
  };

  begin();
})();
