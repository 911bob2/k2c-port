// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

// The relay socket in a browser: no threads, no blocking. The page's WebSocket (an IPolledSocket)
// queues what happens; Pump(), called once per frame on the main thread, takes it into the
// client's inbox, sends what is queued and the application pings, and applies the connect and
// close deadlines. No Unity or game types: this file also compiles into the stand-alone tests
// under tests/unit/net, which drive it with a fake socket and a fake clock.

using System;
using System.Collections.Generic;
using System.Text;

namespace K2C.Mod.Net
{
    internal sealed class PolledRelayTransport : IRelayTransport
    {
        private enum Phase
        {
            /// <summary>Not started.</summary>
            Idle,
            /// <summary>Waiting for the socket's open event (deadline: ConnectTimeoutMs).</summary>
            Connecting,
            Open,
            /// <summary>Close sent, waiting for the close event (deadline: CloseTimeoutMs).</summary>
            Closing,
            /// <summary>The client has its Closed item; nothing more happens.</summary>
            Done,
        }

        // Transports that have not finished, closing ones included: PumpAll moves them on even
        // after the session has let go of its client.
        private static readonly List<PolledRelayTransport> Live = new List<PolledRelayTransport>();

        private readonly IPolledSocket _socket;
        private readonly Func<double> _now;
        private readonly Queue<RelayClient.Outgoing> _queue = new Queue<RelayClient.Outgoing>();
        private readonly byte[] _buffer = new byte[RelayClient.MaxBinaryMessage];
        private RelayClient _client;
        private Phase _phase = Phase.Idle;
        private double _connectDeadline, _closeDeadline, _nextPing;
        private string _error;
        private string _socketError;
        private bool _sendRefusedLogged;

        /// <param name="socket">The page's WebSocket (or a test fake), not opened yet.</param>
        /// <param name="nowSeconds">A clock in seconds that runs on while frames run (the game's real time).</param>
        public PolledRelayTransport(IPolledSocket socket, Func<double> nowSeconds)
        {
            _socket = socket ?? throw new ArgumentNullException(nameof(socket));
            _now = nowSeconds ?? throw new ArgumentNullException(nameof(nowSeconds));
        }

        /// <summary>Pumps every transport that has not finished.</summary>
        public static void PumpAll()
        {
            if (Live.Count == 0) return;
            foreach (var transport in Live.ToArray()) transport.Pump();
        }

        /// <summary>Transports not finished yet (for tests and diagnostics).</summary>
        public static int LiveCount => Live.Count;

        /// <summary>Idle, Connecting, Open, Closing or Done (for tests and diagnostics).</summary>
        public string PhaseName => _phase.ToString();

        /// <summary>Frames waiting to be sent.</summary>
        public int Queued => _queue.Count;

        public void Start(RelayClient client)
        {
            _client = client;
            _phase = Phase.Connecting;
            _connectDeadline = _now() + RelayClient.ConnectTimeoutMs / 1000.0;
            Live.Add(this);
            try
            {
                _socket.Open(client.Uri.AbsoluteUri, (int)RelayClient.MaxPendingBytes);
            }
            catch (Exception error)
            {
                _client.Log("relay: could not open a WebSocket to " + _client.Url + ": " + RelayClient.Flatten(error));
                Finish(_client.CloseRequested ? null : RelayProtocol.Errors.Unreachable, 0, null);
            }
        }

        public void Enqueue(RelayClient.Outgoing item)
        {
            if (_phase == Phase.Done) return;
            if (!item.Close && _phase == Phase.Open && _queue.Count == 0)
            {
                Send(item);                      // the browser queues it; nothing waits
                return;
            }
            _queue.Enqueue(item);
        }

        public void Close()
        {
            switch (_phase)
            {
                case Phase.Connecting:
                    // Before the socket opened there is nothing to close politely.
                    Finish(null, 0, null);
                    break;
                case Phase.Open:
                    Flush();                     // what was queued before the close, then the close
                    break;
            }
        }

        public void Pump()
        {
            if (_phase == Phase.Idle || _phase == Phase.Done) return;
            var now = _now();
            try
            {
                Drain(now);
            }
            catch (RelayClient.ProtocolViolation violation)
            {
                if (!_client.CloseRequested)
                {
                    _error = RelayProtocol.Errors.Protocol;
                    _client.Log("relay: closing the connection: " + violation.Message);
                }
                Finish(_error, 0, null);
                return;
            }
            catch (Exception failure)
            {
                if (!_client.CloseRequested)
                {
                    _error = _error ?? RelayProtocol.Errors.ConnectionLost;
                    _client.Log("relay: connection lost: " + RelayClient.Flatten(failure));
                }
                Finish(_error, 0, null);
                return;
            }
            if (_phase == Phase.Done) return;

            if (_phase == Phase.Connecting && now >= _connectDeadline)
            {
                _client.Log("relay: could not connect to " + _client.Url + ": no answer within " + RelayClient.ConnectTimeoutMs / 1000 + " s");
                Finish(_client.CloseRequested ? null : RelayProtocol.Errors.Timeout, 0, null);
                return;
            }
            if (_phase == Phase.Closing && now >= _closeDeadline)
            {
                // As the threaded watchdog: a relay that never answers the close is dropped.
                _client.Log("relay: no answer to the close within " + RelayClient.CloseTimeoutMs / 1000 + " s; socket dropped");
                Finish(_error, 0, null);
                return;
            }
            if (_phase == Phase.Open)
            {
                Flush();
                if (_phase == Phase.Open && now >= _nextPing)
                {
                    _nextPing = now + RelayClient.PingIntervalMs / 1000.0;
                    Send(new RelayClient.Outgoing { Text = _client.NextPingFrame() });
                }
            }
        }

        // Takes every queued event of the socket, in order.
        private void Drain(double now)
        {
            while (_phase != Phase.Done)
            {
                var kind = _socket.NextKind();
                if (kind == PolledEvent.None) return;
                if (kind < 0)
                {
                    // Gone without a close event: cannot happen with the page's library; be safe.
                    if (!_client.CloseRequested) _client.Log("relay: the socket disappeared");
                    Finish(_client.CloseRequested ? null : _error ?? RelayProtocol.Errors.ConnectionLost, 0, null);
                    return;
                }
                switch (kind)
                {
                    case PolledEvent.Open:
                        _socket.Skip();
                        if (_phase != Phase.Connecting) break;
                        _phase = Phase.Open;
                        _nextPing = now + RelayClient.PingIntervalMs / 1000.0;
                        _client.Log("relay: connected to " + _client.Url);
                        _client.MarkOpen();      // the first frame goes out now
                        break;
                    case PolledEvent.Text:
                    case PolledEvent.Binary:
                    {
                        var text = kind == PolledEvent.Text;
                        var length = _socket.NextLength();
                        if (length > (text ? RelayProtocol.MaxTextFrame : RelayClient.MaxBinaryMessage))
                        {
                            _socket.Skip();
                            throw new RelayClient.ProtocolViolation((text ? "text" : "binary") + " frame larger than the relay protocol allows");
                        }
                        var taken = _socket.Take(_buffer);
                        if (taken < 0)
                        {
                            _socket.Skip();
                            throw new RelayClient.ProtocolViolation("a message of " + length + " bytes could not be read (" + taken + ")");
                        }
                        if (text) _client.ReceivedText(_buffer, taken);
                        else _client.ReceivedBinary(_buffer, taken);
                        break;
                    }
                    case PolledEvent.Error:
                        // The browser says nothing more; the close event that follows ends it.
                        _socketError = TakeText();
                        break;
                    case PolledEvent.Overflow:
                    {
                        var message = TakeText();
                        if (!_client.CloseRequested)
                        {
                            _error = RelayProtocol.Errors.Protocol;
                            _client.Log("relay: closing the connection: " + message);
                        }
                        break;
                    }
                    case PolledEvent.Close:
                    {
                        var code = _socket.NextCode();
                        var reason = TakeText();
                        OnClosed(code, reason);
                        return;
                    }
                    default:
                        _socket.Skip();
                        _client.Log("relay: unknown socket event " + kind + " skipped");
                        break;
                }
            }
        }

        private void OnClosed(int code, string reason)
        {
            var error = _error;
            if (_phase == Phase.Connecting)
            {
                if (!_client.CloseRequested)
                {
                    error = error ?? RelayProtocol.Errors.Unreachable;
                    // A browser does not tell why (refused, no such host, a refused Origin, TLS,
                    // ws:// from an https page all look the same).
                    _client.Log("relay: could not connect to " + _client.Url + ": " + (_socketError ?? "closed") +
                                " (close " + code + (string.IsNullOrEmpty(reason) ? "" : " " + reason) +
                                "; the browser gives no reason: check the address, that the relay allows this page's origin, and wss:// for an https page)");
                }
                Finish(_client.CloseRequested ? null : error, 0, null);
                return;
            }
            var abnormal = code == 1006;
            if (error == null && !_client.CloseRequested)
            {
                error = RelayProtocol.MapClose(code, reason);
                _client.Log(abnormal ? "relay: connection lost (no close frame)" : "relay: closed by the relay: " + code + " " + reason);
            }
            Finish(error, abnormal ? 0 : code, abnormal ? null : reason);
        }

        private string TakeText()
        {
            var length = _socket.NextLength();
            if (length > _buffer.Length)
            {
                _socket.Skip();
                return "(" + length + " bytes)";
            }
            var taken = _socket.Take(_buffer);
            if (taken < 0)
            {
                _socket.Skip();
                return "";
            }
            return Encoding.UTF8.GetString(_buffer, 0, taken);
        }

        // Sends queued frames in order; the close request, when reached, starts the close.
        private void Flush()
        {
            while (_phase == Phase.Open && _queue.Count > 0)
            {
                var item = _queue.Dequeue();
                if (item.Close)
                {
                    _queue.Clear();
                    _phase = Phase.Closing;
                    _closeDeadline = _now() + RelayClient.CloseTimeoutMs / 1000.0;
                    if (!_socket.Close(1000, "bye"))
                        _client.Log("relay: the socket was already closing");
                    return;
                }
                Send(item);
            }
        }

        private bool Send(RelayClient.Outgoing item)
        {
            bool sent;
            int bytes;
            if (item.Binary != null)
            {
                bytes = item.Binary.Length;
                sent = _socket.SendBinary(item.Binary);
            }
            else
            {
                bytes = Encoding.UTF8.GetByteCount(item.Text);
                sent = _socket.SendText(item.Text);
            }
            if (sent)
            {
                _client.CountSent(bytes);
                return true;
            }
            // The socket is closing under us; its close event ends the session.
            if (!_sendRefusedLogged && !_client.CloseRequested)
            {
                _sendRefusedLogged = true;
                _client.Log("relay: send refused, socket state " + _socket.State);
            }
            return false;
        }

        private void Finish(string error, int closeCode, string closeReason)
        {
            if (_phase == Phase.Done) return;
            _phase = Phase.Done;
            Live.Remove(this);
            _queue.Clear();
            _client.MarkDown();
            try
            {
                _socket.Free();                  // a no-op once the close event was taken
            }
            catch (Exception failure)
            {
                _client.Log("relay: freeing the socket failed: " + failure.Message);
            }
            _client.MarkClosed(error, closeCode, closeReason);
        }
    }
}
