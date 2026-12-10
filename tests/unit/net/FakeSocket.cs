// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// A stand-in for the page's WebSocket (port/web-shell/lib/k2c_ws.jslib) with the same queue semantics:
// events wait until taken, a close event is always last and taking it makes the socket gone, the
// queue holds at most maxQueued message bytes (then an overflow event and a close with 4009).
// The test plays the server through Accept, Refuse, Text, Binary and CloseFromServer.
// Also linked into tests/unit/automation.

using System;
using System.Collections.Generic;
using System.Text;
using K2C.Mod.Net;

internal sealed class FakeSocket : IPolledSocket
{
    private sealed class Event
    {
        public int Kind;
        public byte[] Data;
        public int Code;
    }

    private readonly Queue<Event> _events = new Queue<Event>();
    private int _state = -1;
    private int _maxQueued;
    private int _queued;
    private bool _overflowed;

    /// <summary>The URL given to Open; null before.</summary>
    public string Url;
    /// <summary>What the game sent, in order: "text:...", "binary:<length>", "close:<code>:<reason>".</summary>
    public readonly List<string> Sent = new List<string>();
    public readonly List<byte[]> SentBinary = new List<byte[]>();
    /// <summary>When the game closes, the server answers with the same code at once.</summary>
    public bool EchoClose = true;
    public bool Freed;
    public int CloseCode = -1;

    public void Open(string url, int maxQueued)
    {
        Url = url;
        _maxQueued = maxQueued > 0 ? maxQueued : 64 * 1024 * 1024;
        _state = 0;
    }

    public int State => _state;
    public int MaxQueued => _maxQueued;
    public int QueuedBytes => _queued;
    public int Count => _events.Count;

    // ---- the server's side --------------------------------------------------------------------

    public void Accept()
    {
        _state = 1;
        Push(PolledEvent.Open, null, 0);
    }

    /// <summary>Nobody listening: an error, then a close with 1006 (what a browser reports).</summary>
    public void Refuse()
    {
        Push(PolledEvent.Error, Encoding.UTF8.GetBytes("WebSocket error"), 0);
        ClosedWith(1006, "");
    }

    public void Text(string text) => Message(PolledEvent.Text, Encoding.UTF8.GetBytes(text));

    public void Binary(byte[] data) => Message(PolledEvent.Binary, data);

    public void CloseFromServer(int code, string reason) => ClosedWith(code, reason);

    private void Message(int kind, byte[] data)
    {
        if (_state != 1 || _overflowed) return;
        if (_queued + data.Length > _maxQueued)
        {
            _overflowed = true;
            Push(PolledEvent.Overflow, Encoding.UTF8.GetBytes("more than " + _maxQueued + " bytes received and not yet taken"), 0);
            ClosedWith(4009, "receive queue full");
            return;
        }
        _queued += data.Length;
        Push(kind, data, 0);
    }

    private void ClosedWith(int code, string reason)
    {
        if (_state == 3 || _state < 0) return;
        _state = 3;
        Push(PolledEvent.Close, Encoding.UTF8.GetBytes(reason ?? ""), code);
    }

    private void Push(int kind, byte[] data, int code) => _events.Enqueue(new Event { Kind = kind, Data = data, Code = code });

    // ---- IPolledSocket ------------------------------------------------------------------------

    public bool SendText(string text)
    {
        if (_state != 1) return false;
        Sent.Add("text:" + text);
        return true;
    }

    public bool SendBinary(byte[] data)
    {
        if (_state != 1) return false;
        Sent.Add("binary:" + data.Length);
        SentBinary.Add((byte[])data.Clone());
        return true;
    }

    public long BufferedAmount => _state < 0 ? -1 : 0;

    public bool Close(int code, string reason)
    {
        if (_state < 0 || _state >= 2) return false;
        var wasOpen = _state == 1;
        Sent.Add("close:" + code + ":" + reason);
        CloseCode = code;
        _state = 2;
        if (!wasOpen) ClosedWith(1006, "");
        else if (EchoClose) ClosedWith(code, reason);
        return true;
    }

    public int NextKind()
    {
        if (_state < 0 && _events.Count == 0) return -1;
        return _events.Count == 0 ? PolledEvent.None : _events.Peek().Kind;
    }

    public int NextLength() => _events.Count == 0 ? -1 : _events.Peek().Data?.Length ?? 0;

    public int NextCode() => _events.Count == 0 ? 0 : _events.Peek().Code;

    public int Take(byte[] buffer)
    {
        if (_events.Count == 0) return -1;
        var next = _events.Peek();
        var length = next.Data?.Length ?? 0;
        if (length > buffer.Length) return -2;
        if (length > 0) Buffer.BlockCopy(next.Data, 0, buffer, 0, length);
        Remove();
        return length;
    }

    public int Skip() => _events.Count == 0 ? 0 : Remove().Kind;

    private Event Remove()
    {
        var next = _events.Dequeue();
        if (next.Kind == PolledEvent.Text || next.Kind == PolledEvent.Binary) _queued -= next.Data.Length;
        if (next.Kind == PolledEvent.Close)
        {
            _state = -1;
            _events.Clear();
        }
        return next;
    }

    public void Free()
    {
        Freed = true;
        _state = -1;
        _events.Clear();
        _queued = 0;
    }
}
