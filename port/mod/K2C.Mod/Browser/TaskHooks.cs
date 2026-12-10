// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using System.Threading;
using System.Threading.Tasks;

namespace K2C.Mod.Browser
{
    /// <summary>
    /// Replacements for the game's calls of Task.Delay, Task.Run and Task.ContinueWith
    /// (redirect_call entries in port/mod/plan.d/web.json, every game assembly). Off the browser each
    /// one calls the real method with the same arguments, so behaviour there is unchanged. In the
    /// browser (one thread, no thread pool, no timers) they go to <see cref="Frame"/>, which the
    /// mod pumps once per frame (WebRuntime): delays complete when their time has passed, runs
    /// happen at once on the calling thread, continuations run on the main thread on the next
    /// frame. docs/port/patches.md, "Browser".
    /// </summary>
    public static class TaskHooks
    {
        /// <summary>The scheduler used in the browser.</summary>
        public static readonly FrameTasks Frame = new FrameTasks();

        // ---- Task.Delay ------------------------------------------------------------------------

        public static Task Delay(int millisecondsDelay) =>
            WebPage.IsWeb ? Frame.Delay(millisecondsDelay, CancellationToken.None) : Task.Delay(millisecondsDelay);

        public static Task DelayWithToken(int millisecondsDelay, CancellationToken cancellationToken) =>
            WebPage.IsWeb ? Frame.Delay(millisecondsDelay, cancellationToken) : Task.Delay(millisecondsDelay, cancellationToken);

        public static Task DelaySpan(TimeSpan delay) =>
            WebPage.IsWeb ? Frame.Delay(delay, CancellationToken.None) : Task.Delay(delay);

        public static Task DelaySpanWithToken(TimeSpan delay, CancellationToken cancellationToken) =>
            WebPage.IsWeb ? Frame.Delay(delay, cancellationToken) : Task.Delay(delay, cancellationToken);

        /// <summary>
        /// Task.Delay inside the save writer (Filer.DotNetAgent.SaveFileToDiskAsync), which pauses
        /// between 8 KiB chunks to spread disk writes over frames on desktop. In the browser the file
        /// is in memory and every pause would cost a frame, so the delay is already complete there
        /// and the whole write happens at once.
        /// </summary>
        public static Task SaveWriterDelay(int millisecondsDelay)
        {
            if (!WebPage.IsWeb) return Task.Delay(millisecondsDelay);
            if (millisecondsDelay < -1) throw new ArgumentOutOfRangeException(nameof(millisecondsDelay));
            return Task.CompletedTask;
        }

        // ---- Task.Run --------------------------------------------------------------------------

        public static Task Run(Action action) =>
            WebPage.IsWeb ? Frame.RunNow(action, CancellationToken.None) : Task.Run(action);

        public static Task RunWithToken(Action action, CancellationToken cancellationToken) =>
            WebPage.IsWeb ? Frame.RunNow(action, cancellationToken) : Task.Run(action, cancellationToken);

        // ---- Task.ContinueWith (instance methods: the task comes first) -------------------------

        public static Task ContinueWith(Task task, Action<Task> continuationAction) =>
            WebPage.IsWeb ? Frame.ContinueWith(task, continuationAction, CancellationToken.None) : task.ContinueWith(continuationAction);

        public static Task ContinueWithToken(Task task, Action<Task> continuationAction, CancellationToken cancellationToken) =>
            WebPage.IsWeb ? Frame.ContinueWith(task, continuationAction, cancellationToken) : task.ContinueWith(continuationAction, cancellationToken);
    }
}
