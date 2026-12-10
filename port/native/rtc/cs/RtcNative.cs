// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// C# side of port/native/rtc/k2c_rtc.h: one WebRTC data channel to one peer, polled.
//
// Written to be compiled unchanged into the mod (port/mod/K2C.Mod, netstandard2.1, C# 9) for the IL2CPP
// Android build and the Mono rig, and into the desktop tests (tests/rtc). Hence:
//   - only DllImport of the shim's own functions, Cdecl, with blittable arguments (int, byte[],
//     out int); strings cross as NUL-terminated UTF-8 byte arrays;
//   - no delegates, no callbacks, no unsafe code: the native side queues, the caller polls;
//   - the library name is "k2c_rtc": libk2c_rtc.so in the APK's lib/<abi>/, k2c_rtc.dll beside
//     the program or in <Data>/Plugins/x86_64/ on the rig. Define K2C_RTC_INTERNAL to bind to
//     "__Internal" instead, for an IL2CPP build that links the static library into libil2cpp.so.
// Not thread-safe per connection: use one connection from one thread (the game's main thread).

using System;
using System.Runtime.InteropServices;
using System.Text;

namespace K2C.Mod.Net
{
    /// <summary>The shim's functions and constants, one to one (see k2c_rtc.h for the meaning).</summary>
    public static class RtcNative
    {
#if K2C_RTC_INTERNAL
        public const string Library = "__Internal";
#else
        public const string Library = "k2c_rtc";
#endif
        public const int AbiVersion = 1;

        public const int MaxMessage = 65536;
        public const int MaxSdp = 16384;

        public const int Ok = 0;
        public const int EInvalid = -1;
        public const int EState = -2;
        public const int ETooLarge = -3;
        public const int EFull = -4;
        public const int ESmall = -5;
        public const int EFailed = -6;
        public const int ELimit = -7;

        public const int EvDescription = 1;
        public const int EvOpen = 2;
        public const int EvMessage = 3;
        public const int EvClosed = 4;
        public const int EvError = 5;
        public const int EvBufferedLow = 6;
        public const int EvState = 7;

        public const int SdpOffer = 1;
        public const int SdpAnswer = 2;
        public const int SdpPartial = 0x100;

        public const int ClosedChannel = 1;
        public const int ClosedFailed = 2;
        public const int ClosedLocal = 3;
        public const int ClosedOverflow = 4;
        public const int ClosedProtocol = 5;

        public const int ErrOversize = 1;
        public const int ErrOverflow = 2;
        public const int ErrProtocol = 3;
        public const int ErrChannel = 4;
        public const int ErrMemory = 5;

        public const int LimitConnections = 1;
        public const int LimitMessage = 2;
        public const int LimitQueuedBytes = 3;
        public const int LimitQueuedEvents = 4;
        public const int LimitBuffered = 5;
        public const int LimitSdp = 6;

        [DllImport(Library, EntryPoint = "k2c_rtc_version", CallingConvention = CallingConvention.Cdecl)]
        public static extern int Version();

        [DllImport(Library, EntryPoint = "k2c_rtc_limits", CallingConvention = CallingConvention.Cdecl)]
        public static extern int Limits(int which);

        [DllImport(Library, EntryPoint = "k2c_rtc_create", CallingConvention = CallingConvention.Cdecl)]
        public static extern int Create([In] byte[] stun, [In] byte[] bind, int portMin, int portMax, int flags);

        [DllImport(Library, EntryPoint = "k2c_rtc_offer", CallingConvention = CallingConvention.Cdecl)]
        public static extern int Offer(int handle);

        [DllImport(Library, EntryPoint = "k2c_rtc_set_remote", CallingConvention = CallingConvention.Cdecl)]
        public static extern int SetRemote(int handle, [In] byte[] sdp, [In] byte[] type);

        [DllImport(Library, EntryPoint = "k2c_rtc_flush_description", CallingConvention = CallingConvention.Cdecl)]
        public static extern int FlushDescription(int handle);

        [DllImport(Library, EntryPoint = "k2c_rtc_send", CallingConvention = CallingConvention.Cdecl)]
        public static extern int Send(int handle, [In] byte[] data, int size);

        [DllImport(Library, EntryPoint = "k2c_rtc_buffered", CallingConvention = CallingConvention.Cdecl)]
        public static extern int Buffered(int handle);

        [DllImport(Library, EntryPoint = "k2c_rtc_set_low_threshold", CallingConvention = CallingConvention.Cdecl)]
        public static extern int SetLowThreshold(int handle, int bytes);

        [DllImport(Library, EntryPoint = "k2c_rtc_next", CallingConvention = CallingConvention.Cdecl)]
        public static extern int Next(int handle, [Out] byte[] buffer, int capacity, out int size, out int code);

        [DllImport(Library, EntryPoint = "k2c_rtc_selected_pair", CallingConvention = CallingConvention.Cdecl)]
        public static extern int SelectedPair(int handle, [Out] byte[] buffer, int capacity);

        [DllImport(Library, EntryPoint = "k2c_rtc_close", CallingConvention = CallingConvention.Cdecl)]
        public static extern int Close(int handle);

        [DllImport(Library, EntryPoint = "k2c_rtc_destroy", CallingConvention = CallingConvention.Cdecl)]
        public static extern int Destroy(int handle);

        /// <summary>A string as NUL-terminated UTF-8, or null for null or "".</summary>
        public static byte[] Utf8z(string text)
        {
            if (string.IsNullOrEmpty(text)) return null;
            var bytes = new byte[Encoding.UTF8.GetByteCount(text) + 1];
            Encoding.UTF8.GetBytes(text, 0, text.Length, bytes, 0);
            return bytes;
        }

        public static string ErrorName(int code)
        {
            switch (code)
            {
                case EInvalid: return "invalid";
                case EState: return "state";
                case ETooLarge: return "too large";
                case EFull: return "full";
                case ESmall: return "buffer too small";
                case EFailed: return "failed";
                case ELimit: return "limit";
                default: return code.ToString();
            }
        }
    }

    /// <summary>One event taken from a connection. Data is only valid until the next Poll.</summary>
    public struct RtcEvent
    {
        public int Kind;
        public int Code;
        public int Size;
    }

    /// <summary>
    /// One connection: a thin owner of a handle with a reusable receive buffer. Every method returns
    /// the shim's result code; nothing here allocates per message except Description().
    /// </summary>
    public sealed class RtcConnection : IDisposable
    {
        private int _handle;
        private readonly byte[] _buffer = new byte[RtcNative.MaxMessage];

        private RtcConnection(int handle)
        {
            _handle = handle;
        }

        public int Handle => _handle;

        /// <summary>The bytes of the last event taken by Poll (Size of them are valid).</summary>
        public byte[] Data => _buffer;

        /// <summary>A new connection, or null with the error in <paramref name="error"/>.</summary>
        public static RtcConnection Create(string stun, string bind, int portMin, int portMax, out int error)
        {
            var handle = RtcNative.Create(RtcNative.Utf8z(stun), RtcNative.Utf8z(bind), portMin, portMax, 0);
            error = handle > 0 ? RtcNative.Ok : handle;
            return handle > 0 ? new RtcConnection(handle) : null;
        }

        public int Offer() => RtcNative.Offer(_handle);

        public int SetRemote(string sdp, bool isOffer)
        {
            var bytes = RtcNative.Utf8z(sdp);
            if (bytes == null) return RtcNative.EInvalid;
            if (bytes.Length - 1 > RtcNative.MaxSdp) return RtcNative.ETooLarge;
            return RtcNative.SetRemote(_handle, bytes, RtcNative.Utf8z(isOffer ? "offer" : "answer"));
        }

        public int FlushDescription() => RtcNative.FlushDescription(_handle);

        /// <summary>Send size bytes from the start of data.</summary>
        public int Send(byte[] data, int size) => RtcNative.Send(_handle, data, size);

        public int Buffered() => RtcNative.Buffered(_handle);

        public int SetLowThreshold(int bytes) => RtcNative.SetLowThreshold(_handle, bytes);

        /// <summary>Take the next event: true with it in <paramref name="e"/>, false when there is none.</summary>
        public bool Poll(out RtcEvent e)
        {
            e = default;
            var kind = RtcNative.Next(_handle, _buffer, _buffer.Length, out e.Size, out e.Code);
            if (kind <= 0)
            {
                // ESmall cannot happen: the buffer holds the largest event the shim makes.
                e.Kind = kind;
                return false;
            }
            e.Kind = kind;
            return true;
        }

        /// <summary>The text of the last event (a description or an error).</summary>
        public string Text(RtcEvent e) => Encoding.UTF8.GetString(_buffer, 0, e.Size);

        /// <summary>"local candidate\nremote candidate", or null while none is selected.</summary>
        public string SelectedPair()
        {
            var bytes = new byte[1024];
            var length = RtcNative.SelectedPair(_handle, bytes, bytes.Length);
            return length > 0 ? Encoding.ASCII.GetString(bytes, 0, length) : null;
        }

        public int Close() => _handle > 0 ? RtcNative.Close(_handle) : RtcNative.EInvalid;

        public void Dispose()
        {
            if (_handle > 0) RtcNative.Destroy(_handle);
            _handle = 0;
        }
    }
}
