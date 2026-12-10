// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Threading;
using System.Threading.Tasks;

namespace K2C.Mod.Browser
{
    /// <summary>
    /// Task.Delay, Task.Run and Task.ContinueWith for a runtime with one thread and no timers (the
    /// browser): a delay is a task that <see cref="Pump"/> completes once its time has passed, a
    /// run is the delegate called at once on the caller's thread, and a continuation is queued and
    /// called by the next <see cref="Pump"/> once its antecedent has finished. The owner calls
    /// <see cref="Pump"/> once per frame on the main thread. Free of Unity types (unit tested in
    /// tests/unit/web).
    /// </summary>
    public sealed class FrameTasks
    {
        private sealed class Delayed
        {
            public double Due;
            public TaskCompletionSource<bool> Source;
            public CancellationTokenRegistration Registration;
        }

        private sealed class Continuation
        {
            public Task Antecedent;
            public Action<Task> Action;
            public CancellationToken Token;
            public TaskCompletionSource<bool> Source;
        }

        private readonly Func<double> _nowMs;
        private readonly List<Delayed> _delays = new List<Delayed>();
        private readonly List<Continuation> _continuations = new List<Continuation>();
        private readonly object _gate = new object();

        /// <summary>Called with every exception thrown by a run or a continuation (the task faults as well).</summary>
        public Action<string, Exception> OnError;

        /// <summary>Delays created, delays completed, continuations run, runs done (for logs and tests).</summary>
        public long DelaysCreated, DelaysCompleted, ContinuationsRun, RunsDone;

        /// <param name="nowMs">A monotonic clock in milliseconds; null: a stopwatch.</param>
        public FrameTasks(Func<double> nowMs = null)
        {
            if (nowMs == null)
            {
                var watch = Stopwatch.StartNew();
                nowMs = () => watch.Elapsed.TotalMilliseconds;
            }
            _nowMs = nowMs;
        }

        public int PendingDelays
        {
            get { lock (_gate) return _delays.Count; }
        }

        public int PendingContinuations
        {
            get { lock (_gate) return _continuations.Count; }
        }

        /// <summary>Task.Delay(milliseconds, token) with the same argument rules.</summary>
        public Task Delay(int milliseconds, CancellationToken token)
        {
            if (milliseconds < -1) throw new ArgumentOutOfRangeException(nameof(milliseconds), "The value needs to be either -1 (signifying an infinite timeout), 0 or a positive integer.");
            if (token.IsCancellationRequested) return Task.FromCanceled(token);
            if (milliseconds == 0) return Task.CompletedTask;
            var entry = new Delayed
            {
                Due = milliseconds == Timeout.Infinite ? double.PositiveInfinity : _nowMs() + milliseconds,
                Source = new TaskCompletionSource<bool>(),
            };
            lock (_gate)
            {
                _delays.Add(entry);
                DelaysCreated++;
            }
            if (token.CanBeCanceled)
            {
                entry.Registration = token.Register(() =>
                {
                    lock (_gate) _delays.Remove(entry);
                    entry.Source.TrySetCanceled(token);
                });
            }
            return entry.Source.Task;
        }

        /// <summary>Task.Delay(TimeSpan, token) with the same argument rules.</summary>
        public Task Delay(TimeSpan delay, CancellationToken token)
        {
            var total = (long)delay.TotalMilliseconds;
            if (total < -1 || total > int.MaxValue) throw new ArgumentOutOfRangeException(nameof(delay));
            return Delay((int)total, token);
        }

        /// <summary>
        /// Task.Run(action, token) without a thread: the action runs now, on the caller's thread.
        /// The task is cancelled when the token already was, or when the action throws
        /// OperationCanceledException for that token; faulted on any other exception.
        /// </summary>
        public Task RunNow(Action action, CancellationToken token)
        {
            if (action == null) throw new ArgumentNullException(nameof(action));
            if (token.IsCancellationRequested) return Task.FromCanceled(token);
            RunsDone++;
            try
            {
                action();
                return Task.CompletedTask;
            }
            catch (OperationCanceledException error) when (error.CancellationToken == token && token.IsCancellationRequested)
            {
                return Task.FromCanceled(token);
            }
            catch (Exception error)
            {
                OnError?.Invoke("Task.Run", error);
                return Task.FromException(error);
            }
        }

        /// <summary>
        /// antecedent.ContinueWith(action, token): the action is called by a later
        /// <see cref="Pump"/> once the antecedent has finished, never inside this call. Cancelling
        /// the token before then cancels the continuation, which then never runs (as with the
        /// default options of the real method).
        /// </summary>
        public Task ContinueWith(Task antecedent, Action<Task> action, CancellationToken token)
        {
            if (antecedent == null) throw new NullReferenceException();
            if (action == null) throw new ArgumentNullException("continuationAction");
            if (token.IsCancellationRequested) return Task.FromCanceled(token);
            var entry = new Continuation { Antecedent = antecedent, Action = action, Token = token, Source = new TaskCompletionSource<bool>() };
            lock (_gate) _continuations.Add(entry);
            return entry.Source.Task;
        }

        /// <summary>
        /// Completes the delays whose time has come and runs the continuations whose antecedent
        /// has finished (those queued during this call wait for the next one). Returns the number
        /// of delays completed plus continuations run.
        /// </summary>
        public int Pump()
        {
            var now = _nowMs();
            var due = new List<Delayed>();
            var ready = new List<Continuation>();
            lock (_gate)
            {
                for (var i = _delays.Count - 1; i >= 0; i--)
                {
                    if (_delays[i].Due > now) continue;
                    due.Add(_delays[i]);
                    _delays.RemoveAt(i);
                }
                for (var i = 0; i < _continuations.Count; i++)
                {
                    var entry = _continuations[i];
                    if (!entry.Antecedent.IsCompleted && !entry.Token.IsCancellationRequested) continue;
                    ready.Add(entry);
                    _continuations.RemoveAt(i);
                    i--;
                }
            }
            // Earliest first, as timers would fire.
            due.Sort((a, b) => a.Due.CompareTo(b.Due));
            foreach (var entry in due)
            {
                entry.Registration.Dispose();
                DelaysCompleted++;
                // Continuations awaiting the delay run inside this call (on this thread).
                entry.Source.TrySetResult(true);
            }
            foreach (var entry in ready) Run(entry);
            return due.Count + ready.Count;
        }

        private void Run(Continuation entry)
        {
            if (entry.Token.IsCancellationRequested)
            {
                entry.Source.TrySetCanceled(entry.Token);
                return;
            }
            ContinuationsRun++;
            try
            {
                entry.Action(entry.Antecedent);
                entry.Source.TrySetResult(true);
            }
            catch (OperationCanceledException error) when (error.CancellationToken == entry.Token && entry.Token.IsCancellationRequested)
            {
                entry.Source.TrySetCanceled(entry.Token);
            }
            catch (Exception error)
            {
                OnError?.Invoke("ContinueWith", error);
                entry.Source.TrySetException(error);
            }
        }
    }
}
