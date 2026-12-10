// SPDX-License-Identifier: AGPL-3.0-or-later

package savearchive

// The summary read from the global save, against the rules of the Android
// app's SaveSummary.java: hand-written expectations for each rule and for
// hostile shapes, and a straightforward port of the Java code on a parsed
// tree (treeSummary) compared with the streaming reader on generated
// documents. summary_java_test.go runs the Java code itself on the same
// inputs when a JDK is installed.

import (
	"bytes"
	"encoding/json"
	"fmt"
	"math/big"
	"math/rand"
	"strconv"
	"strings"
	"testing"
)

// javaJSON writes a summary exactly as SaveSummary.json does ("null" for
// none), so that the two can be compared as text.
func javaJSON(s *Summary) string {
	if s == nil {
		return "null"
	}
	var b strings.Builder
	b.WriteString(`{"kingdoms": [`)
	for i, k := range s.Kingdoms {
		if i > 0 {
			b.WriteString(", ")
		}
		fmt.Fprintf(&b, `{"slot": %d, "kind": "%s"`, k.Slot, k.Kind)
		if k.Day != nil {
			fmt.Fprintf(&b, `, "day": %d`, *k.Day)
		}
		if k.Island != nil {
			fmt.Fprintf(&b, `, "island": %d`, *k.Island)
		}
		fmt.Fprintf(&b, `, "cheated": %t}`, k.Cheated)
	}
	b.WriteString("]}")
	return b.String()
}

// summaryOf checks an archive holding raw as its global save and returns
// its summary as javaJSON writes it; "refused" when the check refuses it.
func summaryOf(t *testing.T, raw []byte) string {
	t.Helper()
	info, err := Check(goodArchive(map[string][]byte{GlobalName: raw}, nil), DefaultLimits())
	if err != nil {
		return "refused"
	}
	return javaJSON(info.Summary)
}

func nested(open, inner, close string, n int) string {
	return strings.Repeat(open, n) + inner + strings.Repeat(close, n)
}

// halfOfSmallest is 2^-1075 written out in full: half the smallest double.
// A value of exactly this rounds to 0 (to even), anything above it to the
// smallest double.
func halfOfSmallest() string {
	r := new(big.Rat).SetFrac(big.NewInt(1), new(big.Int).Lsh(big.NewInt(1), 1075))
	s := strings.TrimRight(r.FloatString(1100), "0") // "0.000...247..."
	return s
}

type summaryCase struct {
	name   string
	global string // the global save's JSON
	want   string // as SaveSummary.json writes it, or "refused"
	// javaGives, when set, is what SaveSummary.java gives instead (a bug in
	// the Java code; the server's answer is the one in want).
	javaGives string
}

func played(passed int, extra string) string {
	return fmt.Sprintf(`{"totalGameDays": %d, "playTimeDays": %d.5%s}`, passed, passed, extra)
}

func campaignDays(field string) string {
	return `{"campaigns": [{"totalGameDays": ` + field + `, "playTimeDays": 1.0}]}`
}

func playTime(field string) string {
	return `{"campaigns": [{"totalGameDays": 0, "playTimeDays": ` + field + `}]}`
}

func island(field string) string {
	return `{"campaigns": [{"totalGameDays": 4, "currentLand": ` + field + `}]}`
}

func hintsOf(field string) string {
	return `{"campaigns": [{"totalGameDays": 4, "shownOracleHints": ` + field + `}]}`
}

const (
	none  = `{"kingdoms": []}`
	day5  = `{"kingdoms": [{"slot": 0, "kind": "campaign", "day": 5, "cheated": false}]}`
	day1  = `{"kingdoms": [{"slot": 0, "kind": "campaign", "day": 1, "cheated": false}]}`
	mark5 = `{"kingdoms": [{"slot": 0, "kind": "campaign", "day": 5, "cheated": true}]}`
)

func summaryCases() []summaryCase {
	half := halfOfSmallest()
	below := half[:len(half)-1] + "4" // the last digit of 2^-1075 is 5
	cases := []summaryCase{
		// The rules.
		{"a new kingdom", `{"serializedSaveDataVersion": 16, "campaigns": [{"totalGameDays": 0, "playTimeDays": 0.0, "currentLand": 0, "shownOracleHints": []}], "challenges": []}`, none, ""},
		{"its first day, played", `{"campaigns": [{"totalGameDays": 0, "playTimeDays": 0.25, "currentLand": 0}]}`,
			`{"kingdoms": [{"slot": 0, "kind": "campaign", "day": 1, "island": 0, "cheated": false}]}`, ""},
		{"a played campaign", `{"serializedSaveDataVersion": 16, "campaigns": [` + played(40, `, "currentLand": 2, "shownOracleHints": ["x", "k2c.cheated"]`) + `, {"totalGameDays": 0, "playTimeDays": 0.0}]}`,
			`{"kingdoms": [{"slot": 0, "kind": "campaign", "day": 41, "island": 2, "cheated": true}]}`, ""},
		{"campaigns with gaps", `{"campaigns": [` + played(40, `, "currentLand": 2`) + `, {}, {"totalGameDays": 0, "playTimeDays": 0}, null, "x", [], ` +
			played(6, `, "currentLand": 0, "shownOracleHints": ["k2c.cheated"]`) + `, {"totalGameDays": 3}]}`,
			`{"kingdoms": [{"slot": 0, "kind": "campaign", "day": 41, "island": 2, "cheated": false}, ` +
				`{"slot": 6, "kind": "campaign", "day": 7, "island": 0, "cheated": true}, {"slot": 7, "kind": "campaign", "day": 4, "cheated": false}]}`, ""},
		{"challenges", `{"challenges": [{"challengeId": 4, "totalGameDays": 2, "playTimeDays": 2.5, "currentLand": 3}, {"challengeId": 1000, "totalGameDays": 2}, ` +
			`{"challengeId": -1, "totalGameDays": 2}, {"challengeId": "5", "totalGameDays": 2}, {"challengeId": 6.0, "totalGameDays": 2}, {"totalGameDays": 2}, ` +
			`{"challengeId": 7, "totalGameDays": 0, "playTimeDays": 0}, {"challengeId": 999, "totalGameDays": 1, "shownOracleHints": ["k2c.cheated"]}, 12], ` +
			`"campaigns": [` + played(9, ``) + `]}`,
			`{"kingdoms": [{"slot": 0, "kind": "campaign", "day": 10, "cheated": false}, {"slot": 4, "kind": "challenge", "day": 3, "cheated": false}, ` +
				`{"slot": 999, "kind": "challenge", "day": 2, "cheated": true}]}`, ""},
		{"no campaigns or challenges", `{"serializedSaveDataVersion": 16}`, none, ""},
		{"no days in the kingdoms", `{"campaigns": [{"playTimeDays": 5, "currentLand": 1}], "challenges": [{"challengeId": 1, "playTimeDays": 5}]}`, none, ""},
		{"an empty object", `{}`, none, ""},
		{"a plain file", `{"campaigns":[{"totalGameDays":4}]}`, day5, ""},

		// Huge and odd numbers.
		{"the last day the API takes", campaignDays("999999"), `{"kingdoms": [{"slot": 0, "kind": "campaign", "day": 1000000, "cheated": false}]}`, ""},
		{"a day past it", campaignDays("1000000"), `{"kingdoms": [{"slot": 0, "kind": "campaign", "cheated": false}]}`, ""},
		// (SaveSummary.java once added one before comparing here and sent the smallest Long as the day.)
		{"the largest Long", campaignDays("9223372036854775807"), `{"kingdoms": [{"slot": 0, "kind": "campaign", "cheated": false}]}`, ""},
		{"past the largest Long", campaignDays("9223372036854775808"), none, ""},
		{"the smallest Long", campaignDays("-9223372036854775808"), none, ""},
		{"a fraction", campaignDays("4.0"), none, ""},
		{"an exponent", campaignDays("4e0"), none, ""},
		{"minus zero", campaignDays("-0"), day1, ""},
		{"minus one", campaignDays("-1"), none, ""},
		{"4300 digits", campaignDays("1" + strings.Repeat("0", 4299)), none, ""},
		{"4301 digits", campaignDays("1" + strings.Repeat("0", 4300)), "refused", ""},
		{"a string day", campaignDays(`"4"`), none, ""},
		{"true", campaignDays(`true`), none, ""},
		{"null", campaignDays(`null`), none, ""},
		{"island 99", island("99"), `{"kingdoms": [{"slot": 0, "kind": "campaign", "day": 5, "island": 99, "cheated": false}]}`, ""},
		{"island 100", island("100"), day5, ""},
		{"island -1", island("-1"), day5, ""},
		{"island -0", island("-0"), `{"kingdoms": [{"slot": 0, "kind": "campaign", "day": 5, "island": 0, "cheated": false}]}`, ""},
		{"island 2.0", island("2.0"), day5, ""},
		{"island a string", island(`"2"`), day5, ""},
		{"island past a Long", island("18446744073709551618"), day5, ""},
		{"play time below the smallest double", playTime("1e-400"), none, ""},
		{"play time the smallest double", playTime("4.9e-324"), day1, ""},
		{"play time just over half of it", playTime("2.4703282292062328e-324"), day1, ""},
		{"play time just under half of it", playTime("2.4703282292062327e-324"), none, ""},
		{"play time exactly half of it", playTime(half), none, ""},
		{"play time one digit under half", playTime(below), none, ""},
		{"play time over half by a far digit", playTime(half + strings.Repeat("0", 200) + "1"), day1, ""},
		{"play time half, with an exponent", playTime("0." + strings.TrimLeft(half[2:], "0") + "e-323"), none, ""},
		{"play time over half, with an exponent", playTime("0.000" + strings.TrimLeft(half[2:], "0") + "1e-320"), day1, ""},
		{"play time 1e-301 written out", playTime("0." + strings.Repeat("0", 300) + "1"), day1, ""},
		{"play time 1e-1001 written out", playTime("0." + strings.Repeat("0", 1000) + "1"), none, ""},
		{"play time infinite", playTime("1e99999"), day1, ""},
		{"play time an exponent past a Long", playTime("1e99999999999999999999999"), day1, ""},
		{"play time a tiny exponent past a Long", playTime("1e-99999999999999999999999"), none, ""},
		{"play time 0e99999", playTime("0e99999"), none, ""},
		{"play time minus zero", playTime("-0.0"), none, ""},
		{"play time negative", playTime("-5"), none, ""},
		{"play time past a Long", playTime("1" + strings.Repeat("0", 400)), day1, ""},
		{"play time 0.0e5", playTime("0.000e5"), none, ""},
		{"play time a long fraction", playTime("0." + strings.Repeat("0", 5000) + strings.Repeat("7", 3000) + "e5100"), day1, ""},
		{"play time a string", playTime(`"1"`), none, ""},
		{"play time an array", playTime(`[1]`), none, ""},
		{"play time an object", playTime(`{"a": 1}`), none, ""},
		{"play time true", playTime(`true`), none, ""},

		// Wrong types and duplicates.
		{"campaigns an object", `{"campaigns": {"0": {"totalGameDays": 4}}}`, none, ""},
		{"campaigns a string", `{"campaigns": "[{\"totalGameDays\": 4}]"}`, none, ""},
		{"challenges a number", `{"challenges": 5, "campaigns": [{"totalGameDays": 4}]}`, day5, ""},
		{"a member twice: the last counts", `{"campaigns": [{"totalGameDays": 4, "totalGameDays": "x", "playTimeDays": 3}]}`, none, ""},
		{"a member twice, the other way", `{"campaigns": [{"totalGameDays": "x", "totalGameDays": 4}]}`, day5, ""},
		{"campaigns twice: the last counts", `{"campaigns": [{"totalGameDays": 4}], "challenges": [], "campaigns": [{}]}`, none, ""},
		{"campaigns twice, the last not a list", `{"campaigns": [{"totalGameDays": 4}], "campaigns": 7}`, none, ""},
		{"challenges twice", `{"challenges": [{"challengeId": 1, "totalGameDays": 4}], "challenges": [{"challengeId": 2, "totalGameDays": 4}]}`,
			`{"kingdoms": [{"slot": 2, "kind": "challenge", "day": 5, "cheated": false}]}`, ""},
		{"challengeId twice", `{"challenges": [{"challengeId": 1, "totalGameDays": 4, "challengeId": 3000}]}`, none, ""},
		{"escaped member names", `{"c\u0061mpaigns": [{"\u0074otalGameDays": 4, "shownOracleHints": ["k2c\u002echeated"]}]}`, mark5, ""},
		{"the mark twice, the last without", hintsOf(`["k2c.cheated"], "shownOracleHints": []`), day5, ""},
		{"the mark with a space", hintsOf(`["k2c.cheated "]`), day5, ""},
		{"the mark in capitals", hintsOf(`["K2C.cheated"]`), day5, ""},
		{"the mark nested", hintsOf(`[["k2c.cheated"]]`), day5, ""},
		{"the mark as a string", hintsOf(`"k2c.cheated"`), day5, ""},
		{"the mark as a key", hintsOf(`{"k2c.cheated": 1}`), day5, ""},
		{"the mark after other things", hintsOf(`[1, null, {"a": ["k2c.cheated"]}, "k2c.cheated", true]`), mark5, ""},

		// Deep nesting inside the fields read: the top object is depth 1, the
		// list 2, a kingdom 3, so a field may hold 253 levels and an entry of
		// the list 254.
		{"a day nested 253 deep", campaignDays(nested("[", "4", "]", 253)), none, ""},
		{"a day nested 254 deep", campaignDays(nested("[", "4", "]", 254)), "refused", ""},
		{"the mark nested 253 deep", hintsOf(nested("[", `"k2c.cheated"`, "]", 253)), day5, ""},
		{"the mark nested 254 deep", hintsOf(nested("[", `"k2c.cheated"`, "]", 254)), "refused", ""},
		{"an object nested 253 deep", campaignDays(nested(`{"a":`, "4", "}", 253)), none, ""},
		{"a kingdom's other member nested 254 deep", `{"campaigns": [{"totalGameDays": 4, "x": ` + nested("[", "", "]", 254) + `}]}`, "refused", ""},
		{"an entry nested 255 deep", `{"campaigns": [` + nested("[", "", "]", 255) + `]}`, "refused", ""},
		{"an entry nested 254 deep", `{"campaigns": [` + nested("[", "", "]", 254) + `, {"totalGameDays": 4}]}`,
			`{"kingdoms": [{"slot": 1, "kind": "campaign", "day": 5, "cheated": false}]}`, ""},
	}
	// More kingdoms than a summary lists: the campaigns come first.
	var many []string
	for i := 0; i < 40; i++ {
		many = append(many, played(i, ""))
	}
	var want []string
	for i := 0; i < 32; i++ {
		want = append(want, fmt.Sprintf(`{"slot": %d, "kind": "campaign", "day": %d, "cheated": false}`, i, i+1))
	}
	cases = append(cases, summaryCase{"40 campaigns and a challenge",
		`{"challenges": [{"challengeId": 1, "totalGameDays": 1}], "campaigns": [` + strings.Join(many, ", ") + `]}`,
		`{"kingdoms": [` + strings.Join(want, ", ") + `]}`, ""})
	// Slots past 999 are not listed.
	cases = append(cases, summaryCase{"campaigns past slot 999",
		`{"campaigns": [` + strings.Repeat(`{}, `, 999) + played(3, "") + `, ` + played(4, "") + `]}`,
		`{"kingdoms": [{"slot": 999, "kind": "campaign", "day": 4, "cheated": false}]}`, ""})
	return cases
}

func TestSummaryFromTheGlobalSave(t *testing.T) {
	for _, c := range summaryCases() {
		raw := []byte(c.global)
		if c.name != "a plain file" {
			raw = gz(raw)
		}
		if got := summaryOf(t, raw); got != c.want {
			t.Errorf("%s:\n got %.400s\nwant %.400s", c.name, got, c.want)
		}
		if c.want == "refused" {
			continue
		}
		// The port of the Java code on a parsed tree agrees.
		if tree := javaJSON(treeSummary(t, []byte(c.global))); tree != c.want && tree != c.javaGives {
			t.Errorf("%s: the tree port gives %.400s", c.name, tree)
		}
	}
}

func TestSummaryOfAGlobalSaveTooLargeToParse(t *testing.T) {
	// SaveSummary.java does not parse a global save that unpacks to more
	// than 8 MiB; neither does the server, while the check still accepts it.
	pad := func(n int) []byte {
		return []byte(`{"campaigns": [{"totalGameDays": 4}], "pad": "` + strings.Repeat("a", n) + `"}`)
	}
	base := len(pad(0))
	if got := summaryOf(t, gz(pad(summaryParseBytes-base))); got != day5 {
		t.Fatalf("at 8 MiB: %s", got)
	}
	if got := summaryOf(t, gz(pad(summaryParseBytes-base+1))); got != "null" {
		t.Fatalf("past 8 MiB: %s", got)
	}
}

func TestSummaryOnlyForTheGlobalSaveAndOnlyWhenAccepted(t *testing.T) {
	g := gz([]byte(`{"campaigns": [{"totalGameDays": 4}]}`))
	other := gz([]byte(`{"campaigns": [{"totalGameDays": 9}]}`))
	info, err := Check(goodArchive(map[string][]byte{GlobalName: g, "island-v35-c0-l1": other}, nil), DefaultLimits())
	if err != nil {
		t.Fatal(err)
	}
	if javaJSON(info.Summary) != day5 {
		t.Fatalf("summary %s", javaJSON(info.Summary))
	}
	// The summary is not part of the archive's description.
	b, _ := json.Marshal(info)
	if bytes.Contains(b, []byte("ummary")) || bytes.Contains(b, []byte("ingdoms")) {
		t.Fatalf("%s", b)
	}
	// A global save the check refuses (here: a newer save version) gives
	// nothing, even though its kingdoms were read.
	newer := gz([]byte(`{"campaigns": [{"totalGameDays": 4}], "serializedSaveDataVersion": 17}`))
	if info, err := Check(goodArchive(map[string][]byte{GlobalName: newer}, nil), DefaultLimits()); err == nil || info != nil {
		t.Fatalf("accepted: %v", err)
	}
	// So does a refusal of another file after the global save was read.
	bad := gz([]byte(`{"a": NaN}`))
	if info, err := Check(goodArchive(map[string][]byte{GlobalName: g, "island-v35-c0-l1": bad}, nil), DefaultLimits()); err == nil || info != nil {
		t.Fatalf("accepted: %v", err)
	}
}

// treeSummary is SaveSummary.json ported line by line onto a parsed tree, as
// a second reference for the streaming reader. Numbers are read as MiniJson
// reads them: an integer literal that fits a Long is one (int64 here),
// anything else a double.
func treeSummary(t *testing.T, doc []byte) *Summary {
	t.Helper()
	dec := json.NewDecoder(bytes.NewReader(doc))
	dec.UseNumber()
	var parsed any
	if err := dec.Decode(&parsed); err != nil {
		t.Fatalf("not JSON: %v", err)
	}
	save, ok := parsed.(map[string]any)
	if !ok {
		return nil
	}
	asLong := func(v any) (int64, bool) {
		n, ok := v.(json.Number)
		if !ok || strings.ContainsAny(string(n), ".eE") {
			return 0, false
		}
		x, err := strconv.ParseInt(string(n), 10, 64)
		return x, err == nil
	}
	var rows []Kingdom
	row := func(entry any, slot int, kind string) {
		kingdom, ok := entry.(map[string]any)
		if !ok {
			return
		}
		passed, ok := asLong(kingdom["totalGameDays"])
		if !ok || passed < 0 {
			return
		}
		wasPlayed := passed > 0
		if n, ok := kingdom["playTimeDays"].(json.Number); ok {
			f, _ := strconv.ParseFloat(string(n), 64)
			wasPlayed = wasPlayed || f > 0
		}
		if !wasPlayed {
			return
		}
		k := Kingdom{Slot: slot, Kind: kind}
		// As in the Java code: compared before the one is added, so the
		// largest Long gives no day (see "the largest Long" in summaryCases).
		if passed <= 999_999 {
			d := int(passed + 1)
			k.Day = &d
		}
		if land, ok := asLong(kingdom["currentLand"]); ok && kind == "campaign" && land >= 0 && land <= 99 {
			i := int(land)
			k.Island = &i
		}
		if hints, ok := kingdom["shownOracleHints"].([]any); ok {
			for _, h := range hints {
				if h == "k2c.cheated" {
					k.Cheated = true
				}
			}
		}
		rows = append(rows, k)
	}
	if list, ok := save["campaigns"].([]any); ok {
		for slot := 0; slot < len(list) && slot <= 999; slot++ {
			row(list[slot], slot, "campaign")
		}
	}
	if list, ok := save["challenges"].([]any); ok {
		for _, c := range list {
			m, ok := c.(map[string]any)
			if !ok {
				continue
			}
			if id, ok := asLong(m["challengeId"]); ok && id >= 0 && id <= 999 {
				row(c, int(id), "challenge")
			}
		}
	}
	if len(rows) > MaxKingdoms {
		rows = rows[:MaxKingdoms]
	}
	if rows == nil {
		rows = []Kingdom{}
	}
	return &Summary{Kingdoms: rows}
}

// randomGlobal writes a global save of random shape around the members the
// summary reads: duplicates, wrong types, odd numbers, nesting.
func randomGlobal(r *rand.Rand) string {
	numbers := []string{"0", "-0", "1", "-1", "4", "40", "99", "100", "999", "1000", "999999", "1000000",
		"9223372036854775807", "9223372036854775808", "-9223372036854775808", "18446744073709551616",
		"0.0", "-0.0", "0.5", "2.5", "1e2", "1E-2", "4.0", "1e-400", "4.9e-324", "2.4703282292062328e-324",
		"2.4703282292062327e-324", "1e400", "0e7", "1" + strings.Repeat("0", 30), "0." + strings.Repeat("0", 400) + "1"}
	var value func(depth int) string
	value = func(depth int) string {
		switch n := r.Intn(14); {
		case n < 6:
			return numbers[r.Intn(len(numbers))]
		case n == 6:
			return `"k2c.cheated"`
		case n == 7:
			return []string{`"4"`, `"x"`, `""`, `"k2c\u002echeated"`, `"\ud800"`}[r.Intn(5)]
		case n == 8:
			return []string{"true", "false", "null"}[r.Intn(3)]
		case n <= 11 && depth < 6:
			k := r.Intn(4)
			parts := make([]string, k)
			for i := range parts {
				parts[i] = value(depth + 1)
			}
			return "[" + strings.Join(parts, ", ") + "]"
		case depth < 6:
			return kingdom(r, value, depth+1)
		}
		return "7"
	}
	list := func(depth int) string {
		if r.Intn(8) == 0 {
			return value(depth)
		}
		k := r.Intn(8)
		parts := make([]string, k)
		for i := range parts {
			if r.Intn(5) == 0 {
				parts[i] = value(depth + 1)
			} else {
				parts[i] = kingdom(r, value, depth+1)
			}
		}
		return "[" + strings.Join(parts, ", ") + "]"
	}
	var members []string
	for i := r.Intn(5); i >= 0; i-- {
		switch r.Intn(4) {
		case 0, 1:
			members = append(members, `"campaigns": `+list(1))
		case 2:
			members = append(members, `"challenges": `+list(1))
		default:
			members = append(members, `"other": `+value(1))
		}
	}
	return "{" + strings.Join(members, ", ") + "}"
}

func kingdom(r *rand.Rand, value func(int) string, depth int) string {
	keys := []string{"totalGameDays", "playTimeDays", "currentLand", "challengeId", "shownOracleHints", "other", "totalGameDays"}
	var members []string
	for i := r.Intn(7); i > 0; i-- {
		key := keys[r.Intn(len(keys))]
		v := value(depth)
		switch {
		case key == "totalGameDays" && r.Intn(2) == 0:
			v = strconv.Itoa(r.Intn(60) - 5)
		case key == "currentLand" && r.Intn(2) == 0:
			v = strconv.Itoa(r.Intn(110) - 5)
		case key == "challengeId" && r.Intn(2) == 0:
			v = strconv.Itoa(r.Intn(1010) - 5)
		case key == "shownOracleHints" && r.Intn(2) == 0:
			v = `["a", "k2c.cheated"]`
		}
		members = append(members, strconv.Quote(key)+": "+v)
	}
	return "{" + strings.Join(members, ", ") + "}"
}

// TestSummaryStreamAgainstTheTree compares the streaming reader with the
// tree port on generated documents.
func TestSummaryStreamAgainstTheTree(t *testing.T) {
	r := rand.New(rand.NewSource(35))
	var rows, days, islands, marks, challenges int
	for i := 0; i < 3000; i++ {
		doc := randomGlobal(r)
		sum := &summaryScan{}
		if _, err := scanJSONSummary(strings.NewReader(doc), sum); err != nil {
			t.Fatalf("generated document refused (%v): %s", err, doc)
		}
		got := sum.result()
		stream, tree := javaJSON(got), javaJSON(treeSummary(t, []byte(doc)))
		if stream != tree {
			t.Fatalf("for %s\nstream %s\n  tree %s", doc, stream, tree)
		}
		for _, k := range got.Kingdoms {
			rows++
			if k.Day != nil {
				days++
			}
			if k.Island != nil {
				islands++
			}
			if k.Cheated {
				marks++
			}
			if k.Kind == kindChallenge {
				challenges++
			}
		}
	}
	// The generator must reach every part of a row, or the comparison says
	// little.
	if rows < 1000 || days < 500 || islands < 150 || marks < 100 || challenges < 100 {
		t.Fatalf("too few rows generated: %d rows, %d days, %d islands, %d marks, %d challenges", rows, days, islands, marks, challenges)
	}
	t.Logf("%d rows, %d days, %d islands, %d marks, %d challenges", rows, days, islands, marks, challenges)
}
