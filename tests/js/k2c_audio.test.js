// SPDX-License-Identifier: AGPL-3.0-or-later
//
// Runs port/web-shell/lib/k2c_audio.jslib under Node with stand-ins for the linker, Unity's audio library
// and the browser:  node k2c_audio.test.js <k2c_audio.jslib>
'use strict';
const fs = require('fs');
const assert = require('assert');

// The linker's side: collect the library the file registers.
const library = {};
const LibraryManager = { library };
const mergeInto = (target, source) => Object.assign(target, source);

// Unity's side: the three clip constructors and the shared state, reduced to what is used.
const sources = [];
const WEBAudio = {
  audioWebEnabled: 1, audioInstanceIdCounter: 0, audioInstances: {},
  audioContext: {
    sampleRate: 48000,
    currentTime: 0,
    decodeAudioData(data, ok, fail) {
      setImmediate(() => (Buffer.from(data).toString() === 'bad' ? fail('cannot decode')
        : ok({ decodedFrom: data.byteLength, length: 72001, numberOfChannels: 1, sampleRate: 48000 })));
    },
    // A buffer source as far as the library uses one: a buffer that is set once, a start, a stop, an
    // end. As in Chrome, a source started without a buffer ends at once (in its first render
    // quantum) and never plays a buffer given to it afterwards: `heard` says whether it had sound
    // when it started.
    createBufferSource() {
      const source = {
        listeners: [], stopped: false, held: null, started: null, heard: null, ended: false, playbackRate: { value: 1 },
        addEventListener(name, listener) { assert.strictEqual(name, 'ended'); this.listeners.push(listener); },
        start(when, offset) {
          if (this.started) throw new Error('InvalidStateError: started twice');
          this.started = [when, offset];
          this.heard = !!this.held;
          if (!this.held) setImmediate(() => this.end());
        },
        stop(when) {
          if (!this.started) throw new Error('InvalidStateError: stopped before it started');
          if (when > WEBAudio.audioContext.currentTime) {
            this.stopAt = when;
            return;
          }
          this.stopped = true;
          this.end();
        },
        end() {
          if (this.ended) return;
          this.ended = true;
          this.listeners.forEach((listener) => listener());
        },
      };
      Object.defineProperty(source, 'buffer', {
        get() { return this.held; },
        set(buffer) { if (this.held) throw new Error('InvalidStateError'); this.held = buffer; },
      });
      sources.push(source);
      return source;
    },
  },
};
const jsAudioMixinSetPitch = (source) => { source.pitchMixed = true; };
const jsAudioCreateUncompressedSoundClip = (buffer, error) => ({
  kind: 'decoded', buffer, error,
  getLength() { return this.buffer ? this.buffer.length : 0; },
  getNumberOfChannels() { return this.buffer ? this.buffer.numberOfChannels : 0; },
  getFrequency() { return this.buffer ? this.buffer.sampleRate : 0; },
  release() {},
  createSourceNode() {
    const source = WEBAudio.audioContext.createBufferSource();
    source.buffer = this.buffer;
    return source;
  },
});
// Unity's channel as far as pause and resume go (Audio.js, jsAudioCreateChannel): a play makes a
// source and starts it; a pause keeps the source's buffer and position in a stand-in and stops the
// source; a resume plays a clip made from the stand-in's buffer, from that position.
const jsAudioCreateChannel = (callback, userData) => ({
  callback, userData, source: null, loop: false, pitch: 1,
  playSoundClip(soundClip, startTime, startOffset) {
    this.source = soundClip.createSourceNode();
    this.source.start(startTime, startOffset);
    this.source.playbackStartTime = startTime - startOffset;
  },
  stop(delay) {
    if (!this.source) return;
    try { this.source.stop(WEBAudio.audioContext.currentTime + delay); } catch (e) {}
    if (delay == 0) this.source = null;
  },
  isPaused() { return !this.source || !!this.source.isPausedMockNode; },
  pause() {
    if (!this.source || this.source.isPausedMockNode) return;
    const paused = { isPausedMockNode: true, buffer: this.source.buffer, loop: false, playbackRate: 1,
                     playbackPausedAtPosition: WEBAudio.audioContext.currentTime - this.source.playbackStartTime };
    this.stop(0);
    this.source = paused;
  },
  resume(offset = 0) {
    if (!this.source || !this.source.isPausedMockNode) return;
    const paused = this.source;
    let startTime = WEBAudio.audioContext.currentTime;
    if (paused.playbackPausedAtPosition < 0) startTime -= paused.playbackPausedAtPosition;
    this.playSoundClip(jsAudioCreateUncompressedSoundClip(paused.buffer, false), startTime,
                       Math.max(0, paused.playbackPausedAtPosition) + offset);
  },
});
const jsAudioCreateUncompressedSoundClipFromCompressedAudio = (data) => ({ kind: 'decoded-from-bytes', bytes: data.byteLength });
const revoked = [];
// A streamed clip's sources as far as the library touches them: an element whose play() fails as
// often as `refusals` says, and the state Unity's start and stop routines keep on the source.
const players = [];
let refusals = [];
const jsAudioCreateCompressedSoundClip = (data, type) => ({
  kind: 'streamed', url: 'blob:made-by-unity', type, bytes: data.byteLength,
  mediaElement: { src: 'blob:made-by-unity', preload: 'metadata', loads: 0,
                  removeAttribute(name) { delete this[name]; }, load() { this.loads++; } },
  getLength() { return NaN; },
  createSourceNode() {
    const element = {
      src: this.url, plays: 0, loads: 0, pauses: 0, currentTime: 0,
      play() {
        this.plays++;
        const refusal = refusals.shift();
        return refusal ? Promise.reject(refusal) : Promise.resolve();
      },
      load() { this.loads++; },
      pause() { this.pauses++; },
    };
    players.push(element);
    return { mediaElement: element, playPromise: null, playTimeout: null, pauseRequested: false, isStopped: false,
             _startPlayback() { throw new Error('the library replaces this'); } };
  },
});
const URL = { revokeObjectURL: (url) => revoked.push(url) };

// The browser's side.
const requests = [], ahead = [];
const files = { 'audio/aa/short.ogg': 'short', 'audio/bb/bad.ogg': 'bad', 'audio/ee/second.ogg': 'second',
                'audio/ff/third.ogg': 'third' };
const fetch = (url, options) => {
  (options && options.priority === 'low' ? ahead : requests).push(url);
  const body = files[url];
  return Promise.resolve({
    ok: body !== undefined, status: body !== undefined ? 200 : 404,
    arrayBuffer: () => Promise.resolve(Uint8Array.from(Buffer.from(body || '')).buffer),
  });
};
const warnings = [];
const quiet = { warn: (text) => warnings.push(text), log() {}, error: (text) => warnings.push(text) };
const navigator = { deviceMemory: 4 };

const HEAPU8 = new Uint8Array(1 << 20);
const Module = {
  k2cAudio: {
    base: 'audio/',
    decodeLimit: 10,
    clips: [
      { file: 'aa/short.ogg', bytes: 5, seconds: 1.5, channels: 1, rate: 44100, load: 0 },
      { file: 'cc/music.ogg', bytes: 900000, seconds: 180.25, channels: 2, rate: 48000, load: 2 },
      { file: 'bb/bad.ogg', bytes: 3, seconds: 2, channels: 2, rate: 44100, load: 0 },
      { file: 'dd/missing.ogg', bytes: 3, seconds: 2, channels: 2, rate: 44100, load: 0 },
      { file: 'ee/second.ogg', bytes: 6, seconds: 1.5, channels: 1, rate: 44100, load: 0 },
      { file: 'ff/third.ogg', bytes: 5, seconds: 1.5, channels: 1, rate: 44100, load: 0 },
    ],
  },
};

new Function('LibraryManager', 'mergeInto', fs.readFileSync(process.argv[2], 'utf8'))(LibraryManager, mergeInto);
assert.deepStrictEqual(library.JS_Sound_Load__deps.filter((name) => !name.startsWith('$')), [], 'deps are library objects');
assert.strictEqual(library.JS_Sound_Load__sig, 'iiiii');

// Link the library the way the linker would: its functions see each other and the runtime by name.
const k2cAudio = library.$k2cAudio;
const scope = { Module, HEAPU8, WEBAudio, k2cAudio, fetch, URL, navigator, console: quiet, jsAudioMixinSetPitch, setTimeout,
                jsAudioCreateUncompressedSoundClip, jsAudioCreateUncompressedSoundClipFromCompressedAudio,
                jsAudioCreateCompressedSoundClip, jsAudioCreateChannel };
const bind = (fn) => new Function(...Object.keys(scope), 'return (' + fn.toString() + ');')(...Object.values(scope));
for (const name of Object.keys(k2cAudio)) if (typeof k2cAudio[name] === 'function') k2cAudio[name] = bind(k2cAudio[name]);
const load = bind(library.JS_Sound_Load);
const createChannel = (...args) => bind(library.JS_Sound_Create_Channel)(...args);

function marker(at, index, damage) {
  HEAPU8.set(Buffer.from('K2CAUDIO'), at);
  new DataView(HEAPU8.buffer).setUint32(at + 8, index, true);
  new DataView(HEAPU8.buffer).setUint32(at + 12, (~index >>> 0) ^ (damage || 0), true);
  return at;
}
const settle = () => new Promise((resolve) => setTimeout(resolve, 10));
const ONE = 72001 * 4;                        // bytes of one decoded stand-in clip

assert.strictEqual(k2cAudio.budget(), 96 * 1048576, 'the budget follows the device memory the browser tells');
navigator.deviceMemory = 2;
assert.strictEqual(k2cAudio.budget(), 48 * 1048576);
navigator.deviceMemory = 8;
assert.strictEqual(k2cAudio.budget(), 192 * 1048576);
delete navigator.deviceMemory;
assert.strictEqual(k2cAudio.budget(), 96 * 1048576, 'a browser that does not tell gets the middle');
Module.k2cAudio.cacheMiB = 0.5;               // room for one stand-in clip, not for two
assert.strictEqual(k2cAudio.budget(), 524288, 'the page may set it');

const short = WEBAudio.audioInstances[load(marker(64, 0), 16, 1, 0)];
const music = WEBAudio.audioInstances[load(marker(128, 1), 16, 0, 0)];
const bad = WEBAudio.audioInstances[load(marker(192, 2), 16, 1, 0)];
const missing = WEBAudio.audioInstances[load(marker(256, 3), 16, 1, 0)];
const damaged = WEBAudio.audioInstances[load(marker(320, 1, 1), 16, 1, 0)];
const outOfRange = WEBAudio.audioInstances[load(marker(384, 99), 16, 1, 0)];
HEAPU8.set(Buffer.from('OggS plain bytes, not a marker'), 512);
const plainSmall = WEBAudio.audioInstances[load(512, 30, 0, 0)];
const plainLarge = WEBAudio.audioInstances[load(512, 200000, 0, 13)];
const plainSixteen = WEBAudio.audioInstances[load(512, 16, 1, 0)];
const second = WEBAudio.audioInstances[load(marker(576, 4), 16, 1, 0)];
const third = WEBAudio.audioInstances[load(marker(640, 5), 16, 1, 0)];
load(marker(64, 0), 16, 1, 0);                // the same clip loaded again: its file is fetched ahead once

assert.strictEqual(WEBAudio.audioInstanceIdCounter, 12, 'every load returns a new instance id');
assert.strictEqual(short.kind, 'decoded');
assert.strictEqual(short.buffer, null, 'nothing is decoded when a clip is loaded');
assert.strictEqual(short.url, 'audio/aa/short.ogg', 'an address: the engine takes the clip as loaded');
assert.strictEqual(short.getLength(), 72000, 'the length is known before the file is: 1.5 s at the context rate');
assert.strictEqual(short.getNumberOfChannels(), 1);
assert.strictEqual(short.getFrequency(), 48000);
assert.strictEqual(music.kind, 'streamed');
assert.strictEqual(music.url, 'audio/cc/music.ogg');
assert.ok(!('src' in music.mediaElement) && music.mediaElement.preload === 'none' && music.mediaElement.loads === 1,
  'the element that only tells a length gets no file');
assert.deepStrictEqual(revoked, ['blob:made-by-unity']);
assert.strictEqual(music.getLength(), Math.round(180.25 * 44100));
assert.strictEqual(music.getNumberOfChannels(), 2);
assert.strictEqual(music.getFrequency(), 48000);
assert.ok(damaged.error && outOfRange.error, 'a marker that names no clip is an error, not a guess');
assert.strictEqual(plainSmall.kind, 'decoded-from-bytes');
assert.strictEqual(plainLarge.kind, 'streamed');
assert.strictEqual(plainLarge.type, 13);
assert.strictEqual(plainSixteen.kind, 'decoded-from-bytes', 'sixteen bytes without the tag are not a marker');
assert.deepStrictEqual(requests, [], 'loading a clip decodes nothing');

WEBAudio.audioWebEnabled = 0;
assert.strictEqual(load(marker(64, 0), 16, 1, 0), 0, 'no audio, no clip');
WEBAudio.audioWebEnabled = 1;

(async () => {
  await settle();
  assert.deepStrictEqual(ahead.slice().sort(), ['audio/aa/short.ogg', 'audio/bb/bad.ogg', 'audio/dd/missing.ogg',
    'audio/ee/second.ogg', 'audio/ff/third.ogg'], 'the files of loaded clips are fetched ahead, each once');
  assert.strictEqual(k2cAudio.stats.prefetched, 5);

  // A play as Unity's channel makes one (channel.playSoundClip): a source, started at once.
  const play = (sound, when, offset) => {
    const source = sound.createSourceNode();
    source.start(when || 0, offset || 0);
    return source;
  };

  // First play: the source is there at once, and it starts with its sound when the file is
  // decoded, not before (started without it, it would end silent and stay so).
  const first = play(short, 0, 0.25);
  assert.ok(first.pitchMixed, 'a source like the ones Unity makes');
  assert.strictEqual(first.buffer, null);
  assert.strictEqual(first.started, null, 'not started while there is nothing to play');
  const again = play(short);
  assert.deepStrictEqual(requests, ['audio/aa/short.ogg'], 'two plays, one fetch');
  WEBAudio.audioContext.currentTime = 0.04;       // the decode took 40 ms
  await settle();
  assert.strictEqual(short.buffer.decodedFrom, 5);
  assert.ok(first.buffer === short.buffer && again.buffer === short.buffer);
  assert.ok(first.heard && again.heard, 'both plays are heard: each started with its sound');
  assert.ok(!first.ended && !again.ended);
  assert.deepStrictEqual(first.started, [0.04, 0.25], 'started now, from where the engine asked');
  assert.strictEqual(first.playbackStartTime, 0.04 - 0.25, 'the engine counts the clip\'s time from the real start');
  assert.strictEqual(short.getLength(), 72001, 'once decoded, the buffer has said how long it is');
  assert.strictEqual(short.error, false);
  assert.strictEqual(k2cAudio.stats.late, 2);
  assert.strictEqual(k2cAudio.stats.cacheBytes, ONE);
  const third_play = play(short);
  assert.strictEqual(third_play.buffer, short.buffer, 'a decoded clip plays at once');
  assert.ok(third_play.heard);
  assert.strictEqual(requests.length, 1);

  // A clip that cannot be had ends its sources, so their channels are free again.
  const lost = [play(bad), play(missing)];
  await settle();
  assert.ok(bad.error && missing.error);
  assert.ok(lost[0].stopped && lost[1].stopped && lost[0].ended && lost[1].ended);
  assert.strictEqual(play(bad).buffer, null, 'and is not asked for again');
  assert.strictEqual(requests.length, 3);

  // Over the budget the least recently played clip that is not playing goes.
  const other = play(second);
  await settle();
  assert.strictEqual(k2cAudio.stats.cacheBytes, 2 * ONE, 'both are playing: both stay, budget or not');
  assert.strictEqual(k2cAudio.stats.evicted, 0);
  [first, again, third_play].forEach((source) => source.end());
  const last = play(third);
  await settle();
  assert.strictEqual(short.buffer, null, 'the one played longest ago and silent now is let go');
  assert.ok(second.buffer && third.buffer, 'a playing clip and the newest one stay');
  assert.strictEqual(k2cAudio.stats.evicted, 1);
  assert.strictEqual(k2cAudio.stats.cacheBytes, 2 * ONE);
  assert.strictEqual(short.getLength(), 72001, 'its length stays what the buffer said');
  assert.ok(first.buffer, 'a source keeps what it was given');

  // Played again, it is decoded again, and this play is heard too.
  other.end();
  last.end();
  const back = play(short);
  await settle();
  assert.ok(back.buffer && back.buffer === short.buffer);
  assert.ok(back.heard, 'a clip whose sound was let go is heard when played again');
  assert.strictEqual(requests.filter((url) => url === 'audio/aa/short.ogg').length, 2);
  assert.strictEqual(k2cAudio.stats.decoded, 4);
  back.end();

  // Stopped while its sound is being decoded: it ends (its channel is free) and never plays; a
  // stop for later is kept for the real start.
  const fresh = WEBAudio.audioInstances[load(marker(704, 5), 16, 1, 0)];   // third's file, a new clip
  const pending = play(fresh);
  pending.stop();
  assert.ok(pending.stopped && pending.ended && pending.heard === false, 'a stop before the sound came ends it, silent');
  const later = play(fresh);
  later.stop(5);
  WEBAudio.audioContext.currentTime = 0.5;
  await settle();
  assert.ok(pending.started && !pending.heard, 'the stopped one is not started again');
  assert.ok(later.heard && !later.ended, 'the one stopped later plays until then');
  later.end();

  // The engine pauses and resumes a channel right after it started a clip (JS_Sound_SetPaused).
  // While the clip's sound is being decoded, the resumed play still gets it, from where the play
  // was to start.
  assert.deepStrictEqual(library.JS_Sound_Create_Channel__deps.filter((name) => !name.startsWith('$')), [], 'deps are library objects');
  const channel = WEBAudio.audioInstances[createChannel(0, 0)];
  const paced = WEBAudio.audioInstances[load(marker(832, 4), 16, 1, 0)];   // second's file, a new clip
  channel.playSoundClip(paced, WEBAudio.audioContext.currentTime, 0.1);
  const waitingPlay = channel.source;
  assert.strictEqual(waitingPlay.started, null, 'held: its sound is being decoded');
  channel.pause();
  assert.ok(waitingPlay.ended && !waitingPlay.heard, 'the paused source ends, silent: the pause stops it');
  assert.strictEqual(channel.source.playbackPausedAtPosition, 0.1, 'paused where it was to start');
  channel.resume();
  const resumed = channel.source;
  assert.notStrictEqual(resumed, waitingPlay);
  await settle();
  assert.ok(resumed.heard && !resumed.ended, 'the resumed play starts with its sound');
  assert.strictEqual(resumed.started[1], 0.1);
  resumed.end();
  const plain = WEBAudio.audioInstances[createChannel(0, 0)];
  plain.playSoundClip(paced, WEBAudio.audioContext.currentTime, 0);   // decoded now: Unity's own pause and resume
  plain.pause();
  plain.resume();
  assert.ok(plain.source.heard, 'a play that had its sound is resumed with it');
  plain.source.end();

  // The engine lets a clip go while a play waits for it: that play ends instead of holding its channel.
  const gone = WEBAudio.audioInstances[load(marker(768, 4), 16, 1, 0)];    // second's file, a new clip
  const waiting = play(gone);
  gone.release();
  await new Promise((resolve) => setImmediate(resolve));
  assert.ok(waiting.ended && !waiting.heard, 'a play whose clip was let go ends');
  await settle();

  // The engine lets a clip go: its sound goes with it.
  assert.ok(paced.buffer, 'the newest clip holds its sound');
  const before = k2cAudio.stats.cacheBytes;
  paced.release();
  assert.strictEqual(paced.buffer, null);
  assert.strictEqual(k2cAudio.stats.cacheBytes, before - ONE);

  // A streamed clip: a play that could not load is tried once more, and only once.
  k2cAudio.retryDelay = 0;
  const steady = music.createSourceNode();
  steady._startPlayback(2.5);
  await settle();
  assert.deepStrictEqual([players[0].plays, players[0].loads, players[0].currentTime], [1, 0, 2.5], 'a play that works is left alone');
  assert.strictEqual(steady.playPromise, null);
  refusals = [{ name: 'NotSupportedError', message: 'no supported source' }];
  const raced = music.createSourceNode();
  raced._startPlayback(0);
  await settle();
  await settle();
  assert.deepStrictEqual([players[1].plays, players[1].loads], [2, 1], 'loaded again and played');
  assert.strictEqual(k2cAudio.stats.retried, 1);
  const before_broken = warnings.length;
  refusals = [{ name: 'NotSupportedError', message: 'no supported source' }, { name: 'NotSupportedError', message: 'still none' }];
  music.createSourceNode()._startPlayback(0);
  await settle();
  await settle();
  assert.deepStrictEqual([players[2].plays, players[2].loads], [2, 1], 'one more try, not more');
  assert.strictEqual(warnings.length, before_broken + 1, 'a clip that stays unplayable is reported, not thrown');
  refusals = [{ name: 'NotAllowedError', message: 'no gesture yet' }];
  music.createSourceNode()._startPlayback(0);
  await settle();
  assert.deepStrictEqual([players[3].plays, players[3].loads], [1, 0], 'no gesture yet: nothing to retry');
  refusals = [{ name: 'NotSupportedError', message: 'no supported source' }];
  const stopped = music.createSourceNode();
  k2cAudio.retryDelay = 5;
  stopped._startPlayback(0);
  await new Promise((resolve) => setTimeout(resolve, 1));
  stopped.pauseRequested = true;                  // Unity's stop while a start is pending
  await settle();
  await settle();
  assert.deepStrictEqual([players[4].plays, players[4].loads], [1, 0], 'stopped while waiting: not started again');
  assert.strictEqual(stopped.pauseRequested, false);

  assert.strictEqual(Module.k2cAudioStats, k2cAudio.stats);
  assert.strictEqual(k2cAudio.stats.streamed, 1);
  assert.strictEqual(k2cAudio.stats.lazy, 9, 'six clips, and three loaded again for the stop, pause and release cases');
  assert.strictEqual(k2cAudio.stats.retried, 3);
  assert.strictEqual(k2cAudio.stats.failed, 5, 'two markers that name no clip, one bad file, one missing, one stream that stayed unplayable');
  assert.strictEqual(k2cAudio.stats.plain, 3);
  assert.strictEqual(warnings.length, 5);
  console.log(JSON.stringify(k2cAudio.stats));
})().catch((error) => { console.error(error); process.exit(1); });
