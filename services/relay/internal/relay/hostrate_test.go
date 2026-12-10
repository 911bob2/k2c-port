// SPDX-License-Identifier: AGPL-3.0-or-later

package relay

import (
	"sync"
	"testing"
	"time"

	"k2c/relay/internal/config"
)

// fakeClock is a clock a test moves by hand.
type fakeClock struct {
	mu  sync.Mutex
	now time.Time
}

func newFakeClock() *fakeClock { return &fakeClock{now: time.Now()} }

func (c *fakeClock) Now() time.Time {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.now
}

func (c *fakeClock) Add(d time.Duration) {
	c.mu.Lock()
	c.now = c.now.Add(d)
	c.mu.Unlock()
}

// withHostClock gives the room-creation limiter the clock (inside New, so
// before any connection can use it).
func withHostClock(c *fakeClock) Option {
	return func(s *Server, _ *options) { s.hub.hostRate.Now = c.Now }
}

// Ten rooms in a burst, the eleventh refused with rate_limited; the bucket
// refills at 30 an hour, one every two minutes.
func TestRoomCreationRate(t *testing.T) {
	clk := newFakeClock()
	ts := startServerWith(t, func(c *config.Config) {
		c.HostRatePerHour = 30
		c.HostBurst = 10
	}, withHostClock(clk))
	for i := 0; i < 10; i++ {
		h, _ := ts.host()
		h.c.CloseNow() // closing does not give the token back
	}
	x := ts.dial()
	x.sendJSON(hostMsg())
	x.expectError(ErrRateLimited, CloseProtocolError)
	if ts.srv.hub.metrics.hostsRateLimited.Load() != 1 || !hasLogLine(ts.logs.String(), "host_rate_limited") {
		t.Fatal("refusal not counted or not logged")
	}

	clk.Add(119 * time.Second) // not quite one token
	x = ts.dial()
	x.sendJSON(hostMsg())
	x.expectError(ErrRateLimited, CloseProtocolError)

	clk.Add(2 * time.Second)
	ts.host() // one more
	x = ts.dial()
	x.sendJSON(hostMsg())
	x.expectError(ErrRateLimited, CloseProtocolError)

	// Joining is not limited by it.
	clk.Add(2 * time.Minute)
	h, code := ts.host()
	ts.join(h, code)
}

// The live-room cap per address still applies on its own, and a host it
// refuses costs no creation token.
func TestRoomsPerAddressIndependentOfTheRate(t *testing.T) {
	clk := newFakeClock()
	ts := startServerWith(t, func(c *config.Config) {
		c.HostRatePerHour = 30
		c.HostBurst = 3
		c.MaxRoomsPerIP = 2
	}, withHostClock(clk))
	h1, _ := ts.host()
	ts.host()
	for i := 0; i < 5; i++ { // refused by the live-room cap, not by the rate
		x := ts.dial()
		x.sendJSON(hostMsg())
		x.expectError(ErrRateLimited, CloseProtocolError)
	}
	if n := ts.srv.hub.metrics.hostsRateLimited.Load(); n != 0 {
		t.Fatalf("the live-room cap charged the creation rate (%d)", n)
	}
	h1.c.CloseNow()
	waitFor(t, "room closed", 2*time.Second, func() bool { r, _, _ := ts.srv.Stats(); return r == 1 })
	ts.host() // the third token
	x := ts.dial()
	x.sendJSON(hostMsg())
	x.expectError(ErrRateLimited, CloseProtocolError) // two live rooms again
}
