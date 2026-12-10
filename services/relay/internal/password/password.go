// SPDX-License-Identifier: AGPL-3.0-or-later

// Package password hashes and checks account passwords with argon2id.
//
// Hashes are stored in the PHC string format
// ($argon2id$v=19$m=<KiB>,t=<passes>,p=<lanes>$<salt>$<hash>, unpadded
// base64), so the parameters travel with each hash and can be raised later.
// Each hash takes Params.MemoryKiB of memory while it runs; a semaphore
// bounds how many run at once, so a burst of sign-ins cannot exhaust memory.
package password

import (
	"context"
	"crypto/rand"
	"crypto/subtle"
	"encoding/base64"
	"errors"
	"fmt"
	"strings"
	"unicode/utf8"

	"golang.org/x/crypto/argon2"
)

// Rules for a new password.
const (
	MinRunes = 15
	MaxRunes = 128
)

// Params are argon2id's cost parameters.
type Params struct {
	MemoryKiB uint32
	Passes    uint32
	Lanes     uint8
}

// Default is above OWASP's minimum for argon2id (19 MiB, 2 passes, 1 lane):
// 64 MiB, 2 passes, 1 lane.
var Default = Params{MemoryKiB: 64 << 10, Passes: 2, Lanes: 1}

// Minimum is OWASP's minimum; weaker parameters are refused at start-up.
var Minimum = Params{MemoryKiB: 19 << 10, Passes: 2, Lanes: 1}

const (
	saltLen = 16
	keyLen  = 32
	// Bounds for parameters read back from a stored hash, so that a damaged
	// or planted row cannot make one check take gigabytes.
	maxMemoryKiB = 1 << 20
	maxPasses    = 16
)

// ErrBusy is returned when no hashing slot became free before the context
// ended.
var ErrBusy = errors.New("password hashing is busy")

// ErrMalformed is returned for a stored hash that cannot be parsed.
var ErrMalformed = errors.New("malformed password hash")

// Hasher hashes and verifies passwords with bounded concurrency.
type Hasher struct {
	params Params
	slots  chan struct{}
	dummy  string // a hash of a random password, for unknown account names
}

// New returns a Hasher using p that runs at most concurrent hashes at once.
func New(p Params, concurrent int) (*Hasher, error) {
	if concurrent < 1 {
		concurrent = 1
	}
	h := &Hasher{params: p, slots: make(chan struct{}, concurrent)}
	var random [24]byte
	_, _ = rand.Read(random[:])
	d, err := h.Hash(context.Background(), base64.RawStdEncoding.EncodeToString(random[:]))
	if err != nil {
		return nil, err
	}
	h.dummy = d
	return h, nil
}

// Check reports why a new password is not acceptable, or "" when it is. The
// rules are length only (no composition rules): 15 to 128 characters, valid
// UTF-8, no control characters, and not the account name.
func Check(pw, accountName string) string {
	if !utf8.ValidString(pw) {
		return "the password is not valid text"
	}
	n := utf8.RuneCountInString(pw)
	if n < MinRunes {
		return fmt.Sprintf("the password needs at least %d characters", MinRunes)
	}
	if n > MaxRunes {
		return fmt.Sprintf("the password may have at most %d characters", MaxRunes)
	}
	for _, r := range pw {
		if r < 0x20 || r == 0x7f {
			return "the password contains a control character"
		}
	}
	if strings.EqualFold(strings.TrimSpace(pw), strings.TrimSpace(accountName)) {
		return "the password must not be the account name"
	}
	return ""
}

func (h *Hasher) acquire(ctx context.Context) error {
	select {
	case h.slots <- struct{}{}:
		return nil
	case <-ctx.Done():
		return ErrBusy
	}
}

func (h *Hasher) release() { <-h.slots }

// Hash returns the PHC string of a new hash of pw with a fresh salt.
func (h *Hasher) Hash(ctx context.Context, pw string) (string, error) {
	salt := make([]byte, saltLen)
	_, _ = rand.Read(salt)
	if err := h.acquire(ctx); err != nil {
		return "", err
	}
	key := argon2.IDKey([]byte(pw), salt, h.params.Passes, h.params.MemoryKiB, h.params.Lanes, keyLen)
	h.release()
	return encode(h.params, salt, key), nil
}

func encode(p Params, salt, key []byte) string {
	b64 := base64.RawStdEncoding
	return fmt.Sprintf("$argon2id$v=%d$m=%d,t=%d,p=%d$%s$%s", argon2.Version, p.MemoryKiB, p.Passes, p.Lanes,
		b64.EncodeToString(salt), b64.EncodeToString(key))
}

func decode(encoded string) (Params, []byte, []byte, error) {
	var p Params
	parts := strings.Split(encoded, "$")
	if len(parts) != 6 || parts[0] != "" || parts[1] != "argon2id" || parts[2] != fmt.Sprintf("v=%d", argon2.Version) {
		return p, nil, nil, ErrMalformed
	}
	var m, t, l uint64
	if n, err := fmt.Sscanf(parts[3], "m=%d,t=%d,p=%d", &m, &t, &l); err != nil || n != 3 ||
		fmt.Sprintf("m=%d,t=%d,p=%d", m, t, l) != parts[3] {
		return p, nil, nil, ErrMalformed
	}
	if m < 8 || m > maxMemoryKiB || t < 1 || t > maxPasses || l < 1 || l > 255 || m < 8*l {
		return p, nil, nil, ErrMalformed
	}
	b64 := base64.RawStdEncoding
	salt, err1 := b64.DecodeString(parts[4])
	key, err2 := b64.DecodeString(parts[5])
	if err1 != nil || err2 != nil || len(salt) < 8 || len(key) < 16 || len(key) > 64 {
		return p, nil, nil, ErrMalformed
	}
	return Params{MemoryKiB: uint32(m), Passes: uint32(t), Lanes: uint8(l)}, salt, key, nil
}

// Verify reports whether pw matches the stored hash, and whether the hash
// was made with other parameters than the current ones (then the caller
// may store a new hash).
func (h *Hasher) Verify(ctx context.Context, pw, encoded string) (ok, stale bool, err error) {
	p, salt, key, err := decode(encoded)
	if err != nil {
		return false, false, err
	}
	if err := h.acquire(ctx); err != nil {
		return false, false, err
	}
	got := argon2.IDKey([]byte(pw), salt, p.Passes, p.MemoryKiB, p.Lanes, uint32(len(key)))
	h.release()
	return subtle.ConstantTimeCompare(got, key) == 1, p != h.params, nil
}

// Dummy runs one verification against a hash nobody can match. Sign-in
// calls it for an unknown name, so that the answer takes as long as for a
// known one.
func (h *Hasher) Dummy(ctx context.Context, pw string) error {
	_, _, err := h.Verify(ctx, pw, h.dummy)
	return err
}
