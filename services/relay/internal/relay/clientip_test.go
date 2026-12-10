// SPDX-License-Identifier: AGPL-3.0-or-later

package relay

import (
	"bytes"
	"context"
	"errors"
	"io"
	"log/slog"
	"net/http"
	"net/netip"
	"strings"
	"sync"
	"testing"

	"k2c/relay/internal/config"
)

func TestClientIP(t *testing.T) {
	mk := func(remote string, hdr map[string][]string) *http.Request {
		r, _ := http.NewRequest("GET", "http://x/", nil)
		r.RemoteAddr = remote
		for k, v := range hdr {
			for _, vv := range v {
				r.Header.Add(k, vv)
			}
		}
		return r
	}
	xff := map[string][]string{"X-Forwarded-For": {"1.1.1.1, 2.2.2.2", "3.3.3.3"}}
	cases := []struct {
		name  string
		r     *http.Request
		trust bool
		hops  int
		want  string
	}{
		{"untrusted ignores headers", mk("10.0.0.1:5000", xff), false, 1, "10.0.0.1"},
		{"trusted takes rightmost", mk("10.0.0.1:5000", xff), true, 1, "3.3.3.3"},
		{"two hops", mk("10.0.0.1:5000", xff), true, 2, "2.2.2.2"},
		{"too many hops falls back to remote", mk("10.0.0.1:5000", xff), true, 9, "10.0.0.1"},
		// Without X-Forwarded-For the request did not come through the proxy; an
		// X-Real-IP header may then be the client's own invention.
		{"x-real-ip alone is not trusted", mk("10.0.0.1:5000", map[string][]string{"X-Real-Ip": {"4.4.4.4"}}), true, 1, "10.0.0.1"},
		{"x-real-ip does not override x-forwarded-for", mk("10.0.0.1:5000", map[string][]string{
			"X-Forwarded-For": {"5.5.5.5"}, "X-Real-Ip": {"4.4.4.4"}}), true, 1, "5.5.5.5"},
		{"garbage falls back", mk("10.0.0.1:5000", map[string][]string{"X-Forwarded-For": {"not-an-ip"}}), true, 1, "10.0.0.1"},
		{"ipv6 remote", mk("[2001:db8::1]:443", nil), false, 1, "2001:db8::1"},
		{"v4-mapped unmapped", mk("[::ffff:192.0.2.7]:1", nil), false, 1, "192.0.2.7"},
	}
	for _, tc := range cases {
		if got := clientIP(tc.r, tc.trust, nil, tc.hops).String(); got != tc.want {
			t.Errorf("%s: got %s, want %s", tc.name, got, tc.want)
		}
	}
	// With a list of trusted proxies, only those peers may set the address.
	trust := NewProxyTrust([]string{"10.0.0.0/24", "192.0.2.1"}, nil)
	if got := clientIP(mk("10.0.0.1:5000", xff), true, trust, 1).String(); got != "3.3.3.3" {
		t.Errorf("from a trusted range: %s", got)
	}
	if got := clientIP(mk("[::ffff:192.0.2.1]:5000", xff), true, trust, 1).String(); got != "3.3.3.3" {
		t.Errorf("from a trusted address (v4-mapped): %s", got)
	}
	if got := clientIP(mk("10.0.1.1:5000", xff), true, trust, 1).String(); got != "10.0.1.1" {
		t.Errorf("from a peer that is not the proxy: %s", got)
	}
	if got := clientIP(mk("10.0.1.1:5000", xff), true, NewProxyTrust([]string{"*"}, nil), 1).String(); got != "3.3.3.3" {
		t.Errorf("with *: %s", got)
	}
}

type fakeDNS struct {
	mu      sync.Mutex
	answers map[string][]netip.Addr // nil: the name does not resolve
}

func (f *fakeDNS) set(name string, addrs ...string) {
	f.mu.Lock()
	defer f.mu.Unlock()
	if addrs == nil {
		delete(f.answers, name)
		return
	}
	var list []netip.Addr
	for _, a := range addrs {
		list = append(list, netip.MustParseAddr(a))
	}
	f.answers[name] = list
}

func (f *fakeDNS) lookup(_ context.Context, name string) ([]netip.Addr, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	if a, ok := f.answers[name]; ok {
		return a, nil
	}
	return nil, errors.New("no such host")
}

// A proxy named by its container name: trusted at the address the name has
// now, nobody while it does not resolve, each change logged once.
func TestProxyTrustByName(t *testing.T) {
	var logs bytes.Buffer
	log := slog.New(slog.NewJSONHandler(&logs, nil))
	dns := &fakeDNS{answers: map[string][]netip.Addr{}}
	trust := NewProxyTrust([]string{"npm-app", "192.0.2.1"}, log)
	trust.Lookup = dns.lookup
	a, b := netip.MustParseAddr("172.18.0.5"), netip.MustParseAddr("172.18.0.9")
	if !trust.HasNames() || trust.Trusts(a) || !trust.Trusts(netip.MustParseAddr("192.0.2.1")) {
		t.Fatal("before the first lookup only the address is trusted")
	}
	if trust.Refresh(context.Background()) || trust.Trusts(a) {
		t.Fatal("a name that does not resolve trusts nobody")
	}
	dns.set("npm-app", "172.18.0.5")
	if !trust.Refresh(context.Background()) || !trust.Trusts(a) || trust.Trusts(b) {
		t.Fatal("the resolved address is trusted, no other")
	}
	trust.Refresh(context.Background())
	// The proxy container is recreated with another address.
	dns.set("npm-app", "172.18.0.9")
	trust.Refresh(context.Background())
	if trust.Trusts(a) || !trust.Trusts(b) {
		t.Fatal("the old address is still trusted, or the new one is not")
	}
	// It is gone: fail closed.
	dns.set("npm-app")
	trust.Refresh(context.Background())
	trust.Refresh(context.Background())
	if trust.Trusts(b) {
		t.Fatal("a name that stopped resolving is still trusted")
	}
	got := logs.String()
	if n := strings.Count(got, `"msg":"trusted_proxy_resolved"`); n != 2 {
		t.Fatalf("resolved logged %d times, want 2 (once per change):\n%s", n, got)
	}
	if n := strings.Count(got, `"msg":"trusted_proxy_unresolved"`); n != 2 {
		t.Fatalf("unresolved logged %d times, want 2 (once per change):\n%s", n, got)
	}
}

// A relay that trusts a name resolves it at start.
func TestServerResolvesProxyNamesAtStart(t *testing.T) {
	cfg := config.Default()
	cfg.TrustProxy = true
	cfg.TrustedProxies = []string{"localhost"}
	s := New(cfg, slog.New(slog.NewTextHandler(io.Discard, nil)), "test")
	defer s.Shutdown(context.Background())
	if !s.trust.Trusts(netip.MustParseAddr("127.0.0.1")) && !s.trust.Trusts(netip.MustParseAddr("::1")) {
		t.Fatal("localhost was not resolved at start")
	}
}

func TestIPKey(t *testing.T) {
	for in, want := range map[string]string{
		"203.0.113.77":                  "203.0.113.77",
		"::ffff:203.0.113.77":           "203.0.113.77",
		"2001:db8:aaaa:bbbb::1":         "2001:db8:aaaa:bbbb::/64",
		"2001:db8:aaaa:bbbb:ffff:1:2:3": "2001:db8:aaaa:bbbb::/64",
	} {
		if got := ipKey(netip.MustParseAddr(in), 64); got != want {
			t.Errorf("ipKey(%s) = %s, want %s", in, got, want)
		}
	}
	if got := ipKey(netip.MustParseAddr("2001:db8:aaaa:bbbb::1"), 56); got != "2001:db8:aaaa:bb00::/56" {
		t.Errorf("ipKey /56 = %s", got)
	}
	if ipKey(netip.Addr{}, 64) != "unknown" {
		t.Error("invalid address should key as unknown")
	}
}

func TestMaskIP(t *testing.T) {
	for in, want := range map[string]string{
		"203.0.113.77":          "203.0.113.0/24",
		"2001:db8:aaaa:bbbb::1": "2001:db8:aaaa::/48",
	} {
		if got := maskIP(netip.MustParseAddr(in)); got != want {
			t.Errorf("maskIP(%s) = %s, want %s", in, got, want)
		}
	}
	if maskIP(netip.Addr{}) != "unknown" {
		t.Error("invalid address should mask to unknown")
	}
}
