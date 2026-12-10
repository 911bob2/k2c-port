// SPDX-License-Identifier: AGPL-3.0-or-later

package relay

import (
	"context"
	"encoding/json"
	"io"
	"log/slog"
	"testing"
	"time"

	"github.com/coder/websocket"

	"k2c/relay/internal/config"
)

// Unit tests of the room state machine with connection-less peers: frames
// are inspected directly in the peers' send queues.

func newTestHub(t *testing.T, mut func(*config.Config)) *Hub {
	t.Helper()
	cfg := config.Default()
	cfg.HostRatePerHour = 0
	if mut != nil {
		mut(&cfg)
	}
	h := newHub(cfg, slog.New(slog.NewTextHandler(io.Discard, nil)))
	t.Cleanup(func() { _ = h.Shutdown(context.Background()) })
	return h
}

func fakePeer(h *Hub) *Peer {
	return newPeer(h, nil, 0, "192.0.2.1", slog.New(slog.NewTextHandler(io.Discard, nil)))
}

// joinCode joins without a patch name and returns the refusal's code, ""
// when the peer was let in.
func joinCode(r *Room, p *Peer, app, net string) string {
	if refusal := r.join(p, app, net, ""); refusal != nil {
		return refusal.Code
	}
	return ""
}

func queued(p *Peer) []outFrame {
	var out []outFrame
	for {
		select {
		case f := <-p.send:
			out = append(out, f)
		default:
			return out
		}
	}
}

func ops(t *testing.T, frames []outFrame) []map[string]any {
	t.Helper()
	var out []map[string]any
	for _, f := range frames {
		if f.close {
			out = append(out, map[string]any{"op": "<close>", "code": float64(f.code), "reason": f.reason})
			continue
		}
		if f.typ != websocket.MessageText {
			out = append(out, map[string]any{"op": "<binary>", "data": f.data})
			continue
		}
		var m map[string]any
		if err := json.Unmarshal(f.data, &m); err != nil {
			t.Fatal(err)
		}
		out = append(out, m)
	}
	return out
}

func TestRoomLifecycle(t *testing.T) {
	h := newTestHub(t, nil)
	host := fakePeer(h)
	r, errCode := h.createRoom(host, "k2c", "v1", "", 3)
	if errCode != "" {
		t.Fatal(errCode)
	}
	hq := ops(t, queued(host))
	if len(hq) != 1 || hq[0]["op"] != "hosted" || hq[0]["code"] != r.code || hq[0]["max_peers"] != 3.0 {
		t.Fatalf("host got %v", hq)
	}
	if h.lookup(r.code) != r {
		t.Fatal("room not registered under its code")
	}

	c1, c2, c3 := fakePeer(h), fakePeer(h), fakePeer(h)
	if code := joinCode(r, c1, "k2c", "v1"); code != "" {
		t.Fatal(code)
	}
	if code := joinCode(r, c2, "k2c", "v1"); code != "" {
		t.Fatal(code)
	}
	if code := joinCode(r, c3, "k2c", "v1"); code != ErrRoomFull {
		t.Fatalf("third client: %q, want room_full", code)
	}
	if c1.id != 1 || c2.id != 2 {
		t.Fatalf("ids %d %d", c1.id, c2.id)
	}
	j2 := ops(t, queued(c2))
	if j2[0]["op"] != "joined" || j2[0]["peer"] != 2.0 || len(j2[0]["peers"].([]any)) != 3 {
		t.Fatalf("c2 got %v", j2)
	}
	hq = ops(t, queued(host))
	if len(hq) != 2 || hq[0]["peer"] != 1.0 || hq[1]["op"] != "peer_joined" || hq[1]["peer"] != 2.0 {
		t.Fatalf("host got %v", hq)
	}
	if _, peers, _ := h.Stats(); peers != 3 {
		t.Fatalf("peers = %d", peers)
	}

	// Client 1 leaves: host is told; id 1 is not reused.
	r.leave(c1)
	hq = ops(t, queued(host))
	if len(hq) != 1 || hq[0]["op"] != "peer_left" || hq[0]["peer"] != 1.0 {
		t.Fatalf("host got %v", hq)
	}
	if code := joinCode(r, c3, "k2c", "v1"); code != "" || c3.id != 3 {
		t.Fatalf("rejoin: code %q id %d (ids must not be reused)", code, c3.id)
	}
	queued(c3)
	queued(host)

	// Host leaves: clients get room_closed + close 4001, code is released.
	r.leave(host)
	for _, c := range []*Peer{c2, c3} {
		q := ops(t, queued(c))
		if len(q) != 2 || q[0]["op"] != "room_closed" || q[0]["reason"] != ReasonHostLeft ||
			q[1]["op"] != "<close>" || q[1]["code"] != float64(CloseRoomClosed) {
			t.Fatalf("client got %v", q)
		}
		if !c.closing.Load() {
			t.Fatal("client should be closing")
		}
	}
	if h.lookup(r.code) != nil {
		t.Fatal("code not released")
	}
	if code := joinCode(r, fakePeer(h), "k2c", "v1"); code != ErrRoomNotFound {
		t.Fatalf("join closed room: %q", code)
	}
	r.leave(c2)
	r.leave(c3)
	if rooms, peers, _ := h.Stats(); rooms != 0 || peers != 0 {
		t.Fatalf("rooms %d peers %d after close", rooms, peers)
	}
}

func TestRoomMismatchAndLock(t *testing.T) {
	h := newTestHub(t, nil)
	host := fakePeer(h)
	r, _ := h.createRoom(host, "k2c", "v1", "", 2)
	if code := joinCode(r, fakePeer(h), "other", "v1"); code != ErrAppMismatch {
		t.Fatalf("got %q", code)
	}
	if code := joinCode(r, fakePeer(h), "k2c", "v2"); code != ErrNetMismatch {
		t.Fatalf("got %q", code)
	}
	r.setLocked(true)
	if code := joinCode(r, fakePeer(h), "k2c", "v1"); code != ErrRoomFull {
		t.Fatalf("locked: got %q", code)
	}
	r.setLocked(false)
	if code := joinCode(r, fakePeer(h), "k2c", "v1"); code != "" {
		t.Fatalf("unlocked: got %q", code)
	}
	if code := joinCode(r, fakePeer(h), "k2c", "v1"); code != ErrRoomFull {
		t.Fatalf("max_peers=2: got %q", code)
	}
}

func TestForwardRules(t *testing.T) {
	h := newTestHub(t, nil)
	host, c1, c2 := fakePeer(h), fakePeer(h), fakePeer(h)
	r, _ := h.createRoom(host, "a", "n", "", 3)
	r.join(c1, "a", "n", "")
	r.join(c2, "a", "n", "")
	queued(host)
	queued(c1)
	queued(c2)

	r.forward(host, []byte{2, 'h', 'i'}) // host -> c2
	r.forward(c1, []byte{0, 'y', 'o'})   // c1 -> host
	r.forward(c1, []byte{2, 'n', 'o'})   // client -> client: dropped
	r.forward(host, []byte{0, 'n', 'o'}) // host -> itself: dropped
	r.forward(host, []byte{9, 'n', 'o'}) // unknown: dropped
	r.forward(c1, []byte{})              // empty: dropped

	if q := queued(c2); len(q) != 1 || string(q[0].data) != "\x00hi" {
		t.Fatalf("c2 got %+v", q)
	}
	if q := queued(host); len(q) != 1 || string(q[0].data) != "\x01yo" {
		t.Fatalf("host got %+v", q)
	}
	if q := queued(c1); len(q) != 0 {
		t.Fatalf("c1 got %+v", q)
	}
	if d := h.metrics.framesDropped.Load(); d != 4 {
		t.Fatalf("dropped = %d, want 4", d)
	}
}

func TestSlowConsumerQueueOverflow(t *testing.T) {
	h := newTestHub(t, func(c *config.Config) { c.SendQueue = 4 })
	hb := newTestHub(t, func(c *config.Config) { c.SendQueueBytes = 100; c.MaxPayload = 50 })
	hostB, slowB := fakePeer(hb), fakePeer(hb)
	rb, _ := hb.createRoom(hostB, "a", "n", "", 3)
	rb.join(slowB, "a", "n", "")
	for i := 0; i < 3 && !slowB.closing.Load(); i++ {
		frame := make([]byte, 41) // to peer 1, 40-byte payload
		frame[0] = 1
		rb.forward(hostB, frame)
	}
	if !slowB.closing.Load() || hb.metrics.slowConsumers.Load() != 1 {
		t.Fatal("byte-bounded queue must disconnect the slow peer")
	}

	host, c1 := fakePeer(h), fakePeer(h)
	r, _ := h.createRoom(host, "a", "n", "", 3)
	r.join(c1, "a", "n", "") // c1 queue: joined (1/4)
	for i := 0; i < 10; i++ {
		r.forward(host, []byte{1, byte(i)})
	}
	if !c1.closing.Load() || c1.ctx.Err() == nil {
		t.Fatal("overflowing peer must be hard-closed")
	}
	if h.metrics.slowConsumers.Load() != 1 {
		t.Fatalf("slow consumers = %d", h.metrics.slowConsumers.Load())
	}
}

func TestServerFullAndUniqueCodes(t *testing.T) {
	h := newTestHub(t, func(c *config.Config) { c.MaxRooms = 50; c.MaxRoomsPerIP = 1000 })
	seen := map[string]bool{}
	for i := 0; i < 50; i++ {
		r, code := h.createRoom(fakePeer(h), "a", "n", "", 3)
		if code != "" {
			t.Fatalf("room %d: %s", i, code)
		}
		if seen[r.code] {
			t.Fatalf("duplicate code %s", r.code)
		}
		seen[r.code] = true
	}
	if _, code := h.createRoom(fakePeer(h), "a", "n", "", 3); code != ErrServerFull {
		t.Fatalf("got %q, want server_full", code)
	}
}

func TestIdleJanitor(t *testing.T) {
	h := newTestHub(t, func(c *config.Config) { c.IdleTTL = 100 * time.Millisecond })
	host := fakePeer(h)
	r, _ := h.createRoom(host, "a", "n", "", 3)
	queued(host)
	deadline := time.Now().Add(3 * time.Second)
	for h.lookup(r.code) != nil {
		if time.Now().After(deadline) {
			t.Fatal("idle room was not closed")
		}
		time.Sleep(10 * time.Millisecond)
	}
	// The room leaves the hub before its members are told (Room.close), so the two frames may
	// still be on their way when the lookup first fails: wait for them instead of reading once
	// (it can fail that way on a busy machine).
	var q []map[string]any
	for {
		q = append(q, ops(t, queued(host))...)
		if len(q) >= 2 || time.Now().After(deadline) {
			break
		}
		time.Sleep(time.Millisecond)
	}
	if len(q) != 2 || q[0]["reason"] != ReasonIdle {
		t.Fatalf("host got %v", q)
	}
}

func TestValidators(t *testing.T) {
	for s, want := range map[string]bool{
		"k2c": true, "": false, "with space ok": true, "tab\t": false,
		"0123456789012345678901234567890X": true, "0123456789012345678901234567890XY": false,
		"café": false,
	} {
		if validTag(s) != want {
			t.Errorf("validTag(%q) != %v", s, want)
		}
	}
	for s, want := range map[string]bool{"1": true, "-2.5e3": true, `"1"`: false, "true": false, "null": false, "": false} {
		if isJSONNumber(json.RawMessage(s)) != want {
			t.Errorf("isJSONNumber(%s) != %v", s, want)
		}
	}
}

func TestRoomKick(t *testing.T) {
	h := newTestHub(t, nil)
	host := fakePeer(h)
	r, _ := h.createRoom(host, "k2c", "v1", "", 2)
	c1, c2 := fakePeer(h), fakePeer(h)
	if code := joinCode(r, c1, "k2c", "v1"); code != "" {
		t.Fatal(code)
	}
	if code := joinCode(r, c2, "k2c", "v1"); code != ErrRoomFull {
		t.Fatalf("second client: %q, want room_full", code)
	}
	queued(host)
	queued(c1)

	if r.kick(0) || r.kick(7) {
		t.Fatal("kicking the host or a non-member must do nothing")
	}
	if !r.kick(1) {
		t.Fatal("kick of member 1 failed")
	}
	q := ops(t, queued(c1))
	if len(q) != 2 || q[0]["op"] != "error" || q[0]["code"] != ErrKicked ||
		q[1]["op"] != "<close>" || q[1]["code"] != float64(CloseProtocolError) {
		t.Fatalf("kicked client got %v", q)
	}
	hq := ops(t, queued(host))
	if len(hq) != 2 || hq[0]["op"] != "kicked" || hq[0]["peer"] != 1.0 || hq[1]["op"] != "peer_left" || hq[1]["peer"] != 1.0 {
		t.Fatalf("host got %v", hq)
	}
	// Frames the kicked client still sends while its connection winds down are dropped.
	r.forward(c1, []byte{0, 'x'})
	if got := queued(host); len(got) != 0 {
		t.Fatalf("host got %d frames from a kicked client", len(got))
	}
	// Its place is free at once; its own leave later is a no-op.
	if code := joinCode(r, c2, "k2c", "v1"); code != "" || c2.id != 2 {
		t.Fatalf("join after kick: %q id %d", code, c2.id)
	}
	queued(host)
	r.leave(c1)
	if got := queued(host); len(got) != 0 {
		t.Fatalf("host got %v after the kicked client's leave", ops(t, got))
	}
	if _, peers, _ := h.Stats(); peers != 2 {
		t.Fatalf("peers = %d", peers)
	}
	if r.kick(1) {
		t.Fatal("a second kick of the same id must do nothing")
	}
}
