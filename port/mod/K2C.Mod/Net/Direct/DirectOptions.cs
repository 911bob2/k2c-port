// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

// What a session's direct paths may do, and every bound of the signalling (the reasons are in
// docs/research/direct-path.md 5.3 and 6.3). No Unity or game types.

namespace K2C.Mod.Net.Direct
{
    public sealed class DirectOptions
    {
        /// <summary>
        /// Exchange LINK_CAPS at all. False makes this side behave like the browser build, which has
        /// no link layer (it sends none and ignores the peer's): a test knob for the tests of a
        /// session with such a peer.
        /// </summary>
        public bool Announce = true;

        /// <summary>The player's "Connect directly" setting.</summary>
        public bool AllowDirect = true;

        /// <summary>STUN servers, comma-separated ("stun:host[:port]"); empty: host candidates only.</summary>
        public string Stun = "";

        /// <summary>Local address to bind and the only host candidate ("127.0.0.1" in tests), or null.</summary>
        public string Bind;

        /// <summary>Accept loopback candidates from the peer, and offer this side's (tests on one machine only).</summary>
        public bool AllowLoopback;

        /// <summary>
        /// Offer host candidates. False offers server-reflexive candidates only (the NAT emulator's
        /// test knob: the emulator, as STUN server, is then the only address in the description).
        /// </summary>
        public bool OfferHost = true;

        /// <summary>This is the browser build (LINK_CAPS flag 2).</summary>
        public bool Browser;

        /// <summary>A gathering that has not finished by then is cut short (no trickle; direct-path.md 5.1).</summary>
        public int GatherMs = 5000;

        // ---- joiner: offers taken from the host -------------------------------------------------
        public int OfferMinGapMs = 10000;
        public int MaxOffers = 10;

        // ---- host: attempts per peer ------------------------------------------------------------
        public int MaxAttempts = 10;
        /// <summary>Waits before the next attempt after the first, second, ... end of one (the last repeats).</summary>
        public int[] RetryWaitsMs = { 30000, 60000, 120000, 240000, 300000 };
        /// <summary>After two attempts in a row that never opened: one attempt this often.</summary>
        public int NeverConnectedWaitMs = 600000;
        /// <summary>A joiner's "retry please" is heard at most this often.</summary>
        public int RetryPleaseGapMs = 30000;

        // ---- both -------------------------------------------------------------------------------
        /// <summary>An attempt that a peer's LINK_CAPS update (its setting changed) triggers waits at least this long after the previous update.</summary>
        public int CapsUpdateGapMs = 2000;

        public DirectOptions Clone()
        {
            var copy = (DirectOptions)MemberwiseClone();
            copy.RetryWaitsMs = (int[])RetryWaitsMs.Clone();
            return copy;
        }
    }
}
