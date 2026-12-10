// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Text;
using System.Threading;

namespace K2C.Mod.Automation
{
    /// <summary>
    /// The socket side of the automation channel: a loopback TCP listener, one background reader
    /// thread per client, newline-delimited UTF-8 lines. It never touches the game; complete lines
    /// are queued for the main thread, which also decides about authentication.
    ///
    /// Anything on the machine can connect to a loopback port, so a client that has not shown the
    /// token yet gets little: one short line (its token), a deadline for sending it, and a place
    /// among a few waiting clients. Nothing else it sends is read until the main thread has
    /// accepted the token.
    /// </summary>
    public sealed class Server : IAutomationTransport
    {
        public const int MaxLineBytes = 64 * 1024;

        /// <summary>The first line carries only the token.</summary>
        public const int MaxFirstLineBytes = 1024;

        /// <summary>Clients connected at once, accepted or not; one more is turned away.</summary>
        public const int MaxClients = 16;

        /// <summary>Clients not accepted yet; one more pushes out the one waiting longest.</summary>
        public const int MaxWaiting = 4;

        /// <summary>A write that a client does not take within this time closes it (the game's main thread writes).</summary>
        public const int SendTimeoutMs = 5000;

        public sealed class Client : IAutomationClient
        {
            private readonly TcpClient _tcp;
            private readonly Stream _stream;
            private readonly object _writeLock = new object();
            private readonly ManualResetEventSlim _decided = new ManualResetEventSlim(false);
            private readonly long _connected = Stopwatch.GetTimestamp();
            private volatile bool _closed;
            private volatile bool _authenticated;
            private volatile bool _firstLineQueued;

            public int Id { get; }

            internal Client(int id, TcpClient tcp)
            {
                Id = id;
                _tcp = tcp;
                _tcp.NoDelay = true;
                _tcp.SendTimeout = SendTimeoutMs;
                _stream = tcp.GetStream();
            }

            public bool Closed => _closed;

            /// <summary>Set by the main thread once the client's first line held the token.</summary>
            public bool Authenticated
            {
                get => _authenticated;
                set
                {
                    _authenticated = value;
                    if (value) _decided.Set();
                }
            }

            /// <summary>True while the client has connected but not sent its first line.</summary>
            internal bool Silent => !_authenticated && !_firstLineQueued;

            internal double AgeSeconds => (Stopwatch.GetTimestamp() - _connected) / (double)Stopwatch.Frequency;

            public void Send(string line)
            {
                if (_closed) return;
                var bytes = Encoding.UTF8.GetBytes(line + "\n");
                try
                {
                    lock (_writeLock) _stream.Write(bytes, 0, bytes.Length);
                }
                catch (Exception)
                {
                    Close();
                }
            }

            public void Close()
            {
                if (_closed) return;
                _closed = true;
                _decided.Set();
                try { _tcp.Close(); } catch (Exception) { }
            }

            internal void ReadLoop(ConcurrentQueue<KeyValuePair<Client, string>> inbox)
            {
                var buffer = new byte[4096];
                var line = new MemoryStream();
                try
                {
                    while (!_closed)
                    {
                        var read = _stream.Read(buffer, 0, buffer.Length);
                        if (read <= 0) break;
                        for (var i = 0; i < read && !_closed; i++)
                        {
                            if (buffer[i] == (byte)'\n')
                            {
                                var text = Encoding.UTF8.GetString(line.GetBuffer(), 0, (int)line.Length).TrimEnd('\r');
                                line.SetLength(0);
                                if (text.Length == 0) continue;
                                if (_authenticated)
                                {
                                    inbox.Enqueue(new KeyValuePair<Client, string>(this, text));
                                    continue;
                                }
                                // The token line. Nothing more is taken from this client until the
                                // main thread has accepted it (or closed the connection).
                                _firstLineQueued = true;
                                inbox.Enqueue(new KeyValuePair<Client, string>(this, text));
                                _decided.Wait();
                            }
                            else
                            {
                                line.WriteByte(buffer[i]);
                                if (line.Length > (_authenticated ? MaxLineBytes : MaxFirstLineBytes)) throw new IOException("line too long");
                            }
                        }
                    }
                }
                catch (Exception)
                {
                    // connection dropped or line too long: fall through and close
                }
                Close();
            }
        }

        private readonly int _port;
        private readonly double _firstLineSeconds;
        private readonly ConcurrentQueue<KeyValuePair<Client, string>> _inbox = new ConcurrentQueue<KeyValuePair<Client, string>>();
        private readonly List<Client> _clients = new List<Client>();
        private TcpListener _listener;
        private Thread _acceptThread;
        private Timer _sweeper;
        private volatile bool _stopping;
        private int _nextId;

        /// <param name="port">Loopback port; 0 lets the system pick one (see <see cref="Port"/> after Start).</param>
        /// <param name="firstLineSeconds">How long a client may stay connected without sending its token line.</param>
        public Server(int port, double firstLineSeconds = 10.0)
        {
            _port = port;
            _firstLineSeconds = firstLineSeconds;
        }

        public int Port => _boundPort != 0 ? _boundPort : _port;

        private int _boundPort;

        /// <summary>Connections turned away or pushed out because of the limits.</summary>
        public int Refused => _refused;

        private int _refused;

        public void Start()
        {
            _listener = new TcpListener(IPAddress.Loopback, _port);
            _listener.Start();
            _boundPort = ((IPEndPoint)_listener.LocalEndpoint).Port;
            _acceptThread = new Thread(AcceptLoop) { IsBackground = true, Name = "K2C automation accept" };
            _acceptThread.Start();
            var period = (int)Math.Max(100, Math.Min(1000, _firstLineSeconds * 250));
            _sweeper = new Timer(_ => Sweep(), null, period, period);
        }

        private void AcceptLoop()
        {
            while (!_stopping)
            {
                TcpClient tcp;
                try
                {
                    tcp = _listener.AcceptTcpClient();
                }
                catch (Exception)
                {
                    if (_stopping) return;
                    Thread.Sleep(50);
                    continue;
                }
                Client client;
                lock (_clients)
                {
                    _clients.RemoveAll(c => c.Closed);
                    if (_clients.Count >= MaxClients)
                    {
                        Interlocked.Increment(ref _refused);
                        try { tcp.Close(); } catch (Exception) { }
                        continue;
                    }
                    var waiting = _clients.FindAll(c => !c.Authenticated);
                    if (waiting.Count >= MaxWaiting)
                    {
                        Interlocked.Increment(ref _refused);
                        // The one that has waited longest without saying anything; if all have
                        // sent their line and wait for the main thread, the oldest of those.
                        var victim = waiting.Find(c => c.Silent) ?? waiting[0];
                        victim.Close();
                        _clients.Remove(victim);
                    }
                    client = new Client(Interlocked.Increment(ref _nextId), tcp);
                    _clients.Add(client);
                }
                new Thread(() => client.ReadLoop(_inbox)) { IsBackground = true, Name = "K2C automation client " + client.Id }.Start();
            }
        }

        // Closes clients that connected and then said nothing. Runs on a timer thread, so it works
        // while the game's main thread is busy loading.
        private void Sweep()
        {
            if (_stopping) return;
            lock (_clients)
            {
                foreach (var client in _clients)
                {
                    if (client.Closed || !client.Silent || client.AgeSeconds < _firstLineSeconds) continue;
                    Interlocked.Increment(ref _refused);
                    client.Close();
                }
                _clients.RemoveAll(c => c.Closed);
            }
        }

        bool IAutomationTransport.TryReceive(out IAutomationClient client, out string line)
        {
            var got = TryReceive(out Client tcpClient, out line);
            client = tcpClient;
            return got;
        }

        /// <summary>Next complete line from a client that is still connected, for the main thread.</summary>
        public bool TryReceive(out Client client, out string line)
        {
            while (_inbox.TryDequeue(out var item))
            {
                if (item.Key.Closed) continue;      // nothing is done for a client that is gone
                client = item.Key;
                line = item.Value;
                return true;
            }
            client = null;
            line = null;
            return false;
        }

        /// <summary>Sends a line to every authenticated client.</summary>
        public void Broadcast(string line)
        {
            Client[] receivers;
            lock (_clients)
            {
                _clients.RemoveAll(c => c.Closed);
                receivers = _clients.FindAll(c => c.Authenticated).ToArray();
            }
            foreach (var client in receivers) client.Send(line);   // outside the lock: a write can block
        }

        public void Stop()
        {
            _stopping = true;
            try { _sweeper?.Dispose(); } catch (Exception) { }
            try { _listener?.Stop(); } catch (Exception) { }
            lock (_clients)
            {
                foreach (var client in _clients) client.Close();
                _clients.Clear();
            }
        }
    }
}
