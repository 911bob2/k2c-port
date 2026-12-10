// SPDX-License-Identifier: AGPL-3.0-or-later

package relay

import (
	"encoding/json"
	"net/http"
	"reflect"
	"sort"
	"testing"
)

// Paths this server does not serve without accounts or a web root.
func TestUnservedPaths(t *testing.T) {
	ts := startServer(t, nil)
	for _, p := range []string{"/api/v1/me", "/api/v1/saves", "/play/", "/sign-in"} {
		for _, method := range []string{http.MethodGet, http.MethodPost} {
			req, _ := http.NewRequest(method, ts.base+p, nil)
			resp, err := http.DefaultClient.Do(req)
			if err != nil {
				t.Fatal(err)
			}
			resp.Body.Close()
			if resp.StatusCode != http.StatusNotFound && resp.StatusCode != http.StatusMethodNotAllowed {
				t.Errorf("%s %s = %d", method, p, resp.StatusCode)
			}
		}
	}
}

// An older game that still sends an Authorization header, and none of the
// new fields, hosts and joins as before and gets exactly the frames it knew.
func TestOldClientOnAnOpenServer(t *testing.T) {
	ts := startServer(t, nil)
	auth := withHeader("Authorization", "Bearer an-old-device-token")
	host := ts.dial(auth)
	host.sendJSON(hostMsg("max_peers", 3))
	hosted := host.readOp("hosted")
	c := ts.dial(auth)
	c.sendJSON(joinMsg(hosted["code"].(string)))
	joined := c.readOp("joined")
	pj := host.readOp("peer_joined")

	// The members of each frame are what the protocol had before.
	members := func(m map[string]any) []string {
		var ks []string
		for k := range m {
			if k != "ice" { // only with K2C_RELAY_STUN set
				ks = append(ks, k)
			}
		}
		sort.Strings(ks)
		return ks
	}
	for _, f := range []struct {
		got  map[string]any
		want []string
	}{
		{hosted, []string{"code", "max_peers", "op", "peer"}},
		{joined, []string{"host", "op", "peer", "peers"}},
		{pj, []string{"op", "peer"}},
	} {
		if g := members(f.got); !reflect.DeepEqual(g, f.want) {
			b, _ := json.Marshal(f.got)
			t.Errorf("%s: members %v, want %v", b, g, f.want)
		}
	}
	if err := c.sendBin(0, []byte("hello")); err != nil {
		t.Fatal(err)
	}
	if src, p := host.readBin(); src != 1 || string(p) != "hello" {
		t.Fatalf("host got %d %q", src, p)
	}
	if hasLogLine(ts.logs.String(), "conn_rejected") {
		t.Fatal("a connection was refused")
	}
}
