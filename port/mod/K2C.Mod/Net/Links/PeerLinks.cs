// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

// One PeerLink per peer of a session, each with its relay path fed from the one relay socket.
// The session's pump hands every binary relay item to Route (in relay order) and every control
// item through to its own handlers; Tick runs each link once per frame. Not wired in yet: see
// docs/research/direct-path-links.md, "Wiring". No Unity or game types.

using System;
using System.Collections.Generic;

namespace K2C.Mod.Net.Links
{
    public sealed class PeerLinks
    {
        private sealed class Entry
        {
            public PeerLink Link;
            public QueuedPath Relay;
        }

        private readonly Dictionary<int, Entry> _peers = new Dictionary<int, Entry>();
        private readonly Func<int, byte[], int, int, bool> _relaySend;
        private readonly Func<bool> _relayUp;

        /// <param name="relaySend">Sends one payload to a peer through the relay (<c>RelayClient.SendBinary</c>).</param>
        /// <param name="relayUp">Whether the relay socket is open (<c>RelayClient.Open</c>).</param>
        public PeerLinks(Func<int, byte[], int, int, bool> relaySend, Func<bool> relayUp)
        {
            _relaySend = relaySend ?? throw new ArgumentNullException(nameof(relaySend));
            _relayUp = relayUp ?? throw new ArgumentNullException(nameof(relayUp));
        }

        public int Count => _peers.Count;

        /// <summary>Starts a link for a peer the relay announced (replacing any earlier one of that id).</summary>
        public PeerLink Add(int peer, LinkConfig config, long now)
        {
            Remove(peer, false);
            var id = peer;
            var relay = new QueuedPath((buffer, offset, count) => _relaySend(id, buffer, offset, count), _relayUp);
            var entry = new Entry { Link = new PeerLink(relay, config, now), Relay = relay };
            _peers[peer] = entry;
            return entry.Link;
        }

        public PeerLink Get(int peer) => _peers.TryGetValue(peer, out var entry) ? entry.Link : null;

        /// <summary>
        /// A binary relay item from <paramref name="peer"/>, in relay order. False when no link
        /// takes it (unknown peer, or its link ended): the caller drops it.
        /// </summary>
        public bool Route(int peer, byte[] payload)
        {
            if (!_peers.TryGetValue(peer, out var entry) || entry.Link.Ended) return false;
            return entry.Relay.Enqueue(payload);
        }

        /// <summary>
        /// The relay said the peer left (or was kicked): everything the relay delivered before
        /// that is read first, then the link ends. Delivered frames stay takeable from the
        /// returned link until the caller drops it.
        /// </summary>
        public PeerLink Remove(int peer, bool drainFirst, long now = 0)
        {
            if (!_peers.TryGetValue(peer, out var entry)) return null;
            // Bounded: a caller that does not take the delivered frames stops the reading.
            for (var i = 0; drainFirst && i < 64 && entry.Relay.Queued > 0 && !entry.Link.Ended; i++)
            {
                var before = entry.Relay.Queued;
                entry.Link.Tick(now);
                if (entry.Relay.Queued == before) break;
            }
            entry.Link.Close(false);
            _peers.Remove(peer);
            return entry.Link;
        }

        /// <summary>Once per frame, after the relay items of the frame were routed.</summary>
        public void Tick(long now)
        {
            foreach (var pair in _peers) pair.Value.Link.Tick(now);
        }
    }
}
