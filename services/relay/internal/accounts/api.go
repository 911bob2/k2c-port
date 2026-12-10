// SPDX-License-Identifier: AGPL-3.0-or-later

package accounts

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"mime"
	"net/http"
	"strings"
	"time"
	"unicode/utf8"

	"k2c/relay/internal/store"
)

// access says who may call an endpoint.
type access int

const (
	public        access = iota // anyone, also the game (no Origin needed); on the Play host too
	publicBrowser               // anyone, from the site's own pages (Origin required); not on the Play host
	signedIn                    // a session cookie, or a device token (the game, the Play page)
	deviceOnly                  // a device token
	sessionOnly                 // a session cookie (the site's pages); not on the Play host
	adminOnly                   // a session cookie of an admin; not on the Play host
)

// who is the caller of an authenticated request.
type who struct {
	acc  store.Account
	sess *store.Session // nil for a device
	dev  *store.Device  // nil for a browser session
}

// label names the caller for a save revision and for logs.
func (w *who) label() string {
	if w.dev != nil {
		return "device: " + w.dev.Name
	}
	if w.sess != nil {
		return "browser: " + w.sess.Label
	}
	return ""
}

type whoKey struct{}

func caller(r *http.Request) *who {
	w, _ := r.Context().Value(whoKey{}).(*who)
	return w
}

// apiError is the JSON body of every error answer.
type apiError struct {
	Error   string `json:"error"`
	Message string `json:"message"`
	Current any    `json:"current,omitempty"`
}

func writeJSON(w http.ResponseWriter, status int, v any) {
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(v)
}

func fail(w http.ResponseWriter, status int, code, message string) {
	writeJSON(w, status, apiError{Error: code, Message: message})
}

// Handler is /api/ of the listener: every endpoint, the Host check, the
// security headers and the 404 of unknown paths.
func (s *Server) Handler() http.Handler {
	mux := http.NewServeMux()
	s.routes(mux)
	mux.HandleFunc("/api/", func(w http.ResponseWriter, r *http.Request) {
		fail(w, http.StatusNotFound, "not_found", "no such endpoint")
	})
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		h := w.Header()
		h.Set("Cache-Control", "no-store")
		h.Set("X-Content-Type-Options", "nosniff")
		h.Set("Referrer-Policy", "no-referrer")
		h.Set("Cross-Origin-Resource-Policy", "same-origin")
		h.Set("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")
		h.Set("X-Frame-Options", "DENY")
		// An answer opened in a window keeps no tie to the page that opened it.
		h.Set("Cross-Origin-Opener-Policy", "noopener-allow-popups")
		if s.https {
			h.Set("Strict-Transport-Security", "max-age=31536000")
		}
		// The API answers on the site's host and the Play host only: a
		// DNS-rebinding page names its own host.
		if !s.hostMatches(r.Host) && !s.onPlayHost(r) {
			fail(w, http.StatusMisdirectedRequest, "wrong_host", "this server does not answer for that host name")
			return
		}
		// Nothing here reads a query string.
		r.URL.RawQuery, r.URL.ForceQuery = "", false
		mux.ServeHTTP(w, r)
	})
}

func (s *Server) routes(mux *http.ServeMux) {
	const v = "/api/v1"
	mux.HandleFunc("GET "+v+"/config", s.api(public, s.config))
	mux.HandleFunc("POST "+v+"/register", s.api(publicBrowser, s.register))
	mux.HandleFunc("POST "+v+"/session", s.api(publicBrowser, s.signIn))
	mux.HandleFunc("DELETE "+v+"/session", s.api(sessionOnly, s.signOut))
	mux.HandleFunc("POST "+v+"/links/check", s.api(publicBrowser, s.linkCheck))
	mux.HandleFunc("POST "+v+"/links/redeem", s.api(publicBrowser, s.linkRedeem))
	mux.HandleFunc("POST "+v+"/devices/link", s.api(public, s.deviceLink))
	mux.HandleFunc("DELETE "+v+"/device", s.api(deviceOnly, s.unlinkSelf))

	mux.HandleFunc("GET "+v+"/me", s.api(signedIn, s.me))
	mux.HandleFunc("PUT "+v+"/password", s.api(sessionOnly, s.changePassword))
	mux.HandleFunc("DELETE "+v+"/account", s.api(sessionOnly, s.deleteOwnAccount))
	mux.HandleFunc("GET "+v+"/sessions", s.api(sessionOnly, s.listSessions))
	mux.HandleFunc("DELETE "+v+"/sessions/{id}", s.api(sessionOnly, s.endSession))
	mux.HandleFunc("GET "+v+"/devices", s.api(sessionOnly, s.listDevices))
	mux.HandleFunc("DELETE "+v+"/devices/{id}", s.api(sessionOnly, s.endDevice))
	mux.HandleFunc("POST "+v+"/link-codes", s.api(sessionOnly, s.newLinkCode))
	mux.HandleFunc("DELETE "+v+"/link-codes", s.api(sessionOnly, s.cancelLinkCode))
	mux.HandleFunc("POST "+v+"/play-link", s.api(sessionOnly, s.playLink))

	mux.HandleFunc("GET "+v+"/saves", s.api(signedIn, s.listSaves))
	mux.HandleFunc("GET "+v+"/saves/current", s.api(signedIn, s.getSave))
	mux.HandleFunc("PUT "+v+"/saves/current", s.api(signedIn, s.putSave, "application/octet-stream"))
	mux.HandleFunc("DELETE "+v+"/saves/current", s.api(sessionOnly, s.deleteSaves)) // not a device: it ends every revision
	mux.HandleFunc("GET "+v+"/saves/revisions/{rev}", s.api(signedIn, s.getSave))
	mux.HandleFunc("POST "+v+"/saves/revisions/{rev}/restore", s.api(signedIn, s.restoreSave))

	mux.HandleFunc("GET "+v+"/admin/users", s.api(adminOnly, s.adminList))
	mux.HandleFunc("POST "+v+"/admin/users", s.api(adminOnly, s.adminCreate))
	mux.HandleFunc("GET "+v+"/admin/users/{id}", s.api(adminOnly, s.adminDetails))
	mux.HandleFunc("DELETE "+v+"/admin/users/{id}", s.api(adminOnly, s.adminDelete))
	mux.HandleFunc("POST "+v+"/admin/users/{id}/reset", s.api(adminOnly, s.adminReset))
	mux.HandleFunc("POST "+v+"/admin/users/{id}/disable", s.api(adminOnly, s.adminDisable(true)))
	mux.HandleFunc("POST "+v+"/admin/users/{id}/enable", s.api(adminOnly, s.adminDisable(false)))
	mux.HandleFunc("PUT "+v+"/admin/users/{id}/role", s.api(adminOnly, s.adminRole))
	mux.HandleFunc("POST "+v+"/admin/users/{id}/sign-out", s.api(adminOnly, s.adminSignOut))
	mux.HandleFunc("PUT "+v+"/admin/registration", s.api(adminOnly, s.adminRegistration))
}

// api wraps an endpoint with what every API request goes through: deadlines,
// where it may be asked from, the cross-site checks for requests that change
// something, and authentication.
//
// bodyTypes are the content types the endpoint takes for a request that
// changes something; for those requests one of them is required, even with
// an empty body, because a cross-site form or a "simple" fetch cannot send
// them without a CORS preflight, which this server never answers.
func (s *Server) api(acc access, h http.HandlerFunc, bodyTypes ...string) http.HandlerFunc {
	if len(bodyTypes) == 0 {
		bodyTypes = []string{"application/json"}
	}
	return func(w http.ResponseWriter, r *http.Request) {
		rc := http.NewResponseController(w)
		_ = rc.SetReadDeadline(time.Now().Add(2 * time.Minute))
		_ = rc.SetWriteDeadline(time.Now().Add(2 * time.Minute))
		play := s.onPlayHost(r)
		bearer := r.Header.Get("Authorization") != ""
		// On the Play host only what a saves token needs: a browser file runs
		// with that origin's rights and gets nothing else.
		if play && (acc == publicBrowser || acc == sessionOnly || acc == adminOnly || (acc == signedIn && !bearer)) {
			fail(w, http.StatusNotFound, "not_found", "no such endpoint on the Play host")
			return
		}
		changes := r.Method != http.MethodGet && r.Method != http.MethodHead
		// A browser page, or the session cookie: what the site's own pages
		// send. The game the Play page runs sits in a sandboxed frame with an
		// opaque origin: its requests are cross-site (no cookie with
		// SameSite=Strict), with Origin: null and Sec-Fetch-Site: cross-site,
		// and are refused here even should a browser send the cookie.
		browser := acc == publicBrowser || ((acc == signedIn || acc >= sessionOnly) && !bearer)
		if changes || browser {
			// The Origin, when sent, must be the host's own: the site's on
			// the site's host, the Play page's on the Play host.
			origin := r.Header.Get("Origin")
			own := s.cfg.Origin
			if play {
				own = s.playOrigin
			}
			ok := origin == "" || origin == own
			if site := r.Header.Get("Sec-Fetch-Site"); site != "" && site != "same-origin" {
				ok = false
			}
			if !ok {
				fail(w, http.StatusForbidden, "cross_origin", "requests must come from the site itself")
				return
			}
		}
		if changes {
			// A browser page, or a cookie: the Origin is required.
			if browser && r.Header.Get("Origin") == "" {
				fail(w, http.StatusForbidden, "origin_required", "the request has no Origin header")
				return
			}
			mt, _, err := mime.ParseMediaType(r.Header.Get("Content-Type"))
			typeOK := false
			for _, t := range bodyTypes {
				typeOK = typeOK || (err == nil && mt == t)
			}
			if !typeOK {
				fail(w, http.StatusUnsupportedMediaType, "unsupported_media_type",
					"the request must be sent as "+strings.Join(bodyTypes, " or "))
				return
			}
		}
		if acc >= signedIn {
			c, status, code, msg := s.authenticate(w, r, acc)
			if c == nil {
				fail(w, status, code, msg)
				return
			}
			if acc == adminOnly && c.acc.Role != store.RoleAdmin {
				fail(w, http.StatusForbidden, "admin_only", "only an admin can do this")
				return
			}
			r = r.WithContext(context.WithValue(r.Context(), whoKey{}, c))
		}
		h(w, r)
	}
}

// authenticate finds the caller: a device token in Authorization (the game,
// a Play page on a Play host), or else the session cookie (the site's pages,
// the Play page on the site's host). It renews the cookie when the session's
// lifetime moved on.
func (s *Server) authenticate(w http.ResponseWriter, r *http.Request, acc access) (*who, int, string, string) {
	if auth := r.Header.Get("Authorization"); auth != "" {
		if acc == sessionOnly || acc == adminOnly {
			return nil, http.StatusForbidden, "device_not_allowed", "a linked game or Play page cannot do this; use the site"
		}
		token, ok := strings.CutPrefix(auth, "Bearer ")
		hash := tokenHash(strings.TrimSpace(token))
		if !ok || hash == nil {
			return nil, http.StatusUnauthorized, "unauthorized", "the device token is malformed"
		}
		dev, a, err := s.store.DeviceByHash(r.Context(), hash)
		if err != nil {
			if !errors.Is(err, store.ErrNotFound) {
				s.log.Error("store_failed", "error", err.Error())
				return nil, http.StatusServiceUnavailable, "unavailable", "try again later"
			}
			return nil, http.StatusUnauthorized, "unauthorized", "this device is not linked (any more)"
		}
		return &who{acc: a, dev: &dev}, 0, "", ""
	}
	if acc == deviceOnly {
		return nil, http.StatusUnauthorized, "unauthorized", "send this device's token"
	}
	c, err := r.Cookie(CookieName)
	if err != nil {
		return nil, http.StatusUnauthorized, "unauthorized", "sign in first"
	}
	hash := tokenHash(c.Value)
	if hash == nil {
		return nil, http.StatusUnauthorized, "unauthorized", "sign in first"
	}
	sess, a, refreshed, err := s.store.SessionByHash(r.Context(), hash)
	if err != nil {
		if !errors.Is(err, store.ErrNotFound) {
			s.log.Error("store_failed", "error", err.Error())
			return nil, http.StatusServiceUnavailable, "unavailable", "try again later"
		}
		clearSessionCookie(w)
		return nil, http.StatusUnauthorized, "unauthorized", "the session has ended; sign in again"
	}
	if refreshed {
		s.setSessionCookie(w, c.Value, sess.Expires)
	}
	return &who{acc: a, sess: &sess}, 0, "", ""
}

// signedInAlready reports whether the request carries a live session cookie.
func (s *Server) signedInAlready(r *http.Request) bool {
	c, err := r.Cookie(CookieName)
	if err != nil {
		return false
	}
	hash := tokenHash(c.Value)
	if hash == nil {
		return false
	}
	_, _, _, err = s.store.SessionByHash(r.Context(), hash)
	return err == nil
}

// endEarlierSession ends the session this browser's cookie still names when
// it belongs to the account now signing in: the new cookie replaces it, and
// the old session would only linger on the account's session list.
func (s *Server) endEarlierSession(r *http.Request, accountID int64) {
	c, err := r.Cookie(CookieName)
	if err != nil {
		return
	}
	hash := tokenHash(c.Value)
	if hash == nil {
		return
	}
	sess, a, _, err := s.store.SessionByHash(r.Context(), hash)
	if err == nil && a.ID == accountID {
		_ = s.store.EndSession(r.Context(), accountID, sess.ID)
	}
}

// readJSON decodes a request body of at most limit bytes into dst: valid
// UTF-8, one JSON value, no unknown fields. An empty body is allowed when
// empty is true (dst is left as it is).
func readJSON(w http.ResponseWriter, r *http.Request, dst any, limit int64, empty bool) bool {
	body, err := io.ReadAll(http.MaxBytesReader(w, r.Body, limit))
	if err != nil {
		var mbe *http.MaxBytesError
		if errors.As(err, &mbe) {
			fail(w, http.StatusRequestEntityTooLarge, "too_large", "the request body is too large")
		} else {
			fail(w, http.StatusBadRequest, "bad_request", "the request body could not be read")
		}
		return false
	}
	if len(bytes.TrimSpace(body)) == 0 {
		if empty {
			return true
		}
		fail(w, http.StatusBadRequest, "bad_request", "the request needs a JSON body")
		return false
	}
	if !utf8.Valid(body) {
		fail(w, http.StatusBadRequest, "bad_request", "the request body is not valid UTF-8")
		return false
	}
	dec := json.NewDecoder(bytes.NewReader(body))
	dec.DisallowUnknownFields()
	if err := dec.Decode(dst); err != nil {
		fail(w, http.StatusBadRequest, "bad_request", "the request body is not the expected JSON")
		return false
	}
	if _, err := dec.Token(); err != io.EOF {
		fail(w, http.StatusBadRequest, "bad_request", "the request body has data after the JSON value")
		return false
	}
	return true
}
