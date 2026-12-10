// SPDX-License-Identifier: AGPL-3.0-or-later

package accounts

import (
	"crypto/rand"
	"encoding/base64"
	"fmt"
	"testing"

	"k2c/relay/internal/store"
)

// noisyArchive is a valid save set of about n bytes (random bytes do not
// compress, so the archive keeps its size).
func noisyArchive(marker string, n int) []byte {
	raw := make([]byte, n)
	_, _ = rand.Read(raw)
	pad := base64.StdEncoding.EncodeToString(raw)[:n*4/3]
	g := gzipped([]byte(fmt.Sprintf(`{"serializedSaveDataVersion": 16, "campaigns": [], "marker": %q, "pad": %q}`, marker, pad)))
	return archiveOf(map[string][]byte{"global-v35": g}, nil)
}

func TestKeptRevisionsAreBoundedInNumberAndBytes(t *testing.T) {
	e := newEnv(t)
	cookie := e.account("qiu", store.RoleExternal)
	want := map[string]string{"If-None-Match": "*"}
	for i := 1; i <= 12; i++ {
		r := putSave(e, req{cookie: cookie}, saveArchive(fmt.Sprintf("r%d", i)), want)
		e.expect(r, 201, "upload")
		want = map[string]string{"If-Match": fmt.Sprintf(`"%d"`, i)}
	}
	r := e.do(req{path: "/api/v1/saves", cookie: cookie})
	revs := r.json()["revisions"].([]any)
	if len(revs) != store.KeepRevisions || revs[0].(map[string]any)["revision"] != 12.0 || revs[9].(map[string]any)["revision"] != 3.0 {
		t.Fatalf("kept revisions: %s", r.body)
	}
}

func TestTheAccountQuotaDropsTheOldestFirst(t *testing.T) {
	e := newEnv(t, func(c *configT) { c.SaveMaxBytes = 64 << 10; c.SaveQuotaBytes = 150 << 10 })
	cookie := e.account("ria", store.RoleExternal)
	big := 0
	want := map[string]string{"If-None-Match": "*"}
	for i := 1; i <= 5; i++ {
		data := noisyArchive(fmt.Sprintf("r%d", i), 40<<10)
		big = len(data)
		r := putSave(e, req{cookie: cookie}, data, want)
		e.expect(r, 201, "upload")
		want = map[string]string{"If-Match": fmt.Sprintf(`"%d"`, i)}
	}
	r := e.do(req{path: "/api/v1/me", cookie: cookie})
	saves := r.json()["saves"].(map[string]any)
	if saves["bytes"].(float64) > float64(150<<10) || saves["revisions"].(float64) != float64((150<<10)/big) {
		t.Fatalf("archive %d bytes; usage %s", big, r.body)
	}
	r = e.do(req{path: "/api/v1/saves", cookie: cookie})
	revs := r.json()["revisions"].([]any)
	if revs[0].(map[string]any)["revision"] != 5.0 || r.json()["current"].(map[string]any)["revision"] != 5.0 {
		t.Fatalf("the newest is not kept: %s", r.body)
	}
	// A restore counts against the quota too, and keeps the restored copy.
	last := revs[len(revs)-1].(map[string]any)["revision"].(float64)
	r = e.do(req{method: "POST", path: fmt.Sprintf("/api/v1/saves/revisions/%d/restore", int(last)), cookie: cookie,
		headers: map[string]string{"If-Match": `"5"`}})
	e.expect(r, 201, "restore the oldest kept")
	if u := e.do(req{path: "/api/v1/me", cookie: cookie}).json()["saves"].(map[string]any); u["bytes"].(float64) > float64(150<<10) {
		t.Fatalf("over the quota after a restore: %v", u)
	}
}

func TestTheServersSaveStorageIsBounded(t *testing.T) {
	e := newEnv(t, func(c *configT) {
		c.SaveMaxBytes = 64 << 10
		c.SaveQuotaBytes = 64 << 10
		c.SaveTotalBytes = 100 << 10
	})
	a := e.account("sam", store.RoleExternal)
	b := e.account("tia", store.RoleExternal)
	e.expect(putSave(e, req{cookie: a}, noisyArchive("a", 40<<10), map[string]string{"If-None-Match": "*"}), 201, "a")
	e.expect(putSave(e, req{cookie: b}, noisyArchive("b", 40<<10), map[string]string{"If-None-Match": "*"}), 201, "b")
	r := putSave(e, req{cookie: b}, noisyArchive("b2", 40<<10), map[string]string{"If-Match": `"1"`})
	// b's own quota drops b's first copy, so b2 fits.
	e.expect(r, 201, "b2 replaces b1 within b's quota")
	c := e.account("uma", store.RoleExternal)
	r = putSave(e, req{cookie: c}, noisyArchive("c", 40<<10), map[string]string{"If-None-Match": "*"})
	if r.StatusCode != 507 || r.errCode() != "storage_full" {
		t.Fatalf("past the server's storage: %d %s", r.StatusCode, r.body)
	}
	// Nothing of the refused upload was kept.
	e.expect(e.do(req{path: "/api/v1/saves/current", cookie: c}), 404, "c has no save")
}

func TestUploadsPerAccountAreThrottled(t *testing.T) {
	e := newEnv(t)
	cookie := e.account("vik", store.RoleExternal)
	n := 0
	for i := range 40 {
		r := putSave(e, req{cookie: cookie}, []byte("not an archive"), map[string]string{"If-None-Match": "*"})
		if r.StatusCode == 429 {
			break
		}
		n = i + 1
	}
	if n != 30 {
		t.Fatalf("uploads before the throttle: %d", n)
	}
	// Another account is not affected.
	other := e.account("wil", store.RoleExternal)
	e.expect(putSave(e, req{cookie: other}, saveArchive("w"), map[string]string{"If-None-Match": "*"}), 201, "another account")
}
