// SPDX-License-Identifier: AGPL-3.0-or-later

package joincode

import (
	"strings"
	"testing"
)

func TestAlphabetIsUnambiguous(t *testing.T) {
	if len(Alphabet) != 26 {
		t.Fatalf("alphabet has %d symbols, want 26", len(Alphabet))
	}
	for _, c := range "01OIL U" + "BSZG" {
		if strings.ContainsRune(Alphabet, c) {
			t.Errorf("alphabet contains ambiguous %q", c)
		}
	}
	// A letter read as a digit stands for a digit that is in the alphabet,
	// and is itself never generated.
	for letter, digit := range lookAlike {
		if strings.IndexByte(Alphabet, letter) >= 0 || strings.IndexByte(Alphabet, digit) < 0 {
			t.Errorf("look-alike %q -> %q does not fit the alphabet", letter, digit)
		}
	}
	seen := map[rune]bool{}
	for _, c := range Alphabet {
		if seen[c] {
			t.Errorf("duplicate %q", c)
		}
		seen[c] = true
	}
}

func TestGenerateShapeAndSpread(t *testing.T) {
	const n = 30000
	counts := map[byte]int{}
	codes := map[string]bool{}
	for i := 0; i < n; i++ {
		c := Generate()
		if len(c) != Length {
			t.Fatalf("code %q has length %d", c, len(c))
		}
		if norm, ok := Normalize(c); !ok || norm != c {
			t.Fatalf("generated code %q does not round-trip (%q, %v)", c, norm, ok)
		}
		codes[c] = true
		for i := 0; i < len(c); i++ {
			counts[c[i]]++
		}
	}
	// 30000 draws from 309M: collisions are possible but must be rare.
	if len(codes) < n-8 {
		t.Errorf("too many duplicates: %d unique of %d", len(codes), n)
	}
	// Every symbol should appear roughly n*6/26 = 6923 times.
	for i := 0; i < len(Alphabet); i++ {
		got := counts[Alphabet[i]]
		if got < 5900 || got > 7900 {
			t.Errorf("symbol %q appeared %d times; distribution looks biased", Alphabet[i], got)
		}
	}
}

func TestNormalize(t *testing.T) {
	cases := []struct {
		in   string
		want string
		ok   bool
	}{
		{"ACD234", "ACD234", true},
		{"acd234", "ACD234", true},
		{"acd-234", "ACD234", true},
		{" ac d2 34 ", "ACD234", true},
		{"AC-D2-34", "ACD234", true},
		{"a\tcd234", "ACD234", true},
		{"K8M52Q", "K8M52Q", true},
		{"KBMSZQ", "K8M52Q", true},  // B, S and Z read as 8, 5 and 2
		{"kbm-szq", "K8M52Q", true}, // in any case
		{"G6G6G6", "666666", true},  // G read as 6
		{"ACD23", "", false},        // too short
		{"ACD2345", "", false},      // too long
		{"ACD23O", "", false},       // O is not in the alphabet, and neither is 0
		{"ACD230", "", false},       // 0
		{"ACD231", "", false},       // 1 is not in the alphabet
		{"ACDE2I", "", false},       // I
		{"ACDE2L", "", false},       // L
		{"ACDE2U", "", false},       // U
		{"ACD23é", "", false},       // non-ASCII
		{"", "", false},
		{strings.Repeat("A", 100), "", false},
	}
	for _, tc := range cases {
		got, ok := Normalize(tc.in)
		if got != tc.want || ok != tc.ok {
			t.Errorf("Normalize(%q) = %q, %v; want %q, %v", tc.in, got, ok, tc.want, tc.ok)
		}
	}
}

func TestLengthN(t *testing.T) {
	for i := 0; i < 2000; i++ {
		c := GenerateN(8)
		if len(c) != 8 {
			t.Fatalf("GenerateN(8) = %q", c)
		}
		if norm, ok := NormalizeN(c[:4]+"-"+c[4:], 8); !ok || norm != c {
			t.Fatalf("code %q does not round-trip: %q %v", c, norm, ok)
		}
	}
	cases := []struct {
		in   string
		want string
		ok   bool
	}{
		{"acdx-2345", "ACDX2345", true},
		{"ACDX 2345", "ACDX2345", true},
		{"acdb-sz45", "ACD85245", true},
		{"ACDX234", "", false},
		{"ACDX23456", "", false},
		{"ACDX-234O", "", false},
		{"", "", false},
	}
	for _, tc := range cases {
		got, ok := NormalizeN(tc.in, 8)
		if got != tc.want || ok != tc.ok {
			t.Errorf("NormalizeN(%q, 8) = %q, %v; want %q, %v", tc.in, got, ok, tc.want, tc.ok)
		}
	}
	if GenerateN(0) != "" {
		t.Error("GenerateN(0) is not empty")
	}
	if _, ok := NormalizeN("ACD234", 0); ok {
		t.Error("NormalizeN with n = 0 accepted a code")
	}
}
