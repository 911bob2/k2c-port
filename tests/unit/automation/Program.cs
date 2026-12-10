// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// Tests of port/mod/K2C.Mod/Automation/{Gate,Server,DialTransport}.cs without Unity or the game.
// Prints one line per test ("ok <name>" / "FAIL <name>: why") and a summary; exit code 1 on failure.

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Net.Sockets;
using System.Text;
using System.Threading;
using K2C.Mod.Automation;

internal static partial class Program
{
    // The same vector is checked by the Python and Java tests: all three must agree on the hash.
    private const string Token = "s3cret";
    private const string TokenSha256 = "1ec1c26b50d5d3c58d9583181af8076655fe00756bf7285940ba3670f99fcba0";

    private static int _passed, _failed;

    private static int Main()
    {
        GateTests();
        ServerTests();
        DialTests();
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
        if (!condition) throw new InvalidOperationException(what);
    }

    // ---- gate -----------------------------------------------------------------------------

    private static void GateTests()
    {
        Test("gate: the plain form holds the token", () =>
        {
            var gate = Gate.Parse("5000:" + Token, false, out var error);
            Check(gate != null && error == null, "not parsed: " + error);
            Check(gate.Port == 5000 && !gate.Hashed, "port or form");
            Check(gate.Accepts(Token), "the token is refused");
            Check(!gate.Accepts("s3cres") && !gate.Accepts(Token + "x") && !gate.Accepts("") && !gate.Accepts(null), "a wrong token is accepted");
        });

        Test("gate: the hashed form accepts the token and not the value itself", () =>
        {
            var value = "5000:sha256=" + TokenSha256;
            Check(Gate.HashedValue(5000, Token) == value, "HashedValue gives " + Gate.HashedValue(5000, Token));
            var gate = Gate.Parse(value, true, out var error);
            Check(gate != null, "not parsed: " + error);
            Check(gate.Hashed && gate.Port == 5000, "port or form");
            Check(gate.Accepts(Token), "the token is refused");
            Check(!gate.Accepts(TokenSha256), "the hash opens the gate");
            Check(!gate.Accepts("sha256=" + TokenSha256), "the property value opens the gate");
            Check(Gate.Parse("5000:sha256=" + TokenSha256.ToUpperInvariant(), true, out _).Accepts(Token), "upper-case hex is refused");
        });

        Test("gate: where everyone can read the value, the plain form is refused", () =>
        {
            Check(Gate.Parse("5000:" + Token, true, out var error) == null, "accepted");
            Check(error.Contains("sha256="), error);
        });

        Test("gate: port 0 means no listener", () =>
        {
            var gate = Gate.Parse(Gate.HashedValue(0, Token), true, out _);
            Check(gate != null && gate.Port == 0 && gate.Accepts(Token), "not usable");
        });

        Test("gate: a token may hold colons", () =>
        {
            var gate = Gate.Parse("5000:a:b", false, out _);
            Check(gate.Accepts("a:b") && !gate.Accepts("b"), "split at the wrong colon");
        });

        Test("gate: malformed values are refused", () =>
        {
            foreach (var value in new[]
            {
                null, "", "   ", "abc", "5000", "5000:", ":tok", "70000:tok", "-1:tok", "+5:tok", " 5 0:tok", "0x10:tok",
                "5000:sha256=", "5000:sha256=abcd", "5000:sha256=" + TokenSha256 + "00",
                "5000:sha256=" + TokenSha256.Substring(0, 62) + "zz",
            })
            {
                Check(Gate.Parse(value, false, out var error) == null, "accepted: '" + value + "'");
                Check(!string.IsNullOrEmpty(error), "no reason for '" + value + "'");
            }
        });

        Test("gate: an over-long token is refused without hashing it", () =>
        {
            var gate = Gate.Parse("5000:" + Token, false, out _);
            Check(!gate.Accepts(new string('a', 100000)), "accepted");
        });
    }

    // ---- server ---------------------------------------------------------------------------

    private sealed class Peer : IDisposable
    {
        private readonly TcpClient _tcp;
        private readonly NetworkStream _stream;

        public Peer(Server server)
        {
            _tcp = new TcpClient();
            _tcp.Connect("127.0.0.1", server.Port);
            _tcp.NoDelay = true;
            _stream = _tcp.GetStream();
        }

        public void Send(string text)
        {
            var bytes = Encoding.UTF8.GetBytes(text);
            _stream.Write(bytes, 0, bytes.Length);
        }

        /// <summary>True when the server closed the connection within the time given.</summary>
        public bool ClosedWithin(int milliseconds)
        {
            var watch = Stopwatch.StartNew();
            var buffer = new byte[256];
            while (watch.ElapsedMilliseconds < milliseconds)
            {
                _tcp.ReceiveTimeout = Math.Max(1, milliseconds - (int)watch.ElapsedMilliseconds);
                try
                {
                    if (_stream.Read(buffer, 0, buffer.Length) <= 0) return true;
                }
                catch (IOException error) when (error.InnerException is SocketException socket && socket.SocketErrorCode == SocketError.TimedOut)
                {
                    return false;
                }
                catch (Exception)
                {
                    return true;
                }
            }
            return false;
        }

        /// <summary>What the server sent within the time given (and "[closed]" if it closed the connection).</summary>
        public string ReadFor(int milliseconds)
        {
            var watch = Stopwatch.StartNew();
            var text = new StringBuilder();
            var buffer = new byte[4096];
            while (watch.ElapsedMilliseconds < milliseconds)
            {
                _tcp.ReceiveTimeout = Math.Max(1, milliseconds - (int)watch.ElapsedMilliseconds);
                try
                {
                    var read = _stream.Read(buffer, 0, buffer.Length);
                    if (read <= 0) return text.Append("[closed]").ToString();
                    text.Append(Encoding.UTF8.GetString(buffer, 0, read));
                }
                catch (IOException error) when (error.InnerException is SocketException socket && socket.SocketErrorCode == SocketError.TimedOut)
                {
                    break;
                }
                catch (Exception)
                {
                    return text.Append("[closed]").ToString();
                }
            }
            return text.ToString();
        }

        public void Dispose() => _tcp.Close();
    }

    /// <summary>What the game's main thread does: take lines, accept the first one if it is the token.</summary>
    private static List<string> Pump(Server server, int milliseconds, List<Server.Client> seen = null)
    {
        var lines = new List<string>();
        var watch = Stopwatch.StartNew();
        while (watch.ElapsedMilliseconds < milliseconds)
        {
            while (server.TryReceive(out var client, out var line))
            {
                if (seen != null && !seen.Contains(client)) seen.Add(client);
                if (!client.Authenticated)
                {
                    if (line == Token) client.Authenticated = true;
                    else client.Close();
                    lines.Add("first:" + line);
                    continue;
                }
                lines.Add(line);
            }
            Thread.Sleep(5);
        }
        return lines;
    }

    private static void WithServer(double firstLineSeconds, Action<Server> body)
    {
        var server = new Server(0, firstLineSeconds);
        server.Start();
        try
        {
            body(server);
        }
        finally
        {
            server.Stop();
        }
    }

    private static void ServerTests()
    {
        Test("server: lines of an accepted client arrive in order", () => WithServer(10, server =>
        {
            using (var peer = new Peer(server))
            {
                peer.Send(Token + "\none\r\ntwo\n\nthree\n");
                var lines = Pump(server, 500);
                Check(string.Join("|", lines) == "first:" + Token + "|one|two|three", string.Join("|", lines));
            }
        }));

        Test("server: before the token is accepted, only the first line is taken", () => WithServer(10, server =>
        {
            using (var peer = new Peer(server))
            {
                peer.Send(Token + "\none\ntwo\n");
                Thread.Sleep(300);                           // the "main thread" is busy
                Check(server.TryReceive(out var client, out var line) && line == Token, "the token line did not arrive");
                Check(!server.TryReceive(out _, out _), "a second line was queued before the token was accepted");
                Thread.Sleep(200);
                Check(!server.TryReceive(out _, out _), "a second line was queued before the token was accepted");
                client.Authenticated = true;
                var lines = Pump(server, 400);
                Check(string.Join("|", lines) == "one|two", string.Join("|", lines));
            }
        }));

        Test("server: nothing a refused client sent is handed on", () => WithServer(10, server =>
        {
            using (var peer = new Peer(server))
            {
                peer.Send("wrong\n{\"cmd\":\"quit\"}\n{\"cmd\":\"new_game\"}\n");
                var lines = Pump(server, 500);
                Check(string.Join("|", lines) == "first:wrong", string.Join("|", lines));
                Check(peer.ClosedWithin(2000), "the refused client stayed connected");
            }
        }));

        Test("server: a first line longer than a token closes the connection", () => WithServer(10, server =>
        {
            using (var peer = new Peer(server))
            {
                peer.Send(new string('a', Server.MaxFirstLineBytes + 1));
                Check(peer.ClosedWithin(2000), "still connected");
                Check(Pump(server, 100).Count == 0, "something was queued");
            }
        }));

        Test("server: an accepted client may send long lines, up to the limit", () => WithServer(10, server =>
        {
            using (var peer = new Peer(server))
            {
                peer.Send(Token + "\n" + new string('b', Server.MaxLineBytes) + "\n");
                var lines = Pump(server, 800);
                Check(lines.Count == 2 && lines[1].Length == Server.MaxLineBytes, "the long line did not arrive");
                peer.Send(new string('c', Server.MaxLineBytes + 1));
                Check(peer.ClosedWithin(2000), "an over-long line did not close the connection");
            }
        }));

        Test("server: a client that connects and says nothing is closed", () => WithServer(0.5, server =>
        {
            using (var silent = new Peer(server))
            using (var slow = new Peer(server))
            {
                slow.Send("tok");                             // part of a line, never finished
                Check(silent.ClosedWithin(3000), "the silent client stayed connected");
                Check(slow.ClosedWithin(3000), "the client that never finished its line stayed connected");
                Check(server.Refused >= 2, "not counted");
            }
        }));

        Test("server: a client that sent its line waits for the main thread, however long", () => WithServer(0.3, server =>
        {
            using (var peer = new Peer(server))
            {
                peer.Send(Token + "\n");
                Check(!peer.ClosedWithin(1500), "closed while waiting for the main thread");
                var lines = Pump(server, 300);
                Check(lines.Count == 1, "the token line was lost");
                peer.Send("after\n");
                Check(string.Join("|", Pump(server, 300)) == "after", "the accepted client is not served");
            }
        }));

        Test("server: more waiting clients than allowed push out the oldest", () => WithServer(30, server =>
        {
            var peers = new List<Peer>();
            try
            {
                for (var i = 0; i < Server.MaxWaiting; i++)
                {
                    peers.Add(new Peer(server));
                    Thread.Sleep(30);
                }
                Check(!peers[0].ClosedWithin(200), "closed below the limit");
                using (var newcomer = new Peer(server))
                {
                    Check(peers[0].ClosedWithin(2000), "the oldest waiting client stayed");
                    Check(!peers[1].ClosedWithin(200), "more than one was pushed out");
                    newcomer.Send(Token + "\nhello\n");
                    Check(string.Join("|", Pump(server, 500)) == "first:" + Token + "|hello", "the newcomer is not served");
                }
            }
            finally
            {
                foreach (var peer in peers) peer.Dispose();
            }
        }));

        Test("server: a full house turns the next client away", () => WithServer(30, server =>
        {
            var peers = new List<Peer>();
            try
            {
                for (var i = 0; i < Server.MaxClients; i++)
                {
                    var peer = new Peer(server);
                    peers.Add(peer);
                    peer.Send(Token + "\n");
                    Pump(server, 60);
                }
                Check(!peers[0].ClosedWithin(100), "an accepted client was closed");
                using (var extra = new Peer(server))
                {
                    Check(extra.ClosedWithin(2000), "client " + (Server.MaxClients + 1) + " was let in");
                }
                peers[3].Dispose();                           // a place becomes free
                Thread.Sleep(300);
                peers[5].Send("still here\n");
                Check(string.Join("|", Pump(server, 300)) == "still here", "an accepted client is not served");
                using (var next = new Peer(server))
                {
                    next.Send(Token + "\nin\n");
                    Check(string.Join("|", Pump(server, 500)) == "first:" + Token + "|in", "the freed place was not given out");
                }
            }
            finally
            {
                foreach (var peer in peers) peer.Dispose();
            }
        }));

        Test("server: broadcasts go to accepted clients only", () => WithServer(30, server =>
        {
            using (var accepted = new Peer(server))
            using (var waiting = new Peer(server))
            {
                accepted.Send(Token + "\n");
                Pump(server, 300);
                server.Broadcast("{\"event\":\"day\"}");
                var got = accepted.ReadFor(300);
                Check(got == "{\"event\":\"day\"}\n", "the accepted client got: " + got);
                var leaked = waiting.ReadFor(300);
                Check(leaked == "", "the waiting client got: " + leaked);
            }
        }));
    }
}
