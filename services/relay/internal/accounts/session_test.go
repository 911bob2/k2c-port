// SPDX-License-Identifier: AGPL-3.0-or-later

package accounts

import (
	"fmt"
	"strings"
	"testing"

	"k2c/relay/internal/config"
	"k2c/relay/internal/store"
)

// The session cookie as every answer that sets it writes it: Secure,
// HttpOnly, SameSite=Strict, this host only, sent with API requests only
// (never with a page or a file of /play/), and kept across browser restarts
// for as long as the session lasts.
func TestTheSessionCookieIsScoped(t *testing.T) {
	e := newEnv(t, func(c *config.Config) { c.PlayHost = "" })
	check := func(what string, r *resp) {
		t.Helper()
		value, line := r.cookie()
		if value == "" {
			t.Fatalf("%s: no session cookie in %q", what, r.Header.Values("Set-Cookie"))
		}
		if !strings.HasPrefix(line, "__Secure-k2c=") {
			t.Fatalf("%s: cookie name: %q", what, line)
		}
		attrs := map[string]bool{}
		lasts := false
		for _, part := range strings.Split(line, ";")[1:] {
			part = strings.TrimSpace(part)
			attrs[part] = true
			lasts = lasts || strings.HasPrefix(part, "Expires=") || (strings.HasPrefix(part, "Max-Age=") && part != "Max-Age=0")
		}
		for _, want := range []string{"Path=/api/v1/", "Secure", "HttpOnly", "SameSite=Strict"} {
			if !attrs[want] {
				t.Fatalf("%s: %q lacks %s", what, line, want)
			}
		}
		if !lasts {
			t.Fatalf("%s: %q ends with the browser", what, line)
		}
		for a := range attrs {
			if strings.HasPrefix(strings.ToLower(a), "domain") || (strings.HasPrefix(a, "Path=") && a != "Path=/api/v1/") {
				t.Fatalf("%s: %q has %s", what, line, a)
			}
		}
		if _, has := r.json()["key"]; has {
			t.Fatalf("%s: the answer still carries a page key: %s", what, r.body)
		}
	}
	r := e.register("kay", goodPassword, "")
	e.expect(r, 201, "register")
	check("register", r)
	r = e.signIn("kay", goodPassword, "")
	check("sign in", r)
	cookie, _ := r.cookie()
	r = e.do(req{method: "PUT", path: "/api/v1/password", cookie: cookie,
		body: map[string]string{"current": goodPassword, "new": "another long password"}})
	e.expect(r, 204, "password change")
	check("password change", r)
	renewed, _ := r.cookie()
	r = e.do(req{method: "DELETE", path: "/api/v1/session", cookie: renewed})
	e.expect(r, 204, "sign out")
	if _, line := r.cookie(); !strings.Contains(line, "Max-Age=0") || !strings.Contains(line, "Path=/api/v1/") {
		t.Fatalf("sign out does not clear the cookie on its path: %q", line)
	}
}

// The game the Play page runs is in a sandboxed frame with an opaque origin.
// Its requests are cross-site: a browser sends no SameSite=Strict cookie with
// them, and they carry Origin: null (a cors fetch) or no Origin (a no-cors
// one) with Sec-Fetch-Site: cross-site. Should a browser send the cookie
// anyway, every endpoint that takes it refuses the request.
func TestTheGameFrameCannotUseTheSession(t *testing.T) {
	e := newEnv(t, func(c *config.Config) { c.PlayHost = "" })
	admin := e.account("ada", store.RoleAdmin)
	e.account("ulf", store.RoleExternal)
	e.expect(putSave(e, req{cookie: admin}, saveArchive("a"), map[string]string{"If-None-Match": "*"}), 201, "a save")
	id := e.id("ulf")
	endpoints := []struct{ method, path string }{
		{"GET", "/api/v1/me"},
		{"GET", "/api/v1/sessions"},
		{"GET", "/api/v1/devices"},
		{"GET", "/api/v1/saves"},
		{"GET", "/api/v1/saves/current"},
		{"PUT", "/api/v1/saves/current"},
		{"DELETE", "/api/v1/session"},
		{"PUT", "/api/v1/password"},
		{"DELETE", "/api/v1/account"},
		{"POST", "/api/v1/link-codes"},
		{"DELETE", "/api/v1/saves/current"},
		{"POST", "/api/v1/register"},
		{"POST", "/api/v1/session"},
		{"GET", "/api/v1/admin/users"},
		{"POST", "/api/v1/admin/users"},
		{"GET", fmt.Sprintf("/api/v1/admin/users/%d", id)},
		{"POST", fmt.Sprintf("/api/v1/admin/users/%d/disable", id)},
		{"POST", fmt.Sprintf("/api/v1/admin/users/%d/reset", id)},
		{"PUT", fmt.Sprintf("/api/v1/admin/users/%d/role", id)},
		{"DELETE", fmt.Sprintf("/api/v1/admin/users/%d", id)},
		{"PUT", "/api/v1/admin/registration"},
	}
	cross := map[string]string{"Sec-Fetch-Site": "cross-site"}
	for _, ep := range endpoints {
		// A cors fetch of the frame: Origin: null.
		r := e.do(req{method: ep.method, path: ep.path, cookie: admin, origin: "null", headers: cross, body: map[string]any{}})
		if r.StatusCode != 403 || r.errCode() != "cross_origin" {
			t.Errorf("%s %s with Origin: null: %d %s", ep.method, ep.path, r.StatusCode, r.body)
		}
		// A no-cors one: no Origin, Sec-Fetch-Site: cross-site.
		r = e.do(req{method: ep.method, path: ep.path, cookie: admin, origin: "-", headers: cross, body: map[string]any{}})
		if r.StatusCode != 403 || r.errCode() != "cross_origin" {
			t.Errorf("%s %s cross-site without Origin: %d %s", ep.method, ep.path, r.StatusCode, r.body)
		}
	}
	// Nothing changed: the user is still there and enabled, the save too.
	r := e.do(req{path: fmt.Sprintf("/api/v1/admin/users/%d", id), cookie: admin})
	e.expect(r, 200, "the user")
	if u := r.json()["user"].(map[string]any); u["state"] != "active" || u["role"] != store.RoleExternal {
		t.Fatalf("the user was changed: %s", r.body)
	}
	e.expect(e.do(req{path: "/api/v1/saves/current", cookie: admin}), 200, "the save is still there")
	same := map[string]string{"Sec-Fetch-Site": "same-origin"}
	e.expect(e.do(req{path: "/api/v1/me", cookie: admin, headers: same}), 200, "the site's own pages still reach it")
}

// The cookie alone is the session: another tab, or the browser after a
// restart, is signed in still (the site's pages and the Play page alike).
// Signing in again to the same account ends the session the browser's
// cookie named before.
func TestTheSessionLastsAcrossTabs(t *testing.T) {
	e := newEnv(t)
	first := e.account("tab", store.RoleExternal)
	same := map[string]string{"Sec-Fetch-Site": "same-origin"}
	e.expect(e.do(req{path: "/api/v1/me", cookie: first, headers: same}), 200, "a new tab")
	e.expect(e.do(req{path: "/api/v1/saves", cookie: first, headers: same}), 200, "the Play page's sync")
	e.expect(e.do(req{method: "POST", path: "/api/v1/register", cookie: first,
		body: map[string]string{"name": "tab2", "password": goodPassword}}), 409, "register while signed in")
	r := e.do(req{method: "POST", path: "/api/v1/session", cookie: first,
		body: map[string]string{"name": "tab", "password": goodPassword}})
	e.expect(r, 200, "sign in again")
	second, _ := r.cookie()
	e.expect(e.do(req{path: "/api/v1/me", cookie: first}), 401, "the earlier session of this browser ended")
	e.expect(e.do(req{path: "/api/v1/me", cookie: second}), 200, "the new one works")
}

// The Play page on the site's host syncs with the session; only a Play page
// on a Play host of its own links a saves-only token.
func TestOnlyAPlayHostLinksAToken(t *testing.T) {
	same := newEnv(t, func(c *config.Config) { c.PlayHost = "" })
	cookie := same.account("sam", store.RoleExternal)
	if v := same.do(req{path: "/api/v1/config"}).json()["play_link"]; v != false {
		t.Fatalf("config play_link on the same host: %v", v)
	}
	r := same.do(req{method: "POST", path: "/api/v1/play-link", cookie: cookie})
	if r.StatusCode != 409 || r.errCode() != "same_host" {
		t.Fatalf("play-link on the same host: %d %s", r.StatusCode, r.body)
	}
	apart := newEnv(t)
	cookie = apart.account("pat", store.RoleExternal)
	if v := apart.do(req{path: "/api/v1/config"}).json()["play_link"]; v != true {
		t.Fatalf("config play_link with a Play host: %v", v)
	}
	apart.expect(apart.do(req{method: "POST", path: "/api/v1/play-link", cookie: cookie}), 201, "play-link with a Play host")
}

func TestAPIAnswersKeepNoOpener(t *testing.T) {
	e := newEnv(t)
	r := e.do(req{path: "/api/v1/config"})
	if got := r.Header.Get("Cross-Origin-Opener-Policy"); got != "noopener-allow-popups" {
		t.Fatalf("COOP of an API answer: %q", got)
	}
}

// An admin never chooses a password: Create and Reset answer a one-time
// link, and a password in the request is refused. A visitor who registers
// picks their own password at once.
func TestAdminsHandOutLinksVisitorsPickPasswords(t *testing.T) {
	e := newEnv(t)
	admin := e.account("ari", store.RoleAdmin)
	r := e.do(req{method: "POST", path: "/api/v1/admin/users", cookie: admin,
		body: map[string]string{"name": "neo", "role": store.RoleExternal, "password": goodPassword}})
	e.expect(r, 400, "create with a password")
	r = e.do(req{method: "POST", path: "/api/v1/admin/users", cookie: admin, body: map[string]string{"name": "neo"}})
	e.expect(r, 201, "create")
	if link, _ := r.json()["link"].(string); !strings.Contains(link, "/set-password.html#") {
		t.Fatalf("create answers no one-time link: %s", r.body)
	}
	e.expect(e.signIn("neo", goodPassword, ""), 401, "no password before the link is used")
	r = e.do(req{method: "POST", path: fmt.Sprintf("/api/v1/admin/users/%d/reset", e.id("neo")), cookie: admin})
	e.expect(r, 201, "reset")
	if link, _ := r.json()["link"].(string); !strings.Contains(link, "/set-password.html#") {
		t.Fatalf("reset answers no one-time link: %s", r.body)
	}
	e.expect(e.register("vis", goodPassword, ""), 201, "a visitor registers with their own password")
	e.expect(e.signIn("vis", goodPassword, ""), 200, "and signs in with it")
}
