// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

// One peer's link over two paths (the relay, and at times one direct data channel): an ordered,
// reliable, exactly-once stream of frames each way, whichever path carries them and however often
// that changes. The protocol, its state machines and the reasons for every bound are in
// docs/research/direct-path-links.md. Main thread only: no threads, no timers, no clock of its
// own (the caller passes "now" in milliseconds); no allocation per frame once its buffers have
// grown. No Unity, game or other K2C types.

using System;

namespace K2C.Mod.Net.Links
{
    public enum LinkPath
    {
        Relay = 1,
        Direct = 2,
    }

    public enum DirectState
    {
        /// <summary>No direct path attached.</summary>
        None,
        /// <summary>Attached, the channel not open yet.</summary>
        Opening,
        /// <summary>Open; waiting for the first PROBE_REPLY (a round trip proves both directions).</summary>
        Confirming,
        /// <summary>Confirmed: this side sends its frames on it.</summary>
        Up,
        /// <summary>Given up on (closed, failed, silent, replaced); never used again.</summary>
        Dead,
    }

    /// <summary>Counters and the largest buffers seen; for logs, the network panel and the tests.</summary>
    public sealed class LinkStats
    {
        public long FramesSent, FramesDelivered, PlainSent, PlainDelivered;
        public long DataPayloadBytes, DataHeaderBytes, RetransmittedFrames, RetransmittedBytes;
        public long ControlFrames, ControlBytes;
        public long RelayWireBytes, DirectWireBytes, RelayFrames, DirectFrames;
        public long DuplicatesReceived, ProbesIgnored;
        public long SwitchesToDirect, SwitchesToRelay, DirectAttached, DirectDeaths;
        /// <summary>LDATA this side put on a direct path (wire bytes), and LDATA that arrived on one or on the relay.</summary>
        public long DirectDataFrames, DirectDataBytes, DirectDataReceived, RelayDataReceived;
        public long MaxRetainedBytes, MaxRetainedFrames, MaxReorderBytes, MaxReorderFrames;
        public long MaxOutputBytes, MaxRelayInflightBytes, MaxRelayInflightFrames, MaxDirectInflightBytes;
        public long LastRttMs = -1;
        /// <summary>Wire bytes that arrived from the peer on each path (every frame, plain or link; the network overlay's rates).</summary>
        public long RelayWireBytesIn, DirectWireBytesIn;
        /// <summary>PROBEs this side sent on direct paths, and replies to them that came back (any attempt).</summary>
        public long ProbesSent, ProbeReplies;
    }

    public sealed class PeerLink
    {
        private readonly LinkConfig _cfg;
        private readonly ILinkPath _relay;
        private readonly byte[] _ctl = new byte[32]; // ACK, PROBE, PROBE_REPLY, PATH, LEND (the largest: PROBE, 17)
        private long _now;

        public readonly LinkStats Stats = new LinkStats();

        // ---- lifecycle ---------------------------------------------------------------------
        private bool _ended;
        private byte _endCode, _peerEndCode;
        private bool _numbering;      // this side numbers what it sends
        private bool _rxNumbered;     // the peer has begun numbering
        private bool _active;         // either of the two: link frames may flow

        // ---- sender ------------------------------------------------------------------------
        private readonly SendRing _ring;
        private long _nextSeq = 1;    // sequence number of the next frame given to Send
        private long _acked;          // highest sequence number the peer has acknowledged
        private long _nextTx = 1;     // next sequence number to put on the current path
        private long _highestTx;      // highest sequence number ever put on a path
        private long _txBytes;        // wire bytes of (_acked, _nextTx)
        private LinkPath _sendPath = LinkPath.Relay;
        private readonly IntFifo _relayTx = new IntFifo(); // wire sizes of LDATA on the relay, not yet reported arrived
        private long _relayTxCount, _relayReported, _relayInflightBytes;
        private long _ackWaitSince;
        private long _lastRelaySend;

        // ---- receiver ----------------------------------------------------------------------
        private long _next = 1;       // next sequence number to deliver
        private readonly ReorderTable _reorder = new ReorderTable();
        private readonly OutputQueue _out = new OutputQueue();
        private long _relayRxCount;   // LDATA that arrived through the relay (reported in ACK)
        private long _relayExpect = 1;// the relay may carry this sequence number next (or one already delivered)
        private long _relayDups;      // duplicates in the current relay round
        private bool _peerOnDirect;   // the peer's last PATH said direct
        private int _peerDirectSwitches, _directAttachments;
        private bool _ackDueRelay, _ackDueDirect, _ackNow;
        private long _bytesSinceAck;
        private long _lastAckRelay = long.MinValue / 4, _lastAckDirect = long.MinValue / 4;
        private long _lastRelayRx, _lastDirectRx, _lastAnyRx;
        private long _relayFirstAfterDirect = -1;

        // ---- direct path -------------------------------------------------------------------
        private ILinkPath _direct, _lastDeadDirect;
        private DirectState _dState = DirectState.None;
        private string _dEndReason;
        private long _dAttachedAt, _dUpAt, _dLastProbe, _dLastReplySent = long.MinValue / 4;
        private int _dGeneration, _probeCount;
        private long _dExpect;        // this direct path may carry this sequence number next; 0 = nothing yet
        private long _dDups;
        private long _dFirstSent, _dLastSent; // first and last sequence number this side put on the current direct path
        private long _dFirstRx;       // first sequence number that arrived on it

        public PeerLink(ILinkPath relay, LinkConfig config, long now)
        {
            _relay = relay ?? throw new ArgumentNullException(nameof(relay));
            _cfg = (config ?? new LinkConfig()).Clone();
            _cfg.Validate();
            _now = now;
            _ring = new SendRing((long)_cfg.MaxRetainedBytes + (long)_cfg.MaxRetainedFrames * LinkWire.DataHeader);
            _lastRelaySend = now;
        }

        // ---- state for the caller ----------------------------------------------------------

        public LinkConfig Config => _cfg;
        public bool Ended => _ended;
        /// <summary>Why it ended (<see cref="LinkWire.EndName"/>); for "peer_ended" the peer's own reason follows after a colon.</summary>
        public string EndReason => !_ended ? null :
            _endCode == LinkWire.EndPeerEnded ? "peer_ended:" + LinkWire.EndName(_peerEndCode) : LinkWire.EndName(_endCode);
        public byte EndCode => _endCode;
        public byte PeerEndCode => _peerEndCode;
        public bool Numbering => _numbering;
        public bool PeerNumbering => _rxNumbered;
        public LinkPath SendPath => _sendPath;
        public bool PeerOnDirect => _peerOnDirect;

        /// <summary>Milliseconds since anything last arrived from the peer on either path; -1 before the first frame.</summary>
        public long LastReceiveAgeMs => _anyRx ? Math.Max(0, _now - _lastAnyRx) : -1;
        private bool _anyRx;
        public DirectState DirectState => _dState;
        public string DirectEndReason => _dEndReason;

        /// <summary>Frames given to <see cref="Send"/> and not yet acknowledged, payload bytes (WatchFeed paces on this).</summary>
        public long UnackedBytes => _ended ? 0 : _ring.PayloadBytes;
        public int UnackedFrames => _ended ? 0 : _ring.Count;
        public long ReorderBytes => _reorder.Bytes;
        public int ReorderFrames => _reorder.Count;
        public long OutputBytes => _out.Bytes;
        public int OutputFrames => _out.Count;
        public long RelayInflightBytes => _relayInflightBytes;
        public int RelayInflightFrames => _relayTx.Count;
        /// <summary>
        /// While sending directly: wire bytes sent and not acknowledged since the last switch,
        /// including relay frames still in flight from before it (the direct window counts those too).
        /// </summary>
        public long DirectInflightBytes => _sendPath == LinkPath.Direct ? _txBytes : 0;
        public long NextToDeliver => _next;
        public long Acked => _acked;
        public long NextSeq => _nextSeq;

        private bool OutputFull => _out.Bytes >= _cfg.MaxOutputBytes || _out.Count >= _cfg.MaxOutputFrames;

        // ---- calls from the owner ----------------------------------------------------------

        /// <summary>
        /// Both sides have exchanged LINK_CAPS: from now on this side numbers every frame. Before,
        /// <see cref="Send"/> puts frames on the relay as they are (today's behaviour).
        /// </summary>
        public void EnableNumbering()
        {
            if (_ended || _numbering) return;
            _numbering = true;
            Activate();
        }

        /// <summary>
        /// One frame for the peer (a game packet piece or a session frame, at most
        /// <see cref="LinkWire.MaxFrame"/> bytes). Copied; the caller may reuse its buffer. False
        /// when the link has ended (or ends now because of this frame: "backlog").
        /// </summary>
        public bool Send(byte[] frame, int offset, int count)
        {
            if (frame == null) throw new ArgumentNullException(nameof(frame));
            if (count <= 0 || count > LinkWire.MaxFrame || offset < 0 || offset + count > frame.Length)
                throw new ArgumentException("frame of " + count + " bytes; 1 to " + LinkWire.MaxFrame + " allowed");
            if (_ended) return false;
            if (!_numbering)
            {
                if (LinkWire.IsLinkKind(frame[offset])) throw new ArgumentException("a link frame kind sent as a plain frame");
                if (!_relay.Send(frame, offset, count)) return false;
                _lastRelaySend = _now;
                Stats.PlainSent++;
                Stats.RelayFrames++;
                Stats.RelayWireBytes += count;
                return true;
            }
            if (_nextSeq > uint.MaxValue)
            {
                End(LinkWire.EndSeqExhausted, true);
                return false;
            }
            if (_ring.Count + 1 > _cfg.MaxRetainedFrames || _ring.PayloadBytes + count > _cfg.MaxRetainedBytes)
            {
                End(LinkWire.EndBacklog, true);
                return false;
            }
            if (_ring.Count == 0) _ackWaitSince = _now;
            _ring.Append((uint)_nextSeq, frame, offset, count);
            _nextSeq++;
            Stats.FramesSent++;
            if (_ring.PayloadBytes > Stats.MaxRetainedBytes) Stats.MaxRetainedBytes = _ring.PayloadBytes;
            if (_ring.Count > Stats.MaxRetainedFrames) Stats.MaxRetainedFrames = _ring.Count;
            Transmit();
            return true;
        }

        public bool Send(byte[] frame) => Send(frame, 0, frame.Length);

        /// <summary>A signalling frame (LINK_CAPS, RTC_*): on the relay, unnumbered, never retained.</summary>
        public bool SendSignal(byte[] frame, int offset, int count)
        {
            if (count <= 0 || count > LinkWire.MaxWire || !LinkWire.IsSignal(frame[offset]))
                throw new ArgumentException("not a signalling frame");
            if (_ended || !_relay.Send(frame, offset, count)) return false;
            _lastRelaySend = _now;
            Stats.ControlFrames++;
            Stats.ControlBytes += count;
            Stats.RelayFrames++;
            Stats.RelayWireBytes += count;
            return true;
        }

        /// <summary>
        /// A new direct path for this peer (one negotiated attempt). Replaces any current one,
        /// which is then dead. Refused (and closed) before numbering, after the end, and for a
        /// path that already died here: a path is never resumed, only replaced.
        /// </summary>
        public bool AttachDirect(ILinkPath path)
        {
            if (path == null) throw new ArgumentNullException(nameof(path));
            if (_ended || !_active || ReferenceEquals(path, _lastDeadDirect) || ReferenceEquals(path, _direct))
            {
                if (!ReferenceEquals(path, _direct)) path.Close();
                return false;
            }
            if (_direct != null) DirectDead("replaced");
            _direct = path;
            _dState = DirectState.Opening;
            _dEndReason = null;
            _dAttachedAt = _now;
            _dGeneration++;
            _probeCount = 0;
            _dExpect = 0;
            _dDups = 0;
            _dFirstSent = _dLastSent = _dFirstRx = 0;
            _directAttachments++;
            Stats.DirectAttached++;
            return true;
        }

        /// <summary>The next delivered frame: <paramref name="array"/>[<paramref name="offset"/>, +<paramref name="count"/>). The array is the caller's.</summary>
        public bool TryTake(out byte[] array, out int offset, out int count) => _out.TryPop(out array, out offset, out count);

        /// <summary>Ends the link (peer left, session over). <paramref name="tellPeer"/>: send LEND on the relay first.</summary>
        public void Close(bool tellPeer) => End(LinkWire.EndClosed, tellPeer);

        /// <summary>Once per frame: reads both paths, sends what the windows allow, probes, acknowledges, checks the timers.</summary>
        public void Tick(long now)
        {
            if (now > _now) _now = now;
            if (_ended) return;
            if (!_relay.IsUp)
            {
                End(LinkWire.EndRelayLost, false);
                return;
            }
            for (var i = 0; i < _cfg.MaxFramesPerTick && !OutputFull; i++)
            {
                if (!_relay.TryReceive(out var frame)) break;
                OnRelayFrame(frame);
                if (_ended) return;
            }
            TickDirect();
            if (_ended) return;
            Transmit();
            TickAcks();
            if (_ring.Count > 0 && _now - _ackWaitSince >= _cfg.AckTimeoutMs)
            {
                End(LinkWire.EndAckTimeout, true);
                return;
            }
            if (_active && _now - _lastAnyRx >= _cfg.PeerSilenceMs) End(LinkWire.EndPeerSilent, true);
        }

        // ---- sending -----------------------------------------------------------------------

        private void Activate()
        {
            if (_active) return;
            _active = true;
            _lastAnyRx = _lastRelayRx = _now;
        }

        // Puts retained frames on the current path, in order, as far as its window allows.
        private void Transmit()
        {
            while (!_ended && _nextTx < _nextSeq)
            {
                _ring.Get((int)(_nextTx - _acked - 1), out var array, out var offset, out var wire);
                if (_sendPath == LinkPath.Relay)
                {
                    if (_relayTx.Count > 0 && (_relayTx.Count + 1 > _cfg.RelayWindowFrames ||
                                               _relayInflightBytes + wire > _cfg.RelayWindowBytes)) return;
                    if (!_relay.Send(array, offset, wire)) return;
                    _relayTx.Push(wire);
                    _relayTxCount++;
                    _relayInflightBytes += wire;
                    _lastRelaySend = _now;
                    Stats.RelayFrames++;
                    Stats.RelayWireBytes += wire;
                    if (_relayInflightBytes > Stats.MaxRelayInflightBytes) Stats.MaxRelayInflightBytes = _relayInflightBytes;
                    if (_relayTx.Count > Stats.MaxRelayInflightFrames) Stats.MaxRelayInflightFrames = _relayTx.Count;
                }
                else
                {
                    if (_txBytes > 0 && _txBytes + wire > _cfg.DirectWindowBytes) return;
                    if (_direct.Buffered > _cfg.DirectMaxBuffered) return;
                    if (!_direct.Send(array, offset, wire)) return;
                    if (_dFirstSent == 0) _dFirstSent = _nextTx;
                    _dLastSent = _nextTx;
                    Stats.DirectFrames++;
                    Stats.DirectWireBytes += wire;
                    Stats.DirectDataFrames++;
                    Stats.DirectDataBytes += wire;
                    if (_txBytes + wire > Stats.MaxDirectInflightBytes) Stats.MaxDirectInflightBytes = _txBytes + wire;
                }
                _txBytes += wire;
                if (_nextTx <= _highestTx)
                {
                    Stats.RetransmittedFrames++;
                    Stats.RetransmittedBytes += wire;
                }
                else
                {
                    _highestTx = _nextTx;
                    Stats.DataPayloadBytes += wire - LinkWire.DataHeader;
                    Stats.DataHeaderBytes += LinkWire.DataHeader;
                }
                _nextTx++;
            }
        }

        private bool SendControl(ILinkPath path, int length)
        {
            if (!path.Send(_ctl, 0, length)) return false;
            Stats.ControlFrames++;
            Stats.ControlBytes += length;
            if (ReferenceEquals(path, _relay))
            {
                _lastRelaySend = _now;
                Stats.RelayFrames++;
                Stats.RelayWireBytes += length;
            }
            else
            {
                Stats.DirectFrames++;
                Stats.DirectWireBytes += length;
            }
            return true;
        }

        private bool SendAck(ILinkPath path) =>
            SendControl(path, LinkWire.WriteAck(_ctl, (uint)(_next - 1), (uint)_relayRxCount));

        private void SendProbe()
        {
            _dLastProbe = _now;
            var nonce = (uint)((_dGeneration & 0xFFFF) << 16 | (++_probeCount & 0xFFFF));
            if (SendControl(_direct, LinkWire.WriteProbe(_ctl, nonce, (uint)_now, (uint)_dFirstSent, (uint)_dLastSent))) Stats.ProbesSent++;
        }

        private void TickAcks()
        {
            if (!_active) return;
            var force = _ackNow || _bytesSinceAck >= _cfg.AckBytes;
            if (_ackDueDirect)
            {
                if (_direct == null || (_dState != DirectState.Up && _dState != DirectState.Confirming))
                {
                    _ackDueDirect = false;
                    _ackDueRelay = true;
                }
                else if ((force || _now - _lastAckDirect >= _cfg.AckIntervalMs) && SendAck(_direct))
                {
                    _ackDueDirect = false;
                    _lastAckDirect = _now;
                }
            }
            if (_ackDueRelay && (force || _now - _lastAckRelay >= _cfg.AckIntervalMs) && SendAck(_relay))
            {
                _ackDueRelay = false;
                _lastAckRelay = _now;
            }
            if (!_ackDueDirect && !_ackDueRelay)
            {
                _ackNow = false;
                _bytesSinceAck = 0;
            }
            // The peer judges our direct path by what the relay shows of us (LinkConfig.RelayEvidenceMs).
            if (_now - _lastRelaySend >= _cfg.KeepaliveMs) SendAck(_relay);
        }

        // ---- receiving ---------------------------------------------------------------------

        private void Violation(byte code) => End(code, true);

        private void OnRelayFrame(byte[] frame)
        {
            if (frame.Length == 0) return; // nothing to read; RelayConnection skips these today
            if (frame.Length > LinkWire.MaxWire)
            {
                Violation(LinkWire.EndTooLarge);
                return;
            }
            _lastAnyRx = _lastRelayRx = _now;
            _anyRx = true;
            Stats.RelayWireBytesIn += frame.Length;
            if (_relayFirstAfterDirect < 0) _relayFirstAfterDirect = _now;
            var kind = frame[0];
            if (!LinkWire.IsLinkKind(kind))
            {
                if (LinkWire.IsSignal(kind) || !_rxNumbered)
                {
                    _out.Push(frame, 0, frame.Length);
                    Stats.PlainDelivered++;
                    NoteOutput();
                }
                else
                {
                    Violation(LinkWire.EndPlainAfterNumbered);
                }
                return;
            }
            switch (kind)
            {
                case LinkWire.KindData:
                    OnData(frame, LinkPath.Relay);
                    break;
                case LinkWire.KindAck:
                    OnAck(frame);
                    break;
                case LinkWire.KindPath:
                    OnPath(frame);
                    break;
                case LinkWire.KindEnd:
                    if (frame.Length < LinkWire.EndSize)
                    {
                        Violation(LinkWire.EndMalformed);
                        return;
                    }
                    _peerEndCode = frame[1];
                    End(LinkWire.EndPeerEnded, false);
                    break;
                default:
                    Violation(LinkWire.EndForeignKind); // PROBE and PROBE_REPLY belong to the direct path; 0x22 is unused
                    break;
            }
        }

        private void OnDirectFrame(byte[] frame)
        {
            if (frame.Length == 0)
            {
                Violation(LinkWire.EndMalformed);
                return;
            }
            if (frame.Length > LinkWire.MaxWire)
            {
                Violation(LinkWire.EndTooLarge);
                return;
            }
            _lastAnyRx = _lastDirectRx = _now;
            _anyRx = true;
            Stats.DirectWireBytesIn += frame.Length;
            _relayFirstAfterDirect = -1;
            switch (frame[0])
            {
                case LinkWire.KindData:
                    OnData(frame, LinkPath.Direct);
                    break;
                case LinkWire.KindAck:
                    OnAck(frame);
                    break;
                case LinkWire.KindProbe:
                    if (frame.Length < LinkWire.ProbeSize)
                    {
                        Violation(LinkWire.EndMalformed);
                        return;
                    }
                    // The channel is ordered: every frame the peer put on it before this PROBE has
                    // arrived by now, or the path lost it: its first one (which no gap check can
                    // see, the path's start being unknown here) or its tail (no later frame).
                    var firstSent = (long)LinkWire.ReadU32(frame, 9);
                    var lastSent = (long)LinkWire.ReadU32(frame, 13);
                    if (lastSent != 0 && (firstSent != _dFirstRx || lastSent >= _dExpect))
                    {
                        DirectDead("lost");
                        return;
                    }
                    if (_now - _dLastReplySent < _cfg.ProbeReplyMinGapMs)
                    {
                        Stats.ProbesIgnored++;
                        return;
                    }
                    _ctl[0] = LinkWire.KindProbeReply;
                    Buffer.BlockCopy(frame, 1, _ctl, 1, 8);
                    if (SendControl(_direct, LinkWire.ProbeReplySize)) _dLastReplySent = _now;
                    break;
                case LinkWire.KindProbeReply:
                    if (frame.Length < LinkWire.ProbeReplySize)
                    {
                        Violation(LinkWire.EndMalformed);
                        return;
                    }
                    var nonce = LinkWire.ReadU32(frame, 1);
                    if ((nonce >> 16) != (uint)(_dGeneration & 0xFFFF)) return; // a reply on an earlier attempt's path
                    var rtt = (uint)_now - LinkWire.ReadU32(frame, 5);
                    Stats.ProbeReplies++;
                    if (rtt < 600000) Stats.LastRttMs = rtt;
                    if (_dState == DirectState.Confirming) OnDirectConfirmed();
                    break;
                default:
                    Violation(LinkWire.EndForeignKind); // PATH, LEND, signalling and game frames travel on the relay
                    break;
            }
        }

        private void OnData(byte[] frame, LinkPath path)
        {
            if (frame.Length <= LinkWire.DataHeader)
            {
                Violation(LinkWire.EndMalformed);
                return;
            }
            long seq = LinkWire.ReadU32(frame, 1);
            if (seq == 0)
            {
                Violation(LinkWire.EndBadSeq);
                return;
            }
            // Each path is ordered and every honest sender puts increasing sequence numbers on it,
            // skipping only frames the receiver has acknowledged (so: delivered). Anything else
            // is a broken or hostile peer.
            if (path == LinkPath.Relay)
            {
                if (_peerOnDirect || seq < _relayExpect || (seq != _relayExpect && seq > _next))
                {
                    Violation(LinkWire.EndBadSeq);
                    return;
                }
                _relayExpect = seq + 1;
                _relayRxCount++;
                Stats.RelayDataReceived++;
                _ackDueRelay = true;
            }
            else
            {
                if (_dExpect == 0 && seq + _cfg.MaxReorderFrames < _next)
                {
                    Violation(LinkWire.EndBadSeq); // further back than any sender retains: invented
                    return;
                }
                if (_dExpect != 0 && (seq < _dExpect || (seq != _dExpect && seq > _next)))
                {
                    // The channel lost, repeated or reordered a frame. The relay can carry on: give
                    // up this path (the peer resends what we lack), keep the link.
                    DirectDead("out_of_order");
                    return;
                }
                if (_dExpect == 0) _dFirstRx = seq;
                _dExpect = seq + 1;
                Stats.DirectDataReceived++;
                _ackDueDirect = true;
            }
            Activate();
            _bytesSinceAck += frame.Length;
            if (seq < _next || _reorder.Contains(seq))
            {
                // A second copy: the peer resent after a path death what had already arrived. One
                // resend round (a relay round after PATH, or one direct path) holds at most what the
                // peer retains.
                Stats.DuplicatesReceived++;
                if (path == LinkPath.Relay)
                {
                    if (++_relayDups > _cfg.MaxReorderFrames) Violation(LinkWire.EndDupFlood);
                }
                else if (++_dDups > _cfg.MaxReorderFrames)
                {
                    DirectDead("dup_flood");
                }
                return;
            }
            if (seq - _next >= _cfg.MaxReorderFrames)
            {
                Violation(LinkWire.EndSeqAhead);
                return;
            }
            // The peer's plain frames all went on the relay before its first LDATA or PATH there.
            // Until the relay has shown that boundary, numbered frames from the direct path may
            // have overtaken plain ones still in the relay's queue: they wait.
            if (path == LinkPath.Relay && !_rxNumbered) _rxNumbered = true;
            if (seq == _next && _rxNumbered)
            {
                Deliver(frame);
                Flush();
                return;
            }
            if (_reorder.Bytes + frame.Length - LinkWire.DataHeader > _cfg.MaxReorderBytes)
            {
                Violation(LinkWire.EndReorderBytes);
                return;
            }
            _reorder.Put(seq, _next, frame);
            if (_reorder.Bytes > Stats.MaxReorderBytes) Stats.MaxReorderBytes = _reorder.Bytes;
            if (_reorder.Count > Stats.MaxReorderFrames) Stats.MaxReorderFrames = _reorder.Count;
        }

        private void Deliver(byte[] frame)
        {
            _out.Push(frame, LinkWire.DataHeader, frame.Length - LinkWire.DataHeader);
            _next++;
            Stats.FramesDelivered++;
        }

        private void Flush()
        {
            while (_reorder.Count > 0 && _reorder.TryTake(_next, out var held)) Deliver(held);
            NoteOutput();
        }

        private void NoteOutput()
        {
            if (_out.Bytes > Stats.MaxOutputBytes) Stats.MaxOutputBytes = _out.Bytes;
        }

        private void OnAck(byte[] frame)
        {
            if (frame.Length < LinkWire.AckSize)
            {
                Violation(LinkWire.EndMalformed);
                return;
            }
            long ack = LinkWire.ReadU32(frame, 1);
            long relayCount = LinkWire.ReadU32(frame, 5);
            if (ack > _highestTx || relayCount > _relayTxCount)
            {
                Violation(LinkWire.EndBadAck);
                return;
            }
            // Either path may carry an older ACK after a newer one: both values only ever grow.
            while (_relayReported < relayCount)
            {
                _relayInflightBytes -= _relayTx.Pop();
                _relayReported++;
            }
            if (ack <= _acked) return;
            for (var seq = _acked + 1; seq <= ack; seq++)
            {
                if (seq < _nextTx) _txBytes -= _ring.WireLength(0);
                _ring.PopFront();
            }
            _acked = ack;
            if (_nextTx <= _acked) _nextTx = _acked + 1;
            _ackWaitSince = _now;
        }

        private void OnPath(byte[] frame)
        {
            if (frame.Length < LinkWire.PathSize)
            {
                Violation(LinkWire.EndMalformed);
                return;
            }
            long first = LinkWire.ReadU32(frame, 2);
            if (!_rxNumbered)
            {
                // PATH is a numbering sender's frame: the peer's plain frames are all behind us.
                _rxNumbered = true;
                Flush();
            }
            if (frame[1] == LinkWire.PathDirect)
            {
                // The peer can only have confirmed a direct path that we attached and answered on.
                if (_peerOnDirect || _peerDirectSwitches >= _directAttachments)
                {
                    Violation(LinkWire.EndBadPath);
                    return;
                }
                _peerOnDirect = true;
                _peerDirectSwitches++;
            }
            else if (frame[1] == LinkWire.PathRelay)
            {
                // A resend round starts at the peer's first unacknowledged frame, which we have
                // either delivered or not: never beyond our next.
                if (!_peerOnDirect || first == 0 || first > _next)
                {
                    Violation(LinkWire.EndBadPath);
                    return;
                }
                _peerOnDirect = false;
                _relayExpect = first;
                _relayDups = 0;
            }
            else
            {
                Violation(LinkWire.EndBadPath);
                return;
            }
            _ackDueRelay = true;
            _ackNow = true;
        }

        // ---- the direct path ---------------------------------------------------------------

        private void TickDirect()
        {
            if (_direct == null) return;
            if (_dState == DirectState.Opening)
            {
                if (!_direct.IsUp)
                {
                    if (_now - _dAttachedAt >= _cfg.DirectOpenTimeoutMs) DirectDead("open_timeout");
                    return;
                }
                _dState = DirectState.Confirming;
                _dUpAt = _lastDirectRx = _now;
                _relayFirstAfterDirect = -1;
                SendProbe();
            }
            for (var i = 0; i < _cfg.MaxFramesPerTick && !OutputFull; i++)
            {
                if (!_direct.TryReceive(out var frame)) break;
                OnDirectFrame(frame);
                if (_ended || _direct == null) return;
            }
            if (!_direct.IsUp)
            {
                DirectDead("closed");
                return;
            }
            var confirming = _dState == DirectState.Confirming;
            var since = confirming ? _dUpAt : _lastDirectRx;
            var silent = _now - since;
            var relayShowsPeer = _relayFirstAfterDirect >= 0 && _lastRelayRx - _relayFirstAfterDirect >= _cfg.RelayEvidenceMs;
            if (silent >= _cfg.DirectSilenceMs && (silent >= _cfg.DirectHardSilenceMs || relayShowsPeer))
            {
                DirectDead(confirming ? "unconfirmed" : "silent");
                return;
            }
            if (_now - _dLastProbe >= _cfg.ProbeIntervalMs) SendProbe();
        }

        private void OnDirectConfirmed()
        {
            _dState = DirectState.Up;
            if (_sendPath != LinkPath.Relay || !_numbering) return;
            _sendPath = LinkPath.Direct;
            SendControl(_relay, LinkWire.WritePath(_ctl, LinkWire.PathDirect, (uint)_nextTx));
            Stats.SwitchesToDirect++;
        }

        private void DirectDead(string reason)
        {
            var path = _direct;
            _direct = null;
            _lastDeadDirect = path;
            _dState = DirectState.Dead;
            _dEndReason = reason;
            Stats.DirectDeaths++;
            path?.Close();
            if (_ackDueDirect)
            {
                _ackDueDirect = false;
                _ackDueRelay = true;
            }
            if (_sendPath != LinkPath.Direct) return;
            // Everything not acknowledged goes again, on the relay, from the oldest, paced by the
            // relay window. The receiver drops what it already has.
            _sendPath = LinkPath.Relay;
            SendControl(_relay, LinkWire.WritePath(_ctl, LinkWire.PathRelay, (uint)(_acked + 1)));
            _nextTx = _acked + 1;
            _txBytes = 0;
            Stats.SwitchesToRelay++;
        }

        // ---- the end -----------------------------------------------------------------------

        private void End(byte code, bool tellPeer)
        {
            if (_ended) return;
            _ended = true;
            _endCode = code;
            if (tellPeer && _active && _relay.IsUp) _relay.Send(_ctl, 0, LinkWire.WriteEnd(_ctl, code));
            if (_direct != null)
            {
                var path = _direct;
                _direct = null;
                _lastDeadDirect = path;
                _dState = DirectState.Dead;
                _dEndReason = "link_ended";
                path.Close();
            }
            // What was delivered stays takeable (frames before a peer_left reach the game); the
            // rest is dropped with the link.
            _ring.Release();
            _reorder.Clear();
            _relayTx.Clear();
            _relayInflightBytes = 0;
            _txBytes = 0;
        }
    }
}
