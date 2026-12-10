// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using System.Collections.Generic;
using System.Text;

namespace K2C.Mod.Automation
{
    /// <summary>
    /// Automation commands contributed by other parts of the mod. The controller consults this
    /// registry for any command it does not know itself. Handlers run on Unity's main thread; they
    /// parse their own parameters from the raw request line and answer through the callback, now
    /// or on a later frame. Registration is allowed at any time (typically from a static
    /// initialiser or the bootstrap); it costs nothing while automation is off.
    /// </summary>
    public static class Extensions
    {
        // A handler gets the raw JSON request line (it contains "id" and "cmd") and a reply
        // callback. reply(fields, null) succeeds, where fields is a JSON object string (or
        // null / "{}") whose members are added to the reply next to "id" and "ok";
        // reply(null, error) fails. Only the first call counts; it may come on a later frame.
        // Returning false declines the command (the client then gets "unknown cmd").
        private static readonly Dictionary<string, Func<string, Action<string, string>, bool>> Handlers =
            new Dictionary<string, Func<string, Action<string, string>, bool>>();
        private static readonly object Gate = new object();

        /// <summary>Registers (or replaces) the handler for <paramref name="cmd"/>.</summary>
        public static void Register(string cmd, Func<string, Action<string, string>, bool> handler)
        {
            if (string.IsNullOrEmpty(cmd) || handler == null) throw new ArgumentException("cmd and handler are required");
            lock (Gate) Handlers[cmd] = handler;
        }

        public static void Unregister(string cmd)
        {
            lock (Gate) Handlers.Remove(cmd);
        }

        /// <summary>Sends an event line <c>{"event":name, ...fields}</c> to every authenticated client. No-op without automation.</summary>
        public static void Emit(string eventName, string fieldsJsonObject)
        {
            var controller = Controller.Current;
            if (controller == null || string.IsNullOrEmpty(eventName)) return;
            controller.BroadcastRaw(Merge("{\"event\":" + Quote(eventName), fieldsJsonObject));
        }

        internal static Func<string, Action<string, string>, bool> Find(string cmd)
        {
            lock (Gate) return Handlers.TryGetValue(cmd, out var handler) ? handler : null;
        }

        /// <summary>Appends the members of a JSON object string to an open JSON object prefix and closes it.</summary>
        internal static string Merge(string openPrefix, string fieldsJsonObject)
        {
            var inner = Inner(fieldsJsonObject);
            return inner.Length == 0 ? openPrefix + "}" : openPrefix + "," + inner + "}";
        }

        private static string Inner(string json)
        {
            if (string.IsNullOrEmpty(json)) return "";
            var text = json.Trim();
            if (text.Length < 2 || text[0] != '{' || text[text.Length - 1] != '}')
                throw new FormatException("extension reply fields must be a JSON object");
            return text.Substring(1, text.Length - 2).Trim();
        }

        internal static string Quote(string value)
        {
            var builder = new StringBuilder(value.Length + 2);
            builder.Append('"');
            foreach (var c in value)
            {
                switch (c)
                {
                    case '"': builder.Append("\\\""); break;
                    case '\\': builder.Append("\\\\"); break;
                    case '\n': builder.Append("\\n"); break;
                    case '\r': builder.Append("\\r"); break;
                    case '\t': builder.Append("\\t"); break;
                    default:
                        if (c < 0x20) builder.Append("\\u").Append(((int)c).ToString("x4"));
                        else builder.Append(c);
                        break;
                }
            }
            builder.Append('"');
            return builder.ToString();
        }
    }
}
