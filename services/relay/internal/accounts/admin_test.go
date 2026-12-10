// SPDX-License-Identifier: AGPL-3.0-or-later

package accounts

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"strings"
	"sync"
	"testing"

	"k2c/relay/internal/store"
)

func adminPath(e *env, name, action string) string {
	p := fmt.Sprintf("/api/v1/admin/users/%d", e.id(name))
	if action != "" {
		p += "/" + action
	}
	return p
}

func TestOnlyAdminsManageAccounts(t *testing.T) {
	e := newEnv(t)
	user := e.account("eli", store.RoleExternal)
	dev := e.device(e.account("fay", store.RoleAdmin), "Phone")
	for _, q := range []req{
		{path: "/api/v1/admin/users"},
		{method: "POST", path: "/api/v1/admin/users", body: map[string]string{"name": "new"}},
		{path: adminPath(e, "eli", "")},
		{method: "POST", path: adminPath(e, "fay", "disable")},
		{method: "PUT", path: "/api/v1/admin/registration", body: map[string]bool{"open": false}},
	} {
		q.cookie = user
		if r := e.do(q); r.StatusCode != 403 || r.errCode() != "admin_only" {
			t.Errorf("%s %s as an external user: %d %s", q.method, q.path, r.StatusCode, r.body)
		}
		q.cookie, q.bearer, q.origin = "", dev, "-"
		if r := e.do(q); r.StatusCode != 403 {
			t.Errorf("%s %s with an admin's device token: %d %s", q.method, q.path, r.StatusCode, r.body)
		}
		q.bearer = ""
		if r := e.do(q); r.StatusCode != 401 && r.StatusCode != 403 {
			t.Errorf("%s %s signed out: %d", q.method, q.path, r.StatusCode)
		}
	}
}

func TestAdminListsCreatesAndShowsDetails(t *testing.T) {
	e := newEnv(t)
	admin := e.account("gus", store.RoleAdmin)
	e.expect(e.register("hal", goodPassword, "192.0.2.1"), 201, "register")
	r := e.do(req{method: "POST", path: "/api/v1/admin/users", cookie: admin, body: map[string]string{"name": "ivy"}})
	e.expect(r, 201, "create")
	m := r.json()
	user := m["user"].(map[string]any)
	if user["role"] != store.RoleExternal || user["state"] != "waiting" || user["created_by"] != "admin" {
		t.Fatalf("create defaults to an external user waiting for a password: %s", r.body)
	}
	link := m["link"].(string)
	if !strings.HasPrefix(link, testOrigin+"/set-password.html#") {
		t.Fatalf("link %q", link)
	}
	if strings.Contains(e.logs.String(), tokenOf(link)) {
		t.Fatal("the link reached the log")
	}
	r = e.do(req{method: "POST", path: "/api/v1/admin/users", cookie: admin, body: map[string]string{"name": "IVY", "role": "admin"}})
	if r.errCode() != "name_taken" {
		t.Fatalf("%s", r.body)
	}
	for _, body := range []map[string]string{{"name": "x y"}, {"name": "ok", "role": "owner"}, {"name": "ok", "role": "user"}} {
		if r := e.do(req{method: "POST", path: "/api/v1/admin/users", cookie: admin, body: body}); r.StatusCode != 400 {
			t.Errorf("%v: %d", body, r.StatusCode)
		}
	}
	// The person sets their own password through the link.
	r = e.do(req{method: "POST", path: "/api/v1/links/redeem", body: map[string]string{"token": tokenOf(link), "password": goodPassword}})
	e.expect(r, 200, "redeem")
	ivy, _ := r.cookie()
	e.expect(putSave(e, req{cookie: ivy}, saveArchive("ivy"), map[string]string{"If-None-Match": "*"}), 201, "upload")
	// The list.
	r = e.do(req{path: "/api/v1/admin/users", cookie: admin})
	e.expect(r, 200, "list")
	list := r.json()["users"].([]any)
	names := []string{}
	for _, u := range list {
		names = append(names, u.(map[string]any)["name"].(string))
		if _, has := u.(map[string]any)["password"]; has {
			t.Fatal("the list carries a password field")
		}
	}
	if strings.Join(names, ",") != "gus,hal,ivy" || r.json()["registration"].(map[string]any)["open"] != true ||
		r.json()["enabled_admins"] != 1.0 {
		t.Fatalf("%s", r.body)
	}
	if bytes.Contains(r.body, []byte("argon2")) {
		t.Fatal("a hash in the list")
	}
	// Details.
	r = e.do(req{path: adminPath(e, "ivy", ""), cookie: admin})
	e.expect(r, 200, "details")
	d := r.json()
	if d["user"].(map[string]any)["state"] != "active" || len(d["sessions"].([]any)) != 1 ||
		d["saves"].(map[string]any)["current"].(map[string]any)["revision"] != 1.0 {
		t.Fatalf("%s", r.body)
	}
	e.expect(e.do(req{path: "/api/v1/admin/users/999", cookie: admin}), 404, "unknown id")
	e.expect(e.do(req{path: "/api/v1/admin/users/x", cookie: admin}), 404, "bad id")
}

func TestAdminResetDisableRoleSignOutDelete(t *testing.T) {
	e := newEnv(t)
	admin := e.account("jan", store.RoleAdmin)
	user := e.account("kai", store.RoleExternal)
	dev := e.device(user, "Phone")

	// Reset: the old password stops at once, sessions and devices end, a link sets a new one.
	r := e.do(req{method: "POST", path: adminPath(e, "kai", "reset"), cookie: admin})
	e.expect(r, 201, "reset")
	link := r.json()["link"].(string)
	e.expect(e.do(req{path: "/api/v1/me", cookie: user}), 401, "session after reset")
	e.expect(e.do(req{path: "/api/v1/me", bearer: dev}), 401, "device after reset")
	e.expect(e.signIn("kai", goodPassword, "192.0.2.30"), 401, "old password after reset")
	r = e.do(req{method: "POST", path: "/api/v1/links/check", body: map[string]string{"token": tokenOf(link)}})
	if r.json()["kind"] != "reset" {
		t.Fatalf("%s", r.body)
	}
	r = e.do(req{method: "POST", path: "/api/v1/links/redeem", body: map[string]string{"token": tokenOf(link), "password": "the new password, long"}})
	e.expect(r, 200, "set after reset")
	user, _ = r.cookie()

	// Role: external user to admin and back; the account is signed out each time.
	e.expect(e.do(req{method: "PUT", path: adminPath(e, "kai", "role"), cookie: admin, body: map[string]string{"role": "admin"}}), 204, "promote")
	e.expect(e.do(req{path: "/api/v1/me", cookie: user}), 401, "session after a role change")
	r = e.signIn("kai", "the new password, long", "")
	user, _ = r.cookie()
	if r.json()["role"] != "admin" {
		t.Fatalf("%s", r.body)
	}
	e.expect(e.do(req{path: "/api/v1/admin/users", cookie: user}), 200, "the new admin")
	if r := e.do(req{method: "PUT", path: adminPath(e, "kai", "role"), cookie: admin, body: map[string]string{"role": "user"}}); r.errCode() != "bad_role" {
		t.Fatalf("%s", r.body)
	}
	e.expect(e.do(req{method: "PUT", path: adminPath(e, "kai", "role"), cookie: admin, body: map[string]string{"role": "external-user"}}), 204, "demote")
	user, _ = e.signIn("kai", "the new password, long", "").cookie()
	e.expect(e.do(req{path: "/api/v1/admin/users", cookie: user}), 403, "demoted")

	// Disable: signed out at once, cannot sign in; enable: can again.
	e.expect(e.do(req{method: "POST", path: adminPath(e, "kai", "disable"), cookie: admin}), 204, "disable")
	e.expect(e.do(req{path: "/api/v1/me", cookie: user}), 401, "session of a disabled account")
	e.expect(e.signIn("kai", "the new password, long", "192.0.2.31"), 401, "sign-in of a disabled account")
	if r := e.do(req{method: "POST", path: adminPath(e, "kai", "reset"), cookie: admin}); r.errCode() != "account_disabled" {
		t.Fatalf("reset of a disabled account: %s", r.body)
	}
	e.expect(e.do(req{method: "POST", path: adminPath(e, "kai", "enable"), cookie: admin}), 204, "enable")
	user, _ = e.signIn("kai", "the new password, long", "").cookie()
	dev = e.device(user, "Phone")

	// Sign out everywhere.
	e.expect(e.do(req{method: "POST", path: adminPath(e, "kai", "sign-out"), cookie: admin}), 204, "sign out everywhere")
	e.expect(e.do(req{path: "/api/v1/me", cookie: user}), 401, "session")
	e.expect(e.do(req{path: "/api/v1/me", bearer: dev}), 401, "device")

	// Delete: the exact name, then everything of the account is gone.
	user, _ = e.signIn("kai", "the new password, long", "").cookie()
	e.expect(putSave(e, req{cookie: user}, saveArchive("k"), map[string]string{"If-None-Match": "*"}), 201, "upload")
	for _, confirm := range []string{"", "KAI", "kai ", "jan"} {
		if r := e.do(req{method: "DELETE", path: adminPath(e, "kai", ""), cookie: admin, body: map[string]string{"confirm": confirm}}); r.errCode() != "confirm_mismatch" {
			t.Errorf("confirm %q: %s", confirm, r.body)
		}
	}
	id := e.id("kai")
	e.expect(e.do(req{method: "DELETE", path: adminPath(e, "kai", ""), cookie: admin, body: map[string]string{"confirm": "kai"}}), 204, "delete")
	e.expect(e.do(req{path: "/api/v1/me", cookie: user}), 401, "deleted account's session")
	var n int
	if err := e.st.DBForTest().QueryRow(`SELECT count(*) FROM save_revisions WHERE account_id = ?`, id).Scan(&n); err != nil || n != 0 {
		t.Fatalf("saves left: %d %v", n, err)
	}
	// The name is free again, as a new account with nothing of the old one.
	e.expect(e.register("kai", goodPassword, "192.0.2.32"), 201, "the name again")
}

func TestAdminsCannotActOnThemselves(t *testing.T) {
	e := newEnv(t)
	admin := e.account("lea", store.RoleAdmin)
	e.account("mia", store.RoleAdmin) // a second admin: the rule is about oneself, not the last admin
	for _, q := range []req{
		{method: "POST", path: adminPath(e, "lea", "disable")},
		{method: "PUT", path: adminPath(e, "lea", "role"), body: map[string]string{"role": "external-user"}},
		{method: "DELETE", path: adminPath(e, "lea", ""), body: map[string]string{"confirm": "lea"}},
		{method: "POST", path: adminPath(e, "lea", "reset")},
	} {
		q.cookie = admin
		if r := e.do(q); r.StatusCode != 409 || r.errCode() != "self" {
			t.Errorf("%s %s on oneself: %d %s", q.method, q.path, r.StatusCode, r.body)
		}
	}
	e.expect(e.do(req{path: "/api/v1/me", cookie: admin}), 200, "still an admin")
}

func TestTheLastEnabledAdminStays(t *testing.T) {
	e := newEnv(t)
	a := e.account("nia", store.RoleAdmin)
	b := e.account("oto", store.RoleAdmin)
	// Two admins disable each other at the same moment: one of them stays.
	var wg sync.WaitGroup
	codes := make([]int, 2)
	for i, pair := range [][2]string{{a, "oto"}, {b, "nia"}} {
		wg.Add(1)
		go func() {
			defer wg.Done()
			codes[i] = e.do(req{method: "POST", path: adminPath(e, pair[1], "disable"), cookie: pair[0]}).StatusCode
		}()
	}
	wg.Wait()
	n, err := e.st.EnabledAdmins(context.Background())
	if err != nil || n != 1 {
		t.Fatalf("enabled admins after a mutual disable: %d %v (answers %v)", n, err, codes)
	}
	// The store refuses the last admin's disable, demotion and deletion whoever asks.
	acc, _ := e.st.AccountByName(context.Background(), "nia")
	if acc.Disabled {
		acc, _ = e.st.AccountByName(context.Background(), "oto")
	}
	ctx := context.Background()
	if err := e.st.SetDisabled(ctx, acc.ID, true); !errors.Is(err, store.ErrLastAdmin) {
		t.Errorf("disable: %v", err)
	}
	if err := e.st.SetRole(ctx, acc.ID, store.RoleExternal); !errors.Is(err, store.ErrLastAdmin) {
		t.Errorf("demote: %v", err)
	}
	if err := e.st.DeleteAccount(ctx, acc.ID, ""); !errors.Is(err, store.ErrLastAdmin) {
		t.Errorf("delete: %v", err)
	}
	// An admin who is disabled may be deleted (they are not the last enabled one).
	other, _ := e.st.AccountByName(ctx, map[string]string{"nia": "oto", "oto": "nia"}[acc.Name])
	if err := e.st.DeleteAccount(ctx, other.ID, ""); err != nil {
		t.Errorf("deleting a disabled admin: %v", err)
	}
}

func TestRegistrationSwitch(t *testing.T) {
	e := newEnv(t)
	admin := e.account("pat", store.RoleAdmin)
	e.expect(e.do(req{method: "PUT", path: "/api/v1/admin/registration", cookie: admin, body: map[string]bool{"open": false}}), 204, "close")
	if r := e.register("new", goodPassword, ""); r.errCode() != "registration_closed" {
		t.Fatalf("%s", r.body)
	}
	// Admins still create accounts while it is closed.
	e.expect(e.do(req{method: "POST", path: "/api/v1/admin/users", cookie: admin, body: map[string]string{"name": "new"}}), 201, "create while closed")
	e.expect(e.do(req{method: "PUT", path: "/api/v1/admin/registration", cookie: admin, body: map[string]bool{"open": true}}), 204, "open")
	e.expect(e.register("newer", goodPassword, ""), 201, "register when open")

	pinned := newEnv(t, func(c *configT) { c.Registration = "closed" })
	padmin := pinned.account("pin", store.RoleAdmin)
	if r := pinned.do(req{method: "PUT", path: "/api/v1/admin/registration", cookie: padmin, body: map[string]bool{"open": true}}); r.errCode() != "pinned" {
		t.Fatalf("%s", r.body)
	}
	if r := pinned.do(req{path: "/api/v1/admin/users", cookie: padmin}); r.json()["registration"].(map[string]any)["pinned"] != true {
		t.Fatalf("%s", r.body)
	}
}

func TestBootstrapMakesOneAdminOnly(t *testing.T) {
	e := newEnv(t)
	ctx := context.Background()
	if _, _, err := Bootstrap(ctx, e.st, testOrigin, "bad name", 0); !errors.Is(err, ErrBadName) {
		t.Fatalf("%v", err)
	}
	link, _, err := Bootstrap(ctx, e.st, testOrigin, "root", 0)
	if err != nil || !strings.HasPrefix(link, testOrigin+"/set-password.html#") {
		t.Fatalf("%q %v", link, err)
	}
	acc, _ := e.st.AccountByName(ctx, "root")
	if acc.Role != store.RoleAdmin || acc.HasPassword || acc.CreatedBy != store.ByCommand {
		t.Fatalf("%+v", acc)
	}
	// No password until the link is used: nobody can sign in with a default one.
	e.expect(e.signIn("root", "", "192.0.2.40"), 401, "empty password")
	if _, _, err := Bootstrap(ctx, e.st, testOrigin, "second", 0); !errors.Is(err, store.ErrAdminExists) {
		t.Fatalf("a second bootstrap: %v", err)
	}
	r := e.do(req{method: "POST", path: "/api/v1/links/redeem", body: map[string]string{"token": tokenOf(link), "password": goodPassword}})
	e.expect(r, 200, "set the admin's password")
	cookie, _ := r.cookie()
	e.expect(e.do(req{path: "/api/v1/admin/users", cookie: cookie}), 200, "the bootstrap admin manages users")
	// The command's reset is the way back in.
	link, _, err = ResetByName(ctx, e.st, testOrigin, "ROOT")
	if err != nil {
		t.Fatal(err)
	}
	e.expect(e.do(req{path: "/api/v1/me", cookie: cookie}), 401, "signed out by the reset")
	e.expect(e.do(req{method: "POST", path: "/api/v1/links/redeem", body: map[string]string{"token": tokenOf(link), "password": "a new admin password"}}), 200, "back in")
}
