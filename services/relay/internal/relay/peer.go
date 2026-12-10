// SPDX-License-Identifier: AGPL-3.0-or-later

package relay

import (
	"context"
	"crypto/sha256"
	"crypto/subtle"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"sort"
	"sync"
	"sync/atomic"
	"time"

	"github.com/coder/websocket"

	"k2c/relay/internal/joincode"
)

// outFrame is one entry of a peer's send queue. A frame with close set ends
// the queue: the writer performs the WebSocket close handshake and exits.
type outFrame struct {
	typ    websocket.MessageType
	data   []byte
	close  bool
	code   websocket.StatusCode
	reason string
}

var errFrameTooLarge = errors.New("frame too large")

// Peer is one WebSocket connection. Three goroutines serve it:
//
//   - the reader (the HTTP handler goroutine, Peer.run): handshake, then
//     reads frames and routes them;
//   - the writer (writeLoop): drains the bounded send queue, so a slow
//     receiver never blocks the sender's reader;
//   - the pinger (pingLoop): WebSocket pings, drops unresponsive peers.
//
// All three stop when ctx is cancelled; the handler waits for them before
// returning, so a closed connection leaves no goroutine behind.
type Peer struct {
	hub    *Hub
	conn   *websocket.Conn
	connID uint64
	ip     string // address key of the per-address limits (ipKey: IPv4 address, IPv6 prefix)
	logp   atomic.Pointer[slog.Logger]

	ctx    context.Context
	cancel context.CancelFunc
	send   chan outFrame
	queued atomic.Int64 // payload bytes currently in send
	wg     sync.WaitGroup

	// qmu orders queueing against the end of the connection, so that the
	// server-wide count of queued bytes (Hub.queued) gets back exactly what
	// this peer still held: nothing is queued once gone is set.
	qmu  sync.Mutex
	gone bool

	// bytes is the connection's own inbound byte budget; only the reader
	// touches it.
	bytes byteBucket
	// lastRead is when the reader last got a whole frame (unix nanoseconds):
	// a peer whose frames keep arriving is alive even if its pong is late.
	lastRead atomic.Int64

	// closing is set once the peer is being shut down (gracefully or not);
	// afterwards nothing new is queued and incoming frames are discarded.
	closing atomic.Bool

	// Set during the handshake by the reader goroutine; id is also read by
	// the room under its lock.
	room *Room
	id   uint8
}

func newPeer(h *Hub, conn *websocket.Conn, connID uint64, ip string, log *slog.Logger) *Peer {
	ctx, cancel := context.WithCancel(h.baseCtx)
	p := &Peer{
		hub:    h,
		conn:   conn,
		connID: connID,
		ip:     ip,
		ctx:    ctx,
		cancel: cancel,
		send:   make(chan outFrame, h.cfg.SendQueue),
		bytes:  newByteBucket(h.cfg.ConnBytesPerSec, h.cfg.ConnBytesBurst),
	}
	p.logp.Store(log)
	return p
}

// byteBucket is a token bucket of bytes that may go below zero: the caller
// takes what it used and is told how long to wait for the bucket to come
// back to zero. A bucket with no rate is off.
type byteBucket struct {
	rate, burst, tokens float64
	last                time.Time
}

func newByteBucket(perSec, burst int) byteBucket {
	return byteBucket{rate: float64(perSec), burst: float64(burst), tokens: float64(burst), last: time.Now()}
}

func (b *byteBucket) debit(n int, now time.Time) time.Duration {
	if b.rate <= 0 || b.burst <= 0 {
		return 0
	}
	if el := now.Sub(b.last).Seconds(); el > 0 {
		b.tokens = min(b.burst, b.tokens+el*b.rate)
	}
	b.last = now
	b.tokens -= float64(n)
	if b.tokens >= 0 {
		return 0
	}
	return time.Duration(-b.tokens / b.rate * float64(time.Second))
}

// minShapeWait: shorter waits are not worth a timer; the debt stays in the
// buckets and the next frames wait for it.
const minShapeWait = time.Millisecond

// shape charges n received bytes to the connection's and the address's byte
// budgets and, when one of them is overdrawn, waits before the next read.
// The frame itself has been delivered already, nothing is ever dropped: the
// relay only reads this connection more slowly, and TCP slows the sender.
//
// The wait is bounded (Hub.maxShapeWait, a quarter of the pong timeout): the
// reader handles the connection's pongs, so it must never stay away long.
// With a valid configuration no wait comes near the bound; the bound is what
// holds if the arithmetic is ever wrong.
func (p *Peer) shape(n int) {
	h := p.hub
	wait := p.bytes.debit(n, time.Now())
	if w := h.ipBytes.Debit(p.ip, float64(n)); w > wait {
		wait = w
	}
	if wait < minShapeWait {
		return
	}
	if wait > h.maxShapeWait {
		wait = h.maxShapeWait
	}
	h.metrics.shapedWaits.Add(1)
	h.metrics.shapedWaitNanos.Add(uint64(wait))
	raiseTo(&h.metrics.shapedWaitMax, int64(wait))
	t := time.NewTimer(wait)
	select {
	case <-p.ctx.Done():
		t.Stop()
	case <-t.C:
	}
}

// lg returns the peer's logger; it gains room/peer fields after the
// handshake, and other goroutines may log concurrently, hence the atomic.
func (p *Peer) lg() *slog.Logger { return p.logp.Load() }

func (p *Peer) setLog(l *slog.Logger) { p.logp.Store(l) }

// enqueue queues a frame without blocking. If the queue is full (in frames
// or bytes) the peer is a slow consumer and is disconnected: the relay has
// no backpressure, so one stalled receiver must not grow memory without
// bound or stall the sender. Returns false if not queued.
//
// The whole server has a bound too (K2C_RELAY_MAX_QUEUED_BYTES): while all
// queues together are over it, a receiver that already has frames waiting is
// dropped the same way ("server_queue"); one whose queue is empty still gets
// its frame, so receivers that keep up are not the ones that pay.
func (p *Peer) enqueue(f outFrame) bool {
	if p.closing.Load() {
		return false
	}
	h := p.hub
	n := int64(len(f.data))
	p.qmu.Lock()
	if p.gone {
		p.qmu.Unlock()
		return false
	}
	own := p.queued.Load()
	cause := ""
	switch limit := int64(h.cfg.MaxQueuedBytes); {
	case own+n > int64(h.cfg.SendQueueBytes):
		cause = "queue_bytes"
	case limit > 0 && own > 0 && h.queued.Load()+n > limit:
		cause = "server_queue"
	default:
		select {
		case p.send <- f:
			q := p.queued.Add(n)
			h.queued.Add(n)
			p.qmu.Unlock()
			raiseTo(&h.metrics.queueMaxBytes, q)
			raiseTo(&h.metrics.queueMaxFrames, int64(len(p.send)))
			return true
		default:
			cause = "queue_frames"
		}
	}
	p.qmu.Unlock()
	p.slowConsumer(cause)
	return false
}

// retire ends the peer's queue for good, after its writer has stopped: what
// it still held is taken off the server-wide count.
func (p *Peer) retire() {
	p.closing.Store(true)
	p.qmu.Lock()
	p.gone = true
	left := p.queued.Swap(0)
	p.qmu.Unlock()
	p.hub.queued.Add(-left)
}

// raiseTo stores v in m if it is larger than what m holds.
func raiseTo(m *atomic.Int64, v int64) {
	for {
		old := m.Load()
		if v <= old || m.CompareAndSwap(old, v) {
			return
		}
	}
}

func (p *Peer) slowConsumer(cause string) {
	if p.closing.Swap(true) {
		return // already going away; count and log once
	}
	p.hub.metrics.slowConsumers.Add(1)
	p.lg().Warn("slow_consumer", "cause", cause)
	p.cancel()
}

func (p *Peer) sendJSON(v any) bool {
	return p.enqueue(outFrame{typ: websocket.MessageText, data: mustJSON(v)})
}

// closeWith queues an optional final JSON message and a close frame, then
// stops accepting new frames. Frames queued earlier are still delivered.
// Idempotent.
func (p *Peer) closeWith(code websocket.StatusCode, reason string, final []byte) {
	if !p.closing.CompareAndSwap(false, true) {
		return
	}
	p.qmu.Lock()
	defer p.qmu.Unlock()
	if p.gone {
		return
	}
	if final != nil {
		select {
		case p.send <- outFrame{typ: websocket.MessageText, data: final}:
			// Counted like any frame: the writer takes it off again.
			p.queued.Add(int64(len(final)))
			p.hub.queued.Add(int64(len(final)))
		default:
			p.cancel()
			return
		}
	}
	select {
	case p.send <- outFrame{close: true, code: code, reason: reason}:
	default:
		p.cancel()
	}
}

// fail sends {"op":"error"} and closes with CloseProtocolError.
func (p *Peer) fail(code, message string) {
	p.failWith(&errorMsg{Op: "error", Code: code, Message: message})
}

// failWith is fail with a prepared error object.
func (p *Peer) failWith(e *errorMsg) {
	p.closeWith(CloseProtocolError, e.Code, mustJSON(e))
}

// hardClose drops the connection immediately, without a close handshake.
func (p *Peer) hardClose() {
	p.closing.Store(true)
	p.cancel()
}

func (p *Peer) writeLoop() {
	defer p.wg.Done()
	for {
		select {
		case <-p.ctx.Done():
			p.conn.CloseNow()
			return
		case f := <-p.send:
			p.queued.Add(-int64(len(f.data)))
			p.hub.queued.Add(-int64(len(f.data)))
			if f.close {
				// Close performs the handshake; the library bounds it with
				// its own timeouts (5 s write + 5 s wait for the reply).
				p.conn.Close(f.code, f.reason)
				p.cancel()
				return
			}
			ctx, cancel := context.WithTimeout(p.ctx, p.hub.cfg.WriteTimeout)
			err := p.conn.Write(ctx, f.typ, f.data)
			cancel()
			if err != nil {
				if p.ctx.Err() == nil && ctx.Err() != nil {
					p.slowConsumer("write_timeout")
				}
				p.hardClose()
				p.conn.CloseNow()
				return
			}
		}
	}
}

func (p *Peer) pingLoop() {
	defer p.wg.Done()
	t := time.NewTicker(p.hub.cfg.PingInterval)
	defer t.Stop()
	for {
		select {
		case <-p.ctx.Done():
			return
		case <-t.C:
			if p.closing.Load() {
				continue // close handshake in progress; don't interfere
			}
			sent := time.Now().UnixNano()
			ctx, cancel := context.WithTimeout(p.ctx, p.hub.cfg.PongTimeout)
			err := p.conn.Ping(ctx)
			cancel()
			if err != nil {
				// A pong travels behind whatever the peer sent before it. A
				// connection that is being read slowly (shape) may have much
				// of that still on the way, so a late pong alone does not
				// mean the peer is gone: frames that kept arriving since the
				// ping went out prove it is there.
				if errors.Is(err, context.DeadlineExceeded) && p.ctx.Err() == nil && p.lastRead.Load() >= sent {
					continue
				}
				if p.ctx.Err() == nil && !p.closing.Load() {
					p.hub.metrics.pingTimeouts.Add(1)
					p.lg().Info("ping_timeout")
					p.hardClose()
				}
				return
			}
		}
	}
}

// readFrame reads one message, enforcing the size limits itself so that it
// can tell the client why before closing.
func (p *Peer) readFrame() (websocket.MessageType, []byte, error) {
	typ, r, err := p.conn.Reader(p.ctx)
	if err != nil {
		return 0, nil, err
	}
	limit := p.hub.cfg.MaxPayload + 1 // destination/source byte + payload
	if typ == websocket.MessageText {
		limit = MaxControlFrame
	}
	b, err := io.ReadAll(io.LimitReader(r, int64(limit)+1))
	if err != nil {
		return 0, nil, err
	}
	if len(b) > limit {
		return typ, nil, errFrameTooLarge
	}
	p.lastRead.Store(time.Now().UnixNano())
	return typ, b, nil
}

// run is the reader side of the connection; it returns when the connection
// is finished (closed by either side).
func (p *Peer) run() {
	hsTimer := time.AfterFunc(p.hub.cfg.HandshakeTimeout, func() {
		p.fail(ErrBadRequest, "no handshake received in time")
	})
	typ, data, err := p.readFrame()
	if !hsTimer.Stop() {
		// The timer fired (or is firing) concurrently; make sure the
		// timeout wins consistently. fail is idempotent.
		p.fail(ErrBadRequest, "no handshake received in time")
	}
	if p.handleReadError(err) {
		return
	}
	if p.closing.Load() || !p.handshake(typ, data) {
		p.drain()
		return
	}
	for {
		typ, data, err := p.readFrame()
		if p.handleReadError(err) {
			return
		}
		if p.closing.Load() {
			continue // being closed: discard until the close handshake ends
		}
		p.room.touch()
		n := len(data) // forward rewrites and hands the slice on; take the size first
		switch typ {
		case websocket.MessageBinary:
			p.room.forward(p, data)
		case websocket.MessageText:
			p.handleControl(data)
		}
		if !p.closing.Load() {
			p.shape(n)
		}
	}
}

// handleReadError reports whether the reader must stop. Oversized frames
// are answered with an error and a 1009 close.
func (p *Peer) handleReadError(err error) bool {
	if err == nil {
		return false
	}
	if errors.Is(err, errFrameTooLarge) {
		p.hub.metrics.oversizedFrames.Add(1)
		p.lg().Info("frame_too_large")
		p.closeWith(websocket.StatusMessageTooBig, ErrPayloadTooLarge,
			mustJSON(errorMsg{Op: "error", Code: ErrPayloadTooLarge, Message: "frame exceeds the maximum payload size"}))
		// The rest of the message is unread, so we must not call Reader
		// again; the writer's Close skips it while completing the close
		// handshake and then cancels ctx.
		<-p.ctx.Done()
	}
	return true
}

// drain discards input until the connection closes (used after a failed
// handshake, while the error frame and close handshake are in flight).
func (p *Peer) drain() {
	for {
		_, _, err := p.readFrame()
		if err != nil {
			if errors.Is(err, errFrameTooLarge) {
				<-p.ctx.Done()
			}
			return
		}
	}
}

// handshake processes the first frame. It returns true if the peer is now
// in a room; on failure an error has been queued and the close started.
func (p *Peer) handshake(typ websocket.MessageType, data []byte) bool {
	if typ != websocket.MessageText {
		p.fail(ErrBadRequest, "first frame must be a JSON text frame")
		return false
	}
	var m inMsg
	if err := json.Unmarshal(data, &m); err != nil {
		p.fail(ErrBadRequest, "malformed JSON")
		return false
	}
	switch m.Op {
	case "host":
		return p.handshakeHost(&m)
	case "join":
		return p.handshakeJoin(&m)
	default:
		p.fail(ErrBadRequest, `first message must be "host" or "join"`)
		return false
	}
}

// checkCommon validates the fields shared by host and join.
func (p *Peer) checkCommon(m *inMsg) (code, msg string) {
	if m.Proto == nil {
		return ErrBadRequest, `missing "proto"`
	}
	if *m.Proto != ProtoVersion {
		return ErrUnsupportedProto, "this relay speaks protocol 1"
	}
	if m.App == nil || !validTag(*m.App) {
		return ErrBadRequest, `"app" must be 1-32 printable ASCII characters`
	}
	if m.Net == nil || !validTag(*m.Net) {
		return ErrBadRequest, `"net" must be 1-32 printable ASCII characters`
	}
	return "", ""
}

// refusedByBudget reports whether this address may not try a join (or, on a
// closed server, a key) right now. While the address's own failure budget is
// empty it is refused. While the global budget is empty (many addresses
// guessing at once), only addresses that failed recently themselves are
// refused: one that has not keeps its first attempt, so the global limit
// cannot lock every player out. Only failures are charged, so attempts that
// succeed never suffer.
func (p *Peer) refusedByBudget() bool {
	h := p.hub
	return !h.joinFailIP.Has(p.ip) || (!h.joinFailGlobal.Has("") && !h.joinFailIP.Full(p.ip))
}

// checkKey lets the handshake through on an open server, and on a closed one
// when it carries the key. A missing or wrong key is answered alike and
// counts as a failed join, for hosts too, so guessing keys is as slow as
// guessing codes. The key is never logged.
func (p *Peer) checkKey(m *inMsg) (code, msg string) {
	h := p.hub
	if !h.keySet {
		return "", "" // open: a key the client sends anyway is ignored
	}
	if p.refusedByBudget() {
		p.lg().Info("join_rate_limited")
		return ErrRateLimited, "too many failed attempts; wait a minute"
	}
	// Anything but a JSON string (absent, null, a number) is no key.
	var key string
	sent := len(m.Key) > 0 && m.Key[0] == '"' && json.Unmarshal(m.Key, &key) == nil
	var got [sha256.Size]byte
	if sent {
		got = sha256.Sum256([]byte(key))
	}
	if !sent || subtle.ConstantTimeCompare(got[:], h.keyDigest[:]) != 1 {
		h.joinFailIP.Charge(p.ip)
		h.joinFailGlobal.Charge("")
		h.metrics.keyRefused.Add(1)
		p.lg().Info("key_refused", "op", m.Op, "sent", sent)
		return ErrKeyRequired, "this server needs a key"
	}
	return "", ""
}

func (p *Peer) handshakeHost(m *inMsg) bool {
	if code, msg := p.checkCommon(m); code != "" {
		p.fail(code, msg)
		return false
	}
	if code, msg := p.checkKey(m); code != "" {
		p.fail(code, msg)
		return false
	}
	maxPeers := MaxRoomPeers
	if m.MaxPeers != nil {
		maxPeers = *m.MaxPeers
	}
	if maxPeers < 2 || maxPeers > MaxRoomPeers {
		p.fail(ErrBadRequest, `"max_peers" must be 2 or 3`)
		return false
	}
	room, code := p.hub.createRoom(p, *m.App, *m.Net, patchOf(m.Patch), maxPeers)
	if code != "" {
		p.fail(code, "the relay cannot accept more rooms right now")
		return false
	}
	p.room = room
	return true
}

func (p *Peer) handshakeJoin(m *inMsg) bool {
	h := p.hub
	if code, msg := p.checkCommon(m); code != "" {
		h.metrics.joinResult(code)
		p.fail(code, msg)
		return false
	}
	if m.Code == nil {
		h.metrics.joinResult(ErrBadRequest)
		p.fail(ErrBadRequest, `missing "code"`)
		return false
	}
	if code, msg := p.checkKey(m); code != "" {
		h.metrics.joinResult(code)
		p.fail(code, msg)
		return false
	}
	// Refuse up front while the failure budget is empty (refusedByBudget).
	if p.refusedByBudget() {
		h.metrics.joinResult(ErrRateLimited)
		p.lg().Info("join_rate_limited")
		p.fail(ErrRateLimited, "too many failed join attempts; wait a minute")
		return false
	}
	refusal := &errorMsg{Op: "error", Code: ErrRoomNotFound, Message: "no room with that code"}
	var room *Room
	if norm, ok := joincode.Normalize(*m.Code); ok {
		if r := h.lookup(norm); r != nil {
			if refusal = r.join(p, *m.App, *m.Net, patchOf(m.Patch)); refusal == nil {
				room = r
			}
		}
	}
	if room == nil {
		h.joinFailIP.Charge(p.ip)
		h.joinFailGlobal.Charge("")
		h.metrics.joinResult(refusal.Code)
		p.lg().Info("join_failed", "error", refusal.Code)
		p.failWith(refusal)
		return false
	}
	h.metrics.joinResult("ok")
	p.room = room
	return true
}

func (p *Peer) handleControl(data []byte) {
	var m inMsg
	if err := json.Unmarshal(data, &m); err != nil {
		p.fail(ErrBadRequest, "malformed JSON")
		return
	}
	switch m.Op {
	case "ping":
		if len(m.T) > 0 && !isJSONNumber(m.T) {
			p.fail(ErrBadRequest, `"t" must be a number`)
			return
		}
		p.sendJSON(pongMsg{Op: "pong", T: m.T})
	case "lock":
		if p.id != 0 {
			p.fail(ErrBadRequest, "only the host may lock the room")
			return
		}
		if m.Locked == nil {
			p.fail(ErrBadRequest, `missing "locked"`)
			return
		}
		p.room.setLocked(*m.Locked)
		p.sendJSON(lockedMsg{Op: "locked", Locked: *m.Locked})
	case "kick":
		if p.id != 0 {
			p.fail(ErrBadRequest, "only the host may remove a member")
			return
		}
		if m.Peer == nil || *m.Peer < 1 || *m.Peer > 255 {
			p.fail(ErrBadRequest, `"peer" must be a member id 1-255`)
			return
		}
		// A member that already left is not an error: the host may not have seen peer_left yet.
		p.room.kick(uint8(*m.Peer))
	case "host", "join":
		p.fail(ErrBadRequest, "already in a room")
	default:
		// Unknown ops are ignored for forward compatibility.
		p.lg().Debug("unknown_op_ignored")
	}
}

func sortedIDs(m map[uint8]*Peer) []int {
	ids := make([]int, 0, len(m))
	for id := range m {
		ids = append(ids, int(id))
	}
	sort.Ints(ids)
	return ids
}
