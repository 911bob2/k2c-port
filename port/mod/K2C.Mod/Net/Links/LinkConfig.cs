// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

// Every bound and timeout of a PeerLink. The reasons are in docs/research/direct-path-links.md,
// "Bounds and timeouts". No Unity or game types.

using System;

namespace K2C.Mod.Net.Links
{
    public sealed class LinkConfig
    {
        // ---- sender ------------------------------------------------------------------------

        /// <summary>
        /// Frames given to Send and not yet acknowledged (sent or still waiting), payload bytes.
        /// Beyond it the link ends with "backlog". 8 times the largest expected (direct-path.md 6.4).
        /// </summary>
        public int MaxRetainedBytes = 8 * 1024 * 1024;
        public int MaxRetainedFrames = 8192;

        /// <summary>
        /// LDATA frames (wire bytes) sent on the relay that the receiver has not yet reported as
        /// arrived through the relay. Keeps this sender's share of the receiver's relay queue
        /// (1 MiB / 1024 frames, services/relay/PROTOCOL.md 9) bounded. See <see cref="ForHost"/>.
        /// </summary>
        public int RelayWindowBytes = 256 * 1024;
        public int RelayWindowFrames = 256;

        /// <summary>Wire bytes sent and not yet acknowledged while the direct path carries the data.</summary>
        public int DirectWindowBytes = 2 * 1024 * 1024;
        /// <summary>Nothing more is handed to the direct path while it reports more than this buffered.</summary>
        public long DirectMaxBuffered = 1024 * 1024;

        /// <summary>The oldest unacknowledged frame may wait this long; then "ack_timeout".</summary>
        public int AckTimeoutMs = 60000;

        // ---- receiver ----------------------------------------------------------------------

        /// <summary>
        /// Frames held because an earlier one is missing. Must be at least the peer's
        /// <see cref="MaxRetainedFrames"/> / <see cref="MaxRetainedBytes"/>: an honest peer can
        /// never make it overflow then (it cannot send further ahead than it retains).
        /// </summary>
        public int MaxReorderBytes = 8 * 1024 * 1024;
        public int MaxReorderFrames = 8192;

        /// <summary>
        /// Delivered frames the caller has not taken. Above it the link stops reading its paths
        /// (the peer's windows then fill); a soft bound: one reorder flush may pass it once.
        /// </summary>
        public int MaxOutputBytes = 4 * 1024 * 1024;
        public int MaxOutputFrames = 4096;

        /// <summary>Frames taken from one path per Tick, at most (a flood cannot hold the frame).</summary>
        public int MaxFramesPerTick = 2048;

        /// <summary>An ACK goes out at most this often per path, unless <see cref="AckBytes"/> arrived since.</summary>
        public int AckIntervalMs = 100;
        public int AckBytes = 64 * 1024;

        /// <summary>Nothing at all from the peer (it sends a keepalive every second): "peer_silent".</summary>
        public int PeerSilenceMs = 60000;

        // ---- both --------------------------------------------------------------------------

        /// <summary>Something goes to the peer on the relay at least this often (an ACK if nothing else).</summary>
        public int KeepaliveMs = 1000;

        // ---- direct path -------------------------------------------------------------------

        public int ProbeIntervalMs = 1000;
        /// <summary>PROBE_REPLYs are sent at most this often; further PROBEs are counted and ignored.</summary>
        public int ProbeReplyMinGapMs = 250;
        /// <summary>A direct path that is attached but never opens is given up after this.</summary>
        public int DirectOpenTimeoutMs = 15000;
        /// <summary>
        /// Silence on the direct path (nothing received; unconfirmed: no reply to a PROBE) after
        /// which it is dead, provided the relay has shown the peer alive for
        /// <see cref="RelayEvidenceMs"/> after the last direct frame; otherwise after
        /// <see cref="DirectHardSilenceMs"/>. A peer whose game stalls (loading) is silent on both
        /// paths and keeps its direct path; a dead direct path with a live peer goes in ~4 s.
        /// </summary>
        public int DirectSilenceMs = 4000;
        public int RelayEvidenceMs = 2000;
        public int DirectHardSilenceMs = 20000;

        /// <summary>
        /// The link's defaults for a host's link to a joiner: the joiner's relay queue has only
        /// the host as sender, so half of it (512 KiB / 512 frames, direct-path.md 6.5).
        /// </summary>
        public static LinkConfig ForHost() => new LinkConfig { RelayWindowBytes = 512 * 1024, RelayWindowFrames = 512 };

        /// <summary>
        /// A joiner's link to the host: the host's relay queue is shared by up to three joiners
        /// (max_peers 3), so a quarter each (256 KiB / 256 frames), which leaves room for ACKs.
        /// </summary>
        public static LinkConfig ForJoiner() => new LinkConfig();

        public LinkConfig Clone() => (LinkConfig)MemberwiseClone();

        /// <summary>Throws when the values cannot work together.</summary>
        public void Validate()
        {
            Require(MaxRetainedFrames >= 1 && MaxRetainedBytes >= LinkWire.MaxFrame, "retained bounds below one frame");
            Require(RelayWindowFrames >= 1 && RelayWindowBytes >= LinkWire.MaxWire, "relay window below one frame");
            Require(DirectWindowBytes >= LinkWire.MaxWire, "direct window below one frame");
            Require(MaxReorderFrames >= MaxRetainedFrames && MaxReorderBytes >= MaxRetainedBytes,
                    "reorder bounds below the retained bounds (an honest peer could overflow them)");
            Require(MaxOutputFrames >= 1 && MaxOutputBytes >= LinkWire.MaxWire, "output bound below one frame");
            Require(MaxFramesPerTick >= 1, "no frames per tick");
            Require(AckIntervalMs >= 0 && AckBytes >= 1, "ack pacing");
            Require(ProbeIntervalMs >= 1 && KeepaliveMs >= 1, "probe and keepalive intervals");
            Require(DirectSilenceMs > ProbeIntervalMs && DirectHardSilenceMs >= DirectSilenceMs, "silence below the probe interval");
            Require(RelayEvidenceMs > KeepaliveMs, "relay evidence needs more than one keepalive interval");
            Require(PeerSilenceMs > KeepaliveMs * 4 && AckTimeoutMs > DirectHardSilenceMs, "timeouts shorter than a path switch");
        }

        private static void Require(bool condition, string what)
        {
            if (!condition) throw new ArgumentException("LinkConfig: " + what);
        }
    }
}
