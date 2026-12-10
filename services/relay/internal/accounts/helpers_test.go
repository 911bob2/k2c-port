// SPDX-License-Identifier: AGPL-3.0-or-later

package accounts

import (
	"archive/zip"
	"bytes"
	"compress/gzip"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"log/slog"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"k2c/relay/internal/config"
	"k2c/relay/internal/password"
	"k2c/relay/internal/relay"
	"k2c/relay/internal/store"
	"k2c/relay/internal/web"
)

const (
	testOrigin = "https://k2c.test"
	testHost   = "k2c.test"
	playHost   = "play.k2c.test"
	playOrigin = "https://play.k2c.test"
)

type syncBuf struct {
	mu sync.Mutex
	b  bytes.Buffer
}

func (s *syncBuf) Write(p []byte) (int, error) { s.mu.Lock(); defer s.mu.Unlock(); return s.b.Write(p) }
func (s *syncBuf) String() string              { s.mu.Lock(); defer s.mu.Unlock(); return s.b.String() }

type testClock struct {
	mu sync.Mutex
	t  time.Time
}

func (c *testClock) now() time.Time { c.mu.Lock(); defer c.mu.Unlock(); return c.t }
func (c *testClock) add(d time.Duration) {
	c.mu.Lock()
	c.t = c.t.Add(d)
	c.mu.Unlock()
}

// env is a whole server (the relay, its web root and the accounts) on a
// loopback port, as cmd/relay puts it together.
type env struct {
	t     *testing.T
	base  string // http://127.0.0.1:port
	api   *Server
	relay *relay.Server
	st    *store.Store
	clock *testClock
	logs  *syncBuf
	root  string
	cfg   config.Config
}

type configT = config.Config

type envOpt func(*config.Config)

func newEnv(t *testing.T, opts ...envOpt) *env {
	t.Helper()
	dir := t.TempDir()
	e := &env{t: t, root: filepath.Join(dir, "web"), logs: &syncBuf{}}
	e.write(e.root, "index.html", "<!doctype html><title>home</title>")
	e.write(e.root, "account.html", "<!doctype html><title>account</title>")
	e.write(e.root, "play/index.html", "<!doctype html><title>play</title>")

	cfg := config.Default()
	cfg.Addr = "127.0.0.1:0"
	cfg.WebRoot = e.root
	cfg.AccountsData = filepath.Join(dir, "data")
	cfg.Origin = testOrigin
	cfg.PlayHost = playHost
	cfg.TrustProxy, cfg.TrustProxySet = true, true
	cfg.TrustedProxies = []string{"127.0.0.1"} // the test client
	cfg.ConnRatePerMin = 0
	for _, o := range opts {
		o(&cfg)
	}
	if err := cfg.Validate(); err != nil {
		t.Fatal(err)
	}
	e.cfg = cfg
	st, err := store.Open(cfg.AccountsData)
	if err != nil {
		t.Fatal(err)
	}
	e.clock = &testClock{t: time.Unix(1_800_000_000, 0)}
	st.Now = e.clock.now
	e.st = st
	hasher, err := password.New(password.Params{MemoryKiB: 64, Passes: 1, Lanes: 1}, 4)
	if err != nil {
		t.Fatal(err)
	}
	log := slog.New(slog.NewJSONHandler(e.logs, &slog.HandlerOptions{Level: slog.LevelDebug}))
	e.api, err = New(cfg, st, hasher, log, true)
	if err != nil {
		t.Fatal(err)
	}
	site, err := web.New(cfg.WebRoot, false, "", cfg.PlayHost, testHost)
	if err != nil {
		t.Fatal(err)
	}
	site.SetAPI(e.api.Handler())
	e.relay = relay.New(cfg, log, "test", relay.WithHandler(site.Wrap))
	e.api.AttachRelay(e.relay)
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	e.base = "http://" + ln.Addr().String()
	done := make(chan error, 1)
	go func() { done <- e.relay.Serve(ln) }()
	t.Cleanup(func() {
		ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
		defer cancel()
		_ = e.relay.Shutdown(ctx)
		<-done
		e.api.Close()
		_ = site.Close()
		_ = st.Close()
		if t.Failed() {
			t.Logf("server log:\n%s", e.logs.String())
		}
	})
	return e
}

func (e *env) write(dir, name, content string) {
	e.t.Helper()
	p := filepath.Join(dir, filepath.FromSlash(name))
	if err := os.MkdirAll(filepath.Dir(p), 0o755); err != nil {
		e.t.Fatal(err)
	}
	if err := os.WriteFile(p, []byte(content), 0o644); err != nil {
		e.t.Fatal(err)
	}
}

// req describes one request; the zero value is a GET from the site's own
// page at address 198.51.100.7.
type req struct {
	method  string
	path    string
	body    any // string, []byte or a value sent as JSON
	cookie  string
	bearer  string
	origin  string // "-" for none; "" for the site's own (the Play page's on the Play host)
	ctype   string // "-" for none; "" for application/json when the method changes something
	addr    string
	host    string // "" for the site's host; playHost for the Play host
	headers map[string]string
}

type resp struct {
	*http.Response
	body []byte
}

func (r *resp) json() map[string]any {
	var m map[string]any
	_ = json.Unmarshal(r.body, &m)
	return m
}

func (r *resp) errCode() string {
	s, _ := r.json()["error"].(string)
	return s
}

func (r *resp) cookie() (string, string) {
	for _, line := range r.Header.Values("Set-Cookie") {
		if v, ok := strings.CutPrefix(line, CookieName+"="); ok {
			value, _, _ := strings.Cut(v, ";")
			return value, line
		}
	}
	return "", ""
}

func (e *env) do(q req) *resp {
	e.t.Helper()
	if q.method == "" {
		q.method = http.MethodGet
	}
	var body io.Reader
	switch b := q.body.(type) {
	case nil:
	case string:
		body = strings.NewReader(b)
	case []byte:
		body = bytes.NewReader(b)
	default:
		data, _ := json.Marshal(b)
		body = bytes.NewReader(data)
	}
	r, err := http.NewRequest(q.method, e.base+q.path, body)
	if err != nil {
		e.t.Fatal(err)
	}
	r.Host = testHost
	if q.host != "" {
		r.Host = q.host
	}
	changes := q.method != http.MethodGet && q.method != http.MethodHead
	switch q.origin {
	case "-":
	case "":
		if changes {
			if r.Host == playHost {
				r.Header.Set("Origin", playOrigin)
			} else {
				r.Header.Set("Origin", testOrigin)
			}
		}
	default:
		r.Header.Set("Origin", q.origin)
	}
	switch q.ctype {
	case "-":
	case "":
		if changes {
			r.Header.Set("Content-Type", "application/json")
		}
	default:
		r.Header.Set("Content-Type", q.ctype)
	}
	if q.cookie != "" {
		r.Header.Set("Cookie", CookieName+"="+q.cookie)
	}
	if q.bearer != "" {
		r.Header.Set("Authorization", "Bearer "+q.bearer)
	}
	addr := q.addr
	if addr == "" {
		addr = "198.51.100.7"
	}
	r.Header.Set("X-Forwarded-For", addr)
	for k, v := range q.headers {
		r.Header.Set(k, v)
	}
	client := &http.Client{
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
		Transport:     &http.Transport{DisableCompression: true},
	}
	defer client.CloseIdleConnections()
	res, err := client.Do(r)
	if err != nil {
		e.t.Fatal(err)
	}
	defer res.Body.Close()
	data, _ := io.ReadAll(res.Body)
	return &resp{Response: res, body: data}
}

func (e *env) expect(r *resp, status int, what string) {
	e.t.Helper()
	if r.StatusCode != status {
		e.t.Fatalf("%s: status %d, want %d; body %s", what, r.StatusCode, status, r.body)
	}
}

const goodPassword = "a long enough password, really"

// tokenOf is the token of a one-time link's address.
func tokenOf(link string) string { return link[strings.Index(link, "#")+1:] }

// account makes an account of the role (as an admin's Create does), sets its
// password through the one-time link over the API and returns its cookie.
func (e *env) account(name, role string) string {
	e.t.Helper()
	token, hash := newToken()
	if _, _, err := e.st.CreateAccount(context.Background(), name, role, store.ByAdmin, hash, 0); err != nil {
		e.t.Fatal(err)
	}
	r := e.do(req{method: "POST", path: "/api/v1/links/redeem", body: map[string]string{"token": token, "password": goodPassword}})
	e.expect(r, 200, "set the password")
	c, _ := r.cookie()
	if c == "" {
		e.t.Fatal("no cookie after setting the password")
	}
	return c
}

// register makes an account through the API's registration.
func (e *env) register(name, pw, addr string) *resp {
	e.t.Helper()
	return e.do(req{method: "POST", path: "/api/v1/register", body: map[string]string{"name": name, "password": pw}, addr: addr})
}

func (e *env) signIn(name, pw, addr string) *resp {
	e.t.Helper()
	return e.do(req{method: "POST", path: "/api/v1/session", body: map[string]string{"name": name, "password": pw}, addr: addr})
}

// device links a device to the account of cookie and returns its token.
func (e *env) device(cookie, name string) string {
	e.t.Helper()
	r := e.do(req{method: "POST", path: "/api/v1/link-codes", cookie: cookie})
	e.expect(r, 201, "link code")
	code := r.json()["code"].(string)
	r = e.do(req{method: "POST", path: "/api/v1/devices/link", origin: "-", body: map[string]string{"code": code, "device_name": name}})
	e.expect(r, 200, "device link")
	return r.json()["token"].(string)
}

// id is an account's number.
func (e *env) id(name string) int64 {
	e.t.Helper()
	a, err := e.st.AccountByName(context.Background(), name)
	if err != nil {
		e.t.Fatal(err)
	}
	return a.ID
}

// Archives for the saves tests.

func gzipped(b []byte) []byte {
	var out bytes.Buffer
	w := gzip.NewWriter(&out)
	_, _ = w.Write(b)
	_ = w.Close()
	return out.Bytes()
}

func archiveOf(files map[string][]byte, extra map[string][]byte) []byte {
	var list []map[string]any
	for n, raw := range files {
		d := sha256.Sum256(raw)
		list = append(list, map[string]any{"name": n, "bytes": len(raw), "sha256": hex.EncodeToString(d[:])})
	}
	man, _ := json.Marshal(map[string]any{"format": 1, "origin": "pc", "created": "2026-12-05T10:00:00Z", "files": list})
	var out bytes.Buffer
	w := zip.NewWriter(&out)
	f, _ := w.Create("k2c-save.json")
	_, _ = f.Write(man)
	for n, raw := range files {
		f, _ := w.Create("Release/" + n)
		_, _ = f.Write(raw)
	}
	for n, raw := range extra {
		f, _ := w.Create(n)
		_, _ = f.Write(raw)
	}
	_ = w.Close()
	return out.Bytes()
}

func saveArchive(marker string) []byte {
	g := gzipped([]byte(fmt.Sprintf(`{"serializedSaveDataVersion": 16, "campaigns": [{}, {}], "marker": %q}`, marker)))
	return archiveOf(map[string][]byte{"global-v35": g}, nil)
}
