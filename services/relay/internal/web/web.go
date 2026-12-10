// SPDX-License-Identifier: AGPL-3.0-or-later

// Package web serves one folder, read-only, beside the relay: the public
// site, the Play page with the game's loader page, and release.json
// (K2C_RELAY_WEB_ROOT; python -m k2c sitebuild assembles the folder). It holds no state, reads no
// cookies and no query strings, and writes nothing. /api/ belongs to the optional accounts
// (internal/accounts), which the server hands over with SetAPI; without them /api/ is a 404.
package web

import (
	"fmt"
	"io/fs"
	"net"
	"net/http"
	"os"
	"path"
	"regexp"
	"strconv"
	"strings"
	"time"
)

// The Content-Security-Policy by path (docs/services/relay.md, "Web root").
//
// SiteCSP is the policy of the site's pages and of every file outside
// /play/: static pages that load only their own files and ask only their
// own origin (release.json); nobody may frame them. K2C_RELAY_WEB_CSP
// replaces it.
const SiteCSP = "default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; img-src 'self' data:; " +
	"connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"

// DefaultCSP is the policy of the site's pages when K2C_RELAY_WEB_CSP is
// empty.
const DefaultCSP = SiteCSP

// PlayCSP is the policy of /play/ (the Play page and its keep-and-check
// worker), from docs/port/browser-bundle.md. The Play page runs no game code:
// it reads the picked file, hands the game frame what it asks for, keeps the
// game's saves and syncs them with this site's API. It frames the game page
// and is framed by nobody.
const PlayCSP = "default-src 'none'; script-src 'self'; worker-src 'self'; frame-src 'self'; " +
	"connect-src 'self'; img-src 'self' data:; style-src 'self'; font-src 'self'; " +
	"base-uri 'none'; form-action 'none'; frame-ancestors 'none'"

// GameCSP is the policy of /play/game/, the game's loader page, which the
// Play page frames. Its first directive, sandbox, gives the page an opaque
// origin wherever it is opened (the Play page's frame also says sandbox): a
// browser file the player picked runs there with no cookie, storage or
// account of this site, and reaches the Play page only by messages. Scripts
// and files of the game come from the file as blob: URLs; the game compiles
// WebAssembly, talks to a relay the player chose (any wss: host) and reads a
// release file that may live on another host (https:; wss: already reaches
// any host, so https: opens no new way out). Framed by the same origin only.
const GameCSP = "sandbox allow-scripts allow-pointer-lock allow-orientation-lock; " +
	"default-src 'none'; script-src 'self' blob: 'wasm-unsafe-eval'; worker-src blob:; " +
	"connect-src 'self' blob: wss: https:; img-src 'self' data: blob:; media-src 'self' blob:; style-src 'self'; " +
	"font-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'self'"

// ReleaseFile is the version file the patchers and the game ask for
// (docs/patchers/patcher-versions.md). Pages on any origin may read it.
const ReleaseFile = "release.json"

// The parts of the web root, by path.
type area int

const (
	areaSite area = iota // everything outside /play/
	areaPlay             // /play/ and below, except /play/game/
	areaGame             // /play/game/ and below
)

// areaOf names the part a URL path belongs to. Paths holding "." or ".."
// segments never reach a file (cleanRel), so the prefix is the whole story.
func areaOf(p string) area {
	switch {
	case p == "/play/game" || strings.HasPrefix(p, "/play/game/"):
		return areaGame
	case p == "/play" || strings.HasPrefix(p, "/play/"):
		return areaPlay
	}
	return areaSite
}

// Server serves the folder.
type Server struct {
	root *os.Root
	csp  string
	// playHost, when set, is the only host name /play/ is served on
	// (K2C_RELAY_PLAY_HOST): lower case, with a port only if one was given.
	playHost string
	// siteHost, when set, is where the Play host sends requests for the
	// site's pages (K2C_RELAY_SITE_HOST, or the Play host without "play.").
	siteHost string
	// Paths of the relay that are passed through to it.
	relayPaths map[string]bool
	// api answers /api/ (the optional accounts); nil without them.
	api http.Handler
}

// SetAPI hands /api/ to h (the accounts' API). Call it before Wrap.
func (s *Server) SetAPI(h http.Handler) { s.api = h }

// New opens dir. metrics says whether the relay serves /metrics; csp
// replaces SiteCSP for the site's pages when not empty; playHost names a
// separate host for /play/ ("" serves it on every host); siteHost names the
// host of the site's pages, for the Play host's redirects ("" takes the Play
// host's name without a leading "play.").
func New(dir string, metrics bool, csp, playHost, siteHost string) (*Server, error) {
	root, err := os.OpenRoot(dir)
	if err != nil {
		return nil, fmt.Errorf("K2C_RELAY_WEB_ROOT: %w", err)
	}
	if csp == "" {
		csp = DefaultCSP
	}
	s := &Server{root: root, csp: csp, playHost: strings.ToLower(strings.TrimSpace(playHost)),
		siteHost:   strings.ToLower(strings.TrimSpace(siteHost)),
		relayPaths: map[string]bool{"/v1/ws": true, "/healthz": true}}
	if s.playHost == "" {
		s.siteHost = ""
	} else if s.siteHost == "" {
		if rest, ok := strings.CutPrefix(s.playHost, "play."); ok {
			s.siteHost = rest
		}
	}
	if metrics {
		s.relayPaths["/metrics"] = true
	}
	return s, nil
}

// Close releases the folder.
func (s *Server) Close() error { return s.root.Close() }

// Wrap returns the handler for the whole listener: the relay's own paths go
// to relayMux, every other path is a file of the folder. "/" is index.html
// when the folder has one, else the relay's own one-line answer (a folder
// that holds only release.json).
//
// With a Play host: on that host "/" leads to /play/, and the site's pages
// are not served (a browser file's code runs on that origin and must not
// reach them): a request for one leads to the site's host, so the Play
// page's menu works, or is answered 404 when no site host is known. The
// site's style sheets, fonts, scripts and release.json are served there, for
// the Play page. On every other host /play/ leads to the Play host.
func (s *Server) Wrap(relayMux http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if s.relayPaths[r.URL.Path] {
			relayMux.ServeHTTP(w, r)
			return
		}
		if r.URL.Path == "/api" || strings.HasPrefix(r.URL.Path, "/api/") {
			if s.api != nil {
				s.api.ServeHTTP(w, r)
				return
			}
			h := w.Header()
			h.Set("Cache-Control", "no-store")
			h.Set("X-Content-Type-Options", "nosniff")
			h.Set("Content-Type", "application/json; charset=utf-8")
			// The pages ask the configuration to learn whether accounts are on: a
			// plain answer, so a server without accounts shows no failed request.
			if r.URL.Path == "/api/v1/config" && (r.Method == http.MethodGet || r.Method == http.MethodHead) {
				w.WriteHeader(http.StatusOK)
				_, _ = w.Write([]byte(`{"accounts":false}` + "\n"))
				return
			}
			w.WriteHeader(http.StatusNotFound)
			_, _ = w.Write([]byte(`{"error":"no_accounts","message":"this server keeps no accounts"}` + "\n"))
			return
		}
		if s.playHost != "" {
			if s.onPlayHost(r) {
				if r.URL.Path == "/" {
					redirect(w, r, "/play/")
					return
				}
				if areaOf(r.URL.Path) == areaSite && isPage(r.URL.Path) {
					if s.siteHost != "" {
						redirect(w, r, forwardedScheme(r)+"://"+s.siteHost+r.URL.EscapedPath())
						return
					}
					w.Header().Set("X-Content-Type-Options", "nosniff")
					notFound(w)
					return
				}
			} else if areaOf(r.URL.Path) != areaSite {
				redirect(w, r, forwardedScheme(r)+"://"+s.playHost+r.URL.EscapedPath())
				return
			}
		}
		if r.URL.Path == "/" {
			if _, _, err := openFile(s.root, "index.html"); err != nil {
				if _, _, err := openFile(s.root, "index.html.gz"); err != nil {
					relayMux.ServeHTTP(w, r)
					return
				}
			}
		}
		s.serve(w, r)
	})
}

// onPlayHost reports whether the request was made to the Play host. The
// port of the Host header counts only when K2C_RELAY_PLAY_HOST names one.
func (s *Server) onPlayHost(r *http.Request) bool {
	host := strings.ToLower(r.Host)
	if !strings.Contains(s.playHost, ":") {
		if h, _, err := net.SplitHostPort(host); err == nil {
			host = h
		}
	}
	return host == s.playHost
}

// isPage reports whether a path outside /play/ names one of the site's
// pages: a folder (its index.html), an .html file, or a name without an
// extension (served as name.html).
func isPage(p string) bool {
	if strings.HasSuffix(p, "/") {
		return true
	}
	ext := strings.ToLower(path.Ext(path.Base(p)))
	return ext == "" || ext == ".html" || ext == ".htm"
}

// forwardedScheme is the scheme the browser used: the proxy's
// X-Forwarded-Proto when it says http or https, else the connection's own.
func forwardedScheme(r *http.Request) string {
	switch strings.ToLower(strings.TrimSpace(r.Header.Get("X-Forwarded-Proto"))) {
	case "https":
		return "https"
	case "http":
		return "http"
	}
	if r.TLS != nil {
		return "https"
	}
	return "http"
}

// redirect answers 301 to target, never cached, so a changed Play host
// takes effect at once. The query string is dropped, as everywhere here.
func redirect(w http.ResponseWriter, r *http.Request, target string) {
	h := w.Header()
	h.Set("Cache-Control", "no-store")
	h.Set("X-Content-Type-Options", "nosniff")
	h.Set("Referrer-Policy", "no-referrer")
	r.URL.RawQuery, r.URL.ForceQuery = "", false
	http.Redirect(w, r, target, http.StatusMovedPermanently)
}

// contentTypes by extension; anything else is application/octet-stream.
var contentTypes = map[string]string{
	".html":        "text/html; charset=utf-8",
	".css":         "text/css; charset=utf-8",
	".js":          "text/javascript; charset=utf-8",
	".mjs":         "text/javascript; charset=utf-8",
	".json":        "application/json; charset=utf-8",
	".txt":         "text/plain; charset=utf-8",
	".svg":         "image/svg+xml",
	".png":         "image/png",
	".jpg":         "image/jpeg",
	".jpeg":        "image/jpeg",
	".gif":         "image/gif",
	".webp":        "image/webp",
	".ico":         "image/x-icon",
	".ttf":         "font/ttf",
	".otf":         "font/otf",
	".woff":        "font/woff",
	".woff2":       "font/woff2",
	".wasm":        "application/wasm",
	".ogg":         "audio/ogg",
	".opus":        "audio/ogg",
	".mp3":         "audio/mpeg",
	".m4a":         "audio/mp4",
	".wav":         "audio/wav",
	".mp4":         "video/mp4",
	".webm":        "video/webm",
	".data":        "application/octet-stream",
	".bin":         "application/octet-stream",
	".unityweb":    "application/octet-stream",
	".xml":         "application/xml; charset=utf-8",
	".webmanifest": "application/manifest+json; charset=utf-8",
	".gz":          "application/gzip",
	".br":          "application/octet-stream",
	".zip":         "application/zip",
	".apk":         "application/vnd.android.package-archive",
	".sha256":      "text/plain; charset=utf-8",
}

func contentType(name string) string {
	if t, ok := contentTypes[strings.ToLower(path.Ext(name))]; ok {
		return t
	}
	return "application/octet-stream"
}

// cleanRel turns the rest of a URL path into a name relative to the root, or
// "" when it is not acceptable: empty segments, segments starting with a
// dot (".." and hidden files), backslashes, NUL and colons (Windows drive
// and stream names) are refused. os.Root then keeps every open inside the
// root, symbolic links included.
func cleanRel(rest string) string {
	if rest == "" || strings.ContainsAny(rest, "\\\x00:") {
		return ""
	}
	for _, seg := range strings.Split(rest, "/") {
		if seg == "" || strings.HasPrefix(seg, ".") {
			return ""
		}
	}
	return rest
}

// writeDeadline gives each write of a long response its own deadline, so a
// slow phone can take as long as it needs for a large file while a client
// that stops reading is still dropped.
type writeDeadline struct {
	http.ResponseWriter
	rc  *http.ResponseController
	per time.Duration
}

func (w *writeDeadline) Write(p []byte) (int, error) {
	_ = w.rc.SetWriteDeadline(time.Now().Add(w.per))
	return w.ResponseWriter.Write(p)
}

func (w *writeDeadline) Unwrap() http.ResponseWriter { return w.ResponseWriter }

func slowWriter(w http.ResponseWriter) http.ResponseWriter {
	rc := http.NewResponseController(w)
	_ = rc.SetWriteDeadline(time.Now().Add(time.Minute))
	return &writeDeadline{ResponseWriter: w, rc: rc, per: time.Minute}
}

func notFound(w http.ResponseWriter) {
	w.Header().Set("Cache-Control", "no-store")
	http.Error(w, "not found", http.StatusNotFound)
}

// openFile opens a regular file in root.
func openFile(root *os.Root, name string) (*os.File, fs.FileInfo, error) {
	f, err := root.Open(name)
	if err != nil {
		return nil, nil, err
	}
	fi, err := f.Stat()
	if err != nil || !fi.Mode().IsRegular() {
		_ = f.Close()
		if err == nil {
			err = fs.ErrNotExist
		}
		return nil, nil, err
	}
	return f, fi, nil
}

// etag is a strong validator from size and modification time (plus the
// content coding, so the encodings of one file differ).
func etag(fi fs.FileInfo, coding string) string {
	t := fmt.Sprintf(`"%x-%x`, fi.Size(), fi.ModTime().UnixNano())
	if coding != "" {
		t += "-" + coding
	}
	return t + `"`
}

// hashedName matches file names that carry a content hash; those never
// change and may be cached for good. The hash is a whole part of the name:
// after a dot or a dash ("k2c.<hash>.wasm"), or the name itself
// ("<hash>.ogg").
var hashedName = regexp.MustCompile(`(^|[.-])[0-9a-f]{16,}\.`)

// acceptsCoding reports whether Accept-Encoding allows coding (q=0 refuses
// it; * stands for any coding not named).
func acceptsCoding(header, coding string) bool {
	star, named := false, false
	allowed := false
	for _, item := range strings.Split(header, ",") {
		name, params, _ := strings.Cut(strings.TrimSpace(item), ";")
		name = strings.ToLower(strings.TrimSpace(name))
		if name == "" {
			continue
		}
		q := 1.0
		for _, p := range strings.Split(params, ";") {
			k, v, _ := strings.Cut(strings.TrimSpace(p), "=")
			if strings.EqualFold(strings.TrimSpace(k), "q") {
				f, err := strconv.ParseFloat(strings.TrimSpace(v), 64)
				if err != nil {
					f = 0
				}
				q = f
			}
		}
		switch name {
		case coding:
			named, allowed = true, q > 0
		case "*":
			star = q > 0
		}
	}
	if named {
		return allowed
	}
	return star
}

// serve answers a GET or HEAD for a file of the folder.
//
// The name: "/" and "/dir/" are index.html there; "/x" without an extension
// is x.html when no file x exists (pages without ".html" in their address).
//
// The coding, for a name N: a client that accepts br gets N.br when it
// exists, else one that accepts gzip gets N.gz, else N itself; when only
// N.gz exists it is sent with Content-Encoding: gzip regardless (every
// browser takes it), and when only N.br exists the answer is 406. A request
// for N.gz itself is answered with Content-Encoding: gzip and the type of N
// (the browser build asks for its data parts that way); one for N.br with
// Content-Encoding: br when the client accepts it. Byte ranges apply to
// answers without a content coding.
func (s *Server) serve(w http.ResponseWriter, r *http.Request) {
	h := w.Header()
	h.Set("X-Content-Type-Options", "nosniff")
	h.Set("Referrer-Policy", "no-referrer")
	if r.Method == http.MethodOptions && path.Base(r.URL.Path) == ReleaseFile && areaOf(r.URL.Path) == areaSite {
		// A page on another origin that sends If-None-Match itself asks first.
		h.Set("Access-Control-Allow-Origin", "*")
		h.Set("Access-Control-Allow-Methods", "GET, HEAD")
		h.Set("Access-Control-Allow-Headers", "If-None-Match")
		h.Set("Access-Control-Max-Age", "86400")
		w.WriteHeader(http.StatusNoContent)
		return
	}
	if r.Method != http.MethodGet && r.Method != http.MethodHead {
		h.Set("Allow", "GET, HEAD")
		h.Set("Cache-Control", "no-store")
		http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
		return
	}
	// Nothing here reads a query string, and the proxy in front may refuse
	// requests whose query carries a path or URL ("Block Common Exploits").
	// Dropping it means no redirect can ever hand one back.
	r.URL.RawQuery, r.URL.ForceQuery = "", false

	rest := strings.TrimPrefix(r.URL.Path, "/")
	if rest == "" || strings.HasSuffix(rest, "/") {
		rest += "index.html"
	}
	rel := cleanRel(rest)
	if rel == "" {
		notFound(w)
		return
	}
	if fi, err := s.root.Stat(rel); err == nil && fi.IsDir() {
		// The escaped path: a folder name holding "?" or "#" must not turn
		// into a query or a fragment.
		h.Set("Cache-Control", "no-store")
		http.Redirect(w, r, r.URL.EscapedPath()+"/", http.StatusMovedPermanently)
		return
	}
	names := []string{rel}
	if path.Ext(path.Base(rel)) == "" {
		names = append(names, rel+".html")
	}
	accept := r.Header.Get("Accept-Encoding")
	type candidate struct{ file, coding string }
	onlyBrotli := false
	for _, name := range names {
		var try []candidate
		base := path.Base(name)
		switch {
		case strings.HasSuffix(base, ".br"):
			if acceptsCoding(accept, "br") {
				try = append(try, candidate{name, "br"})
			} else {
				try = append(try, candidate{name, ""})
			}
		case strings.HasSuffix(base, ".gz"):
			try = append(try, candidate{name, "gzip"})
		default:
			if acceptsCoding(accept, "br") {
				try = append(try, candidate{name + ".br", "br"})
			}
			if acceptsCoding(accept, "gzip") {
				try = append(try, candidate{name + ".gz", "gzip"})
			}
			try = append(try, candidate{name, ""}, candidate{name + ".gz", "gzip"})
		}
		for _, c := range try {
			f, fi, err := openFile(s.root, c.file)
			if err != nil {
				continue
			}
			defer f.Close()
			typeName := c.file
			if c.coding != "" {
				typeName = strings.TrimSuffix(strings.TrimSuffix(c.file, ".br"), ".gz")
			}
			s.fileHeaders(h, typeName, etag(fi, c.coding), areaOf(r.URL.Path))
			h.Add("Vary", "Accept-Encoding")
			if c.coding != "" {
				h.Set("Content-Encoding", c.coding)
				r.Header.Del("Range")
				r.Header.Del("If-Range")
			}
			http.ServeContent(slowWriter(w), r, "", fi.ModTime(), f)
			return
		}
		if _, _, err := openFile(s.root, name+".br"); err == nil {
			onlyBrotli = true
		}
	}
	if onlyBrotli {
		h.Set("Cache-Control", "no-store")
		http.Error(w, "this file exists only compressed, in an encoding the client does not accept", http.StatusNotAcceptable)
		return
	}
	notFound(w)
}

// AccountPages are the pages of the optional accounts at the top of the web
// root; they get the stricter opener policy.
var AccountPages = map[string]bool{"account.html": true, "admin.html": true, "set-password.html": true, "connect.html": true}

// fileHeaders sets what a file answer carries besides its body; the
// policy and framing depend on the part of the web root (where).
func (s *Server) fileHeaders(h http.Header, typeName, tag string, where area) {
	base := path.Base(typeName)
	h.Set("Content-Type", contentType(typeName))
	h.Set("ETag", tag)
	switch where {
	case areaGame:
		h.Set("Content-Security-Policy", GameCSP)
		h.Set("X-Frame-Options", "SAMEORIGIN")
	case areaPlay:
		h.Set("Content-Security-Policy", PlayCSP)
		h.Set("X-Frame-Options", "DENY")
	default:
		h.Set("Content-Security-Policy", s.csp)
		h.Set("X-Frame-Options", "DENY")
	}
	if where == areaSite && AccountPages[base] {
		// A window that opens an account page keeps no hold on it, also
		// from the same origin: it cannot read what is typed there
		// (docs/services/accounts.md, "The Play page on the same host").
		h.Set("Cross-Origin-Opener-Policy", "noopener-allow-popups")
	} else {
		h.Set("Cross-Origin-Opener-Policy", "same-origin")
	}
	h.Set("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=(), usb=()")
	switch {
	case base == ReleaseFile && where == areaSite:
		// Asked by the game and the patchers from anywhere, and by browser
		// builds on other origins; always revalidated, and the ETag is
		// readable so an unchanged file costs a 304.
		h.Set("Access-Control-Allow-Origin", "*")
		h.Set("Access-Control-Expose-Headers", "ETag")
		h.Set("Cross-Origin-Resource-Policy", "cross-origin")
		h.Set("Cache-Control", "public, no-cache")
	case where == areaGame:
		// The game page's own files, loaded by the page itself, whose
		// origin is opaque (GameCSP): to it every file is cross-origin.
		// Nothing here is private.
		h.Set("Cross-Origin-Resource-Policy", "cross-origin")
		h.Set("Cache-Control", "public, no-cache")
	case hashedName.MatchString(base):
		h.Set("Cross-Origin-Resource-Policy", "same-origin")
		h.Set("Cache-Control", "public, max-age=31536000, immutable")
	default:
		h.Set("Cross-Origin-Resource-Policy", "same-origin")
		h.Set("Cache-Control", "public, no-cache")
	}
}
