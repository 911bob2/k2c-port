// SPDX-License-Identifier: AGPL-3.0-or-later

package savearchive

import (
	"archive/zip"
	"bytes"
	"encoding/json"
	"strings"
	"testing"
	"unicode/utf8"
)

// FuzzCheck feeds arbitrary bytes to the archive reader: it must never panic
// or hang, must only refuse with an *Error, and an archive it accepts must
// be accepted again (the verdict does not depend on state).
//
//	go test ./internal/savearchive -run '^$' -fuzz FuzzCheck -fuzztime 60s
func FuzzCheck(f *testing.F) {
	files := map[string][]byte{"global-v35": GlobalSave("seed"), "island-v35-c0-l0": gz([]byte(`{"a":[1,2]}`))}
	f.Add(goodArchive(files, nil))
	f.Add(makeArchive([]entry{{Manifest, manifestFor(files, nil)}, {"Release/global-v35", files["global-v35"]}}, zip.Store))
	f.Add([]byte("PK\x05\x06" + strings.Repeat("\x00", 18)))
	f.Add([]byte{})
	lim := DefaultLimits()
	lim.UnpackedBytes = 1 << 20
	f.Fuzz(func(t *testing.T, data []byte) {
		info, err := Check(data, lim)
		if err != nil {
			if _, ok := err.(*Error); !ok {
				t.Fatalf("error of type %T: %v", err, err)
			}
			return
		}
		if _, err := Check(data, lim); err != nil {
			t.Fatalf("accepted once, then refused: %v", err)
		}
		if len(info.Files) == 0 {
			t.Fatal("accepted without files")
		}
	})
}

// FuzzJSON checks the strict scanner against encoding/json: within the depth
// limit and for valid UTF-8 they must agree on what is JSON.
//
//	go test ./internal/savearchive -run '^$' -fuzz FuzzJSON -fuzztime 60s
func FuzzJSON(f *testing.F) {
	for _, s := range []string{`{}`, `[1, 2.5e3, -0, "aé"]`, `{"a": {"b": [true, false, null]}}`, `01`, `NaN`,
		`{"a":1,}`, `"\ud800"`, "\"\xff\"", ` 1 `, `[`, `{"serializedSaveDataVersion": 3}`} {
		f.Add([]byte(s))
	}
	f.Fuzz(func(t *testing.T, data []byte) {
		facts, err := scanJSON(bytes.NewReader(data))
		ours := err == nil
		theirs := json.Valid(data) && utf8.Valid(data) && !bytes.HasPrefix(data, []byte("\xef\xbb\xbf"))
		if err == errDepth || bytes.Count(data, []byte("["))+bytes.Count(data, []byte("{")) > MaxJSONDepth {
			return // depth is ours to limit; encoding/json allows deeper documents
		}
		if hasLongInt(data) {
			return // the integer-length limit is the PC reader's, not encoding/json's
		}
		if ours != theirs {
			t.Fatalf("scanner says %v (%v), encoding/json says %v, for %q", ours, err, theirs, data)
		}
		if ours && facts.topObject != (bytes.TrimLeft(data, " \t\r\n")[0] == '{') {
			t.Fatalf("top-level object misjudged for %q", data)
		}
	})
}

func hasLongInt(data []byte) bool {
	run := 0
	for _, c := range data {
		if c >= '0' && c <= '9' {
			run++
			if run > maxIntDigits {
				return true
			}
		} else {
			run = 0
		}
	}
	return false
}
