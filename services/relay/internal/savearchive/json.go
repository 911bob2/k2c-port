// SPDX-License-Identifier: AGPL-3.0-or-later

package savearchive

import (
	"bufio"
	"errors"
	"io"
	"unicode/utf8"
)

// MaxJSONDepth is the deepest nesting of arrays and objects a save file or
// manifest may have (k2c/saves.py MAX_JSON_DEPTH).
const MaxJSONDepth = 256

// maxIntDigits mirrors Python's limit on converting an integer literal
// (sys.int_info.default_max_str_digits): the PC reader refuses a document
// holding a longer integer, so this reader does too.
const maxIntDigits = 4300

// errJSON is the one error the scanner returns for anything that is not
// strict JSON; the callers wrap it with the file's name.
var errJSON = errors.New("not strict JSON")

// errDepth is returned for nesting deeper than MaxJSONDepth.
var errDepth = errors.New("nested too deeply")

// jsonFacts is what the scanner remembers about a document's top level.
type jsonFacts struct {
	topObject bool // the document is one object

	versionCount int    // times the version member appears at the top level
	versionInt   bool   // the last one is an integer literal (no fraction, no exponent)
	versionText  string // ... and its literal, when it is short enough to matter

	campaigns int // elements of the last top-level "campaigns" array; -1 if it is not an array or absent
}

const versionMember = "serializedSaveDataVersion"

// scanner is a strict, streaming JSON reader (RFC 8259, judged the way the
// PC tool's json.loads judges it): valid UTF-8, no NaN or Infinity, no
// trailing data, nesting bounded. It never holds more than a key of the
// document in memory, so a save file of 128 MiB costs a few KiB to check.
type scanner struct {
	r    *bufio.Reader
	err  error
	peek int // a byte read ahead, or -1

	// sum, when set, collects the summary rows while the document is
	// checked (summary.go); the global save only.
	sum *summaryScan
}

func newScanner(r io.Reader) *scanner {
	return &scanner{r: bufio.NewReaderSize(r, 64<<10), peek: -1}
}

func (s *scanner) next() (byte, bool) {
	if s.peek >= 0 {
		c := byte(s.peek)
		s.peek = -1
		return c, true
	}
	c, err := s.r.ReadByte()
	if err != nil {
		if err != io.EOF && s.err == nil {
			s.err = err
		}
		return 0, false
	}
	return c, true
}

func (s *scanner) unread(c byte) { s.peek = int(c) }

// skipSpace returns the next byte that is not JSON whitespace.
func (s *scanner) skipSpace() (byte, bool) {
	for {
		c, ok := s.next()
		if !ok {
			return 0, false
		}
		switch c {
		case ' ', '\t', '\n', '\r':
			continue
		}
		return c, true
	}
}

// scanJSON checks one whole document from r and reports its top-level facts.
// A read error from r (for example a damaged gzip stream) is returned as is.
func scanJSON(r io.Reader) (jsonFacts, error) {
	return scanJSONSummary(r, nil)
}

// scanJSONSummary is scanJSON that also fills sum (when not nil) from the
// top-level "campaigns" and "challenges" members, in the same pass.
func scanJSONSummary(r io.Reader, sum *summaryScan) (jsonFacts, error) {
	s := newScanner(r)
	s.sum = sum
	facts := jsonFacts{campaigns: -1}
	c, ok := s.skipSpace()
	if !ok {
		return facts, s.fail(errJSON)
	}
	if c == '{' {
		facts.topObject = true
		if err := s.topObject(&facts); err != nil {
			return facts, s.fail(err)
		}
	} else {
		s.unread(c)
		if err := s.value(1, nil); err != nil {
			return facts, s.fail(err)
		}
	}
	if _, ok := s.skipSpace(); ok {
		return facts, errJSON // trailing data
	}
	if s.err != nil {
		return facts, s.err
	}
	return facts, nil
}

// fail prefers the underlying read error (a damaged stream) to a syntax
// error that only followed from it.
func (s *scanner) fail(err error) error {
	if s.err != nil {
		return s.err
	}
	return err
}

// topObject reads the members of the top-level object (its '{' consumed),
// noting the version member and the campaigns array.
func (s *scanner) topObject(f *jsonFacts) error {
	c, ok := s.skipSpace()
	if !ok {
		return errJSON
	}
	if c == '}' {
		return nil
	}
	for {
		if c != '"' {
			return errJSON
		}
		key, err := s.str(len(versionMember))
		if err != nil {
			return err
		}
		if c, ok = s.skipSpace(); !ok || c != ':' {
			return errJSON
		}
		switch key {
		case versionMember:
			f.versionCount++
			lit := &literal{}
			if err := s.value(2, lit); err != nil {
				return err
			}
			f.versionInt = lit.isInt
			f.versionText = lit.text
		case "campaigns":
			n := -1
			if s.sum != nil {
				rows, err := s.kingdomList(2, kindCampaign, &n)
				if err != nil {
					return err
				}
				s.sum.campaigns = rows
			} else if err := s.value(2, nil, &n); err != nil {
				return err
			}
			f.campaigns = n
		case "challenges":
			if s.sum == nil {
				if err := s.value(2, nil); err != nil {
					return err
				}
				break
			}
			rows, err := s.kingdomList(2, kindChallenge, nil)
			if err != nil {
				return err
			}
			s.sum.challenges = rows
		default:
			if err := s.value(2, nil); err != nil {
				return err
			}
		}
		if c, ok = s.skipSpace(); !ok {
			return errJSON
		}
		if c == '}' {
			return nil
		}
		if c != ',' {
			return errJSON
		}
		if c, ok = s.skipSpace(); !ok {
			return errJSON
		}
	}
}

// literal records a scalar value: whether it is a number, whether that is an
// integer literal, and its text (kept up to 32 bytes; cut says it was
// longer). mag describes its value for positive().
type literal struct {
	isNum bool
	isInt bool
	text  string
	cut   bool
	mag   magnitude
}

// value reads one value at the given depth (the depth it would have as a
// container). lit, when given, receives a scalar's description; count, when
// given, receives the element count of an array (and stays -1 otherwise).
func (s *scanner) value(depth int, lit *literal, count ...*int) error {
	c, ok := s.skipSpace()
	if !ok {
		return errJSON
	}
	switch {
	case c == '{':
		return s.object(depth)
	case c == '[':
		n, err := s.array(depth)
		if err == nil && len(count) > 0 {
			*count[0] = n
		}
		return err
	case c == '"':
		_, err := s.str(0)
		return err
	case c == '-' || (c >= '0' && c <= '9'):
		return s.number(c, lit)
	case c == 't':
		return s.word("rue")
	case c == 'f':
		return s.word("alse")
	case c == 'n':
		return s.word("ull")
	}
	return errJSON
}

func (s *scanner) object(depth int) error {
	if depth > MaxJSONDepth {
		return errDepth
	}
	c, ok := s.skipSpace()
	if !ok {
		return errJSON
	}
	if c == '}' {
		return nil
	}
	for {
		if c != '"' {
			return errJSON
		}
		if _, err := s.str(0); err != nil {
			return err
		}
		if c, ok = s.skipSpace(); !ok || c != ':' {
			return errJSON
		}
		if err := s.value(depth+1, nil); err != nil {
			return err
		}
		if c, ok = s.skipSpace(); !ok {
			return errJSON
		}
		if c == '}' {
			return nil
		}
		if c != ',' {
			return errJSON
		}
		if c, ok = s.skipSpace(); !ok {
			return errJSON
		}
	}
}

func (s *scanner) array(depth int) (int, error) {
	if depth > MaxJSONDepth {
		return 0, errDepth
	}
	c, ok := s.skipSpace()
	if !ok {
		return 0, errJSON
	}
	if c == ']' {
		return 0, nil
	}
	s.unread(c)
	n := 0
	for {
		if err := s.value(depth+1, nil); err != nil {
			return 0, err
		}
		n++
		if c, ok = s.skipSpace(); !ok {
			return 0, errJSON
		}
		if c == ']' {
			return n, nil
		}
		if c != ',' {
			return 0, errJSON
		}
	}
}

func (s *scanner) word(rest string) error {
	for i := 0; i < len(rest); i++ {
		if c, ok := s.next(); !ok || c != rest[i] {
			return errJSON
		}
	}
	return nil
}

// number reads a number whose first byte is first:
// -?(0|[1-9][0-9]*)(\.[0-9]+)?([eE][+-]?[0-9]+)?
func (s *scanner) number(first byte, lit *literal) error {
	var text []byte
	cut := false
	keep := func(c byte) {
		if lit != nil {
			if len(text) < 32 {
				text = append(text, c)
			} else {
				cut = true
			}
		}
	}
	var mag *magnitude
	if lit != nil {
		mag = &lit.mag
		*mag = magnitude{}
	}
	c := first
	ok := true
	if c == '-' {
		keep(c)
		if mag != nil {
			mag.neg = true
		}
		if c, ok = s.next(); !ok {
			return errJSON
		}
	}
	digits := 0
	switch {
	case c == '0':
		keep(c)
		mag.digit(c, false)
		digits = 1
		c, ok = s.next()
	case c >= '1' && c <= '9':
		for ok && c >= '0' && c <= '9' {
			keep(c)
			mag.digit(c, false)
			digits++
			c, ok = s.next()
		}
	default:
		return errJSON
	}
	isInt := true
	if ok && c == '.' {
		isInt = false
		n := 0
		for {
			if c, ok = s.next(); !ok || c < '0' || c > '9' {
				break
			}
			mag.digit(c, true)
			n++
		}
		if n == 0 {
			return errJSON
		}
	}
	if ok && (c == 'e' || c == 'E') {
		isInt = false
		negExp := false
		if c, ok = s.next(); ok && (c == '+' || c == '-') {
			negExp = c == '-'
			c, ok = s.next()
		}
		n := 0
		for ok && c >= '0' && c <= '9' {
			mag.expDigit(c)
			n++
			c, ok = s.next()
		}
		if n == 0 {
			return errJSON
		}
		if negExp && mag != nil {
			mag.exp = -mag.exp
		}
	}
	if isInt && digits > maxIntDigits {
		return errJSON
	}
	if ok {
		// The byte after the number must end it; anything that could
		// continue a number (a second '0' after "0", a letter) is an error.
		if (c >= '0' && c <= '9') || c == '.' || c == 'e' || c == 'E' || c == '+' || c == '-' ||
			(c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') {
			return errJSON
		}
		s.unread(c)
	}
	if lit != nil {
		lit.isNum = true
		lit.isInt = isInt
		lit.text = string(text)
		lit.cut = cut
	}
	return nil
}

// str reads a string whose opening quote is consumed. With keep > 0 it
// returns the decoded value if it is at most keep bytes long (otherwise "",
// which matches no key the reader looks for, plus a marker byte so that an
// empty key is not mistaken for a long one).
func (s *scanner) str(keep int) (string, error) {
	var out []byte
	long := false
	add := func(b ...byte) {
		if keep <= 0 || long {
			return
		}
		if len(out)+len(b) > keep {
			long = true
			out = nil
			return
		}
		out = append(out, b...)
	}
	for {
		c, ok := s.next()
		if !ok {
			return "", errJSON
		}
		switch {
		case c == '"':
			if long {
				return "\x00long", nil
			}
			return string(out), nil
		case c < 0x20:
			return "", errJSON
		case c == '\\':
			e, ok := s.next()
			if !ok {
				return "", errJSON
			}
			switch e {
			case '"', '\\', '/':
				add(e)
			case 'b':
				add('\b')
			case 'f':
				add('\f')
			case 'n':
				add('\n')
			case 'r':
				add('\r')
			case 't':
				add('\t')
			case 'u':
				var v rune
				for i := 0; i < 4; i++ {
					h, ok := s.next()
					if !ok {
						return "", errJSON
					}
					switch {
					case h >= '0' && h <= '9':
						v = v<<4 | rune(h-'0')
					case h >= 'a' && h <= 'f':
						v = v<<4 | rune(h-'a'+10)
					case h >= 'A' && h <= 'F':
						v = v<<4 | rune(h-'A'+10)
					default:
						return "", errJSON
					}
				}
				var buf [4]byte
				add(buf[:utf8.EncodeRune(buf[:], v)]...)
			default:
				return "", errJSON
			}
		case c < 0x80:
			add(c)
		default:
			// A multi-byte UTF-8 sequence: read it whole and check it
			// (overlong forms and surrogates are invalid).
			var seq [4]byte
			seq[0] = c
			n := 0
			switch {
			case c&0xE0 == 0xC0:
				n = 2
			case c&0xF0 == 0xE0:
				n = 3
			case c&0xF8 == 0xF0:
				n = 4
			default:
				return "", errJSON
			}
			for i := 1; i < n; i++ {
				b, ok := s.next()
				if !ok {
					return "", errJSON
				}
				seq[i] = b
			}
			if !utf8.Valid(seq[:n]) {
				return "", errJSON
			}
			add(seq[:n]...)
		}
	}
}
