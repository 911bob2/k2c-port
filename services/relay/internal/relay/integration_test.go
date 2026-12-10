// SPDX-License-Identifier: AGPL-3.0-or-later

package relay

import (
	"context"
	"io"
	"net/http"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/coder/websocket"

	"k2c/relay/internal/config"
)

func TestHTTPEndpoints(t *testing.T) {
	ts := startServer(t, func(c *config.Config) { c.Metrics = true })

	resp, err := http.Get(ts.base + "/")
	if err != nil {
		t.Fatal(err)
	}
	body, _ := io.ReadAll(resp.Body)
	resp.Body.Close()
	if resp.StatusCode != 200 || !strings.HasPrefix(string(body), "k2c-relay test") ||
		!strings.HasPrefix(resp.Header.Get("Content-Type"), "text/plain") {
		t.Fatalf("GET / = %d %q", resp.StatusCode, body)
	}

	h := ts.getJSON("/healthz")
	if h["status"] != "ok" || h["version"] != "test" || h["rooms"] != 0.0 || h["peers"] != 0.0 {
		t.Fatalf("healthz = %v", h)
	}
	if _, ok := h["uptime_s"].(float64); !ok {
		t.Fatalf("uptime_s missing: %v", h)
	}

	host, code := ts.host()
	ts.join(host, code)
	h = ts.getJSON("/healthz")
	if h["rooms"] != 1.0 || h["peers"] != 2.0 {
		t.Fatalf("healthz with a room = %v", h)
	}

	resp, err = http.Get(ts.base + "/metrics")
	if err != nil {
		t.Fatal(err)
	}
	body, _ = io.ReadAll(resp.Body)
	resp.Body.Close()
	for _, want := range []string{"k2c_relay_rooms 1\n", "k2c_relay_peers 2\n", `k2c_relay_joins_total{result="ok"} 1`,
		"k2c_relay_send_queue_max_bytes ", "k2c_relay_send_queue_max_frames "} {
		if !strings.Contains(string(body), want) {
			t.Errorf("metrics missing %q:\n%s", want, body)
		}
	}

	// Metrics are off unless asked for: the public port must not expose them.
	plain := startServer(t, nil)
	resp, err = http.Get(plain.base + "/metrics")
	if err != nil {
		t.Fatal(err)
	}
	resp.Body.Close()
	if resp.StatusCode != 404 {
		t.Fatalf("metrics served by default: %d", resp.StatusCode)
	}

	resp, err = http.Get(ts.base + "/nope")
	if err != nil {
		t.Fatal(err)
	}
	resp.Body.Close()
	if resp.StatusCode != 404 {
		t.Fatalf("unknown path: %d", resp.StatusCode)
	}
}

// Host plus two clients exchange frames in both directions concurrently;
// every stream must arrive complete and in order with correct source ids.
func TestRelayHostAndTwoClients(t *testing.T) {
	ts := startServer(t, nil)
	host, code := ts.host()
	c1, id1 := ts.join(host, code)
	if id1 != 1 {
		t.Fatalf("first client id %d", id1)
	}
	c2 := ts.dial()
	c2.sendJSON(joinMsg(code))
	j := c2.readOp("joined")
	if j["peer"] != 2.0 || j["host"] != 0.0 {
		t.Fatalf("joined = %v", j)
	}
	if peers := j["peers"].([]any); len(peers) != 3 || peers[0] != 0.0 || peers[1] != 1.0 || peers[2] != 2.0 {
		t.Fatalf("peers = %v", j["peers"])
	}
	host.readOp("peer_joined")

	const n = 300
	var wg sync.WaitGroup
	errs := make(chan error, 8)
	send := func(c *wsClient, dst byte, stream int) {
		defer wg.Done()
		for i := 0; i < n; i++ {
			if err := c.sendBin(dst, seqPayload(stream, i, 64+i%200)); err != nil {
				errs <- err
				return
			}
		}
	}
	wg.Add(4)
	go send(c1, 0, 1)
	go send(c2, 0, 2)
	go send(host, 1, 10)
	go send(host, 2, 20)

	// Host receives 2n frames interleaved from two sources, each in order.
	next := map[byte]int{}
	for k := 0; k < 2*n; k++ {
		src, p := host.readBin()
		if src != 1 && src != 2 {
			t.Fatalf("host got frame from %d", src)
		}
		checkSeqPayload(t, p, int(src), next[src])
		next[src]++
	}
	for _, c := range []struct {
		cl     *wsClient
		stream int
	}{{c1, 10}, {c2, 20}} {
		for i := 0; i < n; i++ {
			src, p := c.cl.readBin()
			if src != 0 {
				t.Fatalf("client got frame from %d", src)
			}
			checkSeqPayload(t, p, c.stream, i)
		}
	}
	wg.Wait()
	close(errs)
	for err := range errs {
		t.Fatal(err)
	}
	host.barrier()
	c1.barrier()
	c2.barrier()
}

func TestPeerIsolationBetweenRooms(t *testing.T) {
	ts := startServer(t, nil)
	hA, codeA := ts.host()
	hB, codeB := ts.host()
	if codeA == codeB {
		t.Fatal("two rooms share a code")
	}
	a1, _ := ts.join(hA, codeA)
	b1, _ := ts.join(hB, codeB)

	for i := 0; i < 20; i++ {
		hA.sendBin(1, []byte("to-A1"))
		a1.sendBin(0, []byte("from-A1"))
	}
	for i := 0; i < 20; i++ {
		if src, p := a1.readBin(); src != 0 || string(p) != "to-A1" {
			t.Fatalf("a1 got %d %q", src, p)
		}
		if src, p := hA.readBin(); src != 1 || string(p) != "from-A1" {
			t.Fatalf("hA got %d %q", src, p)
		}
	}
	// Room B saw nothing.
	hB.barrier()
	b1.barrier()
}

func TestAddressingRules(t *testing.T) {
	ts := startServer(t, nil)
	host, code := ts.host()
	c1, _ := ts.join(host, code)
	c2, _ := ts.join(host, code)

	c1.sendBin(2, []byte("client to client")) // dropped
	c1.sendBin(1, []byte("to self"))          // dropped
	host.sendBin(0, []byte("host to self"))   // dropped
	host.sendBin(77, []byte("unknown"))       // dropped
	c1.sendBin(0, nil)                        // empty payload is fine
	if src, p := host.readBin(); src != 1 || len(p) != 0 {
		t.Fatalf("host got %d %q", src, p)
	}
	host.barrier()
	c1.barrier()
	c2.barrier()
}

func TestRoomFull(t *testing.T) {
	ts := startServer(t, nil)
	host, code := ts.host("max_peers", 2)
	ts.join(host, code)
	c := ts.dial()
	c.sendJSON(joinMsg(code))
	c.expectError(ErrRoomFull, CloseProtocolError)
	host.barrier()
}

func TestLockedRoom(t *testing.T) {
	ts := startServer(t, nil)
	host, code := ts.host()
	host.sendJSON(map[string]any{"op": "lock", "locked": true})
	if m := host.readOp("locked"); m["locked"] != true {
		t.Fatalf("locked = %v", m)
	}
	c := ts.dial()
	c.sendJSON(joinMsg(code))
	c.expectError(ErrRoomFull, CloseProtocolError)

	host.sendJSON(map[string]any{"op": "lock", "locked": false})
	if m := host.readOp("locked"); m["locked"] != false {
		t.Fatalf("locked = %v", m)
	}
	c1, _ := ts.join(host, code)

	// Only the host may lock.
	c1.sendJSON(map[string]any{"op": "lock", "locked": true})
	c1.expectError(ErrBadRequest, CloseProtocolError)
	if m := host.readOp("peer_left"); m["peer"] != 1.0 {
		t.Fatalf("peer_left = %v", m)
	}
}

func TestKick(t *testing.T) {
	ts := startServer(t, nil)
	host, code := ts.host("max_peers", 2)
	c1, id := ts.join(host, code)

	host.sendJSON(map[string]any{"op": "kick", "peer": id})
	c1.expectError(ErrKicked, CloseProtocolError)
	if m := host.readOp("kicked"); m["peer"] != float64(id) {
		t.Fatalf("kicked = %v", m)
	}
	if m := host.readOp("peer_left"); m["peer"] != float64(id) {
		t.Fatalf("peer_left = %v", m)
	}
	// The place is free again.
	c2, id2 := ts.join(host, code)
	if err := c2.sendBin(0, []byte("hi")); err != nil {
		t.Fatal(err)
	}
	if src, p := host.readBin(); int(src) != id2 || string(p) != "hi" {
		t.Fatalf("host got %d %q", src, p)
	}
	// A member that already left, or never was, is no error; the link stays up.
	host.sendJSON(map[string]any{"op": "kick", "peer": id})
	host.sendJSON(map[string]any{"op": "kick", "peer": 200})
	host.barrier()

	// Only the host may kick; the host cannot kick itself or a malformed id.
	c2.sendJSON(map[string]any{"op": "kick", "peer": 0})
	c2.expectError(ErrBadRequest, CloseProtocolError)
	host.readOp("peer_left")
	for _, bad := range []any{0, 256, -1, "1", nil} {
		h, _ := ts.host()
		h.sendJSON(map[string]any{"op": "kick", "peer": bad})
		h.expectError(ErrBadRequest, CloseProtocolError)
	}
}

func TestWrongCodeAndNormalisation(t *testing.T) {
	ts := startServer(t, nil)
	host, code := ts.host()

	for _, bad := range []string{"ZZZZZZ", "abc", "OOOOOO", ""} {
		if bad == code {
			continue
		}
		c := ts.dial()
		c.sendJSON(joinMsg(bad))
		c.expectError(ErrRoomNotFound, CloseProtocolError)
	}
	// Lower case with spaces and dashes is accepted.
	messy := " " + strings.ToLower(code[:3]) + "-" + code[3:4] + " " + strings.ToLower(code[4:])
	c := ts.dial()
	c.sendJSON(joinMsg(messy))
	c.readOp("joined")
	host.readOp("peer_joined")
}

func TestHandshakeErrors(t *testing.T) {
	ts := startServer(t, nil)
	host, code := ts.host()

	cases := []struct {
		name string
		send func(c *wsClient)
		want string
	}{
		{"binary first", func(c *wsClient) { c.sendBin(0, []byte("x")) }, ErrBadRequest},
		{"malformed json", func(c *wsClient) { c.sendText("{nope") }, ErrBadRequest},
		{"unknown op", func(c *wsClient) { c.sendJSON(map[string]any{"op": "dance"}) }, ErrBadRequest},
		{"missing proto", func(c *wsClient) { c.sendJSON(map[string]any{"op": "host", "app": "a", "net": "n"}) }, ErrBadRequest},
		{"proto 2", func(c *wsClient) { c.sendJSON(hostMsg("proto", 2)) }, ErrUnsupportedProto},
		{"join proto 2", func(c *wsClient) { c.sendJSON(joinMsg(code, "proto", 2)) }, ErrUnsupportedProto},
		{"long app", func(c *wsClient) { c.sendJSON(hostMsg("app", strings.Repeat("a", 33))) }, ErrBadRequest},
		{"empty net", func(c *wsClient) { c.sendJSON(hostMsg("net", "")) }, ErrBadRequest},
		{"max_peers 4", func(c *wsClient) { c.sendJSON(hostMsg("max_peers", 4)) }, ErrBadRequest},
		{"max_peers 1", func(c *wsClient) { c.sendJSON(hostMsg("max_peers", 1)) }, ErrBadRequest},
		{"join no code", func(c *wsClient) { c.sendJSON(map[string]any{"op": "join", "proto": 1, "app": "k2c", "net": "net1"}) }, ErrBadRequest},
		{"app mismatch", func(c *wsClient) { c.sendJSON(joinMsg(code, "app", "other")) }, ErrAppMismatch},
		{"net mismatch", func(c *wsClient) { c.sendJSON(joinMsg(code, "net", "net2")) }, ErrNetMismatch},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			c := ts.dial()
			c.t = t
			tc.send(c)
			c.expectError(tc.want, CloseProtocolError)
		})
	}
	host.barrier()

	// A second host/join after the handshake is a protocol error.
	host.sendJSON(hostMsg())
	host.expectError(ErrBadRequest, CloseProtocolError)
}

func TestHandshakeTimeout(t *testing.T) {
	ts := startServer(t, func(c *config.Config) { c.HandshakeTimeout = 200 * time.Millisecond })
	c := ts.dial()
	start := time.Now()
	c.expectError(ErrBadRequest, CloseProtocolError)
	if el := time.Since(start); el < 150*time.Millisecond || el > 3*time.Second {
		t.Fatalf("closed after %v", el)
	}
}

func TestHostLeaves(t *testing.T) {
	ts := startServer(t, nil)
	host, code := ts.host()
	c1, _ := ts.join(host, code)
	c2, _ := ts.join(host, code)
	host.sendBin(1, []byte("last words"))
	host.c.Close(websocket.StatusNormalClosure, "bye")

	if src, p := c1.readBin(); src != 0 || string(p) != "last words" {
		t.Fatalf("c1 got %d %q", src, p)
	}
	for _, c := range []*wsClient{c1, c2} {
		if m := c.readOp("room_closed"); m["reason"] != ReasonHostLeft {
			t.Fatalf("room_closed = %v", m)
		}
		c.expectClose(CloseRoomClosed, ReasonHostLeft)
	}
	waitFor(t, "room removal", 2*time.Second, func() bool {
		rooms, peers, _ := ts.srv.Stats()
		return rooms == 0 && peers == 0
	})
	c := ts.dial()
	c.sendJSON(joinMsg(code))
	c.expectError(ErrRoomNotFound, CloseProtocolError)
}

func TestClientLeavesAndIDsNotReused(t *testing.T) {
	ts := startServer(t, nil)
	host, code := ts.host()
	c1, _ := ts.join(host, code)
	ts.join(host, code)
	c1.c.Close(websocket.StatusNormalClosure, "")
	if m := host.readOp("peer_left"); m["peer"] != 1.0 {
		t.Fatalf("peer_left = %v", m)
	}
	c3 := ts.dial()
	c3.sendJSON(joinMsg(code))
	j := c3.readOp("joined")
	if j["peer"] != 3.0 {
		t.Fatalf("new client got id %v, want 3", j["peer"])
	}
	if pj := host.readOp("peer_joined"); pj["peer"] != 3.0 {
		t.Fatalf("peer_joined = %v", pj)
	}
	host.sendBin(1, []byte("to departed")) // silently dropped
	host.sendBin(3, []byte("to newcomer"))
	if src, p := c3.readBin(); src != 0 || string(p) != "to newcomer" {
		t.Fatalf("c3 got %d %q", src, p)
	}
	host.barrier()
}

func TestAppPing(t *testing.T) {
	ts := startServer(t, nil)
	host, _ := ts.host()
	host.sendText(`{"op":"ping","t":1234567890123.5}`)
	_, b, err := host.read()
	if err != nil || string(b) != `{"op":"pong","t":1234567890123.5}` {
		t.Fatalf("pong = %q %v", b, err)
	}
	host.sendText(`{"op":"ping"}`)
	if _, b, _ := host.read(); string(b) != `{"op":"pong"}` {
		t.Fatalf("pong without t = %q", b)
	}
	host.sendText(`{"op":"something_new","x":1}`) // ignored
	host.barrier()
	host.sendText(`{"op":"ping","t":"str"}`)
	host.expectError(ErrBadRequest, CloseProtocolError)
}

func TestSlowConsumerIsDropped(t *testing.T) {
	ts := startServer(t, func(c *config.Config) {
		c.SendQueue = 8
		c.WriteTimeout = 2 * time.Second
	})
	host, code := ts.host()
	slow, _ := ts.join(host, code) // never reads again
	_ = slow

	stop := make(chan struct{})
	var wg sync.WaitGroup
	wg.Add(1)
	go func() {
		defer wg.Done()
		payload := make([]byte, 60000)
		for i := 0; i < 20000; i++ {
			select {
			case <-stop:
				return
			default:
			}
			if host.sendBin(1, payload) != nil {
				return
			}
		}
	}()
	m := host.readOp("peer_left")
	close(stop)
	wg.Wait()
	if m["peer"] != 1.0 {
		t.Fatalf("peer_left = %v", m)
	}
	if ts.srv.hub.metrics.slowConsumers.Load() == 0 {
		t.Fatal("slow consumer not counted")
	}
	if !hasLogLine(ts.logs.String(), "slow_consumer") {
		t.Fatal("slow consumer not logged")
	}
	host.barrier() // the host itself is unaffected
}

func TestOversizedFrames(t *testing.T) {
	ts := startServer(t, func(c *config.Config) { c.MaxPayload = 1024 })
	host, code := ts.host()
	c1, _ := ts.join(host, code)

	// Exactly the maximum is fine.
	c1.sendBin(0, make([]byte, 1024))
	if _, p := host.readBin(); len(p) != 1024 {
		t.Fatalf("got %d bytes", len(p))
	}
	// One byte more closes the connection with 1009.
	c1.sendBin(0, make([]byte, 1025))
	c1.expectError(ErrPayloadTooLarge, websocket.StatusMessageTooBig)
	host.readOp("peer_left")

	// Oversized control frames too.
	host.sendText(`{"op":"ping","pad":"` + strings.Repeat("x", MaxControlFrame) + `"}`)
	host.expectError(ErrPayloadTooLarge, websocket.StatusMessageTooBig)
}

func TestJoinRateLimitPerIP(t *testing.T) {
	ts := startServer(t, func(c *config.Config) {
		c.TrustProxy = true
		c.JoinFailBurst = 3
		c.JoinFailPerMin = 0.001
	})
	host, code := ts.host()
	ipA := withHeader("X-Forwarded-For", "198.51.100.1")
	ipB := withHeader("X-Forwarded-For", "198.51.100.2")
	for i := 0; i < 3; i++ {
		c := ts.dial(ipA)
		c.sendJSON(joinMsg("ZZZZZZ"))
		c.expectError(ErrRoomNotFound, CloseProtocolError)
	}
	// Budget exhausted: even the right code is refused for this IP.
	c := ts.dial(ipA)
	c.sendJSON(joinMsg(code))
	c.expectError(ErrRateLimited, CloseProtocolError)
	// Another IP is unaffected.
	c = ts.dial(ipB)
	c.sendJSON(joinMsg(code))
	c.readOp("joined")
	host.readOp("peer_joined")
	if !strings.Contains(ts.logs.String(), `"ip":"198.51.100.0/24"`) {
		t.Fatal("expected masked IP in logs")
	}
	if strings.Contains(ts.logs.String(), `"ip":"198.51.100.1"`) {
		t.Fatal("full IP must not be logged as the ip field")
	}
}

func TestJoinRateLimitGlobal(t *testing.T) {
	ts := startServer(t, func(c *config.Config) {
		c.TrustProxy = true
		c.JoinFailGlobalBurst = 2
		c.JoinFailGlobalPerSec = 0.001
	})
	for i, ip := range []string{"203.0.113.1", "203.0.113.2"} {
		c := ts.dial(withHeader("X-Forwarded-For", ip))
		c.sendJSON(joinMsg("ZZZZZZ"))
		c.expectError(ErrRoomNotFound, CloseProtocolError)
		_ = i
	}
	// The global budget is empty. An address that failed itself is refused,
	// even with the right code ...
	host, code := ts.host()
	c := ts.dial(withHeader("X-Forwarded-For", "203.0.113.1"))
	c.sendJSON(joinMsg(code))
	c.expectError(ErrRateLimited, CloseProtocolError)
	// ... but the global limit is no lockout: an address without failures of
	// its own keeps its first attempt; with the right code it joins ...
	c = ts.dial(withHeader("X-Forwarded-For", "203.0.113.4"))
	c.sendJSON(joinMsg(code))
	c.readOp("joined")
	host.readOp("peer_joined")
	// ... with a wrong one it fails once and is then refused like the others.
	c = ts.dial(withHeader("X-Forwarded-For", "203.0.113.3"))
	c.sendJSON(joinMsg("ZZZZZZ"))
	c.expectError(ErrRoomNotFound, CloseProtocolError)
	c = ts.dial(withHeader("X-Forwarded-For", "203.0.113.3"))
	c.sendJSON(joinMsg("YYYYYY"))
	c.expectError(ErrRateLimited, CloseProtocolError)
}

// Per-address limits take an IPv6 client's /64 as one address, so fresh
// addresses from the same network do not reset them.
func TestIPv6LimitsPerPrefix(t *testing.T) {
	ts := startServer(t, func(c *config.Config) {
		c.TrustProxy = true
		c.JoinFailBurst = 2
		c.JoinFailPerMin = 0.001
	})
	for _, ip := range []string{"2001:db8:1:2::a", "2001:db8:1:2::b"} {
		c := ts.dial(withHeader("X-Forwarded-For", ip))
		c.sendJSON(joinMsg("ZZZZZZ"))
		c.expectError(ErrRoomNotFound, CloseProtocolError)
	}
	c := ts.dial(withHeader("X-Forwarded-For", "2001:db8:1:2:ffff::1"))
	c.sendJSON(joinMsg("ZZZZZZ"))
	c.expectError(ErrRateLimited, CloseProtocolError)
	// Another /64 is another subscriber.
	c = ts.dial(withHeader("X-Forwarded-For", "2001:db8:1:3::a"))
	c.sendJSON(joinMsg("ZZZZZZ"))
	c.expectError(ErrRoomNotFound, CloseProtocolError)
}

// One address cannot hold the whole room budget.
func TestRoomsPerAddress(t *testing.T) {
	ts := startServer(t, func(c *config.Config) {
		c.TrustProxy = true
		c.MaxRoomsPerIP = 2
	})
	var hosts []*wsClient
	for i := 0; i < 2; i++ {
		h := ts.dial(withHeader("X-Forwarded-For", "2001:db8:5:5::"+string(rune('1'+i))))
		h.sendJSON(hostMsg())
		h.readOp("hosted")
		hosts = append(hosts, h)
	}
	h := ts.dial(withHeader("X-Forwarded-For", "2001:db8:5:5::9"))
	h.sendJSON(hostMsg())
	h.expectError(ErrRateLimited, CloseProtocolError)
	// Others still host.
	other := ts.dial(withHeader("X-Forwarded-For", "198.51.100.9"))
	other.sendJSON(hostMsg())
	other.readOp("hosted")
	// A closed room frees its place.
	hosts[0].c.Close(websocket.StatusNormalClosure, "bye")
	waitFor(t, "room closed", 5*time.Second, func() bool { r, _, _ := ts.srv.Stats(); return r == 2 })
	h = ts.dial(withHeader("X-Forwarded-For", "2001:db8:5:5::9"))
	h.sendJSON(hostMsg())
	h.readOp("hosted")
}

func TestConnectionLimits(t *testing.T) {
	t.Run("rate", func(t *testing.T) {
		ts := startServer(t, func(c *config.Config) {
			c.ConnBurst = 2
			c.ConnRatePerMin = 0.001
		})
		ts.dial()
		ts.dial()
		c, err := ts.dialErr()
		if err == nil || c.resp == nil || c.resp.StatusCode != http.StatusTooManyRequests {
			t.Fatalf("third connection: err=%v resp=%v", err, c.resp)
		}
	})
	t.Run("per-ip concurrency", func(t *testing.T) {
		ts := startServer(t, func(c *config.Config) { c.MaxConnsPerIP = 2 })
		a := ts.dial()
		ts.dial()
		c, err := ts.dialErr()
		if err == nil || c.resp.StatusCode != http.StatusTooManyRequests {
			t.Fatalf("third connection: %v", err)
		}
		a.c.Close(websocket.StatusNormalClosure, "")
		waitFor(t, "slot release", 2*time.Second, func() bool { _, err := ts.dialErr(); return err == nil })
	})
	t.Run("server full", func(t *testing.T) {
		ts := startServer(t, func(c *config.Config) { c.MaxRooms = 1 })
		ts.host()
		c := ts.dial()
		c.sendJSON(hostMsg())
		c.expectError(ErrServerFull, CloseProtocolError)
	})
	t.Run("origin", func(t *testing.T) {
		ts := startServer(t, func(c *config.Config) { c.AllowedOrigins = []string{"game.example"} })
		c, err := ts.dialErr(withHeader("Origin", "https://evil.example"))
		if err == nil || c.resp.StatusCode != http.StatusForbidden {
			t.Fatalf("foreign origin: %v", err)
		}
		ts.dial(withHeader("Origin", "https://game.example"))
		ts.dial() // no Origin: non-browser client
	})
	t.Run("null origin", func(t *testing.T) {
		// Refused without a Play page here (the sandboxed frame of any site
		// sends it); accepted with one (the game frame of this server's own
		// Play page).
		ts := startServer(t, nil)
		c, err := ts.dialErr(withHeader("Origin", "null"))
		if err == nil || c.resp.StatusCode != http.StatusForbidden {
			t.Fatalf("Origin: null without a Play page: %v", err)
		}
		play := startServerWith(t, nil, WithPlayPage())
		play.dial(withHeader("Origin", "null"))
		c, err = play.dialErr(withHeader("Origin", "https://evil.example"))
		if err == nil || c.resp.StatusCode != http.StatusForbidden {
			t.Fatalf("foreign origin with a Play page: %v", err)
		}
	})
}

func TestIdleRoomExpires(t *testing.T) {
	ts := startServer(t, func(c *config.Config) { c.IdleTTL = 400 * time.Millisecond })
	host, code := ts.host()
	c1, _ := ts.join(host, code)

	// Traffic keeps the room alive past the TTL.
	for i := 0; i < 8; i++ {
		time.Sleep(100 * time.Millisecond)
		c1.barrier()
	}
	start := time.Now()
	for _, c := range []*wsClient{host, c1} {
		if m := c.readOp("room_closed"); m["reason"] != ReasonIdle {
			t.Fatalf("room_closed = %v", m)
		}
		c.expectClose(CloseRoomClosed, ReasonIdle)
	}
	if el := time.Since(start); el > 3*time.Second {
		t.Fatalf("idle close took %v", el)
	}
}

func TestPingTimeoutDropsUnresponsivePeer(t *testing.T) {
	ts := startServer(t, func(c *config.Config) {
		c.PingInterval = 100 * time.Millisecond
		c.PongTimeout = 200 * time.Millisecond
	})
	host, code := ts.host()
	ts.join(host, code) // this client never reads, so never answers pings
	// The host keeps reading (and so answering pings) while waiting.
	if m := host.readOp("peer_left"); m["peer"] != 1.0 {
		t.Fatalf("peer_left = %v", m)
	}
	if ts.srv.hub.metrics.pingTimeouts.Load() == 0 {
		t.Fatal("ping timeout not counted")
	}
}

func TestGracefulShutdown(t *testing.T) {
	ts := startServer(t, nil)
	host, code := ts.host()
	c1, _ := ts.join(host, code)
	pending := ts.dial() // connected but no handshake yet

	errc := make(chan error, 1)
	go func() {
		ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
		defer cancel()
		errc <- ts.srv.Shutdown(ctx)
	}()
	for _, c := range []*wsClient{host, c1} {
		if m := c.readOp("room_closed"); m["reason"] != ReasonShutdown {
			t.Fatalf("room_closed = %v", m)
		}
		c.expectClose(websocket.StatusGoingAway, ReasonShutdown)
	}
	pending.expectClose(websocket.StatusGoingAway, ReasonShutdown)
	select {
	case err := <-errc:
		if err != nil {
			t.Fatalf("shutdown: %v", err)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("shutdown did not finish")
	}
	if _, _, conns := ts.srv.Stats(); conns != 0 {
		t.Fatalf("%d connections left", conns)
	}
	if _, err := ts.dialErr(); err == nil {
		t.Fatal("dial after shutdown succeeded")
	}
}

func TestShutdownForcesUnresponsivePeers(t *testing.T) {
	ts := startServer(t, nil)
	host, code := ts.host()
	ts.join(host, code) // never reads: will not answer the close handshake
	_ = host
	ctx, cancel := context.WithTimeout(context.Background(), 300*time.Millisecond)
	defer cancel()
	start := time.Now()
	err := ts.srv.Shutdown(ctx)
	if el := time.Since(start); el > 3*time.Second {
		t.Fatalf("forced shutdown took %v", el)
	}
	if err == nil {
		t.Log("all peers closed within the deadline")
	}
	if _, _, conns := ts.srv.Stats(); conns != 0 {
		t.Fatalf("%d connections left", conns)
	}
}
