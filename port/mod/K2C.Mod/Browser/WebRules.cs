// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using System.Globalization;
using System.Text;

namespace K2C.Mod.Browser
{
    /// <summary>
    /// The rules of the browser port that need no engine: the touch decision, the screen density
    /// the game is told, the page command language and the page messages. Free of Unity types
    /// (unit tested in tests/unit/web).
    /// </summary>
    public static class WebRules
    {
        /// <summary>
        /// Whether a browser gets the phone look and the touch controls. <paramref name="setting"/>
        /// is K2C_TOUCH from the page config: "0" off, "1" on, anything else (or none) decides from
        /// the device: a touch screen (Unity's Input.touchSupported, or navigator.maxTouchPoints
        /// above 0) whose primary pointer is coarse (a finger), or that the browser reports as a
        /// mobile device. A laptop with a touch screen and a mouse or touchpad has a fine primary
        /// pointer and keeps the desktop look.
        /// </summary>
        public static bool DecideTouch(string setting, bool touchSupported, int maxTouchPoints, bool coarsePointer, bool mobileDevice)
        {
            var value = setting?.Trim();
            if (value == "0") return false;
            if (value == "1") return true;
            var touchScreen = touchSupported || maxTouchPoints > 0;
            return touchScreen && (coarsePointer || mobileDevice);
        }

        /// <summary>
        /// Dots per inch of the canvas's drawing buffer, which is what the game's pixel sizes are in:
        /// a CSS pixel is about 1/160 inch on a phone and 1/96 inch on a desktop screen, and
        /// <paramref name="bufferPerCssPixel"/> drawing-buffer pixels cover one CSS pixel (the page
        /// chooses it: devicePixelRatio, possibly capped). Not a measurement; good to about 20%.
        /// </summary>
        public static float CanvasDpi(double bufferPerCssPixel, bool phone)
        {
            if (double.IsNaN(bufferPerCssPixel) || bufferPerCssPixel <= 0.05 || bufferPerCssPixel > 16) bufferPerCssPixel = 1;
            return (float)((phone ? 160.0 : 96.0) * bufferPerCssPixel);
        }

        // ---- page commands --------------------------------------------------------------------------

        public enum Command
        {
            Unknown,
            Save,
            FreezeSaves,
            State,
            Pause,
        }

        /// <summary>
        /// One command posted by the page (Module.k2cPost(text)): its first word, case-insensitive;
        /// the rest of the line is ignored. Empty or unknown text is <see cref="Command.Unknown"/>.
        /// </summary>
        public static Command Parse(string text, out string word)
        {
            word = "";
            if (text == null) return Command.Unknown;
            var trimmed = text.Trim();
            if (trimmed.Length > 256) trimmed = trimmed.Substring(0, 256);
            var end = 0;
            while (end < trimmed.Length && !char.IsWhiteSpace(trimmed[end])) end++;
            word = trimmed.Substring(0, end);
            switch (word.ToLowerInvariant())
            {
                case "save": return Command.Save;
                case "freeze-saves": return Command.FreezeSaves;
                case "state": return Command.State;
                case "pause": return Command.Pause;
                default: return Command.Unknown;
            }
        }

        /// <summary>
        /// The <c>paused</c> message's JSON: <c>result</c> ("menu": the pause menu was asked for;
        /// "already": the game is not being played just now (its pause menu or another menu is
        /// open, a cut scene); "no": no game, or a game with another player online, which goes on),
        /// <c>reason</c>.
        /// </summary>
        public static string PausedJson(string result, string reason) =>
            new Json().Add("result", result ?? "").Add("reason", reason ?? "").ToString();

        /// <summary>A page message: the kind, a space and a JSON object (or the kind alone).</summary>
        public static string Message(string kind, string json) => json == null ? kind : kind + " " + json;

        /// <summary>
        /// The <c>state</c> message's JSON: <c>where</c> ("menu" or "game"), <c>day</c> (-1 outside
        /// a campaign), <c>save_exists</c>, <c>data_path</c> (Application.persistentDataPath, the
        /// folder whose Release/ holds the saves), <c>saves_frozen</c>, <c>touch</c>.
        /// </summary>
        public static string StateJson(bool inGame, int day, bool saveExists, string dataPath, bool frozen, bool touch)
        {
            return new Json().Add("where", inGame ? "game" : "menu").Add("day", day).Add("save_exists", saveExists)
                .Add("data_path", dataPath ?? "").Add("saves_frozen", frozen).Add("touch", touch).ToString();
        }

        /// <summary>
        /// The <c>saved</c> message's JSON: <c>result</c> (written, unchanged, skipped, failed or
        /// frozen), <c>reason</c>, <c>synced</c> (the IndexedDB copy is written), <c>sync_error</c>.
        /// </summary>
        public static string SavedJson(string result, string reason, bool synced, string syncError)
        {
            return new Json().Add("result", result ?? "").Add("reason", reason ?? "").Add("synced", synced)
                .Add("sync_error", syncError ?? "").ToString();
        }

        /// <summary>A tiny writer for flat JSON objects.</summary>
        public sealed class Json
        {
            private readonly StringBuilder _text = new StringBuilder("{");

            public Json Add(string name, string value)
            {
                Name(name);
                Quote(_text, value);
                return this;
            }

            public Json Add(string name, bool value)
            {
                Name(name);
                _text.Append(value ? "true" : "false");
                return this;
            }

            public Json Add(string name, long value)
            {
                Name(name);
                _text.Append(value.ToString(CultureInfo.InvariantCulture));
                return this;
            }

            public Json Add(string name, double value)
            {
                Name(name);
                _text.Append(double.IsNaN(value) || double.IsInfinity(value) ? "null" : value.ToString("0.###", CultureInfo.InvariantCulture));
                return this;
            }

            private void Name(string name)
            {
                if (_text.Length > 1) _text.Append(',');
                Quote(_text, name);
                _text.Append(':');
            }

            public override string ToString() => _text.ToString() + "}";
        }

        public static void Quote(StringBuilder text, string value)
        {
            text.Append('"');
            foreach (var c in value ?? "")
            {
                switch (c)
                {
                    case '"': text.Append("\\\""); break;
                    case '\\': text.Append("\\\\"); break;
                    case '\n': text.Append("\\n"); break;
                    case '\r': text.Append("\\r"); break;
                    case '\t': text.Append("\\t"); break;
                    default:
                        if (c < 0x20) text.Append("\\u").Append(((int)c).ToString("x4", CultureInfo.InvariantCulture));
                        else text.Append(c);
                        break;
                }
            }
            text.Append('"');
        }
    }
}
