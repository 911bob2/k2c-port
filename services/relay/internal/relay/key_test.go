// SPDX-License-Identifier: AGPL-3.0-or-later

package relay

import (
	"strings"
	"testing"

	"k2c/relay/internal/config"
)

const testKey = "correct-horse-battery-staple-42"

// An open server takes handshakes with no key and with any key alike.
func TestOpenServerIgnoresKeys(t *testing.T) {
	ts := startServer(t, nil)
	host, code := ts.host("key", "whatever the player typed")
	c := ts.dial()
	c.sendJSON(joinMsg(code, "key", "something else entirely"))
	c.readOp("joined")
	host.readOp("peer_joined")
	h2, code2 := ts.host() // and none at all
	ts.join(h2, code2)
	ts.host("key", 42) // not even a string: still ignored, not malformed
	if ts.getJSON("/healthz")["open"] != true {
		t.Fatal("open server says it is closed")
	}
}

// A closed server: a missing or wrong key is key_required with close 4000,
// for host and join alike; each refusal is a failed attempt of the address;
// the right key works; the key never shows in the log, at any level.
func TestClosedServerNeedsTheKey(t *testing.T) {
	ts := startServer(t, func(c *config.Config) {
		c.Key = testKey
		c.JoinFailPerMin = 10
		c.JoinFailBurst = 10
	})
	if ts.getJSON("/healthz")["open"] != false {
		t.Fatal("closed server says it is open")
	}

	// The right key first, so a room exists to join.
	host, code := ts.host("key", testKey)
	c := ts.dial()
	c.sendJSON(joinMsg(code, "key", testKey))
	c.readOp("joined")
	host.readOp("peer_joined")

	refused := []map[string]any{
		hostMsg(), // no key
		hostMsg("key", "wrong-key-wrong-key-wrong"), // wrong key
		hostMsg("key", testKey[:len(testKey)-1]),    // almost
		hostMsg("key", 42),                          // not a string
		joinMsg(code),                               // join without
		joinMsg(code, "key", strings.ToUpper(testKey)),
	}
	for _, m := range refused {
		x := ts.dial()
		x.sendJSON(m)
		x.expectError(ErrKeyRequired, CloseProtocolError)
	}
	// Ten failures in all use up the address's budget...
	for i := len(refused); i < 10; i++ {
		x := ts.dial()
		x.sendJSON(joinMsg(code, "key", "guess-guess-guess-guess"))
		x.expectError(ErrKeyRequired, CloseProtocolError)
	}
	// ...after which even the right key is answered rate_limited, for a
	// host as for a joiner, before the key is looked at.
	for _, m := range []map[string]any{hostMsg("key", testKey), joinMsg(code, "key", testKey)} {
		x := ts.dial()
		x.sendJSON(m)
		x.expectError(ErrRateLimited, CloseProtocolError)
	}
	if n := ts.srv.hub.metrics.keyRefused.Load(); n != 10 {
		t.Fatalf("key_refused counted %d times, want 10", n)
	}
	logs := ts.logs.String() // the test server logs at debug
	if !hasLogLine(logs, "key_refused") {
		t.Fatal("refusals not logged")
	}
	if strings.Contains(logs, testKey) || strings.Contains(logs, "wrong-key") || strings.Contains(logs, "guess-guess") {
		t.Fatalf("a key appears in the log:\n%s", logs)
	}
	host.barrier() // the room that got in is unaffected
}
