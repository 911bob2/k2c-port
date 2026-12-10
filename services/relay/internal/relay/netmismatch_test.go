// SPDX-License-Identifier: AGPL-3.0-or-later

package relay

import (
	"strings"
	"testing"
)

// joinRefused dials, joins code with the given extra handshake fields and
// returns the error object it gets (the close 4000 is checked too).
func (ts *testServer) joinRefused(code string, extra ...any) map[string]any {
	ts.t.Helper()
	c := ts.dial()
	c.sendJSON(joinMsg(code, extra...))
	m := c.readOp("error")
	c.expectClose(CloseProtocolError, m["code"].(string))
	return m
}

// Both sides sent "patch": the joiner learns the host's net and patch, the
// host learns the joiner's, at most once every joinRefusedEvery per room.
func TestNetMismatchTellsBothSides(t *testing.T) {
	ts := startServer(t, nil)
	host, code := ts.host("net", "2.5.0/p3/m1", "patch", "0.1.0")

	m := ts.joinRefused(code, "net", "2.5.0/p3/m2", "patch", "0.2.0")
	if m["code"] != ErrNetMismatch || m["host_net"] != "2.5.0/p3/m1" || m["host_patch"] != "0.1.0" {
		t.Fatalf("joiner got %v", m)
	}
	r := host.readOp("join_refused")
	if r["code"] != ErrNetMismatch || r["net"] != "2.5.0/p3/m2" || r["patch"] != "0.2.0" || len(r) != 4 {
		t.Fatalf("host got %v", r)
	}

	// A second refusal soon after reaches the joiner in full, the host not.
	m = ts.joinRefused(code, "net", "2.5.1/p3/m1", "patch", "0.1.0")
	if m["host_net"] != "2.5.0/p3/m1" {
		t.Fatalf("second joiner got %v", m)
	}
	host.barrier() // nothing queued before the pong
	if n := ts.srv.hub.metrics.joinsRefusedTold.Load(); n != 1 {
		t.Fatalf("%d notices, want 1", n)
	}

	// The host's room is fine and a matching joiner gets in.
	c := ts.dial()
	c.sendJSON(joinMsg(code, "net", "2.5.0/p3/m1", "patch", "0.1.0"))
	c.readOp("joined")
	host.readOp("peer_joined")
}

// A joiner that sent no patch (an older game) gets the error exactly as
// before; the host, which did send one, still hears of it, without a patch.
func TestNetMismatchOldJoiner(t *testing.T) {
	ts := startServer(t, nil)
	host, code := ts.host("net", "a/p1/m1", "patch", "0.1.0")
	m := ts.joinRefused(code, "net", "a/p1/m0")
	if len(m) != 3 || m["code"] != ErrNetMismatch || m["message"] == nil {
		t.Fatalf("old joiner got %v, want only op, code, message", m)
	}
	r := host.readOp("join_refused")
	if r["net"] != "a/p1/m0" || r["patch"] != nil {
		t.Fatalf("host got %v", r)
	}
}

// A host that sent no patch hears nothing (an older game would not know the
// op); a joiner with a patch gets host_net but no host_patch.
func TestNetMismatchOldHost(t *testing.T) {
	ts := startServer(t, nil)
	host, code := ts.host("net", "a/p1/m1")
	m := ts.joinRefused(code, "net", "a/p1/m2", "patch", "0.2.0")
	if m["host_net"] != "a/p1/m1" {
		t.Fatalf("joiner got %v", m)
	}
	if _, ok := m["host_patch"]; ok {
		t.Fatalf("host_patch present: %v", m)
	}
	host.barrier()
}

// A malformed patch is no patch, never an error; other refusals carry none of
// the host's details.
func TestPatchFieldIsNeverAnError(t *testing.T) {
	ts := startServer(t, nil)
	for _, bad := range []any{42, "", "has space", strings.Repeat("x", 33), "café", nil, []any{"0.1"}} {
		h, code := ts.host("patch", bad)
		m := ts.joinRefused(code, "net", "other", "patch", bad)
		if _, ok := m["host_net"]; ok {
			t.Fatalf("patch %#v: joiner treated as sending one: %v", bad, m)
		}
		h.barrier() // and the host, without a valid patch, got no join_refused
	}
	host, code := ts.host("patch", "0.1.0")
	for _, refusal := range []struct {
		code  string
		extra []any
	}{
		{ErrAppMismatch, []any{"app", "other", "patch", "0.1.0"}},
		{ErrRoomNotFound, []any{"patch", "0.1.0"}},
	} {
		c := code
		if refusal.code == ErrRoomNotFound {
			c = "ZZZZZZ"
		}
		m := ts.joinRefused(c, refusal.extra...)
		if m["code"] != refusal.code || m["host_net"] != nil || m["host_patch"] != nil {
			t.Fatalf("got %v", m)
		}
	}
	host.barrier()
}
