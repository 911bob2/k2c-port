// SPDX-License-Identifier: AGPL-3.0-or-later

package relay

import (
	"context"
	"log/slog"
	"net"
	"net/http"
	"net/netip"
	"slices"
	"strings"
	"sync"
	"time"

	"k2c/relay/internal/config"
)

// clientIP returns the address used for rate limiting and logging.
//
// Without trustProxy it is the TCP peer address. With trustProxy, and when
// the TCP peer is one of the trusted proxies (trust; nil trusts every peer),
// the relay assumes `hops` reverse proxies it controls, each appending the
// address it saw to X-Forwarded-For (nginx: $proxy_add_x_forwarded_for). The
// client is then the hops-th entry from the right; entries further left are
// client-supplied and cannot be trusted. Without enough entries the request
// did not come through those proxies, and the TCP peer address is used.
// X-Real-IP is not read: a proxy that sets it also appends to
// X-Forwarded-For (Nginx Proxy Manager does both), and when X-Forwarded-For is
// missing X-Real-IP may come from the client itself.
func clientIP(r *http.Request, trustProxy bool, trust *ProxyTrust, hops int) netip.Addr {
	remote := parseHostAddr(r.RemoteAddr)
	if !trustProxy || (trust != nil && !trust.Trusts(remote)) {
		return remote
	}
	var entries []string
	for _, h := range r.Header.Values("X-Forwarded-For") {
		for _, e := range strings.Split(h, ",") {
			if e = strings.TrimSpace(e); e != "" {
				entries = append(entries, e)
			}
		}
	}
	if hops < 1 {
		hops = 1
	}
	if i := len(entries) - hops; i >= 0 && i < len(entries) {
		if a, err := netip.ParseAddr(entries[i]); err == nil {
			return a.Unmap()
		}
	}
	return remote
}

// ClientAddr is the client address the relay's limits use, for other parts
// of the server (the site) that must count clients the same way.
func (s *Server) ClientAddr(r *http.Request) netip.Addr {
	return clientIP(r, s.cfg.TrustProxy, s.trust, s.cfg.ProxyHops)
}

// ProxyTrust says which TCP peers are the reverse proxy, whose
// X-Forwarded-For is believed (K2C_RELAY_TRUSTED_PROXIES). Host names (a
// proxy's container name in a Docker network, whose address changes when the
// container is recreated) are resolved by Refresh; a name that does not
// resolve trusts nobody until it does. Safe for concurrent use.
type ProxyTrust struct {
	any      bool
	prefixes []netip.Prefix
	names    []string
	log      *slog.Logger
	// Lookup resolves a host name; tests replace it before the first Refresh.
	Lookup func(ctx context.Context, host string) ([]netip.Addr, error)

	mu       sync.RWMutex
	resolved map[string][]netip.Addr // per name; nil: not resolved
	state    map[string]string       // per name, what was last logged
}

// NewProxyTrust reads the entries of K2C_RELAY_TRUSTED_PROXIES (checked by
// config.Validate; a malformed entry trusts nobody). No entries, or "*",
// trusts every peer: the relay's behaviour before the setting existed.
func NewProxyTrust(entries []string, log *slog.Logger) *ProxyTrust {
	t := &ProxyTrust{any: len(entries) == 0, log: log, resolved: map[string][]netip.Addr{}, state: map[string]string{},
		Lookup: func(ctx context.Context, host string) ([]netip.Addr, error) {
			return net.DefaultResolver.LookupNetIP(ctx, "ip", host)
		}}
	for _, e := range entries {
		p, err := config.ParseProxyEntry(e)
		switch {
		case err != nil:
		case p.Any:
			t.any = true
		case p.Name != "":
			t.names = append(t.names, p.Name)
		default:
			t.prefixes = append(t.prefixes, p.Prefix)
		}
	}
	return t
}

// HasNames reports whether some entries are host names (to be refreshed).
func (t *ProxyTrust) HasNames() bool { return len(t.names) > 0 }

// Trusts reports whether a TCP peer is a trusted proxy.
func (t *ProxyTrust) Trusts(a netip.Addr) bool {
	if t.any {
		return true
	}
	a = a.Unmap()
	if !a.IsValid() {
		return false
	}
	for _, p := range t.prefixes {
		if p.Contains(a) {
			return true
		}
	}
	t.mu.RLock()
	defer t.mu.RUnlock()
	for _, addrs := range t.resolved {
		for _, x := range addrs {
			if x == a {
				return true
			}
		}
	}
	return false
}

// Refresh resolves the host names again. A name that fails to resolve is
// trusted for no address (fail closed). Each change of what a name resolves
// to, or of whether it resolves, is logged once. It reports whether every
// name resolved.
func (t *ProxyTrust) Refresh(ctx context.Context) bool {
	all := true
	for _, name := range t.names {
		lctx, cancel := context.WithTimeout(ctx, 5*time.Second)
		found, err := t.Lookup(lctx, name)
		cancel()
		var addrs []netip.Addr
		for _, a := range found {
			if a = a.Unmap(); a.IsValid() {
				addrs = append(addrs, a.WithZone(""))
			}
		}
		slices.SortFunc(addrs, func(x, y netip.Addr) int { return x.Compare(y) })
		addrs = slices.Compact(addrs)
		state := ""
		if err != nil || len(addrs) == 0 {
			all, addrs = false, nil
			state = "unresolved"
		} else {
			parts := make([]string, len(addrs))
			for i, a := range addrs {
				parts[i] = a.String()
			}
			state = strings.Join(parts, ",")
		}
		t.mu.Lock()
		t.resolved[name] = addrs
		changed := t.state[name] != state
		t.state[name] = state
		t.mu.Unlock()
		if changed && t.log != nil {
			if addrs == nil {
				msg := "no addresses"
				if err != nil {
					msg = trimLookupErr(err)
				}
				t.log.Warn("trusted_proxy_unresolved", "name", name, "error", msg)
			} else {
				t.log.Info("trusted_proxy_resolved", "name", name, "addresses", state)
			}
		}
	}
	return all
}

func trimLookupErr(err error) string {
	s := err.Error()
	if len(s) > 120 {
		s = s[:120]
	}
	return s
}

// Proxy names are resolved again this often, and sooner while one does not
// resolve (a proxy container being recreated, or started after the relay).
const (
	proxyRefresh      = 30 * time.Second
	proxyRetryFailing = 5 * time.Second
)

// run refreshes the names until stop is closed.
func (t *ProxyTrust) run(stop <-chan struct{}, ok bool) {
	for {
		wait := proxyRefresh
		if !ok {
			wait = proxyRetryFailing
		}
		timer := time.NewTimer(wait)
		select {
		case <-stop:
			timer.Stop()
			return
		case <-timer.C:
		}
		ok = t.Refresh(context.Background()) // each lookup has its own 5 s limit
	}
}

// AddrKey is the key of every per-address limit (an IPv4 address, or the
// IPv6 prefix of the given length).
func AddrKey(a netip.Addr, v6Prefix int) string { return ipKey(a, v6Prefix) }

// MaskAddr shortens an address for info-level logs (IPv4 /24, IPv6 /48).
func MaskAddr(a netip.Addr) string { return maskIP(a) }

func parseHostAddr(hostport string) netip.Addr {
	host, _, err := net.SplitHostPort(hostport)
	if err != nil {
		host = hostport
	}
	a, err := netip.ParseAddr(host)
	if err != nil {
		return netip.Addr{}
	}
	return a.Unmap()
}

// maskIP truncates an address for info-level logs: IPv4 to /24, IPv6 to /48.
func maskIP(a netip.Addr) string {
	if !a.IsValid() {
		return "unknown"
	}
	bits := 48
	if a.Is4() {
		bits = 24
	}
	p, err := a.Prefix(bits)
	if err != nil {
		return "unknown"
	}
	return p.String()
}
