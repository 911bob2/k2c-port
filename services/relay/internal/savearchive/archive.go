// SPDX-License-Identifier: AGPL-3.0-or-later

// Package savearchive checks `.k2csave` archives (docs/port/saves.md) the way the
// PC tool (k2c/saves.py read_archive) and the app's SaveArchive.java do: an
// archive is a file from a stranger. Sizes are bounded from the archive's
// directory before anything is unpacked, the entries must be exactly the
// manifest's, every file must match its SHA-256 and hold one strict JSON
// object, and nothing is ever written to disk.
package savearchive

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
	"regexp"
	"sort"
	"strings"
)

// Format limits, the same as in k2c/saves.py and SaveArchive.java.
const (
	Format           = 1
	Manifest         = "k2c-save.json"
	Folder           = "Release"
	GlobalName       = "global-v35"
	MaxSaveVersion   = 16
	MaxFiles         = 64
	MaxFileBytes     = 16 << 20
	MaxTotalBytes    = 64 << 20
	MaxUnpackedBytes = 128 << 20
	MaxManifestBytes = 256 << 10
	MaxArchiveBytes  = MaxTotalBytes + 4<<20
)

// The server's own limits, stricter than the format's. The format bounds
// each file's unpacked size (128 MiB) but not their sum, so an archive of 64
// small gzip files of valid JSON could make one check read 8 GiB (about 46 s
// of CPU) and pass. Real save sets are about 50 KB unpacked.
const (
	ServerUnpackedBytes      = 32 << 20 // one file, unpacked
	ServerTotalUnpackedBytes = 64 << 20 // all files together, unpacked
)

// ErrTooSlow is the result of CheckContext when its context ends first: the
// check took longer than the caller allows.
var ErrTooSlow = errors.New("checking the archive took too long")

// Limits are the bounds a Reader applies. The server may be stricter than the
// format (a smaller archive); tests shrink the unpacked limit.
type Limits struct {
	ArchiveBytes  int64
	FileBytes     int64
	TotalBytes    int64
	UnpackedBytes int64
	// TotalUnpacked bounds the unpacked bytes of all files together
	// (gzip files counted unpacked, plain files as they are); 0 for none.
	TotalUnpacked int64
	ManifestBytes int64
	Files         int
}

// DefaultLimits are the format's own.
func DefaultLimits() Limits {
	return Limits{
		ArchiveBytes:  MaxArchiveBytes,
		FileBytes:     MaxFileBytes,
		TotalBytes:    MaxTotalBytes,
		UnpackedBytes: MaxUnpackedBytes,
		ManifestBytes: MaxManifestBytes,
		Files:         MaxFiles,
	}
}

// ServerLimits are the server's: archives of at most archiveBytes, each file
// unpacking to at most ServerUnpackedBytes and all of them together to at
// most ServerTotalUnpackedBytes. The number of files stays the format's 64:
// the save names (island-v<n>-c<n>-l<n> and so on) do not bound it further.
func ServerLimits(archiveBytes int64) Limits {
	l := DefaultLimits()
	l.ArchiveBytes = archiveBytes
	l.UnpackedBytes = ServerUnpackedBytes
	l.TotalUnpacked = ServerTotalUnpackedBytes
	return l
}

// ctxReader stops reading once its context has ended.
type ctxReader struct {
	ctx context.Context
	r   io.Reader
}

func (c ctxReader) Read(p []byte) (int, error) {
	if err := c.ctx.Err(); err != nil {
		return 0, err
	}
	return c.r.Read(p)
}

// Error is a refusal, with a reason fit to show the uploader.
type Error struct{ Reason string }

func (e *Error) Error() string { return e.Reason }

func refuse(format string, args ...any) error {
	return &Error{Reason: fmt.Sprintf(format, args...)}
}

// saveName is SAVE_NAME of k2c/saves.py.
var saveName = regexp.MustCompile(`^(?:(?:demo-)?global-v[0-9]{1,4}|island-v[0-9]{1,4}-(?:c[0-9]{1,4}|ch[0-9]{1,6})-l[0-9]{1,4})$`)

// IsSaveName reports whether name is one of the game's save file names.
func IsSaveName(name string) bool { return saveName.MatchString(name) }

// FileInfo describes one save file of an accepted archive.
type FileInfo struct {
	Name        string `json:"name"`
	Bytes       int64  `json:"bytes"`
	SHA256      string `json:"sha256"`
	Compressed  bool   `json:"compressed"`
	SaveVersion *int   `json:"save_version,omitempty"` // global-v35 only
	Campaigns   *int   `json:"campaigns,omitempty"`    // global-v35 only: length of its campaigns list

	summary *Summary // global-v35 only: its kingdoms, when they could be read
}

// Info is what an accepted archive says about itself. The manifest's text
// fields are the uploader's and are bounded, not trusted.
type Info struct {
	Origin      string     `json:"origin"`
	GameVersion string     `json:"game_version"`
	PortVersion string     `json:"port_version"`
	Created     string     `json:"created"`
	Files       []FileInfo `json:"files"`

	// Summary is what the global save says about its kingdoms (summary.go),
	// read while it was checked; nil when it says nothing readable. It is
	// not part of the archive's description: the server stores it as the
	// revision's summary when the uploader sent none.
	Summary *Summary `json:"-"`
}

// Check reads and checks a whole archive held in memory.
func Check(data []byte, lim Limits) (*Info, error) {
	return CheckContext(context.Background(), data, lim)
}

// CheckContext is Check that gives up with ErrTooSlow when ctx ends.
func CheckContext(ctx context.Context, data []byte, lim Limits) (*Info, error) {
	info, err := check(ctx, data, lim)
	if err != nil && ctx.Err() != nil {
		return nil, ErrTooSlow
	}
	return info, err
}

func check(ctx context.Context, data []byte, lim Limits) (*Info, error) {
	if int64(len(data)) > lim.ArchiveBytes {
		return nil, refuse("the file is too large to be a save archive")
	}
	zr, err := zip.NewReader(bytes.NewReader(data), int64(len(data)))
	if err != nil {
		// Includes zip.ErrInsecurePath (a name with "..", a backslash or a
		// leading slash): such a name is never one of ours either.
		return nil, refuse("not a save archive (%s)", trimErr(err))
	}
	if len(zr.File) > lim.Files+1 {
		return nil, refuse("the archive holds too many files")
	}
	if err := checkLocalNames(data, zr); err != nil {
		return nil, err
	}
	entries := make(map[string]*zip.File, len(zr.File))
	for _, f := range zr.File {
		if _, dup := entries[f.Name]; dup {
			return nil, refuse("the archive lists a file twice")
		}
		entries[f.Name] = f
	}
	mf := entries[Manifest]
	if mf == nil {
		return nil, refuse("the archive has no %s; it was not written by this port", Manifest)
	}
	delete(entries, Manifest)
	raw, err := readEntry(ctx, mf, lim.ManifestBytes)
	if err != nil {
		return nil, err
	}
	man, err := parseManifest(raw, lim)
	if err != nil {
		return nil, err
	}
	if len(entries) != len(man.files) {
		return nil, refuse("the archive's contents do not match its manifest")
	}
	var total uint64
	for name := range man.files {
		f := entries[Folder+"/"+name]
		if f == nil {
			return nil, refuse("the archive's contents do not match its manifest")
		}
		total += f.UncompressedSize64
	}
	if total > uint64(lim.TotalBytes) {
		return nil, refuse("the saves in the archive are too large")
	}
	names := make([]string, 0, len(man.files))
	for name := range man.files {
		names = append(names, name)
	}
	sort.Strings(names)
	info := &Info{Origin: man.origin, GameVersion: man.gameVersion, PortVersion: man.portVersion, Created: man.created}
	var sum int64
	unpacked := int64(-1) // what is left of the unpacked budget; -1: none
	if lim.TotalUnpacked > 0 {
		unpacked = lim.TotalUnpacked
	}
	haveGlobal := false
	for _, name := range names {
		if ctx.Err() != nil {
			return nil, ErrTooSlow
		}
		body, err := readEntry(ctx, entries[Folder+"/"+name], lim.FileBytes)
		if err != nil {
			return nil, err
		}
		digest := sha256.Sum256(body)
		if hex.EncodeToString(digest[:]) != man.files[name] {
			return nil, refuse("%s does not match its checksum; the archive is damaged", name)
		}
		fi, n, err := inspectFile(ctx, name, body, lim, unpacked)
		if err != nil {
			return nil, err
		}
		if unpacked >= 0 {
			unpacked -= n
		}
		sum += int64(len(body))
		if name == GlobalName {
			haveGlobal = true
			info.Summary = fi.summary
		}
		info.Files = append(info.Files, fi)
	}
	if sum > lim.TotalBytes {
		return nil, refuse("the saves are too large")
	}
	if !haveGlobal {
		return nil, refuse("there is no %s among the saves; it is the file the game loads", GlobalName)
	}
	return info, nil
}

func trimErr(err error) string {
	s := err.Error()
	if len(s) > 80 {
		s = s[:80]
	}
	return s
}

// readEntry unpacks one entry into memory, at most limit bytes. The declared
// size is checked first; the reader then refuses an entry whose data does
// not match its declared size or CRC-32.
func readEntry(ctx context.Context, f *zip.File, limit int64) ([]byte, error) {
	if f.UncompressedSize64 > uint64(limit) {
		return nil, refuse("%s is too large", printable(f.Name))
	}
	if (f.Method != zip.Store && f.Method != zip.Deflate) || f.Flags&0x1 != 0 {
		return nil, refuse("not a save archive (an entry is packed in a way this format does not use)")
	}
	rc, err := f.Open()
	if err != nil {
		return nil, refuse("not a save archive (%s)", trimErr(err))
	}
	defer rc.Close()
	data, err := io.ReadAll(io.LimitReader(ctxReader{ctx, rc}, limit+1))
	if err != nil {
		return nil, refuse("not a save archive (%s)", trimErr(err))
	}
	if int64(len(data)) > limit {
		return nil, refuse("%s is too large", printable(f.Name))
	}
	return data, nil
}

func printable(s string) string {
	var b strings.Builder
	for _, r := range s {
		if b.Len() >= 64 {
			b.WriteString("...")
			break
		}
		if r < 0x20 || r == 0x7f {
			b.WriteByte('?')
		} else {
			b.WriteRune(r)
		}
	}
	return b.String()
}

type manifest struct {
	files       map[string]string // save name -> lower-case SHA-256 as listed
	origin      string
	gameVersion string
	portVersion string
	created     string
}

func parseManifest(raw []byte, lim Limits) (*manifest, error) {
	facts, err := scanJSON(bytes.NewReader(raw))
	if err != nil || !facts.topObject {
		return nil, refuse("%s is not readable", Manifest)
	}
	// The text is strict JSON now; decode it for its values. Duplicate keys:
	// the last one counts, as in the PC reader.
	var doc map[string]json.RawMessage
	if err := json.Unmarshal(raw, &doc); err != nil {
		return nil, refuse("%s is not readable", Manifest)
	}
	if f, ok := doc["format"]; !ok || string(bytes.TrimSpace(f)) != "1" {
		return nil, refuse("unsupported archive format (this server reads format %d)", Format)
	}
	var items []json.RawMessage
	if err := json.Unmarshal(doc["files"], &items); err != nil || len(items) == 0 || doc["files"] == nil {
		return nil, refuse("%s lists no files", Manifest)
	}
	if len(items) > lim.Files {
		return nil, refuse("the archive holds too many files")
	}
	m := &manifest{files: make(map[string]string, len(items))}
	for _, it := range items {
		var obj map[string]json.RawMessage
		if err := json.Unmarshal(it, &obj); err != nil || obj == nil {
			return nil, refuse("%s has a malformed file entry", Manifest)
		}
		var name, digest string
		if json.Unmarshal(obj["name"], &name) != nil || json.Unmarshal(obj["sha256"], &digest) != nil ||
			!isJSONString(obj["name"]) || !isJSONString(obj["sha256"]) {
			return nil, refuse("%s has a malformed file entry", Manifest)
		}
		if !IsSaveName(name) {
			return nil, refuse("'%s' is not one of the game's save files", printable(name))
		}
		if _, dup := m.files[name]; dup {
			return nil, refuse("%s lists a file twice", Manifest)
		}
		m.files[name] = strings.ToLower(digest)
	}
	m.origin = textField(doc["origin"])
	m.gameVersion = textField(doc["game_version"])
	m.portVersion = textField(doc["port_version"])
	m.created = textField(doc["created"])
	return m, nil
}

func isJSONString(raw json.RawMessage) bool {
	t := bytes.TrimSpace(raw)
	return len(t) > 0 && t[0] == '"'
}

// textField returns a manifest string member cut to 64 printable characters,
// or "" when it is missing or not a string.
func textField(raw json.RawMessage) string {
	var s string
	if !isJSONString(raw) || json.Unmarshal(raw, &s) != nil {
		return ""
	}
	return Clean(s, 64)
}

// Clean keeps at most max runes of s, dropping control and format
// characters; it is for showing untrusted text, not for checking it.
func Clean(s string, max int) string {
	var b strings.Builder
	n := 0
	for _, r := range s {
		if n == max {
			break
		}
		if r < 0x20 || (r >= 0x7f && r < 0xa0) || r == 0xfffd || (r >= 0x200b && r <= 0x200f) ||
			(r >= 0x202a && r <= 0x202e) || (r >= 0x2066 && r <= 0x2069) || r == 0xfeff {
			continue
		}
		b.WriteRune(r)
		n++
	}
	return strings.TrimSpace(b.String())
}

// InspectFile checks one save file (inspect_file in k2c/saves.py).
func InspectFile(name string, raw []byte, lim Limits) (FileInfo, error) {
	budget := int64(-1)
	if lim.TotalUnpacked > 0 {
		budget = lim.TotalUnpacked
	}
	fi, _, err := inspectFile(context.Background(), name, raw, lim, budget)
	return fi, err
}

// inspectFile is InspectFile with what is left of the archive's unpacked
// budget (-1: no budget); it also returns the file's unpacked size.
func inspectFile(ctx context.Context, name string, raw []byte, lim Limits, budget int64) (FileInfo, int64, error) {
	fi := FileInfo{Name: name, Bytes: int64(len(raw))}
	if !IsSaveName(name) {
		return fi, 0, refuse("'%s' is not one of the game's save files", printable(name))
	}
	if len(raw) == 0 {
		return fi, 0, refuse("%s is empty", name)
	}
	if int64(len(raw)) > lim.FileBytes {
		return fi, 0, refuse("%s is too large", name)
	}
	// One file may unpack to lim.UnpackedBytes, and to no more than what
	// is left of the budget of all files together.
	limit, together := lim.UnpackedBytes, false
	if budget >= 0 && budget < limit {
		limit, together = budget, true
	}
	tooLarge := func() error {
		if together {
			return refuse("the saves unpack to more than %d MiB together", lim.TotalUnpacked>>20)
		}
		return refuse("%s unpacks to more than %d MiB", name, lim.UnpackedBytes>>20)
	}
	digest := sha256.Sum256(raw)
	fi.SHA256 = hex.EncodeToString(digest[:])
	unpacked := int64(len(raw))
	var body io.Reader = ctxReader{ctx, bytes.NewReader(raw)}
	var counted *countingReader
	if len(raw) >= 2 && raw[0] == 0x1f && raw[1] == 0x8b {
		fi.Compressed = true
		zr, err := gzip.NewReader(bytes.NewReader(raw))
		if err != nil {
			return fi, 0, refuse("%s is not a save file of this game (%s)", name, trimErr(err))
		}
		defer zr.Close()
		counted = &countingReader{r: io.LimitReader(ctxReader{ctx, zr}, limit+1)}
		body = counted
	} else if unpacked > limit {
		return fi, 0, tooLarge()
	}
	var sum *summaryScan
	if name == GlobalName {
		sum = &summaryScan{}
	}
	facts, err := scanJSONSummary(body, sum)
	if ctx.Err() != nil {
		return fi, 0, ErrTooSlow
	}
	if counted != nil {
		if counted.n > limit {
			return fi, 0, tooLarge()
		}
		unpacked = counted.n
	}
	fi, err = judge(name, fi, facts, err)
	if err == nil && sum != nil && unpacked <= summaryParseBytes {
		fi.summary = sum.result()
	}
	return fi, unpacked, err
}

// judge turns what the JSON scan found into the file's verdict.
func judge(name string, fi FileInfo, facts jsonFacts, err error) (FileInfo, error) {
	if err != nil {
		if errors.Is(err, errDepth) {
			return fi, refuse("%s is not a save file of this game (nested too deeply)", name)
		}
		if errors.Is(err, errJSON) {
			return fi, refuse("%s is not a save file of this game (not strict JSON)", name)
		}
		return fi, refuse("%s is not a save file of this game (%s)", name, trimErr(err))
	}
	if !facts.topObject {
		return fi, refuse("%s is not a save file of this game (not an object)", name)
	}
	if facts.versionCount > 1 {
		return fi, refuse("%s is not a save file of this game (member '%s' appears twice)", name, versionMember)
	}
	if name == GlobalName {
		version := 0
		if facts.versionCount == 1 {
			if !facts.versionInt {
				return fi, refuse("%s has no usable save version", name)
			}
			v, ok := smallInt(facts.versionText)
			if !ok || v > MaxSaveVersion {
				return fi, refuse("%s was written by a newer game version (this game reads up to save version %d)",
					name, MaxSaveVersion)
			}
			version = v
		}
		fi.SaveVersion = &version
		c := max(facts.campaigns, 0)
		fi.Campaigns = &c
	}
	return fi, nil
}

// smallInt parses an integer literal; ok is false when it is above 1e9
// (larger than any save version), and negative values come out as 0.
func smallInt(text string) (int, bool) {
	if strings.HasPrefix(text, "-") {
		return 0, true
	}
	if len(text) > 9 || text == "" {
		return 0, false
	}
	v := 0
	for i := 0; i < len(text); i++ {
		v = v*10 + int(text[i]-'0')
	}
	return v, true
}

type countingReader struct {
	r io.Reader
	n int64
}

func (c *countingReader) Read(p []byte) (int, error) {
	n, err := c.r.Read(p)
	c.n += int64(n)
	return n, err
}

// checkLocalNames compares each entry's name in the central directory with
// the name in front of its data (the local header), as the PC reader does.
// Go's reader takes names from the central directory only, so a crafted
// archive could otherwise show other tools another name.
//
// The central directory is walked here a second time, strictly: one end
// record that closes the file (a comment is allowed, trailing bytes are not),
// no ZIP64 (an archive within these limits never needs it), and every entry
// must be the one Go's reader found at the same position, with its data at
// the same offset.
func checkLocalNames(data []byte, zr *zip.Reader) error {
	bad := refuse("not a save archive (its directory is not in the form this format uses)")
	le16 := func(p int64) int64 { return int64(binary.LittleEndian.Uint16(data[p:])) }
	le32 := func(p int64) int64 { return int64(binary.LittleEndian.Uint32(data[p:])) }
	size := int64(len(data))
	end := int64(-1)
	for p := size - 22; p >= 0 && p >= size-22-0xffff; p-- {
		if le32(p) == 0x06054b50 && p+22+le16(p+20) == size {
			end = p
			break
		}
	}
	if end < 0 {
		return bad
	}
	count, cdSize, cdOffset := le16(end+10), le32(end+12), le32(end+16)
	if le16(end+4) != 0 || le16(end+6) != 0 || le16(end+8) != count ||
		count == 0xffff || cdSize == 0xffffffff || cdOffset == 0xffffffff || int(count) != len(zr.File) {
		return bad
	}
	cdStart := end - cdSize
	base := cdStart - cdOffset
	if cdStart < 0 || base < 0 {
		return bad
	}
	p := cdStart
	for _, f := range zr.File {
		if p+46 > end || le32(p) != 0x02014b50 {
			return bad
		}
		n, extra, comment := le16(p+28), le16(p+30), le16(p+32)
		if p+46+n+extra+comment > end || string(data[p+46:p+46+n]) != f.Name {
			return bad
		}
		h := base + le32(p+42)
		p += 46 + n + extra + comment
		if h < 0 || h+30 > size || le32(h) != 0x04034b50 {
			return bad
		}
		ln, lx := le16(h+26), le16(h+28)
		if h+30+ln+lx > size {
			return bad
		}
		off, err := f.DataOffset()
		if err != nil || off != h+30+ln+lx {
			return bad
		}
		if string(data[h+30:h+30+ln]) != f.Name {
			return refuse("not a save archive (the names in the directory and in front of an entry differ)")
		}
	}
	if p != end {
		return bad
	}
	return nil
}
