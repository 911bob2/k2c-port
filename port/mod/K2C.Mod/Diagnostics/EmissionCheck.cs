// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using System.Collections;
using System.Collections.Generic;
using System.Reflection;
using UnityEngine;
using UnityEngine.Rendering;

namespace K2C.Mod.Diagnostics
{
    /// <summary>
    /// Reads back the game's emission render targets (the second colour target sprites with
    /// emission write to, and the blurred chain built from it) and reports how much of each is
    /// lit: tells which step of the glow is lost when a graphics API shows none. Part of
    /// <see cref="RenderProbe"/>'s snapshot.
    /// </summary>
    internal static class EmissionCheck
    {
        private const BindingFlags Fields = BindingFlags.Instance | BindingFlags.NonPublic | BindingFlags.Public;

        public static IEnumerable<string> Take()
        {
            var pipeline = RenderPipelineManager.currentPipeline;
            if (pipeline == null)
            {
                yield return "emission: no render pipeline";
                yield break;
            }
            var type = pipeline.GetType();
            var forced = type.GetField("_forceDisableRenderEmissive", Fields | BindingFlags.Static);
            yield return "emission: pipeline " + type.Name + " forceDisable=" +
                         (forced != null ? forced.GetValue(forced.IsStatic ? null : pipeline) : "?");
            var objects = type.GetField("_emissiveObjectsTexture", Fields)?.GetValue(pipeline) as RenderTexture;
            yield return "emission: objects " + Measure(objects);
            if (type.GetField("_emissionTextures", Fields)?.GetValue(pipeline) is IList chain)
            {
                for (var i = 0; i < chain.Count && i < 3; i++)
                    yield return "emission: chain[" + i + "] " + Measure(chain[i] as RenderTexture);
            }
            else
            {
                yield return "emission: no chain";
            }
            var final = Shader.GetGlobalTexture("_FinalEmissionTex") as RenderTexture;
            yield return "emission: _FinalEmissionTex " + (final != null ? final.name : "null") + " " + Measure(final);
        }

        /// <summary>Size, format, and the lit pixels' count and brightest rgb and alpha.</summary>
        private static string Measure(RenderTexture rt)
        {
            if (rt == null) return "null";
            var s = rt.name + " " + rt.width + "x" + rt.height + " " + rt.graphicsFormat + " created=" + rt.IsCreated();
            if (!rt.IsCreated()) return s;
            Texture2D read = null;
            var previous = RenderTexture.active;
            try
            {
                read = new Texture2D(rt.width, rt.height, TextureFormat.RGBA32, false);
                RenderTexture.active = rt;
                read.ReadPixels(new Rect(0, 0, rt.width, rt.height), 0, 0);
                read.Apply();
                int lit = 0, maxRgb = 0, maxA = 0;
                long sum = 0;
                foreach (var c in read.GetPixels32())
                {
                    var rgb = Math.Max(c.r, Math.Max(c.g, c.b));
                    if (rgb > 0 || c.a > 0) lit++;
                    sum += rgb;
                    if (rgb > maxRgb) maxRgb = rgb;
                    if (c.a > maxA) maxA = c.a;
                }
                return s + " lit " + lit + " maxRgb " + maxRgb + " maxA " + maxA + " sumRgb " + sum;
            }
            catch (Exception e)
            {
                return s + " readback failed: " + e.GetType().Name + " " + e.Message;
            }
            finally
            {
                RenderTexture.active = previous;
                if (read != null) UnityEngine.Object.Destroy(read);
            }
        }
    }
}
