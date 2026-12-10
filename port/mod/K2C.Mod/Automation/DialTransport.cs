// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using System.Text;
using K2C.Mod.Net;

namespace K2C.Mod.Automation
{
    /// <summary>
    /// The automation channel of the browser build (docs/port/automation.md, "In a browser"). A page
    /// cannot listen, so the game dials the test runner: a WebSocket to
    /// ws://127.0.0.1:&lt;port&gt;/k2c-automation, loopback only (a phone reaches the runner through
    /// adb reverse). One text message is one protocol line without the newline. The runner sends
    /// the token line first, as a TCP client does, and the same limits apply to a party that has
    /// not shown the token: one short first line, sent within <see cref="FirstLineSeconds"/>;
    /// nothing after it is read until the main thread has decided about the token.
    ///
    /// Dialling: at once, then about once a second while nobody answers, for up to
    /// <see cref="RoundSeconds"/>; a new round each time an established connection ends, for as
    /// long as the page lives. One connection at a time.
    ///
    /// Single-threaded: everything happens inside <see cref="TryReceive"/> (the controller calls it
    /// every frame), <see cref="Broadcast"/>, a client's Send and Close, and <see cref="Stop"/>.
    /// No Unity or game types (unit tested in tests/unit/automation with a fake socket).
    /// </summary>
    public sealed class DialTransport : IAutomationTransport
    {
        public const string Path = "/k2c-automation";
        public const double RetrySeconds = 1.0;
        public const double RoundSeconds = 30.0;
        /// <summary>An attempt still connecting after this long is dropped and counts as failed.</summary>
        public const double ConnectSeconds = 5.0;
        /// <summary>After the game closes a connection, how long the runner may take to answer the close.</summary>
        public const double CloseSeconds = 3.0;
        /// <summary>Bytes the page may hold for the game between two frames (several long lines).</summary>
        public const int MaxQueuedBytes = 4 * 1024 * 1024;

        private enum Phase { Waiting, Connecting, Open, Closing, GaveUp, Stopped }

        private sealed class DialClient : IAutomationClient
        {
            private readonly DialTransport _owner;
            private bool _authenticated;

            public DialClient(DialTransport owner, int id)
            {
                _owner = owner;
                Id = id;
            }

            public int Id { get; }
            public bool Closed { get; private set; }

            public bool Authenticated
            {
                get => _authenticated;
                set => _authenticated = value && !Closed;
            }

            /// <summary>The token line was handed to the main thread, which has not decided yet.</summary>
            public bool FirstLineGiven;

            public void Send(string line)
            {
                if (Closed) return;
                if (!_owner.SendLine(this, line)) Close();
            }

            public void Close()
            {
                if (Closed) return;
                Closed = true;
                _owner.ClientClosed(this);
            }

            public void MarkClosed() => Closed = true;
        }

        private readonly int _port;
        private readonly Func<IPolledSocket> _newSocket;
        private readonly Func<double> _now;
        private readonly Action<string> _log;
        private readonly double _firstLineSeconds;
        private readonly byte[] _buffer = new byte[Server.MaxLineBytes + 1];
        private IPolledSocket _socket;
        private DialClient _client;
        private Phase _phase = Phase.Waiting;
        private double _roundStart, _nextDial, _deadline, _openedAt;
        private int _attempts, _nextId;
        private string _socketError;

        /// <param name="port">The runner's loopback port.</param>
        /// <param name="newSocket">Makes a socket that is not opened yet (the page's WebSocket, or a test fake).</param>
        /// <param name="nowSeconds">A monotonic clock in seconds.</param>
        /// <param name="log">Where progress and refusals are reported.</param>
        /// <param name="firstLineSeconds">How long a connection may stay without sending its token line.</param>
        public DialTransport(int port, Func<IPolledSocket> newSocket, Func<double> nowSeconds, Action<string> log = null,
                             double firstLineSeconds = 10.0)
        {
            if (port <= 0 || port > 65535) throw new ArgumentOutOfRangeException(nameof(port));
            _port = port;
            _newSocket = newSocket ?? throw new ArgumentNullException(nameof(newSocket));
            _now = nowSeconds ?? throw new ArgumentNullException(nameof(nowSeconds));
            _log = log ?? (_ => { });
            _firstLineSeconds = firstLineSeconds;
            _roundStart = _nextDial = _now();
        }

        /// <summary>The address dialled: always the loopback interface.</summary>
        public string Url => "ws://127.0.0.1:" + _port + Path;

        /// <summary>Connections closed because of the limits for a party without the token.</summary>
        public int Refused { get; private set; }

        /// <summary>Connections opened so far.</summary>
        public int Connections => _nextId;

        /// <summary>Waiting, Connecting, Open, Closing, GaveUp or Stopped (for tests and logs).</summary>
        public string PhaseName => _phase.ToString();

        public bool TryReceive(out IAutomationClient client, out string line)
        {
            client = null;
            line = null;
            if (_phase == Phase.Stopped) return false;
            var now = _now();
            if (_phase == Phase.Waiting && now >= _nextDial) Dial(now);
            if (_phase == Phase.Connecting || _phase == Phase.Open || _phase == Phase.Closing)
            {
                line = Drain(now);
                if (line != null)
                {
                    client = _client;
                    return true;
                }
            }
            Deadlines(now);
            if (_phase == Phase.Waiting && now >= _nextDial) Dial(now);   // a connection that just ended
            return false;
        }

        public void Broadcast(string line)
        {
            var client = _client;
            if (client != null && client.Authenticated && !client.Closed) client.Send(line);
        }

        public void Stop()
        {
            if (_phase == Phase.Stopped) return;
            _phase = Phase.Stopped;
            _client?.MarkClosed();
            if (_socket != null)
            {
                _socket.Close(1000, "stopped");
                _socket.Free();
                _socket = null;
            }
            _log("automation: stopped; no more dialling");
        }

        // ---- internals ------------------------------------------------------------------------

        private void Dial(double now)
        {
            _attempts++;
            _socketError = null;
            try
            {
                _socket = _newSocket();
                _socket.Open(Url, MaxQueuedBytes);
            }
            catch (Exception error)
            {
                _log("automation: cannot open a WebSocket: " + error.Message);
                _socket = null;
                _phase = Phase.GaveUp;
                return;
            }
            _phase = Phase.Connecting;
            _deadline = now + ConnectSeconds;
            if (_attempts == 1) _log("automation: dialling " + Url);
        }

        // Takes socket events until a line for the main thread turns up (returned) or none is left.
        private string Drain(double now)
        {
            while (_socket != null)
            {
                var kind = _socket.NextKind();
                if (kind == PolledEvent.None) return null;
                if (kind < 0)
                {
                    Ended(now, 1006, "socket gone");
                    return null;
                }
                switch (kind)
                {
                    case PolledEvent.Open:
                        _socket.Skip();
                        if (_phase != Phase.Connecting) break;
                        _phase = Phase.Open;
                        _openedAt = now;
                        _attempts = 0;
                        _client = new DialClient(this, ++_nextId);
                        _log("automation: connected to the runner at " + Url + " (connection " + _client.Id + ")");
                        break;
                    case PolledEvent.Text:
                    case PolledEvent.Binary:
                    {
                        var client = _client;
                        if (client == null || client.Closed || _phase != Phase.Open)
                        {
                            _socket.Skip();
                            break;
                        }
                        // Nothing more is taken until the main thread has decided about the token.
                        if (!client.Authenticated && client.FirstLineGiven) return null;
                        var limit = client.Authenticated ? Server.MaxLineBytes : Server.MaxFirstLineBytes;
                        var length = _socket.NextLength();
                        if (length > limit)
                        {
                            _socket.Skip();
                            if (!client.Authenticated) Refused++;
                            _log("automation: a line of " + length + " bytes is over the limit of " + limit + "; connection closed");
                            client.Close();
                            return null;
                        }
                        var taken = _socket.Take(_buffer);
                        if (taken < 0)
                        {
                            _socket.Skip();
                            break;
                        }
                        var line = Encoding.UTF8.GetString(_buffer, 0, taken).TrimEnd('\r', '\n');
                        if (line.Length == 0) break;
                        if (!client.Authenticated) client.FirstLineGiven = true;
                        return line;
                    }
                    case PolledEvent.Error:
                        _socketError = TakeText();
                        break;
                    case PolledEvent.Overflow:
                        _log("automation: " + TakeText() + "; connection closed");
                        _client?.Close();
                        break;
                    case PolledEvent.Close:
                    {
                        var code = _socket.NextCode();
                        var reason = TakeText();
                        Ended(now, code, reason);
                        return null;
                    }
                    default:
                        _socket.Skip();
                        break;
                }
            }
            return null;
        }

        private void Deadlines(double now)
        {
            switch (_phase)
            {
                case Phase.Connecting:
                    if (now >= _deadline)
                    {
                        _socketError = "no answer within " + ConnectSeconds + " s";
                        Ended(now, 1006, null);
                    }
                    break;
                case Phase.Open:
                {
                    var client = _client;
                    if (client != null && !client.Authenticated && !client.FirstLineGiven && !client.Closed &&
                        now - _openedAt >= _firstLineSeconds)
                    {
                        Refused++;
                        _log("automation: no token line within " + _firstLineSeconds + " s; connection closed");
                        client.Close();
                    }
                    break;
                }
                case Phase.Closing:
                    if (now >= _deadline) Ended(now, 1006, "no answer to the close");
                    break;
            }
        }

        // The current socket is finished (closed, failed or dropped): forget it and plan the next dial.
        private void Ended(double now, int code, string reason)
        {
            var wasOpen = _phase == Phase.Open || _phase == Phase.Closing;
            _client?.MarkClosed();
            _client = null;
            if (_socket != null)
            {
                _socket.Free();
                _socket = null;
            }
            if (wasOpen)
            {
                _log("automation: connection ended (" + code + (string.IsNullOrEmpty(reason) ? "" : " " + reason) + "); dialling again");
                _roundStart = now;
                _attempts = 0;
                _nextDial = now;
                _phase = Phase.Waiting;
                return;
            }
            if (now - _roundStart >= RoundSeconds)
            {
                _phase = Phase.GaveUp;
                _log("automation: nobody answered at " + Url + " within " + RoundSeconds + " s (" + _attempts + " attempts; last: " +
                     (_socketError ?? "closed " + code) + "); giving up");
                return;
            }
            if (_attempts == 1)
                _log("automation: the runner is not there yet (" + (_socketError ?? "closed " + code) + "); trying again every " +
                     RetrySeconds + " s for up to " + RoundSeconds + " s");
            _phase = Phase.Waiting;
            _nextDial = Math.Max(now, _nextDial + RetrySeconds);
        }

        private string TakeText()
        {
            var length = _socket.NextLength();
            if (length < 0 || length > _buffer.Length)
            {
                _socket.Skip();
                return length < 0 ? "" : "(" + length + " bytes)";
            }
            var taken = _socket.Take(_buffer);
            if (taken < 0)
            {
                _socket.Skip();
                return "";
            }
            return Encoding.UTF8.GetString(_buffer, 0, taken);
        }

        private bool SendLine(DialClient client, string line)
        {
            if (client != _client || _phase != Phase.Open || _socket == null) return false;
            return _socket.SendText(line ?? "");
        }

        private void ClientClosed(DialClient client)
        {
            if (client != _client || _socket == null || _phase != Phase.Open) return;
            _socket.Close(1000, "closed by the game");
            _phase = Phase.Closing;
            _deadline = _now() + CloseSeconds;
        }
    }
}
