// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

// Who may join a room as what, and which game messages a watcher gets, sends and has forwarded
// (docs/port/multiplayer.md, "Watching"). Pure C#: no Unity or game types, so it compiles into the
// stand-alone tests under tests/unit/net. Message codes are the game's (NetworkMessageCodes).

namespace K2C.Mod.Net
{
    public static class WatchRules
    {
        /// <summary>The relay room: host, playing client, watcher.</summary>
        public const int RoomPeers = 3;

        /// <summary>
        /// The host's answer to a ROLE request (Framing.Answer*). At most one player and one
        /// watcher; a player asking while the player's place is taken is offered to watch.
        /// </summary>
        public static byte Decide(bool playerPresent, bool watcherPresent, byte requested)
        {
            if (requested == Framing.RoleWatch)
                return watcherPresent ? Framing.AnswerFull : Framing.AnswerWatcher;
            if (!playerPresent) return Framing.AnswerPlayer;
            return watcherPresent ? Framing.AnswerFull : Framing.AnswerOfferWatch;
        }

        /// <summary>
        /// Whether a message the host game sends to its client is copied to a watching peer. Left
        /// out: the client's own join and catch-up traffic (the watcher gets its own) and the
        /// heartbeat, which is per connection.
        /// </summary>
        public static bool FansOut(byte code)
        {
            switch (code)
            {
                case 20: // platform connect
                case 22: // leave now
                case 30: // heartbeat
                case 31: // heartbeat answer
                case 41: // handshake answer
                case 45: // catch-up complete
                case 50: // world info
                case 60: // appearance choice allowed
                case 80: // date catch-up
                case 81: // queued weather catch-up
                case 82: // queued music catch-up
                case 83: // island dates catch-up
                case 85: // world sync chunk
                case 110: // pool catch-up
                    return false;
                default:
                    return true;
            }
        }

        /// <summary>
        /// Whether a message from the playing client is forwarded to a watcher after the host game
        /// handled it: the client's own objects (spawns, despawns, their position and calls), which
        /// the host never echoes, and its calls on shared objects.
        /// </summary>
        public static bool Forwards(byte code) => code == 70 || code == 90 || code == 100 || code == 111 || code == 112;

        /// <summary>The game messages a watcher's game may send at all (the rest is withheld).</summary>
        public static bool WatcherMaySend(byte code)
        {
            switch (code)
            {
                case 30: // heartbeat
                case 31: // heartbeat answer
                case 40: // handshake
                case 42: // catch-up request
                case 46: // ready
                case 70: // static calls: only the two requests below pass (checked by the caller)
                case 84: // world sync request
                case 86: // next world sync chunk
                    return true;
                default:
                    return false;
            }
        }

        /// <summary>Static calls a watcher may make: requests the host answers with current state.</summary>
        public static bool IsStaticRequest(short rpc) => rpc == 1028 || rpc == 1056;
    }
}
