// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

// A WebSocket that is read by polling: the shape of the browser's WebSocket as the mod sees it
// through port/web-shell/lib/k2c_ws.jslib (see the function list at its top). The browser implementation is
// K2C.Mod.Web.Net.BrowserSocket (web build only); the unit tests under tests/unit/net have a fake.
// No Unity or game types.

namespace K2C.Mod.Net
{
    /// <summary>Kinds of queued socket events (the numbers of k2c_ws.jslib).</summary>
    public static class PolledEvent
    {
        public const int None = 0;
        public const int Open = 1;
        public const int Text = 2;
        public const int Binary = 3;
        /// <summary>The browser reports an error (it gives no detail); a close event follows.</summary>
        public const int Error = 4;
        /// <summary>The socket is closed: the code and the reason (payload). Always the last event.</summary>
        public const int Close = 5;
        /// <summary>The socket's queue passed its bound: the socket is being closed, later messages are lost.</summary>
        public const int Overflow = 6;

        public static string Name(int kind)
        {
            switch (kind)
            {
                case None: return "none";
                case Open: return "open";
                case Text: return "text";
                case Binary: return "binary";
                case Error: return "error";
                case Close: return "close";
                case Overflow: return "overflow";
                default: return "kind " + kind;
            }
        }
    }

    /// <summary>
    /// One WebSocket whose events wait in a queue until taken. Single-threaded: every call on the
    /// main thread. After the close event has been taken the socket is gone (State -1).
    /// </summary>
    public interface IPolledSocket
    {
        /// <summary>Starts connecting; <paramref name="maxQueued"/> bounds the message bytes the queue holds.</summary>
        void Open(string url, int maxQueued);
        /// <summary>0 connecting, 1 open, 2 closing, 3 closed, -1 gone (or never opened).</summary>
        int State { get; }
        /// <summary>False when the socket is not open.</summary>
        bool SendText(string text);
        /// <summary>False when the socket is not open. The bytes are copied.</summary>
        bool SendBinary(byte[] data);
        /// <summary>Bytes handed to the socket and not yet sent; -1 when gone.</summary>
        long BufferedAmount { get; }
        /// <summary>Starts the close handshake; false when already closing or closed.</summary>
        bool Close(int code, string reason);
        /// <summary><see cref="PolledEvent"/> kind of the oldest queued event; 0 none; -1 gone.</summary>
        int NextKind();
        /// <summary>Payload length of the oldest queued event; -1 when none.</summary>
        int NextLength();
        /// <summary>Close code of the oldest queued event when it is a close, else 0.</summary>
        int NextCode();
        /// <summary>Copies the oldest event's payload to the start of <paramref name="buffer"/> and removes the event: its length; -1 none; -2 buffer too small (the event stays).</summary>
        int Take(byte[] buffer);
        /// <summary>Removes the oldest event without copying it: its kind, or 0.</summary>
        int Skip();
        /// <summary>Forgets the socket at once (closing it if needed); queued events are dropped.</summary>
        void Free();
    }
}
