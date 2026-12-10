// SPDX-License-Identifier: AGPL-3.0-or-later

package relay

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"testing"

	"k2c/relay/internal/config"
)

// /healthz tells the patchers what they are talking to: service, version,
// relay protocol and whether a key is needed. Any page may read it, nothing
// caches it.
func TestHealthAnswer(t *testing.T) {
	ts := startServer(t, nil)
	resp, err := http.Get(ts.base + "/healthz")
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	var h map[string]any
	if err := json.NewDecoder(resp.Body).Decode(&h); err != nil {
		t.Fatal(err)
	}
	want := map[string]any{"status": "ok", "service": "k2c-relay", "version": "test", "protocol": float64(ProtoVersion),
		"open": true, "rooms": 0.0, "peers": 0.0}
	for k, v := range want {
		if h[k] != v {
			t.Errorf("%s = %v, want %v", k, h[k], v)
		}
	}
	if _, ok := h["uptime_s"].(float64); !ok {
		t.Error("uptime_s missing")
	}
	for k, v := range map[string]string{
		"Access-Control-Allow-Origin": "*",
		"Cache-Control":               "no-store",
		"Content-Type":                "application/json",
	} {
		if got := resp.Header.Get(k); got != v {
			t.Errorf("%s: %q, want %q", k, got, v)
		}
	}

	closed := startServer(t, func(c *config.Config) { c.Key = testKey })
	if closed.getJSON("/healthz")["open"] != false {
		t.Error("a server with a key says open")
	}
}

// While shutting down the answer is 503 "shutting_down", still with the
// service name so a patcher knows whom it reached.
func TestHealthWhileShuttingDown(t *testing.T) {
	ts := startServer(t, nil)
	ts.srv.hub.beginShutdown()
	rec := httptest.NewRecorder()
	ts.srv.Handler().ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/healthz", nil))
	var h map[string]any
	if err := json.Unmarshal(rec.Body.Bytes(), &h); err != nil {
		t.Fatal(err)
	}
	if rec.Code != http.StatusServiceUnavailable || h["status"] != "shutting_down" || h["service"] != ServiceName {
		t.Fatalf("%d %v", rec.Code, h)
	}
}
