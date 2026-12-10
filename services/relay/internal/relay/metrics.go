// SPDX-License-Identifier: AGPL-3.0-or-later

package relay

import (
	"fmt"
	"io"
	"sort"
	"strconv"
	"sync/atomic"
)

// metrics are plain atomic counters rendered in the Prometheus text
// exposition format by hand; no client library needed.
type metrics struct {
	roomsCreated    atomic.Uint64
	roomsClosed     atomic.Uint64
	connsAccepted   atomic.Uint64
	connsRejected   atomic.Uint64 // pre-upgrade rejections (429/503)
	framesForwarded atomic.Uint64
	bytesForwarded  atomic.Uint64
	framesDropped   atomic.Uint64
	slowConsumers   atomic.Uint64
	// The fullest any peer's send queue has been since start (bytes, frames):
	// how close a receiver came to the slow-consumer bound.
	queueMaxBytes     atomic.Int64
	queueMaxFrames    atomic.Int64
	pingTimeouts      atomic.Uint64
	hostsRateLimited  atomic.Uint64 // "host" refused by the room-creation rate
	keyRefused        atomic.Uint64 // handshakes without the right key
	shapedWaits       atomic.Uint64 // times a reader waited for byte tokens
	shapedWaitNanos   atomic.Uint64 // ... and for how long in all
	shapedWaitMax     atomic.Int64  // the longest single wait (nanoseconds)
	joinsRefusedTold  atomic.Uint64 // join_refused notices sent to hosts
	oversizedFrames   atomic.Uint64
	joinResults       map[string]*atomic.Uint64 // read-only after init
	roomClosedReasons map[string]*atomic.Uint64 // read-only after init
}

func newMetrics() *metrics {
	m := &metrics{
		joinResults:       map[string]*atomic.Uint64{},
		roomClosedReasons: map[string]*atomic.Uint64{},
	}
	for _, k := range []string{"ok", ErrBadRequest, ErrUnsupportedProto, ErrRoomNotFound, ErrRoomFull,
		ErrAppMismatch, ErrNetMismatch, ErrRateLimited, ErrKeyRequired} {
		m.joinResults[k] = new(atomic.Uint64)
	}
	for _, k := range []string{ReasonHostLeft, ReasonIdle, ReasonShutdown, ReasonMaxAge} {
		m.roomClosedReasons[k] = new(atomic.Uint64)
	}
	return m
}

func (m *metrics) joinResult(code string) {
	if c, ok := m.joinResults[code]; ok {
		c.Add(1)
	}
}

func (m *metrics) roomClosed(reason string) {
	m.roomsClosed.Add(1)
	if c, ok := m.roomClosedReasons[reason]; ok {
		c.Add(1)
	}
}

type gaugeSnapshot struct {
	rooms, peers, conns int
	queuedBytes         int64
	uptimeS             int64
	version             string
}

func (m *metrics) write(w io.Writer, g gaugeSnapshot) {
	p := func(name, typ, help string) {
		fmt.Fprintf(w, "# HELP %s %s\n# TYPE %s %s\n", name, help, name, typ)
	}
	p("k2c_relay_build_info", "gauge", "Build information.")
	fmt.Fprintf(w, "k2c_relay_build_info{version=%s} 1\n", strconv.Quote(g.version))
	p("k2c_relay_uptime_seconds", "gauge", "Seconds since the process started.")
	fmt.Fprintf(w, "k2c_relay_uptime_seconds %d\n", g.uptimeS)
	p("k2c_relay_rooms", "gauge", "Live rooms.")
	fmt.Fprintf(w, "k2c_relay_rooms %d\n", g.rooms)
	p("k2c_relay_peers", "gauge", "Peers (hosts and clients) in live rooms.")
	fmt.Fprintf(w, "k2c_relay_peers %d\n", g.peers)
	p("k2c_relay_connections", "gauge", "Open WebSocket connections, including ones still handshaking.")
	fmt.Fprintf(w, "k2c_relay_connections %d\n", g.conns)

	p("k2c_relay_queued_bytes", "gauge", "Payload bytes waiting in all send queues together.")
	fmt.Fprintf(w, "k2c_relay_queued_bytes %d\n", g.queuedBytes)
	p("k2c_relay_send_queue_max_bytes", "gauge", "Largest payload bytes any peer's send queue has held since start.")
	fmt.Fprintf(w, "k2c_relay_send_queue_max_bytes %d\n", m.queueMaxBytes.Load())
	p("k2c_relay_send_queue_max_frames", "gauge", "Largest number of frames any peer's send queue has held since start.")
	fmt.Fprintf(w, "k2c_relay_send_queue_max_frames %d\n", m.queueMaxFrames.Load())

	counter := func(name, help string, v uint64) {
		p(name, "counter", help)
		fmt.Fprintf(w, "%s %d\n", name, v)
	}
	counter("k2c_relay_rooms_created_total", "Rooms created.", m.roomsCreated.Load())
	counter("k2c_relay_connections_accepted_total", "WebSocket connections accepted.", m.connsAccepted.Load())
	counter("k2c_relay_connections_rejected_total", "Connection attempts rejected before upgrade (limits).", m.connsRejected.Load())
	counter("k2c_relay_frames_forwarded_total", "Binary frames forwarded.", m.framesForwarded.Load())
	counter("k2c_relay_bytes_forwarded_total", "Binary payload bytes forwarded.", m.bytesForwarded.Load())
	counter("k2c_relay_frames_dropped_total", "Binary frames dropped (bad or unknown destination).", m.framesDropped.Load())
	counter("k2c_relay_slow_consumer_disconnects_total", "Peers dropped because their send queue overflowed or a write timed out.", m.slowConsumers.Load())
	counter("k2c_relay_ping_timeouts_total", "Peers dropped for not answering WebSocket pings.", m.pingTimeouts.Load())
	counter("k2c_relay_oversized_frames_total", "Connections closed for oversized frames.", m.oversizedFrames.Load())
	counter("k2c_relay_hosts_rate_limited_total", "Host requests refused by the room-creation rate.", m.hostsRateLimited.Load())
	counter("k2c_relay_key_refused_total", "Handshakes without the right key (closed servers).", m.keyRefused.Load())
	counter("k2c_relay_shaped_waits_total", "Times a connection was read more slowly because it sent faster than its byte rate.", m.shapedWaits.Load())
	p("k2c_relay_shaped_wait_seconds_total", "counter", "Seconds connections were held back by the byte rate, in all.")
	fmt.Fprintf(w, "k2c_relay_shaped_wait_seconds_total %.3f\n", float64(m.shapedWaitNanos.Load())/1e9)
	p("k2c_relay_shaped_wait_max_seconds", "gauge", "Longest single wait of a reader for byte tokens since start.")
	fmt.Fprintf(w, "k2c_relay_shaped_wait_max_seconds %.3f\n", float64(m.shapedWaitMax.Load())/1e9)
	counter("k2c_relay_join_refused_notices_total", "join_refused notices sent to hosts.", m.joinsRefusedTold.Load())

	labelled := func(name, help, label string, mm map[string]*atomic.Uint64) {
		p(name, "counter", help)
		keys := make([]string, 0, len(mm))
		for k := range mm {
			keys = append(keys, k)
		}
		sort.Strings(keys)
		for _, k := range keys {
			fmt.Fprintf(w, "%s{%s=%s} %d\n", name, label, strconv.Quote(k), mm[k].Load())
		}
	}
	labelled("k2c_relay_joins_total", "Join attempts by result.", "result", m.joinResults)
	labelled("k2c_relay_rooms_closed_total", "Rooms closed by reason.", "reason", m.roomClosedReasons)
}
