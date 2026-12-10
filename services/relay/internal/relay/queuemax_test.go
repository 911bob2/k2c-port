// SPDX-License-Identifier: AGPL-3.0-or-later

package relay

import (
	"sync"
	"sync/atomic"
	"testing"
)

// raiseTo keeps the largest value it was given, also when called at once.
func TestRaiseToKeepsTheMaximum(t *testing.T) {
	var m atomic.Int64
	var wg sync.WaitGroup
	for i := int64(1); i <= 200; i++ {
		wg.Add(1)
		go func(v int64) {
			defer wg.Done()
			raiseTo(&m, v)
		}(i)
	}
	wg.Wait()
	raiseTo(&m, 5)
	if m.Load() != 200 {
		t.Fatalf("max = %d", m.Load())
	}
}
