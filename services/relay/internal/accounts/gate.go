// SPDX-License-Identifier: AGPL-3.0-or-later

package accounts

import "sync"

// gate bounds how many requests of one kind run at once, in all and per
// account. It never waits: a request that finds it full is refused, so a
// client that stalls cannot make others queue behind it.
type gate struct {
	mu         sync.Mutex
	total, per int
	n          int
	byAccount  map[int64]int
}

func newGate(total, perAccount int) *gate {
	return &gate{total: total, per: perAccount, byAccount: map[int64]int{}}
}

// enter takes a place for account and reports whether there was one; call
// leave when done.
func (g *gate) enter(account int64) bool {
	g.mu.Lock()
	defer g.mu.Unlock()
	if g.n >= g.total || g.byAccount[account] >= g.per {
		return false
	}
	g.n++
	g.byAccount[account]++
	return true
}

func (g *gate) leave(account int64) {
	g.mu.Lock()
	defer g.mu.Unlock()
	g.n--
	if g.byAccount[account]--; g.byAccount[account] <= 0 {
		delete(g.byAccount, account)
	}
}
