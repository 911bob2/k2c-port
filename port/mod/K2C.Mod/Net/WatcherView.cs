// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using Coatsink.Common;
using UnityEngine;

namespace K2C.Mod.Net
{
    /// <summary>
    /// The watcher's side of the world (docs/port/multiplayer.md, "Watching"): the game's join flow
    /// makes the joining player the owner of player two; on a watcher player two belongs to the
    /// other player, so it stays remote, input goes nowhere and the camera follows the host's
    /// monarch.
    /// </summary>
    internal static class WatcherView
    {
        /// <summary>
        /// Instead of the client's handling of the host's "player two is here" call: place and show
        /// player two, but leave it to the position updates of the player who owns it.
        /// </summary>
        public static void PlaceSecondMonarch()
        {
            var x = ByteBuffer.ReadFloat(); // the call's payload, read as the game's handler would
            if (!SingletonMonoBehaviour<Managers>.InstExists) return;
            var second = SingletonMonoBehaviour<Managers>.Inst.kingdom != null ? SingletonMonoBehaviour<Managers>.Inst.kingdom.playerTwo : null;
            if (second == null)
            {
                Debug.LogWarning("[K2C] watch: player two is not there yet");
                return;
            }
            second.transform.position = second.transform.position.RepX(x);
            second.gameObject.SetActive(true);
            KeepRemote(second);
            Trace.Log("watch: player two placed at x=" + x.ToString("0.0") + " and left to its owner");
        }

        private static void KeepRemote(Player second)
        {
            second.hasLocalAuthority = false;
            var sync = second.GetComponent<PositionSync>();
            if (sync != null) sync.SetLocalSyncState(false);
            if (second.wallet != null) second.wallet.SetCurrencyBagVisible(false);
        }

        /// <summary>Set while the watcher's game handles a pool despawn (112) from the stream.</summary>
        internal static bool StreamDespawn;
        /// <summary>Local despawns of synchronised objects left to the stream (see <see cref="HoldsDespawn"/>).</summary>
        public static long DespawnsLeftToStream;

        /// <summary>
        /// Whether a despawn of a synchronised object is skipped on a watcher. A client's game
        /// despawns some objects of the host on its own and tells the host (a coin it sees
        /// sucked into a purse, for one); on the watcher the same object goes again when the
        /// playing client's despawn is forwarded, and the game pushes it into its pool twice
        /// (the pool count goes negative). So while watching, such objects go only when the
        /// stream says so, at the point of the stream where the host removed them.
        /// </summary>
        public static bool HoldsDespawn(Pool pool, GameObject clone)
        {
            if (StreamDespawn || pool == null || !pool.sync || clone == null) return false;
            if (!Session.IsWatching || Session.State != SessionState.Connected) return false;
            DespawnsLeftToStream++;
            Trace.Once("watch.despawn.held", "watch: local despawns of synchronised objects are left to the stream (first: " + clone.name + ")");
            return true;
        }

        /// <summary>Once the watcher's game is playing: no input, camera on player one. False if not possible yet.</summary>
        public static bool Apply()
        {
            try
            {
                if (!SingletonMonoBehaviour<Managers>.InstExists) return false;
                var managers = SingletonMonoBehaviour<Managers>.Inst;
                if (managers.game == null || managers.kingdom == null || managers.kingdom.playerOne == null) return false;
                // The client's run start hands input and the camera to player two (Game.Run).
                DespawnsLeftToStream = 0;
                managers.game.SendInputTo(null);
                managers.game.SendSecondaryInputTo(null);
                if (managers.kingdom.playerTwo != null) KeepRemote(managers.kingdom.playerTwo);
                // Picks player one when player two has no local authority.
                SingletonMonoBehaviour<CameraMarshaller>.Inst.RefreshCamTargets();
                Trace.Log("watch: watching; input released, camera on the host's monarch");
                return true;
            }
            catch (Exception error)
            {
                Debug.LogException(error);
                return true; // do not retry every frame
            }
        }
    }
}
