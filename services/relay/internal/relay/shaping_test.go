// SPDX-License-Identifier: AGPL-3.0-or-later

package relay

import (
	"bytes"
	"context"
	"fmt"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/coder/websocket"

	"k2c/relay/internal/config"
)

// The byte-rate shaping (K2C_RELAY_CONN_BYTES_*, K2C_RELAY_IP_BYTES_*): the
// relay reads a connection that sends too fast more slowly instead of
// dropping anything. These tests check the rate it lets through, that
// shaped frames arrive whole and in order, and above all that a shaped
// reader is never held long: the reader also handles the connection's pongs.

// flood sends numbered frames of size bytes from c to dst as fast as the
// connection takes them, until stop is closed or a write fails. It returns
// how many frames went out.
func flood(c *wsClient, dst byte, stream, size int, stop <-chan struct{}) int {
	n := 0
	for {
		select {
		case <-stop:
			return n
		default:
		}
		ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
		err := c.c.Write(ctx, websocket.MessageBinary, append([]byte{dst}, seqPayload(stream, n, size)...))
		cancel()
		if err != nil {
			return n
		}
		n++
	}
}

// meter reads numbered frames of one stream from c, checks that each is
// whole and the next in order, and keeps the byte count against time.
type meter struct {
	t       *testing.T
	start   time.Time
	frames  atomic.Int64
	bytes   atomic.Int64
	mu      sync.Mutex
	samples []sample
	bad     atomic.Value // first error, a string
	done    chan struct{}
}

type sample struct {
	at    time.Duration
	bytes int64
}

func startMeter(t *testing.T, c *wsClient, stream int, start time.Time) *meter {
	m := &meter{t: t, start: start, done: make(chan struct{})}
	go func() {
		defer close(m.done)
		for seq := 0; ; seq++ {
			typ, b, err := c.c.Read(context.Background())
			if err != nil {
				return
			}
			if typ != websocket.MessageBinary || len(b) < 2 {
				continue
			}
			p := b[1:]
			if want := seqPayload(stream, seq, len(p)); !bytes.Equal(p, want) {
				m.bad.CompareAndSwap(nil, fmt.Sprintf("stream %d: frame %d is not the next one whole (%q...)", stream, seq, p[:min(14, len(p))]))
				return
			}
			total := m.bytes.Add(int64(len(b)))
			m.frames.Add(1)
			m.mu.Lock()
			m.samples = append(m.samples, sample{time.Since(m.start), total})
			m.mu.Unlock()
		}
	}()
	return m
}

func (m *meter) check() {
	m.t.Helper()
	if s, _ := m.bad.Load().(string); s != "" {
		m.t.Fatal(s)
	}
}

// until returns the bytes received within d of the start.
func (m *meter) until(d time.Duration) int64 {
	m.mu.Lock()
	defer m.mu.Unlock()
	var b int64
	for _, s := range m.samples {
		if s.at > d {
			break
		}
		b = s.bytes
	}
	return b
}

// worstExcess is the largest amount by which the bytes received at any time
// t exceeded burst + rate*t.
func worstExcess(rate, burst float64, ms ...*meter) float64 {
	type ev struct {
		at time.Duration
		n  int64
	}
	var all []ev
	for _, m := range ms {
		m.mu.Lock()
		var last int64
		for _, s := range m.samples {
			all = append(all, ev{s.at, s.bytes - last})
			last = s.bytes
		}
		m.mu.Unlock()
	}
	// Sort by time (insertion sort is plenty for these sizes).
	for i := 1; i < len(all); i++ {
		for j := i; j > 0 && all[j].at < all[j-1].at; j-- {
			all[j], all[j-1] = all[j-1], all[j]
		}
	}
	var sum int64
	worst := -burst
	for _, e := range all {
		sum += e.n
		if x := float64(sum) - burst - rate*e.at.Seconds(); x > worst {
			worst = x
		}
	}
	return worst
}

// drain waits until every meter has all frames its sender sent.
func drainMeters(t *testing.T, sent []int, ms ...*meter) {
	t.Helper()
	waitFor(t, "shaped frames to drain", 30*time.Second, func() bool {
		for i, m := range ms {
			m.check()
			if m.frames.Load() < int64(sent[i]) {
				return false
			}
		}
		return true
	})
	for i, m := range ms {
		if got := m.frames.Load(); got != int64(sent[i]) {
			t.Fatalf("stream %d: %d frames arrived, %d sent", i, got, sent[i])
		}
	}
}

// One connection gets at most its burst plus its rate, every frame arrives
// whole and in order, none is lost.
func TestShapingPerConnection(t *testing.T) {
	const (
		rate  = 2 << 20
		burst = 512 << 10
		size  = 32 << 10
		run   = 2 * time.Second
	)
	ts := startServer(t, func(c *config.Config) {
		c.MaxPayload = size
		c.ConnBytesPerSec, c.ConnBytesBurst = rate, burst
		c.IPBytesPerSec, c.IPBytesBurst = 0, 0
	})
	host, code := ts.host()
	c1, _ := ts.join(host, code)

	start := time.Now()
	m := startMeter(t, c1, 0, start)
	stop := make(chan struct{})
	time.AfterFunc(run, func() { close(stop) })
	sent := flood(host, 1, 0, size, stop)
	drainMeters(t, []int{sent}, m)

	frame := float64(size + 1)
	if x := worstExcess(rate, burst+frame, m); x > 0.1*(burst+rate*run.Seconds()) {
		t.Fatalf("one connection got %.0f bytes more than burst + rate*t", x)
	}
	if got, least := float64(m.until(run)), 0.5*(burst+rate*run.Seconds()); got < least {
		t.Fatalf("one connection got only %.0f bytes in %v (shaped harder than the rate: want >= %.0f)", got, run, least)
	}
	if ts.srv.hub.metrics.shapedWaits.Load() == 0 {
		t.Fatal("the flood was never shaped")
	}
	host.barrier()
}

// All connections of one address share the address's budget.
func TestShapingPerAddress(t *testing.T) {
	const (
		rate  = 2 << 20
		burst = 512 << 10
		size  = 32 << 10
		run   = 2 * time.Second
	)
	ts := startServer(t, func(c *config.Config) {
		c.MaxPayload = size
		c.ConnBytesPerSec, c.ConnBytesBurst = 0, 0
		c.IPBytesPerSec, c.IPBytesBurst = rate, burst
	})
	h1, code1 := ts.host()
	c1, _ := ts.join(h1, code1)
	h2, code2 := ts.host()
	c2, _ := ts.join(h2, code2)

	start := time.Now()
	m1, m2 := startMeter(t, c1, 1, start), startMeter(t, c2, 2, start)
	stop := make(chan struct{})
	time.AfterFunc(run, func() { close(stop) })
	var sent [2]int
	var wg sync.WaitGroup
	wg.Add(2)
	go func() { defer wg.Done(); sent[0] = flood(h1, 1, 1, size, stop) }()
	go func() { defer wg.Done(); sent[1] = flood(h2, 1, 2, size, stop) }()
	wg.Wait()
	drainMeters(t, sent[:], m1, m2)

	frame := float64(size + 1)
	if x := worstExcess(rate, burst+2*frame, m1, m2); x > 0.1*(burst+rate*run.Seconds()) {
		t.Fatalf("two connections of one address got %.0f bytes more than the address's burst + rate*t", x)
	}
	if m1.until(run) == 0 || m2.until(run) == 0 {
		t.Fatal("one of the connections got nothing through")
	}
}

// The bound: under a flood from many connections of one address, no single
// wait of a reader is longer than the configuration promises (the frame
// size times the connections sharing the address, over the address's rate),
// which Validate keeps under a quarter of the pong timeout; and no shaped
// connection misses a pong.
func TestShapingWaitIsBoundedUnderAFlood(t *testing.T) {
	const (
		senders = 8
		size    = 32 << 10
	)
	mut := func(c *config.Config) {
		c.MaxPayload = size
		c.MaxConnsPerIP = 2 * senders // hosts and their clients, all 127.0.0.1
		c.ConnBytesPerSec, c.ConnBytesBurst = 512<<10, 64<<10+1
		c.IPBytesPerSec, c.IPBytesBurst = 1<<20, 128<<10
		c.PingInterval = 200 * time.Millisecond
		c.PongTimeout = 4 * time.Second
	}
	cfg := config.Default()
	mut(&cfg)
	if err := cfg.Validate(); err != nil {
		t.Fatalf("the test's limits are not a valid configuration: %v", err)
	}
	// What Validate guarantees: every connection of the address waiting
	// behind one full frame each.
	promised := time.Duration(float64(cfg.MaxConnsPerIP) * float64(size+1) / float64(cfg.IPBytesPerSec) * float64(time.Second))
	if promised > cfg.PongTimeout/4 {
		t.Fatalf("promised bound %v is not under a quarter of the pong timeout", promised)
	}

	ts := startServer(t, mut)
	start := time.Now()
	stop := make(chan struct{})
	var wg sync.WaitGroup
	var meters []*meter
	sent := make([]int, senders)
	for i := 0; i < senders; i++ {
		h, code := ts.host()
		c, _ := ts.join(h, code)
		meters = append(meters, startMeter(t, c, i, start))
		// The host must read too, or it would not answer the relay's pings.
		go func() {
			for {
				if _, _, err := h.c.Read(context.Background()); err != nil {
					return
				}
			}
		}()
		wg.Add(1)
		go func() { defer wg.Done(); sent[i] = flood(h, 1, i, size, stop) }()
	}
	time.Sleep(3 * time.Second)
	close(stop)
	wg.Wait()
	drainMeters(t, sent, meters...)

	met := ts.srv.hub.metrics
	longest := time.Duration(met.shapedWaitMax.Load())
	t.Logf("%d shaped waits, longest %v, promised %v, clamp %v", met.shapedWaits.Load(), longest, promised, ts.srv.hub.maxShapeWait)
	if met.shapedWaits.Load() == 0 {
		t.Fatal("the flood was never shaped")
	}
	if longest > promised+20*time.Millisecond {
		t.Fatalf("a reader waited %v, more than the promised %v", longest, promised)
	}
	if longest >= ts.srv.hub.maxShapeWait {
		t.Fatalf("a wait reached the clamp (%v): the arithmetic did not hold", ts.srv.hub.maxShapeWait)
	}
	if n := met.pingTimeouts.Load(); n != 0 {
		t.Fatalf("%d shaped connections were dropped for a missed pong", n)
	}
	if _, peers, _ := ts.srv.Stats(); peers != 2*senders {
		t.Fatalf("%d peers left of %d", peers, 2*senders)
	}
}

// A connection shaped for a long time, whose pongs queue up behind the
// frames it sent, is not taken for dead while its frames keep arriving.
func TestShapedConnectionKeepsItsPongs(t *testing.T) {
	const size = 16 << 10
	ts := startServer(t, func(c *config.Config) {
		c.MaxPayload = size
		c.ConnBytesPerSec, c.ConnBytesBurst = 192<<10, 32<<10
		c.IPBytesPerSec, c.IPBytesBurst = 0, 0
		c.PingInterval = 100 * time.Millisecond
		c.PongTimeout = 400 * time.Millisecond
	})
	host, code := ts.host()
	c1, _ := ts.join(host, code)
	go func() { // the host answers pings only while reading
		for {
			if _, _, err := host.c.Read(context.Background()); err != nil {
				return
			}
		}
	}()
	m := startMeter(t, c1, 0, time.Now())
	stop := make(chan struct{})
	// 40 ping intervals: at the real 20 s interval that is over 13 minutes.
	time.AfterFunc(4*time.Second, func() { close(stop) })
	sent := flood(host, 1, 0, size, stop)
	drainMeters(t, []int{sent}, m)
	if n := ts.srv.hub.metrics.pingTimeouts.Load(); n != 0 || hasLogLine(ts.logs.String(), "ping_timeout") {
		t.Fatalf("a shaped connection was dropped for a missed pong (%d)", n)
	}
	if ts.srv.hub.metrics.shapedWaits.Load() == 0 {
		t.Fatal("never shaped")
	}
	if _, peers, _ := ts.srv.Stats(); peers != 2 {
		t.Fatalf("%d peers left", peers)
	}
}

// A dead connection is still found: no frames and no pong.
func TestShapingDoesNotHideADeadPeer(t *testing.T) {
	ts := startServer(t, func(c *config.Config) {
		c.PingInterval = 100 * time.Millisecond
		c.PongTimeout = 200 * time.Millisecond
	})
	host, code := ts.host()
	ts.join(host, code) // never reads, never sends
	if m := host.readOp("peer_left"); m["peer"] != 1.0 {
		t.Fatalf("peer_left = %v", m)
	}
}

// A peer whose reader is waiting for byte tokens is closed at once when
// the room ends it, not after the wait.
func TestClosingAShapedPeerIsPrompt(t *testing.T) {
	const size = 32 << 10
	ts := startServer(t, func(c *config.Config) {
		c.MaxPayload = size
		c.ConnBytesPerSec, c.ConnBytesBurst = 8<<10, size+1 // a full frame of debt: 4 s
		c.IPBytesPerSec, c.IPBytesBurst = 0, 0
		c.PongTimeout = 60 * time.Second // clamp 15 s
	})
	host, code := ts.host("max_peers", 2)
	c1, id := ts.join(host, code)
	go func() {
		for {
			if _, _, err := c1.c.Read(context.Background()); err != nil {
				return
			}
		}
	}()
	for i := 0; i < 2; i++ {
		if err := c1.sendBin(0, make([]byte, size)); err != nil {
			t.Fatal(err)
		}
	}
	waitFor(t, "the reader to wait", 5*time.Second, func() bool { return ts.srv.hub.metrics.shapedWaits.Load() >= 1 })
	start := time.Now()
	host.sendJSON(map[string]any{"op": "kick", "peer": id})
	waitFor(t, "the kicked peer to be gone", 5*time.Second, func() bool {
		_, _, conns := ts.srv.Stats()
		return conns == 1
	})
	if el := time.Since(start); el > time.Second {
		t.Fatalf("closing a waiting peer took %v", el)
	}
}
