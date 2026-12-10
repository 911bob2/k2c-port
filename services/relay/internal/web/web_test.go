// SPDX-License-Identifier: AGPL-3.0-or-later

package web

import (
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// folder writes files (name → content) under a new temporary folder.
func folder(t *testing.T, files map[string]string) string {
	t.Helper()
	dir := t.TempDir()
	for name, body := range files {
		p := filepath.Join(dir, filepath.FromSlash(name))
		if err := os.MkdirAll(filepath.Dir(p), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(p, []byte(body), 0o644); err != nil {
			t.Fatal(err)
		}
	}
	return dir
}

// relayStub stands in for the relay's own mux.
var relayStub = http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("X-Relay", "1")
	_, _ = io.WriteString(w, "relay "+r.URL.Path)
})

func newHandler(t *testing.T, dir string, metrics bool) http.Handler {
	t.Helper()
	return newHostHandler(t, dir, metrics, "")
}

func newHostHandler(t *testing.T, dir string, metrics bool, playHost string) http.Handler {
	t.Helper()
	return newHostsHandler(t, dir, metrics, playHost, "")
}

func newHostsHandler(t *testing.T, dir string, metrics bool, playHost, siteHost string) http.Handler {
	t.Helper()
	s, err := New(dir, metrics, "", playHost, siteHost)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = s.Close() })
	return s.Wrap(relayStub)
}

type answer struct {
	code int
	h    http.Header
	body string
}

func do(t *testing.T, h http.Handler, method, target string, hdr ...string) answer {
	t.Helper()
	return doOn(t, h, "k2c.test", method, target, hdr...)
}

// doOn asks host for target.
func doOn(t *testing.T, h http.Handler, host, method, target string, hdr ...string) answer {
	t.Helper()
	req := httptest.NewRequest(method, "http://"+host+target, nil)
	for i := 0; i+1 < len(hdr); i += 2 {
		req.Header.Set(hdr[i], hdr[i+1])
	}
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	return answer{rec.Code, rec.Header(), rec.Body.String()}
}

var site = map[string]string{
	"index.html":                 "<!doctype html><title>K2C</title>",
	"get.html":                   "<!doctype html><title>Get</title>",
	"release.json":               `{"patcher":{"version":"1.0.0"}}`,
	"js/site.js":                 "console.log(1)",
	"js/app.0123456789abcdef.js": "hashed",
	"data/big.bin":               "0123456789abcdefghij",
	"data/pack.data":             "plain",
	"data/pack.data.gz":          "gzipped",
	"data/pack.data.br":          "brotli",
	"only/br.wasm.br":            "brotli only",
	".hidden/secret.txt":         "secret",
	".env":                       "K2C_RELAY_KEY=x",
	"docs/index.html":            "docs",
}

func TestFilesAndPages(t *testing.T) {
	h := newHandler(t, folder(t, site), false)
	a := do(t, h, "GET", "/")
	if a.code != 200 || a.body != site["index.html"] || a.h.Get("Content-Type") != "text/html; charset=utf-8" {
		t.Fatalf("/ = %d %q %q", a.code, a.body, a.h.Get("Content-Type"))
	}
	if a := do(t, h, "GET", "/get"); a.code != 200 || a.body != site["get.html"] {
		t.Fatalf("/get = %d %q", a.code, a.body)
	}
	if a := do(t, h, "GET", "/docs/"); a.code != 200 || a.body != "docs" {
		t.Fatalf("/docs/ = %d %q", a.code, a.body)
	}
	if a := do(t, h, "GET", "/docs"); a.code != 301 || a.h.Get("Location") != "/docs/" {
		t.Fatalf("/docs = %d %q", a.code, a.h.Get("Location"))
	}
	if a := do(t, h, "GET", "/js/site.js?v=1&url=http://x/"); a.code != 200 || a.body != "console.log(1)" {
		t.Fatalf("query string not ignored: %d", a.code)
	}
	if a := do(t, h, "HEAD", "/js/site.js"); a.code != 200 || a.body != "" || a.h.Get("Content-Length") != "14" {
		t.Fatalf("HEAD = %d %q %q", a.code, a.body, a.h.Get("Content-Length"))
	}
	if a := do(t, h, "POST", "/js/site.js"); a.code != 405 || a.h.Get("Allow") != "GET, HEAD" {
		t.Fatalf("POST = %d", a.code)
	}
	for _, p := range []string{"/missing.html", "/missing", "/js/", "/api/v1/me", "/play/", "/download/k2c.apk"} {
		if a := do(t, h, "GET", p); a.code != 404 || a.h.Get("Cache-Control") != "no-store" {
			t.Errorf("%s = %d %q", p, a.code, a.h.Get("Cache-Control"))
		}
	}
}

// Nothing outside the folder, and nothing hidden inside it, is ever served.
func TestUnsafeNamesAreRefused(t *testing.T) {
	outer := t.TempDir()
	if err := os.WriteFile(filepath.Join(outer, "outside.txt"), []byte("outside"), 0o644); err != nil {
		t.Fatal(err)
	}
	dir := filepath.Join(outer, "web")
	for name, body := range site {
		p := filepath.Join(dir, filepath.FromSlash(name))
		_ = os.MkdirAll(filepath.Dir(p), 0o755)
		_ = os.WriteFile(p, []byte(body), 0o644)
	}
	h := newHandler(t, dir, false)
	for _, p := range []string{
		"/../outside.txt", "/%2e%2e/outside.txt", "/js/..%2f..%2foutside.txt", "/js/../../outside.txt",
		"/.env", "/.hidden/secret.txt", "/%2ehidden/secret.txt",
		"/js%5csite.js", "/js\\site.js", "/C:/Windows/win.ini", "/release.json:stream", "/js//site.js",
		"/index.html%00.txt",
	} {
		req := httptest.NewRequest("GET", "http://k2c.test/", nil)
		req.URL.Path = mustUnescape(t, p)
		rec := httptest.NewRecorder()
		h.ServeHTTP(rec, req)
		if rec.Code != 404 || strings.Contains(rec.Body.String(), "outside") || strings.Contains(rec.Body.String(), "secret") {
			t.Errorf("%s = %d %q", p, rec.Code, rec.Body.String())
		}
	}
	// A symbolic link that leads out of the folder is not followed.
	if err := os.Symlink(filepath.Join(outer, "outside.txt"), filepath.Join(dir, "link.txt")); err == nil {
		if a := do(t, h, "GET", "/link.txt"); a.code != 404 {
			t.Errorf("link out of the folder = %d %q", a.code, a.body)
		}
	} else {
		t.Logf("symbolic links not available here (%v); that case is not checked", err)
	}
}

func mustUnescape(t *testing.T, p string) string {
	t.Helper()
	out := strings.NewReplacer("%2e", ".", "%2f", "/", "%5c", "\\", "%00", "\x00").Replace(p)
	return out
}

func TestRelayPathsPassThrough(t *testing.T) {
	h := newHandler(t, folder(t, site), false)
	for _, p := range []string{"/v1/ws", "/healthz"} {
		if a := do(t, h, "GET", p); a.h.Get("X-Relay") != "1" {
			t.Errorf("%s did not reach the relay", p)
		}
	}
	// /metrics belongs to the relay only when it serves metrics.
	if a := do(t, h, "GET", "/metrics"); a.h.Get("X-Relay") == "1" || a.code != 404 {
		t.Errorf("/metrics without metrics = %d", a.code)
	}
	hm := newHandler(t, folder(t, site), true)
	if a := do(t, hm, "GET", "/metrics"); a.h.Get("X-Relay") != "1" {
		t.Error("/metrics with metrics did not reach the relay")
	}
	// A folder without index.html leaves / to the relay's one-line answer.
	hr := newHandler(t, folder(t, map[string]string{"release.json": "{}"}), false)
	if a := do(t, hr, "GET", "/"); a.h.Get("X-Relay") != "1" {
		t.Error("/ without index.html did not reach the relay")
	}
	if a := do(t, hr, "GET", "/release.json"); a.code != 200 || a.body != "{}" {
		t.Errorf("release.json alone = %d", a.code)
	}
}

func TestHeadersAndCaching(t *testing.T) {
	h := newHandler(t, folder(t, site), false)
	page := do(t, h, "GET", "/")
	for k, v := range map[string]string{
		"Content-Security-Policy":    DefaultCSP,
		"X-Content-Type-Options":     "nosniff",
		"Referrer-Policy":            "no-referrer",
		"Cross-Origin-Opener-Policy": "same-origin",
		"Cache-Control":              "public, no-cache",
		"X-Frame-Options":            "DENY",
	} {
		if got := page.h.Get(k); got != v {
			t.Errorf("page %s = %q, want %q", k, got, v)
		}
	}
	if !strings.Contains(page.h.Get("Permissions-Policy"), "camera=()") {
		t.Error("Permissions-Policy missing")
	}
	if page.h.Get("Access-Control-Allow-Origin") != "" {
		t.Error("a page is readable from other origins")
	}
	if a := do(t, h, "GET", "/js/app.0123456789abcdef.js"); a.h.Get("Cache-Control") != "public, max-age=31536000, immutable" {
		t.Errorf("hashed name: %q", a.h.Get("Cache-Control"))
	}
	if a := do(t, h, "GET", "/js/site.js"); a.h.Get("Cache-Control") != "public, no-cache" {
		t.Errorf("plain name: %q", a.h.Get("Cache-Control"))
	}

	rel := do(t, h, "GET", "/release.json")
	for k, v := range map[string]string{
		"Access-Control-Allow-Origin":   "*",
		"Access-Control-Expose-Headers": "ETag",
		"Cache-Control":                 "public, no-cache",
		"Content-Type":                  "application/json; charset=utf-8",
	} {
		if got := rel.h.Get(k); got != v {
			t.Errorf("release.json %s = %q, want %q", k, got, v)
		}
	}
	tag := rel.h.Get("ETag")
	if !strings.HasPrefix(tag, `"`) {
		t.Fatalf("ETag %q is not strong", tag)
	}
	if a := do(t, h, "GET", "/release.json", "If-None-Match", tag); a.code != 304 || a.body != "" {
		t.Fatalf("If-None-Match = %d", a.code)
	}
	if a := do(t, h, "GET", "/release.json", "If-None-Match", `"other"`); a.code != 200 {
		t.Fatalf("stale If-None-Match = %d", a.code)
	}
	pre := do(t, h, "OPTIONS", "/release.json", "Origin", "https://play.k2c.test", "Access-Control-Request-Headers", "if-none-match")
	if pre.code != 204 || pre.h.Get("Access-Control-Allow-Origin") != "*" ||
		!strings.Contains(strings.ToLower(pre.h.Get("Access-Control-Allow-Headers")), "if-none-match") {
		t.Fatalf("preflight = %d %v", pre.code, pre.h)
	}
}

func TestContentCodings(t *testing.T) {
	h := newHandler(t, folder(t, site), false)
	for _, c := range []struct{ accept, body, coding string }{
		{"gzip, deflate, br", "brotli", "br"},
		{"gzip", "gzipped", "gzip"},
		{"br;q=0, gzip", "gzipped", "gzip"},
		{"identity", "plain", ""},
		{"", "plain", ""},
	} {
		a := do(t, h, "GET", "/data/pack.data", "Accept-Encoding", c.accept)
		if a.code != 200 || a.body != c.body || a.h.Get("Content-Encoding") != c.coding {
			t.Errorf("Accept-Encoding %q: %d %q %q", c.accept, a.code, a.body, a.h.Get("Content-Encoding"))
		}
		if a.h.Get("Vary") != "Accept-Encoding" || a.h.Get("Content-Type") != "application/octet-stream" {
			t.Errorf("Accept-Encoding %q: Vary %q type %q", c.accept, a.h.Get("Vary"), a.h.Get("Content-Type"))
		}
	}
	// The encodings of one file have different validators.
	br := do(t, h, "GET", "/data/pack.data", "Accept-Encoding", "br")
	gz := do(t, h, "GET", "/data/pack.data", "Accept-Encoding", "gzip")
	if br.h.Get("ETag") == gz.h.Get("ETag") {
		t.Error("br and gzip share an ETag")
	}
	if a := do(t, h, "GET", "/only/br.wasm", "Accept-Encoding", "gzip"); a.code != 406 {
		t.Errorf("only .br, client without br = %d", a.code)
	}
	if a := do(t, h, "GET", "/only/br.wasm", "Accept-Encoding", "br"); a.code != 200 || a.h.Get("Content-Type") != "application/wasm" {
		t.Errorf("only .br, client with br = %d %q", a.code, a.h.Get("Content-Type"))
	}
}

func TestRanges(t *testing.T) {
	h := newHandler(t, folder(t, site), false)
	a := do(t, h, "GET", "/data/big.bin", "Range", "bytes=10-14")
	if a.code != 206 || a.body != "abcde" || a.h.Get("Content-Range") != "bytes 10-14/20" {
		t.Fatalf("range = %d %q %q", a.code, a.body, a.h.Get("Content-Range"))
	}
	tag := a.h.Get("ETag")
	if a := do(t, h, "GET", "/data/big.bin", "Range", "bytes=10-14", "If-Range", tag); a.code != 206 {
		t.Fatalf("If-Range with the current tag = %d", a.code)
	}
	if a := do(t, h, "GET", "/data/big.bin", "Range", "bytes=10-14", "If-Range", `"old"`); a.code != 200 || len(a.body) != 20 {
		t.Fatalf("If-Range with an old tag = %d", a.code)
	}
	if a := do(t, h, "GET", "/data/big.bin", "Range", "bytes=50-60"); a.code != 416 {
		t.Fatalf("range past the end = %d", a.code)
	}
	// No ranges over a content coding: the whole encoded file.
	if a := do(t, h, "GET", "/data/pack.data", "Range", "bytes=0-1", "Accept-Encoding", "gzip"); a.code != 200 || a.body != "gzipped" {
		t.Fatalf("range over gzip = %d %q", a.code, a.body)
	}
}

func TestCSPOverride(t *testing.T) {
	s, err := New(folder(t, site), false, "default-src 'none'", "", "")
	if err != nil {
		t.Fatal(err)
	}
	defer s.Close()
	if a := do(t, s.Wrap(relayStub), "GET", "/"); a.h.Get("Content-Security-Policy") != "default-src 'none'" {
		t.Fatalf("CSP = %q", a.h.Get("Content-Security-Policy"))
	}
	if _, err := New(filepath.Join(t.TempDir(), "missing"), false, "", "", ""); err == nil {
		t.Fatal("a missing folder was accepted")
	}
}

// The web root as python -m k2c sitebuild writes it: the site, the Play
// page and the game's loader page at /play/game/.
var webRoot = map[string]string{
	"index.html":              "<!doctype html><title>K2C</title>",
	"get.html":                "<!doctype html><title>Get</title>",
	"release.json":            `{"patcher":{"version":"1.0.0"},"games":{}}`,
	"js/site.js":              "export const x = 1;",
	"design/tokens.css":       "body{}",
	"design/preview.html":     "<!doctype html><title>Preview</title>",
	"fonts/a.ttf":             "font",
	"play/index.html":         "<!doctype html><title>Play</title>",
	"play/k2c-import.js":      "self.x = 1;",
	"play/release.json":       "{}",
	"play/game/index.html":    "<!doctype html><title>Game</title>",
	"play/game/k2c-loader.js": "var k2c;",
	"play/game/code/k2c.0123456789abcdef0123.wasm": "\x00asm",
}

// Every header that depends on the path, for each part of the web root.
func TestHeadersByPath(t *testing.T) {
	h := newHandler(t, folder(t, webRoot), false)
	type want struct {
		csp, frame, corp, cors, ctype string
	}
	cases := map[string]want{
		"/":                        {SiteCSP, "DENY", "same-origin", "", "text/html; charset=utf-8"},
		"/get.html":                {SiteCSP, "DENY", "same-origin", "", "text/html; charset=utf-8"},
		"/js/site.js":              {SiteCSP, "DENY", "same-origin", "", "text/javascript; charset=utf-8"},
		"/release.json":            {SiteCSP, "DENY", "cross-origin", "*", "application/json; charset=utf-8"},
		"/play/":                   {PlayCSP, "DENY", "same-origin", "", "text/html; charset=utf-8"},
		"/play/k2c-import.js":      {PlayCSP, "DENY", "same-origin", "", "text/javascript; charset=utf-8"},
		"/play/release.json":       {PlayCSP, "DENY", "same-origin", "", "application/json; charset=utf-8"},
		"/play/game/":              {GameCSP, "SAMEORIGIN", "cross-origin", "", "text/html; charset=utf-8"},
		"/play/game/k2c-loader.js": {GameCSP, "SAMEORIGIN", "cross-origin", "", "text/javascript; charset=utf-8"},
		"/play/game/code/k2c.0123456789abcdef0123.wasm": {GameCSP, "SAMEORIGIN", "cross-origin", "", "application/wasm"},
	}
	for p, w := range cases {
		a := do(t, h, "GET", p)
		if a.code != 200 {
			t.Errorf("%s = %d", p, a.code)
			continue
		}
		for k, v := range map[string]string{
			"Content-Security-Policy":      w.csp,
			"X-Frame-Options":              w.frame,
			"Cross-Origin-Resource-Policy": w.corp,
			"Access-Control-Allow-Origin":  w.cors,
			"Content-Type":                 w.ctype,
			"X-Content-Type-Options":       "nosniff",
			"Referrer-Policy":              "no-referrer",
			"Cross-Origin-Opener-Policy":   "same-origin",
		} {
			if got := a.h.Get(k); got != v {
				t.Errorf("%s %s = %q, want %q", p, k, got, v)
			}
		}
	}
	// The policies themselves: only the game page may be framed, and only by its own origin.
	if !strings.HasSuffix(SiteCSP, "frame-ancestors 'none'") || !strings.HasSuffix(PlayCSP, "frame-ancestors 'none'") ||
		!strings.HasSuffix(GameCSP, "frame-ancestors 'self'") {
		t.Error("frame-ancestors: site and Play page 'none', game page 'self'")
	}
	// The game page has an opaque origin wherever it is opened, so a browser
	// file reaches no cookie, storage or account of the site.
	if !strings.HasPrefix(GameCSP, "sandbox allow-scripts allow-pointer-lock allow-orientation-lock; ") ||
		strings.Contains(GameCSP, "allow-same-origin") || strings.Contains(GameCSP, "allow-top-navigation") ||
		strings.Contains(GameCSP, "allow-popups") || strings.Contains(GameCSP, "allow-forms") {
		t.Errorf("the game page's sandbox: %q", GameCSP)
	}
	for _, part := range []string{"script-src 'self' blob: 'wasm-unsafe-eval';", "worker-src blob:;",
		"connect-src 'self' blob: wss: https:;", "default-src 'none';"} {
		if !strings.Contains(GameCSP, part) {
			t.Errorf("%q lacks %q", GameCSP, part)
		}
	}
	// The Play page runs no game code: its own files and its own API only.
	for _, part := range []string{"script-src 'self';", "worker-src 'self';", "frame-src 'self';", "connect-src 'self';",
		"default-src 'none';"} {
		if !strings.Contains(PlayCSP, part) {
			t.Errorf("%q lacks %q", PlayCSP, part)
		}
	}
	for _, csp := range []string{PlayCSP, GameCSP} {
		if strings.Contains(csp, "'unsafe-eval'") || strings.Contains(csp, "'unsafe-inline'") {
			t.Errorf("%q allows eval or inline script", csp)
		}
	}
	if strings.Contains(PlayCSP, "wasm") || strings.Contains(PlayCSP, "wss:") || strings.Contains(PlayCSP, "blob:") {
		t.Errorf("the Play page needs neither WebAssembly, a relay nor blob: script: %q", PlayCSP)
	}
	if strings.Contains(SiteCSP, "wasm") || strings.Contains(SiteCSP, "wss:") {
		t.Error("the site's pages need neither WebAssembly nor a relay")
	}
	// release.json: readable from any origin, its ETag too, and revalidated.
	rel := do(t, h, "GET", "/release.json", "Origin", "https://play.k2c.test")
	if rel.h.Get("Access-Control-Expose-Headers") != "ETag" || rel.h.Get("ETag") == "" ||
		rel.h.Get("Cache-Control") != "public, no-cache" {
		t.Errorf("release.json: %v", rel.h)
	}
	if a := do(t, h, "GET", "/release.json", "If-None-Match", rel.h.Get("ETag")); a.code != 304 {
		t.Errorf("release.json revalidated = %d", a.code)
	}
	if a := do(t, h, "OPTIONS", "/play/release.json"); a.code == 204 {
		t.Error("a preflight was answered for a file under /play/")
	}
	// Without a Play host, /play/ is served on any host name.
	if a := doOn(t, h, "elsewhere.test", "GET", "/play/"); a.code != 200 {
		t.Errorf("/play/ on another host without a Play host = %d", a.code)
	}
}

// Where the Play host sends requests for the site's pages: the host named by
// K2C_RELAY_SITE_HOST, else its own name without "play.", else nowhere (404).
func TestPlayHostSitePages(t *testing.T) {
	for _, c := range []struct{ play, site, want string }{
		{"play.k2c.test", "", "http://k2c.test/get.html"},
		{"play.k2c.test:8080", "", "http://k2c.test:8080/get.html"},
		{"play.k2c.test", "www.k2c.test", "http://www.k2c.test/get.html"},
		{"spiel.k2c.test", "k2c.test", "http://k2c.test/get.html"},
		{"spiel.k2c.test", "", ""},
	} {
		h := newHostsHandler(t, folder(t, webRoot), false, c.play, c.site)
		a := doOn(t, h, c.play, "GET", "/get.html")
		if c.want == "" {
			if a.code != 404 || strings.Contains(a.body, "<title>") {
				t.Errorf("%s without a site host: /get.html = %d %q", c.play, a.code, a.body)
			}
			continue
		}
		if a.code != 301 || a.h.Get("Location") != c.want {
			t.Errorf("%s, site %q: /get.html = %d %q, want 301 to %q", c.play, c.site, a.code, a.h.Get("Location"), c.want)
		}
		// Never the page itself, and what the Play page loads stays.
		if b := doOn(t, h, c.play, "GET", "/design/tokens.css"); b.code != 200 {
			t.Errorf("%s /design/tokens.css = %d", c.play, b.code)
		}
	}
	// A site host without a Play host does nothing.
	h := newHostsHandler(t, folder(t, webRoot), false, "", "k2c.test")
	if a := doOn(t, h, "anything.test", "GET", "/get.html"); a.code != 200 {
		t.Errorf("no Play host: /get.html = %d", a.code)
	}
}

// With K2C_RELAY_PLAY_HOST, /play/ lives on that host only and the site's
// pages stay off it.
func TestPlayHostSplit(t *testing.T) {
	h := newHostHandler(t, folder(t, webRoot), false, "play.k2c.test")
	const main, play = "k2c.test", "play.k2c.test"

	// The main host: the site as before; /play/ and below lead to the Play host.
	for _, p := range []string{"/", "/get.html", "/get", "/js/site.js", "/release.json", "/design/preview.html"} {
		if a := doOn(t, h, main, "GET", p); a.code != 200 {
			t.Errorf("main %s = %d", p, a.code)
		}
	}
	for p, loc := range map[string]string{
		"/play/":                   "http://play.k2c.test/play/",
		"/play":                    "http://play.k2c.test/play",
		"/play/game/":              "http://play.k2c.test/play/game/",
		"/play/game/k2c-loader.js": "http://play.k2c.test/play/game/k2c-loader.js",
		"/play/?url=http://x/":     "http://play.k2c.test/play/",
	} {
		a := doOn(t, h, main, "GET", p)
		if a.code != 301 || a.h.Get("Location") != loc || a.h.Get("Cache-Control") != "no-store" {
			t.Errorf("main %s = %d %q %q, want 301 to %q", p, a.code, a.h.Get("Location"), a.h.Get("Cache-Control"), loc)
		}
		if a.h.Get("Content-Security-Policy") != "" && strings.Contains(a.body, "Play") {
			t.Errorf("main %s served the Play page", p)
		}
	}
	if a := doOn(t, h, main, "GET", "/play/", "X-Forwarded-Proto", "https"); a.h.Get("Location") != "https://play.k2c.test/play/" {
		t.Errorf("behind a TLS proxy: %q", a.h.Get("Location"))
	}
	if a := doOn(t, h, "K2C.TEST:8080", "GET", "/play/"); a.code != 301 {
		t.Errorf("main host with a port: %d", a.code)
	}

	// The Play host: / leads to /play/; the Play page and the game page with their policies.
	if a := doOn(t, h, play, "GET", "/"); a.code != 301 || a.h.Get("Location") != "/play/" {
		t.Errorf("play / = %d %q", a.code, a.h.Get("Location"))
	}
	if a := doOn(t, h, play, "GET", "/play/"); a.code != 200 || a.h.Get("Content-Security-Policy") != PlayCSP {
		t.Errorf("play /play/ = %d %q", a.code, a.h.Get("Content-Security-Policy"))
	}
	if a := doOn(t, h, "Play.K2C.test:443", "GET", "/play/game/"); a.code != 200 || a.h.Get("X-Frame-Options") != "SAMEORIGIN" {
		t.Errorf("play /play/game/ (host in capitals, with a port) = %d %q", a.code, a.h.Get("X-Frame-Options"))
	}
	// What the Play page loads from outside /play/ is there; the site's pages are not.
	for _, p := range []string{"/design/tokens.css", "/fonts/a.ttf", "/js/site.js", "/release.json"} {
		if a := doOn(t, h, play, "GET", p); a.code != 200 {
			t.Errorf("play %s = %d", p, a.code)
		}
	}
	// A site page asked of the Play host leads to the site's host (the Play
	// host's name without "play."), so the Play page's menu works.
	for _, p := range []string{"/index.html", "/get.html", "/get", "/design/", "/design/preview.html", "/missing.htm"} {
		a := doOn(t, h, play, "GET", p)
		if a.code != 301 || a.h.Get("Location") != "http://k2c.test"+p || a.h.Get("Cache-Control") != "no-store" ||
			strings.Contains(a.body, "<title>") {
			t.Errorf("play %s = %d %q %q", p, a.code, a.h.Get("Location"), a.body)
		}
	}
	if a := doOn(t, h, play, "GET", "/get.html?x=1", "X-Forwarded-Proto", "https"); a.h.Get("Location") != "https://k2c.test/get.html" {
		t.Errorf("play /get.html behind a TLS proxy: %q", a.h.Get("Location"))
	}
	// The relay's own paths answer on both hosts.
	for _, host := range []string{main, play} {
		if a := doOn(t, h, host, "GET", "/healthz"); a.h.Get("X-Relay") != "1" {
			t.Errorf("%s /healthz did not reach the relay", host)
		}
	}

	// A Play host given with a port matches that port only.
	hp := newHostHandler(t, folder(t, webRoot), false, "play.localhost:8080")
	if a := doOn(t, hp, "play.localhost:8080", "GET", "/play/"); a.code != 200 {
		t.Errorf("play host with its port = %d", a.code)
	}
	if a := doOn(t, hp, "localhost:8080", "GET", "/play/"); a.code != 301 || a.h.Get("Location") != "http://play.localhost:8080/play/" {
		t.Errorf("main host, Play host with a port = %d %q", a.code, a.h.Get("Location"))
	}
}

// /api/ belongs to the accounts: without them it is a 404 in JSON (never a
// file of the folder, never a redirect to the site's host), with them it is
// theirs on every host.
func TestAPIPaths(t *testing.T) {
	dir := folder(t, map[string]string{"index.html": "home", "api/v1/config": "a file", "play/index.html": "play"})
	h := newHostsHandler(t, dir, false, "play.k2c.test", "k2c.test")
	for _, host := range []string{"k2c.test", "play.k2c.test"} {
		for _, p := range []string{"/api/v1/me", "/api", "/api/", "/api/v1/session"} {
			a := doOn(t, h, host, "GET", p)
			if a.code != 404 || !strings.Contains(a.body, "no_accounts") || a.h.Get("Content-Type") != "application/json; charset=utf-8" {
				t.Errorf("%s%s without accounts: %d %q", host, p, a.code, a.body)
			}
		}
		// The configuration says so plainly: the pages ask it to learn whether accounts are on,
		// and the file of the same name in the folder is never served.
		a := doOn(t, h, host, "GET", "/api/v1/config")
		if a.code != 200 || strings.TrimSpace(a.body) != `{"accounts":false}` || a.h.Get("Cache-Control") != "no-store" {
			t.Errorf("%s/api/v1/config without accounts: %d %q", host, a.code, a.body)
		}
		if a := doOn(t, h, host, "POST", "/api/v1/config"); a.code != 404 {
			t.Errorf("%s POST /api/v1/config without accounts: %d", host, a.code)
		}
	}
	s, err := New(dir, false, "", "play.k2c.test", "k2c.test")
	if err != nil {
		t.Fatal(err)
	}
	defer s.Close()
	s.SetAPI(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { _, _ = w.Write([]byte("api:" + r.Host)) }))
	h = s.Wrap(relayStub)
	for _, host := range []string{"k2c.test", "play.k2c.test"} {
		if a := doOn(t, h, host, "GET", "/api/v1/me"); a.code != 200 || a.body != "api:"+host {
			t.Errorf("%s: %d %q", host, a.code, a.body)
		}
	}
}

// The account pages keep no tie to a window that opens them, also from the
// same origin (a browser file on the Play page); other pages keep same-origin.
func TestAccountPagesKeepNoOpener(t *testing.T) {
	dir := folder(t, map[string]string{
		"index.html": "home", "account.html": "a", "admin.html": "u", "set-password.html": "p", "connect.html": "c",
		"play/index.html": "play",
	})
	h := newHandler(t, dir, false)
	for _, p := range []string{"/account.html", "/account", "/admin.html", "/set-password.html", "/connect"} {
		if got := do(t, h, "GET", p).h.Get("Cross-Origin-Opener-Policy"); got != "noopener-allow-popups" {
			t.Errorf("%s: COOP %q", p, got)
		}
	}
	for _, p := range []string{"/", "/play/"} {
		if got := do(t, h, "GET", p).h.Get("Cross-Origin-Opener-Policy"); got != "same-origin" {
			t.Errorf("%s: COOP %q", p, got)
		}
	}
}
