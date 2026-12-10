// SPDX-License-Identifier: AGPL-3.0-or-later

package relay

import (
	"sync"
	"sync/atomic"
	"time"

	"github.com/coder/websocket"
)

// Room is one hosted game: the host (peer 0) and up to maxPeers-1 clients.
type Room struct {
	hub      *Hub
	id       uint64 // internal id for logs (the join code is not logged at info)
	code     string
	hostIP   string // the host's address key (Hub.roomsPerIP)
	app, net string
	// hostPatch is the "patch" of the host's handshake, "" when it sent none
	// (an older game: it then gets no join_refused either).
	hostPatch string
	maxPeers  int
	created   time.Time

	lastActivity atomic.Int64 // unix nanoseconds of the last frame from any member

	mu     sync.RWMutex
	peers  map[uint8]*Peer // includes the host at id 0
	nextID int             // next client id; ids are never reused in a room
	locked bool
	closed bool
	// lastRefusal is when the host was last told of a refused join.
	lastRefusal time.Time
}

func (r *Room) touch() { r.lastActivity.Store(time.Now().UnixNano()) }

func (r *Room) idleFor(now time.Time) time.Duration {
	return now.Sub(time.Unix(0, r.lastActivity.Load()))
}

// join adds p as a client. On failure it returns the error for the joiner;
// for net_mismatch that error carries the host's net and patch when the
// joiner sent a patch itself (patch != ""), and the host is told (when it
// sent one, and not more often than joinRefusedEvery).
func (r *Room) join(p *Peer, app, net, patch string) *errorMsg {
	refuse := func(code, msg string) *errorMsg { return &errorMsg{Op: "error", Code: code, Message: msg} }
	r.mu.Lock()
	defer r.mu.Unlock()
	switch {
	case r.closed:
		return refuse(ErrRoomNotFound, "no room with that code")
	case app != r.app:
		return refuse(ErrAppMismatch, "the host runs a different application")
	case net != r.net:
		e := refuse(ErrNetMismatch, "the host runs an incompatible game version")
		if patch != "" {
			e.HostNet, e.HostPatch = r.net, r.hostPatch
		}
		if host := r.peers[0]; host != nil && r.hostPatch != "" {
			if now := time.Now(); now.Sub(r.lastRefusal) >= joinRefusedEvery {
				r.lastRefusal = now
				if host.sendJSON(joinRefusedMsg{Op: "join_refused", Code: ErrNetMismatch, Net: net, Patch: patch}) {
					r.hub.metrics.joinsRefusedTold.Add(1)
				}
			}
		}
		return e
	case r.locked:
		return refuse(ErrRoomFull, "the host is not accepting new players")
	case len(r.peers) >= r.maxPeers || r.nextID > 255:
		return refuse(ErrRoomFull, "the room is full")
	}
	id := uint8(r.nextID)
	r.nextID++
	p.id = id
	r.peers[id] = p
	r.hub.peerCount.Add(1)
	// Both replies are queued under the lock, so the joiner sees "joined"
	// before any data from the host, and the host sees "peer_joined" before
	// any data from the joiner.
	p.sendJSON(joinedMsg{Op: "joined", Peer: int(id), Host: 0, Peers: sortedIDs(r.peers), Ice: iceFor(r.hub.cfg.Stun)})
	if host := r.peers[0]; host != nil {
		host.sendJSON(peerMsg{Op: "peer_joined", Peer: int(id)})
	}
	r.touch()
	p.setLog(p.lg().With("room", r.id, "peer", id))
	p.lg().Info("peer_joined")
	return nil
}

// forward routes a binary frame from src. data[0] is the destination on
// input and is rewritten in place to the source id.
func (r *Room) forward(src *Peer, data []byte) {
	m := r.hub.metrics
	if len(data) == 0 {
		m.framesDropped.Add(1)
		return
	}
	dst := data[0]
	// Star topology: clients may only address the host.
	if dst == src.id || (src.id != 0 && dst != 0) {
		m.framesDropped.Add(1)
		return
	}
	r.mu.RLock()
	target := r.peers[dst]
	member := r.peers[src.id] == src // false once src was kicked, while its connection winds down
	r.mu.RUnlock()
	if target == nil || !member {
		m.framesDropped.Add(1)
		return
	}
	data[0] = src.id
	if target.enqueue(outFrame{typ: websocket.MessageBinary, data: data}) {
		m.framesForwarded.Add(1)
		m.bytesForwarded.Add(uint64(len(data) - 1))
	} else {
		m.framesDropped.Add(1)
	}
}

func (r *Room) setLocked(v bool) {
	r.mu.Lock()
	r.locked = v
	r.mu.Unlock()
}

// kick removes client id on the host's request: it leaves the room at once (its
// place is free and its frames are no longer forwarded), gets
// {"op":"error","code":"kicked"} and a close, and the host gets "kicked" and
// "peer_left". False when id is not a client in the room.
func (r *Room) kick(id uint8) bool {
	r.mu.Lock()
	p := r.peers[id]
	if id == 0 || p == nil || r.closed {
		r.mu.Unlock()
		return false
	}
	delete(r.peers, id)
	r.hub.peerCount.Add(-1)
	host := r.peers[0]
	r.mu.Unlock()

	p.lg().Info("peer_kicked")
	p.fail(ErrKicked, "removed by the host")
	if host != nil {
		host.sendJSON(peerMsg{Op: "kicked", Peer: int(id)})
		host.sendJSON(peerMsg{Op: "peer_left", Peer: int(id)})
	}
	return true
}

// leave removes p after its connection ended. A departing host closes the
// room; a departing client is announced to the host.
func (r *Room) leave(p *Peer) {
	r.mu.Lock()
	if r.peers[p.id] != p {
		r.mu.Unlock()
		return
	}
	delete(r.peers, p.id)
	r.hub.peerCount.Add(-1)
	closed := r.closed
	host := r.peers[0]
	r.mu.Unlock()

	p.lg().Info("peer_left")
	if p.id == 0 {
		r.close(ReasonHostLeft, CloseRoomClosed)
		return
	}
	if !closed && host != nil {
		host.sendJSON(peerMsg{Op: "peer_left", Peer: int(p.id)})
	}
}

// close ends the room: the code is released and every remaining member gets
// {"op":"room_closed"} followed by a close frame. Idempotent.
func (r *Room) close(reason string, code websocket.StatusCode) {
	r.mu.Lock()
	if r.closed {
		r.mu.Unlock()
		return
	}
	r.closed = true
	members := make([]*Peer, 0, len(r.peers))
	for _, p := range r.peers {
		members = append(members, p)
	}
	r.mu.Unlock()

	r.hub.removeRoom(r)
	r.hub.metrics.roomClosed(reason)
	r.hub.log.Info("room_closed", "room", r.id, "reason", reason,
		"age_s", int64(time.Since(r.created).Seconds()))
	msg := mustJSON(roomClosedMsg{Op: "room_closed", Reason: reason})
	for _, p := range members {
		p.closeWith(code, reason, msg)
	}
}
