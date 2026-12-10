// SPDX-License-Identifier: AGPL-3.0-or-later

package savearchive

// The hostile cases of tests/unit/test_saves_hostile.py, ported: bombs,
// crafted JSON, misleading names.

import (
	"archive/zip"
	"bytes"
	"compress/gzip"
	"context"
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"sort"
	"strings"
	"testing"
	"time"
)

func gz(b []byte) []byte {
	var out bytes.Buffer
	w := gzip.NewWriter(&out)
	_, _ = w.Write(b)
	_ = w.Close()
	return out.Bytes()
}

// GlobalSave is a small global-v35 the reader accepts.
func GlobalSave(marker string) []byte {
	b, _ := json.Marshal(map[string]any{"serializedSaveDataVersion": 16, "campaigns": []any{}, "marker": marker})
	return gz(b)
}

func manifestFor(files map[string][]byte, changes map[string]any) []byte {
	names := make([]string, 0, len(files))
	for n := range files {
		names = append(names, n)
	}
	sort.Strings(names)
	var list []map[string]any
	for _, n := range names {
		d := sha256.Sum256(files[n])
		list = append(list, map[string]any{"name": n, "bytes": len(files[n]), "sha256": hex.EncodeToString(d[:])})
	}
	m := map[string]any{"format": 1, "files": list}
	for k, v := range changes {
		m[k] = v
	}
	b, _ := json.Marshal(m)
	return b
}

type entry struct {
	name string
	data []byte
}

func makeArchive(entries []entry, method uint16) []byte {
	var out bytes.Buffer
	w := zip.NewWriter(&out)
	w.RegisterCompressor(zip.Store, func(w io.Writer) (io.WriteCloser, error) { return nopCloser{w}, nil })
	// Methods this format does not use: the bytes are stored, only the label
	// differs, which is all the reader may look at before refusing.
	for _, m := range []uint16{12, 14} {
		w.RegisterCompressor(m, func(w io.Writer) (io.WriteCloser, error) { return nopCloser{w}, nil })
	}
	for _, e := range entries {
		f, err := w.CreateHeader(&zip.FileHeader{Name: e.name, Method: method})
		if err != nil {
			panic(err)
		}
		_, _ = f.Write(e.data)
	}
	_ = w.Close()
	return out.Bytes()
}

type nopCloser struct{ io.Writer }

func (nopCloser) Close() error { return nil }

func goodArchive(files map[string][]byte, changes map[string]any) []byte {
	entries := []entry{{Manifest, manifestFor(files, changes)}}
	names := make([]string, 0, len(files))
	for n := range files {
		names = append(names, n)
	}
	sort.Strings(names)
	for _, n := range names {
		entries = append(entries, entry{Folder + "/" + n, files[n]})
	}
	return makeArchive(entries, zip.Deflate)
}

func refused(t *testing.T, data []byte, reason string) {
	t.Helper()
	_, err := Check(data, DefaultLimits())
	if err == nil {
		t.Fatalf("accepted; want refusal %q", reason)
	}
	if _, ok := err.(*Error); !ok {
		t.Fatalf("error %T %v is not a refusal", err, err)
	}
	if !strings.Contains(err.Error(), reason) {
		t.Fatalf("refused with %q; want %q", err, reason)
	}
}

func fileRefused(t *testing.T, name string, raw []byte, reason string, lim Limits) {
	t.Helper()
	_, err := InspectFile(name, raw, lim)
	if err == nil || !strings.Contains(err.Error(), reason) {
		t.Fatalf("InspectFile(%s, %.40q) = %v; want %q", name, raw, err, reason)
	}
}

func TestAGoodArchiveIsAccepted(t *testing.T) {
	files := map[string][]byte{"global-v35": GlobalSave("x"), "island-v35-c0-l1": gz([]byte(`{"a":1}`))}
	info, err := Check(goodArchive(files, map[string]any{"origin": "pc", "created": "2026-12-05T10:00:00Z"}), DefaultLimits())
	if err != nil {
		t.Fatal(err)
	}
	if len(info.Files) != 2 || info.Origin != "pc" || info.Created != "2026-12-05T10:00:00Z" {
		t.Fatalf("info %+v", info)
	}
	g := info.Files[0]
	if g.Name != GlobalName || g.SaveVersion == nil || *g.SaveVersion != 16 || !g.Compressed || *g.Campaigns != 0 {
		t.Fatalf("global info %+v", g)
	}
	// Plain (not gzip) files are accepted too, like the game accepts them.
	files["global-v35"] = []byte(`{"serializedSaveDataVersion": 3, "campaigns": [{}, {}]}`)
	info, err = Check(goodArchive(files, nil), DefaultLimits())
	if err != nil {
		t.Fatal(err)
	}
	if *info.Files[0].Campaigns != 2 || *info.Files[0].SaveVersion != 3 {
		t.Fatalf("info %+v", info.Files[0])
	}
}

func TestAGzipBombIsRefusedWithoutUnpackingItAll(t *testing.T) {
	lim := DefaultLimits()
	lim.UnpackedBytes = 1 << 20
	bomb := gz(append(bytes.Repeat([]byte(" "), 8<<20), "{}"...))
	if len(bomb) > 16<<10 {
		t.Fatalf("bomb is %d bytes", len(bomb))
	}
	fileRefused(t, "global-v35", bomb, "unpacks to more than", lim)
}

// The server's budget counts every file's unpacked bytes together, gzip or
// plain, and stops reading at the budget.
func TestTheUnpackedBudgetIsSummedOverFiles(t *testing.T) {
	lim := DefaultLimits()
	lim.UnpackedBytes, lim.TotalUnpacked = 1<<20, 2<<20
	pad := func(n int) []byte { return []byte(`{"pad":"` + strings.Repeat("x", n) + `"}`) }
	files := map[string][]byte{"global-v35": GlobalSave("x")}
	for i := range 3 {
		files[fmt.Sprintf("island-v35-c0-l%d", i)] = gz(pad(900 << 10)) // each under the per-file limit
	}
	if _, err := Check(goodArchive(files, nil), lim); err == nil || !strings.Contains(err.Error(), "unpack to more than 2 MiB together") {
		t.Fatalf("three gzip files of 900 KiB with a budget of 2 MiB: %v", err)
	}
	for i := range 3 {
		files[fmt.Sprintf("island-v35-c0-l%d", i)] = pad(900 << 10) // plain files count as they are
	}
	if _, err := Check(goodArchive(files, nil), lim); err == nil || !strings.Contains(err.Error(), "together") {
		t.Fatalf("three plain files of 900 KiB with a budget of 2 MiB: %v", err)
	}
	delete(files, "island-v35-c0-l2")
	if _, err := Check(goodArchive(files, nil), lim); err != nil {
		t.Fatalf("within the budget: %v", err)
	}
	// The server's limits are stricter than the format's.
	s := ServerLimits(4 << 20)
	if s.ArchiveBytes != 4<<20 || s.UnpackedBytes != 32<<20 || s.TotalUnpacked != 64<<20 || s.Files != MaxFiles {
		t.Fatalf("server limits %+v", s)
	}
}

func TestACheckGivesUpWhenItsTimeIsUp(t *testing.T) {
	data := goodArchive(map[string][]byte{"global-v35": GlobalSave("x")}, nil)
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	if _, err := CheckContext(ctx, data, DefaultLimits()); !errors.Is(err, ErrTooSlow) {
		t.Fatalf("a check after its time: %v", err)
	}
	// Ended while unpacking a large file.
	big := gz(append([]byte(`{"serializedSaveDataVersion": 16, "pad": "`), append(bytes.Repeat([]byte("x"), 64<<20), `"}`...)...))
	ctx, cancel = context.WithTimeout(context.Background(), time.Millisecond)
	defer cancel()
	started := time.Now()
	if _, err := CheckContext(ctx, goodArchive(map[string][]byte{"global-v35": big}, nil), DefaultLimits()); !errors.Is(err, ErrTooSlow) {
		t.Fatalf("a long check: %v", err)
	}
	if d := time.Since(started); d > 2*time.Second {
		t.Fatalf("the check stopped only after %v", d)
	}
}

func TestDeepNestingIsRefusedNotCrashedOn(t *testing.T) {
	for _, depth := range []int{300, 5000, 200000} {
		arrays := []byte(strings.Repeat("[", depth) + strings.Repeat("]", depth))
		fileRefused(t, "global-v35", gz(arrays), "not a save file", DefaultLimits())
		objects := []byte(strings.Repeat(`{"a":`, depth) + "1" + strings.Repeat("}", depth))
		fileRefused(t, "global-v35", gz(objects), "nested too deeply", DefaultLimits())
	}
}

func TestNestingUpToTheLimitIsFine(t *testing.T) {
	depth := MaxJSONDepth - 1
	body := `{"serializedSaveDataVersion": 3, "a":` + strings.Repeat("[", depth) + strings.Repeat("]", depth) + "}"
	fi, err := InspectFile("global-v35", gz([]byte(body)), DefaultLimits())
	if err != nil || *fi.SaveVersion != 3 {
		t.Fatalf("%v %+v", err, fi)
	}
	body = `{"a":` + strings.Repeat("[", depth+1) + strings.Repeat("]", depth+1) + "}"
	fileRefused(t, "global-v35", gz([]byte(body)), "nested too deeply", DefaultLimits())
}

func TestJSONThatOnlySomeReadersAcceptIsRefused(t *testing.T) {
	for _, body := range []string{`{"a": NaN}`, `{"a": Infinity}`, `{"a": -Infinity}`, `{"a": +1}`, `{"a": 01}`,
		"{\"a\": \"tab\there\"}", `{"a": "\u+041"}`, `{'a': 1}`, `{"a": 1,}`, `{"a": 1} x`,
		"\xef\xbb\xbf{\"a\": 1}", "{\"a\": \"\xff\"}", `[]`, `"text"`, `1`,
		// More of the same kind.
		`{"a": 1.}`, `{"a": .5}`, `{"a": 1e}`, `{"a": -}`, `{"a": tru}`, `{"a" 1}`, `{"a": [1,]}`, `{"a": [,1]}`,
		"{\"a\": \"\xed\xa0\x80\"}", "{\"a\": \"\xc0\xaf\"}", `{"a": "\x"}`, `{"a": 1}{}`, ``, `   `,
		`{"a": "9"`, `{"n": ` + strings.Repeat("9", 4301) + `}`,
	} {
		fileRefused(t, "global-v35", gz([]byte(body)), "not a save file", DefaultLimits())
	}
}

func TestJSONTheReadersAcceptIsAccepted(t *testing.T) {
	for _, body := range []string{`{}`, ` {"a": -0.5e+10, "b": [true, false, null], "c": "é\ud800\"\\\/"} `,
		"{\"\xc3\xa9\": \"\xef\xbf\xbd\"}", `{"n": ` + strings.Repeat("9", 4300) + `}`, `{"x": 1E400}`,
		"\r\n\t{\"a\":0}\n"} {
		if _, err := InspectFile("global-v34", gz([]byte(body)), DefaultLimits()); err != nil {
			t.Errorf("%q refused: %v", body, err)
		}
	}
}

func TestAVersionNamedTwiceIsRefused(t *testing.T) {
	fileRefused(t, "global-v35", gz([]byte(`{"serializedSaveDataVersion": 99, "serializedSaveDataVersion": 1}`)),
		"appears twice", DefaultLimits())
	// Escapes do not hide it: the PC reader compares decoded keys.
	fileRefused(t, "global-v35", gz([]byte(`{"serializedSaveDataVersion": 1, "serializedSaveDataVersion": 1}`)),
		"appears twice", DefaultLimits())
	// Only the top level counts.
	if _, err := InspectFile("global-v35", gz([]byte(`{"a": {"serializedSaveDataVersion": 1, "serializedSaveDataVersion": 2}}`)), DefaultLimits()); err != nil {
		t.Fatal(err)
	}
}

func TestAVersionThatIsNotAWholeNumberIsRefused(t *testing.T) {
	for _, v := range []string{"1.5", "1e1", `"3"`, "true", "null", "[1]"} {
		fileRefused(t, "global-v35", gz([]byte(`{"serializedSaveDataVersion": `+v+`}`)), "no usable save version", DefaultLimits())
	}
}

func TestOnlyTheFileTheGameLoadsCarriesTheVersionRule(t *testing.T) {
	future := gz([]byte(`{"serializedSaveDataVersion": 99}`))
	fileRefused(t, "global-v35", future, "newer game version", DefaultLimits())
	fileRefused(t, "global-v35", gz([]byte(`{"serializedSaveDataVersion": 123456789012345678901234567890}`)), "newer game version", DefaultLimits())
	fi, err := InspectFile("global-v34", future, DefaultLimits())
	if err != nil || fi.SaveVersion != nil {
		t.Fatalf("%v %+v", err, fi)
	}
	for _, v := range []string{"-3", "0", "16"} {
		if _, err := InspectFile("global-v35", gz([]byte(`{"serializedSaveDataVersion": `+v+`}`)), DefaultLimits()); err != nil {
			t.Errorf("version %s refused: %v", v, err)
		}
	}
	// A missing version reads as 0, as in the PC reader.
	fi, err = InspectFile("global-v35", gz([]byte(`{}`)), DefaultLimits())
	if err != nil || *fi.SaveVersion != 0 {
		t.Fatalf("%v %+v", err, fi)
	}
}

func TestOverlongNamesAreNotSaveNames(t *testing.T) {
	for _, name := range []string{"global-v" + strings.Repeat("9", 5), "island-v35-c" + strings.Repeat("1", 5) + "-l0",
		"global-v35 ", " global-v35", "GLOBAL-V35", "global-v٣٥", "global-v35\n", "../global-v35", ""} {
		if IsSaveName(name) {
			t.Errorf("%q is a save name", name)
		}
	}
	for _, name := range []string{"global-v35", "demo-global-v1", "island-v35-c0-l12", "island-v35-ch123456-l0"} {
		if !IsSaveName(name) {
			t.Errorf("%q is not a save name", name)
		}
	}
}

func TestEmptyAndOversizedFiles(t *testing.T) {
	fileRefused(t, "global-v35", nil, "is empty", DefaultLimits())
	lim := DefaultLimits()
	lim.FileBytes = 10
	fileRefused(t, "global-v35", []byte(`{"a": "0123456789"}`), "too large", lim)
	fileRefused(t, "global-v35", []byte{0x1f, 0x8b, 1, 2, 3}, "not a save file", DefaultLimits())
	// A damaged gzip stream (CRC) is refused.
	g := gz([]byte(`{"a": 1}`))
	g[len(g)-6] ^= 0xff
	fileRefused(t, "global-v35", g, "not a save file", DefaultLimits())
}

func TestASaveSetTheGameWouldNotLoadIsRefused(t *testing.T) {
	for _, name := range []string{"demo-global-v35", "global-v34", "global-v035", "global-v36"} {
		refused(t, goodArchive(map[string][]byte{name: GlobalSave("")}, nil), "there is no global-v35")
	}
}

func TestAZipBombIsRefusedByItsDeclaredSizes(t *testing.T) {
	files := map[string][]byte{"global-v35": GlobalSave("")}
	packed := makeArchive([]entry{{Manifest, manifestFor(files, nil)},
		{"Release/global-v35", make([]byte, MaxFileBytes+1)}}, zip.Deflate)
	if len(packed) > 64<<10 {
		t.Fatalf("bomb is %d bytes", len(packed))
	}
	refused(t, packed, "too large")
}

func TestManyLargeEntriesAreRefusedBeforeAnyIsUnpacked(t *testing.T) {
	files := map[string][]byte{"global-v35": GlobalSave("")}
	for i := 0; i < 8; i++ {
		files[fmt.Sprintf("island-v35-c%d-l0", i)] = []byte("x")
	}
	entries := []entry{{Manifest, manifestFor(files, nil)}}
	for n := range files {
		entries = append(entries, entry{"Release/" + n, make([]byte, 12<<20)})
	}
	refused(t, makeArchive(entries, zip.Deflate), "too large")
}

func TestAnEntryThatLiesAboutItsSizeIsRefused(t *testing.T) {
	files := map[string][]byte{"global-v35": GlobalSave("")}
	packed := goodArchive(files, nil)
	// Patch the uncompressed size of the last entry (the save) in the central directory to 1.
	end := bytes.LastIndex(packed, []byte("PK\x05\x06"))
	pos := bytes.LastIndex(packed[:end], []byte("PK\x01\x02"))
	binary.LittleEndian.PutUint32(packed[pos+24:], 1)
	if _, err := Check(packed, DefaultLimits()); err == nil {
		t.Fatal("accepted")
	}
}

func TestTooManyFilesAreRefused(t *testing.T) {
	files := map[string][]byte{"global-v35": GlobalSave("")}
	for i := 0; i <= MaxFiles; i++ {
		files[fmt.Sprintf("island-v35-c%d-l0", i)] = gz([]byte("{}"))
	}
	refused(t, goodArchive(files, nil), "too many files")
}

func TestAnOversizedManifestIsRefused(t *testing.T) {
	files := map[string][]byte{"global-v35": GlobalSave("")}
	padded := manifestFor(files, map[string]any{"padding": strings.Repeat("x", MaxManifestBytes+1)})
	refused(t, makeArchive([]entry{{Manifest, padded}, {"Release/global-v35", files["global-v35"]}}, zip.Deflate), "too large")
}

func TestAManifestFormatThatOnlyLooksLikeOneIsRefused(t *testing.T) {
	files := map[string][]byte{"global-v35": GlobalSave("")}
	for _, v := range []any{1.5, true, "1", []int{1}, nil, json.RawMessage("1.0"), json.RawMessage("1e0"), 2} {
		refused(t, goodArchive(files, map[string]any{"format": v}), "unsupported archive format")
	}
}

func TestADeeplyNestedManifestIsRefusedNotCrashedOn(t *testing.T) {
	files := map[string][]byte{"global-v35": GlobalSave("")}
	m := []byte(`{"format": 1, "x": ` + strings.Repeat("[", 100000) + strings.Repeat("]", 100000) + `, "files": []}`)
	refused(t, makeArchive([]entry{{Manifest, m}, {"Release/global-v35", files["global-v35"]}}, zip.Deflate), "not readable")
}

func TestMalformedManifestEntries(t *testing.T) {
	raw := GlobalSave("")
	d := sha256.Sum256(raw)
	sum := hex.EncodeToString(d[:])
	for _, m := range []string{
		`{"format": 1}`,
		`{"format": 1, "files": []}`,
		`{"format": 1, "files": {}}`,
		`{"format": 1, "files": [null]}`,
		`{"format": 1, "files": [{"name": 1, "sha256": "` + sum + `"}]}`,
		`{"format": 1, "files": [{"name": "global-v35"}]}`,
		`{"format": 1, "files": [{"name": "../global-v35", "sha256": "` + sum + `"}]}`,
		`{"format": 1, "files": [{"name": "global-v35", "sha256": "` + sum + `"}, {"name": "global-v35", "sha256": "` + sum + `"}]}`,
		`{"format": 1, "files": [{"name": "global-v35", "sha256": "` + strings.Repeat("0", 64) + `"}]}`,
		`[]`,
	} {
		if _, err := Check(makeArchive([]entry{{Manifest, []byte(m)}, {"Release/global-v35", raw}}, zip.Deflate), DefaultLimits()); err == nil {
			t.Errorf("manifest %s accepted", m)
		}
	}
	// An upper-case checksum is fine, as in the PC reader.
	m := `{"format": 1, "files": [{"name": "global-v35", "sha256": "` + strings.ToUpper(sum) + `"}]}`
	if _, err := Check(makeArchive([]entry{{Manifest, []byte(m)}, {"Release/global-v35", raw}}, zip.Deflate), DefaultLimits()); err != nil {
		t.Error(err)
	}
}

func TestNamesAreComparedAsTheArchiveStoresThem(t *testing.T) {
	raw := GlobalSave("")
	man := manifestFor(map[string][]byte{"global-v35": raw}, nil)
	for _, stored := range []string{"Release\\global-v35", "Release/global-v35\x00.txt", "release/global-v35",
		"Release//global-v35", "./Release/global-v35", "Release/global-v35/", "/Release/global-v35"} {
		if _, err := Check(makeArchive([]entry{{Manifest, man}, {stored, raw}}, zip.Deflate), DefaultLimits()); err == nil {
			t.Errorf("%q accepted", stored)
		}
	}
	// Extra entries and missing entries.
	if _, err := Check(makeArchive([]entry{{Manifest, man}, {"Release/global-v35", raw}, {"readme.txt", []byte("hi")}}, zip.Deflate), DefaultLimits()); err == nil {
		t.Error("an extra entry was accepted")
	}
	if _, err := Check(makeArchive([]entry{{Manifest, man}}, zip.Deflate), DefaultLimits()); err == nil {
		t.Error("a missing entry was accepted")
	}
	if _, err := Check(makeArchive([]entry{{Manifest, man}, {"Release/global-v35", raw}, {"Release/global-v35", raw}}, zip.Deflate), DefaultLimits()); err == nil {
		t.Error("a doubled entry was accepted")
	}
	refused(t, makeArchive([]entry{{"Release/global-v35", raw}}, zip.Deflate), "has no k2c-save.json")
}

func TestALocalNameThatDiffersFromTheDirectoryIsRefused(t *testing.T) {
	packed := goodArchive(map[string][]byte{"global-v35": GlobalSave("")}, nil)
	// Rename the save entry in its local header only (same length).
	i := bytes.Index(packed, []byte("PK\x03\x04"+""))
	for i >= 0 {
		n := int(binary.LittleEndian.Uint16(packed[i+26:]))
		if string(packed[i+30:i+30+n]) == "Release/global-v35" {
			copy(packed[i+30:], "Release/global-v36")
			break
		}
		j := bytes.Index(packed[i+4:], []byte("PK\x03\x04"))
		if j < 0 {
			t.Fatal("no local header found")
		}
		i += 4 + j
	}
	refused(t, packed, "not a save archive")
}

func TestTrailingBytesAndPrefixes(t *testing.T) {
	packed := goodArchive(map[string][]byte{"global-v35": GlobalSave("")}, nil)
	if _, err := Check(append(append([]byte{}, packed...), "junk"...), DefaultLimits()); err == nil {
		t.Error("trailing bytes accepted")
	}
	if _, err := Check(nil, DefaultLimits()); err == nil {
		t.Error("an empty file accepted")
	}
	if _, err := Check([]byte("PK\x05\x06"+strings.Repeat("\x00", 18)), DefaultLimits()); err == nil {
		t.Error("an empty archive accepted")
	}
}

func TestPackingMethodsTheAppCannotReadAreRefused(t *testing.T) {
	files := map[string][]byte{"global-v35": GlobalSave("")}
	entries := []entry{{Manifest, manifestFor(files, nil)}, {"Release/global-v35", files["global-v35"]}}
	for _, m := range []uint16{12, 14} {
		refused(t, makeArchive(entries, m), "not a save archive")
	}
}

func TestAnEncryptedEntryIsRefused(t *testing.T) {
	packed := goodArchive(map[string][]byte{"global-v35": GlobalSave("")}, nil)
	end := bytes.LastIndex(packed, []byte("PK\x05\x06"))
	pos := bytes.LastIndex(packed[:end], []byte("PK\x01\x02"))
	packed[pos+8] |= 1
	refused(t, packed, "not a save archive")
}

func TestAFileTooLargeToBeAnArchiveIsRefusedUnread(t *testing.T) {
	lim := DefaultLimits()
	lim.ArchiveBytes = 100
	_, err := Check(make([]byte, 101), lim)
	if err == nil || !strings.Contains(err.Error(), "too large to be a save archive") {
		t.Fatal(err)
	}
}
