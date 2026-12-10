// SPDX-License-Identifier: AGPL-3.0-or-later
using System;
using System.Collections.Generic;
using System.Globalization;
using System.Text;
using UnityEngine;
using UnityEngine.Experimental.Rendering;
using UnityEngine.Profiling;

namespace K2C.Mod.Automation
{
    /// <summary>
    /// The automation command <c>memory</c>: what the engine says about its own memory, and the
    /// loaded textures, sound clips and meshes by size. It only reads; it is there to see where
    /// the memory of a running game goes (the browser build on phones above all).
    /// </summary>
    internal static class MemoryReport
    {
        private const int Largest = 12;

        public static void Register()
        {
            Extensions.Register("memory", (line, reply) =>
            {
                try
                {
                    reply(Fields(), null);
                }
                catch (Exception error)
                {
                    reply(null, "memory: " + error.GetType().Name + ": " + error.Message);
                }
                return true;
            });
        }

        private static string Fields()
        {
            var text = new StringBuilder(2048);
            text.Append("{\"engine\":{");
            Number(text, "allocated", Profiler.GetTotalAllocatedMemoryLong()).Append(',');
            Number(text, "reserved", Profiler.GetTotalReservedMemoryLong()).Append(',');
            Number(text, "unused_reserved", Profiler.GetTotalUnusedReservedMemoryLong()).Append(',');
            Number(text, "managed_heap", Profiler.GetMonoHeapSizeLong()).Append(',');
            Number(text, "managed_used", Profiler.GetMonoUsedSizeLong()).Append(',');
            Number(text, "graphics_driver", Profiler.GetAllocatedMemoryForGraphicsDriver()).Append(',');
            Number(text, "temp_allocator", Profiler.GetTempAllocatorSize()).Append(',');
            Number(text, "system_memory_mb", SystemInfo.systemMemorySize).Append(',');
            Number(text, "graphics_memory_mb", SystemInfo.graphicsMemorySize);
            text.Append("},");

            // Textures: every kind, with the plain 2D ones split by whether a copy stays in memory.
            // "bytes" is what the engine's profiler says, which leaves out pixels that live only
            // with the graphics driver; "pixel_bytes" is worked out from size, format and mip
            // levels, and is what the driver holds for the texture. The largest are listed by it.
            var textures = Resources.FindObjectsOfTypeAll<Texture>();
            long all = 0, readable = 0, render = 0, pixels = 0;
            int readableCount = 0, renderCount = 0;
            var sized = new List<KeyValuePair<long, Texture>>(textures.Length);
            var byFormat = new Dictionary<string, long>();
            foreach (var texture in textures)
            {
                var bytes = Profiler.GetRuntimeMemorySizeLong(texture);
                all += bytes;
                var held = PixelBytes(texture);
                pixels += held;
                var format = texture.graphicsFormat.ToString();
                byFormat.TryGetValue(format, out var soFar);
                byFormat[format] = soFar + held;
                sized.Add(new KeyValuePair<long, Texture>(held, texture));
                if (texture is RenderTexture)
                {
                    render += bytes;
                    renderCount++;
                }
                else if (texture is Texture2D flat && flat.isReadable)
                {
                    readable += bytes;
                    readableCount++;
                }
            }
            sized.Sort((a, b) => b.Key.CompareTo(a.Key));
            text.Append("\"textures\":{");
            Number(text, "count", textures.Length).Append(',');
            Number(text, "bytes", all).Append(',');
            Number(text, "pixel_bytes", pixels).Append(',');
            Number(text, "readable_count", readableCount).Append(',');
            Number(text, "readable_bytes", readable).Append(',');
            Number(text, "render_count", renderCount).Append(',');
            Number(text, "render_bytes", render).Append(",\"by_format\":{");
            var first = true;
            foreach (var entry in byFormat)
            {
                if (!first) text.Append(',');
                first = false;
                text.Append(Extensions.Quote(entry.Key)).Append(':').Append(entry.Value.ToString(CultureInfo.InvariantCulture));
            }
            text.Append("},\"largest\":[");
            for (var i = 0; i < sized.Count && i < Largest; i++)
            {
                var texture = sized[i].Value;
                if (i > 0) text.Append(',');
                text.Append("{\"name\":").Append(Extensions.Quote(texture.name ?? "")).Append(',');
                Number(text, "bytes", Profiler.GetRuntimeMemorySizeLong(texture)).Append(',');
                Number(text, "pixel_bytes", sized[i].Key).Append(',');
                Number(text, "width", texture.width).Append(',');
                Number(text, "height", texture.height).Append(',');
                Number(text, "mips", texture.mipmapCount).Append(",\"format\":")
                    .Append(Extensions.Quote(texture.graphicsFormat.ToString())).Append(",\"kind\":")
                    .Append(Extensions.Quote(texture.GetType().Name)).Append(",\"readable\":")
                    .Append(texture is Texture2D flat && flat.isReadable ? "true" : "false").Append('}');
            }
            text.Append("]},");

            Group(text, "audio_clips", Resources.FindObjectsOfTypeAll<AudioClip>()).Append(',');
            Group(text, "meshes", Resources.FindObjectsOfTypeAll<Mesh>()).Append(',');
            Group(text, "sprites", Resources.FindObjectsOfTypeAll<Sprite>()).Append(',');
            Group(text, "animation_clips", Resources.FindObjectsOfTypeAll<AnimationClip>()).Append(',');
            Group(text, "materials", Resources.FindObjectsOfTypeAll<Material>()).Append(',');
            Group(text, "game_objects", Resources.FindObjectsOfTypeAll<GameObject>());
            text.Append('}');
            return text.ToString();
        }

        // Bytes of a texture's pixels as the graphics driver holds them: blocks of its format over
        // its size, a third more with mip levels, six faces for a cube.
        private static long PixelBytes(Texture texture)
        {
            try
            {
                var format = texture.graphicsFormat;
                if (format == GraphicsFormat.None) return 0;
                long blockWidth = Math.Max(1, (int)GraphicsFormatUtility.GetBlockWidth(format));
                long blockHeight = Math.Max(1, (int)GraphicsFormatUtility.GetBlockHeight(format));
                long blockBytes = GraphicsFormatUtility.GetBlockSize(format);
                var bytes = ((texture.width + blockWidth - 1) / blockWidth) * ((texture.height + blockHeight - 1) / blockHeight) * blockBytes;
                if (texture.mipmapCount > 1) bytes = bytes * 4 / 3;
                if (texture.dimension == UnityEngine.Rendering.TextureDimension.Cube) bytes *= 6;
                return bytes;
            }
            catch (Exception)
            {
                return 0;
            }
        }

        private static StringBuilder Group<T>(StringBuilder text, string name, T[] objects) where T : UnityEngine.Object
        {
            long bytes = 0;
            foreach (var one in objects) bytes += Profiler.GetRuntimeMemorySizeLong(one);
            text.Append('"').Append(name).Append("\":{");
            Number(text, "count", objects.Length).Append(',');
            return Number(text, "bytes", bytes).Append('}');
        }

        private static StringBuilder Number(StringBuilder text, string name, long value) =>
            text.Append('"').Append(name).Append("\":").Append(value.ToString(CultureInfo.InvariantCulture));
    }
}
