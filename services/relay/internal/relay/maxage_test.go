// SPDX-License-Identifier: AGPL-3.0-or-later

package relay

import (
	"encoding/json"
	"sync"
	"testing"
	"time"

	"github.com/coder/websocket"

	"k2c/relay/internal/config"
)

// readUntilOp skips binary frames until a text frame with op arrives.
func (c *wsClient) readUntilOp(op string) map[string]any {
	c.t.Helper()
	for {
		typ, b, err := c.read()
		if err != nil {
			c.t.Fatalf("waiting for %q: %v", op, err)
		}
		if typ != websocket.MessageText {
			continue
		}
		var m map[string]any
		if err := json.Unmarshal(b, &m); err != nil {
			c.t.Fatalf("bad JSON %q: %v", b, err)
		}
		if m["op"] == op {
			return m
		}
	}
}

// A room is closed at K2C_RELAY_ROOM_MAX_AGE however busy it is: every
// member gets room_closed max_age and close 4001.
func TestRoomMaxAge(t *testing.T) {
	ts := startServer(t, func(c *config.Config) {
		c.RoomMaxAge = 300 * time.Millisecond
		c.IdleTTL = time.Hour
	})
	start := time.Now()
	host, code := ts.host()
	c1, _ := ts.join(host, code)
	c2, _ := ts.join(host, code)

	// Traffic all along: activity must not extend the room's life.
	stop := make(chan struct{})
	var wg sync.WaitGroup
	wg.Add(1)
	go func() {
		defer wg.Done()
		for {
			select {
			case <-stop:
				return
			case <-time.After(10 * time.Millisecond):
			}
			if c1.sendBin(0, []byte("still here")) != nil {
				return
			}
		}
	}()
	for _, c := range []*wsClient{host, c1, c2} {
		m := c.readUntilOp("room_closed")
		if m["reason"] != ReasonMaxAge {
			t.Fatalf("room_closed %v", m)
		}
	}
	close(stop)
	wg.Wait()
	for _, c := range []*wsClient{host, c2} {
		c.expectClose(CloseRoomClosed, ReasonMaxAge)
	}
	if el := time.Since(start); el < 300*time.Millisecond || el > 3*time.Second {
		t.Fatalf("closed after %v", el)
	}
	if ts.srv.hub.metrics.roomClosedReasons[ReasonMaxAge].Load() != 1 {
		t.Fatal("max_age not counted")
	}
}

// 0 switches the age limit off.
func TestRoomMaxAgeOff(t *testing.T) {
	ts := startServer(t, func(c *config.Config) {
		c.RoomMaxAge = 0
		c.IdleTTL = time.Hour
	})
	host, code := ts.host()
	c1, _ := ts.join(host, code)
	time.Sleep(300 * time.Millisecond)
	if err := c1.sendBin(0, []byte("x")); err != nil {
		t.Fatal(err)
	}
	if src, p := host.readBin(); src != 1 || string(p) != "x" {
		t.Fatalf("got %d %q", src, p)
	}
}
