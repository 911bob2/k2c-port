// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System.Collections.Generic;
using UnityEngine;

namespace K2C.Mod
{
    /// <summary>
    /// Records which hooks fired. The first hit of each key is written to the player log with a
    /// "[K2C]" prefix, so a log shows which patches the game actually needed during a run.
    /// </summary>
    public static class Trace
    {
        private static readonly Dictionary<string, int> Hits = new Dictionary<string, int>();
        private static readonly object Gate = new object();

        public static void Once(string key, string message)
        {
            bool first;
            lock (Gate)
            {
                Hits.TryGetValue(key, out var count);
                Hits[key] = count + 1;
                first = count == 0;
            }
            if (first) Debug.Log("[K2C] " + message);
        }

        public static void Log(string message) => Debug.Log("[K2C] " + message);

        /// <summary>Hook keys and hit counts, as "key=count" strings.</summary>
        public static List<string> Snapshot()
        {
            var list = new List<string>();
            lock (Gate)
                foreach (var pair in Hits) list.Add(pair.Key + "=" + pair.Value);
            list.Sort();
            return list;
        }
    }
}
