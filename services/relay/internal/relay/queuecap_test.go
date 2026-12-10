// SPDX-License-Identifier: AGPL-3.0-or-later

package relay

import (
	"strings"
	"sync"
	"testing"
	"time"

	"k2c/relay/internal/config"
)

// With the server-wide cap on queued bytes, receivers that stop reading are
// dropped as slow consumers (cause server_queue) before any of them reaches
// its own queue limit, while a receiver that keeps up goes on getting frames;
// and the server's count of queued bytes comes back to zero.
func TestServerQueueCap(t *testing.T) {
	ts := startServer(t, func(c *config.Config) {
		c.SendQueueBytes = 3 << 19 // 1.5 MiB each: two stalled queues cannot both stay under 2 MiB together
		c.MaxQueuedBytes = 2 << 20
		c.WriteTimeout = time.Minute // only the cap may drop anyone here
	})
	h1, code1 := ts.host()
	s1, _ := ts.join(h1, code1) // stalled, peer 1
	s2, _ := ts.join(h1, code1) // stalled, peer 2
	h2, code2 := ts.host()
	live, _ := ts.join(h2, code2)

	stop := make(chan struct{})
	var wg sync.WaitGroup
	wg.Add(1)
	go func() {
		defer wg.Done()
		payload := make([]byte, 60000)
		for i := 0; ; i++ {
			select {
			case <-stop:
				return
			default:
			}
			if h1.sendBin(byte(1+i%2), payload) != nil {
				return
			}
		}
	}()
	m := h1.readOp("peer_left")
	close(stop)
	wg.Wait()
	if p := m["peer"]; p != 1.0 && p != 2.0 {
		t.Fatalf("peer_left = %v", m)
	}
	logs := ts.logs.String()
	if !strings.Contains(logs, `"cause":"server_queue"`) {
		t.Fatalf("no slow_consumer with cause server_queue:\n%s", logs)
	}
	if strings.Contains(logs, `"cause":"queue_bytes"`) {
		t.Fatal("a receiver reached its own queue limit first")
	}

	// The room that keeps up is untouched.
	for i := 0; i < 20; i++ {
		if err := h2.sendBin(1, []byte("still flowing")); err != nil {
			t.Fatal(err)
		}
		if src, p := live.readBin(); src != 0 || string(p) != "still flowing" {
			t.Fatalf("live receiver got %d %q", src, p)
		}
	}
	h2.barrier()

	// Once the stalled room is gone, nothing is counted as queued any more.
	for _, c := range []*wsClient{h1, s1, s2} {
		c.c.CloseNow()
	}
	waitFor(t, "the stalled room's connections to end", 30*time.Second, func() bool {
		_, _, conns := ts.srv.Stats()
		return conns <= 2
	})
	if q := ts.srv.hub.queued.Load(); q != 0 {
		t.Fatalf("%d bytes still counted as queued", q)
	}
}

// The accounting itself: whatever is queued to a peer is taken off the
// server's count when it is written or when the peer ends.
func TestQueuedBytesAccounting(t *testing.T) {
	h := newTestHub(t, nil)
	host, c1 := fakePeer(h), fakePeer(h)
	r, _ := h.createRoom(host, "a", "n", "", 3)
	r.join(c1, "a", "n", "")
	// queued() empties the channels without the writer's bookkeeping; start
	// the counts from there.
	queued(host)
	queued(c1)
	h.queued.Store(0)
	c1.queued.Store(0)
	host.queued.Store(0)
	for i := 0; i < 5; i++ {
		r.forward(host, append([]byte{1}, make([]byte, 100)...))
	}
	if got := h.queued.Load(); got != 5*101 {
		t.Fatalf("server count %d, want %d", got, 5*101)
	}
	c1.retire()
	if got := h.queued.Load(); got != 0 {
		t.Fatalf("after the peer ended: %d", got)
	}
	if c1.enqueue(outFrame{data: []byte("late")}) {
		t.Fatal("a retired peer took a frame")
	}
	if got := h.queued.Load(); got != 0 {
		t.Fatalf("after a late frame: %d", got)
	}
}
