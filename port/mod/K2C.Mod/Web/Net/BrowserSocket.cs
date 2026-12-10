// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

// Web build only (K2C_WEB). The page's WebSocket through port/web-shell/lib/k2c_ws.jslib, as the polled
// socket the relay link (Net/PolledRelayTransport.cs) and the automation dial-out
// (Automation/DialTransport.cs) use. Main thread only.

using K2C.Mod.Net;

namespace K2C.Mod.Web.Net
{
    internal sealed class BrowserSocket : IPolledSocket
    {
        private int _id;

        /// <summary>The library's id of this socket; 0 before Open.</summary>
        public int Id => _id;

        public void Open(string url, int maxQueued)
        {
            if (_id != 0) WsNative.K2C_WsFree(_id);
            _id = WsNative.K2C_WsOpen(url, maxQueued);
        }

        public int State => _id != 0 ? WsNative.K2C_WsState(_id) : -1;

        public bool SendText(string text) => _id != 0 && WsNative.K2C_WsSendText(_id, text ?? "") != 0;

        public bool SendBinary(byte[] data) =>
            _id != 0 && data != null && WsNative.K2C_WsSendBinary(_id, data, data.Length) != 0;

        public long BufferedAmount => _id != 0 ? WsNative.K2C_WsBufferedAmount(_id) : -1;

        public bool Close(int code, string reason) => _id != 0 && WsNative.K2C_WsClose(_id, code, reason ?? "") != 0;

        public int NextKind() => _id != 0 ? WsNative.K2C_WsNextKind(_id) : -1;

        public int NextLength() => _id != 0 ? WsNative.K2C_WsNextLength(_id) : -1;

        public int NextCode() => _id != 0 ? WsNative.K2C_WsNextCode(_id) : 0;

        public int Take(byte[] buffer) => _id != 0 && buffer != null ? WsNative.K2C_WsTake(_id, buffer, buffer.Length) : -1;

        public int Skip() => _id != 0 ? WsNative.K2C_WsSkip(_id) : 0;

        /// <summary>Message bytes the page holds for this socket.</summary>
        public int Queued => _id != 0 ? WsNative.K2C_WsQueued(_id) : -1;

        public void Free()
        {
            if (_id == 0) return;
            WsNative.K2C_WsFree(_id);
            _id = 0;
        }
    }
}
