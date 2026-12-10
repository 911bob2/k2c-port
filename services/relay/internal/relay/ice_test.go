// SPDX-License-Identifier: AGPL-3.0-or-later

package relay

import (
	"testing"

	"k2c/relay/internal/config"
)

// The deployment's STUN servers reach both sides of a room in "hosted" and
// "joined" (PROTOCOL.md 3); without K2C_RELAY_STUN the member is absent.
func TestIceAnnouncedWhenConfigured(t *testing.T) {
	ts := startServer(t, func(c *config.Config) { c.Stun = []string{"stun:stun.example.org:3478", "stun:192.0.2.7"} })
	h := ts.dial()
	h.sendJSON(hostMsg())
	hosted := h.readOp("hosted")
	c := ts.dial()
	c.sendJSON(joinMsg(hosted["code"].(string)))
	joined := c.readOp("joined")
	for name, m := range map[string]map[string]any{"hosted": hosted, "joined": joined} {
		ice, ok := m["ice"].(map[string]any)
		if !ok {
			t.Fatalf("%s without ice: %v", name, m)
		}
		stun, _ := ice["stun"].([]any)
		if len(stun) != 2 || stun[0] != "stun:stun.example.org:3478" || stun[1] != "stun:192.0.2.7" {
			t.Fatalf("%s ice = %v", name, ice)
		}
	}
}

func TestIceAbsentByDefault(t *testing.T) {
	ts := startServer(t, nil)
	h := ts.dial()
	h.sendJSON(hostMsg())
	hosted := h.readOp("hosted")
	c := ts.dial()
	c.sendJSON(joinMsg(hosted["code"].(string)))
	joined := c.readOp("joined")
	if _, ok := hosted["ice"]; ok {
		t.Fatalf("hosted has ice: %v", hosted)
	}
	if _, ok := joined["ice"]; ok {
		t.Fatalf("joined has ice: %v", joined)
	}
}
