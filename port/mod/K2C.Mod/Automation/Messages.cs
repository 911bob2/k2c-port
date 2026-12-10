// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

// Wire messages of automation protocol v1 (docs/port/automation.md). They are plain [Serializable]
// classes read and written with UnityEngine.JsonUtility: the engine's native serializer, which
// needs no runtime reflection emit and works the same under Mono and IL2CPP. Field names are the
// JSON keys, hence the snake_case.
#pragma warning disable IDE1006

using System;

namespace K2C.Mod.Automation
{
    /// <summary>Any client line. Unused keys keep their defaults.</summary>
    [Serializable]
    public sealed class Request
    {
        public int id;
        public string cmd;
        public string token;
        public float value = float.NaN;
        public float hours = float.NaN;
        public int biome = -1;
        public bool tutorial;
        // multiplayer (NetCommands)
        public string relay;
        public string code;
        public float interval = float.NaN;
        public float wait = float.NaN;
        public string what;
    }

    [Serializable]
    public sealed class HostReply : Reply
    {
        public string code;
        public string display_code;
        public string relay;
        public string net;
        public string state;
    }

    [Serializable]
    public sealed class JoinReply : Reply
    {
        public string code;
        public string relay;
        public string net;
        public string state;
        public string remote_name;
        public string program_state;
        public string game_state;
        public string role;
    }

    [Serializable]
    public sealed class LeaveReply : Reply
    {
        public string state;
        public string last_error;
    }

    /// <summary>The body of the <c>net_state</c> reply.</summary>
    [Serializable]
    public sealed class NetStateReply : Reply
    {
        public string role;
        public string state;
        public string code;
        public string last_error;
        public string relay;
        public string net;
        public int peers;
        public string remote_name;
        public bool online;
        public bool is_host;
        public bool is_client;
        public bool caught_up;
        public double relay_rtt_ms;
        public long bytes_sent;
        public long bytes_received;
        public long frames_sent;
        public long frames_received;
        public long messages_sent;
        public long messages_received;
        public long messages_dropped;
        public long packets_sent;
        public long packets_received;
        public float heartbeat_age;
        public float heartbeat_rtt_ms;
        public bool allows_android;
        public bool allows_web;
        /// <summary>The port's platforms the host's patched check accepts, comma-separated.</summary>
        public string allowed_platforms;
        public bool hash_streaming;
        public float hash_interval;
        // Watching (docs/port/multiplayer.md, "Watching"): the host's watcher, if any ...
        public int watchers;
        public string watcher_phase;
        public string watcher_name;
        public long watcher_bytes_sent;
        public long watcher_messages_copied;
        public long watcher_max_queue;
        public long watcher_upstream_dropped;
        // ... a watcher's own side ...
        public long messages_withheld;
        public long despawns_left_to_stream;
        public bool watch_offer;
        // ... and the monarchs as this game sees them.
        public float p1_x;
        public float p2_x;
        public bool p2_active;
        public bool p2_local_authority;
        public bool p2_sends_sync;
        public string camera_target;
        public string input_target;
    }

    [Serializable]
    public sealed class HashReply : Reply
    {
        public string role;
        public string hash;
        public int day;
        public bool night;
        public float clock;
        public string[] components;
        public string[] diagnostics;
    }

    [Serializable]
    public sealed class HashStreamReply : Reply
    {
        public float interval;
    }

    [Serializable]
    public sealed class PerturbReply : Reply
    {
        public string detail;
    }

    /// <summary>A state-hash sample; host and client samples with the same seq belong together.</summary>
    [Serializable]
    public sealed class HashEvent
    {
        public string @event = "hash";
        public string role;
        public long seq;
        public int day;
        public bool night;
        public float host_time;
        public string hash;
        public string[] components;
        public string[] diagnostics;
        public int frame;
        public float realtime;
    }

    [Serializable]
    public sealed class NetSessionEvent
    {
        public string @event = "net_session";
        public string previous;
        public string state;
        public string role;
        public string code;
        public string error;
        public int frame;
    }

    [Serializable]
    public sealed class NetPeerEvent
    {
        public string @event = "net_peer";
        public int peer;
        public bool joined;
        public string name;
        public int frame;
    }

    [Serializable]
    public class Reply
    {
        public int id;
        public bool ok = true;
    }

    [Serializable]
    public sealed class ErrorReply
    {
        public int id;
        public bool ok;
        public string error;
    }

    [Serializable]
    public sealed class PingReply : Reply
    {
        public int protocol;
        public int frame;
    }

    /// <summary>Snapshot of the game, the body of the <c>state</c> reply.</summary>
    [Serializable]
    public sealed class StateReply : Reply
    {
        public string program_state;
        public string game_state;
        public bool game_running;
        public int day = -1;
        public bool night;
        public float clock = -1f;
        public int land = -1;
        public int biome = -1;
        public int coins = -1;
        public float time_scale;
        public int frame;
        public float realtime;
        public string platform;
        public string game_version;
        public string unity_version;
        public string mod_version;
        public string data_dir;
        public int errors_logged;
        public int exceptions_logged;
    }

    [Serializable]
    public sealed class TimeScaleReply : Reply
    {
        public float time_scale;
    }

    [Serializable]
    public sealed class SkipTimeReply : Reply
    {
        public float hours;
        public int day;
        public bool night;
        public float clock;
    }

    [Serializable]
    public sealed class SaveReply : Reply
    {
        public string path;
        public bool written;
        public long size;
    }

    [Serializable]
    public sealed class NewGameReply : Reply
    {
        public int biome;
        public int day;
        public string program_state;
        public string game_state;
    }

    [Serializable]
    public sealed class BootEvent
    {
        public string @event = "boot";
        public int protocol;
        public string mod_version;
        public string game_version;
        public string unity_version;
        public string platform;
        public string data_dir;
        public string access;
        public int frame;
    }

    [Serializable]
    public sealed class StateEvent
    {
        public string @event = "state";
        public string program_state;
        public string game_state;
        public int frame;
    }

    [Serializable]
    public sealed class DayEvent
    {
        public string @event = "day";
        public int day;
        public int frame;
    }

    [Serializable]
    public sealed class LogErrorEvent
    {
        public string @event = "log_error";
        public string type;
        public string message;
        public string stack;
        public int frame;
    }
}
