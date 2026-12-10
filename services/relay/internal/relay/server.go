// SPDX-License-Identifier: AGPL-3.0-or-later

// Package relay implements the K2C rendezvous-and-relay service: hosts open
// rooms identified by a short join code, clients join with the code, and
// the relay forwards binary datagrams between the host and each client over
// WebSockets. See PROTOCOL.md for the wire protocol.
package relay

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"net"
	"net/http"
	"strconv"
	"sync"
	"time"

	"github.com/coder/websocket"

	"k2c/relay/internal/config"
)

// Server is the HTTP front end of the relay.
type Server struct {
	cfg     config.Config
	log     *slog.Logger
	version string
	started time.Time
	hub     *Hub
	http    *http.Server
	trust   *ProxyTrust // which peers may set X-Forwarded-For

	stopTrust     chan struct{}
	stopTrustOnce sync.Once

	// nullOrigin accepts browser clients whose Origin is "null" (WithPlayPage).
	nullOrigin bool
}

// Option changes how New builds the server.
type Option func(*Server, *options)

type options struct {
	wrap func(http.Handler) http.Handler
}

// WithHandler puts wrap around the relay's own handler: wrap receives the
// relay's mux (/, /healthz, /metrics, /v1/ws) and returns the handler the
// listener serves. The web root (internal/web) uses it to serve the public
// site and release.json from the same listener.
func WithHandler(wrap func(relay http.Handler) http.Handler) Option {
	return func(_ *Server, o *options) { o.wrap = wrap }
}

// WithPlayPage says that the listener serves the Play page (the web root has
// play/index.html). The Play page runs the game in a sandboxed frame with an
// opaque origin, whose WebSocket handshake carries Origin: null; the relay
// then accepts that Origin like a client that sends none (docs/services/relay.md,
// "Browser clients"). Without a Play page here, Origin: null is refused as
// any origin that is neither this host nor listed.
func WithPlayPage() Option {
	return func(s *Server, _ *options) { s.nullOrigin = true }
}

// New builds a server. It starts the hub's background janitor; call
// Shutdown to stop it. Without options it is the plain relay.
func New(cfg config.Config, log *slog.Logger, version string, opts ...Option) *Server {
	s := &Server{
		cfg:       cfg,
		log:       log,
		version:   version,
		started:   time.Now(),
		hub:       newHub(cfg, log),
		trust:     NewProxyTrust(cfg.TrustedProxies, log),
		stopTrust: make(chan struct{}),
	}
	if cfg.TrustProxy && s.trust.HasNames() {
		ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
		ok := s.trust.Refresh(ctx)
		cancel()
		go s.trust.run(s.stopTrust, ok)
	}
	var o options
	for _, opt := range opts {
		opt(s, &o)
	}
	mux := http.NewServeMux()
	mux.HandleFunc("GET /{$}", s.handleRoot)
	mux.HandleFunc("GET /healthz", s.handleHealth)
	if cfg.Metrics {
		mux.HandleFunc("GET /metrics", s.handleMetrics)
	}
	mux.HandleFunc("GET /v1/ws", s.handleWS)
	var handler http.Handler = mux
	if o.wrap != nil {
		handler = o.wrap(mux)
	}
	s.http = &http.Server{
		Handler:           handler,
		ReadHeaderTimeout: 10 * time.Second,
		IdleTimeout:       120 * time.Second,
		MaxHeaderBytes:    16 << 10,
		ErrorLog:          slog.NewLogLogger(log.Handler(), slog.LevelWarn),
	}
	return s
}

// Handler returns the HTTP handler (for embedding or tests).
func (s *Server) Handler() http.Handler { return s.http.Handler }

// Serve accepts connections on ln until Shutdown. Like http.Server.Serve it
// returns http.ErrServerClosed after a shutdown.
func (s *Server) Serve(ln net.Listener) error { return s.http.Serve(ln) }

// Shutdown stops accepting connections, closes all rooms cleanly and waits
// for every connection to finish, at most until ctx expires.
func (s *Server) Shutdown(ctx context.Context) error {
	s.stopTrustOnce.Do(func() { close(s.stopTrust) })
	s.hub.beginShutdown()
	err := s.http.Shutdown(ctx)
	if err2 := s.hub.Shutdown(ctx); err == nil {
		err = err2
	}
	return err
}

// Stats exposes live counts (rooms, peers in rooms, open connections).
func (s *Server) Stats() (rooms, peers, conns int) { return s.hub.Stats() }

func (s *Server) handleRoot(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Content-Type", "text/plain; charset=utf-8")
	fmt.Fprintf(w, "k2c-relay %s protocol=%d websocket=/v1/ws\n", s.version, ProtoVersion)
}

// ServiceName is the "service" member of /healthz: how a patcher tells a K2C
// relay from any other address that answers 200.
const ServiceName = "k2c-relay"

type healthResp struct {
	Status   string `json:"status"`
	Service  string `json:"service"`
	Version  string `json:"version"`
	Protocol int    `json:"protocol"`
	Open     bool   `json:"open"` // false: the server needs a key
	UptimeS  int64  `json:"uptime_s"`
	Rooms    int    `json:"rooms"`
	Peers    int    `json:"peers"`
}

func (s *Server) handleHealth(w http.ResponseWriter, r *http.Request) {
	rooms, peers, _ := s.hub.Stats()
	resp := healthResp{
		Status:   "ok",
		Service:  ServiceName,
		Version:  s.version,
		Protocol: ProtoVersion,
		Open:     !s.hub.keySet,
		UptimeS:  int64(time.Since(s.started).Seconds()),
		Rooms:    rooms,
		Peers:    peers,
	}
	code := http.StatusOK
	s.hub.mu.Lock()
	closing := s.hub.closing
	s.hub.mu.Unlock()
	if closing {
		resp.Status = "shutting_down"
		code = http.StatusServiceUnavailable
	}
	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("Cache-Control", "no-store")
	// Any page may ask (the patchers' server check, a player page on another
	// origin); nothing here is private.
	w.Header().Set("Access-Control-Allow-Origin", "*")
	w.WriteHeader(code)
	_ = json.NewEncoder(w).Encode(resp)
}

func (s *Server) handleMetrics(w http.ResponseWriter, r *http.Request) {
	rooms, peers, conns := s.hub.Stats()
	w.Header().Set("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
	s.hub.metrics.write(w, gaugeSnapshot{
		rooms: rooms, peers: peers, conns: conns,
		queuedBytes: s.hub.queued.Load(),
		uptimeS:     int64(time.Since(s.started).Seconds()),
		version:     s.version,
	})
}

func (s *Server) handleWS(w http.ResponseWriter, r *http.Request) {
	h := s.hub
	addr := s.ClientAddr(r)
	ip := ipKey(addr, s.cfg.IPv6Prefix)
	connNum := h.nextConn.Add(1)
	log := s.log.With("conn", connNum, "ip", maskIP(addr))

	switch h.admit(ip) {
	case admitOK:
	case admitClosing:
		h.metrics.connsRejected.Add(1)
		http.Error(w, "shutting down", http.StatusServiceUnavailable)
		return
	case admitServerFull:
		h.metrics.connsRejected.Add(1)
		log.Warn("conn_rejected", "cause", "server_full")
		http.Error(w, "server full", http.StatusServiceUnavailable)
		return
	default: // per-IP concurrency or connection rate
		h.metrics.connsRejected.Add(1)
		log.Info("conn_rejected", "cause", "rate_limited")
		w.Header().Set("Retry-After", strconv.Itoa(5))
		http.Error(w, "too many connections", http.StatusTooManyRequests)
		return
	}
	defer h.handlers.Done()
	defer h.release(ip)

	// No account is asked for: an Authorization header, should an older game
	// still send one, is neither read nor logged.

	if s.nullOrigin && r.Header.Get("Origin") == "null" {
		// The game frame of this server's own Play page (WithPlayPage).
		r = r.Clone(r.Context())
		r.Header.Del("Origin")
	}
	conn, err := websocket.Accept(w, r, &websocket.AcceptOptions{
		// Non-browser clients send no Origin header and are always
		// accepted. Browser clients must be same-host or match a pattern.
		OriginPatterns:  s.cfg.AllowedOrigins,
		CompressionMode: websocket.CompressionDisabled,
	})
	if err != nil {
		log.Debug("upgrade_failed", "error", err.Error())
		return // Accept has written the HTTP error
	}
	// Our own limits in readFrame are tighter; this is defence in depth.
	conn.SetReadLimit(int64(max(s.cfg.MaxPayload+1, MaxControlFrame)) + 1)
	h.metrics.connsAccepted.Add(1)

	p := newPeer(h, conn, connNum, ip, log)
	log.Debug("conn_open", "ip_full", ip)
	h.register(p)
	p.wg.Add(2)
	go p.writeLoop()
	go p.pingLoop()

	p.run()

	if p.room != nil {
		p.room.leave(p)
	}
	p.cancel()
	p.wg.Wait()
	p.retire()
	h.unregister(p)
	log.Debug("conn_closed")
}

// ErrServerClosed is re-exported for callers of Serve.
var ErrServerClosed = http.ErrServerClosed

// IsServerClosed reports whether err is the normal result of Shutdown.
func IsServerClosed(err error) bool { return errors.Is(err, http.ErrServerClosed) }
