// SPDX-License-Identifier: AGPL-3.0-or-later
//
// The page's own menu: full screen, and the kingdoms as a file.
//
// In a browser the saves live in the page's IndexedDB storage, which belongs to this browser on
// this device and which browsers may clear. "Save kingdoms to a file" downloads them as a
// .k2csave archive, the same file the Android app and the PC tool write and read (docs/port/saves.md);
// "Load kingdoms from a file" installs such an archive. The archive is read and checked by
// k2c-archive.js before anything is touched.
//
// Installing has to keep the running game from writing its own state back over the new files,
// as on Android, where the saves screen stops the game first. Here the game is told to stop
// writing ("freeze-saves", port/web-shell/lib/k2c_bridge.jslib), the files are replaced in the engine's
// file system, that is copied to IndexedDB, and the page reloads. What was there before is
// kept beside it in Release.backup, as the other installers do.
//
// The same two operations without the file dialogs are on window.k2c.saves for the tests.
//
// The menu itself (Full screen, the two file buttons) is a modal dialog; see "the menu" below.
'use strict';
(function () {
  var element = function (id) { return document.getElementById(id); };
  var lastState = null;

  function note(text) { element('k2c-menu-note').textContent = text || ''; }

  function message(text) {
    var space = text.indexOf(' ');
    var word = space < 0 ? text : text.slice(0, space), data = {};
    if (space >= 0) { try { data = JSON.parse(text.slice(space + 1)); } catch (error) { data = {}; } }
    return { word: word, data: data };
  }

  // Sends a command to the game and resolves with the data of its answer of the given kind.
  function ask(command, kind, seconds) {
    return window.k2c.ask(command, function (text) { return message(text).word === kind; }, seconds)
      .then(function (text) { return message(text).data; });
  }

  function fileSystem() {
    var module = window.k2c && window.k2c.module;
    if (!module || !module.k2cFS) throw new Error('the game is not running');
    return module.k2cFS;
  }

  function sync(FS) {
    return new Promise(function (resolve, reject) {
      FS.syncfs(false, function (error) { if (error) reject(new Error('the browser could not store the files: ' + error)); else resolve(); });
    });
  }

  function saveFolder() {
    var known = lastState && lastState.data_path ? Promise.resolve(lastState) : ask('state', 'state', 10);
    return known.then(function (state) {
      if (!state.data_path) throw new Error('the game did not say where its saves are');
      return state.data_path;
    });
  }

  function savesIn(FS, folder) {
    var names;
    try { names = FS.readdir(folder); } catch (error) { return []; }
    return names.filter(K2CArchive.isSaveName).sort().map(function (name) {
      return { name: name, data: FS.readFile(folder + '/' + name) };
    });
  }

  // The kingdoms stored in this browser as an archive: {bytes, files, saved}. The game is asked
  // to save first; when it cannot (in the menus, on a boat, as a guest in co-op) the archive
  // holds what was saved last, and `saved` says why.
  function exportArchive() {
    var outcome = null;
    return ask('save', 'saved', 25).then(function (saved) { outcome = saved; }, function () {}).then(saveFolder).then(function (path) {
      var files = savesIn(fileSystem(), path + '/' + K2CArchive.FOLDER);
      if (!files.length) throw new Error('no kingdom has been saved in this browser yet');
      var build = window.k2c.build || {};
      return K2CArchive.write(files, { origin: 'web', game_version: build.game_version, port_version: build.port_version })
        .then(function (bytes) { return { bytes: bytes, files: files.length, saved: outcome }; });
    });
  }

  // Checks the archive and puts its saves in place of the ones stored in this browser. Resolves
  // with the number of files installed; the caller reloads the page afterwards, because the
  // running game still holds the old kingdoms in memory (it has been told not to write them).
  function importArchive(bytes) {
    var checked;
    return K2CArchive.read(bytes).then(function (result) {
      checked = result;
      return ask('freeze-saves', 'frozen', 15);
    }).then(function (frozen) {
      return frozen.data_path || saveFolder();
    }).then(function (path) {
      var FS = fileSystem(), release = path + '/' + K2CArchive.FOLDER, backup = release + '.backup';
      var present = savesIn(FS, release);
      // What is there now becomes the backup, unless it is something the game could not load
      // anyway and an earlier backup exists: a second import must not replace a good backup
      // with a broken one.
      var loadable = present.some(function (file) { return file.name === K2CArchive.GLOBAL_NAME; });
      var keep = Promise.resolve(loadable).then(function (ok) {
        if (!ok) return false;
        return Promise.all(present.map(function (file) { return K2CArchive.inspectFile(file.name, file.data); }))
          .then(function () { return true; }, function () { return false; });
      });
      return keep.then(function (asBackup) {
        try { FS.mkdirTree(release); } catch (error) { /* exists */ }
        if (asBackup) {
          try { FS.mkdirTree(backup); } catch (error) { /* exists */ }
          savesIn(FS, backup).forEach(function (file) { FS.unlink(backup + '/' + file.name); });
          present.forEach(function (file) { FS.writeFile(backup + '/' + file.name, file.data); });
        }
        present.forEach(function (file) { FS.unlink(release + '/' + file.name); });
        checked.files.forEach(function (file) { FS.writeFile(release + '/' + file.name, file.data); });
        return sync(FS);
      }).then(function () { return checked.files.length; });
    });
  }

  // -- for the tests: the same without dialogs, archives as base64 --------------------------------

  function toBase64(bytes) {
    var text = '';
    for (var at = 0; at < bytes.length; at += 0x8000) text += String.fromCharCode.apply(null, bytes.subarray(at, at + 0x8000));
    return btoa(text);
  }

  function fromBase64(text) {
    var raw = atob(text), bytes = new Uint8Array(raw.length);
    for (var i = 0; i < raw.length; i++) bytes[i] = raw.charCodeAt(i);
    return bytes;
  }

  function publish() {
    if (!window.k2c) return;
    window.k2c.saves = {
      export: function () {
        return exportArchive().then(function (result) {
          return { archive: toBase64(result.bytes), files: result.files, saved: result.saved };
        });
      },
      import: function (base64, reload) {
        return importArchive(fromBase64(base64)).then(function (count) {
          if (reload !== false) setTimeout(function () { location.reload(); }, 50);
          return count;
        });
      },
      list: function () {
        return saveFolder().then(function (path) {
          return savesIn(fileSystem(), path + '/' + K2CArchive.FOLDER).map(function (file) {
            return { name: file.name, bytes: file.data.length, sha256: K2CArchive.sha256(file.data) };
          });
        });
      },
    };
  }

  // -- the menu -------------------------------------------------------------------------------------
  //
  // A modal dialog over the game. While it (or the question before loading a file) is open the
  // game gets no keys: they are taken at the window before the engine's
  // own listeners, which come later; Escape closes what is on top. Opening the menu asks the game
  // to pause ("pause": its pause menu, as on Android when the app is left); closing it gives the
  // keyboard back to the game. A tap or click outside the sheet closes it.

  // In the Play page's frame the Play page saves the file (k2c-host.js): the frame may not.
  function download(bytes, name) {
    if (window.k2cHost && window.k2cHost.active) return window.k2cHost.download(bytes, name);
    var link = document.createElement('a');
    link.href = URL.createObjectURL(new Blob([bytes], { type: 'application/octet-stream' }));
    link.download = name;
    document.body.appendChild(link);
    link.click();
    setTimeout(function () { URL.revokeObjectURL(link.href); link.remove(); }, 1000);
  }

  // What went wrong, said for a player. The archive reader's own words stay in the console.
  function plainError(error) {
    var text = String(error && error.message || error);
    if (error && error.name === 'SaveError') {
      if (/^not a save archive|not written by this port|is not readable|unsupported archive format|lists no files/.test(text)) {
        return 'This file is not a Kingdom save (.k2csave).';
      }
      if (/newer game version/.test(text)) return 'The saves in this file come from a newer version of the game. Update the game first.';
      if (/checksum|damaged|do not match/.test(text)) return 'This save file is damaged. Save to a file again where it came from.';
      if (/too large|too many/.test(text)) return 'This file is too large to be a Kingdom save (.k2csave).';
      return 'This file cannot be loaded: ' + text + '.';
    }
    if (/no kingdom has been saved/.test(text)) return 'No kingdom has been saved in this browser yet.';
    if (/the game is not running/.test(text)) return 'The game has not started yet.';
    if (/did not answer/.test(text)) return 'The game did not answer. Try again in a moment.';
    if (/could not store the files/.test(text)) return 'The browser could not store the files. Free some space, then try again.';
    return text.charAt(0).toUpperCase() + text.slice(1) + (/[.!?]$/.test(text) ? '' : '.');
  }

  // Runs a file step with the menu's buttons switched off (Back to the game stays); the keyboard
  // comes back to the button that started it.
  function busy(promise, trigger) {
    var buttons = element('k2c-menu').querySelectorAll('button:not(#k2c-menu-close)');
    buttons.forEach(function (button) { button.disabled = true; });
    return promise.catch(function (error) {
      console.warn('k2c: ' + String(error && error.message || error));
      note(plainError(error));
    }).then(function () {
      buttons.forEach(function (button) { button.disabled = false; });
      var focused = document.activeElement;
      if (trigger && menuOpen() && !answering && (!focused || focused === document.body || focused === element('k2c-menu'))) trigger.focus();
    });
  }

  function show(dialog) {
    dialog.hidden = false;
    if (!dialog.open) dialog.showModal();
  }

  function hide(dialog) {
    if (dialog.open) dialog.close();
    dialog.hidden = true;
  }

  function running() { return !!(window.k2c && window.k2c.state === 'running'); }

  // The game's pause menu (WebRuntime "pause"); a game with another player online goes on.
  function pauseGame() {
    var module = window.k2c && window.k2c.module;
    if (running() && module && typeof module.k2cPost === 'function') module.k2cPost('pause');
  }

  function focusGame() {
    if (running()) element('k2c-canvas').focus();
  }

  var answering = null, asker = null;

  // The page's own question (never the browser's own confirm box): the safe answer first and focused;
  // Escape, a tap outside and the first button say no. Resolves true for the second button.
  function question(title, text, no, yes) {
    if (answering) answer(false);
    asker = document.activeElement;
    if (asker === document.body) asker = null;
    element('k2c-confirm-title').textContent = title;
    element('k2c-confirm-text').textContent = text;
    element('k2c-confirm-no').textContent = no;
    element('k2c-confirm-yes').textContent = yes;
    show(element('k2c-confirm'));
    element('k2c-confirm-no').focus();
    return new Promise(function (resolve) { answering = resolve; });
  }

  function answer(value) {
    if (!answering) return;
    var resolve = answering;
    answering = null;
    hide(element('k2c-confirm'));
    if (asker && typeof asker.focus === 'function' && document.contains(asker) && !asker.disabled) asker.focus();
    resolve(value);
  }

  function menuOpen() { return element('k2c-menu').open; }

  function openMenu() {
    if (menuOpen() || (window.k2c && window.k2c.state === 'failed')) return;
    note('');
    element('k2c-fullscreen').textContent = document.fullscreenElement ? 'Leave full screen' : 'Full screen';
    show(element('k2c-menu'));
    pauseGame();
  }

  function closeMenu() {
    if (answering) answer(false);
    if (!menuOpen()) return;
    hide(element('k2c-menu'));
    focusGame();
  }

  // Keys while a page dialog is open stay with the page. Key-up events go on to the game, so that
  // a key held when the menu opened does not stay down for it.
  function guard(event) {
    var top = answering ? 'question' : menuOpen() ? 'menu' : null;
    if (!top) return;
    event.stopImmediatePropagation();
    if (event.type === 'keydown' && event.key === 'Escape') {
      event.preventDefault();
      if (top === 'question') answer(false);
      else closeMenu();
    }
  }

  // Inside the sheet (and its wooden frame) is not outside.
  function outside(dialog, event) {
    if (event.target !== dialog) return false;
    var box = dialog.getBoundingClientRect(), frame = 10;
    return event.clientX < box.left - frame || event.clientX > box.right + frame ||
           event.clientY < box.top - frame || event.clientY > box.bottom + frame;
  }

  function fullScreen() {
    var done = document.fullscreenElement ? document.exitFullscreen()
      : document.documentElement.requestFullscreen({ navigationUI: 'hide' }).then(function () {
          // A phone held upright would show the game in a strip; ask for landscape where the browser allows.
          if (screen.orientation && screen.orientation.lock) return screen.orientation.lock('landscape').catch(function () {});
        });
    return Promise.resolve(done).then(function () { return true; }, function () { return false; });
  }

  function wire() {
    publish();
    var menu = element('k2c-menu'), confirmation = element('k2c-confirm');
    window.addEventListener('keydown', guard, true);
    window.addEventListener('keypress', guard, true);
    menu.addEventListener('cancel', function (event) { event.preventDefault(); closeMenu(); });
    confirmation.addEventListener('cancel', function (event) { event.preventDefault(); answer(false); });
    menu.addEventListener('click', function (event) { if (outside(menu, event)) closeMenu(); });
    confirmation.addEventListener('click', function (event) { if (outside(confirmation, event)) answer(false); });
    element('k2c-confirm-no').addEventListener('click', function () { answer(false); });
    element('k2c-confirm-yes').addEventListener('click', function () { answer(true); });

    element('k2c-menu-button').addEventListener('click', openMenu);
    element('k2c-menu-close').addEventListener('click', closeMenu);
    element('k2c-fullscreen').addEventListener('click', function () {
      fullScreen().then(function (ok) {
        if (ok) closeMenu(); else note('This browser did not allow full screen.');
      });
    });
    element('k2c-turn-fullscreen').addEventListener('click', function () { fullScreen(); });
    element('k2c-export').addEventListener('click', function () {
      note('Saving');
      busy(exportArchive().then(function (result) {
        return Promise.resolve(download(result.bytes, 'kingdom-saves-' + new Date().toISOString().slice(0, 10) + K2CArchive.EXTENSION))
          .then(function () {
            var skipped = result.saved && result.saved.result === 'skipped';
            note('Saved to a file.' + (skipped ? ' The game could not save just now (' + (result.saved.reason || 'not in a game') +
                                                 '), so the file holds the kingdoms as they were last saved.' : ''));
          });
      }), element('k2c-export'));
    });
    element('k2c-import').addEventListener('click', function () { element('k2c-import-file').click(); });
    element('k2c-import-file').addEventListener('change', function (event) {
      var file = event.target.files[0];
      event.target.value = '';
      if (file) loadFile(file);
    });

    // A phone held upright gets the "turn your phone" sheet over the game (k2c-page.css); the
    // game pauses behind it.
    var upright = window.matchMedia ? window.matchMedia('(orientation: portrait) and (pointer: coarse)') : null;
    if (upright) {
      var turned = function () { if (upright.matches) pauseGame(); };
      if (upright.addEventListener) upright.addEventListener('change', turned);
      window.addEventListener('k2c-running', turned);
    }
  }

  // Reads a chosen file, asks before replacing anything, installs it and reloads.
  function loadFile(file) {
    if (file.size > K2CArchive.LIMITS.archiveBytes) return Promise.resolve(note('This file is too large to be a Kingdom save (.k2csave).'));
    note('');
    return busy(file.arrayBuffer().then(function (buffer) {
      var bytes = new Uint8Array(buffer);
      return K2CArchive.read(bytes).then(function (result) {
        return question('Load the kingdoms from this file?',
                        '"' + file.name + '" replaces the kingdoms stored in this browser; those are kept as a backup. ' +
                        'The game starts again afterwards.', 'Keep mine', 'Load').then(function (yes) {
          if (!yes) return;
          note('Loading ' + result.files.length + (result.files.length === 1 ? ' file' : ' files'));
          return importArchive(bytes).then(function () { location.reload(); });
        });
      });
    }), element('k2c-import'));
  }

  // For the tests: the menu's file step without the browser's file chooser, and its words.
  window.addEventListener('k2c-running', function () {
    if (!window.k2c) return;
    window.k2c.menu = {
      load: function (name, base64) {
        var bytes = fromBase64(base64);
        loadFile({ name: name, size: bytes.length, arrayBuffer: function () { return Promise.resolve(bytes.buffer); } });
      },
      plainError: function (message, name) {
        var error = new Error(message);
        if (name) error.name = name;
        return plainError(error);
      },
    };
  });

  window.addEventListener('k2c-message', function (event) {
    var parsed = message(event.detail);
    if (parsed.word === 'state') lastState = parsed.data;
    // The game's own "quit": there is nowhere to quit to in a page, so store and start over.
    if (parsed.word === 'quit') {
      var reload = function () { location.reload(); };
      try { sync(fileSystem()).then(reload, reload); } catch (error) { reload(); }
    }
  });

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', wire); else wire();
  window.addEventListener('k2c-running', publish);
})();
