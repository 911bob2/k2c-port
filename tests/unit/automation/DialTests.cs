// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// The browser build's automation transport (port/mod/K2C.Mod/Automation/DialTransport.cs): the game
// dials the runner. Driven here with fake sockets (tests/unit/net/FakeSocket.cs) and a fake clock.

using System;
using System.Collections.Generic;
using System.Linq;
using K2C.Mod.Automation;

internal static partial class Program
{
    private sealed class Dialler
    {
        public double Now;
        public readonly List<FakeSocket> Sockets = new List<FakeSocket>();
        public readonly List<string> Log = new List<string>();
        public readonly DialTransport Transport;

        public Dialler(double firstLineSeconds = 10)
        {
            Transport = new DialTransport(47001, () =>
            {
                var socket = new FakeSocket();
                Sockets.Add(socket);
                return socket;
            }, () => Now, Log.Add, firstLineSeconds);
        }

        public FakeSocket Last => Sockets[Sockets.Count - 1];

        /// <summary>What the controller does each frame: take lines, decide about the token at once.</summary>
        public List<string> Frame(double now, Func<string, bool> tokenCheck = null)
        {
            Now = now;
            var lines = new List<string>();
            while (Transport.TryReceive(out var client, out var line))
            {
                if (!client.Authenticated)
                {
                    lines.Add("first:" + line);
                    if ((tokenCheck ?? (t => t == Token))(line))
                    {
                        client.Authenticated = true;
                        client.Send("{\"event\":\"boot\"}");
                    }
                    else
                    {
                        client.Send("{\"id\":0,\"ok\":false,\"error\":\"bad token\"}");
                        client.Close();
                    }
                    continue;
                }
                lines.Add(line);
                client.Send("echo " + line);
            }
            return lines;
        }

        public FakeSocket Connected(double now)
        {
            Frame(now);
            Last.Accept();
            Frame(now);
            return Last;
        }
    }

    private static void DialTests()
    {
        Test("dial: loopback only, token line first, then lines in order, replies and events", () =>
        {
            var d = new Dialler();
            var socket = d.Connected(0);
            Check(socket.Url == "ws://127.0.0.1:47001/k2c-automation", "URL " + socket.Url);
            Check(d.Transport.Url == socket.Url, "Url property");
            socket.Text(Token);
            socket.Text("one\r\n");
            socket.Text("");
            socket.Text("two");
            var lines = d.Frame(0.1);
            Check(string.Join("|", lines) == "first:" + Token + "|one|two", string.Join("|", lines));
            Check(socket.Sent.SequenceEqual(new[] { "text:{\"event\":\"boot\"}", "text:echo one", "text:echo two" }), string.Join("|", socket.Sent));
            d.Transport.Broadcast("{\"event\":\"day\"}");
            Check(socket.Sent.Last() == "text:{\"event\":\"day\"}", "broadcast not sent");
        });

        Test("dial: before the token is accepted, nothing after the first line is taken", () =>
        {
            var d = new Dialler();
            var socket = d.Connected(0);
            socket.Text(Token);
            socket.Text("{\"cmd\":\"quit\"}");
            d.Now = 0.1;
            Check(d.Transport.TryReceive(out var client, out var line) && line == Token, "the token line did not arrive");
            Check(!d.Transport.TryReceive(out _, out _), "a second line was handed out before the token was accepted");
            Check(socket.Count == 1, "the second line was taken from the page");
            d.Transport.Broadcast("{\"event\":\"day\"}");
            Check(socket.Sent.Count == 0, "a broadcast reached a party without the token");
            client.Authenticated = true;
            Check(d.Transport.TryReceive(out _, out line) && line == "{\"cmd\":\"quit\"}", "the accepted client is not served");
        });

        Test("dial: a wrong token closes the connection, nothing it sent is handed on, and the game dials again", () =>
        {
            var d = new Dialler();
            var socket = d.Connected(0);
            socket.EchoClose = false;
            socket.Text("wrong");
            socket.Text("{\"cmd\":\"new_game\"}");
            var lines = d.Frame(0.1);
            Check(string.Join("|", lines) == "first:wrong", string.Join("|", lines));
            Check(socket.CloseCode == 1000, "not closed");
            socket.CloseFromServer(1000, "");
            d.Frame(0.2);
            Check(d.Frame(0.3).Count == 0, "a line of the refused party was handed on");
            Check(d.Sockets.Count == 2, "no new dial after the connection ended: " + d.Sockets.Count);
        });

        Test("dial: a first line longer than a token closes the connection", () =>
        {
            var d = new Dialler();
            var socket = d.Connected(0);
            socket.Text(new string('a', Server.MaxFirstLineBytes + 1));
            Check(d.Frame(0.1).Count == 0, "something was handed on");
            Check(socket.CloseCode == 1000 && d.Transport.Refused == 1, "not closed or not counted");
        });

        Test("dial: an accepted party may send long lines, up to the limit", () =>
        {
            var d = new Dialler();
            var socket = d.Connected(0);
            socket.Text(Token);
            socket.Text(new string('b', Server.MaxLineBytes));
            var lines = d.Frame(0.1);
            Check(lines.Count == 2 && lines[1].Length == Server.MaxLineBytes, "the long line did not arrive");
            socket.Text(new string('c', Server.MaxLineBytes + 1));
            Check(d.Frame(0.2).Count == 0 && socket.CloseCode == 1000, "an over-long line did not close the connection");
        });

        Test("dial: a party that says nothing for 10 s is closed; a token waiting in the page is still taken", () =>
        {
            var d = new Dialler();
            var socket = d.Connected(0);
            d.Frame(9.9);
            Check(socket.CloseCode == -1, "closed early");
            d.Frame(10.0);
            Check(socket.CloseCode == 1000 && d.Transport.Refused == 1, "the silent party stayed connected");

            var late = new Dialler();
            var busy = late.Connected(0);
            busy.Text(Token);                                // arrived while the game was loading
            var lines = late.Frame(25);
            Check(string.Join("|", lines) == "first:" + Token && busy.CloseCode == -1, "the token sent in time was refused");
        });

        Test("dial: nobody listening: about once a second for 30 s, then it gives up", () =>
        {
            var d = new Dialler();
            for (var t = 0.0; t < 40; t += 0.05)
            {
                d.Frame(t);
                var last = d.Sockets.LastOrDefault();
                if (last != null && last.State == 0) last.Refuse();
            }
            Check(d.Sockets.Count >= 29 && d.Sockets.Count <= 32, "attempts: " + d.Sockets.Count);
            Check(d.Transport.PhaseName == "GaveUp", "phase " + d.Transport.PhaseName);
            Check(d.Sockets.All(s => s.Freed || s.State == -1), "a socket was left behind");
            Check(d.Log.Count(l => l.Contains("not there yet")) == 1 && d.Log.Count(l => l.Contains("giving up")) == 1,
                  "log: " + string.Join(" | ", d.Log));
        });

        Test("dial: an attempt that hangs is dropped after 5 s and retried", () =>
        {
            var d = new Dialler();
            d.Frame(0);
            d.Frame(4.9);
            Check(d.Sockets.Count == 1, "dropped early");
            d.Frame(5.0);
            Check(d.Sockets[0].Freed, "not dropped");
            d.Frame(5.1);
            Check(d.Sockets.Count == 2, "not retried");
        });

        Test("dial: a dropped connection starts a new round while the page lives", () =>
        {
            var d = new Dialler();
            var first = d.Connected(0);
            first.Text(Token);
            d.Frame(1);
            first.CloseFromServer(1006, "");
            d.Frame(100);
            Check(d.Sockets.Count == 2, "no new dial");
            var second = d.Last;
            second.Accept();
            second.Text(Token);
            var lines = d.Frame(100.1);
            Check(string.Join("|", lines) == "first:" + Token, "the new connection is not served: " + string.Join("|", lines));
            Check(d.Transport.Connections == 2, "connections " + d.Transport.Connections);
        });

        Test("dial: replies to a party that left are dropped", () =>
        {
            var d = new Dialler();
            var socket = d.Connected(0);
            socket.Text(Token);
            IAutomationClient kept = null;
            d.Now = 0.1;
            d.Transport.TryReceive(out kept, out _);
            kept.Authenticated = true;
            socket.CloseFromServer(1000, "");
            d.Frame(0.2);
            Check(kept.Closed, "the old party is not closed");
            kept.Send("late reply");
            Check(!d.Sockets.Any(s => s.Sent.Contains("text:late reply")), "a reply reached another connection");
        });

        Test("dial: stop closes the connection and never dials again", () =>
        {
            var d = new Dialler();
            var socket = d.Connected(0);
            socket.Text(Token);
            d.Frame(0.1);
            d.Transport.Stop();
            Check(socket.Sent.Last() == "close:1000:stopped" && socket.Freed, "not closed: " + string.Join("|", socket.Sent));
            for (var t = 1.0; t < 40; t += 1) d.Frame(t);
            Check(d.Sockets.Count == 1, "dialled after stop");
        });
    }
}
