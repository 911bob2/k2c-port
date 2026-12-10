// SPDX-License-Identifier: AGPL-3.0-or-later

package relay

import (
	"net/http"
	"testing"
)

// WithHandler is how the static web root is put in front of the relay.
func TestWithHandlerWrapsTheMux(t *testing.T) {
	ts := startServerWith(t, nil, WithHandler(func(relay http.Handler) http.Handler {
		mux := http.NewServeMux()
		mux.Handle("/v1/ws", relay)
		mux.Handle("/healthz", relay)
		mux.HandleFunc("/", func(w http.ResponseWriter, r *http.Request) { http.Error(w, "site", http.StatusTeapot) })
		return mux
	}))
	resp, err := http.Get(ts.base + "/")
	if err != nil {
		t.Fatal(err)
	}
	resp.Body.Close()
	if resp.StatusCode != http.StatusTeapot {
		t.Fatalf("status %d", resp.StatusCode)
	}
	if ts.getJSON("/healthz")["status"] != "ok" {
		t.Fatal("healthz")
	}
	host := ts.dial()
	host.sendJSON(hostMsg())
	host.readOp("hosted")
}
