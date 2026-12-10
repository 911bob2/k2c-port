// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// Tests of port/mod/K2C.Mod/Browser/{FrameTasks,WebRules}.cs without Unity or the game.
// Prints one line per test ("ok <name>" / "FAIL <name>: why") and a summary; exit code 1 on failure.

using System;
using System.Collections.Generic;
using System.Threading;
using System.Threading.Tasks;
using K2C.Mod.Browser;

internal static class Program
{
    private static int _passed, _failed;

    private static int Main()
    {
        FrameTaskTests();
        RuleTests();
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

    private static void Throws<TError>(Action body, string what) where TError : Exception
    {
        try
        {
            body();
        }
        catch (TError)
        {
            return;
        }
        throw new Exception(what + ": no " + typeof(TError).Name);
    }

    // A scheduler on a clock the test moves by hand.
    private sealed class Clock
    {
        public double Now;
        public readonly FrameTasks Tasks;
        public readonly List<string> Errors = new List<string>();

        public Clock()
        {
            Tasks = new FrameTasks(() => Now);
            Tasks.OnError = (where, error) => Errors.Add(where + ": " + error.Message);
        }
    }

    private static void FrameTaskTests()
    {
        Test("delay completes once its time has passed and the frame pumps", () =>
        {
            var c = new Clock();
            var delay = c.Tasks.Delay(20, CancellationToken.None);
            Check(!delay.IsCompleted, "done at once");
            c.Now = 19;
            c.Tasks.Pump();
            Check(!delay.IsCompleted, "done before its time");
            c.Now = 20;
            Check(!delay.IsCompleted, "done without a pump");
            Equal(1, c.Tasks.Pump(), "pumped");
            Equal(TaskStatus.RanToCompletion, delay.Status, "status");
            Equal(0, c.Tasks.PendingDelays, "pending");
        });

        Test("delay of 0 is complete at once, -1 never, below -1 is refused", () =>
        {
            var c = new Clock();
            Check(c.Tasks.Delay(0, CancellationToken.None).IsCompleted, "0");
            var forever = c.Tasks.Delay(-1, CancellationToken.None);
            c.Now = 1e12;
            c.Tasks.Pump();
            Check(!forever.IsCompleted, "-1 completed");
            Throws<ArgumentOutOfRangeException>(() => c.Tasks.Delay(-2, CancellationToken.None), "-2");
            Throws<ArgumentOutOfRangeException>(() => c.Tasks.Delay(TimeSpan.FromMilliseconds(-5), CancellationToken.None), "-5 ms span");
        });

        Test("a time span delay waits as long", () =>
        {
            var c = new Clock();
            var delay = c.Tasks.Delay(TimeSpan.FromSeconds(1.5), CancellationToken.None);
            c.Now = 1499;
            c.Tasks.Pump();
            Check(!delay.IsCompleted, "early");
            c.Now = 1500;
            c.Tasks.Pump();
            Check(delay.IsCompleted, "late");
        });

        Test("cancelling a delay cancels its task and drops it", () =>
        {
            var c = new Clock();
            var source = new CancellationTokenSource();
            var delay = c.Tasks.Delay(100, source.Token);
            source.Cancel();
            Equal(TaskStatus.Canceled, delay.Status, "status");
            Equal(0, c.Tasks.PendingDelays, "pending");
            Equal(TaskStatus.Canceled, c.Tasks.Delay(100, source.Token).Status, "already cancelled");
        });

        Test("delays complete earliest first", () =>
        {
            var c = new Clock();
            var order = new List<int>();
            c.Tasks.Delay(30, CancellationToken.None).ContinueWith(_ => order.Add(30), TaskContinuationOptions.ExecuteSynchronously);
            c.Tasks.Delay(10, CancellationToken.None).ContinueWith(_ => order.Add(10), TaskContinuationOptions.ExecuteSynchronously);
            c.Tasks.Delay(20, CancellationToken.None).ContinueWith(_ => order.Add(20), TaskContinuationOptions.ExecuteSynchronously);
            c.Now = 50;
            c.Tasks.Pump();
            Equal("10,20,30", string.Join(",", order), "order");
        });

        Test("run calls the action at once on this thread", () =>
        {
            var c = new Clock();
            var thread = Environment.CurrentManagedThreadId;
            var ran = -1;
            var task = c.Tasks.RunNow(() => ran = Environment.CurrentManagedThreadId, CancellationToken.None);
            Equal(thread, ran, "thread");
            Equal(TaskStatus.RanToCompletion, task.Status, "status");
        });

        Test("run: an exception faults the task and is reported", () =>
        {
            var c = new Clock();
            var task = c.Tasks.RunNow(() => throw new InvalidOperationException("boom"), CancellationToken.None);
            Equal(TaskStatus.Faulted, task.Status, "status");
            Equal(1, c.Errors.Count, "reported");
        });

        Test("run: a cancelled token runs nothing; cancellation from inside cancels", () =>
        {
            var c = new Clock();
            var source = new CancellationTokenSource();
            source.Cancel();
            var ran = false;
            Equal(TaskStatus.Canceled, c.Tasks.RunNow(() => ran = true, source.Token).Status, "before");
            Check(!ran, "ran");
            var inner = new CancellationTokenSource();
            var task = c.Tasks.RunNow(() =>
            {
                inner.Cancel();
                inner.Token.ThrowIfCancellationRequested();
            }, inner.Token);
            Equal(TaskStatus.Canceled, task.Status, "inside");
        });

        Test("continuation runs on the next pump, never inside ContinueWith", () =>
        {
            var c = new Clock();
            var ran = 0;
            var task = c.Tasks.ContinueWith(Task.CompletedTask, _ => ran++, CancellationToken.None);
            Equal(0, ran, "inside the call");
            Equal(1, c.Tasks.PendingContinuations, "queued");
            c.Tasks.Pump();
            Equal(1, ran, "after the pump");
            Equal(TaskStatus.RanToCompletion, task.Status, "status");
            c.Tasks.Pump();
            Equal(1, ran, "only once");
        });

        Test("the game's save shape: hash unchanged cancels, the write never runs", () =>
        {
            // GlobalSaveData.SaveAsync: Task.Run(work, token).ContinueWith(write, token); the work
            // cancels the token when the save is unchanged.
            var c = new Clock();
            var source = new CancellationTokenSource();
            var wrote = false;
            var run = c.Tasks.RunNow(() => source.Cancel(), source.Token);
            Equal(TaskStatus.RanToCompletion, run.Status, "run as on desktop");
            var write = c.Tasks.ContinueWith(run, _ => wrote = true, source.Token);
            c.Tasks.Pump();
            Check(!wrote, "the write ran");
            Equal(TaskStatus.Canceled, write.Status, "continuation status");
        });

        Test("the game's save shape: a changed save is written on the next pump", () =>
        {
            var c = new Clock();
            var source = new CancellationTokenSource();
            byte[] data = null;
            var written = 0;
            var run = c.Tasks.RunNow(() => data = new byte[] { 1, 2, 3 }, source.Token);
            c.Tasks.ContinueWith(run, _ =>
            {
                source.Token.ThrowIfCancellationRequested();
                written = data.Length;
            }, source.Token);
            c.Tasks.Pump();
            Equal(3, written, "written");
        });

        Test("a token cancelled while waiting cancels the continuation", () =>
        {
            var c = new Clock();
            var source = new CancellationTokenSource();
            var ran = false;
            var task = c.Tasks.ContinueWith(c.Tasks.Delay(10, CancellationToken.None), _ => ran = true, source.Token);
            source.Cancel();
            c.Now = 20;
            c.Tasks.Pump();
            c.Tasks.Pump();
            Check(!ran, "ran");
            Equal(TaskStatus.Canceled, task.Status, "status");
        });

        Test("continuation of an unfinished task waits for it", () =>
        {
            var c = new Clock();
            var ran = false;
            var delay = c.Tasks.Delay(10, CancellationToken.None);
            c.Tasks.ContinueWith(delay, antecedent => ran = antecedent.IsCompleted, CancellationToken.None);
            c.Tasks.Pump();
            Check(!ran, "ran before the delay");
            c.Now = 10;
            c.Tasks.Pump(); // completes the delay
            c.Tasks.Pump(); // runs the continuation
            Check(ran, "never ran");
        });

        Test("continuation queued during a pump waits for the next one", () =>
        {
            var c = new Clock();
            var second = false;
            c.Tasks.ContinueWith(Task.CompletedTask, _ =>
                c.Tasks.ContinueWith(Task.CompletedTask, __ => second = true, CancellationToken.None), CancellationToken.None);
            c.Tasks.Pump();
            Check(!second, "ran in the same pump");
            c.Tasks.Pump();
            Check(second, "never ran");
        });

        Test("continuation: an exception faults its task and is reported", () =>
        {
            var c = new Clock();
            var task = c.Tasks.ContinueWith(Task.CompletedTask, _ => throw new InvalidOperationException("write failed"), CancellationToken.None);
            c.Tasks.Pump();
            Equal(TaskStatus.Faulted, task.Status, "status");
            Equal(1, c.Errors.Count, "reported");
        });

        Test("an async method awaiting delays finishes after the pumps (save writer loop shape)", () =>
        {
            var c = new Clock();
            var chunks = 0;
            async Task Writer()
            {
                await c.Tasks.Delay(20, CancellationToken.None);
                for (var i = 0; i < 3; i++)
                {
                    chunks++;
                    await c.Tasks.Delay(5, CancellationToken.None);
                }
            }
            var task = Writer();
            for (var frame = 0; frame < 10 && !task.IsCompleted; frame++)
            {
                c.Now += 16;
                c.Tasks.Pump();
            }
            Equal(3, chunks, "chunks");
            Check(task.IsCompleted, "not finished after 10 frames");
        });

        Test("counters", () =>
        {
            var c = new Clock();
            c.Tasks.Delay(1, CancellationToken.None);
            c.Tasks.RunNow(() => { }, CancellationToken.None);
            c.Tasks.ContinueWith(Task.CompletedTask, _ => { }, CancellationToken.None);
            c.Now = 5;
            c.Tasks.Pump();
            Equal(1L, c.Tasks.DelaysCreated, "created");
            Equal(1L, c.Tasks.DelaysCompleted, "completed");
            Equal(1L, c.Tasks.RunsDone, "runs");
            Equal(1L, c.Tasks.ContinuationsRun, "continuations");
        });
    }

    private static void RuleTests()
    {
        Test("touch: the setting wins", () =>
        {
            Check(!WebRules.DecideTouch("0", true, 5, true, true), "0 on a phone");
            Check(WebRules.DecideTouch("1", false, 0, false, false), "1 on a desktop");
            Check(WebRules.DecideTouch(" 1 ", false, 0, false, false), "spaces");
        });

        Test("touch: phones and tablets yes, touch laptops and desktops no", () =>
        {
            Check(WebRules.DecideTouch(null, true, 5, true, true), "phone");
            Check(WebRules.DecideTouch(null, false, 5, true, false), "tablet reporting only maxTouchPoints");
            Check(WebRules.DecideTouch("", true, 10, false, true), "mobile device with a fine pointer reported");
            Check(!WebRules.DecideTouch(null, true, 10, false, false), "touch laptop");
            Check(!WebRules.DecideTouch(null, false, 0, false, false), "desktop");
            Check(!WebRules.DecideTouch(null, false, 0, true, true), "coarse pointer without a touch screen");
        });

        Test("canvas density", () =>
        {
            Equal(320f, WebRules.CanvasDpi(2, true), "phone at 2x");
            Equal(96f, WebRules.CanvasDpi(1, false), "desktop at 1x");
            Equal(144f, WebRules.CanvasDpi(1.5, false), "desktop at 1.5x");
            Equal(96f, WebRules.CanvasDpi(0, false), "unknown");
            Equal(160f, WebRules.CanvasDpi(double.NaN, true), "NaN");
        });

        Test("page commands", () =>
        {
            Equal(WebRules.Command.Save, WebRules.Parse("save", out var word), "save");
            Equal("save", word, "word");
            Equal(WebRules.Command.Save, WebRules.Parse("  SAVE now please\n", out word), "upper case, rest ignored");
            Equal("SAVE", word, "word kept as sent");
            Equal(WebRules.Command.FreezeSaves, WebRules.Parse("freeze-saves", out _), "freeze");
            Equal(WebRules.Command.State, WebRules.Parse("state\r\n", out _), "state");
            Equal(WebRules.Command.Pause, WebRules.Parse("pause", out _), "pause");
            Equal("{\"result\":\"menu\",\"reason\":\"\"}", WebRules.PausedJson("menu", null), "paused json");
            Equal(WebRules.Command.Unknown, WebRules.Parse("saves", out word), "saves");
            Equal("saves", word, "unknown word");
            Equal(WebRules.Command.Unknown, WebRules.Parse("", out _), "empty");
            Equal(WebRules.Command.Unknown, WebRules.Parse(null, out _), "null");
            Equal(WebRules.Command.Unknown, WebRules.Parse(new string('x', 5000), out word), "long");
            Check(word.Length <= 256, "long word cut");
        });

        Test("page messages", () =>
        {
            Equal("frozen", WebRules.Message("frozen", null), "bare");
            Equal("{\"where\":\"game\",\"day\":12,\"save_exists\":true,\"data_path\":\"/idbfs/ab\\\\c\\\"d\",\"saves_frozen\":false,\"touch\":true}",
                  WebRules.StateJson(true, 12, true, "/idbfs/ab\\c\"d", false, true), "state");
            Equal("state {\"where\":\"menu\",\"day\":-1,\"save_exists\":false,\"data_path\":\"\",\"saves_frozen\":true,\"touch\":false}",
                  WebRules.Message("state", WebRules.StateJson(false, -1, false, null, true, false)), "state message");
            Equal("{\"result\":\"written\",\"reason\":\"12 bytes\\nin 3 ms\",\"synced\":true,\"sync_error\":\"\"}",
                  WebRules.SavedJson("written", "12 bytes\nin 3 ms", true, null), "saved");
            Equal("{\"a\":1.5,\"b\":null,\"c\":\"\\u0001\"}",
                  new WebRules.Json().Add("a", 1.5).Add("b", double.NaN).Add("c", "\u0001").ToString(), "numbers and control characters");
        });
    }
}
