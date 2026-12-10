// SPDX-License-Identifier: AGPL-3.0-or-later

// Package joincode generates and normalises the short room codes players
// type to join a hosted game.
package joincode

import (
	"crypto/rand"
	"strings"
)

// Alphabet is the set of characters a join code is made of. No two of them
// look alike on a screen or in handwriting:
//   - 0/O and 1/I/L are left out altogether;
//   - of 8/B, 5/S, 2/Z and 6/G only the digit is used (Normalize reads the
//     letter as its digit, so a code that was misread still joins);
//   - U is left out (V/U, and accidental words).
//
// 26 symbols, 6 characters: 26^6 = 308,915,776 possible codes.
const Alphabet = "23456789ACDEFHJKMNPQRTVWXY"

// lookAlike maps a letter that is never in a code to the digit it is
// mistaken for.
var lookAlike = map[byte]byte{'B': '8', 'S': '5', 'Z': '2', 'G': '6'}

// Length is the number of characters in a join code.
const Length = 6

// rejection threshold: largest multiple of len(Alphabet) that fits in a byte,
// so that byte%len(Alphabet) is uniformly distributed.
const maxUnbiased = 256 - (256 % len(Alphabet))

var valid [256]bool

func init() {
	for i := 0; i < len(Alphabet); i++ {
		valid[Alphabet[i]] = true
	}
}

// Generate returns a new uniformly random join code drawn from crypto/rand.
// Uniqueness among live rooms is the caller's responsibility.
func Generate() string { return GenerateN(Length) }

// GenerateN returns a uniformly random code of n characters from Alphabet,
// drawn from crypto/rand.
func GenerateN(n int) string {
	if n <= 0 {
		return ""
	}
	out := make([]byte, 0, n)
	var buf [16]byte
	for len(out) < n {
		// crypto/rand.Read never returns an error on supported platforms
		// (Go 1.24+ panics/crashes irrecoverably instead).
		_, _ = rand.Read(buf[:])
		for _, b := range buf {
			if int(b) >= maxUnbiased {
				continue
			}
			out = append(out, Alphabet[int(b)%len(Alphabet)])
			if len(out) == n {
				break
			}
		}
	}
	return string(out)
}

// Normalize converts user input into canonical form: ASCII letters are
// upper-cased, spaces, tabs and dashes are removed, and B, S, Z and G are
// read as 8, 5, 2 and 6. It reports false if the result is not a well-formed
// code (wrong length or a character outside Alphabet).
func Normalize(s string) (string, bool) { return NormalizeN(s, Length) }

// NormalizeN is Normalize for codes of n characters.
func NormalizeN(s string, n int) (string, bool) {
	if n <= 0 || len(s) > 64 { // cheap guard against absurd input
		return "", false
	}
	var b strings.Builder
	b.Grow(n)
	for i := 0; i < len(s); i++ {
		c := s[i]
		switch {
		case c == ' ' || c == '-' || c == '\t':
			continue
		case c >= 'a' && c <= 'z':
			c -= 'a' - 'A'
		}
		if digit, ok := lookAlike[c]; ok {
			c = digit
		}
		if !valid[c] || b.Len() == n {
			return "", false
		}
		b.WriteByte(c)
	}
	if b.Len() != n {
		return "", false
	}
	return b.String(), true
}
