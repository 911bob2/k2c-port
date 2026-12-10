// SPDX-License-Identifier: AGPL-3.0-or-later

package savearchive

// The summary of an archive's kingdoms (docs/services/accounts.md, the K2C-Save-Summary
// header), read from its global save while the check reads that file. The
// rules are the Android app's (port/android-shell/java/org/k2c/port/SaveSummary.java),
// which works on a parsed tree; here the same values are picked out of the
// stream as the strict scanner passes them, so the summary costs no second
// pass, no unpacking beyond the check's own and no memory beyond a few rows.
//
//   - campaigns: campaigns[i] of the global save, slot = i (0 to 999), kind
//     "campaign", day = its totalGameDays + 1 (the game shows the days
//     passed plus one), island = its currentLand (0 to 99), cheated = its
//     shownOracleHints holds the debug console's mark "k2c.cheated";
//   - challenges: challenges[i], slot = its challengeId (0 to 999), kind
//     "challenge", day and the mark as for campaigns, no island.
//
// A kingdom counts as played when its totalGameDays is above 0 or its
// playTimeDays is a number above 0; one whose totalGameDays is not an
// integer of 0 or more is left out. A member that appears twice counts with
// its last value, as in a parsed tree. A value the API would refuse is left
// out. At most 32 rows: the campaigns first, then the challenges.

import "strconv"

// CheatMark is the debug console's mark in a kingdom's shownOracleHints
// (docs/port/saves.md).
const CheatMark = "k2c.cheated"

// MaxKingdoms is the most rows a summary has (docs/services/accounts.md).
const MaxKingdoms = 32

// summaryParseBytes: SaveSummary.java does not read a global save that
// unpacks to more than this (a real one is well under a megabyte); the
// server gives no summary for one either, so both agree.
const summaryParseBytes = 8 << 20

const (
	kindCampaign  = "campaign"
	kindChallenge = "challenge"
)

// Summary is what the global save says about its kingdoms. Nothing in it is
// text from the archive: kinds are this package's constants.
type Summary struct {
	Kingdoms []Kingdom
}

// Kingdom is one row; Day and Island are nil when the save gives none the
// API would take.
type Kingdom struct {
	Slot    int
	Kind    string
	Day     *int
	Island  *int
	Cheated bool
}

// summaryScan holds the rows found so far: those of the last top-level
// "campaigns" and "challenges" members, each cut to MaxKingdoms.
type summaryScan struct {
	campaigns  []Kingdom
	challenges []Kingdom
}

func (s *summaryScan) result() *Summary {
	rows := make([]Kingdom, 0, MaxKingdoms)
	rows = append(rows, s.campaigns...)
	rows = append(rows, s.challenges...)
	if len(rows) > MaxKingdoms {
		rows = rows[:MaxKingdoms]
	}
	// SaveSummary.java also drops rows past 4096 bytes of JSON; 32 rows of
	// at most 82 bytes never come near that.
	return &Summary{Kingdoms: rows}
}

// longField is a member read as Java's MiniJson reads it: ok when it is an
// integer literal that fits a signed 64-bit integer (a Long there).
type longField struct {
	ok bool
	v  int64
}

func longOf(lit *literal) longField {
	if !lit.isNum || !lit.isInt || lit.cut {
		return longField{}
	}
	v, err := strconv.ParseInt(lit.text, 10, 64)
	if err != nil {
		return longField{} // too large for a Long: MiniJson makes it a Double
	}
	return longField{ok: true, v: v}
}

// kingdomFields are the members of one campaign or challenge that matter.
type kingdomFields struct {
	passed, land, id longField
	played           bool // playTimeDays is a number above 0
	cheated          bool
}

// row is SaveSummary.row: nil when the kingdom is left out.
func (k *kingdomFields) row(slot int, kind string) *Kingdom {
	if !k.passed.ok || k.passed.v < 0 {
		return nil
	}
	if k.passed.v == 0 && !k.played {
		return nil
	}
	out := &Kingdom{Slot: slot, Kind: kind, Cheated: k.cheated}
	// day = passed + 1, at most 1,000,000 (docs/services/accounts.md).
	if k.passed.v <= 999_999 {
		day := int(k.passed.v) + 1
		out.Day = &day
	}
	if kind == kindCampaign && k.land.ok && k.land.v >= 0 && k.land.v <= 99 {
		island := int(k.land.v)
		out.Island = &island
	}
	return out
}

// kingdomList reads the value of a top-level "campaigns" or "challenges"
// member at depth (its '"key":' consumed) with the checks of value, and
// returns its rows. When it is not an array there are none. count, when
// given, receives the array's length (-1 otherwise), as value does.
func (s *scanner) kingdomList(depth int, kind string, count *int) ([]Kingdom, error) {
	c, ok := s.skipSpace()
	if !ok {
		return nil, errJSON
	}
	if c != '[' {
		s.unread(c)
		return nil, s.value(depth, nil)
	}
	if depth > MaxJSONDepth {
		return nil, errDepth
	}
	var rows []Kingdom
	add := func(r *Kingdom) {
		if r != nil && len(rows) < MaxKingdoms {
			rows = append(rows, *r)
		}
	}
	if c, ok = s.skipSpace(); !ok {
		return nil, errJSON
	}
	n := 0
	if c != ']' {
		for {
			if c == '{' {
				var k kingdomFields
				if err := s.kingdomObject(depth+1, &k); err != nil {
					return nil, err
				}
				if kind == kindCampaign {
					if n <= 999 {
						add(k.row(n, kind))
					}
				} else if k.id.ok && k.id.v >= 0 && k.id.v <= 999 {
					add(k.row(int(k.id.v), kind))
				}
			} else {
				s.unread(c)
				if err := s.value(depth+1, nil); err != nil {
					return nil, err
				}
			}
			n++
			if c, ok = s.skipSpace(); !ok {
				return nil, errJSON
			}
			if c == ']' {
				break
			}
			if c != ',' {
				return nil, errJSON
			}
			if c, ok = s.skipSpace(); !ok {
				return nil, errJSON
			}
		}
	}
	if count != nil {
		*count = n
	}
	return rows, nil
}

// kingdomObject is object (its '{' consumed) that also notes the members of
// a kingdom into k.
func (s *scanner) kingdomObject(depth int, k *kingdomFields) error {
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
		key, err := s.str(len("shownOracleHints"))
		if err != nil {
			return err
		}
		if c, ok = s.skipSpace(); !ok || c != ':' {
			return errJSON
		}
		switch key {
		case "totalGameDays", "currentLand", "challengeId", "playTimeDays":
			lit := &literal{}
			if err := s.value(depth+1, lit); err != nil {
				return err
			}
			switch key {
			case "totalGameDays":
				k.passed = longOf(lit)
			case "currentLand":
				k.land = longOf(lit)
			case "challengeId":
				k.id = longOf(lit)
			default:
				k.played = lit.isNum && lit.mag.positive()
			}
		case "shownOracleHints":
			marked, err := s.hints(depth + 1)
			if err != nil {
				return err
			}
			k.cheated = marked
		default:
			if err := s.value(depth+1, nil); err != nil {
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

// hints reads a shownOracleHints value at depth and reports whether it is an
// array holding the string CheatMark (List.contains in SaveSummary.java).
func (s *scanner) hints(depth int) (bool, error) {
	c, ok := s.skipSpace()
	if !ok {
		return false, errJSON
	}
	if c != '[' {
		s.unread(c)
		return false, s.value(depth, nil)
	}
	if depth > MaxJSONDepth {
		return false, errDepth
	}
	if c, ok = s.skipSpace(); !ok {
		return false, errJSON
	}
	marked := false
	if c == ']' {
		return false, nil
	}
	for {
		if c == '"' {
			v, err := s.str(len(CheatMark))
			if err != nil {
				return false, err
			}
			marked = marked || v == CheatMark
		} else {
			s.unread(c)
			if err := s.value(depth+1, nil); err != nil {
				return false, err
			}
		}
		if c, ok = s.skipSpace(); !ok {
			return false, errJSON
		}
		if c == ']' {
			return marked, nil
		}
		if c != ',' {
			return false, errJSON
		}
		if c, ok = s.skipSpace(); !ok {
			return false, errJSON
		}
	}
}

// magnitude follows a number literal far enough to tell whether it reads as
// a double above 0, as Java's Double.parseDouble reads it: a positive value
// too small for a double rounds to 0, one too large to infinity.
type magnitude struct {
	neg     bool
	nonzero bool   // a digit other than 0 was seen
	lead    int64  // the 0 digits before the first other one
	intLen  int64  // the digits before the point
	sig     []byte // the significant digits, at most maxSigDigits
	sticky  bool   // a digit other than 0 was dropped after them
	exp     int64  // the exponent, kept below expCap
}

// maxSigDigits: more significant digits than any double's exact halfway
// value has (767), so the digits kept and a sticky 1 round as the whole.
const (
	maxSigDigits = 800
	expCap       = 1 << 40
)

func (m *magnitude) digit(c byte, fraction bool) {
	if m == nil {
		return
	}
	if !fraction {
		m.intLen++
	}
	if !m.nonzero {
		if c == '0' {
			m.lead++
			return
		}
		m.nonzero = true
	}
	if len(m.sig) < maxSigDigits {
		m.sig = append(m.sig, c)
	} else if c != '0' {
		m.sticky = true
	}
}

func (m *magnitude) expDigit(c byte) {
	if m != nil && m.exp < expCap {
		m.exp = m.exp*10 + int64(c-'0')
	}
}

// positive reports whether the literal's value as a double is above 0.
func (m *magnitude) positive() bool {
	if m.neg || !m.nonzero {
		return false
	}
	// The value is 0.<sig> x 10^point.
	point := m.intLen - m.lead + m.exp
	switch {
	case point > 400:
		return true // at least 1e399: infinity
	case point < -400:
		return false // below 1e-400: 0
	}
	text := make([]byte, 0, len(m.sig)+16)
	text = append(text, "0."...)
	text = append(text, m.sig...)
	if m.sticky {
		text = append(text, '1')
	}
	text = append(text, 'e')
	text = strconv.AppendInt(text, point, 10)
	f, _ := strconv.ParseFloat(string(text), 64)
	return f > 0
}
