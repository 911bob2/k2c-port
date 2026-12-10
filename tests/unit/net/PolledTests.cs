// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// The relay client on the browser's transport (port/mod/K2C.Mod/Net/PolledRelayTransport.cs), driven
// by a fake socket and a fake clock: what Pump does each frame without a browser.

using System;
using System.Collections.Generic;
using System.Linq;
using System.Text;
using K2C.Mod.Net;

internal static partial class Program
{
    private sealed class Browser
    {
        public double Now;
        public readonly FakeSocket Socket = new FakeSocket();
        public readonly RelayClient Client;
        public readonly List<string> Log = new List<string>();

        public Browser(string url = "ws://relay.test")
        {
            Client = new RelayClient(url, Log.Add, new PolledRelayTransport(Socket, () => Now));
        }

        public void Pump(double now)
        {
            Now = now;
            Client.Pump();
        }

        public List<RelayClient.Item> Drain()
        {
            var items = new List<RelayClient.Item>();
            while (Client.TryDequeue(out var item)) items.Add(item);
            return items;
        }

        public RelayClient.Item Closed()
        {
            var closed = Drain().LastOrDefault(i => i.Kind == RelayClient.ItemKind.Closed);
            if (closed == null) throw new Exception("no Closed item; log: " + string.Join(" | ", Log));
            return closed;
        }

        public int Pings => Socket.Sent.Count(s => s.StartsWith("text:{\"op\":\"ping\""));

        /// <summary>Started, accepted by the "relay", first frame out.</summary>
        public Browser Opened()
        {
            Client.Start(RelayProtocol.HostFrame("test/p9/m1", 3));
            Pump(0);
            Socket.Accept();
            Pump(0);
            return this;
        }
    }

    private static void PolledUnit()
    {
        Test("browser socket: the first frame goes out once open, then items arrive in order", () =>
        {
            var b = new Browser();
            b.Client.Start(RelayProtocol.HostFrame("test/p9/m1", 3));
            Equal("ws://relay.test/v1/ws", b.Socket.Url, "URL opened");
            Equal((int)RelayClient.MaxPendingBytes, b.Socket.MaxQueued, "page queue bound");
            b.Pump(0.1);
            Equal(0, b.Socket.Sent.Count, "nothing before open");
            Check(!b.Client.Open, "open too early");
            b.Socket.Accept();
            b.Pump(0.2);
            Check(b.Client.Open, "not open");
            Equal("text:" + RelayProtocol.HostFrame("test/p9/m1", 3), b.Socket.Sent[0], "first frame");
            b.Socket.Text("{\"op\":\"hosted\",\"code\":\"K7MP3Q\",\"peer\":0,\"max_peers\":3}");
            b.Socket.Binary(new byte[] { 2, 10, 20, 30 });
            b.Socket.Text("{\"op\":\"peer_joined\",\"peer\":2}");
            b.Pump(0.3);
            var items = b.Drain();
            Equal("Hosted,Binary,PeerJoined", string.Join(",", items.Select(i => i.Kind)), "items");
            Equal("K7MP3Q", items[0].Code, "code");
            Equal(2, items[1].Peer, "source");
            Equal("10,20,30", string.Join(",", items[1].Data), "payload");
            Equal(0L, b.Client.PendingBytes, "pending after draining");
            Equal(3L, b.Client.FramesReceived, "frames received");
            b.Client.SendBinary(2, new byte[] { 7, 8 });
            Equal("binary:3", b.Socket.Sent.Last(), "a send goes out at once, not a frame later");
            Equal("2,7,8", string.Join(",", b.Socket.SentBinary.Last()), "frame [dst][payload]");
            Equal(2L, b.Client.FramesSent, "frames sent");
        });

        Test("browser socket: application pings every 2 s of frames, none in between, no burst after a stall", () =>
        {
            var b = new Browser().Opened();
            b.Pump(1.9);
            Equal(0, b.Pings, "ping before 2 s");
            b.Pump(2.0);
            Equal(1, b.Pings, "ping at 2 s");
            b.Pump(3.9);
            Equal(1, b.Pings, "second ping too early");
            b.Pump(4.0);
            Equal(2, b.Pings, "ping at 4 s");
            b.Pump(64.0);                          // the tab was hidden for a minute
            Equal(3, b.Pings, "one ping after the stall");
            b.Pump(65.0);
            Equal(3, b.Pings, "the schedule restarts from the stall");
            var ping = b.Socket.Sent.Last(s => s.StartsWith("text:{\"op\":\"ping\""));
            var t = ping.Substring(ping.IndexOf("\"t\":", StringComparison.Ordinal) + 4).TrimEnd('}');
            b.Socket.Text("{\"op\":\"pong\",\"t\":" + t + "}");
            b.Pump(65.1);
            Check(b.Client.RttMs >= 0, "no round trip from the pong");
        });

        Test("browser socket: no open within 15 s is a timeout, and the socket is freed", () =>
        {
            var b = new Browser();
            var before = PolledRelayTransport.LiveCount;
            b.Client.Start(RelayProtocol.HostFrame("x", 2));
            Equal(before + 1, PolledRelayTransport.LiveCount, "registered");
            b.Pump(14.9);
            Check(!b.Client.Closed, "closed before the deadline");
            b.Pump(15.0);
            Equal("timeout", b.Closed().Error, "error");
            Check(b.Socket.Freed, "socket not freed");
            Equal(before, PolledRelayTransport.LiveCount, "still registered");
        });

        Test("browser socket: nobody listening is unreachable (the browser gives no reason)", () =>
        {
            var b = new Browser();
            b.Client.Start(RelayProtocol.HostFrame("x", 2));
            b.Socket.Refuse();
            b.Pump(0.5);
            var closed = b.Closed();
            Equal("unreachable", closed.Error, "error");
            Equal(0, closed.CloseCode, "close code of a failed connect");
            Check(b.Log.Any(l => l.Contains("allows this page's origin")), "the log does not say what to check");
        });

        Test("browser socket: a requested close sends what was queued, then 1000, and ends without an error", () =>
        {
            var b = new Browser().Opened();
            b.Socket.EchoClose = false;
            b.Client.SendText("{\"op\":\"lock\",\"locked\":true}");
            b.Client.Close();
            b.Client.SendText("after the close");
            Equal("close:1000:bye", b.Socket.Sent.Last(), "close after the queued frame");
            Check(!b.Socket.Sent.Any(s => s.Contains("after the close")), "sent after the close");
            b.Pump(1.0);
            Check(!b.Client.Closed, "closed before the relay answered");
            b.Socket.CloseFromServer(1000, "bye");
            b.Pump(1.1);
            var closed = b.Closed();
            Equal(null, closed.Error, "error");
            Equal(1000, closed.CloseCode, "code");
        });

        Test("browser socket: a relay that never answers the close is dropped after 5 s", () =>
        {
            var b = new Browser().Opened();
            b.Socket.EchoClose = false;
            b.Pump(10.0);
            b.Client.Close();
            b.Pump(14.9);
            Check(!b.Client.Closed, "dropped early");
            b.Pump(15.0);
            Equal(null, b.Closed().Error, "error");
            Check(b.Socket.Freed, "not freed");
        });

        Test("browser socket: closing before the socket opened ends at once", () =>
        {
            var b = new Browser();
            b.Client.Start(RelayProtocol.HostFrame("x", 2));
            b.Client.Close();
            Check(b.Client.Closed, "not closed");
            Check(b.Socket.Freed, "not freed");
            Equal(null, b.Closed().Error, "error");
        });

        Test("browser socket: PumpAll finishes a close the session no longer holds", () =>
        {
            var b = new Browser().Opened();
            b.Socket.EchoClose = false;
            b.Client.Close();
            b.Socket.CloseFromServer(1000, "");
            b.Now = 1.0;
            RelayClient.PumpAll();
            Check(b.Client.Closed, "not finished by PumpAll");
        });

        Test("browser socket: the relay's close codes map like the threaded client's", () =>
        {
            var cases = new[] { (4000, "room_not_found", "room_not_found", 4000), (4001, "idle_timeout", "idle_timeout", 4001),
                                (1009, "", "payload_too_large", 1009), (1006, "", "connection_lost", 0) };
            foreach (var (code, reason, error, reported) in cases)
            {
                var b = new Browser().Opened();
                b.Socket.CloseFromServer(code, reason);
                b.Pump(1);
                var closed = b.Closed();
                Equal(error, closed.Error, "error for " + code);
                Equal(reported, closed.CloseCode, "code for " + code);
            }
        });

        Test("browser socket: messages over the protocol's limits close the connection", () =>
        {
            var text = new Browser().Opened();
            text.Socket.Text("{\"op\":\"pong\",\"pad\":\"" + new string('x', RelayProtocol.MaxTextFrame) + "\"}");
            text.Pump(1);
            Equal("protocol_error", text.Closed().Error, "text");
            Check(text.Socket.Freed, "text: not freed");
            var binary = new Browser().Opened();
            binary.Socket.Binary(new byte[RelayProtocol.MaxPayload + 65]);
            binary.Pump(1);
            Equal("protocol_error", binary.Closed().Error, "binary");
            var largest = new Browser().Opened();
            largest.Socket.Binary(new byte[RelayProtocol.MaxPayload + 1]);
            largest.Pump(1);
            Check(largest.Client.Open, "the largest allowed message closed the connection");
            Equal(RelayProtocol.MaxPayload, largest.Drain().Single().Data.Length, "payload");
        });

        Test("browser socket: received data the game does not take is bounded", () =>
        {
            var b = new Browser().Opened();
            var chunk = new byte[RelayProtocol.MaxPayload + 1];
            var frames = 0;
            while (!b.Client.Closed && frames < 1000)
            {
                for (var i = 0; i < 16; i++) b.Socket.Binary(chunk);
                frames++;
                b.Pump(frames * 0.016);            // nobody dequeues
            }
            Equal("protocol_error", b.Closed().Error, "error");
            Equal(0L, b.Client.PendingBytes, "pending bytes after draining");
            Check(frames * 16L * RelayProtocol.MaxPayload > RelayClient.MaxPendingBytes, "closed too early");
        });

        Test("browser socket: the page's queue bound closes the connection when frames stop", () =>
        {
            var b = new Browser().Opened();
            var chunk = new byte[RelayProtocol.MaxPayload + 1];
            for (var i = 0; i < 600; i++) b.Socket.Binary(chunk);   // a hidden tab: no Pump
            Check(b.Socket.QueuedBytes <= RelayClient.MaxPendingBytes, "page queue over its bound");
            b.Pump(30);
            var items = b.Drain();
            Equal(RelayClient.ItemKind.Closed, items.Last().Kind, "last item");
            Equal("protocol_error", items.Last().Error, "error");
            Check(items.Count(i => i.Kind == RelayClient.ItemKind.Binary) > 400, "the data before the bound was delivered");
        });
    }
}
