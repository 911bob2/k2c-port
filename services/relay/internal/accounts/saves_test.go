// SPDX-License-Identifier: AGPL-3.0-or-later

package accounts

import (
	"archive/zip"
	"bytes"
	"compress/gzip"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
	"time"
)

func putSave(e *env, auth req, data []byte, precond map[string]string) *resp {
	q := auth
	q.method, q.path, q.body, q.ctype = "PUT", "/api/v1/saves/current", data, "application/octet-stream"
	q.headers = precond
	return e.do(q)
}

func TestCloudSaveRoundTrip(t *testing.T) {
	e := newEnv(t)
	cookie := e.account("uma", "external-user")
	browser := req{cookie: cookie}
	r := e.do(req{path: "/api/v1/saves", cookie: cookie})
	e.expect(r, 200, "empty list")
	if r.json()["current"] != nil {
		t.Fatalf("%s", r.body)
	}
	e.expect(e.do(req{path: "/api/v1/saves/current", cookie: cookie}), 404, "no current save")
	one := saveArchive("one")
	r = putSave(e, browser, one, nil)
	e.expect(r, 428, "no precondition")
	r = putSave(e, browser, one, map[string]string{"If-Match": `"1"`})
	e.expect(r, 412, "If-Match on an empty cloud")
	if _, ok := r.json()["current"]; ok && r.json()["current"] != nil {
		t.Fatalf("%s", r.body)
	}
	summary := base64.RawURLEncoding.EncodeToString([]byte(`{"kingdoms":[{"slot":0,"kind":"campaign","title":"Hills ‮<b>","day":42,"island":2}]}`))
	r = putSave(e, browser, one, map[string]string{"If-None-Match": "*", SummaryHeader: summary})
	e.expect(r, 201, "first upload")
	m := r.json()
	if m["revision"] != 1.0 || r.Header.Get("ETag") != `"1"` || m["label"] != "browser: Browser" {
		t.Fatalf("%s %v", r.body, r.Header)
	}
	sum := sha256.Sum256(one)
	if m["sha256"] != hex.EncodeToString(sum[:]) || m["bytes"] != float64(len(one)) {
		t.Fatalf("%s", r.body)
	}
	archive := m["archive"].(map[string]any)
	files := archive["files"].([]any)
	if archive["origin"] != "pc" || files[0].(map[string]any)["campaigns"] != 2.0 {
		t.Fatalf("archive info %v", archive)
	}
	kingdom := m["summary"].(map[string]any)["kingdoms"].([]any)[0].(map[string]any)
	if kingdom["title"] != "Hills <b>" || kingdom["day"] != 42.0 {
		t.Fatalf("summary %v", kingdom)
	}
	r = putSave(e, browser, saveArchive("x"), map[string]string{"If-None-Match": "*"})
	e.expect(r, 412, "If-None-Match on a full cloud")
	if r.json()["current"].(map[string]any)["revision"] != 1.0 {
		t.Fatalf("%s", r.body)
	}
	// A device uploads the next revision.
	dev := e.device(cookie, "Pixel")
	two := saveArchive("two")
	r = putSave(e, req{bearer: dev, origin: "-"}, two, map[string]string{"If-Match": `"1"`})
	e.expect(r, 201, "device upload")
	if r.json()["label"] != "device: Pixel" {
		t.Fatalf("%s", r.body)
	}
	r = e.do(req{path: "/api/v1/saves/current", bearer: dev})
	e.expect(r, 200, "download")
	if !bytes.Equal(r.body, two) || r.Header.Get("ETag") != `"2"` || r.Header.Get("Content-Type") != "application/zip" {
		t.Fatalf("download differs: %v", r.Header)
	}
	r = e.do(req{path: "/api/v1/saves/revisions/1", cookie: cookie})
	e.expect(r, 200, "older revision")
	if !bytes.Equal(r.body, one) {
		t.Fatal("revision 1 differs")
	}
	e.expect(e.do(req{path: "/api/v1/saves/revisions/99", cookie: cookie}), 404, "unknown revision")
	e.expect(e.do(req{path: "/api/v1/saves/revisions/x", cookie: cookie}), 404, "bad revision")
	// Restore 1 as revision 3.
	e.expect(e.do(req{method: "POST", path: "/api/v1/saves/revisions/1/restore", cookie: cookie}), 428, "restore without If-Match")
	e.expect(e.do(req{method: "POST", path: "/api/v1/saves/revisions/1/restore", cookie: cookie, headers: map[string]string{"If-Match": `"1"`}}), 412, "stale restore")
	r = e.do(req{method: "POST", path: "/api/v1/saves/revisions/1/restore", cookie: cookie, headers: map[string]string{"If-Match": `"2"`}})
	e.expect(r, 201, "restore")
	if r.json()["revision"] != 3.0 {
		t.Fatalf("%s", r.body)
	}
	if r := e.do(req{path: "/api/v1/saves/current", cookie: cookie}); !bytes.Equal(r.body, one) {
		t.Fatal("restore did not make revision 1 current")
	}
	r = e.do(req{path: "/api/v1/saves", cookie: cookie})
	if len(r.json()["revisions"].([]any)) != 3 {
		t.Fatalf("%s", r.body)
	}
	// Another account sees none of it.
	other := e.account("vic", "external-user")
	e.expect(e.do(req{path: "/api/v1/saves/revisions/1", cookie: other}), 404, "foreign revision")
	// Delete.
	e.expect(e.do(req{method: "DELETE", path: "/api/v1/saves/current", cookie: cookie, headers: map[string]string{"If-Match": `"2"`}}), 412, "stale delete")
	e.expect(e.do(req{method: "DELETE", path: "/api/v1/saves/current", cookie: cookie, headers: map[string]string{"If-Match": `"3"`}}), 204, "delete")
	e.expect(e.do(req{path: "/api/v1/saves/current", cookie: cookie}), 404, "deleted")
	r = putSave(e, browser, one, map[string]string{"If-None-Match": "*"})
	e.expect(r, 201, "upload after delete")
	if r.json()["revision"] != 4.0 {
		t.Fatalf("numbers restarted: %s", r.body)
	}
}

// An upload without a summary gets the one the global save gives (the
// Android app's rules, savearchive/summary.go); a sent one is kept as it is.
func TestUploadWithoutASummaryGetsTheSavesOwn(t *testing.T) {
	e := newEnv(t)
	cookie := e.account("ida", "external-user")
	browser := req{cookie: cookie}
	global := gzipped([]byte(`{"serializedSaveDataVersion": 16, "campaigns": [` +
		`{"totalGameDays": 40, "playTimeDays": 40.5, "currentLand": 2, "shownOracleHints": []}, ` +
		`{"totalGameDays": 6, "playTimeDays": 6.5, "currentLand": 0, "shownOracleHints": ["k2c.cheated"]}, ` +
		`{"totalGameDays": 9223372036854775807, "currentLand": 100}, ` +
		`{"totalGameDays": 0, "playTimeDays": 0.0}], ` +
		`"challenges": [{"challengeId": 4, "totalGameDays": 2, "playTimeDays": 2.5, "currentLand": 1}]}`))
	archive := archiveOf(map[string][]byte{"global-v35": global}, nil)
	stored := func(r *resp) string {
		t.Helper()
		var m struct {
			Summary json.RawMessage `json:"summary"`
		}
		if err := json.Unmarshal(r.body, &m); err != nil {
			t.Fatal(err)
		}
		return string(m.Summary)
	}

	r := putSave(e, browser, archive, map[string]string{"If-None-Match": "*"})
	e.expect(r, 201, "upload without a summary")
	derived := `{"kingdoms":[{"slot":0,"kind":"campaign","day":41,"island":2},{"slot":1,"kind":"campaign","day":7,"island":0,"cheated":true},` +
		`{"slot":2,"kind":"campaign"},{"slot":4,"kind":"challenge","day":3}]}`
	if got := stored(r); got != derived {
		t.Fatalf("derived summary\n got %s\nwant %s", got, derived)
	}
	var list struct {
		Current struct {
			Summary json.RawMessage `json:"summary"`
		} `json:"current"`
	}
	if err := json.Unmarshal(e.do(req{path: "/api/v1/saves", cookie: cookie}).body, &list); err != nil || string(list.Current.Summary) != derived {
		t.Fatalf("listed summary %s (%v)", list.Current.Summary, err)
	}

	// A sent summary is kept, even one that disagrees with the save, and
	// even an empty one.
	for i, sent := range []string{`{"kingdoms":[{"slot":9,"day":3}]}`, `{"kingdoms":[]}`} {
		h := map[string]string{"If-Match": fmt.Sprintf(`"%d"`, i+1), SummaryHeader: base64.RawURLEncoding.EncodeToString([]byte(sent))}
		r = putSave(e, browser, archive, h)
		e.expect(r, 201, "upload with a summary")
		if got := stored(r); got != sent {
			t.Fatalf("sent %s, stored %s", sent, got)
		}
	}

	// A save without played kingdoms gives an empty list, as the app sends.
	r = putSave(e, browser, saveArchive("empty"), map[string]string{"If-Match": `"3"`})
	e.expect(r, 201, "upload of a save without kingdoms")
	if got := stored(r); got != `{"kingdoms":[]}` {
		t.Fatalf("stored %s", got)
	}

	// A global save too large to read for a summary (as in the app) still
	// uploads, with none.
	pad := gzipped([]byte(`{"campaigns": [{"totalGameDays": 4}], "pad": "` + strings.Repeat("a", 9<<20) + `"}`))
	r = putSave(e, browser, archiveOf(map[string][]byte{"global-v35": pad}, nil), map[string]string{"If-Match": `"4"`})
	e.expect(r, 201, "upload of a large global save")
	if got := stored(r); got != "null" {
		t.Fatalf("stored %s", got)
	}
}

func TestUploadsFromOneRevisionRace(t *testing.T) {
	e := newEnv(t)
	cookie := e.account("wes", "external-user")
	e.expect(putSave(e, req{cookie: cookie}, saveArchive("base"), map[string]string{"If-None-Match": "*"}), 201, "base")
	var wg sync.WaitGroup
	codes := make([]int, maxReceivingPerAccount)
	for i := range codes {
		wg.Add(1)
		go func(i int) {
			defer wg.Done()
			codes[i] = putSave(e, req{cookie: cookie}, saveArchive(fmt.Sprint("race", i)), map[string]string{"If-Match": `"1"`}).StatusCode
		}(i)
	}
	wg.Wait()
	won, lost := 0, 0
	for _, c := range codes {
		switch c {
		case 201:
			won++
		case 412:
			lost++
		}
	}
	if won != 1 || lost != len(codes)-1 {
		t.Fatalf("codes %v", codes)
	}
}

func TestUploadsAreChecked(t *testing.T) {
	e := newEnv(t, func(c *configT) { c.SaveMaxBytes = 64 << 10 })
	cookie := e.account("xan", "external-user")
	create := map[string]string{"If-None-Match": "*"}
	good := saveArchive("good")
	// Wrong content types.
	for _, ct := range []string{"application/json", "text/plain", "application/zip", "-"} {
		q := req{method: "PUT", path: "/api/v1/saves/current", cookie: cookie, body: good, ctype: ct, headers: create}
		e.expect(e.do(q), 415, "content type "+ct)
	}
	// Without Origin, with a cookie.
	q := req{method: "PUT", path: "/api/v1/saves/current", cookie: cookie, body: good, ctype: "application/octet-stream", origin: "-", headers: create}
	e.expect(e.do(q), 403, "no Origin")
	// Hostile archives.
	g := gzipped([]byte(`{"serializedSaveDataVersion": 16}`))
	// Declares 20 MiB for a save entry while the server takes 64 KiB archives.
	bomb := archiveOf(map[string][]byte{"global-v35": make([]byte, 20<<20)}, nil)
	cases := map[string][]byte{
		"not a zip":         []byte("hello"),
		"empty":             {},
		"no global":         archiveOf(map[string][]byte{"global-v34": g}, nil),
		"extra entry":       archiveOf(map[string][]byte{"global-v35": g}, map[string][]byte{"../../etc/passwd": []byte("x")}),
		"bad name":          archiveOf(map[string][]byte{"global-v35": g}, map[string][]byte{"Release/global-v35.bak": []byte("x")}),
		"newer version":     archiveOf(map[string][]byte{"global-v35": gzipped([]byte(`{"serializedSaveDataVersion": 99}`))}, nil),
		"NaN":               archiveOf(map[string][]byte{"global-v35": gzipped([]byte(`{"a": NaN}`))}, nil),
		"deep":              archiveOf(map[string][]byte{"global-v35": gzipped([]byte(`{"a":` + strings.Repeat("[", 300) + strings.Repeat("]", 300) + `}`))}, nil),
		"version twice":     archiveOf(map[string][]byte{"global-v35": gzipped([]byte(`{"serializedSaveDataVersion": 1, "serializedSaveDataVersion": 1}`))}, nil),
		"zip bomb":          bomb,
		"checksum mismatch": badChecksum(g),
	}
	for name, data := range cases {
		r := putSave(e, req{cookie: cookie}, data, create)
		want := 422
		if len(data) > 64<<10 {
			want = 413
		}
		if r.StatusCode != want || (want == 422 && r.errCode() != "invalid_archive") {
			t.Errorf("%s: %d %s", name, r.StatusCode, r.body)
		}
	}
	// Too large for this server.
	noise := make([]byte, 70<<10)
	_, _ = rand.Read(noise)
	big := archiveOf(map[string][]byte{"global-v35": g, "island-v35-c0-l0": noise}, nil)
	e.expect(putSave(e, req{cookie: cookie}, big, create), 413, "too large")
	// A bad summary is refused, so the client notices.
	for _, s := range []string{"!!!", base64.RawURLEncoding.EncodeToString([]byte(`{"kingdoms":[{"slot":-1}]}`)),
		base64.RawURLEncoding.EncodeToString([]byte(`{"kingdoms":[],"extra":1}`)),
		base64.RawURLEncoding.EncodeToString([]byte(`{"kingdoms":[{"slot":1,"day":"7"}]}`)),
		strings.Repeat("A", 6000)} {
		r := putSave(e, req{cookie: cookie}, good, map[string]string{"If-None-Match": "*", SummaryHeader: s})
		if r.StatusCode != 400 || r.errCode() != "bad_summary" {
			t.Errorf("summary %.30q: %d %s", s, r.StatusCode, r.body)
		}
	}
	// Bad preconditions.
	for _, h := range []map[string]string{{"If-Match": "1"}, {"If-Match": `"0"`}, {"If-Match": `"01"`}, {"If-Match": `W/"1"`},
		{"If-Match": `"1"`, "If-None-Match": "*"}, {"If-None-Match": `"1"`}} {
		r := putSave(e, req{cookie: cookie}, good, h)
		if r.StatusCode != 400 {
			t.Errorf("precondition %v: %d %s", h, r.StatusCode, r.body)
		}
	}
	e.expect(putSave(e, req{cookie: cookie}, good, create), 201, "a good one after all that")
	// Nothing of the refusals was stored.
	r := e.do(req{path: "/api/v1/saves", cookie: cookie})
	if len(r.json()["revisions"].([]any)) != 1 {
		t.Fatalf("%s", r.body)
	}
}

// stallWriter is a client that stops reading: once a 200 is sent, its body
// writes block until release is closed.
type stallWriter struct {
	header  http.Header
	code    int
	status  chan<- *stallWriter
	release <-chan struct{}
}

func (w *stallWriter) Header() http.Header { return w.header }
func (w *stallWriter) WriteHeader(code int) {
	w.code = code
	w.status <- w
}
func (w *stallWriter) Write(p []byte) (int, error) {
	if w.code == 0 {
		w.WriteHeader(http.StatusOK)
	}
	if w.code == http.StatusOK {
		<-w.release
	}
	return len(p), nil
}

// stalledDownloads starts one download of the current save per cookie, all
// from clients that stop reading, and returns the answers' heads once every
// one has answered (or after 5 s). Call release to let them finish.
func (e *env) stalledDownloads(cookies []string) (answers []*stallWriter, release func()) {
	e.t.Helper()
	h := e.api.Handler()
	status := make(chan *stallWriter, len(cookies))
	free := make(chan struct{})
	var wg sync.WaitGroup
	for _, c := range cookies {
		r := httptest.NewRequest("GET", "http://k2c.test/api/v1/saves/current", nil)
		r.Header.Set("Cookie", CookieName+"="+c)
		w := &stallWriter{header: http.Header{}, status: status, release: free}
		wg.Add(1)
		go func() {
			defer wg.Done()
			h.ServeHTTP(w, r)
		}()
	}
	var once sync.Once
	release = func() { once.Do(func() { close(free); wg.Wait() }) }
	timeout := time.After(5 * time.Second)
	for range cookies {
		select {
		case w := <-status:
			answers = append(answers, w)
		case <-timeout:
			e.t.Errorf("only %d of %d downloads answered within 5 s", len(answers), len(cookies))
			release()
			return answers, release
		}
	}
	return answers, release
}

func countBusy(t *testing.T, answers []*stallWriter) int {
	t.Helper()
	busy := 0
	for _, w := range answers {
		switch w.code {
		case http.StatusOK:
		case http.StatusServiceUnavailable:
			busy++
			if w.header.Get("Retry-After") == "" {
				t.Error("a 503 without Retry-After")
			}
		default:
			t.Errorf("a download answered %d", w.code)
		}
	}
	return busy
}

// Downloads from clients that stop reading hold their archive in memory;
// one account cannot start more than two at once (the reviewer's proof: 40
// stalled downloads of an 11.5 MiB save took the heap from 12 to 443 MiB).
func TestSaveDownloadsAreBoundedPerAccount(t *testing.T) {
	e := newEnv(t)
	c := e.account("yul", "external-user")
	e.expect(putSave(e, req{cookie: c}, saveArchive("y"), map[string]string{"If-None-Match": "*"}), 201, "upload")
	answers, release := e.stalledDownloads([]string{c, c, c})
	defer release()
	if busy := countBusy(t, answers); busy != 1 {
		t.Fatalf("three stalled downloads of one account: %d refused, want 1", busy)
	}
}

func TestSaveDownloadsAreBoundedInAll(t *testing.T) {
	e := newEnv(t)
	var cookies []string
	for _, name := range []string{"za", "zb", "zc"} {
		c := e.account(name, "external-user")
		e.expect(putSave(e, req{cookie: c}, saveArchive(name), map[string]string{"If-None-Match": "*"}), 201, "upload")
		cookies = append(cookies, c, c)
	}
	answers, release := e.stalledDownloads(cookies)
	defer release()
	if busy := countBusy(t, answers); busy != 2 {
		t.Fatalf("six stalled downloads of three accounts: %d refused, want 2", busy)
	}
	// Once they end, downloads work again.
	release()
	r := e.do(req{path: "/api/v1/saves/current", cookie: cookies[0]})
	e.expect(r, 200, "a download after the stalled ones ended")
}

// bigJSON is a gzip file holding a valid save object of about n bytes
// unpacked (a list of zeros), which packs to about a thousandth of that.
func bigJSON(head string, n int) []byte {
	var out bytes.Buffer
	w, _ := gzip.NewWriterLevel(&out, gzip.BestCompression)
	_, _ = io.WriteString(w, `{`+head+`"pad":[0`)
	chunk := []byte(strings.Repeat(",0", 32<<10))
	for written := 0; written < n; written += len(chunk) {
		_, _ = w.Write(chunk)
	}
	_, _ = io.WriteString(w, `]}`)
	_ = w.Close()
	return out.Bytes()
}

func refusedAsHostile(t *testing.T, r *resp, what string) {
	t.Helper()
	if r.StatusCode != 422 || (r.errCode() != "invalid_archive" && r.errCode() != "archive_too_slow") {
		t.Fatalf("%s: %d %s", what, r.StatusCode, r.body)
	}
}

// The reviewer's archive: many valid save names, each a gzip that unpacks to
// a lot of valid JSON. The per-file limit was 128 MiB and nothing summed
// them: 64 such files took 46 s of CPU and were accepted. Here three files
// of 22 MiB: more than 64 MiB together.
func TestUploadUnpackedTotalIsBounded(t *testing.T) {
	e := newEnv(t)
	c := e.account("ana", "external-user")
	files := map[string][]byte{"global-v35": gzipped([]byte(`{"serializedSaveDataVersion": 16}`))}
	for i := range 3 {
		files[fmt.Sprintf("island-v35-c0-l%d", i)] = bigJSON("", 22<<20)
	}
	archive := archiveOf(files, nil)
	refusedAsHostile(t, putSave(e, req{cookie: c}, archive, map[string]string{"If-None-Match": "*"}), "66 MiB unpacked in all")
}

func TestUploadUnpackedFileIsBounded(t *testing.T) {
	e := newEnv(t)
	c := e.account("ben", "external-user")
	archive := archiveOf(map[string][]byte{"global-v35": bigJSON(`"serializedSaveDataVersion": 16, `, 33<<20)}, nil)
	refusedAsHostile(t, putSave(e, req{cookie: c}, archive, map[string]string{"If-None-Match": "*"}), "one file of 33 MiB unpacked")
}

// A check that takes longer than the server's time limit is refused, with a
// code that says so.
func TestUploadCheckHasATimeLimit(t *testing.T) {
	e := newEnv(t)
	e.api.checkTimeout.Store(int64(time.Millisecond))
	c := e.account("cal", "external-user")
	archive := archiveOf(map[string][]byte{"global-v35": bigJSON(`"serializedSaveDataVersion": 16, `, 30<<20)}, nil)
	r := putSave(e, req{cookie: c}, archive, map[string]string{"If-None-Match": "*"})
	if r.StatusCode != 422 || r.errCode() != "archive_too_slow" {
		t.Fatalf("a check over the time limit: %d %s", r.StatusCode, r.body)
	}
}

// stalledUpload starts an upload whose body never ends; close the returned
// function's pipe to let it go.
func (e *env) stalledUpload(cookie string) (stop func()) {
	pr, pw := io.Pipe()
	r, err := http.NewRequest("PUT", e.base+"/api/v1/saves/current", pr)
	if err != nil {
		e.t.Fatal(err)
	}
	r.Host = "k2c.test"
	r.Header.Set("Origin", testOrigin)
	r.Header.Set("Content-Type", "application/octet-stream")
	r.Header.Set("Cookie", CookieName+"="+cookie)
	r.Header.Set("If-None-Match", "*")
	r.Header.Set("X-Forwarded-For", "198.51.100.30")
	done := make(chan struct{})
	go func() {
		defer close(done)
		if res, err := http.DefaultTransport.RoundTrip(r); err == nil {
			res.Body.Close()
		}
	}()
	_, _ = pw.Write([]byte("PK")) // a first few bytes, then nothing
	return func() { _ = pw.CloseWithError(io.ErrUnexpectedEOF); <-done }
}

// Senders that stall do not hold the archive checks: an upload whose body
// has arrived is checked at once.
func TestSlowSendersDoNotHoldTheUploadSlots(t *testing.T) {
	e := newEnv(t)
	a, b, c := e.account("dan", "external-user"), e.account("eva", "external-user"), e.account("fox", "external-user")
	stopA, stopB := e.stalledUpload(a), e.stalledUpload(b)
	defer stopA()
	defer stopB()
	time.Sleep(200 * time.Millisecond) // both are inside the handler
	answer := make(chan *resp, 1)
	go func() {
		answer <- putSave(e, req{cookie: c}, saveArchive("fox"), map[string]string{"If-None-Match": "*"})
	}()
	select {
	case r := <-answer:
		e.expect(r, 201, "an upload while two senders stall")
	case <-time.After(5 * time.Second):
		stopA()
		stopB()
		<-answer
		t.Fatal("an upload waited behind two stalled senders")
	}
}

// Bodies being received are held in memory, so how many may arrive at once
// is bounded too: 4 per account, 8 in all, refused at once beyond.
func TestUploadsBeingReceivedAreBounded(t *testing.T) {
	e := newEnv(t)
	g, h, i := e.account("gil", "external-user"), e.account("hob", "external-user"), e.account("ike", "external-user")
	var stops []func()
	defer func() {
		for _, stop := range stops {
			stop()
		}
	}()
	for range maxReceivingPerAccount {
		stops = append(stops, e.stalledUpload(g))
	}
	time.Sleep(200 * time.Millisecond)
	r := putSave(e, req{cookie: g}, saveArchive("gil"), map[string]string{"If-None-Match": "*"})
	if r.StatusCode != 503 || r.errCode() != "busy" || r.Header.Get("Retry-After") == "" {
		t.Fatalf("a fifth upload of one account: %d %s", r.StatusCode, r.body)
	}
	e.expect(putSave(e, req{cookie: h}, saveArchive("hob"), map[string]string{"If-None-Match": "*"}), 201, "another account")
	for range maxReceiving - maxReceivingPerAccount {
		stops = append(stops, e.stalledUpload(h))
	}
	time.Sleep(200 * time.Millisecond)
	e.expect(putSave(e, req{cookie: i}, saveArchive("ike"), map[string]string{"If-None-Match": "*"}), 503, "a ninth upload in all")
}

func badChecksum(g []byte) []byte {
	var out bytes.Buffer
	w := zip.NewWriter(&out)
	f, _ := w.Create("k2c-save.json")
	fmt.Fprintf(f, `{"format":1,"files":[{"name":"global-v35","sha256":"%s"}]}`, strings.Repeat("ab", 32))
	f, _ = w.Create("Release/global-v35")
	_, _ = f.Write(g)
	_ = w.Close()
	return out.Bytes()
}
