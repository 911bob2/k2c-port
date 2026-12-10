// SPDX-License-Identifier: AGPL-3.0-or-later

package relay

import (
	"context"
	"encoding/binary"
	"os"
	"strconv"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/coder/websocket"
)

// TestSoak runs many rooms exchanging paced traffic in both directions and
// verifies there is no loss and no reordering. It is skipped unless
// K2C_SOAK_SECONDS is set. Optional knobs:
//
//	K2C_SOAK_ROOMS  rooms (host + 2 clients each), default 50
//	K2C_SOAK_RATE   frames per second per stream, default 200
//	K2C_SOAK_SIZE   payload bytes, default 256
//
// Example: K2C_SOAK_SECONDS=30 go test ./internal/relay -run TestSoak -v
func TestSoak(t *testing.T) {
	secs := envInt("K2C_SOAK_SECONDS", 0)
	if secs <= 0 {
		t.Skip("set K2C_SOAK_SECONDS to run the soak test")
	}
	rooms := envInt("K2C_SOAK_ROOMS", 50)
	rate := envInt("K2C_SOAK_RATE", 200)
	size := envInt("K2C_SOAK_SIZE", 256)
	if size < 8 {
		size = 8
	}
	ts := startServer(t, nil)

	// A stream is one sender->receiver direction; 4 per room.
	type stream struct {
		sent atomic.Int64
		recv atomic.Int64
	}
	type member struct {
		c  *wsClient
		id byte
	}
	var allStreams []*stream
	type roomSet struct {
		host    *wsClient
		clients []member
		// streams[i]: host->client i, streams[2+i]: client i->host
		streams [4]*stream
	}
	sets := make([]*roomSet, rooms)
	for r := range sets {
		h, code := ts.host()
		rs := &roomSet{host: h}
		for i := 0; i < 2; i++ {
			c, id := ts.join(h, code)
			rs.clients = append(rs.clients, member{c, byte(id)})
		}
		for i := range rs.streams {
			rs.streams[i] = &stream{}
			allStreams = append(allStreams, rs.streams[i])
		}
		sets[r] = rs
	}
	t.Logf("soak: %d rooms, %d streams, %d frames/s/stream, %d s", rooms, len(allStreams), rate, secs)

	ctx, cancel := context.WithTimeout(context.Background(), time.Duration(secs)*time.Second)
	defer cancel()
	var failures atomic.Int64
	var senders, receivers sync.WaitGroup

	send := func(c *wsClient, dst byte, st *stream) {
		defer senders.Done()
		buf := make([]byte, 1+size)
		buf[0] = dst
		tick := time.NewTicker(time.Second / time.Duration(rate))
		defer tick.Stop()
		for seq := uint64(0); ; seq++ {
			select {
			case <-ctx.Done():
				return
			case <-tick.C:
			}
			binary.BigEndian.PutUint64(buf[1:9], seq)
			wctx, wcancel := context.WithTimeout(context.Background(), 10*time.Second)
			err := c.c.Write(wctx, websocket.MessageBinary, buf)
			wcancel()
			if err != nil {
				t.Errorf("write: %v", err)
				failures.Add(1)
				return
			}
			st.sent.Add(1)
		}
	}
	// recv reads frames for one connection and dispatches by source id.
	recv := func(c *wsClient, bySrc map[byte]*stream, stopAt *atomic.Bool) {
		defer receivers.Done()
		next := map[byte]uint64{}
		for {
			rctx, rcancel := context.WithTimeout(context.Background(), 20*time.Second)
			typ, b, err := c.c.Read(rctx)
			rcancel()
			if err != nil {
				if !stopAt.Load() {
					t.Errorf("read: %v", err)
					failures.Add(1)
				}
				return
			}
			if typ != websocket.MessageBinary {
				continue // pong
			}
			st := bySrc[b[0]]
			seq := binary.BigEndian.Uint64(b[1:9])
			if st == nil || seq != next[b[0]] {
				t.Errorf("src %d: got seq %d, want %d", b[0], seq, next[b[0]])
				failures.Add(1)
				return
			}
			next[b[0]]++
			st.recv.Add(1)
		}
	}

	var stopping atomic.Bool
	for _, rs := range sets {
		hostBySrc := map[byte]*stream{}
		for i, m := range rs.clients {
			senders.Add(2)
			go send(rs.host, m.id, rs.streams[i])
			go send(m.c, 0, rs.streams[2+i])
			hostBySrc[m.id] = rs.streams[2+i]
			receivers.Add(1)
			go recv(m.c, map[byte]*stream{0: rs.streams[i]}, &stopping)
		}
		receivers.Add(1)
		go recv(rs.host, hostBySrc, &stopping)
	}
	senders.Wait()

	// Wait for every receiver to catch up with what was sent.
	deadline := time.Now().Add(15 * time.Second)
	for {
		behind := 0
		for _, st := range allStreams {
			if st.recv.Load() != st.sent.Load() {
				behind++
			}
		}
		if behind == 0 || failures.Load() > 0 {
			break
		}
		if time.Now().After(deadline) {
			t.Fatalf("%d streams did not receive everything", behind)
		}
		time.Sleep(20 * time.Millisecond)
	}
	stopping.Store(true)
	var total int64
	for _, st := range allStreams {
		total += st.sent.Load()
	}
	for _, rs := range sets {
		rs.host.c.Close(websocket.StatusNormalClosure, "")
		for _, m := range rs.clients {
			m.c.c.Close(websocket.StatusNormalClosure, "")
		}
	}
	receivers.Wait()
	if failures.Load() > 0 {
		t.Fatalf("%d failures", failures.Load())
	}
	t.Logf("soak: %d frames delivered in order, none lost; slow-consumer drops: %d",
		total, ts.srv.hub.metrics.slowConsumers.Load())
	if ts.srv.hub.metrics.slowConsumers.Load() != 0 {
		t.Fatal("unexpected slow-consumer disconnects")
	}
}

func envInt(name string, def int) int {
	if v := os.Getenv(name); v != "" {
		if n, err := strconv.Atoi(v); err == nil {
			return n
		}
	}
	return def
}
