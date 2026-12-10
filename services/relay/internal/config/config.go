// SPDX-License-Identifier: AGPL-3.0-or-later

// Package config loads the relay configuration from environment variables.
package config

import (
	"errors"
	"fmt"
	"log/slog"
	"net/netip"
	"net/url"
	"os"
	"regexp"
	"strconv"
	"strings"
	"time"
)

// Config holds every tunable of the relay. Zero values are not meaningful;
// start from Default() or FromEnv().
type Config struct {
	Addr string // listen address, e.g. ":8080"

	MaxRooms      int // live rooms; further "host" requests get server_full
	MaxRoomsPerIP int // live rooms hosted from one client address (IPv6: prefix); rate_limited beyond
	MaxConns      int // concurrent WebSocket connections (all IPs)
	MaxConnsPerIP int // concurrent WebSocket connections per client IP
	IPv6Prefix    int // IPv6 clients are limited per prefix of this length (one subscriber's network)

	ConnRatePerMin float64 // new WebSocket connections per IP per minute (refill)
	ConnBurst      int     // ... and the bucket size

	JoinFailPerMin       float64 // failed joins per IP per minute (refill)
	JoinFailBurst        int
	JoinFailGlobalPerSec float64 // failed joins across all IPs per second
	JoinFailGlobalBurst  int

	MaxPayload     int // max binary payload bytes, excluding the 1-byte peer header
	SendQueue      int // per-connection outbound queue length, in frames
	SendQueueBytes int // ... and in payload bytes; whichever is hit first

	IdleTTL          time.Duration // room closed after this long without traffic
	HandshakeTimeout time.Duration // first frame must arrive within this
	PingInterval     time.Duration // WebSocket ping cadence
	PongTimeout      time.Duration // ... and how long to wait for the pong
	WriteTimeout     time.Duration // a single frame write must finish within this
	ShutdownTimeout  time.Duration // graceful shutdown budget

	TrustProxy     bool     // honour X-Forwarded-For / X-Real-IP
	ProxyHops      int      // number of trusted proxies appending to X-Forwarded-For
	TrustedProxies []string // TCP peers whose X-Forwarded-For is believed: addresses, CIDR ranges, host names, or "*"
	AllowedOrigins []string // extra Origin host patterns for browser clients ("*" = any)

	// Stun lists the deployment's STUN servers ("stun:host[:port]", at most
	// MaxStun), announced to clients in "hosted" and "joined" for the direct
	// path between players. Empty: none announced (host candidates only).
	Stun []string

	Metrics  bool       // expose GET /metrics on the public listener (off by default)
	LogLevel slog.Level // debug, info, warn, error

	// TrustProxySet records that K2C_RELAY_TRUST_PROXY was given explicitly;
	// FromEnv refuses to go on without it.
	TrustProxySet bool

	// Public states that this is a server for everyone: debug logging (whole
	// addresses and join codes) is refused.
	Public bool

	// Key closes the server: every host and join handshake must carry it
	// (PROTOCOL.md 3.4). Empty: an open server.
	Key string

	// WebRoot is a folder served read-only on every path the relay does not
	// own: the public site and release.json. Empty: none.
	WebRoot string
	// WebCSP replaces the Content-Security-Policy of the site's files
	// (internal/web.SiteCSP; not /play/) when not empty.
	WebCSP string
	// PlayHost, when set, is the only host name /play/ of WebRoot is served
	// on; other hosts redirect /play/ there (K2C_RELAY_PLAY_HOST). Empty:
	// /play/ on every host.
	PlayHost string
	// SiteHost is where the Play host sends requests for the site's pages
	// (K2C_RELAY_SITE_HOST). Empty: the Play host's name without a leading
	// "play.", and no redirect when it has none.
	SiteHost string

	HostRatePerHour float64 // rooms created per address per hour (refill)
	HostBurst       int     // ... and the bucket size

	RoomMaxAge time.Duration // a room is closed at this age whatever its activity; 0 = never

	ConnBytesPerSec int // bytes a connection may send per second once its burst is used (0 = unlimited)
	ConnBytesBurst  int // ... and the burst
	IPBytesPerSec   int // the same for all connections of one address together
	IPBytesBurst    int

	MaxQueuedBytes int // payload bytes waiting in all send queues together; 0 = no cap

	// Optional accounts and cloud saves (docs/services/accounts.md). Off while
	// AccountsData is empty: the relay then stays stateless and writes nothing.
	AccountsData    string // K2C_RELAY_DATA: the folder holding the accounts database
	Origin          string // K2C_RELAY_ORIGIN: the site's public origin, e.g. https://k2c.example.org
	Dev             bool   // K2C_RELAY_DEV: allow an http:// loopback origin (tests and local development)
	Registration    string // K2C_RELAY_REGISTRATION: "" (admins decide; open at first) or "closed" (pinned closed)
	SaveMaxBytes    int    // K2C_RELAY_SAVE_MAX_BYTES: largest cloud-save archive taken
	SaveQuotaBytes  int64  // K2C_RELAY_SAVE_QUOTA_BYTES: most one account's kept revisions hold together
	SaveTotalBytes  int64  // K2C_RELAY_SAVE_TOTAL_BYTES: most every account's saves hold together (0 = no bound)
	MaxAccounts     int    // K2C_RELAY_MAX_ACCOUNTS: most accounts the server keeps
	HashConcurrency int    // K2C_RELAY_HASH_CONCURRENCY: password hashes running at once
}

// Accounts reports whether accounts and cloud saves are switched on.
func (c Config) Accounts() bool { return c.AccountsData != "" }

// MaxSaveBytes is the largest K2C_RELAY_SAVE_MAX_BYTES allowed. The format
// itself allows larger archives (docs/port/saves.md), but a reverse proxy in
// front usually passes request bodies of 16 MiB at most (client_max_body_size
// 16m), so no upload limit here may be larger. Real save sets are about 50 KB.
const MaxSaveBytes = 16 << 20

// Key length limits (K2C_RELAY_KEY).
const (
	MinKeyLen = 16
	MaxKeyLen = 128
)

// CheckKey accepts a shared key: MinKeyLen to MaxKeyLen printable ASCII
// characters without space and without the characters that end or change the
// user part of an address ("KEY@host"): @ / : ? # % and backslash.
func CheckKey(k string) error {
	if len(k) < MinKeyLen || len(k) > MaxKeyLen {
		return fmt.Errorf("K2C_RELAY_KEY must be %d to %d characters", MinKeyLen, MaxKeyLen)
	}
	for i := 0; i < len(k); i++ {
		if c := k[i]; c <= 0x20 || c > 0x7e || strings.IndexByte(`@/:?#%\`, c) >= 0 {
			return errors.New("K2C_RELAY_KEY may hold printable ASCII only, without space, @ / : ? # % and backslash")
		}
	}
	return nil
}

// Default returns the built-in defaults.
func Default() Config {
	return Config{
		Addr:                 ":8080",
		MaxRooms:             1000,
		MaxRoomsPerIP:        8,
		MaxConns:             4000,
		MaxConnsPerIP:        16,
		IPv6Prefix:           64,
		ConnRatePerMin:       60,
		ConnBurst:            20,
		JoinFailPerMin:       10,
		JoinFailBurst:        10,
		JoinFailGlobalPerSec: 10,
		JoinFailGlobalBurst:  100,
		MaxPayload:           64 * 1024,
		SendQueue:            1024,
		SendQueueBytes:       1 << 20,
		IdleTTL:              10 * time.Minute,
		HandshakeTimeout:     10 * time.Second,
		PingInterval:         20 * time.Second,
		PongTimeout:          15 * time.Second,
		WriteTimeout:         10 * time.Second,
		ShutdownTimeout:      10 * time.Second,
		TrustProxy:           false,
		ProxyHops:            1,
		Metrics:              false,
		LogLevel:             slog.LevelInfo,
		HostRatePerHour:      30,
		HostBurst:            10,
		RoomMaxAge:           24 * time.Hour,
		ConnBytesPerSec:      1 << 20,
		ConnBytesBurst:       16 << 20,
		IPBytesPerSec:        2 << 20,
		IPBytesBurst:         32 << 20,
		MaxQueuedBytes:       256 << 20,
		SaveMaxBytes:         4 << 20,
		SaveQuotaBytes:       16 << 20,
		SaveTotalBytes:       4 << 30,
		MaxAccounts:          5000,
		HashConcurrency:      2,
	}
}

// FromEnv returns Default() overridden by K2C_RELAY_* variables read through
// getenv (normally os.Getenv). Unknown variables are ignored; malformed
// values are reported together in one error. K2C_RELAY_TRUST_PROXY has no
// default: whether a reverse proxy stands in front decides whose address
// every limit counts, so the operator has to say.
func FromEnv(getenv func(string) string) (Config, error) {
	c := Default()
	var errs []error
	str := func(name string, dst *string) {
		if v := strings.TrimSpace(getenv(name)); v != "" {
			*dst = v
		}
	}
	integer := func(name string, dst *int) {
		if v := strings.TrimSpace(getenv(name)); v != "" {
			n, err := strconv.Atoi(v)
			if err != nil {
				errs = append(errs, fmt.Errorf("%s: %q is not an integer", name, v))
				return
			}
			*dst = n
		}
	}
	int64v := func(name string, dst *int64) {
		if v := strings.TrimSpace(getenv(name)); v != "" {
			n, err := strconv.ParseInt(v, 10, 64)
			if err != nil {
				errs = append(errs, fmt.Errorf("%s: %q is not an integer", name, v))
				return
			}
			*dst = n
		}
	}
	float := func(name string, dst *float64) {
		if v := strings.TrimSpace(getenv(name)); v != "" {
			f, err := strconv.ParseFloat(v, 64)
			if err != nil {
				errs = append(errs, fmt.Errorf("%s: %q is not a number", name, v))
				return
			}
			*dst = f
		}
	}
	dur := func(name string, dst *time.Duration) {
		if v := strings.TrimSpace(getenv(name)); v != "" {
			d, err := time.ParseDuration(v)
			if err != nil {
				// Accept a bare number of seconds too.
				if n, err2 := strconv.Atoi(v); err2 == nil {
					d = time.Duration(n) * time.Second
				} else {
					errs = append(errs, fmt.Errorf("%s: %q is not a duration (e.g. 30s, 10m)", name, v))
					return
				}
			}
			*dst = d
		}
	}
	boolean := func(name string, dst *bool) {
		if v := strings.TrimSpace(getenv(name)); v != "" {
			switch strings.ToLower(v) {
			case "1", "true", "yes", "on":
				*dst = true
			case "0", "false", "no", "off":
				*dst = false
			default:
				errs = append(errs, fmt.Errorf("%s: %q is not a boolean (use 1 or 0)", name, v))
			}
		}
	}

	str("K2C_RELAY_ADDR", &c.Addr)
	integer("K2C_RELAY_MAX_ROOMS", &c.MaxRooms)
	integer("K2C_RELAY_MAX_ROOMS_PER_IP", &c.MaxRoomsPerIP)
	integer("K2C_RELAY_IPV6_PREFIX", &c.IPv6Prefix)
	integer("K2C_RELAY_MAX_CONNS", &c.MaxConns)
	integer("K2C_RELAY_MAX_CONNS_PER_IP", &c.MaxConnsPerIP)
	float("K2C_RELAY_CONN_RATE_PER_MIN", &c.ConnRatePerMin)
	integer("K2C_RELAY_CONN_BURST", &c.ConnBurst)
	float("K2C_RELAY_JOIN_FAIL_PER_MIN", &c.JoinFailPerMin)
	integer("K2C_RELAY_JOIN_FAIL_BURST", &c.JoinFailBurst)
	float("K2C_RELAY_JOIN_FAIL_GLOBAL_PER_SEC", &c.JoinFailGlobalPerSec)
	integer("K2C_RELAY_JOIN_FAIL_GLOBAL_BURST", &c.JoinFailGlobalBurst)
	integer("K2C_RELAY_MAX_PAYLOAD", &c.MaxPayload)
	integer("K2C_RELAY_SEND_QUEUE", &c.SendQueue)
	integer("K2C_RELAY_SEND_QUEUE_BYTES", &c.SendQueueBytes)
	dur("K2C_RELAY_IDLE_TTL", &c.IdleTTL)
	dur("K2C_RELAY_HANDSHAKE_TIMEOUT", &c.HandshakeTimeout)
	dur("K2C_RELAY_PING_INTERVAL", &c.PingInterval)
	dur("K2C_RELAY_PONG_TIMEOUT", &c.PongTimeout)
	dur("K2C_RELAY_WRITE_TIMEOUT", &c.WriteTimeout)
	dur("K2C_RELAY_SHUTDOWN_TIMEOUT", &c.ShutdownTimeout)
	boolean("K2C_RELAY_TRUST_PROXY", &c.TrustProxy)
	c.TrustProxySet = strings.TrimSpace(getenv("K2C_RELAY_TRUST_PROXY")) != ""
	integer("K2C_RELAY_PROXY_HOPS", &c.ProxyHops)
	boolean("K2C_RELAY_PUBLIC", &c.Public)
	str("K2C_RELAY_WEB_ROOT", &c.WebRoot)
	str("K2C_RELAY_WEB_CSP", &c.WebCSP)
	str("K2C_RELAY_PLAY_HOST", &c.PlayHost)
	str("K2C_RELAY_SITE_HOST", &c.SiteHost)
	float("K2C_RELAY_HOST_RATE_PER_HOUR", &c.HostRatePerHour)
	integer("K2C_RELAY_HOST_BURST", &c.HostBurst)
	dur("K2C_RELAY_ROOM_MAX_AGE", &c.RoomMaxAge)
	integer("K2C_RELAY_CONN_BYTES_PER_SEC", &c.ConnBytesPerSec)
	integer("K2C_RELAY_CONN_BYTES_BURST", &c.ConnBytesBurst)
	integer("K2C_RELAY_IP_BYTES_PER_SEC", &c.IPBytesPerSec)
	integer("K2C_RELAY_IP_BYTES_BURST", &c.IPBytesBurst)
	integer("K2C_RELAY_MAX_QUEUED_BYTES", &c.MaxQueuedBytes)
	str("K2C_RELAY_DATA", &c.AccountsData)
	str("K2C_RELAY_ORIGIN", &c.Origin)
	boolean("K2C_RELAY_DEV", &c.Dev)
	str("K2C_RELAY_REGISTRATION", &c.Registration)
	integer("K2C_RELAY_SAVE_MAX_BYTES", &c.SaveMaxBytes)
	int64v("K2C_RELAY_SAVE_QUOTA_BYTES", &c.SaveQuotaBytes)
	int64v("K2C_RELAY_SAVE_TOTAL_BYTES", &c.SaveTotalBytes)
	integer("K2C_RELAY_MAX_ACCOUNTS", &c.MaxAccounts)
	integer("K2C_RELAY_HASH_CONCURRENCY", &c.HashConcurrency)
	str("K2C_RELAY_KEY", &c.Key)
	if file := strings.TrimSpace(getenv("K2C_RELAY_KEY_FILE")); file != "" {
		switch b, err := os.ReadFile(file); {
		case c.Key != "":
			errs = append(errs, errors.New("K2C_RELAY_KEY and K2C_RELAY_KEY_FILE are both set; use one"))
		case err != nil:
			errs = append(errs, fmt.Errorf("K2C_RELAY_KEY_FILE: %w", err))
		default:
			line, _, _ := strings.Cut(strings.TrimPrefix(string(b), "\ufeff"), "\n")
			if c.Key = strings.TrimSpace(line); c.Key == "" {
				errs = append(errs, errors.New("K2C_RELAY_KEY_FILE: the file's first line is empty"))
			}
		}
	}
	boolean("K2C_RELAY_METRICS", &c.Metrics)
	list := func(name string, dst *[]string) {
		if v := strings.TrimSpace(getenv(name)); v != "" {
			for _, p := range strings.Split(v, ",") {
				if p = strings.TrimSpace(p); p != "" {
					*dst = append(*dst, p)
				}
			}
		}
	}
	list("K2C_RELAY_ALLOWED_ORIGINS", &c.AllowedOrigins)
	list("K2C_RELAY_TRUSTED_PROXIES", &c.TrustedProxies)
	list("K2C_RELAY_STUN", &c.Stun)
	if v := strings.TrimSpace(getenv("K2C_RELAY_LOG_LEVEL")); v != "" {
		if err := c.LogLevel.UnmarshalText([]byte(v)); err != nil {
			errs = append(errs, fmt.Errorf("K2C_RELAY_LOG_LEVEL: %q is not one of debug, info, warn, error", v))
		}
	}

	if !c.TrustProxySet {
		errs = append(errs, errors.New("K2C_RELAY_TRUST_PROXY must be set: 1 behind a reverse proxy "+
			"(then K2C_RELAY_TRUSTED_PROXIES names it), 0 when clients connect to the relay directly"))
	}
	if len(errs) == 0 {
		if err := c.Validate(); err != nil {
			errs = append(errs, err)
		}
	}
	return c, errors.Join(errs...)
}

// Validate checks ranges. Rate limits of 0 disable the respective limiter.
func (c Config) Validate() error {
	var errs []error
	check := func(ok bool, format string, args ...any) {
		if !ok {
			errs = append(errs, fmt.Errorf(format, args...))
		}
	}
	check(c.Addr != "", "listen address must not be empty")
	check(c.MaxRooms >= 1, "K2C_RELAY_MAX_ROOMS must be >= 1")
	check(c.MaxRoomsPerIP >= 1, "K2C_RELAY_MAX_ROOMS_PER_IP must be >= 1")
	check(c.IPv6Prefix >= 32 && c.IPv6Prefix <= 128, "K2C_RELAY_IPV6_PREFIX must be between 32 and 128")
	check(c.MaxConns >= 1, "K2C_RELAY_MAX_CONNS must be >= 1")
	check(c.MaxConnsPerIP >= 1, "K2C_RELAY_MAX_CONNS_PER_IP must be >= 1")
	check(c.ConnRatePerMin >= 0 && c.ConnBurst >= 0, "connection rate limits must be >= 0")
	check(c.JoinFailPerMin >= 0 && c.JoinFailBurst >= 0, "join rate limits must be >= 0")
	check(c.JoinFailGlobalPerSec >= 0 && c.JoinFailGlobalBurst >= 0, "global join rate limits must be >= 0")
	check(c.MaxPayload >= 1 && c.MaxPayload <= 16<<20, "K2C_RELAY_MAX_PAYLOAD must be between 1 and 16777216")
	check(c.SendQueue >= 1 && c.SendQueue <= 65536, "K2C_RELAY_SEND_QUEUE must be between 1 and 65536")
	check(c.SendQueueBytes > c.MaxPayload, "K2C_RELAY_SEND_QUEUE_BYTES must be larger than K2C_RELAY_MAX_PAYLOAD")
	check(c.IdleTTL > 0, "K2C_RELAY_IDLE_TTL must be > 0")
	check(c.HandshakeTimeout > 0, "K2C_RELAY_HANDSHAKE_TIMEOUT must be > 0")
	check(c.PingInterval > 0, "K2C_RELAY_PING_INTERVAL must be > 0")
	check(c.PongTimeout > 0, "K2C_RELAY_PONG_TIMEOUT must be > 0")
	check(c.WriteTimeout > 0, "K2C_RELAY_WRITE_TIMEOUT must be > 0")
	check(c.ShutdownTimeout > 0, "K2C_RELAY_SHUTDOWN_TIMEOUT must be > 0")
	check(c.ProxyHops >= 1 && c.ProxyHops <= 16, "K2C_RELAY_PROXY_HOPS must be between 1 and 16")
	for _, e := range c.TrustedProxies {
		p, err := ParseProxyEntry(e)
		if err != nil {
			errs = append(errs, err)
		}
		check(!p.Any || len(c.TrustedProxies) == 1, "K2C_RELAY_TRUSTED_PROXIES: * stands alone")
	}
	check(len(c.Stun) <= MaxStun, "K2C_RELAY_STUN: at most %d servers", MaxStun)
	for _, s := range c.Stun {
		if err := CheckStun(s); err != nil {
			errs = append(errs, err)
		}
	}
	// Behind a proxy the relay must know which peer the proxy is: any other
	// peer could otherwise pick its own address for every limit.
	check(!c.TrustProxy || len(c.TrustedProxies) > 0, "K2C_RELAY_TRUSTED_PROXIES must name the reverse proxy "+
		"(addresses, CIDR ranges or host names, such as the proxy's container name; * for any peer, only when the "+
		"port is reachable by the proxy alone) when K2C_RELAY_TRUST_PROXY=1")
	check(!c.Public || c.LogLevel > slog.LevelDebug, "K2C_RELAY_LOG_LEVEL=debug logs whole addresses and join "+
		"codes and is refused with K2C_RELAY_PUBLIC=1")
	if c.Key != "" {
		if err := CheckKey(c.Key); err != nil {
			errs = append(errs, err)
		}
	}
	check(!strings.ContainsAny(c.WebCSP, "\r\n"), "K2C_RELAY_WEB_CSP must be one line")
	if c.PlayHost != "" {
		if err := CheckPlayHost(c.PlayHost); err != nil {
			errs = append(errs, err)
		}
	}
	if c.SiteHost != "" {
		check(c.PlayHost != "", "K2C_RELAY_SITE_HOST needs K2C_RELAY_PLAY_HOST")
		check(c.SiteHost != c.PlayHost, "K2C_RELAY_SITE_HOST and K2C_RELAY_PLAY_HOST must differ")
		if len(c.SiteHost) > 253 || !playHostRe.MatchString(c.SiteHost) {
			errs = append(errs, fmt.Errorf("K2C_RELAY_SITE_HOST must be a host name such as example.org (lower case, an optional "+
				":port, no scheme or path), not %q", c.SiteHost))
		}
	}
	check(c.HostRatePerHour >= 0 && c.HostBurst >= 0, "room creation rate limits must be >= 0")
	check(c.RoomMaxAge >= 0, "K2C_RELAY_ROOM_MAX_AGE must be >= 0 (0 = no limit)")
	check(c.MaxQueuedBytes == 0 || c.MaxQueuedBytes >= c.SendQueueBytes,
		"K2C_RELAY_MAX_QUEUED_BYTES must be 0 (no cap) or at least K2C_RELAY_SEND_QUEUE_BYTES")
	// Shaping makes a reader wait for tokens, and a reader that waits answers
	// no pings. The longest wait for one frame is its size over the rate (all
	// connections of an address together for the address rate), and it must
	// stay well inside the pong timeout.
	frame := float64(c.MaxPayload + 1)
	quarter := c.PongTimeout.Seconds() / 4
	shaping := func(name string, rate, burst, sharers int) {
		if rate == 0 && burst == 0 {
			return // off
		}
		check(rate > 0 && burst > 0, "%s_PER_SEC and %s_BURST must both be 0 (off) or both be > 0", name, name)
		check(burst >= c.MaxPayload+1, "%s_BURST must be at least K2C_RELAY_MAX_PAYLOAD + 1", name)
		if rate > 0 && quarter > 0 {
			least := int(float64(sharers)*frame/quarter) + 1
			check(float64(sharers)*frame/float64(rate) <= quarter,
				"%s_PER_SEC must be at least %d: a full frame may not wait longer than a quarter of K2C_RELAY_PONG_TIMEOUT", name, least)
		}
	}
	if c.Accounts() {
		if err := CheckOrigin(c.Origin, c.Dev); err != nil {
			errs = append(errs, err)
		}
		check(c.WebRoot != "", "K2C_RELAY_DATA needs K2C_RELAY_WEB_ROOT: the account pages are part of the site")
		check(c.Registration == "" || c.Registration == "admin" || c.Registration == "closed",
			"K2C_RELAY_REGISTRATION is admin (the default: admins open and close it, open at first) or closed")
		check(c.SaveMaxBytes >= 1024 && c.SaveMaxBytes <= MaxSaveBytes,
			"K2C_RELAY_SAVE_MAX_BYTES must be between 1024 and %d", MaxSaveBytes)
		check(c.SaveQuotaBytes >= int64(c.SaveMaxBytes),
			"K2C_RELAY_SAVE_QUOTA_BYTES must be at least K2C_RELAY_SAVE_MAX_BYTES")
		check(c.SaveTotalBytes == 0 || c.SaveTotalBytes >= c.SaveQuotaBytes,
			"K2C_RELAY_SAVE_TOTAL_BYTES must be 0 (no bound) or at least K2C_RELAY_SAVE_QUOTA_BYTES")
		check(c.MaxAccounts >= 1, "K2C_RELAY_MAX_ACCOUNTS must be >= 1")
		check(c.HashConcurrency >= 1 && c.HashConcurrency <= 64, "K2C_RELAY_HASH_CONCURRENCY must be between 1 and 64")
		if u, err := url.Parse(c.Origin); err == nil && c.PlayHost != "" {
			check(!strings.EqualFold(u.Host, c.PlayHost) && !strings.EqualFold(u.Hostname(), c.PlayHost),
				"K2C_RELAY_PLAY_HOST must differ from the host of K2C_RELAY_ORIGIN")
			check(c.SiteHost == "" || strings.EqualFold(c.SiteHost, u.Host),
				"K2C_RELAY_SITE_HOST must be the host of K2C_RELAY_ORIGIN (or empty) when accounts are on")
		}
	} else {
		check(c.Origin == "" && !c.Dev && c.Registration == "", "K2C_RELAY_ORIGIN, K2C_RELAY_DEV and "+
			"K2C_RELAY_REGISTRATION belong to the accounts, which are off without K2C_RELAY_DATA")
	}
	shaping("K2C_RELAY_CONN_BYTES", c.ConnBytesPerSec, c.ConnBytesBurst, 1)
	shaping("K2C_RELAY_IP_BYTES", c.IPBytesPerSec, c.IPBytesBurst, c.MaxConnsPerIP)
	return errors.Join(errs...)
}

// MaxStun is the most STUN servers K2C_RELAY_STUN may list.
const MaxStun = 2

// CheckStun accepts one STUN server as the clients take it (the game's
// direct path, docs/research/direct-path.md 5.4): "stun:" followed by a host
// name or an IPv4 address and an optional port 1-65535. "turn:" and every
// other scheme are refused (no TURN, by decision), as are IPv6 literals and
// anything with a path, user or query.
var playHostRe = regexp.MustCompile(`^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*(:[0-9]{1,5})?$`)

// CheckPlayHost checks K2C_RELAY_PLAY_HOST: a host name, lower case,
// optionally with a port; no scheme, no path.
func CheckPlayHost(h string) error {
	if len(h) > 253 || !playHostRe.MatchString(h) {
		return fmt.Errorf("K2C_RELAY_PLAY_HOST must be a host name such as play.example.org (lower case, an optional "+
			":port, no scheme or path), not %q", h)
	}
	return nil
}

func CheckStun(s string) error {
	bad := fmt.Errorf("K2C_RELAY_STUN: %q is not a STUN server like stun:stun.example.org:3478", s)
	rest, ok := strings.CutPrefix(s, "stun:")
	if !ok || rest == "" || len(s) > 255 {
		return bad
	}
	host, port, hasPort := strings.Cut(rest, ":")
	if hasPort {
		n, err := strconv.Atoi(port)
		if err != nil || n < 1 || n > 65535 || strconv.Itoa(n) != port {
			return bad
		}
	}
	if a, err := netip.ParseAddr(host); err == nil {
		if !a.Is4() {
			return bad
		}
		return nil
	}
	if len(host) > 253 || !hostName.MatchString(host) || strings.Trim(host, "0123456789.") == "" {
		return bad
	}
	return nil
}

// CheckOrigin accepts the site's public origin (K2C_RELAY_ORIGIN): https://,
// a lower-case host and an optional port; no path, query, fragment or user.
// With dev, an http:// origin on a loopback address or localhost too.
func CheckOrigin(origin string, dev bool) error {
	u, err := url.Parse(origin)
	if err != nil || u.Host == "" || u.User != nil || u.Path != "" || u.RawQuery != "" || u.ForceQuery ||
		u.Fragment != "" || u.Opaque != "" || u.Hostname() == "" {
		return fmt.Errorf("K2C_RELAY_ORIGIN: %q is not an origin like https://k2c.example.org (no path, not even /)", origin)
	}
	if strings.ToLower(u.Host) != u.Host {
		return errors.New("K2C_RELAY_ORIGIN: write the host in lower case")
	}
	switch u.Scheme {
	case "https":
		return nil
	case "http":
		ip, perr := netip.ParseAddr(u.Hostname())
		if dev && ((perr == nil && ip.IsLoopback()) || u.Hostname() == "localhost") {
			return nil
		}
		return errors.New("K2C_RELAY_ORIGIN must be https:// (http:// only on a loopback address with K2C_RELAY_DEV=1)")
	}
	return errors.New("K2C_RELAY_ORIGIN must be https://")
}

// ProxyEntry is one entry of K2C_RELAY_TRUSTED_PROXIES.
type ProxyEntry struct {
	Any    bool         // "*": every peer
	Prefix netip.Prefix // an address (a /32 or /128) or a CIDR range; valid when set
	Name   string       // a host name, resolved by the relay now and then
}

// hostName is a DNS name or a Docker container or service name: labels of
// letters, digits, '_' and '-', not starting or ending with '-'.
var hostName = regexp.MustCompile(`^(?:[A-Za-z0-9_](?:[A-Za-z0-9_-]{0,61}[A-Za-z0-9_])?\.)*[A-Za-z0-9_](?:[A-Za-z0-9_-]{0,61}[A-Za-z0-9_])?$`)

// ParseProxyEntry reads one entry of K2C_RELAY_TRUSTED_PROXIES.
func ParseProxyEntry(s string) (ProxyEntry, error) {
	switch {
	case s == "*":
		return ProxyEntry{Any: true}, nil
	case strings.Contains(s, "/"):
		p, err := netip.ParsePrefix(s)
		if err != nil || p.Addr().Is4In6() || p.Addr().Zone() != "" {
			return ProxyEntry{}, fmt.Errorf("K2C_RELAY_TRUSTED_PROXIES: %q is not a CIDR range (write IPv4 ranges as IPv4)", s)
		}
		return ProxyEntry{Prefix: p.Masked()}, nil
	}
	if a, err := netip.ParseAddr(s); err == nil && a.Zone() == "" {
		a = a.Unmap()
		return ProxyEntry{Prefix: netip.PrefixFrom(a, a.BitLen())}, nil
	}
	if len(s) > 253 || !hostName.MatchString(s) || strings.Trim(s, "0123456789.") == "" {
		return ProxyEntry{}, fmt.Errorf("K2C_RELAY_TRUSTED_PROXIES: %q is not an address, a CIDR range or a host name", s)
	}
	return ProxyEntry{Name: strings.ToLower(s)}, nil
}
