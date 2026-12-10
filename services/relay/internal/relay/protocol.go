// SPDX-License-Identifier: AGPL-3.0-or-later

package relay

import (
	"encoding/json"
	"time"

	"github.com/coder/websocket"
)

// ProtoVersion is the protocol version spoken by this relay (see PROTOCOL.md).
const ProtoVersion = 1

// MaxRoomPeers is the upper bound for max_peers (host included).
const MaxRoomPeers = 3

// MaxControlFrame bounds JSON text frames sent by clients.
const MaxControlFrame = 4096

// maxTagLen bounds the "app" and "net" strings.
const maxTagLen = 32

// Error codes carried in {"op":"error","code":...}.
const (
	ErrBadRequest       = "bad_request"
	ErrUnsupportedProto = "unsupported_proto"
	ErrRoomNotFound     = "room_not_found"
	ErrRoomFull         = "room_full"
	ErrAppMismatch      = "app_mismatch"
	ErrNetMismatch      = "net_mismatch"
	ErrRateLimited      = "rate_limited"
	ErrServerFull       = "server_full"
	ErrPayloadTooLarge  = "payload_too_large"
	// ErrKicked is sent to a client the host removed (op "kick").
	ErrKicked = "kicked"
	// ErrKeyRequired answers a handshake without the right key on a server
	// that has one (K2C_RELAY_KEY).
	ErrKeyRequired = "key_required"
)

// room_closed reasons.
const (
	ReasonHostLeft = "host_left"
	ReasonIdle     = "idle_timeout"
	ReasonShutdown = "shutdown"
	// ReasonMaxAge: the room reached K2C_RELAY_ROOM_MAX_AGE.
	ReasonMaxAge = "max_age"
)

// joinRefusedEvery is the least time between two join_refused notices to one
// host: they become notifications on the host's screen.
const joinRefusedEvery = 10 * time.Second

// WebSocket close codes used by the relay.
const (
	// CloseProtocolError follows an {"op":"error"} frame; the close reason
	// is the error code.
	CloseProtocolError websocket.StatusCode = 4000
	// CloseRoomClosed follows {"op":"room_closed"} for host_left and
	// idle_timeout; the close reason is the room_closed reason.
	CloseRoomClosed websocket.StatusCode = 4001
	// Server shutdown uses the standard 1001 (going away) and oversized
	// frames the standard 1009 (message too big).
)

// inMsg is the union of all client control messages. Pointer fields let
// us tell "absent" from "zero".
type inMsg struct {
	Op       string          `json:"op"`
	Proto    *int            `json:"proto"`
	App      *string         `json:"app"`
	Net      *string         `json:"net"`
	MaxPeers *int            `json:"max_peers"`
	Code     *string         `json:"code"`
	Patch    json.RawMessage `json:"patch"` // optional; anything but a well-formed string counts as absent
	Key      json.RawMessage `json:"key"`   // optional; only a string can match, and an open server never reads it
	T        json.RawMessage `json:"t"`
	Locked   *bool           `json:"locked"`
	Peer     *int            `json:"peer"`
}

type hostedMsg struct {
	Op       string   `json:"op"`
	Code     string   `json:"code"`
	Peer     int      `json:"peer"`
	MaxPeers int      `json:"max_peers"`
	Ice      *iceInfo `json:"ice,omitempty"`
}

type joinedMsg struct {
	Op    string   `json:"op"`
	Peer  int      `json:"peer"`
	Host  int      `json:"host"`
	Peers []int    `json:"peers"`
	Ice   *iceInfo `json:"ice,omitempty"`
}

// iceInfo is the deployment's STUN servers for the direct path between
// players (K2C_RELAY_STUN, PROTOCOL.md 3). Absent when none is configured:
// the clients then use host candidates only.
type iceInfo struct {
	Stun []string `json:"stun"`
}

// iceFor is the "ice" member of hosted and joined for this configuration.
func iceFor(stun []string) *iceInfo {
	if len(stun) == 0 {
		return nil
	}
	return &iceInfo{Stun: append([]string(nil), stun...)}
}

type peerMsg struct {
	Op   string `json:"op"`
	Peer int    `json:"peer"`
}

type roomClosedMsg struct {
	Op     string `json:"op"`
	Reason string `json:"reason"`
}

type errorMsg struct {
	Op      string `json:"op"`
	Code    string `json:"code"`
	Message string `json:"message"`
	// With net_mismatch, for a joiner that sent "patch": the host's values.
	HostNet   string `json:"host_net,omitempty"`
	HostPatch string `json:"host_patch,omitempty"`
}

// joinRefusedMsg tells a host (one that sent "patch") that somebody could not
// join because of the versions: net and patch are the joiner's.
type joinRefusedMsg struct {
	Op    string `json:"op"`
	Code  string `json:"code"`
	Net   string `json:"net"`
	Patch string `json:"patch,omitempty"`
}

type pongMsg struct {
	Op string          `json:"op"`
	T  json.RawMessage `json:"t,omitempty"`
}

type lockedMsg struct {
	Op     string `json:"op"`
	Locked bool   `json:"locked"`
}

// mustJSON marshals values that cannot fail to marshal.
func mustJSON(v any) []byte {
	b, err := json.Marshal(v)
	if err != nil {
		panic(err)
	}
	return b
}

// validTag reports whether s is an acceptable "app" or "net" value:
// 1..32 bytes of printable ASCII. Restricting the charset keeps logs clean.
func validTag(s string) bool {
	if len(s) == 0 || len(s) > maxTagLen {
		return false
	}
	for i := 0; i < len(s); i++ {
		if s[i] < 0x20 || s[i] > 0x7e {
			return false
		}
	}
	return true
}

// patchOf reads the optional "patch" of a handshake: 1..32 printable ASCII
// characters without space. Anything else (absent, another JSON type, empty,
// too long, other characters) is "": a client's patch never fails a handshake.
func patchOf(raw json.RawMessage) string {
	if len(raw) == 0 || raw[0] != '"' {
		return ""
	}
	var s string
	if json.Unmarshal(raw, &s) != nil || len(s) == 0 || len(s) > maxTagLen {
		return ""
	}
	for i := 0; i < len(s); i++ {
		if s[i] <= 0x20 || s[i] > 0x7e {
			return ""
		}
	}
	return s
}

// isJSONNumber reports whether raw is a JSON number literal.
func isJSONNumber(raw json.RawMessage) bool {
	if len(raw) == 0 {
		return false
	}
	var n json.Number
	if err := json.Unmarshal(raw, &n); err != nil {
		return false
	}
	return raw[0] != '"' && n != "" // rejects quoted numbers and null
}
