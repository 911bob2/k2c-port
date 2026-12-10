// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

namespace K2C.Mod.Automation
{
    /// <summary>
    /// One party on the automation channel (docs/port/automation.md): a test runner connected over
    /// TCP (<see cref="Server.Client"/>), or the runner the browser build dialled
    /// (<see cref="DialTransport"/>). Lines are protocol lines without the newline.
    /// </summary>
    public interface IAutomationClient
    {
        int Id { get; }
        bool Closed { get; }
        /// <summary>Set by the main thread once the client's first line held the token.</summary>
        bool Authenticated { get; set; }
        void Send(string line);
        void Close();
    }

    /// <summary>
    /// How lines reach the main thread and leave it: the loopback TCP listener (<see cref="Server"/>,
    /// desktop and Android) or the WebSocket the browser build opens to the runner
    /// (<see cref="DialTransport"/>). Polled once per frame by <see cref="Controller"/>.
    /// </summary>
    public interface IAutomationTransport
    {
        /// <summary>Next complete line from a client that is still connected.</summary>
        bool TryReceive(out IAutomationClient client, out string line);
        /// <summary>Sends a line to every authenticated client.</summary>
        void Broadcast(string line);
        void Stop();
    }
}
