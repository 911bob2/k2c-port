// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using System.Text;
using UnityEngine;
using AutomationExtensions = K2C.Mod.Automation.Extensions;

namespace K2C.Mod.Net
{
    /// <summary>
    /// Test aid (docs/port/automation.md, net_path): reads the session's links and direct paths, and
    /// closes, swallows, restores or retries a direct path. Registered only with automation on:
    /// a player has no way to reach it.
    /// </summary>
    internal static class NetPathCommands
    {
#pragma warning disable 0649 // filled by JsonUtility
        [Serializable]
        private sealed class Request
        {
            public string what = "status";
            public int peer = -1;
            public string dir = "";
            public long value;
        }
#pragma warning restore 0649

        private static bool _installed;

        internal static void Install()
        {
            if (_installed) return;
            _installed = true;
            AutomationExtensions.Register("net_path", Handle);
        }

        private static bool Handle(string line, Action<string, string> reply)
        {
            Request request;
            try
            {
                request = JsonUtility.FromJson<Request>(line) ?? new Request();
            }
            catch (Exception error)
            {
                reply(null, "bad request: " + error.Message);
                return true;
            }
            var links = Session.Links;
            var what = string.IsNullOrEmpty(request.what) ? "status" : request.what;
            if (what == "status")
            {
                var json = new StringBuilder(4096);
                json.Append("{\"active\":").Append(links != null ? "true" : "false");
                json.Append(",\"setting\":").Append(DirectSetting.Enabled ? "true" : "false");
                if (links != null)
                {
                    json.Append(",\"shows_direct\":").Append(Session.ShowsDirect ? "true" : "false");
                    json.Append(",\"links\":").Append(links.Describe());
                }
                json.Append('}');
                reply(json.ToString(), null);
                return true;
            }
            if (links == null)
            {
                reply(null, "no session");
                return true;
            }
            var done = links.Control(request.peer, what, request.dir, request.value, out var failure);
            if (done == null) reply(null, failure);
            else
            {
                var json = new StringBuilder("{");
                Direct.Json.Field(json, "done", done, first: true);
                reply(json.Append('}').ToString(), null);
            }
            return true;
        }
    }
}
