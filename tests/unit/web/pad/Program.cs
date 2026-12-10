// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// Tests of port/mod/K2C.Mod/Browser/WebGamepadRules.cs without Unity or the game.
// Prints one line per test ("ok <name>" / "FAIL <name>: why") and a summary; exit code 1 on failure.
// Compiled only by K2C.Pad.Tests.csproj (K2C_PAD_TESTS); K2C.Web.Tests one folder up sees an empty file.

#if K2C_PAD_TESTS
using System;
using System.Collections.Generic;
using K2C.Mod.Browser;

internal static class Program
{
    private static int _passed, _failed;

    private static int Main()
    {
        Test("chrome and firefox ids give the family", () =>
        {
            Equal(PadFamily.Xbox, WebGamepadRules.Family("Xbox 360 Controller (XInput STANDARD GAMEPAD)"), "chrome xinput");
            Equal(PadFamily.Xbox, WebGamepadRules.Family("045e-028e-Microsoft X-Box 360 pad"), "firefox xbox");
            Equal(PadFamily.PlayStation, WebGamepadRules.Family("DualSense Wireless Controller (STANDARD GAMEPAD Vendor: 054c Product: 0ce6)"), "chrome dualsense");
            Equal(PadFamily.PlayStation, WebGamepadRules.Family("Wireless Controller (STANDARD GAMEPAD Vendor: 054c Product: 09cc)"), "chrome ds4 by vendor");
            Equal(PadFamily.PlayStation, WebGamepadRules.Family("054c-05c4-Sony Computer Entertainment Wireless Controller"), "firefox ds4");
            Equal(PadFamily.Nintendo, WebGamepadRules.Family("Pro Controller (STANDARD GAMEPAD Vendor: 057e Product: 2009)"), "chrome pro");
            Equal(PadFamily.Nintendo, WebGamepadRules.Family("057e-2009-Pro Controller"), "firefox pro");
            Equal(PadFamily.Xbox, WebGamepadRules.Family("Some Pad (STANDARD GAMEPAD Vendor: 1234 Product: 054c)"), "054c as a product id is not Sony");
            Equal(PadFamily.Xbox, WebGamepadRules.Family(null), "no id");
            Equal(PadFamily.Xbox, WebGamepadRules.Family(""), "empty id");
        });

        Test("inside the dead zone both axes are zero", () =>
        {
            float x = 0.2f, y = 0.1f;
            WebGamepadRules.DeadZone(ref x, ref y, WebGamepadRules.LeftStickDeadZone);
            Equal(0f, x, "x");
            Equal(0f, y, "y");
            x = 0.16f;
            y = -0.16f;          // 0.226 from the centre: still inside
            WebGamepadRules.DeadZone(ref x, ref y, WebGamepadRules.LeftStickDeadZone);
            Equal(0f, x + y, "diagonal inside");
        });

        Test("full travel stays full, the rest is rescaled from the edge of the dead zone", () =>
        {
            float x = 1f, y = 0f;
            WebGamepadRules.DeadZone(ref x, ref y, 0.24f);
            Near(1f, x, "full right");
            Equal(0f, y, "no y");
            x = -1f;
            y = 0f;
            WebGamepadRules.DeadZone(ref x, ref y, 0.24f);
            Near(-1f, x, "full left");
            x = 0.62f;
            y = 0f;
            WebGamepadRules.DeadZone(ref x, ref y, 0.24f);
            Near(0.5f, x, "0.62 is half way between the dead zone and the edge");
            x = 0.25f;
            y = 0f;
            WebGamepadRules.DeadZone(ref x, ref y, 0.24f);
            Check(x > 0f && x < 0.02f, "just outside gives a small value, not a jump: " + x);
            x = 0f;
            y = -1f;
            WebGamepadRules.DeadZone(ref x, ref y, 0.24f);
            Near(-1f, y, "full up keeps its sign");
        });

        Test("a diagonal keeps its direction and never passes 1", () =>
        {
            float x = 1f, y = 1f;       // a square gate's corner: magnitude 1.41
            WebGamepadRules.DeadZone(ref x, ref y, 0.24f);
            Near(x, y, "45 degrees");
            Check(x <= 1f && y <= 1f, "within 1");
            Near(1f, (float)Math.Sqrt(x * x + y * y), "magnitude capped at 1");
        });

        Test("bad numbers count as the centre", () =>
        {
            float x = float.NaN, y = float.PositiveInfinity;
            WebGamepadRules.DeadZone(ref x, ref y, 0.24f);
            Equal(0f, x, "NaN");
            Equal(0f, y, "infinity");
            Equal(0f, WebGamepadRules.Trigger(float.NaN), "NaN trigger");
        });

        Test("triggers and buttons", () =>
        {
            Equal(0f, WebGamepadRules.Trigger(0.1f), "a resting trigger");
            Equal(0.3f, WebGamepadRules.Trigger(0.3f), "half pulled");
            Equal(1f, WebGamepadRules.Trigger(1.4f), "capped");
            Check(!WebGamepadRules.Pressed(0.4f), "0.4 is not pressed");
            Check(WebGamepadRules.Pressed(1f), "1 is pressed");
        });

        Test("slots: a pad arrives, is replaced, leaves", () =>
        {
            var known = new int[4];
            Same(new[] { 1, 0, 0, 0 }, WebGamepadRules.Changes(known, new[] { 7, 0, 0, 0 }), "arrives");
            Same(new[] { 7, 0, 0, 0 }, known, "remembered");
            Same(new[] { 0, 0, 0, 0 }, WebGamepadRules.Changes(known, new[] { 7, 0, 0, 0 }), "same pad, nothing");
            Same(new[] { 2, 1, 0, 0 }, WebGamepadRules.Changes(known, new[] { 9, 8, 0, 0 }), "another pad in slot 0, a new one in slot 1");
            Same(new[] { -1, 0, 0, 0 }, WebGamepadRules.Changes(known, new[] { 0, 8, 0, 0 }), "slot 0 empty");
            Same(new[] { 0, -1, 0, 0 }, WebGamepadRules.Changes(known, new int[0]), "a short report empties the rest");
            Same(new[] { 0, 0, 0, 0 }, known, "all gone");
            Same(new[] { 0, 0, 0, 0 }, WebGamepadRules.Changes(known, new[] { -3, 0, 0, 0 }), "a negative generation is no pad");
        });

        Test("the standard layout", () =>
        {
            Equal(21, WebGamepadRules.FrameLength, "4 axes and 17 buttons");
            Equal(0, WebGamepadRules.ButtonBottom, "A / cross is 0");
            Equal(9, WebGamepadRules.ButtonStart, "start is 9");
            Equal(12, WebGamepadRules.ButtonDpadUp, "d-pad up is 12");
            Equal(15, WebGamepadRules.ButtonDpadRight, "d-pad right is 15");
        });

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
            Console.WriteLine("FAIL " + name + ": " + error.GetType().Name + ": " + error.Message);
        }
    }

    private static void Check(bool condition, string what)
    {
        if (!condition) throw new Exception(what);
    }

    private static void Equal<T>(T expected, T actual, string what)
    {
        if (!EqualityComparer<T>.Default.Equals(expected, actual))
            throw new Exception(what + ": expected <" + expected + ">, got <" + actual + ">");
    }

    private static void Near(float expected, float actual, string what)
    {
        if (Math.Abs(expected - actual) > 1e-4f) throw new Exception(what + ": expected about " + expected + ", got " + actual);
    }

    private static void Same(int[] expected, int[] actual, string what)
    {
        if (string.Join(",", expected) != string.Join(",", actual))
            throw new Exception(what + ": expected [" + string.Join(",", expected) + "], got [" + string.Join(",", actual) + "]");
    }
}
#endif
