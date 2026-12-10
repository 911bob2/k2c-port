// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using System.Collections.Generic;
using System.Globalization;
using System.Text;
using Coatsink.Common;
using UnityEngine;

namespace K2C.Mod.Net
{
    /// <summary>
    /// A digest of the authoritative game state that host and client must agree on when sampled
    /// at the same point of the host's message stream (Session.RequestSample). Which components
    /// go into the digest was established by running host and client side by side; the rest are
    /// reported as diagnostics only. See docs/port/multiplayer.md, "State hash".
    /// </summary>
    public static class StateHash
    {
        public sealed class Result
        {
            public string Hash;
            /// <summary>"name=value" of every hashed component, sorted by name.</summary>
            public string[] Components;
            /// <summary>"name=value" of components reported but not hashed.</summary>
            public string[] Diagnostics;
        }

        // Components seen to differ between host and client at the same sample point, and why
        // (docs/port/multiplayer.md has the measurements). Anything not listed is hashed.
        private static readonly string[] ExcludedPrefixes =
        {
            "diag.",
            // Beggars of the starting camps: the host places them as scene objects (set.beggars
            // counts them, the pool does not), the client spawns the same beggars from the pool
            // and never enters them in the set. Host 8/0 against client 0/8 at every sample.
            "pool.Beggar#",
            // Cosmetic objects each side spawns for itself: the ghost of the previous monarch
            // (host 1, client 2) and grass tufts (host ~131, client ~152).
            "pool.Ghost#",
            "pool.Grass#",
        };

        private static readonly HashSet<string> Excluded = new HashSet<string>(StringComparer.Ordinal)
        {
            "set.beggars", // see pool.Beggar above
            // Derived from the clock, which the host sends twice a second and the client
            // smooths: around dusk and dawn the two sides can disagree for a moment. The day
            // count (hashed) covers the progress of time.
            "night",
        };

        /// <summary>
        /// Computes the digest now, on the main thread. Null when no level is loaded.
        /// <paramref name="pendingPoolOps"/> (playing client only): per pool sync id, the net change
        /// of its own spawns and despawns the host had not handled at the marker; they are taken
        /// out of the pool counts so both sides count the same cut of the stream.
        /// </summary>
        public static Result Compute(IDictionary<int, int> pendingPoolOps = null)
        {
            if (!SingletonMonoBehaviour<Managers>.InstExists) return null;
            var managers = SingletonMonoBehaviour<Managers>.Inst;
            if (managers.director == null || managers.kingdom == null || CampaignSaveData.current == null) return null;
            var values = new SortedDictionary<string, long>(StringComparer.Ordinal);
            Collect(managers, values, pendingPoolOps);

            var hashed = new List<string>();
            var diagnostics = new List<string>();
            foreach (var pair in values)
            {
                var text = pair.Key + "=" + pair.Value.ToString(CultureInfo.InvariantCulture);
                if (IsHashed(pair.Key)) hashed.Add(text);
                else diagnostics.Add(text);
            }
            return new Result { Hash = Digest(hashed), Components = hashed.ToArray(), Diagnostics = diagnostics.ToArray() };
        }

        public static bool IsHashed(string name)
        {
            if (Excluded.Contains(name)) return false;
            foreach (var prefix in ExcludedPrefixes)
                if (name.StartsWith(prefix, StringComparison.Ordinal)) return false;
            return true;
        }

        /// <summary>FNV-1a, 64 bit, over "name=value\n" lines; 16 hex digits.</summary>
        public static string Digest(IList<string> lines)
        {
            var hash = 14695981039346656037UL;
            foreach (var line in lines)
            {
                foreach (var b in Encoding.UTF8.GetBytes(line + "\n"))
                {
                    hash ^= b;
                    hash *= 1099511628211UL;
                }
            }
            return hash.ToString("x16");
        }

        private static void Collect(Managers managers, SortedDictionary<string, long> values, IDictionary<int, int> pendingPoolOps)
        {
            var director = managers.director;
            var kingdom = managers.kingdom;
            var campaign = CampaignSaveData.current;

            // The client flips its day when its smoothed clock reaches midnight, a moment after the
            // host's midnight time update arrived. Counting a received but not yet applied
            // midnight makes the value match the host at every point of the stream.
            Add(values, "days", () => director.TotalDaysInReign +
                                      (!NetworkBigBoss.HasWorldAuth && director._receivedTimeTime >= 24f ? 1 : 0));
            Add(values, "night", () => director.IsNight ? 1 : 0);
            Add(values, "land", () => campaign.CurrentLand);
            Add(values, "biome", () => campaign.BiomeIndex);
            Add(values, "archers", () => kingdom.ArcherCount);
            Add(values, "knights", () => kingdom.KnightCount);
            Add(values, "javelins", () => kingdom.JavelinThrowerCount);
            Add(values, "fleet", () => kingdom.FleetBoatCount);
            Add(values, "castle", () => kingdom.castleBuilt ? 1 : 0);

            // Kingdom bookkeeping sets (filled on both sides as objects spawn).
            Add(values, "set.workers", () => kingdom._workers.Count);
            Add(values, "set.farmers", () => kingdom._farmers.Count);
            Add(values, "set.beggars", () => kingdom._beggars.Count);
            Add(values, "set.pikemen", () => kingdom._pikemen.Count);
            Add(values, "set.walls", () => kingdom._walls.Count);
            Add(values, "set.towers", () => kingdom._towers.Count);
            Add(values, "set.knights", () => kingdom._knights.Count);
            Add(values, "set.archers", () => kingdom._archers.Count);

            // Active objects of every pool the game synchronises.
            var pools = managers.pools != null ? managers.pools.cachedPools : null;
            if (pools != null)
            {
                foreach (var pool in pools)
                {
                    if (pool == null || !pool.sync) continue;
                    var name = pool.prefab != null ? pool.prefab.name : pool.name;
                    var key = "pool." + name + "#" + pool.syncID.ToString(CultureInfo.InvariantCulture);
                    var pending = 0;
                    if (pendingPoolOps != null) pendingPoolOps.TryGetValue(pool.syncID, out pending);
                    Add(values, key, () => pool.total - pool.cached - pending);
                    if (pending != 0) values["diag.inflight." + name] = pending;
                }
            }

            // Reported for diagnosis only.
            Add(values, "diag.coins", () => kingdom.playerOne != null ? kingdom.playerOne.coins : -1);
            Add(values, "diag.clock_minutes", () => (long)(director.currentTime * 60f));
        }

        private static void Add(SortedDictionary<string, long> values, string name, Func<long> read)
        {
            try
            {
                values[name] = read();
            }
            catch (Exception)
            {
                values[name] = -999;
            }
        }

        /// <summary>
        /// Test hook (automation only): changes this side's game state so that it no longer
        /// matches the other side. "days" moves the day counter by one through the director's
        /// own setter (host: the campaign's count; client: the count received from the host).
        /// </summary>
        public static bool Perturb(string what, out string detail)
        {
            detail = null;
            if (!SingletonMonoBehaviour<Managers>.InstExists || SingletonMonoBehaviour<Managers>.Inst.director == null)
            {
                detail = "no level is loaded";
                return false;
            }
            var managers = SingletonMonoBehaviour<Managers>.Inst;
            switch (string.IsNullOrEmpty(what) ? "days" : what)
            {
                case "days":
                {
                    var before = managers.director.TotalDaysInReign;
                    managers.director.TotalDaysInReign = before + 1;
                    detail = "days " + before + " -> " + managers.director.TotalDaysInReign;
                    Trace.Log("hash: perturbed " + detail);
                    return true;
                }
                case "archers":
                {
                    var kingdom = managers.kingdom;
                    var before = kingdom.ArcherCount;
                    kingdom._receivedArcherCount += 1;
                    detail = "received archer count " + before + " -> " + kingdom.ArcherCount;
                    Trace.Log("hash: perturbed " + detail);
                    return true;
                }
                default:
                    detail = "unknown perturbation '" + what + "' (days, archers)";
                    return false;
            }
        }
    }
}
