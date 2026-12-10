// SPDX-License-Identifier: AGPL-3.0-or-later
//
// The browser's gamepads for the mod's C# code, read by polling (linked with --js-library).
//
// C# calls these through [DllImport("__Internal")] (port/mod/K2C.Mod/Web/PadNative.cs, reached through
// port/mod/K2C.Mod/Browser/WebGamepadPads.cs). The mod hands the pads to Rewired as joysticks of a
// Rewired custom platform (port/mod/K2C.Mod/Browser/WebGamepad*.cs; docs/port/android-input.md, "Gamepad in
// a browser"); this file only copies numbers. Once per Rewired update the game calls:
//
//   K2C_PadPoll() -> n                  takes one snapshot of navigator.getGamepads() (the first
//                                       four slots) and returns how many pads are connected. A
//                                       browser without the Gamepad API, or one that throws (a
//                                       page not allowed to use gamepads), has none.
//   K2C_PadRead(slot, buffer, capacity) -> generation
//                                       0 when the slot was empty in the snapshot; otherwise a
//                                       positive number that stays the same while the same pad
//                                       holds the slot and changes when another pad takes it
//                                       (a new number after the slot was empty, or a different
//                                       id). Writes min(capacity, 21) floats at buffer: the
//                                       four axes, then the seventeen button values of the
//                                       pad's standard layout (missing ones 0; a value that is
//                                       not a finite number 0; axes clamped to -1..1, buttons
//                                       to 0..1).
//   K2C_PadInfo(slot) -> string         "<mapping>|<id>" of the pad in the snapshot (mapping
//                                       "standard" when the browser maps the pad to the W3C
//                                       standard layout, "" otherwise), 0 for an empty slot. The
//                                       game asks only when the generation changes.
//
// Nothing here listens to gamepadconnected / gamepaddisconnected: a pad appears in
// getGamepads() by itself (after the player's first button press, a rule of the browsers), and
// polling sees it come and go.

var LibraryK2cPad = {
  $k2cPad: {
    SLOTS: 4,
    AXES: 4,
    BUTTONS: 17,
    snapshot: [null, null, null, null],
    seen: [null, null, null, null],      // per slot: {id, generation} of the pad last seen there
    nextGeneration: 1,

    finite: function (value, low, high) {
      value = Number(value);
      if (!isFinite(value)) return 0;
      return value < low ? low : value > high ? high : value;
    },

    buttonValue: function (button) {
      if (button === null || button === undefined) return 0;
      if (typeof button === 'number') return k2cPad.finite(button, 0, 1);
      // A digital button some browsers report as pressed with value 0 counts as fully pressed.
      var value = k2cPad.finite(button.value, 0, 1);
      return button.pressed && !(value > 0) ? 1 : value;
    },

    poll: function () {
      var list = null;
      try {
        if (typeof navigator !== 'undefined' && typeof navigator.getGamepads === 'function') list = navigator.getGamepads();
      } catch (e) {
        list = null;
      }
      var count = 0;
      for (var slot = 0; slot < k2cPad.SLOTS; slot++) {
        var pad = list && slot < list.length ? list[slot] : null;
        if (pad && pad.connected === false) pad = null;
        if (!pad) {
          k2cPad.snapshot[slot] = null;
          k2cPad.seen[slot] = null;
          continue;
        }
        var id = String(pad.id || '');
        var seen = k2cPad.seen[slot];
        if (!seen || seen.id !== id) {
          seen = { id: id, generation: k2cPad.nextGeneration++ };
          k2cPad.seen[slot] = seen;
        }
        var values = new Array(k2cPad.AXES + k2cPad.BUTTONS);
        var axes = pad.axes || [], buttons = pad.buttons || [];
        for (var a = 0; a < k2cPad.AXES; a++) values[a] = a < axes.length ? k2cPad.finite(axes[a], -1, 1) : 0;
        for (var b = 0; b < k2cPad.BUTTONS; b++) values[k2cPad.AXES + b] = b < buttons.length ? k2cPad.buttonValue(buttons[b]) : 0;
        k2cPad.snapshot[slot] = {
          generation: seen.generation,
          info: (pad.mapping === 'standard' ? 'standard' : '') + '|' + id,
          values: values
        };
        count++;
      }
      return count;
    }
  },

  K2C_PadPoll__deps: ['$k2cPad'],
  K2C_PadPoll__sig: 'i',
  K2C_PadPoll: function () {
    return k2cPad.poll();
  },

  K2C_PadRead__deps: ['$k2cPad'],
  K2C_PadRead__sig: 'iiii',
  K2C_PadRead: function (slot, buffer, capacity) {
    var entry = slot >= 0 && slot < k2cPad.SLOTS ? k2cPad.snapshot[slot] : null;
    if (!entry) return 0;
    var count = Math.min(capacity | 0, entry.values.length);
    var base = buffer >>> 2;
    for (var i = 0; i < count; i++) HEAPF32[base + i] = entry.values[i];
    return entry.generation;
  },

  K2C_PadInfo__deps: ['$k2cPad', '$lengthBytesUTF8', '$stringToUTF8', 'malloc'],
  K2C_PadInfo__sig: 'ii',
  K2C_PadInfo: function (slot) {
    var entry = slot >= 0 && slot < k2cPad.SLOTS ? k2cPad.snapshot[slot] : null;
    if (!entry) return 0;
    var size = lengthBytesUTF8(entry.info) + 1;
    var pointer = _malloc(size);
    stringToUTF8(entry.info, pointer, size);
    return pointer;
  }
};

mergeInto(LibraryManager.library, LibraryK2cPad);
