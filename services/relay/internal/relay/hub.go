// SPDX-License-Identifier: AGPL-3.0-or-later

package relay

import (
	"context"
	"crypto/sha256"
	"log/slog"
	"net/netip"
	"sync"
	"sync/atomic"
	"time"

	"k2c/relay/internal/config"
	"k2c/relay/internal/joincode"
	"k2c/relay/internal/ratelimit"
)

// Hub owns all rooms and connections.
type Hub struct {
	cfg     config.Config
	log     *slog.Logger
	metrics *metrics

	baseCtx    context.Context // parent of every peer context
	cancelBase context.CancelFunc

	connRate       *ratelimit.Limiter // new connections per IP
	joinFailIP     *ratelimit.Limiter // failed joins per IP
	joinFailGlobal *ratelimit.Limiter // failed joins, all IPs (key "")
	hostRate       *ratelimit.Limiter // rooms created per IP
	ipBytes        *ratelimit.Limiter // inbound bytes per IP (shaping; its buckets may go below zero)

	// keySet: the server is closed, every handshake must carry the key whose
	// SHA-256 is keyDigest.
	keySet    bool
	keyDigest [sha256.Size]byte

	// maxShapeWait bounds one wait of a reader for byte tokens: a reader that
	// waits handles no pongs, so it must come back well inside PongTimeout.
	maxShapeWait time.Duration

	peerCount atomic.Int64 // peers inside rooms
	queued    atomic.Int64 // payload bytes waiting in all send queues
	nextConn  atomic.Uint64

	mu         sync.Mutex
	rooms      map[string]*Room
	roomsPerIP map[string]int // live rooms by the host's address key
	conns      map[*Peer]struct{}
	connsPerIP map[string]int
	admitted   int // connection slots in use (upgrading or open)
	nextRoomID uint64
	closing    bool // refusing new connections
	stopped    bool // Shutdown has run

	handlers    sync.WaitGroup // one per live WebSocket handler
	janitorStop chan struct{}
	janitorDone chan struct{}
}

func newHub(cfg config.Config, log *slog.Logger) *Hub {
	ctx, cancel := context.WithCancel(context.Background())
	h := &Hub{
		cfg:            cfg,
		log:            log,
		metrics:        newMetrics(),
		baseCtx:        ctx,
		cancelBase:     cancel,
		connRate:       ratelimit.New(cfg.ConnRatePerMin/60, cfg.ConnBurst),
		joinFailIP:     ratelimit.New(cfg.JoinFailPerMin/60, cfg.JoinFailBurst),
		joinFailGlobal: ratelimit.New(cfg.JoinFailGlobalPerSec, cfg.JoinFailGlobalBurst),
		hostRate:       ratelimit.New(cfg.HostRatePerHour/3600, cfg.HostBurst),
		ipBytes:        ratelimit.New(float64(cfg.IPBytesPerSec), cfg.IPBytesBurst),
		maxShapeWait:   cfg.PongTimeout / 4,
		rooms:          make(map[string]*Room),
		roomsPerIP:     make(map[string]int),
		conns:          make(map[*Peer]struct{}),
		connsPerIP:     make(map[string]int),
		janitorStop:    make(chan struct{}),
		janitorDone:    make(chan struct{}),
	}
	if cfg.Key != "" {
		h.keySet, h.keyDigest = true, sha256.Sum256([]byte(cfg.Key))
	}
	go h.janitor(h.janitorStop)
	return h
}

// admitResult explains why a connection attempt was refused.
type admitResult int

const (
	admitOK admitResult = iota
	admitClosing
	admitServerFull
	admitIPLimit
	admitRateLimited
)

// admit reserves a connection slot for ip. On admitOK the caller must call
// release(ip) and handlers.Done() when the connection ends.
func (h *Hub) admit(ip string) admitResult {
	h.mu.Lock()
	defer h.mu.Unlock()
	switch {
	case h.closing:
		return admitClosing
	case h.admitted >= h.cfg.MaxConns:
		return admitServerFull
	case h.connsPerIP[ip] >= h.cfg.MaxConnsPerIP:
		return admitIPLimit
	case !h.connRate.Allow(ip):
		return admitRateLimited
	}
	h.connsPerIP[ip]++
	h.admitted++
	h.handlers.Add(1)
	return admitOK
}

func (h *Hub) release(ip string) {
	h.mu.Lock()
	h.admitted--
	if h.connsPerIP[ip] <= 1 {
		delete(h.connsPerIP, ip)
	} else {
		h.connsPerIP[ip]--
	}
	h.mu.Unlock()
}

// register records an upgraded connection. If shutdown started meanwhile
// the peer is told to go away at once.
func (h *Hub) register(p *Peer) {
	h.mu.Lock()
	h.conns[p] = struct{}{}
	closing := h.closing
	h.mu.Unlock()
	if closing {
		p.closeWith(1001, ReasonShutdown, nil)
	}
}

func (h *Hub) unregister(p *Peer) {
	h.mu.Lock()
	delete(h.conns, p)
	h.mu.Unlock()
}

// createRoom makes p the host of a new room. Returns an error code on failure.
func (h *Hub) createRoom(p *Peer, app, net, patch string, maxPeers int) (*Room, string) {
	h.mu.Lock()
	defer h.mu.Unlock()
	if h.closing || len(h.rooms) >= h.cfg.MaxRooms {
		return nil, ErrServerFull
	}
	// One address (an IPv6 subscriber prefix) cannot take the whole room budget.
	if h.roomsPerIP[p.ip] >= h.cfg.MaxRoomsPerIP {
		return nil, ErrRateLimited
	}
	// Nor may it open and close rooms without end: each costs a code and a
	// log line. Charged only once the room would otherwise be made.
	if !h.hostRate.Allow(p.ip) {
		h.metrics.hostsRateLimited.Add(1)
		p.lg().Info("host_rate_limited")
		return nil, ErrRateLimited
	}
	var code string
	for tries := 0; ; tries++ {
		if tries == 64 { // only plausible with an absurd MaxRooms
			return nil, ErrServerFull
		}
		code = joincode.Generate()
		if _, taken := h.rooms[code]; !taken {
			break
		}
	}
	h.nextRoomID++
	r := &Room{
		hub:       h,
		id:        h.nextRoomID,
		code:      code,
		hostIP:    p.ip,
		app:       app,
		net:       net,
		hostPatch: patch,
		maxPeers:  maxPeers,
		created:   time.Now(),
		peers:     map[uint8]*Peer{0: p},
		nextID:    1,
	}
	r.touch()
	p.id = 0
	h.peerCount.Add(1)
	p.setLog(p.lg().With("room", r.id, "peer", 0))
	// Queue the reply before the room becomes reachable.
	p.sendJSON(hostedMsg{Op: "hosted", Code: code, Peer: 0, MaxPeers: maxPeers, Ice: iceFor(h.cfg.Stun)})
	h.rooms[code] = r
	h.roomsPerIP[p.ip]++
	h.metrics.roomsCreated.Add(1)
	p.lg().Info("room_created", "app", app, "net", net, "patch", patch, "max_peers", maxPeers)
	p.lg().Debug("room_code", "code", code)
	return r, ""
}

func (h *Hub) lookup(code string) *Room {
	h.mu.Lock()
	defer h.mu.Unlock()
	return h.rooms[code]
}

func (h *Hub) removeRoom(r *Room) {
	h.mu.Lock()
	if h.rooms[r.code] == r {
		delete(h.rooms, r.code)
		if h.roomsPerIP[r.hostIP] <= 1 {
			delete(h.roomsPerIP, r.hostIP)
		} else {
			h.roomsPerIP[r.hostIP]--
		}
	}
	h.mu.Unlock()
}

// Stats returns the live room, peer and connection counts.
func (h *Hub) Stats() (rooms, peers, conns int) {
	h.mu.Lock()
	rooms, conns = len(h.rooms), len(h.conns)
	h.mu.Unlock()
	return rooms, int(h.peerCount.Load()), conns
}

// janitor closes idle rooms and rooms past their greatest age, and trims
// rate-limiter state.
func (h *Hub) janitor(stop <-chan struct{}) {
	defer close(h.janitorDone)
	every := h.cfg.IdleTTL / 4
	if age := h.cfg.RoomMaxAge / 4; age > 0 && age < every {
		every = age
	}
	if every > 30*time.Second {
		every = 30 * time.Second
	}
	if every < 10*time.Millisecond {
		every = 10 * time.Millisecond
	}
	t := time.NewTicker(every)
	defer t.Stop()
	sweepEvery := time.Minute
	lastSweep := time.Now()
	for {
		select {
		case <-stop:
			return
		case now := <-t.C:
			var idle, old []*Room
			h.mu.Lock()
			for _, r := range h.rooms {
				switch {
				case h.cfg.RoomMaxAge > 0 && now.Sub(r.created) > h.cfg.RoomMaxAge:
					old = append(old, r)
				case r.idleFor(now) > h.cfg.IdleTTL:
					idle = append(idle, r)
				}
			}
			h.mu.Unlock()
			for _, r := range old {
				r.close(ReasonMaxAge, CloseRoomClosed)
			}
			for _, r := range idle {
				r.close(ReasonIdle, CloseRoomClosed)
			}
			if now.Sub(lastSweep) >= sweepEvery {
				lastSweep = now
				h.connRate.Sweep()
				h.joinFailIP.Sweep()
				h.joinFailGlobal.Sweep()
				h.hostRate.Sweep()
				h.ipBytes.Sweep()
			}
		}
	}
}

// beginShutdown makes the hub refuse new connections.
func (h *Hub) beginShutdown() {
	h.mu.Lock()
	h.closing = true
	h.mu.Unlock()
}

// Shutdown closes every room (members receive room_closed/"shutdown" and a
// 1001 close) and every handshaking connection, then waits for all
// connection goroutines to finish. If ctx expires first, the remaining
// connections are dropped hard and Shutdown still waits for them to unwind
// (which is then immediate) before returning ctx.Err().
func (h *Hub) Shutdown(ctx context.Context) error {
	h.mu.Lock()
	if h.stopped {
		h.mu.Unlock()
		return nil
	}
	h.stopped = true
	h.closing = true
	rooms := make([]*Room, 0, len(h.rooms))
	for _, r := range h.rooms {
		rooms = append(rooms, r)
	}
	conns := make([]*Peer, 0, len(h.conns))
	for p := range h.conns {
		conns = append(conns, p)
	}
	h.mu.Unlock()
	close(h.janitorStop)
	<-h.janitorDone
	h.log.Info("shutdown_begin", "rooms", len(rooms), "conns", len(conns))
	for _, r := range rooms {
		r.close(ReasonShutdown, 1001)
	}
	for _, p := range conns { // handshaking connections; no-op for room members
		p.closeWith(1001, ReasonShutdown, nil)
	}

	done := make(chan struct{})
	go func() {
		h.handlers.Wait()
		close(done)
	}()
	var err error
	select {
	case <-done:
	case <-ctx.Done():
		err = ctx.Err()
		h.log.Warn("shutdown_forced")
		h.cancelBase()
		<-done
	}
	h.cancelBase()
	h.log.Info("shutdown_complete")
	return err
}

// ipKey is the key of every per-address limit. An IPv4 address stands for
// itself; an IPv6 address for its prefix of the configured length (/64 by
// default), since one subscriber is normally given a whole /64 or more and
// could otherwise use a fresh address per connection.
func ipKey(a netip.Addr, v6Prefix int) string {
	if !a.IsValid() {
		return "unknown"
	}
	if a.Is4() || a.Is4In6() {
		return a.Unmap().String()
	}
	p, err := a.Prefix(v6Prefix)
	if err != nil {
		return a.String()
	}
	return p.String()
}
