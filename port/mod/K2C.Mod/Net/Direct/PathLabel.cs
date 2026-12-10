// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

// Which path the network panel names (direct or relay) without flapping: a new path is shown
// only after it has held for HoldMs, and the label changes at most once per MinGapMs. A path that
// comes and goes every few seconds therefore reads as "relay" (the safe claim), and a steady
// direct path shows within a few seconds. No Unity or game types.

namespace K2C.Mod.Net.Direct
{
    public sealed class PathLabel
    {
        public const int HoldMs = 3000;
        public const int MinGapMs = 10000;

        private bool _shown;             // shown: direct
        private bool _seen;              // last observed: direct
        private long _seenSince;
        private long _changedAt = long.MinValue / 4;
        private bool _started;

        /// <summary>True while the label says "direct".</summary>
        public bool Direct => _shown;

        /// <summary>Label changes so far (for tests).</summary>
        public int Changes { get; private set; }

        /// <summary>Feed the path in use now; returns whether the label says direct.</summary>
        public bool Update(bool direct, long now)
        {
            if (!_started)
            {
                _started = true;
                _seen = direct;
                _seenSince = now;
            }
            if (direct != _seen)
            {
                _seen = direct;
                _seenSince = now;
            }
            if (_seen != _shown && now - _seenSince >= HoldMs && now - _changedAt >= MinGapMs)
            {
                _shown = _seen;
                _changedAt = now;
                Changes++;
            }
            return _shown;
        }

        public void Reset()
        {
            _shown = _seen = _started = false;
            _changedAt = long.MinValue / 4;
            Changes = 0;
        }
    }
}
