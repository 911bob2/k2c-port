// SPDX-License-Identifier: AGPL-3.0-or-later

package accounts

import (
	"context"
	"fmt"
	"strings"
	"sync"
	"testing"
	"time"

	"k2c/relay/internal/config"
	"k2c/relay/internal/store"
)

func TestConfigSaysWhatTheServerOffers(t *testing.T) {
	e := newEnv(t)
	for _, host := range []string{"", playHost} {
		r := e.do(req{path: "/api/v1/config", host: host})
		e.expect(r, 200, "config on "+host)
		m := r.json()
		if m["accounts"] != true || m["registration"] != "open" || m["registration_pinned"] != false || m["password_min"] != 15.0 ||
			m["play"] != true {
			t.Fatalf("%s", r.body)
		}
	}
	if r := e.do(req{path: "/api/v1/config", host: "evil.example"}); r.StatusCode != 421 {
		t.Fatalf("another host name: %d", r.StatusCode)
	}
	if r := e.do(req{path: "/api/v1/nothing"}); r.StatusCode != 404 || r.errCode() != "not_found" {
		t.Fatalf("%d %s", r.StatusCode, r.body)
	}
}

func TestRegistration(t *testing.T) {
	e := newEnv(t)
	r := e.register("Ada", goodPassword, "")
	e.expect(r, 201, "register")
	cookie, line := r.cookie()
	if cookie == "" || !strings.Contains(line, "HttpOnly") || !strings.Contains(line, "Secure") ||
		!strings.Contains(line, "SameSite=Strict") || !strings.Contains(line, "Path=/") || strings.Contains(line, "Domain") {
		t.Fatalf("cookie %q", line)
	}
	if m := r.json(); m["role"] != store.RoleExternal || m["account"] != "Ada" {
		t.Fatalf("%s", r.body)
	}
	me := e.do(req{path: "/api/v1/me", cookie: cookie})
	e.expect(me, 200, "me")
	if me.json()["role"] != "external-user" || me.json()["auth"] != "session" {
		t.Fatalf("%s", me.body)
	}
	// Signed in: no second account from this browser.
	r = e.do(req{method: "POST", path: "/api/v1/register", cookie: cookie, body: map[string]string{"name": "ada2", "password": goodPassword}})
	if r.StatusCode != 409 || r.errCode() != "signed_in" {
		t.Fatalf("register while signed in: %d %s", r.StatusCode, r.body)
	}
	// Taken names (any case), bad names and weak passwords.
	for name, want := range map[string]string{"ADA": "name_taken", "-x": "bad_name", "": "bad_name", "a b": "bad_name",
		strings.Repeat("a", 33): "bad_name"} {
		if r := e.register(name, goodPassword, "203.0.113.1"); r.errCode() != want {
			t.Errorf("%q: %d %s", name, r.StatusCode, r.body)
		}
	}
	for _, pw := range []string{"short", "fourteen chars", strings.Repeat("x", 129), "fifteen chars\x01!!"} {
		if r := e.register("bob", pw, "203.0.113.2"); r.errCode() != "password_rejected" {
			t.Errorf("password %q: %d %s", pw, r.StatusCode, r.body)
		}
	}
	// A visitor never registers an admin: the request has no role, and one sent is refused.
	r = e.do(req{method: "POST", path: "/api/v1/register", addr: "203.0.113.3",
		body: map[string]string{"name": "eve", "password": goodPassword, "role": "admin"}})
	if r.StatusCode != 400 {
		t.Fatalf("a role in the registration: %d %s", r.StatusCode, r.body)
	}
	// Registration needs the site's own page.
	r = e.do(req{method: "POST", path: "/api/v1/register", origin: "-", addr: "203.0.113.4",
		body: map[string]string{"name": "eve", "password": goodPassword}})
	if r.errCode() != "origin_required" {
		t.Fatalf("%d %s", r.StatusCode, r.body)
	}
	// Not on the Play host.
	r = e.do(req{method: "POST", path: "/api/v1/register", host: playHost, addr: "203.0.113.5",
		body: map[string]string{"name": "eve", "password": goodPassword}})
	if r.StatusCode != 404 {
		t.Fatalf("registration on the Play host: %d %s", r.StatusCode, r.body)
	}
}

func TestRegistrationIsThrottled(t *testing.T) {
	e := newEnv(t)
	for i := range 5 {
		e.expect(e.register(fmt.Sprintf("user%d", i), goodPassword, "192.0.2.9"), 201, "register")
	}
	if r := e.register("user5", goodPassword, "192.0.2.9"); r.StatusCode != 429 || r.Header.Get("Retry-After") == "" {
		t.Fatalf("sixth registration from one address: %d %s", r.StatusCode, r.body)
	}
	// A taken name counts too (no free probing of names).
	if r := e.register("user0", goodPassword, "192.0.2.10"); r.errCode() != "name_taken" {
		t.Fatalf("%s", r.body)
	}
	// 60 an hour for the whole server, whatever the address.
	n := 0
	for i := range 80 {
		r := e.register(fmt.Sprintf("many%d", i), goodPassword, fmt.Sprintf("198.18.%d.1", i))
		if r.StatusCode == 201 {
			n++
		}
	}
	if n != 60-5-1 {
		t.Fatalf("registrations accepted across addresses: %d", n)
	}
}

func TestRegistrationClosedAndFull(t *testing.T) {
	e := newEnv(t, func(c *configT) { c.MaxAccounts = 2 })
	e.expect(e.register("one", goodPassword, "192.0.2.1"), 201, "one")
	e.expect(e.register("two", goodPassword, "192.0.2.2"), 201, "two")
	if r := e.register("three", goodPassword, "192.0.2.3"); r.StatusCode != 503 || r.errCode() != "server_full" {
		t.Fatalf("past the most accounts: %d %s", r.StatusCode, r.body)
	}
	if err := e.st.SetRegistration(context.Background(), "closed"); err != nil {
		t.Fatal(err)
	}
	if r := e.register("four", goodPassword, "192.0.2.4"); r.StatusCode != 403 || r.errCode() != "registration_closed" {
		t.Fatalf("closed: %d %s", r.StatusCode, r.body)
	}
	if r := e.do(req{path: "/api/v1/config"}); r.json()["registration"] != "closed" {
		t.Fatalf("%s", r.body)
	}

	pinned := newEnv(t, func(c *configT) { c.Registration = "closed" })
	if r := pinned.register("x", goodPassword, ""); r.errCode() != "registration_closed" {
		t.Fatalf("pinned closed: %s", r.body)
	}
	if r := pinned.do(req{path: "/api/v1/config"}); r.json()["registration"] != "closed" || r.json()["registration_pinned"] != true {
		t.Fatalf("%s", r.body)
	}
}

func TestSignIn(t *testing.T) {
	e := newEnv(t)
	e.expect(e.register("kim", goodPassword, ""), 201, "register")
	r := e.signIn("KIM", goodPassword, "")
	e.expect(r, 200, "sign in, other case")
	cookie, _ := r.cookie()
	if cookie == "" {
		t.Fatal("no cookie")
	}
	for _, bad := range []struct{ name, pw string }{{"kim", "wrong password, long enough"}, {"nobody", goodPassword}} {
		if r := e.signIn(bad.name, bad.pw, "198.51.100.20"); r.StatusCode != 401 || r.errCode() != "sign_in_failed" ||
			!strings.Contains(r.json()["message"].(string), "name or the password") {
			t.Fatalf("%v: %d %s", bad, r.StatusCode, r.body)
		}
	}
	// Signed out: the cookie stops working.
	e.expect(e.do(req{method: "DELETE", path: "/api/v1/session", cookie: cookie}), 204, "sign out")
	e.expect(e.do(req{path: "/api/v1/me", cookie: cookie}), 401, "after sign-out")
	// No password is ever logged.
	if strings.Contains(e.logs.String(), goodPassword) || strings.Contains(e.logs.String(), "wrong password") {
		t.Fatal("a password reached the log")
	}
}

func TestSignInLockout(t *testing.T) {
	e := newEnv(t)
	e.expect(e.register("lou", goodPassword, "192.0.2.50"), 201, "register")
	// Five failures from one address lock that address out of this name.
	for range 5 {
		if r := e.signIn("lou", "not the password at all", "203.0.113.50"); r.StatusCode != 401 {
			t.Fatalf("%d", r.StatusCode)
		}
	}
	if r := e.signIn("lou", goodPassword, "203.0.113.50"); r.StatusCode != 429 {
		t.Fatalf("sixth try, right password: %d", r.StatusCode)
	}
	// Another address may still sign in, until the name has 30 failures in an hour.
	e.expect(e.signIn("lou", goodPassword, "203.0.113.51"), 200, "another address")
	for i := range 25 {
		e.signIn("lou", "not the password at all", fmt.Sprintf("198.19.%d.1", i))
	}
	if r := e.signIn("lou", goodPassword, "203.0.113.52"); r.StatusCode != 429 {
		t.Fatalf("the name is locked after 30 failures: %d", r.StatusCode)
	}
	// Successes spend nothing.
	e.expect(e.register("max", goodPassword, "192.0.2.51"), 201, "register")
	for range 10 {
		e.expect(e.signIn("max", goodPassword, "203.0.113.60"), 200, "repeated good sign-in")
	}
}

func TestSignInBurstChecksNoMoreThanAllowed(t *testing.T) {
	e := newEnv(t)
	e.expect(e.register("ned", goodPassword, "192.0.2.70"), 201, "register")
	var wg sync.WaitGroup
	var mu sync.Mutex
	codes := map[int]int{}
	for range 20 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			r := e.signIn("ned", "a wrong password, long enough", "203.0.113.70")
			mu.Lock()
			codes[r.StatusCode]++
			mu.Unlock()
		}()
	}
	wg.Wait()
	if codes[401] != 5 || codes[429] != 15 {
		t.Fatalf("a burst of 20 wrong passwords: %v", codes)
	}
}

func TestRequestsThatChangeSomethingMustBeSameOrigin(t *testing.T) {
	e := newEnv(t)
	cookie := e.account("oli", store.RoleExternal)
	body := map[string]string{"current": goodPassword, "new": goodPassword + "!"}
	cases := []struct {
		name string
		q    req
		code string
	}{
		{"no origin with a cookie", req{origin: "-"}, "origin_required"},
		{"another origin", req{origin: "https://evil.example"}, "cross_origin"},
		{"the Play page's origin on the site", req{origin: playOrigin}, "cross_origin"},
		{"cross-site fetch", req{headers: map[string]string{"Sec-Fetch-Site": "cross-site"}}, "cross_origin"},
		{"same-site fetch", req{headers: map[string]string{"Sec-Fetch-Site": "same-site"}}, "cross_origin"},
		{"a form post", req{ctype: "application/x-www-form-urlencoded"}, "unsupported_media_type"},
		{"text/plain", req{ctype: "text/plain"}, "unsupported_media_type"},
		{"no content type", req{ctype: "-"}, "unsupported_media_type"},
	}
	for _, c := range cases {
		q := c.q
		q.method, q.path, q.cookie, q.body = "PUT", "/api/v1/password", cookie, body
		if r := e.do(q); r.errCode() != c.code {
			t.Errorf("%s: %d %s", c.name, r.StatusCode, r.body)
		}
	}
	// A sign-in from another site is refused too (no sign-in CSRF).
	r := e.do(req{method: "POST", path: "/api/v1/session", origin: "https://evil.example",
		body: map[string]string{"name": "oli", "password": goodPassword}})
	if r.errCode() != "cross_origin" {
		t.Fatalf("%s", r.body)
	}
	// Reading needs no Origin.
	e.expect(e.do(req{path: "/api/v1/me", cookie: cookie}), 200, "a GET")
}

func TestBodies(t *testing.T) {
	e := newEnv(t)
	for name, body := range map[string]string{
		"unknown field": `{"name":"a","password":"b","x":1}`, "two values": `{"name":"a","password":"b"} {}`,
		"not JSON": `name=a`, "empty": ``, "not UTF-8": "{\"name\":\"\xff\",\"password\":\"b\"}",
	} {
		if r := e.do(req{method: "POST", path: "/api/v1/session", body: body}); r.StatusCode != 400 {
			t.Errorf("%s: %d %s", name, r.StatusCode, r.body)
		}
	}
	big := `{"name":"` + strings.Repeat("a", 5000) + `","password":"b"}`
	if r := e.do(req{method: "POST", path: "/api/v1/session", body: big}); r.StatusCode != 413 {
		t.Fatalf("a large body: %d", r.StatusCode)
	}
}

func TestSessionsAreListedAndEnded(t *testing.T) {
	e := newEnv(t)
	first := e.account("pia", store.RoleExternal)
	r := e.do(req{method: "POST", path: "/api/v1/session", body: map[string]string{"name": "pia", "password": goodPassword},
		headers: map[string]string{"User-Agent": "Mozilla/5.0 (Windows NT 10.0) Chrome/130 Safari/537"}})
	second, _ := r.cookie()
	r = e.do(req{path: "/api/v1/sessions", cookie: second})
	e.expect(r, 200, "list")
	list := r.json()["sessions"].([]any)
	if len(list) != 2 {
		t.Fatalf("%s", r.body)
	}
	var otherID float64
	for _, x := range list {
		m := x.(map[string]any)
		if m["current"] == true && m["label"] != "Chrome on Windows" {
			t.Fatalf("label %v", m)
		}
		if _, has := m["address"]; has {
			t.Fatal("a session row carries an address")
		}
		if m["current"] != true {
			otherID = m["id"].(float64)
		}
	}
	e.expect(e.do(req{method: "DELETE", path: fmt.Sprintf("/api/v1/sessions/%d", int(otherID)), cookie: second}), 204, "end the other")
	e.expect(e.do(req{path: "/api/v1/me", cookie: first}), 401, "ended session")
	// Another account's session cannot be ended.
	third := e.account("quin", store.RoleExternal)
	r = e.do(req{path: "/api/v1/sessions", cookie: third})
	id := r.json()["sessions"].([]any)[0].(map[string]any)["id"].(float64)
	e.expect(e.do(req{method: "DELETE", path: fmt.Sprintf("/api/v1/sessions/%d", int(id)), cookie: second}), 404, "foreign session")
	e.expect(e.do(req{path: "/api/v1/me", cookie: third}), 200, "still signed in")
}

func TestSessionLifetime(t *testing.T) {
	e := newEnv(t)
	cookie := e.account("ray", store.RoleExternal)
	e.clock.add(29 * 24 * time.Hour)
	e.expect(e.do(req{path: "/api/v1/me", cookie: cookie}), 200, "29 days later")
	e.clock.add(29 * 24 * time.Hour)
	e.expect(e.do(req{path: "/api/v1/me", cookie: cookie}), 200, "used again within 30 days")
	e.clock.add(31 * 24 * time.Hour)
	if r := e.do(req{path: "/api/v1/me", cookie: cookie}); r.StatusCode != 401 {
		t.Fatalf("31 days idle: %d", r.StatusCode)
	} else if c, line := r.cookie(); c != "" || !strings.Contains(line, "Max-Age=0") {
		t.Fatalf("the ended cookie is not cleared: %q", line)
	}
}

func TestPasswordChange(t *testing.T) {
	e := newEnv(t)
	a := e.account("sal", store.RoleExternal)
	b, _ := e.signIn("sal", goodPassword, "").cookie()
	dev := e.device(a, "Phone")
	r := e.do(req{method: "PUT", path: "/api/v1/password", cookie: a, body: map[string]string{"current": "wrong wrong wrong!", "new": "another long password"}})
	if r.errCode() != "wrong_password" {
		t.Fatalf("%s", r.body)
	}
	r = e.do(req{method: "PUT", path: "/api/v1/password", cookie: a, body: map[string]string{"current": goodPassword, "new": "short"}})
	if r.errCode() != "password_rejected" {
		t.Fatalf("%s", r.body)
	}
	r = e.do(req{method: "PUT", path: "/api/v1/password", cookie: a, body: map[string]string{"current": goodPassword, "new": "another long password"}})
	e.expect(r, 204, "change")
	renewed, _ := r.cookie()
	if renewed == "" || renewed == a {
		t.Fatal("the session kept its old token")
	}
	e.expect(e.do(req{path: "/api/v1/me", cookie: a}), 401, "the old token")
	e.expect(e.do(req{path: "/api/v1/me", cookie: renewed}), 200, "the new token")
	e.expect(e.do(req{path: "/api/v1/me", cookie: b}), 401, "the other session")
	e.expect(e.do(req{path: "/api/v1/me", bearer: dev}), 401, "the linked device")
	e.expect(e.signIn("sal", "another long password", ""), 200, "the new password")
}

func TestLinkCodesAndDevices(t *testing.T) {
	e := newEnv(t)
	cookie := e.account("tom", store.RoleExternal)
	r := e.do(req{method: "POST", path: "/api/v1/link-codes", cookie: cookie})
	e.expect(r, 201, "code")
	code := r.json()["code"].(string)
	if len(code) != 9 || code[4] != '-' {
		t.Fatalf("code %q", code)
	}
	// The game redeems it without an Origin; written in lower case without the dash.
	r = e.do(req{method: "POST", path: "/api/v1/devices/link", origin: "-",
		body: map[string]string{"code": strings.ToLower(strings.ReplaceAll(code, "-", "")), "device_name": "Pixel 8‮"}})
	e.expect(r, 200, "redeem")
	token := r.json()["token"].(string)
	if r.json()["device"].(map[string]any)["name"] != "Pixel 8" {
		t.Fatalf("device name not cleaned: %s", r.body)
	}
	// One use.
	r = e.do(req{method: "POST", path: "/api/v1/devices/link", origin: "-", body: map[string]string{"code": code}})
	if r.errCode() != "invalid_code" {
		t.Fatalf("%s", r.body)
	}
	// The token reads the account and its saves, and nothing of the site's.
	r = e.do(req{path: "/api/v1/me", bearer: token})
	e.expect(r, 200, "me as a device")
	if r.json()["auth"] != "device" {
		t.Fatalf("%s", r.body)
	}
	e.expect(e.do(req{path: "/api/v1/saves", bearer: token}), 200, "saves as a device")
	for _, path := range []string{"/api/v1/sessions", "/api/v1/devices", "/api/v1/admin/users"} {
		if r := e.do(req{path: path, bearer: token}); r.StatusCode != 403 {
			t.Errorf("%s with a device token: %d", path, r.StatusCode)
		}
	}
	if r := e.do(req{method: "DELETE", path: "/api/v1/saves/current", bearer: token, origin: "-",
		headers: map[string]string{"If-Match": `"1"`}}); r.StatusCode != 403 {
		t.Fatalf("a device deleting every save: %d", r.StatusCode)
	}
	// Listed on the site, and ended there.
	r = e.do(req{path: "/api/v1/devices", cookie: cookie})
	devs := r.json()["devices"].([]any)
	if len(devs) != 1 {
		t.Fatalf("%s", r.body)
	}
	id := int(devs[0].(map[string]any)["id"].(float64))
	e.expect(e.do(req{method: "DELETE", path: fmt.Sprintf("/api/v1/devices/%d", id), cookie: cookie}), 204, "unlink")
	e.expect(e.do(req{path: "/api/v1/me", bearer: token}), 401, "unlinked")
	// A device can unlink itself.
	other := e.device(cookie, "Tablet")
	e.expect(e.do(req{method: "DELETE", path: "/api/v1/device", bearer: other, origin: "-"}), 204, "unlink itself")
	e.expect(e.do(req{path: "/api/v1/me", bearer: other}), 401, "after unlinking itself")
	// Expired codes do not work.
	r = e.do(req{method: "POST", path: "/api/v1/link-codes", cookie: cookie})
	late := r.json()["code"].(string)
	e.clock.add(11 * time.Minute)
	if r := e.do(req{method: "POST", path: "/api/v1/devices/link", origin: "-", body: map[string]string{"code": late}}); r.errCode() != "invalid_code" {
		t.Fatalf("expired: %s", r.body)
	}
}

func TestLinkCodeGuessingIsThrottled(t *testing.T) {
	e := newEnv(t)
	for i := range 5 {
		if r := e.do(req{method: "POST", path: "/api/v1/devices/link", origin: "-", body: map[string]string{"code": fmt.Sprintf("AAAA-AAA%d", i+2)}}); r.StatusCode != 404 {
			t.Fatalf("%d", r.StatusCode)
		}
	}
	if r := e.do(req{method: "POST", path: "/api/v1/devices/link", origin: "-", body: map[string]string{"code": "AAAA-AAA9"}}); r.StatusCode != 429 {
		t.Fatalf("sixth guess: %d", r.StatusCode)
	}
	// 30 failures in all lock every address for a while.
	for i := range 40 {
		e.do(req{method: "POST", path: "/api/v1/devices/link", origin: "-", addr: fmt.Sprintf("198.18.%d.9", i),
			body: map[string]string{"code": "BBBB-BBBB"}})
	}
	if r := e.do(req{method: "POST", path: "/api/v1/devices/link", origin: "-", addr: "192.0.2.200",
		body: map[string]string{"code": "CCCC-CCCC"}}); r.StatusCode != 429 {
		t.Fatalf("a fresh address after the global budget: %d", r.StatusCode)
	}
}

// With the optional Play host, the Play page there gets a code through the site
// (in the address's fragment), redeems it for a saves-only token, and can do
// nothing else there.
func TestThePlayHostGetsSavesOnly(t *testing.T) {
	e := newEnv(t)
	cookie := e.account("uli", store.RoleAdmin)
	r := e.do(req{method: "POST", path: "/api/v1/play-link", cookie: cookie})
	e.expect(r, 201, "play link")
	url := r.json()["url"].(string)
	if !strings.HasPrefix(url, playOrigin+"/play/#link=") || strings.Contains(url, "?") {
		t.Fatalf("url %q", url)
	}
	code := strings.TrimPrefix(url, playOrigin+"/play/#link=")
	// The cookie is the site's: on the Play host nothing answers to it.
	for _, path := range []string{"/api/v1/me", "/api/v1/sessions", "/api/v1/admin/users", "/api/v1/saves"} {
		if r := e.do(req{path: path, cookie: cookie, host: playHost}); r.StatusCode != 404 {
			t.Errorf("%s with the cookie on the Play host: %d", path, r.StatusCode)
		}
	}
	for _, q := range []req{
		{method: "POST", path: "/api/v1/session", body: map[string]string{"name": "uli", "password": goodPassword}},
		{method: "POST", path: "/api/v1/links/redeem", body: map[string]string{"token": "x", "password": goodPassword}},
		{method: "POST", path: "/api/v1/play-link", cookie: cookie},
		{method: "PUT", path: "/api/v1/password", cookie: cookie, body: map[string]string{"current": goodPassword, "new": "x"}},
		{method: "DELETE", path: "/api/v1/account", cookie: cookie, body: map[string]string{"password": goodPassword, "confirm": "uli"}},
	} {
		q.host = playHost
		if r := e.do(q); r.StatusCode != 404 {
			t.Errorf("%s %s on the Play host: %d", q.method, q.path, r.StatusCode)
		}
	}
	// The Play page redeems the code on its own host, with its own Origin.
	r = e.do(req{method: "POST", path: "/api/v1/devices/link", host: playHost, body: map[string]string{"code": code}})
	e.expect(r, 200, "redeem on the Play host")
	token := r.json()["token"].(string)
	e.expect(e.do(req{path: "/api/v1/saves", bearer: token, host: playHost}), 200, "saves on the Play host")
	r = putSave(e, req{bearer: token, host: playHost}, saveArchive("play"), map[string]string{"If-None-Match": "*"})
	e.expect(r, 201, "upload from the Play page")
	if !strings.HasPrefix(r.json()["label"].(string), "device: ") {
		t.Fatalf("%s", r.body)
	}
	// Even an admin's token is saves only.
	for _, path := range []string{"/api/v1/admin/users", "/api/v1/sessions"} {
		if r := e.do(req{path: path, bearer: token, host: playHost}); r.StatusCode == 200 {
			t.Errorf("%s with a Play token: 200", path)
		}
	}
	// The site's origin is not taken on the Play host for a token, nor the Play origin on the site.
	r = putSave(e, req{bearer: token, host: playHost, origin: testOrigin}, saveArchive("x"), map[string]string{"If-Match": `"1"`})
	if r.errCode() != "cross_origin" {
		t.Fatalf("%s", r.body)
	}
	r = putSave(e, req{bearer: token, origin: playOrigin}, saveArchive("x"), map[string]string{"If-Match": `"1"`})
	if r.errCode() != "cross_origin" {
		t.Fatalf("%s", r.body)
	}
}

// A Play host of its own is optional: without one the Play page shares the
// site's host and syncs with the session (session_test.go), and the server
// starts without one.
func TestThePlayPageMayShareTheSitesHost(t *testing.T) {
	e := newEnv(t, func(c *config.Config) { c.PlayHost = "" })
	cookie := e.account("pia", store.RoleExternal)
	same := map[string]string{"Sec-Fetch-Site": "same-origin"}
	e.expect(e.do(req{path: "/api/v1/saves", cookie: cookie, headers: same}), 200, "the Play page reaches the saves with the session")
	cfg := e.cfg
	if _, err := New(cfg, e.st, nil, nil, true); err != nil {
		t.Fatalf("accounts with the Play page on the site's host: %v", err)
	}
}

func TestOneTimeLinks(t *testing.T) {
	e := newEnv(t)
	token, hash := newToken()
	if _, _, err := e.st.CreateAccount(context.Background(), "val", store.RoleExternal, store.ByAdmin, hash, 0); err != nil {
		t.Fatal(err)
	}
	e.expect(e.signIn("val", goodPassword, "192.0.2.80"), 401, "no password yet")
	r := e.do(req{method: "POST", path: "/api/v1/links/check", body: map[string]string{"token": token}})
	e.expect(r, 200, "check")
	if r.json()["account"] != "val" || r.json()["kind"] != "setup" {
		t.Fatalf("%s", r.body)
	}
	if r := e.do(req{method: "POST", path: "/api/v1/links/redeem", body: map[string]string{"token": token, "password": "val"}}); r.errCode() != "password_rejected" {
		t.Fatalf("%s", r.body)
	}
	// Two at once: one wins.
	var wg sync.WaitGroup
	codes := make([]int, 2)
	for i := range 2 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			codes[i] = e.do(req{method: "POST", path: "/api/v1/links/redeem",
				body: map[string]string{"token": token, "password": fmt.Sprintf("%s %d", goodPassword, i)}}).StatusCode
		}()
	}
	wg.Wait()
	if !((codes[0] == 200 && codes[1] == 404) || (codes[0] == 404 && codes[1] == 200)) {
		t.Fatalf("two redemptions: %v", codes)
	}
	if r := e.do(req{method: "POST", path: "/api/v1/links/check", body: map[string]string{"token": token}}); r.errCode() != "invalid_link" {
		t.Fatalf("used link: %s", r.body)
	}
	// Unknown links are throttled per address.
	for range 10 {
		e.do(req{method: "POST", path: "/api/v1/links/check", addr: "203.0.113.90", body: map[string]string{"token": "nothing"}})
	}
	if r := e.do(req{method: "POST", path: "/api/v1/links/check", addr: "203.0.113.90", body: map[string]string{"token": "nothing"}}); r.StatusCode != 429 {
		t.Fatalf("eleventh unknown link: %d", r.StatusCode)
	}
	// Links expire.
	token2, hash2 := newToken()
	if _, _, err := e.st.CreateAccount(context.Background(), "wyn", store.RoleExternal, store.ByAdmin, hash2, 0); err != nil {
		t.Fatal(err)
	}
	e.clock.add(store.LinkLifetime + time.Second)
	if r := e.do(req{method: "POST", path: "/api/v1/links/check", body: map[string]string{"token": token2}}); r.errCode() != "invalid_link" {
		t.Fatalf("expired link: %s", r.body)
	}
}

func TestDeletingYourOwnAccountRemovesItsSaves(t *testing.T) {
	e := newEnv(t)
	cookie := e.account("xia", store.RoleExternal)
	dev := e.device(cookie, "Phone")
	e.expect(putSave(e, req{cookie: cookie}, saveArchive("mine"), map[string]string{"If-None-Match": "*"}), 201, "upload")
	other := e.account("yan", store.RoleExternal)
	e.expect(putSave(e, req{cookie: other}, saveArchive("theirs"), map[string]string{"If-None-Match": "*"}), 201, "upload")

	if r := e.do(req{method: "DELETE", path: "/api/v1/account", cookie: cookie, body: map[string]string{"password": goodPassword, "confirm": "XIA"}}); r.errCode() != "confirm_mismatch" {
		t.Fatalf("%s", r.body)
	}
	if r := e.do(req{method: "DELETE", path: "/api/v1/account", cookie: cookie, body: map[string]string{"password": "not the password!!", "confirm": "xia"}}); r.errCode() != "wrong_password" {
		t.Fatalf("%s", r.body)
	}
	r := e.do(req{method: "DELETE", path: "/api/v1/account", cookie: cookie, body: map[string]string{"password": goodPassword, "confirm": "xia"}})
	e.expect(r, 204, "delete")
	if _, line := r.cookie(); !strings.Contains(line, "Max-Age=0") {
		t.Fatal("the cookie is not cleared")
	}
	e.expect(e.do(req{path: "/api/v1/me", cookie: cookie}), 401, "deleted session")
	e.expect(e.do(req{path: "/api/v1/me", bearer: dev}), 401, "deleted device")
	db := e.st.DBForTest()
	for _, table := range []string{"accounts", "sessions", "devices", "save_sets", "save_revisions", "links", "link_codes"} {
		var n int
		if err := db.QueryRow(`SELECT count(*) FROM `+table+` WHERE `+map[bool]string{true: "id", false: "account_id"}[table == "accounts"]+
			` = ?`, 1).Scan(&n); err != nil || n != 0 {
			t.Errorf("%s still holds %d rows of the deleted account (%v)", table, n, err)
		}
	}
	// The other account's save is untouched.
	if r := e.do(req{path: "/api/v1/saves/current", cookie: other}); r.StatusCode != 200 {
		t.Fatalf("the other account's save: %d", r.StatusCode)
	}
	// The last admin cannot delete themselves.
	admin := e.account("zed", store.RoleAdmin)
	if r := e.do(req{method: "DELETE", path: "/api/v1/account", cookie: admin, body: map[string]string{"password": goodPassword, "confirm": "zed"}}); r.errCode() != "last_admin" {
		t.Fatalf("%s", r.body)
	}
}

// Accounts never see each other's saves, sessions or devices.
func TestAccountsAreIsolated(t *testing.T) {
	e := newEnv(t)
	a := e.account("amy", store.RoleExternal)
	b := e.account("bea", store.RoleExternal)
	devB := e.device(b, "B's phone")
	e.expect(putSave(e, req{cookie: a}, saveArchive("a1"), map[string]string{"If-None-Match": "*"}), 201, "a1")
	e.expect(putSave(e, req{cookie: a}, saveArchive("a2"), map[string]string{"If-Match": `"1"`}), 201, "a2")
	// b's cloud is empty: revision numbers are per account.
	if r := e.do(req{path: "/api/v1/saves", bearer: devB}); r.json()["current"] != nil {
		t.Fatalf("%s", r.body)
	}
	for _, path := range []string{"/api/v1/saves/current", "/api/v1/saves/revisions/1", "/api/v1/saves/revisions/2"} {
		if r := e.do(req{path: path, bearer: devB}); r.StatusCode != 404 {
			t.Errorf("%s of another account: %d", path, r.StatusCode)
		}
	}
	if r := e.do(req{method: "POST", path: "/api/v1/saves/revisions/1/restore", bearer: devB, origin: "-",
		headers: map[string]string{"If-Match": `"2"`}}); r.StatusCode == 201 {
		t.Fatal("restored another account's revision")
	}
	r := e.do(req{path: "/api/v1/devices", cookie: a})
	if len(r.json()["devices"].([]any)) != 0 {
		t.Fatalf("a sees b's device: %s", r.body)
	}
	e.expect(putSave(e, req{bearer: devB}, saveArchive("b1"), map[string]string{"If-None-Match": "*"}), 201, "b1")
	if r := e.do(req{path: "/api/v1/saves/current", cookie: a}); !strings.Contains(string(r.body), "") || r.Header.Get("ETag") != `"2"` {
		t.Fatalf("a's current changed: %v", r.Header)
	}
}
