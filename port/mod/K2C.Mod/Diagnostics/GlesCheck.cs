// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using System.Collections.Generic;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using UnityEngine;

namespace K2C.Mod.Diagnostics
{
    /// <summary>
    /// Compiles and links GL ES programs from text files on the render thread and reports the
    /// driver's verdict and limits: shows why a program fails on a device. Reads
    /// <c>&lt;persistentDataPath&gt;/k2c-gl/*.vert</c> with the matching <c>.frag</c>.
    /// </summary>
    internal static class GlesCheck
    {
        private const string Lib = "GLESv3";
        private const uint VertexShader = 0x8B31, FragmentShader = 0x8B30;
        private const uint CompileStatus = 0x8B81, LinkStatus = 0x8B82, ActiveUniforms = 0x8B86;

        [DllImport(Lib)] private static extern uint glCreateShader(uint type);
        [DllImport(Lib)] private static extern void glShaderSource(uint shader, int count, string[] sources, int[] lengths);
        [DllImport(Lib)] private static extern void glCompileShader(uint shader);
        [DllImport(Lib)] private static extern void glGetShaderiv(uint shader, uint name, out int value);
        [DllImport(Lib)] private static extern void glGetShaderInfoLog(uint shader, int size, out int length, StringBuilder log);
        [DllImport(Lib)] private static extern uint glCreateProgram();
        [DllImport(Lib)] private static extern void glAttachShader(uint program, uint shader);
        [DllImport(Lib)] private static extern void glLinkProgram(uint program);
        [DllImport(Lib)] private static extern void glGetProgramiv(uint program, uint name, out int value);
        [DllImport(Lib)] private static extern void glGetProgramInfoLog(uint program, int size, out int length, StringBuilder log);
        [DllImport(Lib)] private static extern void glDeleteShader(uint shader);
        [DllImport(Lib)] private static extern void glDeleteProgram(uint program);
        [DllImport(Lib)] private static extern void glGetIntegerv(uint name, out int value);

        private delegate void RenderEvent(int id);
        private static readonly RenderEvent Callback = OnRender;
        private static readonly List<(string name, string vs, string fs)> Pending = new List<(string, string, string)>();
        private static readonly List<string> Results = new List<string>();

        public static void Queue()
        {
            var dir = Path.Combine(Application.persistentDataPath, "k2c-gl");
            try
            {
                Directory.CreateDirectory(dir);
                lock (Pending)
                {
                    foreach (var vert in Directory.GetFiles(dir, "*.vert"))
                    {
                        var frag = Path.ChangeExtension(vert, ".frag");
                        if (File.Exists(frag))
                            Pending.Add((Path.GetFileNameWithoutExtension(vert), File.ReadAllText(vert), File.ReadAllText(frag)));
                    }
                    lock (Results) Results.Add("gles queue " + dir + ": " + Pending.Count + " programs");
                }
            }
            catch (Exception e)
            {
                lock (Results) Results.Add("gles queue " + dir + " failed: " + e.Message);
            }
            GL.IssuePluginEvent(Marshal.GetFunctionPointerForDelegate(Callback), 1);
        }

        public static List<string> Take()
        {
            lock (Results)
            {
                var copy = new List<string>(Results);
                Results.Clear();
                return copy;
            }
        }

        [AOT.MonoPInvokeCallback(typeof(RenderEvent))]
        private static void OnRender(int id)
        {
            var out_ = new List<string>();
            try
            {
                var names = new Dictionary<string, uint>
                {
                    ["MAX_VERTEX_UNIFORM_VECTORS"] = 0x8DFB, ["MAX_FRAGMENT_UNIFORM_VECTORS"] = 0x8DFD,
                    ["MAX_VARYING_VECTORS"] = 0x8DFC, ["MAX_VERTEX_ATTRIBS"] = 0x8869,
                    ["MAX_VERTEX_UNIFORM_COMPONENTS"] = 0x8B4A, ["MAX_TEXTURE_IMAGE_UNITS"] = 0x8872,
                    ["MAX_VERTEX_TEXTURE_IMAGE_UNITS"] = 0x8B4C,
                };
                var limits = new StringBuilder("gles limits");
                foreach (var pair in names)
                {
                    glGetIntegerv(pair.Value, out var v);
                    limits.Append(' ').Append(pair.Key).Append('=').Append(v);
                }
                out_.Add(limits.ToString());
                List<(string name, string vs, string fs)> work;
                lock (Pending)
                {
                    work = new List<(string, string, string)>(Pending);
                    Pending.Clear();
                }
                foreach (var (name, vs, fs) in work)
                {
                    var v = Compile(VertexShader, vs, out var vlog);
                    var f = Compile(FragmentShader, fs, out var flog);
                    var p = glCreateProgram();
                    glAttachShader(p, v);
                    glAttachShader(p, f);
                    glLinkProgram(p);
                    glGetProgramiv(p, LinkStatus, out var linked);
                    glGetProgramiv(p, ActiveUniforms, out var uniforms);
                    var plog = new StringBuilder(4096);
                    glGetProgramInfoLog(p, plog.Capacity, out _, plog);
                    var ptext = plog.ToString().Replace('\n', ' ');
                    out_.Add("gles " + name + ": vertex " + vlog + " | fragment " + flog + " | link=" + linked +
                             " uniforms=" + uniforms + " log=" + (ptext.Length > 400 ? ptext.Substring(0, 400) : ptext));
                    glDeleteProgram(p);
                    glDeleteShader(v);
                    glDeleteShader(f);
                }
            }
            catch (Exception e)
            {
                out_.Add("gles check failed: " + e);
            }
            lock (Results) Results.AddRange(out_);
        }

        private static uint Compile(uint type, string source, out string verdict)
        {
            // the player turns explicit uniform locations off where the context has none (ES 3.0)
            source = source.Replace("#define UNITY_SUPPORTS_UNIFORM_LOCATION 1", "#define UNITY_SUPPORTS_UNIFORM_LOCATION 0");
            var s = glCreateShader(type);
            glShaderSource(s, 1, new[] { source }, new[] { Encoding.UTF8.GetByteCount(source) });
            glCompileShader(s);
            glGetShaderiv(s, CompileStatus, out var ok);
            var log = new StringBuilder(4096);
            glGetShaderInfoLog(s, log.Capacity, out _, log);
            var text = log.ToString().Replace('\n', ' ');
            verdict = "compiled=" + ok + " " + (text.Length > 400 ? text.Substring(0, 400) : text);
            return s;
        }
    }
}
