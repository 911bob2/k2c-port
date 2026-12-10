// SPDX-License-Identifier: AGPL-3.0-or-later
//
// Audio clips loaded from files of their own.
//
// This is a JavaScript library for the linker. It is given after Unity's audio library and
// replaces two functions of it: JS_Sound_Load, which the engine calls with a clip's bytes when
// it loads the clip, and JS_Sound_Create_Channel, whose channels get a pause and resume that
// know a play still waiting for its sound (see `channel`). In this build a clip's bytes are a 16-byte marker (see k2c/webaudio.py):
// the tag "K2CAUDIO", the clip's index in the audio list, and the index's complement. The page
// provides the list before the engine starts:
//
//   Module.k2cAudio = { base: 'audio/', clips: [{file, bytes, seconds, channels, rate, load}, ...],
//                       decodeLimit: <seconds, optional>, cacheMiB: <optional>, prefetch: <optional> }
//
// A marked clip's file is at base + file. The game loads far more clips than it plays (nearly
// two thousand when a campaign starts), and decoded sound is large: 32-bit samples at the audio
// context's rate, about 11 MiB for a minute of mono. So nothing is decoded when a clip is
// loaded. Clips up to decodeLimit seconds are decoded when they are first played and kept while
// they fit a budget (cacheMiB; by default set from the device's memory), the least recently
// played going first; a clip that is played again after that is decoded again. A first play
// starts as soon as the file is decoded, which is late by the time of one fetch and one decode
// (its source is held until then, see `hold`: started without its sound it would stay silent,
// and so would the play the engine resumes after pausing it, see `channel`);
// to keep that short the files of loaded clips are fetched ahead into the browser's own cache,
// a few at a time (prefetch: false turns that off). Longer clips, the music and the ambience,
// are played by a media element, which streams and decodes as it plays; a play whose element
// could not load the file is tried once more a moment later (see `stream`). Bytes without a
// marker are handled as Unity's library handles them. Counters for tests and tuning are in
// Module.k2cAudioStats.

var LibraryK2cAudio = {
  $k2cAudio: {
    decodeLimit: 15,
    stats: { decoded: 0, streamed: 0, failed: 0, fetched: 0, plain: 0, lazy: 0, evicted: 0, late: 0,
             cacheBytes: 0, prefetched: 0, retried: 0 },
    retryDelay: 200,          // milliseconds before a streamed clip that did not load is loaded again
    tick: 0,
    held: [],                 // clips that hold a decoded buffer
    ahead: { queue: [], running: 0, seen: {} },

    // The clip a marker names, null for a damaged marker, undefined when the bytes are not a marker.
    find: function (heap, ptr, length) {
      var tag = [75, 50, 67, 65, 85, 68, 73, 79];          // "K2CAUDIO"
      if (length !== 16) return undefined;
      for (var i = 0; i < 8; i++) if (heap[ptr + i] !== tag[i]) return undefined;
      var list = Module['k2cAudio'];
      var index = (heap[ptr + 8] | heap[ptr + 9] << 8 | heap[ptr + 10] << 16 | heap[ptr + 11] << 24) >>> 0;
      var check = (heap[ptr + 12] | heap[ptr + 13] << 8 | heap[ptr + 14] << 16 | heap[ptr + 15] << 24) >>> 0;
      if (!list || ((index ^ check) >>> 0) !== 0xFFFFFFFF) return null;
      return list['clips'][index] || null;
    },

    // Bytes of decoded sound kept at most.
    budget: function () {
      var list = Module['k2cAudio'] || {};
      if (typeof list['cacheMiB'] === 'number') return list['cacheMiB'] * 1048576;
      var memory = typeof navigator !== 'undefined' ? navigator.deviceMemory : 0;    // GiB; Chrome only
      return (memory >= 8 ? 192 : memory >= 4 ? 96 : memory ? 48 : 96) * 1048576;
    },

    // Fetch the files of loaded clips into the browser's cache, three at a time.
    prefetch: function (url) {
      var list = Module['k2cAudio'] || {}, ahead = k2cAudio.ahead;
      if (list['prefetch'] === false || ahead.seen[url]) return;
      ahead.seen[url] = true;
      ahead.queue.push(url);
      k2cAudio.pump();
    },

    pump: function () {
      var ahead = k2cAudio.ahead;
      while (ahead.running < 3 && ahead.queue.length) {
        ahead.running++;
        var done = function () { ahead.running--; k2cAudio.stats.prefetched++; k2cAudio.pump(); };
        fetch(ahead.queue.shift(), { priority: 'low' })
          .then(function (response) { return response.arrayBuffer(); }).then(done, done);
      }
    },

    // Fetch and decode a clip for the sources that wait for it.
    decode: function (sound) {
      var stats = k2cAudio.stats;
      if (sound.k2cLoading) return;
      sound.k2cLoading = true;
      var failed = function (error) {
        sound.k2cLoading = false;
        sound.error = true;
        stats.failed++;
        console.warn('k2c audio: ' + sound.url + ': ' + error);
        // A source that never gets its sound never ends by itself: end it, so its channel is free.
        k2cAudio.end(sound);
      };
      fetch(sound.url).then(function (response) {
        if (!response.ok) throw new Error('HTTP ' + response.status);
        return response.arrayBuffer();
      }).then(function (data) {
        stats.fetched += data.byteLength;
        WEBAudio.audioContext.decodeAudioData(data, function (buffer) {
          sound.k2cLoading = false;
          if (sound.k2cReleased) return;
          sound.buffer = buffer;
          sound.k2cBytes = buffer.length * buffer.numberOfChannels * 4;
          sound.k2cFormat = { length: buffer.length, channels: buffer.numberOfChannels, rate: buffer.sampleRate };
          k2cAudio.held.push(sound);
          stats.cacheBytes += sound.k2cBytes;
          stats.decoded++;
          var waiting = sound.k2cWaiting;
          sound.k2cWaiting = [];
          waiting.forEach(function (source) { k2cAudio.release(source, buffer); });
          k2cAudio.trim(sound);
        }, failed);
      }).catch(failed);
    },

    // Let go of decoded clips, the least recently played first, until the budget holds. A clip
    // that is playing keeps its buffer (the source would hold on to it anyway).
    trim: function (keep) {
      var stats = k2cAudio.stats, budget = k2cAudio.budget();
      if (stats.cacheBytes <= budget) return;
      k2cAudio.held.sort(function (a, b) { return a.k2cUsed - b.k2cUsed; });
      k2cAudio.held = k2cAudio.held.filter(function (sound) {
        if (stats.cacheBytes <= budget * 0.75 || sound === keep || sound.k2cPlaying > 0) return true;
        sound.buffer = null;
        stats.cacheBytes -= sound.k2cBytes;
        stats.evicted++;
        return false;
      });
    },

    // A source that waits for its clip's sound is not started before the sound is there. A buffer
    // source started without a buffer has nothing to play when its start time comes and ends at
    // once (Chrome ends it in the first render quantum, about 10 ms); a buffer given to it later
    // is never played. A decode takes longer than that, so a first play started at once, as the
    // engine asks, was silent, and so was every play of a clip whose sound had been let go. So
    // until the sound is there, the source only remembers when and from where it is to start, and
    // a stop meanwhile ends it as a stopped source ends.
    hold: function (source) {
      var start = source.start, stop = source.stop;
      var held = { start: start, stop: stop, asked: null, stopAt: null };
      source.k2cHeld = held;
      source.start = function (when, offset) {
        if (held.asked) throw new Error('InvalidStateError: start() was already called');
        held.asked = [when || 0, offset || 0];
      };
      source.stop = function (when) {
        if (!held.asked) return stop.apply(source, arguments);        // not started: as Web Audio answers
        var at = when || 0;
        if (at > WEBAudio.audioContext.currentTime) { held.stopAt = at; return; }
        k2cAudio.release(source, null);
      };
    },

    // Give a held source its sound and start it now (late by the decode), or, with no sound, end it.
    release: function (source, buffer) {
      var held = source.k2cHeld, stats = k2cAudio.stats;
      if (!held) return;
      source.k2cHeld = null;
      source.start = held.start;
      source.stop = held.stop;
      if (buffer) try { source.buffer = buffer; } catch (e) {}
      if (!held.asked) return;                                        // never started: nothing to end
      var now = WEBAudio.audioContext.currentTime, when = Math.max(held.asked[0], now);
      try {
        source.start(when, held.asked[1]);
        if (!buffer) {
          source.stop();
          return;
        }
        stats.late++;
        // Where the engine thinks the clip is: from the real start.
        source.playbackStartTime = when - held.asked[1] / (source.playbackRate ? source.playbackRate.value : 1);
        if (held.stopAt !== null) source.stop(held.stopAt);
      } catch (e) {}
    },

    // A channel of Unity's library whose pause and resume know held sources. The engine pauses
    // and resumes a channel right after it starts a clip (JS_Sound_SetPaused). Unity's pause keeps
    // the source's buffer and position in a stand-in and ends the source; its resume plays that
    // buffer from that position. For a source still waiting for its sound the buffer is not there
    // yet, and the resumed play would have none: silent again. So the stand-in of a held source
    // keeps the clip itself, and the resume plays the clip, from where the held source was to start.
    channel: function (channel) {
      var pause = channel.pause, resume = channel.resume;
      channel.pause = function () {
        var source = this.source, held = source && source.k2cHeld;
        if (!held || !held.asked) return pause.apply(this, arguments);
        var sound = source.k2cSound, wait = Math.max(0, held.asked[0] - WEBAudio.audioContext.currentTime);
        pause.apply(this, arguments);
        var paused = this.source;
        if (paused && paused.isPausedMockNode) {
          paused.k2cSound = sound;
          paused.playbackPausedAtPosition = wait > 0 ? -wait : held.asked[1];
        }
      };
      channel.resume = function () {
        var paused = this.source;
        if (!paused || !paused.isPausedMockNode || paused.buffer || !paused.k2cSound) return resume.apply(this, arguments);
        // Unity's resume, with the clip in place of a clip made from the stand-in's missing buffer.
        var play = this.playSoundClip, sound = paused.k2cSound;
        this.playSoundClip = function (clip, startTime, offset) { return play.call(this, sound, startTime, offset); };
        try {
          return resume.apply(this, arguments);
        } finally {
          this.playSoundClip = play;
        }
      };
      return channel;
    },

    // End the sources that wait for a sound that will not come.
    end: function (sound) {
      var waiting = sound.k2cWaiting || [];
      sound.k2cWaiting = [];
      waiting.forEach(function (source) { k2cAudio.release(source, null); });
    },

    forget: function (sound) {
      sound.k2cReleased = true;
      k2cAudio.end(sound);
      if (!sound.buffer) return;
      sound.buffer = null;
      k2cAudio.stats.cacheBytes -= sound.k2cBytes;
      k2cAudio.held = k2cAudio.held.filter(function (other) { return other !== sound; });
    },

    // The sources of a streamed clip, with one more try for a play that could not load.
    // The game often starts one long clip on two elements in the same moment; when part of the
    // file is already in the browser's cache, Chrome may answer the second element with a cache
    // error, the element reports "no supported source", and that play would stay silent. The
    // file is fine: it is loaded again, once, a moment later. Everything else is as in Unity's
    // library, whose start routine this replaces.
    stream: function (sound, url) {
      var make = sound.createSourceNode;
      sound.createSourceNode = function () {
        var source = make.call(this), retried = false;
        source._startPlayback = function (offset) {
          if (source.playPromise || source.playTimeout) {
            source.mediaElement.currentTime = offset;
            source.pauseRequested = false;
            return;
          }
          source.mediaElement.currentTime = offset;
          source.playPromise = source.mediaElement.play();
          if (!source.playPromise) return;
          source.playPromise.then(function () {
            // A pause asked for between play() and the start is done now.
            if (source.pauseRequested) {
              source.mediaElement.pause();
              source.pauseRequested = false;
            }
            source.playPromise = null;
          }).catch(function (error) {
            source.playPromise = null;
            if (error && error.name === 'NotAllowedError') return;       // no gesture yet: as in Unity's library
            if (error && error.name === 'NotSupportedError' && !retried) {
              retried = true;
              k2cAudio.stats.retried++;
              source.playTimeout = setTimeout(function () {
                source.playTimeout = null;
                if (source.pauseRequested) {                             // stopped meanwhile
                  source.pauseRequested = false;
                  return;
                }
                source.mediaElement.load();
                source._startPlayback(offset);
              }, k2cAudio.retryDelay);
              return;
            }
            k2cAudio.stats.failed++;
            console.warn('k2c audio: ' + url + ': ' + (error && error.name ? error.name + ': ' + error.message : error));
          });
        };
        return source;
      };
    },

    load: function (clip) {
      var list = Module['k2cAudio'], stats = k2cAudio.stats, sound;
      var url = (list['base'] || '') + clip['file'];
      var limit = typeof list['decodeLimit'] === 'number' ? list['decodeLimit'] : k2cAudio.decodeLimit;
      if (clip['seconds'] <= limit) {
        sound = jsAudioCreateUncompressedSoundClip(null, false);
        // The engine takes a clip with an address as loaded (JS_Sound_GetLoadState); the sound
        // itself comes when the clip is first played.
        sound.url = url;
        sound.k2cWaiting = [];
        sound.k2cPlaying = 0;
        sound.k2cUsed = 0;
        // The game asks for a clip's length and format as soon as it has the clip, as it may on
        // every other platform; until the file has been decoded the answers come from the clip
        // list (in the units the decoded buffer has: frames at the audio context's rate), and
        // after the buffer was let go they stay what the buffer said.
        sound.getLength = function () {
          return this.k2cFormat ? this.k2cFormat.length : Math.round(clip['seconds'] * WEBAudio.audioContext.sampleRate);
        };
        sound.getNumberOfChannels = function () { return this.k2cFormat ? this.k2cFormat.channels : clip['channels']; };
        sound.getFrequency = function () { return this.k2cFormat ? this.k2cFormat.rate : WEBAudio.audioContext.sampleRate; };
        sound.createSourceNode = function () {
          var source = WEBAudio.audioContext.createBufferSource(), self = this;
          jsAudioMixinSetPitch(source);
          self.k2cUsed = ++k2cAudio.tick;
          self.k2cPlaying++;
          source.addEventListener('ended', function () { self.k2cPlaying--; });
          if (self.buffer) {
            source.buffer = self.buffer;
          } else if (!self.error) {
            k2cAudio.hold(source);
            source.k2cSound = self;
            self.k2cWaiting.push(source);
            k2cAudio.decode(self);
          }
          return source;
        };
        sound.release = function () { k2cAudio.forget(this); };
        stats.lazy++;
        k2cAudio.prefetch(url);
        return sound;
      }
      // A clip object of Unity's "compressed" kind, pointed at the file instead of a copy in
      // memory. Its own media element is there only to tell the length, which the clip list
      // tells here: it gets no file, so it costs no request and no player.
      sound = jsAudioCreateCompressedSoundClip(new ArrayBuffer(0), 0);
      URL.revokeObjectURL(sound.url);
      sound.url = url;
      sound.mediaElement.preload = 'none';
      sound.mediaElement.removeAttribute('src');
      sound.mediaElement.load();
      var samples = Math.round(clip['seconds'] * 44100);   // the unit Unity's library reports lengths in
      sound.getLength = function () { return samples; };
      sound.getNumberOfChannels = function () { return clip['channels']; };
      sound.getFrequency = function () { return clip['rate']; };
      k2cAudio.stream(sound, url);
      stats.streamed++;
      return sound;
    }
  },

  // Unity's channel, with pause and resume that know a source waiting for its sound (`channel`).
  JS_Sound_Create_Channel__proxy: 'sync',
  JS_Sound_Create_Channel__sig: 'vii',
  JS_Sound_Create_Channel__deps: ['$k2cAudio', '$WEBAudio', '$jsAudioCreateChannel'],
  JS_Sound_Create_Channel: function (callback, userData) {
    if (WEBAudio.audioWebEnabled == 0) return;
    WEBAudio.audioInstances[++WEBAudio.audioInstanceIdCounter] = k2cAudio.channel(jsAudioCreateChannel(callback, userData));
    return WEBAudio.audioInstanceIdCounter;
  },

  JS_Sound_Load__proxy: 'sync',
  JS_Sound_Load__sig: 'iiiii',
  JS_Sound_Load__deps: ['$k2cAudio', '$WEBAudio', '$jsAudioCreateUncompressedSoundClip', '$jsAudioMixinSetPitch',
                        '$jsAudioCreateUncompressedSoundClipFromCompressedAudio', '$jsAudioCreateCompressedSoundClip'],
  JS_Sound_Load: function (ptr, length, decompress, fmodSoundType) {
    if (WEBAudio.audioWebEnabled == 0) return 0;
    ptr >>>= 0;
    var sound, clip = k2cAudio.find(HEAPU8, ptr, length);
    if (clip) {
      sound = k2cAudio.load(clip);
    } else if (clip === null) {
      sound = jsAudioCreateUncompressedSoundClip(null, true);
      k2cAudio.stats.failed++;
      console.warn('k2c audio: a clip marker names no clip');
    } else {
      // Not a marker: sound made some other way. Small or "decompress on load" data is decoded,
      // the rest played compressed, as in Unity's library.
      var data = HEAPU8.buffer.slice(ptr, ptr + length);
      sound = decompress || length < 131072 ? jsAudioCreateUncompressedSoundClipFromCompressedAudio(data)
                                            : jsAudioCreateCompressedSoundClip(data, fmodSoundType);
      k2cAudio.stats.plain++;
    }
    Module['k2cAudioStats'] = k2cAudio.stats;
    WEBAudio.audioInstances[++WEBAudio.audioInstanceIdCounter] = sound;
    return WEBAudio.audioInstanceIdCounter;
  }
};

mergeInto(LibraryManager.library, LibraryK2cAudio);
