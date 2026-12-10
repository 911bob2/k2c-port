// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

// The relay socket on desktop and Android: System.Net.WebSockets.ClientWebSocket with one
// background thread receiving and one sending (the only writer). No Unity or game types: this
// file also compiles into the stand-alone tests under tests/unit/net.

using System;
using System.Collections.Concurrent;
using System.Net.WebSockets;
using System.Text;
using System.Threading;

namespace K2C.Mod.Net
{
    internal sealed class ThreadedRelayTransport : IRelayTransport
    {
        private readonly BlockingCollection<RelayClient.Outgoing> _outbox = new BlockingCollection<RelayClient.Outgoing>();
        private RelayClient _client;
        private ClientWebSocket _socket;
        private Thread _sender;

        public void Start(RelayClient client)
        {
            _client = client;
            new Thread(ReceiveLoop) { IsBackground = true, Name = "K2C relay receive" }.Start();
        }

        public void Pump() { }

        public void Enqueue(RelayClient.Outgoing item)
        {
            try
            {
                _outbox.Add(item);
            }
            catch (InvalidOperationException)
            {
                // sender already finished
            }
        }

        public void Close()
        {
            // Watchdog: a relay that never answers the close must not keep the threads alive.
            var watchdog = new Thread(() =>
            {
                Thread.Sleep(RelayClient.CloseTimeoutMs);
                if (!_client.Closed)
                {
                    try { _socket?.Abort(); } catch (Exception) { }
                }
            }) { IsBackground = true, Name = "K2C relay close watchdog" };
            watchdog.Start();
            // Before the socket opened there is nothing to close politely.
            var socket = _socket;
            if (!_client.IsOpenFlag && socket != null)
            {
                try { socket.Abort(); } catch (Exception) { }
            }
        }

        // ---- receive side ---------------------------------------------------------------------

        private void ReceiveLoop()
        {
            string error = null;
            int closeCode = 0;
            string closeReason = null;
            var socket = new ClientWebSocket();
            _socket = socket;
            try
            {
                // Never through an HTTP proxy: the rig points proxy variables at a dead port, and a
                // relay is reached directly in every supported setup.
                socket.Options.Proxy = null;
                using (var timeout = new CancellationTokenSource(RelayClient.ConnectTimeoutMs))
                    socket.ConnectAsync(_client.Uri, timeout.Token).GetAwaiter().GetResult();
            }
            catch (Exception connectError)
            {
                var status = RelayProtocol.FindHttpStatus(RelayClient.Flatten(connectError));
                error = _client.CloseRequested ? null : status != 0 ? RelayProtocol.MapHttpStatus(status) :
                    connectError is OperationCanceledException ? RelayProtocol.Errors.Timeout : RelayProtocol.Errors.Unreachable;
                _client.Log("relay: could not connect to " + _client.Url + ": " + RelayClient.Flatten(connectError));
                Finish(socket, error, 0, null);
                return;
            }

            _client.MarkOpen();                 // the first frame is queued before anything else
            _sender = new Thread(SendLoop) { IsBackground = true, Name = "K2C relay send" };
            _sender.Start();

            var buffer = new byte[RelayClient.MaxBinaryMessage];
            var message = new byte[RelayClient.MaxBinaryMessage];
            try
            {
                while (true)
                {
                    var length = 0;
                    WebSocketReceiveResult result;
                    do
                    {
                        result = socket.ReceiveAsync(new ArraySegment<byte>(buffer), CancellationToken.None).GetAwaiter().GetResult();
                        if (result.MessageType == WebSocketMessageType.Close) break;
                        var limit = result.MessageType == WebSocketMessageType.Text ? RelayProtocol.MaxTextFrame : message.Length;
                        if (length + result.Count > limit)
                            throw new RelayClient.ProtocolViolation((result.MessageType == WebSocketMessageType.Text ? "text" : "binary") +
                                                                    " frame larger than the relay protocol allows");
                        Buffer.BlockCopy(buffer, 0, message, length, result.Count);
                        length += result.Count;
                    } while (!result.EndOfMessage);

                    if (result.MessageType == WebSocketMessageType.Close)
                    {
                        closeCode = (int)(socket.CloseStatus ?? 0);
                        closeReason = socket.CloseStatusDescription;
                        // Answer the close handshake (through the sender, the only writer).
                        Enqueue(new RelayClient.Outgoing { Close = true });
                        break;
                    }
                    if (result.MessageType == WebSocketMessageType.Text)
                        _client.ReceivedText(message, length);
                    else
                        _client.ReceivedBinary(message, length);
                }
            }
            catch (RelayClient.ProtocolViolation violation)
            {
                if (!_client.CloseRequested)
                {
                    error = RelayProtocol.Errors.Protocol;
                    _client.Log("relay: closing the connection: " + violation.Message);
                }
            }
            catch (Exception receiveError)
            {
                if (!_client.CloseRequested)
                {
                    error = RelayProtocol.Errors.ConnectionLost;
                    _client.Log("relay: connection lost: " + RelayClient.Flatten(receiveError));
                }
            }
            if (error == null && !_client.CloseRequested)
                error = RelayProtocol.MapClose(closeCode, closeReason);
            Finish(socket, error, closeCode, closeReason);
        }

        private void Finish(ClientWebSocket socket, string error, int closeCode, string closeReason)
        {
            _client.MarkDown();
            _outbox.CompleteAdding();
            var sender = _sender;
            if (sender != null && !sender.Join(3000))
            {
                try { socket.Abort(); } catch (Exception) { }
                sender.Join(1000);
            }
            try { socket.Dispose(); } catch (Exception) { }
            _client.MarkClosed(error, closeCode, closeReason);
        }

        // ---- send side ------------------------------------------------------------------------

        private void SendLoop()
        {
            var socket = _socket;
            var clock = System.Diagnostics.Stopwatch.StartNew();
            var nextPing = clock.ElapsedMilliseconds + RelayClient.PingIntervalMs;
            try
            {
                while (true)
                {
                    var wait = (int)Math.Max(1, nextPing - clock.ElapsedMilliseconds);
                    if (_outbox.TryTake(out var item, wait))
                    {
                        if (item.Close)
                        {
                            CloseSocket(socket);
                            return;
                        }
                        if (item.Binary != null)
                        {
                            socket.SendAsync(new ArraySegment<byte>(item.Binary), WebSocketMessageType.Binary, true, CancellationToken.None)
                                .GetAwaiter().GetResult();
                            _client.CountSent(item.Binary.Length);
                        }
                        else
                        {
                            var bytes = Encoding.UTF8.GetBytes(item.Text);
                            socket.SendAsync(new ArraySegment<byte>(bytes), WebSocketMessageType.Text, true, CancellationToken.None)
                                .GetAwaiter().GetResult();
                            _client.CountSent(bytes.Length);
                        }
                    }
                    else if (_outbox.IsCompleted)
                    {
                        return;
                    }
                    if (clock.ElapsedMilliseconds >= nextPing)
                    {
                        nextPing = clock.ElapsedMilliseconds + RelayClient.PingIntervalMs;
                        var ping = Encoding.UTF8.GetBytes(_client.NextPingFrame());
                        socket.SendAsync(new ArraySegment<byte>(ping), WebSocketMessageType.Text, true, CancellationToken.None)
                            .GetAwaiter().GetResult();
                        _client.CountSent(ping.Length);
                    }
                }
            }
            catch (Exception error)
            {
                if (!_client.CloseRequested) _client.Log("relay: send failed: " + RelayClient.Flatten(error));
                try { socket.Abort(); } catch (Exception) { }
            }
        }

        private static void CloseSocket(ClientWebSocket socket)
        {
            try
            {
                using (var timeout = new CancellationTokenSource(3000))
                {
                    if (socket.State == WebSocketState.Open)
                        socket.CloseOutputAsync(WebSocketCloseStatus.NormalClosure, "bye", timeout.Token).GetAwaiter().GetResult();
                    else if (socket.State == WebSocketState.CloseReceived)
                        socket.CloseOutputAsync(WebSocketCloseStatus.NormalClosure, "", timeout.Token).GetAwaiter().GetResult();
                }
            }
            catch (Exception)
            {
                try { socket.Abort(); } catch (Exception) { }
            }
        }
    }
}
