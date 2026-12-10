// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// A STUN server for the native tests, just enough of RFC 8489: a Binding request on 127.0.0.1 is
// answered with the sender's address as XOR-MAPPED-ADDRESS and a FINGERPRINT. The library's
// server-reflexive candidate is then a loopback address, so a test can offer server-reflexive
// candidates only and still connect without any network.

using System;
using System.Net;
using System.Net.Sockets;
using System.Threading;

internal sealed class StunServer : IDisposable
{
    private const uint Cookie = 0x2112A442;
    private readonly UdpClient _socket;
    private readonly Thread _thread;
    private volatile bool _stop;
    public int Answered;

    public StunServer()
    {
        _socket = new UdpClient(new IPEndPoint(IPAddress.Loopback, 0));
        _socket.Client.ReceiveTimeout = 200;
        _thread = new Thread(Run) { IsBackground = true, Name = "test STUN" };
        _thread.Start();
    }

    public int Port => ((IPEndPoint)_socket.Client.LocalEndPoint).Port;

    private void Run()
    {
        while (!_stop)
        {
            byte[] request;
            var from = new IPEndPoint(IPAddress.Any, 0);
            try
            {
                request = _socket.Receive(ref from);
            }
            catch (SocketException)
            {
                continue;
            }
            catch (ObjectDisposedException)
            {
                return;
            }
            if (request.Length < 20 || request[0] != 0x00 || request[1] != 0x01 || BigEndian(request, 4) != Cookie) continue;
            var reply = Answer(request, from);
            try
            {
                _socket.Send(reply, reply.Length, from);
                Interlocked.Increment(ref Answered);
            }
            catch (Exception)
            {
                // the test is over
            }
        }
    }

    private static byte[] Answer(byte[] request, IPEndPoint from)
    {
        var address = from.Address.MapToIPv4().GetAddressBytes();
        var reply = new byte[20 + 12 + 8];
        reply[0] = 0x01;
        reply[1] = 0x01;                                    // Binding success response
        Put16(reply, 2, (ushort)(reply.Length - 20));
        Buffer.BlockCopy(request, 4, reply, 4, 16);          // cookie and transaction id
        Put16(reply, 20, 0x0020);                             // XOR-MAPPED-ADDRESS
        Put16(reply, 22, 8);
        reply[25] = 0x01;                                     // IPv4
        Put16(reply, 26, (ushort)(from.Port ^ (Cookie >> 16)));
        for (var i = 0; i < 4; i++) reply[28 + i] = (byte)(address[i] ^ reply[4 + i]);
        Put16(reply, 32, 0x8028);                             // FINGERPRINT
        Put16(reply, 34, 4);
        var crc = Crc32(reply, 32) ^ 0x5354554E;
        for (var i = 0; i < 4; i++) reply[36 + i] = (byte)(crc >> (24 - 8 * i));
        return reply;
    }

    private static uint BigEndian(byte[] b, int at) => (uint)(b[at] << 24 | b[at + 1] << 16 | b[at + 2] << 8 | b[at + 3]);

    private static void Put16(byte[] b, int at, ushort value)
    {
        b[at] = (byte)(value >> 8);
        b[at + 1] = (byte)value;
    }

    private static uint Crc32(byte[] data, int count)
    {
        var crc = 0xFFFFFFFFu;
        for (var i = 0; i < count; i++)
        {
            crc ^= data[i];
            for (var k = 0; k < 8; k++) crc = (crc & 1) != 0 ? (crc >> 1) ^ 0xEDB88320u : crc >> 1;
        }
        return ~crc;
    }

    public void Dispose()
    {
        _stop = true;
        _socket.Dispose();
        _thread.Join(1000);
    }
}
