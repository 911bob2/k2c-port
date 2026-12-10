// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using Coatsink.Common;
using UnityEngine;

namespace K2C.Mod.Net
{
    /// <summary>
    /// A joining client's wait for the host's world and catch-up, measured by progress instead of
    /// a fixed time (docs/port/multiplayer.md, "Slow games").
    ///
    /// The game's join flow asks the host for the world and then waits a fixed 60 real seconds for
    /// the catch-up to finish. The host sends its catch-up spread over frames (at least one per
    /// synchronised pool), so on a host drawing a few frames per second it takes longer than that
    /// and the client gives up although everything is still arriving. For our relay sessions that
    /// one wait is replaced (NetHooks.RealSeconds) by one that ends only when nothing but
    /// heartbeats has come from the host for <see cref="IdleLimit"/> seconds, or after
    /// <see cref="HardLimit"/> seconds in all. Ending it means what the fixed wait's ending meant:
    /// the game's own "timed out waiting for host's catchup" handling.
    /// </summary>
    internal static class CatchupWait
    {
        /// <summary>Seconds without progress before the client gives up (the game's own limit).</summary>
        public const float IdleLimit = 60f;

        /// <summary>Upper bound however slowly it trickles in.</summary>
        public const float HardLimit = 900f;

        /// <summary>The game's own wait at that point (ProgramDirector's join flow).</summary>
        public const float GameLimit = 60f;

        // A gap this long between two checks means this game itself was stalled (it loads the
        // received world in one go); that time does not count against the host.
        private const float OwnStall = 5f;

        private static RelayConnection _conn;
        private static float _started;
        private static float _lastCheck;
        private static float _ownStallUntil;

        /// <summary>
        /// True when this <paramref name="seconds"/> wait is the join flow's wait for the catch-up
        /// in one of our sessions: the game asked the host for the world in this very frame.
        /// </summary>
        public static bool Applies(float seconds)
        {
            if (seconds != GameLimit) return false;
            var conn = Session.JoiningConnection;
            return conn != null && conn.WorldRequestFrame == Time.frameCount;
        }

        public static Wait Create()
        {
            _conn = Session.JoiningConnection;
            _started = _lastCheck = _ownStallUntil = Time.realtimeSinceStartup;
            Trace.Log("net: waiting for the host's world and catch-up while they keep arriving (gives up after " +
                      IdleLimit + " s without any, or " + HardLimit + " s in all)");
            return Wait.Until.True(GivenUp);
        }

        private static bool GivenUp()
        {
            var now = Time.realtimeSinceStartup;
            if (now - _lastCheck > OwnStall) _ownStallUntil = now;
            _lastCheck = now;
            if (now - _started > HardLimit)
            {
                Debug.LogWarning("[K2C] net: the host's catch-up took more than " + HardLimit + " s");
                return true;
            }
            var conn = _conn;
            if (conn == null || conn.Disposed) return true; // the session ended (left, or lost the relay): nothing more will come
            var last = Mathf.Max(conn.LastProgress, Mathf.Max(_started, _ownStallUntil));
            if (now - last <= IdleLimit) return false;
            Debug.LogWarning("[K2C] net: nothing from the host for " + IdleLimit + " s while waiting for its catch-up");
            return true;
        }

        /// <summary>Whether a join that is still in progress made progress recently (Session's own join deadline).</summary>
        public static bool Progressing(RelayConnection conn, float now) =>
            conn != null && conn.LastProgress >= 0f && now - conn.LastProgress < IdleLimit;
    }
}
