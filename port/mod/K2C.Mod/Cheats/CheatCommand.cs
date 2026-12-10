// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

// The cheat console's command language (docs/port/debug-console.md). Pure C#: no Unity or game types, so it
// compiles into the stand-alone tests under tests/unit/net.
//
// The set of commands is closed: a line is one of the commands below or it is refused. The commands
// cover resources, invulnerability and time; progression and content-selection commands are outside
// the console's scope (docs/port/debug-console.md).

using System;
using System.Collections.Generic;
using System.Globalization;
using System.Text;

namespace K2C.Mod.Cheats
{
    public enum CheatKind
    {
        Help,
        Coins,
        Gems,
        Invulnerable,
        InfiniteMoney,
        SkipToDawn,
        SkipToDusk,
    }

    /// <summary>One parsed console line.</summary>
    public struct CheatCommand
    {
        public CheatKind Kind;
        /// <summary>Coins and gems: how many to add (1 to <see cref="MaxAmount"/>).</summary>
        public int Amount;
        /// <summary>Invulnerable and infinite money: switch on (true) or off.</summary>
        public bool On;

        /// <summary>The most coins or gems one command adds (the purse's own capacity limits it further).</summary>
        public const int MaxAmount = 999;
        /// <summary>A longer line is refused unread (also the most a peer may send, in UTF-8 bytes).</summary>
        public const int MaxLineLength = 200;

        /// <summary>True for a command that changes the game (everything but help); the first one marks the campaign.</summary>
        public bool IsCheat => Kind != CheatKind.Help;

        /// <summary>The command written the way <see cref="Parse"/> reads it back (for logs and the wire).</summary>
        public override string ToString()
        {
            switch (Kind)
            {
                case CheatKind.Coins: return "coins " + Amount.ToString(CultureInfo.InvariantCulture);
                case CheatKind.Gems: return "gems " + Amount.ToString(CultureInfo.InvariantCulture);
                case CheatKind.Invulnerable: return "invulnerable " + (On ? "on" : "off");
                case CheatKind.InfiniteMoney: return "infinite_money " + (On ? "on" : "off");
                case CheatKind.SkipToDawn: return "skip dawn";
                case CheatKind.SkipToDusk: return "skip dusk";
                default: return "help";
            }
        }

        public const string HelpText =
            "Debug console commands:\n" +
            "help: this list\n" +
            "coins N: add N coins to your purse (1 to 999)\n" +
            "gems N: add N gems to your purse\n" +
            "invulnerable on/off: the monarchs take no damage\n" +
            "infinite_money on/off: paying does not empty the purse\n" +
            "skip dawn/dusk: run the clock to the next dawn or dusk\n" +
            "The first command that changes the game marks the campaign as cheated, for good.";

        private static readonly Dictionary<string, CheatKind> Verbs = new Dictionary<string, CheatKind>(StringComparer.Ordinal)
        {
            { "help", CheatKind.Help }, { "?", CheatKind.Help },
            { "coins", CheatKind.Coins }, { "coin", CheatKind.Coins },
            { "gems", CheatKind.Gems }, { "gem", CheatKind.Gems },
            { "invulnerable", CheatKind.Invulnerable }, { "god", CheatKind.Invulnerable },
            { "infinite_money", CheatKind.InfiniteMoney }, { "infinitemoney", CheatKind.InfiniteMoney },
            { "money", CheatKind.InfiniteMoney },
            { "skip", CheatKind.SkipToDawn },
        };

        /// <summary>
        /// Reads one console line. False with <paramref name="error"/> (a sentence for the player)
        /// when it is not a command. Case, surrounding blanks and a leading '/' do not matter;
        /// "give coins 10" reads like "coins 10".
        /// </summary>
        public static bool Parse(string line, out CheatCommand command, out string error)
        {
            command = default;
            error = null;
            if (line == null) line = "";
            if (line.Length > MaxLineLength)
            {
                error = "That line is too long.";
                return false;
            }
            var words = Split(line);
            if (words.Count > 0 && words[0].StartsWith("/", StringComparison.Ordinal))
            {
                words[0] = words[0].Substring(1);
                if (words[0].Length == 0) words.RemoveAt(0);
            }
            if (words.Count == 0)
            {
                error = "Type a command, or help.";
                return false;
            }
            if (words[0] == "give" && words.Count > 1) words.RemoveAt(0);
            if (!Verbs.TryGetValue(words[0], out var kind))
            {
                error = "Unknown command: " + Shorten(words[0]) + ". Type help for the list.";
                return false;
            }
            command.Kind = kind;
            var arguments = words.Count - 1;
            switch (kind)
            {
                case CheatKind.Help:
                    if (arguments == 0) return true;
                    break;
                case CheatKind.Coins:
                case CheatKind.Gems:
                {
                    if (arguments != 1) break;
                    if (!int.TryParse(words[1], NumberStyles.None, CultureInfo.InvariantCulture, out var amount) ||
                        amount < 1 || amount > MaxAmount)
                    {
                        error = "The amount must be a whole number from 1 to " + MaxAmount + ".";
                        return false;
                    }
                    command.Amount = amount;
                    return true;
                }
                case CheatKind.Invulnerable:
                case CheatKind.InfiniteMoney:
                {
                    if (arguments != 1) break;
                    if (!ReadSwitch(words[1], out var on))
                    {
                        // "money 500" is someone after coins, not a switch with a typo.
                        error = int.TryParse(words[1], NumberStyles.Integer, CultureInfo.InvariantCulture, out _)
                            ? Usage(kind) + " switches it on or off; to add coins, type coins " + Shorten(words[1]) + "."
                            : "Usage: " + Usage(kind) + ".";
                        return false;
                    }
                    command.On = on;
                    return true;
                }
                case CheatKind.SkipToDawn:
                    if (arguments != 1) break;
                    if (words[1] == "dawn" || words[1] == "day" || words[1] == "morning")
                    {
                        command.Kind = CheatKind.SkipToDawn;
                        return true;
                    }
                    if (words[1] == "dusk" || words[1] == "night" || words[1] == "evening")
                    {
                        command.Kind = CheatKind.SkipToDusk;
                        return true;
                    }
                    error = "Skip to dawn or to dusk: skip dawn, skip dusk.";
                    return false;
            }
            error = "Usage: " + Usage(kind) + ".";
            return false;
        }

        private static string Usage(CheatKind kind)
        {
            switch (kind)
            {
                case CheatKind.Coins: return "coins N";
                case CheatKind.Gems: return "gems N";
                case CheatKind.Invulnerable: return "invulnerable on/off";
                case CheatKind.InfiniteMoney: return "infinite_money on/off";
                case CheatKind.SkipToDawn:
                case CheatKind.SkipToDusk: return "skip dawn/dusk";
                default: return "help";
            }
        }

        private static bool ReadSwitch(string word, out bool on)
        {
            switch (word)
            {
                case "on": case "1": case "true": case "yes":
                    on = true;
                    return true;
                case "off": case "0": case "false": case "no":
                    on = false;
                    return true;
                default:
                    on = false;
                    return false;
            }
        }

        private static List<string> Split(string line)
        {
            var words = new List<string>();
            var builder = new StringBuilder();
            foreach (var c in line)
            {
                if (char.IsWhiteSpace(c) || char.IsControl(c))
                {
                    if (builder.Length > 0) words.Add(builder.ToString());
                    builder.Clear();
                }
                else
                {
                    builder.Append(char.ToLowerInvariant(c));
                }
            }
            if (builder.Length > 0) words.Add(builder.ToString());
            return words;
        }

        // An unknown word as it may be echoed into the console (no markup, not too long).
        private static string Shorten(string word)
        {
            var builder = new StringBuilder();
            foreach (var c in word)
            {
                if (c == '<' || c == '>' || c == '"' || char.GetUnicodeCategory(c) == UnicodeCategory.Format) continue;
                builder.Append(c);
                if (builder.Length >= 24)
                {
                    builder.Append("...");
                    break;
                }
            }
            return builder.ToString();
        }
    }

    /// <summary>What became of a command.</summary>
    public enum CheatStatus : byte
    {
        /// <summary>Not run: cheats are off, or this side may not run it.</summary>
        Refused = 0,
        /// <summary>Run; the game changed.</summary>
        Done = 1,
        /// <summary>Not a command, or it could not be carried out (no game running, purse full, ...).</summary>
        Failed = 2,
        /// <summary>Help or another answer that changes nothing.</summary>
        Info = 3,
    }

    public struct CheatResult
    {
        public CheatStatus Status;
        public string Text;

        public CheatResult(CheatStatus status, string text)
        {
            Status = status;
            Text = text ?? "";
        }

        public static string StatusName(CheatStatus status)
        {
            switch (status)
            {
                case CheatStatus.Refused: return "refused";
                case CheatStatus.Done: return "done";
                case CheatStatus.Info: return "info";
                default: return "failed";
            }
        }
    }
}
