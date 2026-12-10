// SPDX-License-Identifier: AGPL-3.0-or-later

// Package accounts is the optional account API beside the relay
// (docs/services/accounts.md, the contract; docs/decisions.md D39): accounts
// with two roles (admin and external user), self-registration that admins
// open and close, sessions for the site, saves-only tokens for the game and
// the Play page, cloud saves, and the admins' Users page. It is on only when
// the server has a data folder (K2C_RELAY_DATA); the relay itself never asks
// for an account.
//
// It serves /api/v1/ only; the pages are static files of the web root
// (internal/web). Nothing here sets a cookie but the session cookie, reads a
// query string, or talks to another host.
package accounts

import (
	"context"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"errors"
	"log/slog"
	"net"
	"net/http"
	"net/netip"
	"net/url"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"k2c/relay/internal/config"
	"k2c/relay/internal/password"
	"k2c/relay/internal/ratelimit"
	"k2c/relay/internal/relay"
	"k2c/relay/internal/savearchive"
	"k2c/relay/internal/store"
)

// CookieName is the session cookie: Secure (the __Secure- prefix makes
// browsers insist), HttpOnly, SameSite=Strict, no Domain (this host only) and
// Path=CookiePath, so it is sent with API requests only, never with a page or
// a file of /play/. It lasts as long as the session (a player stays signed
// in across tabs and restarts). The game the Play page runs never reaches it:
// the game frame has an opaque origin (docs/services/accounts.md, "The Play
// page on the same host"), so its requests are cross-site, carry no cookie
// and are refused by the checks in api().
const CookieName = "__Secure-k2c"

// CookiePath is the session cookie's Path.
const CookiePath = "/api/v1/"

// Limits on sign-in, registration and link attempts.
type limiters struct {
	signInAddrAccount *ratelimit.Limiter // 5 failures per 15 minutes per address and account name
	signInAddr        *ratelimit.Limiter // 20 failures per 15 minutes per address
	signInAccount     *ratelimit.Limiter // 30 failures per hour per account name: the name is locked after
	registerAddr      *ratelimit.Limiter // 5 registrations per 10 minutes per address
	registerGlobal    *ratelimit.Limiter // 60 registrations per hour, all addresses
	linkCodeAddr      *ratelimit.Limiter // 5 failed link-code redemptions per 15 minutes per address
	linkCodeGlobal    *ratelimit.Limiter // 30 failed link-code redemptions per 15 minutes, all addresses
	linkTokenAddr     *ratelimit.Limiter // 10 unknown one-time links per 15 minutes per address
	uploadAccount     *ratelimit.Limiter // 120 save uploads per hour per account, after a burst of 30
}

func newLimiters() limiters {
	per := func(n int, d time.Duration) *ratelimit.Limiter { return ratelimit.New(float64(n)/d.Seconds(), n) }
	return limiters{
		signInAddrAccount: per(5, 15*time.Minute),
		signInAddr:        per(20, 15*time.Minute),
		signInAccount:     per(30, time.Hour),
		registerAddr:      per(5, 10*time.Minute),
		registerGlobal:    per(60, time.Hour),
		linkCodeAddr:      per(5, 15*time.Minute),
		linkCodeGlobal:    per(30, 15*time.Minute),
		linkTokenAddr:     per(10, 15*time.Minute),
		uploadAccount:     ratelimit.New(120.0/3600, 30),
	}
}

func (l limiters) all() []*ratelimit.Limiter {
	return []*ratelimit.Limiter{l.signInAddrAccount, l.signInAddr, l.signInAccount, l.registerAddr, l.registerGlobal,
		l.linkCodeAddr, l.linkCodeGlobal, l.linkTokenAddr, l.uploadAccount}
}

// Server serves /api/v1/. Create it with New; Handler is the handler.
type Server struct {
	cfg        config.Config
	origin     *url.URL
	https      bool
	playOrigin string // the Play page's origin: the Play host's, or the site's own
	hasPlay    bool   // the web root has a Play page
	store      *store.Store
	hasher     *password.Hasher
	log        *slog.Logger
	lim        limiters
	uploads    chan struct{} // archive checks running at once
	downloads  *gate         // save downloads running at once
	receiving  *gate         // save uploads being received at once

	checkTimeout atomic.Int64 // longest check of one uploaded archive, in nanoseconds

	mu         sync.Mutex
	clientAddr func(*http.Request) netip.Addr

	stopOnce sync.Once
	started  bool
	stop     chan struct{}
	done     chan struct{}

	// hook is called at named points of the handlers (tests only; nil in the
	// server), to make something happen at an exact moment.
	hook atomic.Pointer[func(point string)]
}

func (s *Server) at(point string) {
	if f := s.hook.Load(); f != nil {
		(*f)(point)
	}
}

// New prepares the API. cfg must have accounts on (config.Validate checked
// the origin). hasPlay says whether the web root has a Play page. The Play
// page may share the site's host: the game it runs from a browser file the
// player picked is put in a sandboxed frame with an opaque origin
// (docs/port/browser-bundle.md, "Security"), and the Play page itself syncs
// the saves with the session. A Play host of its own (K2C_RELAY_PLAY_HOST)
// is an optional extra, whose Play page links a saves-only token instead.
func New(cfg config.Config, st *store.Store, hasher *password.Hasher, log *slog.Logger, hasPlay bool) (*Server, error) {
	if !cfg.Accounts() {
		return nil, errors.New("accounts are off (K2C_RELAY_DATA is empty)")
	}
	u, err := url.Parse(cfg.Origin)
	if err != nil {
		return nil, err
	}
	s := &Server{
		cfg:       cfg,
		origin:    u,
		https:     u.Scheme == "https",
		hasPlay:   hasPlay,
		store:     st,
		hasher:    hasher,
		log:       log,
		lim:       newLimiters(),
		uploads:   make(chan struct{}, 2),
		downloads: newGate(maxDownloads, maxDownloadsPerAccount),
		receiving: newGate(maxReceiving, maxReceivingPerAccount),
		stop:      make(chan struct{}),
		done:      make(chan struct{}),
	}
	s.playOrigin = strings.TrimSuffix(cfg.Origin, "/")
	if cfg.PlayHost != "" {
		s.playOrigin = u.Scheme + "://" + strings.ToLower(cfg.PlayHost)
	}
	s.checkTimeout.Store(int64(checkTimeout))
	return s, nil
}

// AttachRelay makes the limits count client addresses the way the relay
// does (its trusted proxies and IPv6 prefix).
func (s *Server) AttachRelay(r *relay.Server) {
	s.mu.Lock()
	s.clientAddr = r.ClientAddr
	s.mu.Unlock()
}

// Start runs the background work: purging expired rows and trimming the
// limiters, every ten minutes.
func (s *Server) Start() {
	s.started = true
	go func() {
		defer close(s.done)
		purge := time.NewTicker(10 * time.Minute)
		defer purge.Stop()
		s.housekeeping(true)
		for {
			select {
			case <-s.stop:
				return
			case <-purge.C:
				s.housekeeping(false)
			}
		}
	}()
}

func (s *Server) housekeeping(first bool) {
	ctx, cancel := context.WithTimeout(context.Background(), time.Minute)
	defer cancel()
	if err := s.store.Purge(ctx); err != nil {
		s.log.Warn("purge_failed", "error", err.Error())
	}
	if !first {
		for _, l := range s.lim.all() {
			l.Sweep()
		}
	}
}

// Close stops the background work.
func (s *Server) Close() {
	s.stopOnce.Do(func() {
		close(s.stop)
		if s.started {
			select {
			case <-s.done:
			case <-time.After(5 * time.Second):
			}
		}
	})
}

// cleanText keeps at most max characters of untrusted text, without control
// or direction-changing characters.
func cleanText(v string, max int) string { return savearchive.Clean(v, max) }

// hostMatches compares a Host header with the public origin: the same host
// name, and the same port when the header carries one (a proxy such as nginx
// with $host passes the name without the port).
func (s *Server) hostMatches(host string) bool {
	name, port := splitHost(host)
	if !strings.EqualFold(name, s.origin.Hostname()) {
		return false
	}
	if port == "" {
		return true
	}
	want := s.origin.Port()
	if want == "" {
		want = "443"
		if !s.https {
			want = "80"
		}
	}
	return port == want
}

// onPlayHost reports whether the request was made to the Play host. The port
// counts only when K2C_RELAY_PLAY_HOST names one (as internal/web does).
func (s *Server) onPlayHost(r *http.Request) bool {
	if s.cfg.PlayHost == "" {
		return false
	}
	play := strings.ToLower(s.cfg.PlayHost)
	host := strings.ToLower(r.Host)
	if !strings.Contains(play, ":") {
		if h, _, err := net.SplitHostPort(host); err == nil {
			host = h
		}
	}
	return host == play
}

func splitHost(host string) (name, port string) {
	name = host
	if h, p, err := net.SplitHostPort(host); err == nil {
		name, port = h, p
	} else if strings.HasPrefix(host, "[") && strings.HasSuffix(host, "]") {
		name = host[1 : len(host)-1]
	}
	return
}

// clientKey is the address key the limits count under (the relay's own
// trusted-proxy logic and IPv6 prefix) and its masked form for the log.
// Before the relay is attached, the TCP peer counts and no header is believed.
func (s *Server) clientKey(r *http.Request) (key, masked string) {
	s.mu.Lock()
	addr := s.clientAddr
	s.mu.Unlock()
	var a netip.Addr
	if addr != nil {
		a = addr(r)
	} else if ap, err := netip.ParseAddrPort(r.RemoteAddr); err == nil {
		a = ap.Addr().Unmap()
	}
	return relay.AddrKey(a, s.cfg.IPv6Prefix), relay.MaskAddr(a)
}

// newToken returns 32 random bytes as unpadded base64url and their SHA-256.
func newToken() (string, []byte) {
	var b [32]byte
	_, _ = rand.Read(b[:])
	sum := sha256.Sum256(b[:])
	return base64.RawURLEncoding.EncodeToString(b[:]), sum[:]
}

// tokenHash decodes a token and returns its SHA-256, or nil when it is not
// exactly 32 bytes of unpadded base64url.
func tokenHash(token string) []byte {
	if len(token) != 43 {
		return nil
	}
	b, err := base64.RawURLEncoding.DecodeString(token)
	if err != nil || len(b) != 32 {
		return nil
	}
	sum := sha256.Sum256(b)
	return sum[:]
}

func (s *Server) setSessionCookie(w http.ResponseWriter, token string, expires time.Time) {
	maxAge := int(expires.Sub(s.store.Now()).Seconds())
	if maxAge < 1 {
		maxAge = 1
	}
	w.Header().Add("Set-Cookie", CookieName+"="+token+"; Path="+CookiePath+"; Max-Age="+strconv.Itoa(maxAge)+
		"; Secure; HttpOnly; SameSite=Strict")
}

func clearSessionCookie(w http.ResponseWriter) {
	w.Header().Add("Set-Cookie", CookieName+"=; Path="+CookiePath+"; Max-Age=0; Secure; HttpOnly; SameSite=Strict")
}

// LinkURL is the address of a one-time link to set a password: the token is
// in the fragment, so it reaches no server log, no proxy and no Referer.
func LinkURL(origin, token string) string { return origin + "/set-password.html#" + token }

func stamp(t time.Time) string { return t.UTC().Format(time.RFC3339) }

func stampOrEmpty(t time.Time) string {
	if t.IsZero() {
		return ""
	}
	return stamp(t)
}
