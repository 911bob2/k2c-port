// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using K2C.Mod.Net;
using UnityEngine;
using AutomationExtensions = K2C.Mod.Automation.Extensions;
using Debug = UnityEngine.Debug;

namespace K2C.Mod.Rtc
{
    /// <summary>
    /// Test aid for the direct path's native library (experiment E3 of
    /// docs/research/direct-path.md): one WebRTC data channel driven through the automation channel,
    /// so a test on the PC can prove that the library loads and works inside the game's own
    /// process. Registered only when the automation channel is on (Bootstrap), so a player's build
    /// never reaches it; the library itself is loaded only by the first <c>rtc_open</c>.
    /// Nothing here touches the game's networking (Session, RelayConnection, the network panel).
    /// <list type="bullet">
    /// <item><c>rtc_open {role, sdp, bind, stun, port_min, port_max, wait}</c>: role "answer" takes
    /// the offer in <c>sdp</c> and replies with the complete answer; role "offer" replies with an
    /// offer (complete it with <c>rtc_answer</c>). Replaces a connection made earlier.</item>
    /// <item><c>rtc_answer {sdp}</c>: the peer's answer to our offer.</item>
    /// <item><c>rtc_echo {value}</c>: 1 (default) sends every message back as it arrives, 0 stops.</item>
    /// <item><c>rtc_status</c>: the library's ABI version (proof that DllImport resolved), the
    /// channel's state, bytes and messages each way, events, errors, the selected pair, and the
    /// process's threads, memory and CPU time (what the library costs).</item>
    /// <item><c>rtc_close</c>: close the channel and destroy the connection; replies with the final status.</item>
    /// </list>
    /// The connection is polled once per frame on the main thread (RtcNative is not thread-safe per
    /// connection); messages are echoed from the same frame they are taken in.
    /// </summary>
    public static class RtcCommands
    {
#pragma warning disable 0649 // filled by JsonUtility
        [Serializable]
        private sealed class Request
        {
            public int id;
            public string role;
            public string sdp;
            public string bind;
            public string stun;
            public int port_min;
            public int port_max;
            public float value = float.NaN;
            public float wait = float.NaN;
        }
#pragma warning restore 0649

        [Serializable]
        private sealed class Status
        {
            public bool loaded;
            public string load_error = "";
            public int abi = -1;
            public int handle;
            public string role = "";
            public bool description;
            public bool open;
            public bool closed;
            public int closed_code = -1;
            public int state = -1;
            public string states = "";
            public bool echo;
            public long bytes_in;
            public long bytes_out;
            public int messages_in;
            public int messages_out;
            public int echo_backlog;
            public int events;
            public int low_events;
            public int buffered = -1;
            public string[] errors = new string[0];
            public string selected_pair = "";
            public float create_ms = -1f;
            public float open_ms = -1f;
            public int threads_before = -1;
            public int threads = -1;
            public string new_threads = "";
            public long rss_kb = -1;
            public long cpu_ms = -1;
            public int frame;
            public string platform = "";
            public string sdp = "";
        }

        private static bool _installed;
        private static RtcProbe _probe;
        private static RtcConnection _connection;
        private static readonly Status Current = new Status();
        private static readonly List<string> Errors = new List<string>();
        private static readonly Queue<byte[]> Backlog = new Queue<byte[]>();
        private static string _description;
        private static Action<string, string> _pendingReply;
        private static float _pendingUntil;
        private static float _remoteAt = -1f;
        private static int _threadsBefore = -1;

        /// <summary>Registers the commands. Called by the bootstrap only when automation is on.</summary>
        public static void Install()
        {
            if (_installed) return;
            _installed = true;
            AutomationExtensions.Register("rtc_open", Open);
            AutomationExtensions.Register("rtc_answer", Answer);
            AutomationExtensions.Register("rtc_echo", (line, reply) =>
            {
                var request = Read(line, reply);
                if (request == null) return true;
                Current.echo = float.IsNaN(request.value) || request.value != 0f;
                reply(Fields(false), null);
                return true;
            });
            AutomationExtensions.Register("rtc_status", (line, reply) =>
            {
                reply(Fields(true), null);
                return true;
            });
            AutomationExtensions.Register("rtc_close", (line, reply) =>
            {
                Destroy(true);
                reply(Fields(false), null);
                return true;
            });
        }

        private static Request Read(string line, Action<string, string> reply)
        {
            try
            {
                return JsonUtility.FromJson<Request>(line) ?? new Request();
            }
            catch (Exception error)
            {
                reply(null, "bad request: " + error.Message);
                return null;
            }
        }

        // -- rtc_open / rtc_answer ------------------------------------------------------------

        private static bool Open(string line, Action<string, string> reply)
        {
            var request = Read(line, reply);
            if (request == null) return true;
            var answerer = request.role == "answer";
            if (!answerer && request.role != "offer")
            {
                reply(null, "role must be \"offer\" or \"answer\"");
                return true;
            }
            if (answerer && string.IsNullOrEmpty(request.sdp))
            {
                reply(null, "role \"answer\" needs the offer in sdp");
                return true;
            }
            Destroy(false);
            Errors.Clear();
            Backlog.Clear();
            var echo = Current.echo;
            CopyInto(new Status(), Current);
            Current.echo = echo;
            Current.role = request.role;
            // Before the first connection only: libdatachannel's threads stay for the process's life.
            if (_namesBefore == null)
            {
                _threadsBefore = ThreadCount();
                _namesBefore = ThreadNames();
            }
            Current.threads_before = _threadsBefore;

            // The first call into the library: a missing library or symbol shows here, by name.
            int abi;
            try
            {
                abi = RtcNative.Version();
            }
            catch (Exception error)
            {
                Current.load_error = error.GetType().Name + ": " + error.Message;
                Trace.Log("rtc: the native library did not load: " + Current.load_error);
                reply(null, "library not loaded: " + Current.load_error);
                return true;
            }
            Current.loaded = true;
            Current.abi = abi;
            if (abi != RtcNative.AbiVersion)
            {
                reply(null, $"library ABI {abi}, the mod expects {RtcNative.AbiVersion}");
                return true;
            }

            var clock = Stopwatch.StartNew();
            _connection = RtcConnection.Create(request.stun, request.bind, request.port_min, request.port_max, out var failure);
            Current.create_ms = (float)clock.Elapsed.TotalMilliseconds;
            if (_connection == null)
            {
                reply(null, "create failed: " + RtcNative.ErrorName(failure));
                return true;
            }
            Current.handle = _connection.Handle;
            var result = answerer ? _connection.SetRemote(request.sdp, true) : _connection.Offer();
            if (result != RtcNative.Ok)
            {
                reply(null, (answerer ? "set remote offer: " : "offer: ") + RtcNative.ErrorName(result));
                Destroy(false);
                return true;
            }
            if (answerer) _remoteAt = Time.realtimeSinceStartup;
            Trace.Log($"rtc: library ABI {abi} loaded, connection {Current.handle} ({request.role}) created in {Current.create_ms:0} ms");
            EnsureProbe();
            // The reply waits for the complete local description (no trickle).
            _pendingReply = reply;
            _pendingUntil = Time.realtimeSinceStartup + (float.IsNaN(request.wait) ? 20f : Mathf.Clamp(request.wait, 1f, 120f));
            return true;
        }

        private static bool Answer(string line, Action<string, string> reply)
        {
            var request = Read(line, reply);
            if (request == null) return true;
            if (_connection == null || Current.role != "offer")
            {
                reply(null, "no offer of ours is waiting for an answer");
                return true;
            }
            var result = _connection.SetRemote(request.sdp, false);
            if (result != RtcNative.Ok)
            {
                reply(null, "set remote answer: " + RtcNative.ErrorName(result));
                return true;
            }
            _remoteAt = Time.realtimeSinceStartup;
            reply(Fields(false), null);
            return true;
        }

        // -- per frame --------------------------------------------------------------------------

        private static void EnsureProbe()
        {
            if (_probe != null) return;
            var holder = new GameObject("K2C.Rtc") { hideFlags = HideFlags.HideInHierarchy };
            UnityEngine.Object.DontDestroyOnLoad(holder);
            _probe = holder.AddComponent<RtcProbe>();
        }

        internal static void Shutdown() => Destroy(false);

        internal static void Tick()
        {
            Current.frame = Time.frameCount;
            if (_connection == null) return;
            try
            {
                // Messages that found the send buffer full go first, in order.
                while (Backlog.Count > 0)
                {
                    var data = Backlog.Peek();
                    if (!SendEcho(data, data.Length, false)) break;
                    Backlog.Dequeue();
                }
                // While messages wait, nothing more is taken: the shim's queue holds them (bounded).
                for (var taken = 0; Backlog.Count == 0 && taken < 4096 && _connection != null && _connection.Poll(out var e); taken++)
                    Handle(e);
            }
            catch (Exception error)
            {
                Note("tick: " + error.GetType().Name + ": " + error.Message);
                Debug.LogException(error);
            }
            if (_pendingReply != null)
            {
                if (_description != null)
                {
                    var reply = _pendingReply;
                    _pendingReply = null;
                    reply(Fields(false, _description), null);
                }
                else if (Time.realtimeSinceStartup > _pendingUntil || Current.closed)
                {
                    var reply = _pendingReply;
                    _pendingReply = null;
                    reply(null, Current.closed ? "closed before the description was ready" : "no local description in time");
                }
            }
        }

        private static void Handle(RtcEvent e)
        {
            Current.events++;
            switch (e.Kind)
            {
                case RtcNative.EvDescription:
                    _description = _connection.Text(e);
                    Current.description = true;
                    break;
                case RtcNative.EvOpen:
                    Current.open = true;
                    if (_remoteAt >= 0f) Current.open_ms = (Time.realtimeSinceStartup - _remoteAt) * 1000f;
                    Trace.Log($"rtc: channel open {Current.open_ms:0} ms after the remote description; pair {Pair()}");
                    break;
                case RtcNative.EvMessage:
                    Current.messages_in++;
                    Current.bytes_in += e.Size;
                    if (Current.echo && e.Code == 0) SendEcho(_connection.Data, e.Size, true);
                    break;
                case RtcNative.EvClosed:
                    Current.closed = true;
                    Current.open = false;
                    Current.closed_code = e.Code;
                    Trace.Log($"rtc: closed (reason {e.Code})");
                    break;
                case RtcNative.EvError:
                    Note($"error {e.Code}: {_connection.Text(e)}");
                    break;
                case RtcNative.EvBufferedLow:
                    Current.low_events++;
                    break;
                case RtcNative.EvState:
                    Current.state = e.Code;
                    Current.states = Current.states.Length == 0 ? e.Code.ToString() : Current.states + "," + e.Code;
                    break;
            }
        }

        /// <summary>Echo one message; when the send buffer is full it waits in the backlog (copied if needed).</summary>
        private static bool SendEcho(byte[] data, int size, bool copyIfFull)
        {
            var result = _connection.Send(data, size);
            if (result == RtcNative.Ok)
            {
                Current.messages_out++;
                Current.bytes_out += size;
                return true;
            }
            if (result == RtcNative.EFull)
            {
                if (copyIfFull)
                {
                    var copy = new byte[size];
                    Array.Copy(data, copy, size);
                    Backlog.Enqueue(copy);
                }
                return false;
            }
            Note("echo send: " + RtcNative.ErrorName(result));
            return copyIfFull; // dropped (closed): nothing to keep
        }

        private static void Note(string text)
        {
            if (Errors.Count < 16) Errors.Add(text);
        }

        private static string Pair() => _connection?.SelectedPair()?.Replace('\n', '|') ?? "";

        private static void Destroy(bool close)
        {
            if (_connection != null)
            {
                if (close)
                {
                    _connection.Close();
                    // The shim queues EV_CLOSED (reason local) at once: take it, and what came before it.
                    for (var taken = 0; taken < 8192 && _connection != null && _connection.Poll(out var e); taken++)
                        Handle(e);
                }
                _connection.Dispose();
                _connection = null;
                Trace.Log("rtc: connection destroyed");
            }
            _description = null;
            _remoteAt = -1f;
            Backlog.Clear();
            if (_pendingReply != null)
            {
                var reply = _pendingReply;
                _pendingReply = null;
                reply(null, "connection replaced or closed");
            }
        }

        // -- status --------------------------------------------------------------------------------

        private static string Fields(bool full, string sdp = null)
        {
            Current.errors = Errors.ToArray();
            Current.echo_backlog = Backlog.Count;
            Current.platform = Application.platform.ToString();
            Current.sdp = sdp ?? "";
            if (_connection != null)
            {
                Current.buffered = _connection.Buffered();
                Current.selected_pair = Pair();
            }
            if (full)
            {
                Current.threads = ThreadCount();
                Current.new_threads = NewThreads();
                Current.rss_kb = ResidentKb();
                Current.cpu_ms = CpuMs();
            }
            return JsonUtility.ToJson(Current);
        }

        private static void CopyInto(Status from, Status to) => JsonUtility.FromJsonOverwrite(JsonUtility.ToJson(from), to);

        // What the process has, for the library's cost: Linux (Android) from /proc, elsewhere from
        // System.Diagnostics (the Mono rig). -1 when not available.
        private static bool Linux => Directory.Exists("/proc/self/task");

        /// <summary>Thread names (Linux only) with counts, e.g. {"UnityMain":1, ...}; empty elsewhere.</summary>
        private static Dictionary<string, int> ThreadNames()
        {
            var names = new Dictionary<string, int>();
            try
            {
                if (!Linux) return names;
                foreach (var task in Directory.GetDirectories("/proc/self/task"))
                {
                    string name;
                    try
                    {
                        name = File.ReadAllText(Path.Combine(task, "comm")).Trim();
                    }
                    catch (Exception)
                    {
                        continue; // the thread ended meanwhile
                    }
                    names[name] = names.TryGetValue(name, out var count) ? count + 1 : 1;
                }
            }
            catch (Exception)
            {
                // not available
            }
            return names;
        }

        /// <summary>"name xN" for every thread name that has more threads now than before the library came.</summary>
        private static string NewThreads()
        {
            if (_namesBefore == null) return "";
            var parts = new List<string>();
            foreach (var entry in ThreadNames())
            {
                _namesBefore.TryGetValue(entry.Key, out var before);
                if (entry.Value > before) parts.Add(entry.Key + " x" + (entry.Value - before));
            }
            parts.Sort(StringComparer.Ordinal);
            return string.Join(", ", parts.ToArray());
        }

        private static Dictionary<string, int> _namesBefore;

        private static int ThreadCount()
        {
            try
            {
                if (Linux) return Directory.GetDirectories("/proc/self/task").Length;
                var count = Process.GetCurrentProcess().Threads.Count;
                return count > 0 ? count : -1; // Unity's Mono player reports 0: not known
            }
            catch (Exception)
            {
                return -1;
            }
        }

        private static long ResidentKb()
        {
            try
            {
                if (Linux)
                {
                    foreach (var line in File.ReadAllLines("/proc/self/status"))
                        if (line.StartsWith("VmRSS:"))
                            return long.Parse(line.Substring(6).Trim().Split(' ')[0]);
                    return -1;
                }
                var bytes = Process.GetCurrentProcess().WorkingSet64;
                return bytes > 0 ? bytes / 1024 : -1; // Unity's Mono player reports 0: not known
            }
            catch (Exception)
            {
                return -1;
            }
        }

        private static long CpuMs()
        {
            try
            {
                if (Linux)
                {
                    // Fields 14 and 15 (utime, stime) in clock ticks, after the ")" that ends the name.
                    var text = File.ReadAllText("/proc/self/stat");
                    var fields = text.Substring(text.LastIndexOf(')') + 2).Split(' ');
                    return (long.Parse(fields[11]) + long.Parse(fields[12])) * 10; // USER_HZ is 100 on Android
                }
                return (long)Process.GetCurrentProcess().TotalProcessorTime.TotalMilliseconds;
            }
            catch (Exception)
            {
                return -1;
            }
        }
    }

    /// <summary>Polls the test connection of <see cref="RtcCommands"/> once per frame.</summary>
    internal sealed class RtcProbe : MonoBehaviour
    {
        private void Update() => RtcCommands.Tick();

        private void OnApplicationQuit() => RtcCommands.Shutdown();
    }
}
