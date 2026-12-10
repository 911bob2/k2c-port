// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

// One WebRTC connection as the direct path uses it, and the factory that makes them. The real one
// is the native shim (port/native/rtc, RtcNative); the unit tests also plug in an in-memory one. The
// browser build will add a jslib behind the same interface. No Unity or game types.

using System;

namespace K2C.Mod.Net.Direct
{
    public interface IRtcChannel
    {
        int Offer();
        int SetRemote(string sdp, bool isOffer);
        int FlushDescription();
        /// <summary>Sends the first <paramref name="size"/> bytes of <paramref name="data"/>: 0, or an RtcNative error.</summary>
        int Send(byte[] data, int size);
        int Buffered();
        /// <summary>The next event, its data in <see cref="Data"/> (valid until the next call).</summary>
        bool Poll(out RtcEvent e);
        byte[] Data { get; }
        string SelectedPair();
        /// <summary>Close and free (no event afterwards). Called once.</summary>
        void Dispose();
    }

    public interface IRtcFactory
    {
        /// <summary>A new connection, or null with <paramref name="error"/>.</summary>
        IRtcChannel Create(string stun, string bind, out string error);
    }

    /// <summary>The native shim. <see cref="TryLoad"/> says whether the library is there at all.</summary>
    public sealed class NativeRtcFactory : IRtcFactory
    {
        private static int _loaded; // 0 not tried, 1 loaded, -1 missing
        private static string _loadError = "";

        public static string LoadError => _loadError;

        /// <summary>
        /// Whether the native library is present and of the expected ABI. Tried once per process;
        /// a build or platform without it answers false and the game plays on the relay.
        /// </summary>
        public static bool TryLoad()
        {
            if (_loaded != 0) return _loaded > 0;
            try
            {
                var abi = RtcNative.Version();
                _loaded = abi == RtcNative.AbiVersion ? 1 : -1;
                if (_loaded < 0) _loadError = "ABI " + abi + ", expected " + RtcNative.AbiVersion;
            }
            catch (Exception error)
            {
                // DllNotFoundException, EntryPointNotFoundException, or a platform without P/Invoke.
                _loaded = -1;
                _loadError = error.GetType().Name + ": " + error.Message;
            }
            return _loaded > 0;
        }

        public IRtcChannel Create(string stun, string bind, out string error)
        {
            error = null;
            if (!TryLoad())
            {
                error = "library: " + _loadError;
                return null;
            }
            var connection = RtcConnection.Create(stun, bind, 0, 0, out var code);
            if (connection == null)
            {
                error = "create: " + RtcNative.ErrorName(code);
                return null;
            }
            return new Native(connection);
        }

        private sealed class Native : IRtcChannel
        {
            private readonly RtcConnection _c;

            public Native(RtcConnection connection)
            {
                _c = connection;
            }

            public int Offer() => _c.Offer();
            public int SetRemote(string sdp, bool isOffer) => _c.SetRemote(sdp, isOffer);
            public int FlushDescription() => _c.FlushDescription();
            public int Send(byte[] data, int size) => _c.Send(data, size);
            public int Buffered() => _c.Buffered();
            public bool Poll(out RtcEvent e) => _c.Poll(out e);
            public byte[] Data => _c.Data;
            public string SelectedPair() => _c.SelectedPair();

            public void Dispose()
            {
                // The stream is reset first (a browser's channel learns of the close that way), then
                // everything is torn down at once; the peer sees its closed event within milliseconds.
                _c.Close();
                _c.Dispose();
            }
        }
    }
}
