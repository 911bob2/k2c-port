// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using System.Security.Cryptography;
using System.Text;

namespace K2C.Mod.Automation
{
    /// <summary>
    /// The value that switches the automation channel on, and the check of a client's token
    /// against it. Two forms:
    ///
    ///   &lt;port&gt;:&lt;token&gt;              the token itself. Desktop only: the value is an
    ///                                 environment variable of the game process, which nobody
    ///                                 else reads.
    ///   &lt;port&gt;:sha256=&lt;64 hex&gt;      the SHA-256 of the token (UTF-8). The only form taken
    ///                                 on Android, where the value is a system property that
    ///                                 every app on the device can read, and in a browser, where
    ///                                 it comes from the page that every script on it can read:
    ///                                 knowing it does not let anybody in.
    ///
    /// In a browser the port is the runner's: the game dials it (<see cref="DialTransport"/>).
    ///
    /// Port 0 means "no listener": the gate is set for something else that checks the same token
    /// (the saves screen's test actions).
    /// </summary>
    public sealed class Gate
    {
        public const string HashPrefix = "sha256=";

        private readonly byte[] _hash;

        /// <summary>The loopback port to listen on; 0 for no listener.</summary>
        public int Port { get; }

        /// <summary>True when the gate value held a hash, not the token.</summary>
        public bool Hashed { get; }

        private Gate(int port, byte[] hash, bool hashed)
        {
            Port = port;
            _hash = hash;
            Hashed = hashed;
        }

        /// <summary>Parses a gate value; null with <paramref name="error"/> set when it is not usable.</summary>
        public static Gate Parse(string value, bool hashedOnly, out string error)
        {
            error = null;
            value = (value ?? "").Trim();
            var colon = value.IndexOf(':');
            if (colon <= 0 || colon == value.Length - 1 || !IsDigits(value, colon) ||
                !int.TryParse(value.Substring(0, colon), out var port) || port < 0 || port > 65535)
            {
                error = "the value must be <port>:<token> or <port>:" + HashPrefix + "<SHA-256 of the token, hex>";
                return null;
            }
            var secret = value.Substring(colon + 1);
            if (secret.StartsWith(HashPrefix, StringComparison.Ordinal))
            {
                var hash = FromHex(secret.Substring(HashPrefix.Length));
                if (hash == null || hash.Length != 32)
                {
                    error = "after " + HashPrefix + " there must be 64 hex digits";
                    return null;
                }
                return new Gate(port, hash, true);
            }
            if (hashedOnly)
            {
                error = "here the value must be <port>:" + HashPrefix + "<SHA-256 of the token, hex>: every app on the device can read it, so it must not hold the token itself";
                return null;
            }
            return new Gate(port, Sha256(secret), false);
        }

        /// <summary>True when <paramref name="token"/> is the token this gate was set with.</summary>
        public bool Accepts(string token)
        {
            if (string.IsNullOrEmpty(token) || token.Length > 256) return false;
            var given = Sha256(token);
            var difference = 0;                      // every byte is looked at, whatever the outcome
            for (var i = 0; i < _hash.Length; i++) difference |= _hash[i] ^ given[i];
            return difference == 0;
        }

        /// <summary>The hashed gate value for a port and token (what the tools write on a device).</summary>
        public static string HashedValue(int port, string token) => port + ":" + HashPrefix + ToHex(Sha256(token));

        private static bool IsDigits(string text, int length)
        {
            for (var i = 0; i < length; i++)
                if (text[i] < '0' || text[i] > '9') return false;
            return true;
        }

        private static byte[] Sha256(string text)
        {
            // The class itself, not SHA256.Create(): that goes through a name lookup, which a
            // stripped build may not keep.
            using (var sha = new SHA256Managed()) return sha.ComputeHash(Encoding.UTF8.GetBytes(text));
        }

        private static string ToHex(byte[] bytes)
        {
            var text = new StringBuilder(bytes.Length * 2);
            foreach (var value in bytes) text.Append(value.ToString("x2"));
            return text.ToString();
        }

        private static byte[] FromHex(string text)
        {
            if (text.Length % 2 != 0) return null;
            var bytes = new byte[text.Length / 2];
            for (var i = 0; i < bytes.Length; i++)
            {
                int high = Nibble(text[2 * i]), low = Nibble(text[2 * i + 1]);
                if (high < 0 || low < 0) return null;
                bytes[i] = (byte)(high << 4 | low);
            }
            return bytes;
        }

        private static int Nibble(char c) =>
            c >= '0' && c <= '9' ? c - '0' : c >= 'a' && c <= 'f' ? c - 'a' + 10 : c >= 'A' && c <= 'F' ? c - 'A' + 10 : -1;
    }
}
