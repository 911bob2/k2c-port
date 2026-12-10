// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

// The direct path to one peer: the capability exchange (LINK_CAPS) and the attempts. The host
// offers, the joiner answers; one attempt at a time; each attempt is one DirectPath attached to the
// peer's link, which decides when it carries frames and when it is dead. After an attempt ends the
// host waits (30, 60, 120, 240 s, then every 5 minutes; 10 minutes after two in a row that never
// opened) and offers again, at most 10 times per peer and session (direct-path.md 6.3). Every
// bound on what the other side may send is checked here (direct-path.md 5.3); a malformed frame is
// reported to the caller, who counts it with the peer's framing errors.
// Main thread only. No Unity or game types.

using System;
using System.Text;
using K2C.Mod.Net.Links;

namespace K2C.Mod.Net.Direct
{
    public sealed class DirectPeer
    {
        public enum Phase
        {
            None,
            Gathering,   // host: offer made, waiting for the complete description
            Offered,     // host: offer sent, waiting for the answer
            Answering,   // joiner: offer applied, waiting for the complete answer
            Connecting,  // descriptions exchanged: ICE, DTLS, SCTP, then the link's PROBE round trip
        }

        private readonly NetLinks _owner;
        public readonly int Peer;
        public readonly PeerLink Link;
        public readonly bool Host;

        // capabilities
        public bool CapsSent { get; private set; }
        public bool CapsReceived { get; private set; }
        public byte PeerFlags { get; private set; }
        public byte SentFlags { get; private set; }
        private int _peerMaxMessage;
        private long _lastCapsAt = long.MinValue / 4;

        // the attempt
        public DirectPath Current { get; private set; }
        public Phase State { get; private set; }
        public ushort Attempt { get; private set; }
        private bool _endSent, _endedByPeer, _flushed, _openNoted;
        private long _phaseSince;

        // host
        public int AttemptsStarted { get; private set; }
        private int _failuresInRow, _retryIndex;
        private long _nextAttemptAt;
        private bool _peerDeclined;
        private long _lastRetryPleaseAt = long.MinValue / 4;
        private long _swallowedIn, _swallowedOut;
        // joiner
        public int OffersTaken { get; private set; }
        private long _lastOfferAt = long.MinValue / 4;

        // counters (status, tests)
        public long AttemptsOpened, AttemptsNeverOpened, OffersRefused, SignalsIgnored, EndsSent, EndsReceived, CapsUpdates;
        public string LastEnd = "";
        public string LastError = "";
        public string LastPair = "";
        /// <summary>
        /// <see cref="LastPair"/> reduced to types and address family (<see cref="PairInfo"/>): what
        /// the network overlay and its logs may show. The raw text stays in this layer (net_path
        /// diagnostics of test instances only).
        /// </summary>
        public PairSummary Pair;
        public long LastOpenMs = -1;

        // this side's own descriptions: the last one's filtering, and totals over the session
        public OwnCandidates.Report Offered = new OwnCandidates.Report();
        public long DescriptionsSent, CandidatesOffered, CandidatesWithheld;

        // test trigger: close the direct path once this much is unacknowledged while sending on it
        private long _closeOnBurst;
        public long BurstClosedAt = -1, BurstClosedUnacked;

        internal DirectPeer(NetLinks owner, int peer, PeerLink link, bool host)
        {
            _owner = owner;
            Peer = peer;
            Link = link;
            Host = host;
        }

        private DirectOptions Options => _owner.Options;

        /// <summary>This side may take a direct path now (setting on, library there, link layer announced).</summary>
        private bool LocalDirect => _owner.LocalDirect;

        private bool PeerDirect => CapsReceived && (PeerFlags & DirectWire.FlagDirect) != 0 && _peerMaxMessage >= LinkWire.MaxWire;

        private bool Eligible => LocalDirect && PeerDirect && !_peerDeclined && Link.Numbering && !Link.Ended;

        // ---- capabilities -----------------------------------------------------------------------

        /// <summary>Host: the peer has its place (ROLE_REPLY sent): announce the link layer.</summary>
        internal void SendCaps(long now)
        {
            if (!Options.Announce || Link.Ended) return;
            SentFlags = _owner.LocalFlags;
            if (Signal(DirectWire.Caps(SentFlags))) CapsSent = true;
        }

        /// <summary>This side's setting changed: tell the peer (once the exchange has begun).</summary>
        internal void LocalChanged(long now)
        {
            if (!CapsSent || Link.Ended) return;
            var flags = _owner.LocalFlags;
            if (flags != SentFlags)
            {
                SentFlags = flags;
                Signal(DirectWire.Caps(flags));
            }
            if (!LocalDirect)
            {
                EndAttempt(DirectWire.EndNotNow);
            }
            else if (Host)
            {
                _nextAttemptAt = now;
                _failuresInRow = 0;
            }
        }

        private string OnCaps(byte[] frame, long now)
        {
            if (!Options.Announce) return null; // as a build without the link layer: an unknown kind, ignored
            if (!DirectWire.ReadCaps(frame, 0, frame.Length, out _, out var flags, out var maxMessage))
                return "malformed LINK_CAPS (" + frame.Length + " bytes)";
            if (Host && !CapsSent) return "LINK_CAPS before the host's";
            if (CapsReceived)
            {
                // An update: the peer's setting changed. The flags always count (a lost update
                // would leave the two sides disagreeing); an attempt it triggers waits for the
                // update gap, so a peer flipping its flags cannot make the host attempt faster.
                CapsUpdates++;
                var had = PeerDirect;
                PeerFlags = flags;
                _peerMaxMessage = maxMessage;
                if (had && !PeerDirect) EndAttempt(DirectWire.EndNotNow);
                if (!had && PeerDirect && Host)
                {
                    _peerDeclined = false;
                    _failuresInRow = 0;
                    _nextAttemptAt = Math.Max(now, _lastCapsAt + Options.CapsUpdateGapMs);
                }
                _lastCapsAt = now;
                return null;
            }
            CapsReceived = true;
            _lastCapsAt = now;
            PeerFlags = flags;
            _peerMaxMessage = maxMessage;
            if (!Host && !CapsSent)
            {
                SentFlags = _owner.LocalFlags;
                if (Signal(DirectWire.Caps(SentFlags))) CapsSent = true;
            }
            // Both sides have announced: from now on this side numbers what it sends.
            Link.EnableNumbering();
            _nextAttemptAt = now;
            _owner.Log("link: peer " + Peer + " speaks link v" + frame[1] + " (direct " +
                       ((flags & DirectWire.FlagDirect) != 0 ? "allowed" : "not allowed") + " there, " +
                       (LocalDirect ? "allowed" : "not allowed") + " here)");
            return null;
        }

        // ---- signalling frames from the peer ------------------------------------------------------

        /// <summary>A signalling frame from this peer. Returns why it is malformed, or null.</summary>
        internal string OnSignal(byte[] frame, long now)
        {
            switch (frame[0])
            {
                case DirectWire.KindCaps:
                    return OnCaps(frame, now);
                case DirectWire.KindOffer:
                case DirectWire.KindAnswer:
                {
                    if (!Options.Announce) return null;
                    if (!CapsReceived || !CapsSent) return "description before LINK_CAPS";
                    if ((frame[0] == DirectWire.KindOffer) == Host) return "description of the wrong side";
                    if (!DirectWire.ReadDescription(frame, 0, frame.Length, out var attempt, out var sdp, out var why)) return why;
                    if (Host) OnAnswer(attempt, sdp);
                    else OnOffer(attempt, sdp, now);
                    return null;
                }
                case DirectWire.KindEnd:
                {
                    if (!Options.Announce) return null;
                    if (!DirectWire.ReadEnd(frame, 0, frame.Length, out var attempt, out var reason)) return "malformed RTC_END";
                    OnEnd(attempt, reason, now);
                    return null;
                }
                default:
                    SignalsIgnored++; // 0x2A (trickle) and 0x2C-0x2F: a later version's, never sent to a v1 side
                    return null;
            }
        }

        private void OnOffer(ushort attempt, string sdp, long now)
        {
            if (!LocalDirect)
            {
                SendEnd(attempt, DirectWire.EndNotNow);
                return;
            }
            if (attempt <= Attempt && Attempt != 0)
            {
                SignalsIgnored++; // an attempt taken (or refused) before
                return;
            }
            if (OffersTaken >= Options.MaxOffers || now - _lastOfferAt < Options.OfferMinGapMs)
            {
                OffersRefused++;
                Attempt = attempt;
                SendEnd(attempt, DirectWire.EndLimit);
                return;
            }
            _lastOfferAt = now;
            OffersTaken++;
            Attempt = attempt;
            var clean = SdpRules.Clean(sdp, Options.AllowLoopback, out _, out _, out var why);
            if (clean == null)
            {
                OffersRefused++;
                LastError = "offer refused: " + why;
                SendEnd(attempt, DirectWire.EndLimit);
                return;
            }
            // The host has moved on from any earlier attempt.
            DropCurrent();
            var path = NewPath(attempt, false, now);
            if (path == null)
            {
                SendEnd(attempt, DirectWire.EndFailed);
                return;
            }
            if (path.SetRemote(clean, true) != RtcNative.Ok)
            {
                LastError = "the library refused the offer";
                path.Close();
                SendEnd(attempt, DirectWire.EndFailed);
                return;
            }
            Begin(path, Phase.Answering, now);
        }

        private void OnAnswer(ushort attempt, string sdp)
        {
            if (Current == null || attempt != Attempt || State != Phase.Offered)
            {
                SignalsIgnored++;
                return;
            }
            var clean = SdpRules.Clean(sdp, Options.AllowLoopback, out _, out _, out var why);
            if (clean == null)
            {
                LastError = "answer refused: " + why;
                EndAttempt(DirectWire.EndLimit);
                return;
            }
            if (Current.SetRemote(clean, false) != RtcNative.Ok)
            {
                LastError = "the library refused the answer";
                EndAttempt(DirectWire.EndFailed);
                return;
            }
            SetPhase(Phase.Connecting, _owner.Now);
        }

        private void OnEnd(ushort attempt, byte reason, long now)
        {
            EndsReceived++;
            LastEnd = "peer:" + DirectWire.EndName(reason) + "#" + attempt;
            if (Current != null && attempt == Attempt)
            {
                _endedByPeer = true;
                Current.Close(); // the link sees the path closed at its next Tick
            }
            if (!Host) return;
            if (reason == DirectWire.EndNotNow) _peerDeclined = true;
            else if (reason == DirectWire.EndRetry)
            {
                if (now - _lastRetryPleaseAt < Options.RetryPleaseGapMs)
                {
                    SignalsIgnored++;
                    return;
                }
                _lastRetryPleaseAt = now;
                _peerDeclined = false;
                _failuresInRow = 0;
                if (Current == null) _nextAttemptAt = now;
            }
        }

        // ---- attempts -------------------------------------------------------------------------

        private DirectPath NewPath(ushort attempt, bool offerer, long now)
        {
            string error = null;
            var channel = _owner.Rtc != null ? _owner.Rtc.Create(Options.Stun, Options.Bind, out error) : null;
            if (channel == null)
            {
                LastError = "no connection: " + (error ?? "no library");
                return null;
            }
            return new DirectPath(channel, attempt, offerer, now);
        }

        private void Begin(DirectPath path, Phase phase, long now)
        {
            _endSent = _endedByPeer = _flushed = _openNoted = false;
            if (!Link.AttachDirect(path))
            {
                LastError = "the link refused the path";
                path.Close();
                AttemptOver(now, path);
                return;
            }
            Current = path;
            SetPhase(phase, now);
        }

        private void SetPhase(Phase phase, long now)
        {
            State = phase;
            _phaseSince = now;
        }

        private void StartAttempt(long now)
        {
            Attempt = (ushort)(Attempt == ushort.MaxValue ? 1 : Attempt + 1);
            AttemptsStarted++;
            var path = NewPath(Attempt, true, now);
            if (path == null)
            {
                Schedule(now, false);
                return;
            }
            if (path.Offer() != RtcNative.Ok)
            {
                LastError = "the library refused to offer";
                path.Close();
                Schedule(now, false);
                return;
            }
            Begin(path, Phase.Gathering, now);
        }

        private void Schedule(long now, bool opened)
        {
            if (opened)
            {
                _failuresInRow = 0;
            }
            else
            {
                _failuresInRow++;
            }
            var waits = Options.RetryWaitsMs;
            var wait = _failuresInRow >= 2 ? Options.NeverConnectedWaitMs : waits[Math.Min(_retryIndex, waits.Length - 1)];
            _retryIndex++;
            _nextAttemptAt = now + wait;
        }

        private void AttemptOver(long now, DirectPath path)
        {
            var opened = path.EverOpened;
            if (opened) AttemptsOpened++;
            else AttemptsNeverOpened++;
            _swallowedIn += path.SwallowedIn;
            _swallowedOut += path.SwallowedOut;
            if (!_endSent && !_endedByPeer) SendEnd(path.Attempt, opened ? DirectWire.EndClosed : DirectWire.EndFailed);
            if (ReferenceEquals(Current, path))
            {
                Current = null;
                SetPhase(Phase.None, now);
            }
            _owner.Log("link: direct attempt " + path.Attempt + " with peer " + Peer + " over (" +
                       (Link.DirectEndReason ?? "closed") + (opened ? ", was open" : ", never opened") + ")");
            if (Host) Schedule(now, opened);
        }

        /// <summary>Ends the current attempt and tells the peer why.</summary>
        private void EndAttempt(byte reason)
        {
            if (Current == null) return;
            SendEnd(Current.Attempt, reason);
            Current.Close();
        }

        private void DropCurrent()
        {
            if (Current == null) return;
            _endedByPeer = true;
            Current.Close();
            AttemptOver(_owner.Now, Current);
        }

        private void SendEnd(ushort attempt, byte reason)
        {
            if (Current != null && attempt == Current.Attempt) _endSent = true;
            if (Signal(DirectWire.End(attempt, reason))) EndsSent++;
            LastEnd = "local:" + DirectWire.EndName(reason) + "#" + attempt;
        }

        private bool Signal(byte[] frame) => !Link.Ended && Link.SendSignal(frame, 0, frame.Length);

        /// <summary>Once per frame, before the link's Tick.</summary>
        internal void Tick(long now)
        {
            if (Current != null)
            {
                var path = Current;
                path.Poll(now);
                if (path.Closed)
                {
                    AttemptOver(now, path);
                    return;
                }
                if (path.OpenedAt >= 0 && !_openNoted)
                {
                    _openNoted = true;
                    LastOpenMs = path.OpenedAt - path.CreatedAt;
                    LastPair = path.SelectedPair;
                    Pair = PairInfo.Summarize(LastPair);
                    _owner.Log("link: direct attempt " + path.Attempt + " with peer " + Peer + " open after " + LastOpenMs + " ms (" + Pair.Types + ", " + Pair.Words + ")");
                }
                if ((State == Phase.Gathering || State == Phase.Answering) && path.LocalDescription != null)
                {
                    var kind = State == Phase.Gathering ? DirectWire.KindOffer : DirectWire.KindAnswer;
                    // Only what the other player needs to connect leaves this device (OwnCandidates).
                    var sdp = OwnCandidates.Filter(path.LocalDescription, Options.AllowLoopback, Options.OfferHost, out var report);
                    Offered = report;
                    DescriptionsSent++;
                    CandidatesOffered += report.Offered;
                    CandidatesWithheld += report.Withheld;
                    if (sdp.Length > DirectWire.MaxSdp)
                    {
                        LastError = "own description too long";
                        EndAttempt(DirectWire.EndFailed);
                        return;
                    }
                    if (report.Withheld > 0)
                        _owner.Log("direct: attempt " + path.Attempt + " with peer " + Peer + ": offering " + report.Offered +
                                   " candidates, withholding " + report.Withheld + " (" + report.WithheldWhy + ")");
                    Signal(DirectWire.Description(kind, path.Attempt, sdp));
                    SetPhase(State == Phase.Gathering ? Phase.Offered : Phase.Connecting, now);
                }
                else if ((State == Phase.Gathering || State == Phase.Answering) && !_flushed && now - _phaseSince >= Options.GatherMs)
                {
                    _flushed = true;
                    path.FlushDescription();
                }

                if (_closeOnBurst > 0 && Link.SendPath == LinkPath.Direct && Link.UnackedBytes >= _closeOnBurst)
                {
                    BurstClosedAt = now;
                    BurstClosedUnacked = Link.UnackedBytes;
                    _closeOnBurst = 0;
                    path.Close();
                }
                return;
            }
            if (!Host || !Eligible || AttemptsStarted >= Options.MaxAttempts || now < _nextAttemptAt) return;
            StartAttempt(now);
        }

        internal void Shutdown()
        {
            if (Current == null) return;
            _endedByPeer = true; // the link (and the session) ends: no RTC_END
            var path = Current;
            Current = null;
            path.Close();
        }

        // ---- test controls (automation only) ------------------------------------------------------

        /// <summary>net_path: close, blackhole (in|out|both), restore, retry, close_on_burst. Returns what it did, or null.</summary>
        internal string Control(string what, string direction, long value, long now, out string error)
        {
            error = null;
            switch (what)
            {
                case "close":
                    if (Current == null)
                    {
                        error = "no direct path to peer " + Peer;
                        return null;
                    }
                    Current.Close();
                    return "closed attempt " + Current.Attempt;
                case "blackhole":
                case "restore":
                {
                    if (Current == null)
                    {
                        error = "no direct path to peer " + Peer;
                        return null;
                    }
                    var on = what == "blackhole";
                    var dir = string.IsNullOrEmpty(direction) ? "both" : direction;
                    if (dir != "in" && dir != "out" && dir != "both")
                    {
                        error = "dir must be in, out or both";
                        return null;
                    }
                    if (dir != "out") Current.BlackholeIn = on;
                    if (dir != "in") Current.BlackholeOut = on;
                    return (on ? "swallowing " : "restored ") + dir + " on attempt " + Current.Attempt;
                }
                case "retry":
                    if (Host)
                    {
                        AttemptsStarted = 0;
                        _failuresInRow = 0;
                        _retryIndex = 0;
                        _peerDeclined = false;
                        _nextAttemptAt = now;
                        return Current != null ? "attempt " + Current.Attempt + " still running" : "attempting now";
                    }
                    OffersTaken = 0;
                    _lastOfferAt = long.MinValue / 4;
                    SendEnd(Attempt, DirectWire.EndRetry);
                    return "asked the host for a new attempt";
                case "close_on_burst":
                    _closeOnBurst = Math.Max(1, value);
                    return "closing when " + _closeOnBurst + " bytes are unacknowledged on the direct path";
                default:
                    error = "unknown net_path action '" + what + "'";
                    return null;
            }
        }

        // ---- status -----------------------------------------------------------------------------

        internal void Describe(StringBuilder json)
        {
            var s = Link.Stats;
            var p = Current;
            Json.Field(json, "peer", Peer, first: true);
            Json.Field(json, "caps_sent", CapsSent);
            Json.Field(json, "caps_received", CapsReceived);
            Json.Field(json, "peer_flags", PeerFlags);
            Json.Field(json, "numbering", Link.Numbering);
            Json.Field(json, "peer_numbering", Link.PeerNumbering);
            Json.Field(json, "ended", Link.Ended);
            Json.Field(json, "end_reason", Link.EndReason ?? "");
            Json.Field(json, "send_path", Link.SendPath == LinkPath.Direct ? "direct" : "relay");
            Json.Field(json, "peer_on_direct", Link.PeerOnDirect);
            Json.Field(json, "direct_state", Link.DirectState.ToString());
            Json.Field(json, "direct_end_reason", Link.DirectEndReason ?? "");
            Json.Field(json, "phase", State.ToString());
            Json.Field(json, "attempt", Attempt);
            Json.Field(json, "attempts_started", AttemptsStarted);
            Json.Field(json, "offers_taken", OffersTaken);
            Json.Field(json, "attempts_opened", AttemptsOpened);
            Json.Field(json, "attempts_never_opened", AttemptsNeverOpened);
            Json.Field(json, "offers_refused", OffersRefused);
            Json.Field(json, "signals_ignored", SignalsIgnored);
            Json.Field(json, "caps_updates", CapsUpdates);
            Json.Field(json, "ends_sent", EndsSent);
            Json.Field(json, "ends_received", EndsReceived);
            Json.Field(json, "last_end", LastEnd);
            Json.Field(json, "last_error", LastError);
            Json.Field(json, "selected_pair", LastPair);
            Json.Field(json, "open_ms", LastOpenMs);
            Json.Field(json, "descriptions_sent", DescriptionsSent);
            Json.Field(json, "candidates_offered", Offered.Offered);
            Json.Field(json, "candidates_withheld", Offered.Withheld);
            Json.Field(json, "candidates_rewritten", Offered.Rewritten);
            Json.Field(json, "withheld_why", Offered.WithheldWhy);
            Json.Field(json, "offered_candidates", Offered.OfferedList);
            Json.Field(json, "candidates_offered_total", CandidatesOffered);
            Json.Field(json, "candidates_withheld_total", CandidatesWithheld);
            Json.Field(json, "next_attempt_in_ms", Host && Current == null ? Math.Max(0, _nextAttemptAt - _owner.Now) : -1);
            Json.Field(json, "blackhole_in", p != null && p.BlackholeIn);
            Json.Field(json, "blackhole_out", p != null && p.BlackholeOut);
            Json.Field(json, "burst_closed_at_unacked", BurstClosedUnacked);
            Json.Field(json, "frames_sent", s.FramesSent);
            Json.Field(json, "frames_delivered", s.FramesDelivered);
            Json.Field(json, "plain_sent", s.PlainSent);
            Json.Field(json, "plain_delivered", s.PlainDelivered);
            Json.Field(json, "data_payload_bytes", s.DataPayloadBytes);
            Json.Field(json, "relay_wire_bytes", s.RelayWireBytes);
            Json.Field(json, "direct_wire_bytes", s.DirectWireBytes);
            Json.Field(json, "relay_frames", s.RelayFrames);
            Json.Field(json, "direct_frames", s.DirectFrames);
            Json.Field(json, "direct_data_frames", s.DirectDataFrames);
            Json.Field(json, "direct_data_bytes", s.DirectDataBytes);
            Json.Field(json, "direct_data_received", s.DirectDataReceived);
            Json.Field(json, "relay_data_received", s.RelayDataReceived);
            Json.Field(json, "retransmitted_frames", s.RetransmittedFrames);
            Json.Field(json, "retransmitted_bytes", s.RetransmittedBytes);
            Json.Field(json, "duplicates_received", s.DuplicatesReceived);
            Json.Field(json, "switches_to_direct", s.SwitchesToDirect);
            Json.Field(json, "switches_to_relay", s.SwitchesToRelay);
            Json.Field(json, "direct_attached", s.DirectAttached);
            Json.Field(json, "direct_deaths", s.DirectDeaths);
            Json.Field(json, "max_retained_bytes", s.MaxRetainedBytes);
            Json.Field(json, "max_retained_frames", s.MaxRetainedFrames);
            Json.Field(json, "max_reorder_bytes", s.MaxReorderBytes);
            Json.Field(json, "max_reorder_frames", s.MaxReorderFrames);
            Json.Field(json, "max_output_bytes", s.MaxOutputBytes);
            Json.Field(json, "max_relay_inflight_bytes", s.MaxRelayInflightBytes);
            Json.Field(json, "max_relay_inflight_frames", s.MaxRelayInflightFrames);
            Json.Field(json, "max_direct_inflight_bytes", s.MaxDirectInflightBytes);
            Json.Field(json, "unacked_bytes", Link.UnackedBytes);
            Json.Field(json, "rtt_ms", s.LastRttMs);
            Json.Field(json, "path_swallowed_in", p != null ? p.SwallowedIn : 0);
            Json.Field(json, "path_swallowed_out", p != null ? p.SwallowedOut : 0);
            // Over every attempt of the session (the ended ones and the current one).
            Json.Field(json, "swallowed_in", _swallowedIn + (p != null ? p.SwallowedIn : 0));
            Json.Field(json, "swallowed_out", _swallowedOut + (p != null ? p.SwallowedOut : 0));
        }
    }
}
