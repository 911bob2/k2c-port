// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// Tests of port/mod/K2C.Mod/Ui/TextFit.cs (wrapping, names and the stand-in name, addresses, the
// address field's capitals, Mod page values that fit) and port/mod/K2C.Mod/Hud/HudLayout.cs (placement,
// the number sizes under the cap), port/mod/K2C.Mod/Ui/PageLayout.cs (the Mod page's room, its
// scrolling window, markers and fit check) without Unity or the game, and of the letters the
// panel's account sentences and the console's help use.
// Prints one line per test ("ok <name>" / "FAIL <name>: why") and a summary; exit code 1 on failure.

using System;
using System.Collections.Generic;
using System.Linq;
using K2C.Mod.Cheats;
using K2C.Mod.Hud;
using K2C.Mod.Net;
using K2C.Mod.Ui;

internal static class Program
{
    private static int _passed, _failed;

    private static int Main()
    {
        Wrapping();
        Names();
        Addresses();
        Glyph();
        Placement();
        Scale();
        Letters();
        ModPageRoom();
        Console.WriteLine($"summary: {_passed} passed, {_failed} failed");
        return _failed == 0 ? 0 : 1;
    }

    private static void Test(string name, Action body)
    {
        try
        {
            body();
            _passed++;
            Console.WriteLine("ok " + name);
        }
        catch (Exception error)
        {
            _failed++;
            Console.WriteLine("FAIL " + name + ": " + error.Message);
        }
    }

    private static void Check(bool condition, string what)
    {
        if (!condition) throw new Exception(what);
    }

    private static void Equal<T>(T expected, T actual, string what)
    {
        if (!EqualityComparer<T>.Default.Equals(expected, actual)) throw new Exception(what + ": expected <" + expected + ">, got <" + actual + ">");
    }

    // A font like the game's menu font in shape: most letters 6 units wide with their gap, I and
    // the blank narrower, M and W wider.
    private static float Measure(string line)
    {
        var width = 0f;
        foreach (var c in line) width += c == ' ' ? 3f : c == 'I' || c == '.' || c == ',' || c == ':' ? 3f : c == 'M' || c == 'W' ? 8f : 6f;
        return width;
    }

    // ---- word wrap -------------------------------------------------------------------------------

    private static void Wrapping()
    {
        Test("wrap: every line fits the width and the words come back in order", () =>
        {
            const string text = "THAT GAME HAS TWO PLAYERS ALREADY. WATCH IT INSTEAD? YOU SEE THE KINGDOM OF THE HOST BUT CANNOT PLAY.";
            foreach (var width in new[] { 60f, 100f, 200f, 420f })
            {
                var lines = TextFit.Wrap(text, width, Measure);
                Check(lines.All(line => Measure(line) <= width), "a line wider than " + width + ": " + string.Join(" | ", lines));
                Equal(text, string.Join(" ", lines), "the words at width " + width);
                Check(lines.All(line => line.Length == 0 || (line[0] != ' ' && line[line.Length - 1] != ' ')), "a line starts or ends blank");
            }
        });
        Test("wrap: greedy, a word goes to the next line only when it does not fit", () =>
        {
            var lines = TextFit.Wrap("AAA BBB CCC", Measure("AAA BBB"), Measure);
            Equal(2, lines.Count, "lines");
            Equal("AAA BBB", lines[0], "first line");
            Equal("CCC", lines[1], "second line");
        });
        Test("wrap: the text's own line breaks stay, blanks between words are not doubled", () =>
        {
            var lines = TextFit.Wrap("ONE  TWO\nTHREE", 1000f, Measure);
            Equal(2, lines.Count, "lines");
            Equal("ONE TWO", lines[0], "first line");
            Equal("THREE", lines[1], "second line");
        });
        Test("wrap: a word wider than a line is broken between letters, nothing lost", () =>
        {
            var word = new string('X', 30);
            var lines = TextFit.Wrap("A " + word + " B", 60f, Measure);
            Check(lines.All(line => Measure(line) <= 60f), "a line too wide: " + string.Join(" | ", lines));
            Equal("A" + word + "B", string.Concat(lines).Replace(" ", ""), "letters");
        });
        Test("wrap: empty text is one empty line; WrapText joins with line breaks", () =>
        {
            Equal(1, TextFit.Wrap("", 10f, Measure).Count, "lines");
            Equal("AB\nCD", TextFit.WrapText("AB CD", Measure("AB"), Measure), "joined");
            Equal(Measure("CDEF"), TextFit.Widest("AB\nCDEF", Measure), "widest line");
        });
    }

    // ---- names -----------------------------------------------------------------------------------

    private static void Names()
    {
        Test("name: up to 16 letters as they are, longer ones cut with three dots", () =>
        {
            Equal("Carla", TextFit.Name("Carla"), "short");
            Equal("ABCDEFGHIJKLMNOP", TextFit.Name("ABCDEFGHIJKLMNOP"), "exactly 16");
            Equal("ABCDEFGHIJKLMNOP...", TextFit.Name("ABCDEFGHIJKLMNOPQRSTUVWXYZ"), "cut");
            Check(TextFit.Name(new string('W', 200)).Length <= TextFit.NameLength + TextFit.Ellipsis.Length, "a long name stays short");
        });
        Test("name: line breaks and control letters removed, blanks squeezed, empty gives the fallback", () =>
        {
            Equal("A B", TextFit.Name("  A\n\t B \r"), "cleaned");
            Equal("PLAYER 2", TextFit.Name("   ", "PLAYER 2"), "fallback");
            Equal("PLAYER 2", TextFit.Name(null, "PLAYER 2"), "null");
            Equal("The very long na...", TextFit.Name("The very long name of someone"), "a blank before the cut is dropped");
        });
        Test("peer name: the port's stand-in for no name gives the sentence's own wording", () =>
        {
            Equal("PLAYER 2", TextFit.PeerName(TextFit.DefaultPlayerName, "PLAYER 2"), "the stand-in");
            Equal("THE HOST", TextFit.PeerName(" player ", "THE HOST"), "any case, blanks around");
            Equal("THE HOST", TextFit.PeerName("", "THE HOST"), "empty");
            Equal("THE HOST", TextFit.PeerName(null, "THE HOST"), "null");
            Equal("Carla", TextFit.PeerName("Carla", "THE HOST"), "a real name");
            Equal("Player One", TextFit.PeerName("Player One", "THE HOST"), "a name that only starts like it");
            Equal("ABCDEFGHIJKLMNOP...", TextFit.PeerName("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "X"), "cut as names are");
        });
        Test("field case: codes in capitals as typed, server addresses as typed", () =>
        {
            Equal("K7M-P3Q", TextFit.FieldCase("k7m-p3q"), "a join code");
            Equal("EEJCWC", TextFit.FieldCase("eejcwc"), "without the dash");
            Equal("K7MP-3Q9X", TextFit.FieldCase("k7mp-3q9x"), "a link code");
            Equal("wss://Relay.example.org/K2c?Key=aB", TextFit.FieldCase("wss://Relay.example.org/K2c?Key=aB"), "an address keeps its case");
            Equal("https://user:Secret@host/", TextFit.FieldCase("https://user:Secret@host/"), "credentials keep their case");
            Equal("WS://host/Path", TextFit.FieldCase("WS://host/Path"), "a scheme in capitals");
            foreach (var start in new[] { "w", "ws", "wss", "wss:", "wss:/", "h", "ht", "http", "https:/" })
                Equal(start, TextFit.FieldCase(start), "the start of a scheme stays as typed: " + start);
            Equal("WA", TextFit.FieldCase("wa"), "not a scheme after all");
            Equal("H7", TextFit.FieldCase("h7"), "a code that starts like http");
            Equal("", TextFit.FieldCase(""), "empty");
            Equal("", TextFit.FieldCase(null), "null");
        });
        Test("fit value: as it is when it fits, else its last words, else cut with dots", () =>
        {
            Equal("GAME DEFAULT", TextFit.FitValue("GAME DEFAULT", Measure("GAME DEFAULT"), Measure), "fits exactly");
            Equal("DEFAULT", TextFit.FitValue("GAME DEFAULT", Measure("GAME DEFAULT") - 1, Measure), "one unit short");
            Equal("3X", TextFit.FitValue("3X", 60, Measure), "short");
            var cut = TextFit.FitValue("EXTRAORDINARY", 40, Measure);
            Check(cut.EndsWith(TextFit.Ellipsis, StringComparison.Ordinal) && Measure(cut) <= 40, "cut: " + cut);
            Equal("A", TextFit.FitValue("ABCDEF", 1, Measure), "nothing fits: the first letter");
            Equal("GAME DEFAULT", TextFit.FitValue("GAME DEFAULT", 0, Measure), "no width known: as it is");
            Check(TextFit.Unsafe(TextFit.FitValue("GAME DEFAULT", 30, Measure)) == "", "only the font's letters");
        });
        Test("cut: keeps the start, no dots when short", () =>
        {
            Equal("K7M", TextFit.Cut("K7M", 16), "short");
            Equal("abc...", TextFit.Cut("abcdef", 3), "cut");
        });
    }

    // ---- addresses -------------------------------------------------------------------------------

    private static void Addresses()
    {
        Test("address: the host name of a server address, no scheme, port or path", () =>
        {
            Equal("relay.example.org", TextFit.HostName("wss://relay.example.org:8443/k2c?x=1"), "wss");
            Equal("127.0.0.1", TextFit.HostName("ws://127.0.0.1:8080/"), "ip");
            Equal("relay.example.org", TextFit.HostName("relay.example.org:9000/path"), "no scheme");
            Equal("host", TextFit.HostName("wss://user:secret@host/"), "no credentials");
            Equal("", TextFit.HostName(""), "empty");
        });
        Test("address: a long host keeps its end, about 30 letters with three dots", () =>
        {
            const string host = "a-very-long-relay-name.community.games.example.org";
            var shown = TextFit.ShortAddress("wss://" + host + "/k2c");
            Check(shown.Length <= TextFit.AddressLength, "too long: " + shown);
            Check(shown.StartsWith(TextFit.Ellipsis, StringComparison.Ordinal), "no dots: " + shown);
            Check(shown.EndsWith("games.example.org", StringComparison.Ordinal), "the end is not kept: " + shown);
            Equal("relay.example.org", TextFit.ShortAddress("wss://relay.example.org/"), "a short one as it is");
        });
    }

    // ---- the '%' sign ----------------------------------------------------------------------------

    private static void Glyph()
    {
        Test("percent: a 5 x 5 pattern of the font's grid, two dots and a slash", () =>
        {
            Equal(PercentGlyph.Height, PercentGlyph.Rows.Length, "rows");
            Check(PercentGlyph.Rows.All(row => row.Length == PercentGlyph.Width && row.All(c => c == '#' || c == '.')), "row shapes");
            // the slash: one pixel per row from the bottom left to the top right
            for (var y = 0; y < PercentGlyph.Height; y++)
                Check(PercentGlyph.Lit(PercentGlyph.Width - 1 - y, y) || (y == 0 && PercentGlyph.Lit(PercentGlyph.Width - 1, 0)), "slash at row " + y);
            // the dots: 2 x 2 blocks in the top left and the bottom right corners
            Check(PercentGlyph.Lit(0, 0) && PercentGlyph.Lit(1, 0) && PercentGlyph.Lit(0, 1) && PercentGlyph.Lit(1, 1), "upper dot");
            Check(PercentGlyph.Lit(3, 3) && PercentGlyph.Lit(4, 3) && PercentGlyph.Lit(3, 4) && PercentGlyph.Lit(4, 4), "lower dot");
            Check(!PercentGlyph.Lit(-1, 0) && !PercentGlyph.Lit(0, 5), "outside is blank");
            Equal(PercentGlyph.Width + 1, PercentGlyph.Advance, "one blank column after it");
        });
        Test("percent: alpha bytes bottom row first, 255 where drawn", () =>
        {
            var alpha = PercentGlyph.Alpha();
            Equal(25, alpha.Length, "size");
            Equal((byte)255, alpha[0], "bottom left (the slash's foot)");
            Equal((byte)255, alpha[24], "top right (the slash's top)");
            Equal((byte)0, alpha[2], "bottom middle");
            Equal(PercentGlyph.Rows.Sum(row => row.Count(c => c == '#')), alpha.Count(a => a == 255), "drawn pixels");
        });
    }

    // ---- placement -------------------------------------------------------------------------------

    private static readonly Box Screen = new Box(0, 0, 2400, 1080);

    private static void Placement()
    {
        Test("place: centred under a pouch in the upper half, one gap below it", () =>
        {
            var pouch = new Box(1104, 900, 64, 96);
            var text = HudLayout.Place(pouch, 100, 40, Screen, 2, out var side);
            Equal(HudSide.Below, side, "side");
            Equal(pouch.CenterX, text.CenterX, "centred");
            Equal(pouch.Y - 2 - 40, text.Y, "under the pouch");
        });
        Test("place: centred above a pouch in the lower half", () =>
        {
            var pouch = new Box(1104, 100, 64, 96);
            var text = HudLayout.Place(pouch, 100, 40, Screen, 2, out var side);
            Equal(HudSide.Above, side, "side");
            Equal(pouch.YMax + 2, text.Y, "above the pouch");
        });
        Test("place: a pouch at the right edge gets the text beside it, not slid off its centre", () =>
        {
            var pouch = new Box(2330, 900, 64, 96);
            var text = HudLayout.Place(pouch, 200, 40, Screen, 4, out var side);
            Equal(HudSide.Left, side, "side");
            Equal(pouch.X - 4 - 200, text.X, "left of the pouch");
            Check(Math.Abs(text.CenterY - pouch.CenterY) <= 0.5f, "level with the pouch");
            Check(Screen.Contains(text), "inside the screen: " + text);
            Check(!text.Overlaps(pouch), "covers the pouch");
        });
        Test("place: in split screen the text stays in its own half and never crosses the line", () =>
        {
            // the lower half's pouch near the line: above it would cross into the upper half
            var pouch = new Box(2200, 470, 64, 60);
            var view = HudLayout.View(Screen, true, true, pouch);
            Equal(new Box(0, 0, 2400, 540).ToString(), view.ToString(), "the lower half");
            var text = HudLayout.Place(pouch, 160, 60, view, 2, out var side);
            Check(view.Contains(text), "left its half: " + text + " in " + view);
            Check(!text.Overlaps(pouch), "covers the pouch");
            Check(side == HudSide.Below || side == HudSide.Left, "side " + side);
        });
        Test("place: views of a split screen, both line directions", () =>
        {
            Equal(new Box(0, 540, 2400, 540).ToString(), HudLayout.View(Screen, true, true, new Box(10, 900, 10, 10)).ToString(), "upper half");
            Equal(new Box(1200, 0, 1200, 1080).ToString(), HudLayout.View(Screen, true, false, new Box(2000, 10, 10, 10)).ToString(), "right half");
            Equal(Screen.ToString(), HudLayout.View(Screen, false, true, new Box(10, 10, 10, 10)).ToString(), "not split");
        });
        Test("place: whole pixels, inside the view for every pouch position on a grid", () =>
        {
            foreach (var view in new[] { Screen, new Box(0, 540, 2400, 540), new Box(0, 0, 1440, 1080) })
                for (var x = view.X; x + 64 <= view.XMax; x += 97)
                    for (var y = view.Y; y + 96 <= view.YMax; y += 53)
                    {
                        var pouch = new Box(x, y, 64, 96);
                        var text = HudLayout.Place(pouch, 172, 80, view, 4, out _);
                        Check(view.Contains(text), "outside " + view + ": " + text + " for " + pouch);
                        Check(text.X == (float)Math.Round(text.X) && text.Y == (float)Math.Round(text.Y), "not whole pixels: " + text);
                    }
        });
    }

    private static void Scale()
    {
        Test("scale: the size option times the game pixel while all three fit", () =>
        {
            Equal(1f, HudLayout.Scale(1, 1, 1080, 20), "small, 1 px per game pixel");
            Equal(2f, HudLayout.Scale(1, 2, 1080, 20), "medium");
            Equal(3f, HudLayout.Scale(1, 3, 1080, 20), "large");
            Equal(2f, HudLayout.Scale(2, 1, 1440, 20), "small at 1440 px, 2 px per game pixel (cap 6)");
            Equal(4f, HudLayout.Scale(2, 2, 1440, 20), "medium");
            Equal(6f, HudLayout.Scale(2, 3, 1440, 20), "large, exactly the cap");
        });
        Test("scale: capped so two lines take at most a twelfth of the view", () =>
        {
            Equal(4f, HudLayout.Scale(2, 3, 1080, 20), "large capped (6 would be 120 px of 1080)");
            foreach (var height in new[] { 270f, 360f, 540f, 600f, 720f, 768f, 960f, 1080f, 1440f, 2160f })
                foreach (var pixel in new[] { 1f, 2f, 3f, 4f, 5f, 6f })
                    foreach (var multiplier in new[] { 1, 2, 3 })
                    {
                        var scale = HudLayout.Scale(pixel, multiplier, height, 20);
                        Check(scale >= 1, "below one");
                        Check(scale == 1 || scale * 20 <= height / 12f + 0.001f, $"too tall: {scale} at {height}");
                        Check(scale <= pixel * multiplier, $"larger than asked: {scale} for {pixel} x {multiplier}");
                        Check(scale == (float)Math.Round(scale), $"not a whole number: {scale}");
                    }
        });
        Test("scale: never smaller than before (main's rule) except Medium moving below Large; never shrinking with the size", () =>
        {
            foreach (var height in new[] { 270f, 360f, 480f, 540f, 600f, 720f, 768f, 960f, 1080f, 1440f, 2160f })
                foreach (var pixel in new[] { 1f, 2f, 3f, 4f, 5f, 6f })
                {
                    var sizes = new[] { 1, 2, 3 }.Select(m => HudLayout.Scale(pixel, m, height, 20)).ToArray();
                    var before = new[] { 1, 2, 3 }.Select(m => (float)Math.Max(1, Math.Min((int)pixel * m, (int)Math.Floor(height / 12f / 20f)))).ToArray();
                    Equal(before[0], sizes[0], $"Small at {height} px, game pixel {pixel}");
                    Equal(before[2], sizes[2], $"Large at {height} px, game pixel {pixel}");
                    Check(sizes[1] == before[1] || (sizes[1] == sizes[2] - 1 && sizes[1] > sizes[0]),
                          $"Medium {sizes[1]} (was {before[1]}) at {height} px, game pixel {pixel}");
                    Check(sizes[0] <= sizes[1] && sizes[1] <= sizes[2], $"sizes {string.Join(", ", sizes)} shrink");
                    // three apart whenever a whole number lies strictly between Small and Large
                    if (sizes[2] - sizes[0] >= 2) Check(sizes[0] < sizes[1] && sizes[1] < sizes[2], $"sizes {string.Join(", ", sizes)} not apart");
                }
        });
        Test("scale: the cases of the browser review and the Android emulator", () =>
        {
            // 1920x1080, game pixel 2 (cap 4): Medium was 4 like Large
            Equal("2 3 4", Sizes(2, 1080), "1080 px");
            // 1440 px, game pixel 3 (cap 6): Medium 5 below Large
            Equal("3 5 6", Sizes(3, 1440), "1440 px");
            // 1280x720 and a phone at 800x360 @2 (720 px canvas), game pixel 2 (cap 3): no whole number between 2 and 3
            Equal("2 3 3", Sizes(2, 720), "720 px, as before");
            // 800x600 (cap 2) and zoom 4x at 1080 (cap 4): the game pixel reaches the cap, as before
            Equal("2 2 2", Sizes(2, 600), "600 px, as before");
            Equal("4 4 4", Sizes(4, 1080), "zoom 4 at 1080 px, as before");
            // the Android emulator's 1200x540 render, game pixel 1 (cap 2): as on main
            Equal("1 2 2", Sizes(1, 540), "Android 540 px, as before");
        });
        Test("shadow: one game pixel, one text pixel when the text is smaller", () =>
        {
            Equal(2f, HudLayout.ShadowPixels(2, 4), "game pixel");
            Equal(4f, HudLayout.ShadowPixels(6, 4), "text pixel");
            Equal(1f, HudLayout.ShadowPixels(0.4f, 1), "at least one");
        });
    }

    private static string Sizes(float pixel, float height) =>
        string.Join(" ", new[] { 1, 2, 3 }.Select(m => HudLayout.Scale(pixel, m, height, 20).ToString(System.Globalization.CultureInfo.InvariantCulture)));

    // ---- letters ---------------------------------------------------------------------------------

    private static void Letters()
    {
        Test("letters: the version and key sentences use only letters the menu font has", () =>
        {
            foreach (var text in new[]
                     {
                         VersionTexts.JoinerPlain("2.5.0/p3/m1"), VersionTexts.Joiner("2.5.0/p3/m2", "2.5.0/p3/m1", "0.1.0"),
                         VersionTexts.Joiner("2.5.0/p3/m1", "2.5.0/p3/m2", "0.2.0"), VersionTexts.Joiner("2.5.0/p3/m1", "2.5.1/p3/m1", null),
                         VersionTexts.PatchAvailable("0.1.1", false), VersionTexts.PatchAvailable("0.1.1", true),
                     })
            {
                Equal("", TextFit.Unsafe(text), text);
                Check(text.Length <= 130, text + " is " + text.Length + " letters");
            }
            foreach (var joiner in new[] { "2.5.0/p3/m2", "2.5.0/p3/m0", "2.5.1/p3/m1" })
                foreach (var line in VersionTexts.Host("2.5.0/p3/m1", joiner))
                    Equal("", TextFit.Unsafe(line), line);
        });
        Test("letters: the console's help and usage lines have no '|' (drawn like I) nor missing letters", () =>
        {
            Check(CheatCommand.HelpText.IndexOf('|') < 0, "a '|' in the help");
            Equal("", TextFit.Unsafe(CheatCommand.HelpText), "help");
            foreach (var line in new[] { "invulnerable maybe", "money 500", "skip noon", "coins x", "nonsense" })
            {
                CheatCommand.Parse(line, out _, out var error);
                Check(error != null && error.IndexOf('|') < 0 && TextFit.Unsafe(error) == "", "answer to " + line + ": " + error);
            }
        });
        Test("letters: Unsafe names each letter once", () => Equal("'%", TextFit.Unsafe("A'S 50% 'x'"), "unsafe letters"));
    }

    // ---- the Mod page's room -----------------------------------------------------------------------

    // The page as the game lays it out, in the panel's units (origin at the panel's centre),
    // measured on the emulator and the rig (mod_ui fit): the options panel 300 x 220 at every
    // screen shape, the first row's top 6 units under the panel's top, rows 216 wide, the
    // description line 30 (the tallest description, 3 lines of 10) and the build's line 11.2. The
    // rows are the game's TUTORIALS row: 22 high and 21.5 apart in the Android data, 21.56 high
    // and as far apart in the desktop data the rig and the browser use.
    private const float PanelW = 300f, PanelH = 220f, RowsTop = PanelH / 2f - 6f, RowW = 216f;
    private const float DescriptionH = 30f, VersionH = 11.2f;
    private static readonly (string Name, float Height, float Spacing)[] Rowings = { ("android", 22f, -0.5f), ("desktop", 21.5556f, 0f) };
    private static float RowH = 22f, Spacing = -0.5f;

    private static readonly Box Panel = new Box(-PanelW / 2f, -PanelH / 2f, PanelW, PanelH);

    private static Box InsidePanel => new Box(Panel.X + PageLayout.PanelInset, Panel.Y + PageLayout.PanelInset,
                                              Panel.W - 2f * PageLayout.PanelInset, Panel.H - 2f * PageLayout.PanelInset);

    private static int PageCapacity()
    {
        var space = RowsTop - InsidePanel.Y;
        return PageLayout.Capacity(space, RowH, Spacing, DescriptionH + Spacing + PageLayout.GapRowHeight(Spacing) + Spacing + VersionH + Spacing);
    }

    // The screen in the panel's units at the shapes the port supports: the canvas is 260 units
    // high and grows sideways on wide screens, and grows in height where the width would fall
    // under 460 (measured: 578 x 260 at 1200 x 540, 462 x 260 at 960 x 540, 460 x 345 at 720 x 540).
    private static IEnumerable<(string, Box)> Shapes()
    {
        foreach (var (name, w, h) in new[] { ("16:9", 16f, 9f), ("19.5:9", 19.5f, 9f), ("20:9", 20f, 9f), ("21:9", 21f, 9f), ("4:3", 4f, 3f),
                                             ("3:2", 3f, 2f), ("16:10 desktop", 16f, 10f), ("5:4 desktop", 5f, 4f) })
        {
            var canvasH = Math.Max(260f, 460f * h / w);
            var canvasW = canvasH * w / h;
            yield return (name, new Box(-canvasW / 2f, -canvasH / 2f, canvasW, canvasH));
        }
    }

    // A column laid out top-down as Unity's VerticalLayoutGroup does: the window's rows, the
    // description, the build's line; hidden rows take no room.
    private static PageLayout.PageFit LayOut(int count, int capacity, int first, Box screen, bool[] visible = null)
    {
        var page = new PageLayout.PageFit { Inside = InsidePanel, Screen = screen, HasScreen = true };
        var keys = Enumerable.Range(0, count).Where(n => visible == null || visible[n]).ToList();
        first = PageLayout.Window(first, keys.Count, capacity, -1);
        var shown = PageLayout.Shown(keys.Count, capacity);
        var y = RowsTop;
        for (var n = 0; n < count; n++)
        {
            var index = keys.IndexOf(n);
            var row = new PageLayout.RowFit { Key = "row" + n, Visible = index >= 0, Wired = index >= 0 };
            row.Shown = index >= first && index < first + shown;
            if (row.Shown)
            {
                row.Rect = new Box(-RowW / 2f, y - RowH, RowW, RowH);
                y -= RowH + Spacing;
            }
            page.Rows.Add(row);
        }
        page.Description = new Box(-RowW / 2f, y - DescriptionH, RowW, DescriptionH);
        page.HasDescription = true;
        page.DescriptionNeed = DescriptionH;
        page.DescriptionNeedKey = "row0";
        page.DescriptionBottomAligned = true;
        y -= DescriptionH + Spacing + PageLayout.GapRowHeight(Spacing) + Spacing;
        page.Version = new Box(-RowW / 2f, y - VersionH, RowW, VersionH);
        page.HasVersion = true;
        page.UpMarker = PageLayout.MoreAbove(first, keys.Count, capacity);
        page.DownMarker = PageLayout.MoreBelow(first, keys.Count, capacity);
        return page;
    }

    private static void ModPageRoom()
    {
        Test("page room: the panel holds the rows it says, and one more would not fit", () =>
        {
            foreach (var space in new[] { 60f, 100f, 150.5f, 196f, 210f, 300f })
                foreach (var spacing in new[] { -0.5f, 0f, 2f })
                {
                    var fixedHeight = DescriptionH + VersionH + 2f * spacing;
                    var n = PageLayout.Capacity(space, RowH, spacing, fixedHeight);
                    Func<int, float> height = rows => rows * RowH + (rows - 1) * spacing + fixedHeight;
                    Check(n >= 1, "no row at " + space);
                    if (n > 1 || height(1) <= space) Check(height(n) <= space + 0.001f, $"{n} rows need {height(n)} of {space}");
                    Check(height(n + 1) > space, $"{n + 1} rows would fit in {space}");
                }
        });
        Test("page room: at the page's own measures the panel shows 7 rows at full size", () =>
        {
            foreach (var (name, height, spacing) in Rowings)
            {
                RowH = height;
                Spacing = spacing;
                Equal(7, PageCapacity(), name + ": rows shown at once");
                // the rows keep the game's height: 7 of them, the description and the build's line in the panel
                var below = DescriptionH + PageLayout.GapRowHeight(Spacing) + VersionH + 3 * Spacing;
                Check(7 * RowH + 6 * Spacing + below <= RowsTop - InsidePanel.Y, name + ": the stack is taller than the panel");
                Check(8 * RowH + 7 * Spacing + below > RowsTop - InsidePanel.Y, name + ": an eighth row would fit");
            }
            RowH = Rowings[0].Height;
            Spacing = Rowings[0].Spacing;
        });
        Test("page room: ten and more entries leave every row, the description and the build's line inside the panel", () =>
        {
            foreach (var (name, height, spacing) in Rowings)
            {
                RowH = height;
                Spacing = spacing;
                var capacity = PageCapacity();
                foreach (var (shape, screen) in Shapes())
                    for (var count = 1; count <= 24; count++)
                        for (var first = 0; first <= Math.Max(0, count - capacity); first++)
                        {
                            var problems = PageLayout.Problems(LayOut(count, capacity, first, screen));
                            Check(problems.Count == 0, $"{name}, {shape}, {count} entries from {first}: {string.Join("; ", problems)}");
                        }
            }
            RowH = Rowings[0].Height;
            Spacing = Rowings[0].Spacing;
        });
        Test("page room: the old page (every row shown, as the panel used to be laid out) fails the fit check with ten", () =>
        {
            var page = LayOut(10, 10, 0, Shapes().First().Item2);
            var problems = PageLayout.Problems(page);
            Check(problems.Any(p => p.StartsWith("row row9 ", StringComparison.Ordinal) && p.Contains("outside the panel")), "the last row: " + string.Join("; ", problems));
            Check(problems.Any(p => p.StartsWith("the description ", StringComparison.Ordinal)), "the description: " + string.Join("; ", problems));
            Equal(0, PageLayout.Problems(LayOut(7, 7, 0, Shapes().First().Item2)).Count, "seven rows fit");
        });
        Test("page window: the selected row is always shown, and a shown row selected by a tap never moves the list", () =>
        {
            for (var count = 1; count <= 20; count++)
                for (var capacity = 1; capacity <= 9; capacity++)
                    for (var first = -2; first <= count + 2; first++)
                        for (var selected = -1; selected < count; selected++)
                        {
                            var after = PageLayout.Follow(first, count, capacity, selected);
                            var shown = PageLayout.Shown(count, capacity);
                            Check(after >= 0 && after + shown <= Math.Max(count, shown), $"window {after} of {count} ({capacity})");
                            if (selected >= 0) Check(selected >= after && selected < after + shown, $"{selected} not in {after}+{shown} of {count}");
                            var clamped = PageLayout.Window(first, count, capacity, -1);
                            if (selected < 0 || (selected >= clamped && selected < clamped + shown)) Equal(clamped, after, "a shown row moved the list");
                        }
        });
        Test("page window: a pad walks every row down and back up, one row ahead in sight where the list goes on", () =>
        {
            foreach (var capacity in new[] { 1, 2, 3, 5, 7 })
                for (var count = 1; count <= 16; count++)
                {
                    var first = 0;
                    var seen = new HashSet<int>();
                    for (var selected = 0; selected < count; selected++)
                    {
                        var before = first;
                        first = PageLayout.Follow(first, count, capacity, selected);
                        seen.Add(selected);
                        if (first != before && capacity >= 3 && selected < count - 1)
                            Check(selected + 1 < first + capacity, $"down to {selected} of {count} ({capacity}): the next row is not in sight");
                    }
                    Equal(count, seen.Count, "rows reached going down");
                    Equal(count <= capacity ? 0 : count - capacity, first, $"the window at the last row ({count}, {capacity})");
                    for (var selected = count - 1; selected >= 0; selected--)
                    {
                        var before = first;
                        first = PageLayout.Follow(first, count, capacity, selected);
                        if (first != before && capacity >= 3 && selected > 0) Check(selected - 1 >= first, $"up to {selected}: the row above is not in sight");
                    }
                    Equal(0, first, "the window at the first row");
                }
        });
        Test("page window: the markers show exactly when rows are hidden that way, and taps reach every row", () =>
        {
            foreach (var capacity in new[] { 1, 2, 3, 7 })
                for (var count = 1; count <= 16; count++)
                {
                    var first = 0;
                    var seen = new HashSet<int>();
                    var selected = 0;
                    var taps = 0;
                    while (true)
                    {
                        var shown = PageLayout.Shown(count, capacity);
                        for (var n = first; n < first + shown; n++) seen.Add(n);
                        Equal(first > 0, PageLayout.MoreAbove(first, count, capacity), "marker above");
                        Equal(first + shown < count, PageLayout.MoreBelow(first, count, capacity), "marker below");
                        Check(selected >= first && selected < first + shown, $"the selection {selected} left the window {first}");
                        if (!PageLayout.MoreBelow(first, count, capacity)) break;
                        var next = PageLayout.Scroll(first, count, capacity, PageLayout.Page(capacity));
                        Check(next > first, "a tap below did not move the list");
                        Check(next <= first + shown - 1 || capacity == 1, "a tap below left no row of the old page in sight");
                        first = next;
                        selected = PageLayout.KeepSelection(first, count, capacity, selected);
                        Check(++taps <= count, "taps never end");
                    }
                    Equal(count, seen.Count, $"rows a finger reaches ({count}, {capacity})");
                    while (PageLayout.MoreAbove(first, count, capacity))
                    {
                        first = PageLayout.Scroll(first, count, capacity, -PageLayout.Page(capacity));
                        selected = PageLayout.KeepSelection(first, count, capacity, selected);
                        Check(selected >= first && selected < first + PageLayout.Shown(count, capacity), "the selection left the window going up");
                    }
                    Equal(0, first, "back at the top");
                    Equal(-1, PageLayout.KeepSelection(first, count, capacity, -1), "no selection stays none");
                }
        });
        Test("page fit: each kind of fault is reported", () =>
        {
            var screen = Shapes().First().Item2;
            var capacity = PageCapacity();
            Func<PageLayout.PageFit> good = () => LayOut(10, capacity, 0, screen);
            Equal(0, PageLayout.Problems(good()).Count, "a right page");

            var page = good();
            page.Description = new Box(page.Description.X, Panel.Y - 10f, page.Description.W, page.Description.H);
            Check(PageLayout.Problems(page).Any(p => p.StartsWith("the description ", StringComparison.Ordinal) && p.Contains("outside")), "description below the panel");

            page = good();
            page.Version = new Box(page.Version.X, Panel.Y + 1f, page.Version.W, page.Version.H);
            Check(PageLayout.Problems(page).Any(p => p.StartsWith("the build's line", StringComparison.Ordinal)), "the build's line on the frame");

            page = good();
            page.Rows[0].Rect = new Box(page.Rows[0].Rect.X, Panel.YMax - 2f, RowW, RowH);
            Check(PageLayout.Problems(page).Any(p => p.StartsWith("row row0 ", StringComparison.Ordinal) && p.Contains("outside")), "a row over the top");

            page = good();
            page.DownMarker = false;
            Check(PageLayout.Problems(page).Any(p => p.Contains("hidden below with no marker")), "hidden rows without a marker");

            page = good();
            page.Rows[9].Wired = false;
            Check(PageLayout.Problems(page).Any(p => p.StartsWith("row row9 is not in the pad's path", StringComparison.Ordinal)), "a row the pad cannot reach");

            page = good();
            page.Rows[3].Shown = false;
            Check(PageLayout.Problems(page).Any(p => p.Contains("hidden between shown rows")), "a gap in the window");

            page = good();
            page.DescriptionNeed = DescriptionH + 10f;
            Check(PageLayout.Problems(page).Any(p => p.StartsWith("the description of row0 needs", StringComparison.Ordinal)), "a description taller than its line");

            page = good();
            page.Rows[1].Rect = new Box(page.Rows[1].Rect.X, page.Rows[0].Rect.Y - 5f, RowW, RowH);
            Check(PageLayout.Problems(page).Any(p => p.Contains("overlaps row row0")), "overlapping rows");

            page = good();
            page.Screen = new Box(-100f, -100f, 200f, 200f);
            Check(PageLayout.Problems(page).Any(p => p.StartsWith("the panel ", StringComparison.Ordinal)), "the panel off the screen");
        });
        Test("page gap: a description of one, two or three lines keeps the same gap to the build's line, inside the frame", () =>
        {
            const float line = 10f; // the menu font's line at size 8
            foreach (var (name, height, spacing) in Rowings)
            {
                RowH = height;
                Spacing = spacing;
                var page = LayOut(10, PageCapacity(), 0, Shapes().First().Item2);
                var gaps = new List<float>();
                for (var lines = 1; lines <= 3; lines++)
                {
                    // the text's lines sit on the description line's bottom (LowerCenter)
                    var text = new Box(page.Description.X, page.Description.Y, page.Description.W, lines * line);
                    Check(page.Description.Contains(text), $"{name}: {lines} lines leave the description's line");
                    Check(InsidePanel.Contains(text) && InsidePanel.Contains(page.Version), $"{name}: {lines} lines: outside the frame");
                    var lastRow = page.Rows.Last(r => r.Shown).Rect;
                    Check(text.YMax <= lastRow.Y + 1f, $"{name}: {lines} lines run into the rows");
                    gaps.Add(text.Y - page.Version.YMax);
                }
                Check(gaps.All(g => Math.Abs(g - gaps[0]) < 0.001f), $"{name}: the gap changes with the lines: {string.Join(", ", gaps)}");
                Check(gaps[0] >= PageLayout.DescriptionGap - 0.001f, $"{name}: the gap is {gaps[0]}");
                Equal(0, PageLayout.Problems(page).Count, name + ": problems");
            }
            RowH = Rowings[0].Height;
            Spacing = Rowings[0].Spacing;
        });
        Test("page gap: the build's line on the description, or text hung from the line's top, is reported", () =>
        {
            var page = LayOut(10, PageCapacity(), 0, Shapes().First().Item2);
            page.Version = new Box(page.Version.X, page.Description.Y - page.Version.H, page.Version.W, page.Version.H); // the old layout: no gap
            Check(PageLayout.Problems(page).Any(p => p.StartsWith("the build's line is ", StringComparison.Ordinal)), "no gap: " + string.Join("; ", PageLayout.Problems(page)));
            page = LayOut(10, PageCapacity(), 0, Shapes().First().Item2);
            page.DescriptionBottomAligned = false;
            Check(PageLayout.Problems(page).Any(p => p.Contains("does not sit on its line's bottom")), "top-aligned text");
        });
        Test("page fit: rows that hide themselves take no room and leave no gap", () =>
        {
            var visible = Enumerable.Range(0, 12).Select(n => n != 2 && n != 3).ToArray(); // number size and font while both numbers are off
            var capacity = PageCapacity();
            for (var first = 0; first <= 10 - capacity; first++)
                Equal(0, PageLayout.Problems(LayOut(12, capacity, first, Shapes().First().Item2, visible)).Count, "from " + first);
        });
    }
}
