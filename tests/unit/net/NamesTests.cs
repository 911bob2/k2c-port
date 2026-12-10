// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// Player names (port/mod/K2C.Mod/Net/PlayerNames.cs) and the INFO frame (Framing.Info), without
// Unity or the game. docs/port/player-names.md, docs/port/network-overlay.md.
// Special characters are written as code numbers (U), so this file stays ASCII.

using System;
using System.Linq;
using System.Text;
using K2C.Mod.Net;

internal static partial class Program
{
    private static string U(params int[] codes)
    {
        var text = new StringBuilder();
        foreach (var code in codes) text.Append(char.ConvertFromUtf32(code));
        return text.ToString();
    }

    private static string Repeat(string text, int count) => string.Concat(Enumerable.Repeat(text, count));

    private static void NamesUnit()
    {
        var rtl = U(0x202E);          // right-to-left override
        var zwsp = U(0x200B);         // zero-width space
        var zwj = U(0x200D);          // zero-width joiner
        var acute = U(0x0301);        // combining acute accent
        var lineSep = U(0x2028);
        var replacement = U(0xFFFD);
        var eDiaeresis = U(0x00EB);   // e with two dots
        var crown = U(0x1F451);       // an emoji outside the basic plane
        var bell = U(0x07);
        var lone = ((char)0xD800).ToString();

        Test("names: trimmed, empty is Player", () =>
        {
            Equal("Anna", PlayerNames.Clean("  Anna  "), "trimmed");
            Equal("Player", PlayerNames.Clean(""), "empty");
            Equal("Player", PlayerNames.Clean(null), "null");
            Equal("Player", PlayerNames.Clean("   \t  "), "blanks only");
            Equal("Player", PlayerNames.Clean("<b></b>"), "markup only");
            Equal("Player", PlayerNames.Clean(rtl + zwsp + bell), "invisible only");
            Equal("Anna Bell", PlayerNames.Clean("Anna \t  Bell"), "blanks squeezed");
            Check(PlayerNames.IsDefault(" player "), "the stand-in, any case");
            Check(!PlayerNames.IsDefault("Player One"), "a name that only starts like it");
        });

        Test("names: at most 16 visible characters", () =>
        {
            Equal("ABCDEFGHIJKLMNOP", PlayerNames.Clean("ABCDEFGHIJKLMNOPQRSTUVWXYZ"), "letters");
            Equal(16, PlayerNames.Visible(PlayerNames.Clean(new string('x', 5000))), "a long name");
            // Letters with accents written as two code points count once.
            Equal(16, PlayerNames.Visible(PlayerNames.Clean(Repeat("e" + acute, 20))), "combining accents");
            // A letter under a heap of marks keeps two of them.
            Equal("a" + acute + acute + "b", PlayerNames.Clean("a" + Repeat(acute, 40) + "b"), "marks bounded");
            // Characters outside the basic plane are not split.
            var cleaned = PlayerNames.Clean(Repeat(crown, 20));
            Equal(16, PlayerNames.Visible(cleaned), "emoji counted once each");
            Check(Encoding.UTF8.GetByteCount(cleaned) <= PlayerNames.MaxBytes, "64 bytes at most");
            for (var i = 0; i < cleaned.Length; i++)
            {
                if (!char.IsHighSurrogate(cleaned[i])) continue;
                Check(char.IsSurrogatePair(cleaned, i), "pairs whole");
                i++;
            }
            Check(!char.IsLowSurrogate(cleaned[0]), "starts whole");
            Check(!cleaned.Contains(replacement), "no replacement character");
            // The byte bound: 16 four-byte characters are exactly 64 bytes; with a letter in front, 15 fit after it.
            Equal(1 + 15 * 2, PlayerNames.Clean("a" + Repeat(crown, 20)).Length, "64 bytes at most, cut between characters");
        });

        Test("names: control characters and markup stripped", () =>
        {
            Equal("BadName", PlayerNames.Clean("<b>Bad</b>\nName"), "tags and a line break");
            Equal("RedEvil", PlayerNames.Clean("<color=#ff0000>Red</color><size=80>Evil</size>"), "rich-text tags");
            Equal("ab", PlayerNames.Clean("a<b"), "a stray opening bracket");
            Equal("ab", PlayerNames.Clean("a>b"), "a stray closing bracket");
            Equal("ab", PlayerNames.Clean("a" + lineSep + "b"), "line separator");
            Equal("Zoe", PlayerNames.Clean("Z" + zwsp + "o" + zwj + "e" + rtl), "zero-width and direction marks");
            Equal("Zo" + eDiaeresis, PlayerNames.Clean("Zo" + eDiaeresis), "accented letters stay");
            Equal("Anna", PlayerNames.Clean(U(0) + "An" + U(0x1B) + "na" + U(0x7F)), "C0 and DEL");
            Equal("Anna", PlayerNames.Clean("Anna" + replacement), "replacement character");
            Equal("Anna", PlayerNames.Clean("An" + lone + "na"), "a lone surrogate");
            Equal("Anna", PlayerNames.Clean("<sprite=0><link=\"x\">Anna</link>"), "TextMeshPro tags");
            foreach (var bad in new[] { "<", ">", "\n", "\r", "\t", rtl, lineSep })
                Check(!PlayerNames.Clean("x" + bad + "<i>y</i>" + bad).Contains(bad), "no " + ((int)bad[0]).ToString("x"));
        });

        Test("names: a received name gets the same bound", () =>
        {
            var hello = Framing.Hello(1, "<b>" + new string('Q', 40) + "</b>");
            Check(Framing.ReadHello(hello, 0, hello.Length, out _, out var name), "read");
            Equal(new string('Q', 16), name, "cut on receipt");
            var empty = Framing.Hello(1, "");
            Check(Framing.ReadHello(empty, 0, empty.Length, out _, out var none), "read empty");
            Equal("Player", none, "an empty name is Player");
        });

        Test("info frame: patch version and platform", () =>
        {
            var frame = Framing.Info(Framing.PlatformAndroid, "0.1.1-dev");
            Equal(Framing.KindInfo, frame[0], "kind");
            Check(Framing.IsControl(frame[0]), "handled on arrival");
            Check(Framing.ReadInfo(frame, 0, frame.Length, out var platform, out var patch), "read");
            Equal(Framing.PlatformAndroid, platform, "platform");
            Equal("0.1.1-dev", patch, "patch");
            var odd = new byte[] { Framing.KindInfo, 9, 77, (byte)'1', (byte)'.', (byte)'2' };
            Check(Framing.ReadInfo(odd, 0, odd.Length, out platform, out patch), "a later info version");
            Equal(Framing.PlatformUnknown, platform, "an unknown platform");
            Equal("1.2", patch, "patch of a later layout");
            Check(!Framing.ReadInfo(new byte[] { Framing.KindInfo, 1 }, 0, 2, out _, out _), "too short");
            var binary = new byte[] { Framing.KindInfo, 1, 1, (byte)'1', 0, (byte)'2' };
            Check(Framing.ReadInfo(binary, 0, binary.Length, out _, out patch), "read binary");
            Equal(null, patch, "not printable: no version");
        });

        Test("info frame: only version shapes are shown", () =>
        {
            foreach (var good in new[] { "0.1.0", "v1.2", "V10", "0.1.1-dev", "1.2.3-rc-1", "12345.0.1" })
                Equal(good, Framing.PatchShape(good), good);
            foreach (var bad in new[] { "192.168.1.20", "10.0.0.1", "1.2.3.4-x", "::1", "fe80::1", "a.b.c", "1..2", "1.", ".1",
                                        "1.2-", "1.2-a.b", "123456.1", "1.2:8080", "unknown", "", null, "1.2-" + new string('x', 17) })
                Equal(null, Framing.PatchShape(bad), bad ?? "null");
        });
    }
}
