// SPDX-License-Identifier: AGPL-3.0-or-later

package config

import (
	"log/slog"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func env(m map[string]string) func(string) string {
	return func(k string) string { return m[k] }
}

// direct is the least a relay needs to start: the operator says whether a
// proxy stands in front. Here: none.
func direct(extra map[string]string) map[string]string {
	m := map[string]string{"K2C_RELAY_TRUST_PROXY": "0"}
	for k, v := range extra {
		m[k] = v
	}
	return m
}

// proxied is a relay behind a named reverse proxy.
func proxied(extra map[string]string) map[string]string {
	m := map[string]string{"K2C_RELAY_TRUST_PROXY": "1", "K2C_RELAY_TRUSTED_PROXIES": "npm-app"}
	for k, v := range extra {
		m[k] = v
	}
	return m
}

func TestDefaults(t *testing.T) {
	c, err := FromEnv(env(direct(nil)))
	if err != nil {
		t.Fatal(err)
	}
	if c.Addr != ":8080" || c.MaxPayload != 65536 || c.TrustProxy || c.HandshakeTimeout != 10*time.Second ||
		c.Metrics || c.MaxRoomsPerIP != 8 || c.IPv6Prefix != 64 {
		t.Fatalf("unexpected defaults: %+v", c)
	}
	// The public mode's limits.
	if c.Public || c.Key != "" || c.WebRoot != "" || c.HostRatePerHour != 30 || c.HostBurst != 10 ||
		c.RoomMaxAge != 24*time.Hour || c.ConnBytesPerSec != 1<<20 || c.ConnBytesBurst != 16<<20 ||
		c.IPBytesPerSec != 2<<20 || c.IPBytesBurst != 32<<20 || c.MaxQueuedBytes != 256<<20 {
		t.Fatalf("unexpected public-mode defaults: %+v", c)
	}
	if err := Default().Validate(); err != nil {
		t.Fatalf("the built-in defaults do not validate: %v", err)
	}
}

func TestOverrides(t *testing.T) {
	c, err := FromEnv(env(map[string]string{
		"K2C_RELAY_ADDR":               "127.0.0.1:9000",
		"K2C_RELAY_MAX_ROOMS":          "5",
		"K2C_RELAY_MAX_PAYLOAD":        "1024",
		"K2C_RELAY_IDLE_TTL":           "90s",
		"K2C_RELAY_PONG_TIMEOUT":       "7", // bare seconds
		"K2C_RELAY_TRUST_PROXY":        "1",
		"K2C_RELAY_TRUSTED_PROXIES":    "*",
		"K2C_RELAY_ALLOWED_ORIGINS":    " a.example , *.b.example ,",
		"K2C_RELAY_LOG_LEVEL":          "debug",
		"K2C_RELAY_METRICS":            "0",
		"K2C_RELAY_CONN_RATE_PER_MIN":  "0",
		"K2C_RELAY_MAX_ROOMS_PER_IP":   "3",
		"K2C_RELAY_IPV6_PREFIX":        "56",
		"K2C_RELAY_HOST_RATE_PER_HOUR": "6",
		"K2C_RELAY_HOST_BURST":         "2",
		"K2C_RELAY_ROOM_MAX_AGE":       "2h",
		"K2C_RELAY_CONN_BYTES_PER_SEC": "200000",
		"K2C_RELAY_CONN_BYTES_BURST":   "400000",
		"K2C_RELAY_IP_BYTES_PER_SEC":   "0",
		"K2C_RELAY_IP_BYTES_BURST":     "0",
		"K2C_RELAY_MAX_QUEUED_BYTES":   "0",
		"K2C_RELAY_WEB_ROOT":           "/web",
		"K2C_RELAY_WEB_CSP":            "default-src 'none'",
		"K2C_RELAY_KEY":                "a-key-of-sixteen+",
	}))
	if err != nil {
		t.Fatal(err)
	}
	if c.Addr != "127.0.0.1:9000" || c.MaxRooms != 5 || c.MaxPayload != 1024 ||
		c.IdleTTL != 90*time.Second || c.PongTimeout != 7*time.Second || !c.TrustProxy ||
		c.Metrics || c.LogLevel != slog.LevelDebug || c.ConnRatePerMin != 0 ||
		c.MaxRoomsPerIP != 3 || c.IPv6Prefix != 56 {
		t.Fatalf("overrides not applied: %+v", c)
	}
	if c.HostRatePerHour != 6 || c.HostBurst != 2 || c.RoomMaxAge != 2*time.Hour || c.ConnBytesPerSec != 200000 ||
		c.ConnBytesBurst != 400000 || c.IPBytesPerSec != 0 || c.IPBytesBurst != 0 || c.MaxQueuedBytes != 0 ||
		c.WebRoot != "/web" || c.WebCSP != "default-src 'none'" || c.Key != "a-key-of-sixteen+" {
		t.Fatalf("public-mode overrides not applied: %+v", c)
	}
	if len(c.AllowedOrigins) != 2 || c.AllowedOrigins[0] != "a.example" || c.AllowedOrigins[1] != "*.b.example" {
		t.Fatalf("origins = %q", c.AllowedOrigins)
	}
}

func TestErrors(t *testing.T) {
	_, err := FromEnv(env(map[string]string{
		"K2C_RELAY_MAX_ROOMS":   "many",
		"K2C_RELAY_IDLE_TTL":    "soon",
		"K2C_RELAY_TRUST_PROXY": "maybe",
	}))
	if err == nil {
		t.Fatal("expected an error")
	}
	for _, want := range []string{"K2C_RELAY_MAX_ROOMS", "K2C_RELAY_IDLE_TTL", "K2C_RELAY_TRUST_PROXY"} {
		if !strings.Contains(err.Error(), want) {
			t.Errorf("error %q does not mention %s", err, want)
		}
	}
	if _, err := FromEnv(env(direct(map[string]string{"K2C_RELAY_MAX_PAYLOAD": "0"}))); err == nil {
		t.Error("zero payload must be rejected")
	}
}

// Whether a proxy stands in front decides whose address every limit counts,
// so the relay does not guess: in every mode the setting must be there, and
// behind a proxy the proxy must be named.
func TestTheProxySettingIsRequired(t *testing.T) {
	if _, err := FromEnv(env(nil)); err == nil || !strings.Contains(err.Error(), "K2C_RELAY_TRUST_PROXY must be set") {
		t.Fatalf("no setting at all: %v", err)
	}
	if _, err := FromEnv(env(map[string]string{"K2C_RELAY_TRUST_PROXY": "1"})); err == nil ||
		!strings.Contains(err.Error(), "K2C_RELAY_TRUSTED_PROXIES must name") {
		t.Fatalf("a proxy without a list: %v", err)
	}
	good := []map[string]string{
		direct(nil),
		direct(map[string]string{"K2C_RELAY_TRUSTED_PROXIES": ""}),
		proxied(nil),
		proxied(map[string]string{"K2C_RELAY_TRUSTED_PROXIES": "*"}),
		proxied(map[string]string{"K2C_RELAY_TRUSTED_PROXIES": "10.0.0.0/8, npm-app ,172.18.0.5,fd00::/8, proxy.internal"}),
	}
	for _, m := range good {
		if c, err := FromEnv(env(m)); err != nil || !c.TrustProxySet {
			t.Errorf("%v: %v", m, err)
		}
	}
	bad := map[string]map[string]string{
		"star with others":       proxied(map[string]string{"K2C_RELAY_TRUSTED_PROXIES": "*, 10.0.0.1"}),
		"bad range":              proxied(map[string]string{"K2C_RELAY_TRUSTED_PROXIES": "10.0.0.0/33"}),
		"bad name":               proxied(map[string]string{"K2C_RELAY_TRUSTED_PROXIES": "not a name!"}),
		"name with a dash first": proxied(map[string]string{"K2C_RELAY_TRUSTED_PROXIES": "-npm"}),
		"empty label":            proxied(map[string]string{"K2C_RELAY_TRUSTED_PROXIES": "npm..app"}),
		"bad list without proxy": direct(map[string]string{"K2C_RELAY_TRUSTED_PROXIES": "10.0.0.0/99"}),
	}
	for name, m := range bad {
		if _, err := FromEnv(env(m)); err == nil {
			t.Errorf("%s: accepted", name)
		}
	}
	if c, _ := FromEnv(env(proxied(map[string]string{"K2C_RELAY_TRUSTED_PROXIES": " a , 10.0.0.1 ,, "}))); len(c.TrustedProxies) != 2 ||
		c.TrustedProxies[0] != "a" || c.TrustedProxies[1] != "10.0.0.1" {
		t.Errorf("trusted proxies = %q", c.TrustedProxies)
	}
}

func TestPublicRefusesDebugLogging(t *testing.T) {
	if _, err := FromEnv(env(direct(map[string]string{"K2C_RELAY_PUBLIC": "1", "K2C_RELAY_LOG_LEVEL": "debug"}))); err == nil ||
		!strings.Contains(err.Error(), "K2C_RELAY_LOG_LEVEL=debug") {
		t.Fatalf("public with debug: %v", err)
	}
	for _, level := range []string{"info", "warn", "error", ""} {
		if c, err := FromEnv(env(direct(map[string]string{"K2C_RELAY_PUBLIC": "1", "K2C_RELAY_LOG_LEVEL": level}))); err != nil || !c.Public {
			t.Errorf("public with %q: %v", level, err)
		}
	}
	if _, err := FromEnv(env(direct(map[string]string{"K2C_RELAY_LOG_LEVEL": "debug"}))); err != nil {
		t.Errorf("debug without public: %v", err)
	}
}

func TestKey(t *testing.T) {
	good := []string{"0123456789abcdef", strings.Repeat("k", 128), "Correct-Horse_Battery.Staple+1!"}
	for _, k := range good {
		if c, err := FromEnv(env(direct(map[string]string{"K2C_RELAY_KEY": k}))); err != nil || c.Key != k {
			t.Errorf("%q: %v", k, err)
		}
	}
	bad := map[string]string{
		"too short":    "0123456789abcde",
		"too long":     strings.Repeat("k", 129),
		"an at sign":   "0123456789abcdef@",
		"a slash":      "0123456789abcdef/x",
		"a colon":      "0123456789:abcdef",
		"a space":      "0123456789 abcdef",
		"a question":   "0123456789abcdef?",
		"a hash":       "0123456789abcdef#",
		"a percent":    "0123456789abcdef%41",
		"a backslash":  `0123456789abcdef\`,
		"not ASCII":    "0123456789abcdefé",
		"a control":    "0123456789abcdef\x07",
		"a tab inside": "01234567\t89abcdef",
	}
	for name, k := range bad {
		if _, err := FromEnv(env(direct(map[string]string{"K2C_RELAY_KEY": k}))); err == nil {
			t.Errorf("%s: accepted", name)
		} else if strings.Contains(err.Error(), k) && len(k) >= MinKeyLen {
			t.Errorf("%s: the error repeats the key: %v", name, err)
		}
	}
}

func TestKeyFile(t *testing.T) {
	dir := t.TempDir()
	write := func(name, content string) string {
		p := filepath.Join(dir, name)
		if err := os.WriteFile(p, []byte(content), 0o600); err != nil {
			t.Fatal(err)
		}
		return p
	}
	// The first line, without its line end; a byte order mark is skipped.
	for _, content := range []string{"0123456789abcdef", "0123456789abcdef\n", "0123456789abcdef\r\nsecond line\n", string([]byte{0xEF, 0xBB, 0xBF}) + "0123456789abcdef\n"} {
		c, err := FromEnv(env(direct(map[string]string{"K2C_RELAY_KEY_FILE": write("key", content)})))
		if err != nil || c.Key != "0123456789abcdef" {
			t.Errorf("%q: key %q, %v", content, c.Key, err)
		}
	}
	bad := map[string]map[string]string{
		"a missing file":   {"K2C_RELAY_KEY_FILE": filepath.Join(dir, "none")},
		"an empty file":    {"K2C_RELAY_KEY_FILE": write("empty", "\n")},
		"a short key":      {"K2C_RELAY_KEY_FILE": write("short", "abc\n")},
		"both key sources": {"K2C_RELAY_KEY_FILE": write("both", "0123456789abcdef\n"), "K2C_RELAY_KEY": "0123456789abcdef"},
	}
	for name, m := range bad {
		if _, err := FromEnv(env(direct(m))); err == nil {
			t.Errorf("%s: accepted", name)
		}
	}
}

// A reader that waits for byte tokens answers no pings meanwhile, so no
// configuration may let one frame wait longer than a quarter of the pong
// timeout: at the defaults 65,537 bytes over 3.75 s, for one connection and
// for all connections of an address together.
func TestShapingRatesAreKeptAwayFromThePongTimeout(t *testing.T) {
	good := []map[string]string{
		{"K2C_RELAY_CONN_BYTES_PER_SEC": "17477", "K2C_RELAY_CONN_BYTES_BURST": "65537"},
		{"K2C_RELAY_CONN_BYTES_PER_SEC": "0", "K2C_RELAY_CONN_BYTES_BURST": "0"},
		{"K2C_RELAY_IP_BYTES_PER_SEC": "0", "K2C_RELAY_IP_BYTES_BURST": "0"},
		// 16 connections of one address may each have a full frame waiting.
		{"K2C_RELAY_IP_BYTES_PER_SEC": "279625", "K2C_RELAY_IP_BYTES_BURST": "65537"},
		{"K2C_RELAY_MAX_CONNS_PER_IP": "64", "K2C_RELAY_IP_BYTES_PER_SEC": "2097152"},
	}
	for _, m := range good {
		if _, err := FromEnv(env(direct(m))); err != nil {
			t.Errorf("%v: %v", m, err)
		}
	}
	bad := map[string]map[string]string{
		"a connection rate under a frame per quarter pong": {"K2C_RELAY_CONN_BYTES_PER_SEC": "17000"},
		"an address rate under 16 frames per quarter pong": {"K2C_RELAY_IP_BYTES_PER_SEC": "200000"},
		"more connections per address than the rate bears": {"K2C_RELAY_MAX_CONNS_PER_IP": "200", "K2C_RELAY_IP_BYTES_PER_SEC": "2097152"},
		"a short pong timeout with a slow rate":            {"K2C_RELAY_PONG_TIMEOUT": "1s", "K2C_RELAY_CONN_BYTES_PER_SEC": "100000"},
		"a burst under one frame":                          {"K2C_RELAY_CONN_BYTES_BURST": "65536"},
		"a rate without a burst":                           {"K2C_RELAY_CONN_BYTES_BURST": "0"},
		"a burst without a rate":                           {"K2C_RELAY_IP_BYTES_PER_SEC": "0"},
		"a negative rate":                                  {"K2C_RELAY_CONN_BYTES_PER_SEC": "-1"},
	}
	for name, m := range bad {
		if _, err := FromEnv(env(direct(m))); err == nil {
			t.Errorf("%s: accepted", name)
		}
	}
}

func TestPublicModeRanges(t *testing.T) {
	good := []map[string]string{
		{"K2C_RELAY_ROOM_MAX_AGE": "0"},
		{"K2C_RELAY_ROOM_MAX_AGE": "90m"},
		{"K2C_RELAY_HOST_RATE_PER_HOUR": "0", "K2C_RELAY_HOST_BURST": "0"},
		{"K2C_RELAY_MAX_QUEUED_BYTES": "0"},
		{"K2C_RELAY_MAX_QUEUED_BYTES": "1048576"},
		{"K2C_RELAY_WEB_ROOT": "/web"},
		{"K2C_RELAY_PLAY_HOST": "play.k2c.example"},
		{"K2C_RELAY_PLAY_HOST": "play.localhost:8080"},
		{"K2C_RELAY_PLAY_HOST": "spiel.k2c.example", "K2C_RELAY_SITE_HOST": "k2c.example"},
	}
	for _, m := range good {
		if _, err := FromEnv(env(direct(m))); err != nil {
			t.Errorf("%v: %v", m, err)
		}
	}
	bad := map[string]map[string]string{
		"a negative room age":                  {"K2C_RELAY_ROOM_MAX_AGE": "-1s"},
		"a negative host rate":                 {"K2C_RELAY_HOST_RATE_PER_HOUR": "-1"},
		"a negative host burst":                {"K2C_RELAY_HOST_BURST": "-1"},
		"a server queue under one peer's":      {"K2C_RELAY_MAX_QUEUED_BYTES": "1000"},
		"a content policy with a line break":   {"K2C_RELAY_WEB_CSP": "default-src 'self'\nX-Injected: 1"},
		"a room age that is not a duration":    {"K2C_RELAY_ROOM_MAX_AGE": "a day"},
		"a byte rate that is not a number":     {"K2C_RELAY_CONN_BYTES_PER_SEC": "fast"},
		"a public switch that is not a switch": {"K2C_RELAY_PUBLIC": "sure"},
		"a Play host with a scheme":            {"K2C_RELAY_PLAY_HOST": "https://play.k2c.example"},
		"a Play host with a path":              {"K2C_RELAY_PLAY_HOST": "play.k2c.example/play/"},
		"a Play host in capitals":              {"K2C_RELAY_PLAY_HOST": "Play.K2C.example"},
		"a Play host with a space":             {"K2C_RELAY_PLAY_HOST": "play k2c"},
		"a site host without a Play host":      {"K2C_RELAY_SITE_HOST": "k2c.example"},
		"a site host that is the Play host":    {"K2C_RELAY_PLAY_HOST": "play.k2c.example", "K2C_RELAY_SITE_HOST": "play.k2c.example"},
		"a site host with a scheme":            {"K2C_RELAY_PLAY_HOST": "play.k2c.example", "K2C_RELAY_SITE_HOST": "https://k2c.example"},
	}
	for name, m := range bad {
		if _, err := FromEnv(env(direct(m))); err == nil {
			t.Errorf("%s: accepted", name)
		}
	}
}

func TestPlayHost(t *testing.T) {
	c, err := FromEnv(env(direct(nil)))
	if err != nil || c.PlayHost != "" {
		t.Fatalf("default Play host %q, %v", c.PlayHost, err)
	}
	c, err = FromEnv(env(direct(map[string]string{"K2C_RELAY_PLAY_HOST": "play.k2c.example"})))
	if err != nil || c.PlayHost != "play.k2c.example" {
		t.Fatalf("Play host %q, %v", c.PlayHost, err)
	}
}
