// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using System.Globalization;
using System.Text;
using UnityEngine;
using AutomationExtensions = K2C.Mod.Automation.Extensions;

namespace K2C.Mod.Testing
{
    /// <summary>
    /// The automation command <c>audio_pools</c>: the game's pools of sound emitters (AudioPool),
    /// one entry per emitter prefab that has played: how many it may have at once, how many it has,
    /// how many the engine says are playing, how often it played, and how many of those "playing"
    /// one-shots are past the end of their clip (a play that never ended holds its emitter, and a
    /// pool whose emitters are all held plays nothing more). It only reads.
    /// </summary>
    internal static class AudioReport
    {
        // A one-shot still "playing" this long after its clip's end is held, not late.
        private const float Overdue = 1.0f;

        public static void Register()
        {
            AutomationExtensions.Register("audio_pools", (line, reply) =>
            {
                try
                {
                    reply(Fields(line), null);
                }
                catch (Exception error)
                {
                    reply(null, "audio_pools: " + error.GetType().Name + ": " + error.Message);
                }
                return true;
            });
        }

        private static string Fields(string line)
        {
            var text = new StringBuilder(4096);
            text.Append("{\"listener_paused\":").Append(AudioListener.pause ? "true" : "false").Append(",\"pools\":[");
            int pools = 0, emitters = 0, playing = 0, held = 0;
            var all = AudioPool._pools;
            if (all != null)
            {
                foreach (var entry in all)
                {
                    var prefab = entry.Key;
                    var data = entry.Value;
                    if (prefab == null || data == null || data.pool == null) continue;
                    int busy = 0, stuck = 0;
                    foreach (var emitter in data.pool)
                    {
                        if (emitter == null) continue;
                        emitters++;
                        var source = emitter.source;
                        if (!emitter.IsPlaying) continue;
                        busy++;
                        if (source != null && !source.loop && source.clip != null && source.isPlaying &&
                            source.time > source.clip.length + Overdue)
                            stuck++;
                    }
                    playing += busy;
                    held += stuck;
                    if (pools++ > 0) text.Append(',');
                    text.Append("{\"name\":").Append(AutomationExtensions.Quote(prefab.name))
                        .Append(",\"max\":").Append(prefab.maxSimultaneous)
                        .Append(",\"size\":").Append(data.pool.Count)
                        .Append(",\"playing\":").Append(busy)
                        .Append(",\"held\":").Append(stuck)
                        .Append(",\"played\":").Append(data.timesPlayed)
                        .Append(",\"retrigger\":").Append(prefab.minRetriggerTime.ToString("0.###", CultureInfo.InvariantCulture))
                        .Append('}');
                }
            }
            text.Append("],\"emitters\":").Append(emitters).Append(",\"playing\":").Append(playing)
                .Append(",\"held\":").Append(held).Append('}');
            return text.ToString();
        }
    }
}
