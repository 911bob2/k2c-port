// SPDX-License-Identifier: AGPL-3.0-or-later

package main

import (
	"encoding/binary"
	"net/netip"
)

// The part of STUN (RFC 8489) this server speaks: it answers a Binding
// Request with the address the request came from, and nothing else.
const (
	headerLen      = 20
	magicCookie    = 0x2112A442
	bindingRequest = 0x0001
	bindingSuccess = 0x0101
	attrXorMapped  = 0x0020
	familyIPv4     = 0x01
	familyIPv6     = 0x02

	// maxRequest is the largest datagram looked at. A Binding Request to a
	// STUN server is a bare header or a header with a few short attributes.
	maxRequest = 1280
	// maxResponse is the largest answer: header, and an IPv6 address.
	maxResponse = headerLen + 4 + 20
	// minSourcePort: nothing behind a NAT asks from a system port, and a
	// forged request "from" one would aim the answer at a service there.
	minSourcePort = 1024
)

// answer writes the Binding Success Response for a datagram that came from
// src into buf (at least maxResponse long) and returns it, or returns nil
// when the datagram is not a Binding Request this server answers.
//
// Only requests are answered: never a response, an error or an indication,
// so two STUN servers cannot be made to answer each other. Attributes of the
// request are not read. The answer carries no attribute but the address, so
// it is at most 44 bytes for a request of at least 20.
func answer(buf, packet []byte, src netip.AddrPort) []byte {
	if len(packet) < headerLen || len(packet) > maxRequest {
		return nil
	}
	if binary.BigEndian.Uint16(packet[0:2]) != bindingRequest {
		return nil
	}
	length := int(binary.BigEndian.Uint16(packet[2:4]))
	if length%4 != 0 || headerLen+length != len(packet) {
		return nil
	}
	if binary.BigEndian.Uint32(packet[4:8]) != magicCookie {
		return nil
	}
	addr := src.Addr().Unmap()
	if !addr.IsValid() || src.Port() < minSourcePort {
		return nil
	}

	out := buf[:headerLen+4]
	binary.BigEndian.PutUint16(out[0:2], bindingSuccess)
	binary.BigEndian.PutUint32(out[4:8], magicCookie)
	copy(out[8:20], packet[8:20]) // the transaction id
	binary.BigEndian.PutUint16(out[20:22], attrXorMapped)

	// XOR-MAPPED-ADDRESS: the port is combined with the top of the cookie,
	// the address with the cookie (and, for IPv6, the transaction id).
	port := src.Port() ^ uint16(magicCookie>>16)
	if addr.Is4() {
		a := addr.As4()
		out = append(out, 0, familyIPv4, byte(port>>8), byte(port))
		for i := range a {
			out = append(out, a[i]^out[4+i])
		}
	} else {
		a := addr.As16()
		out = append(out, 0, familyIPv6, byte(port>>8), byte(port))
		for i := range a {
			out = append(out, a[i]^out[4+i])
		}
	}
	binary.BigEndian.PutUint16(out[22:24], uint16(len(out)-headerLen-4))
	binary.BigEndian.PutUint16(out[2:4], uint16(len(out)-headerLen))
	return out
}

// request writes a Binding Request with the given transaction id into buf.
func request(buf []byte, transaction [12]byte) []byte {
	out := buf[:headerLen]
	binary.BigEndian.PutUint16(out[0:2], bindingRequest)
	binary.BigEndian.PutUint16(out[2:4], 0)
	binary.BigEndian.PutUint32(out[4:8], magicCookie)
	copy(out[8:20], transaction[:])
	return out
}

// mapped reads the address out of a Binding Success Response to the request
// with the given transaction id. It reports false for anything else.
func mapped(packet []byte, transaction [12]byte) (netip.AddrPort, bool) {
	var none netip.AddrPort
	if len(packet) < headerLen || binary.BigEndian.Uint16(packet[0:2]) != bindingSuccess {
		return none, false
	}
	if binary.BigEndian.Uint32(packet[4:8]) != magicCookie || [12]byte(packet[8:20]) != transaction {
		return none, false
	}
	if headerLen+int(binary.BigEndian.Uint16(packet[2:4])) != len(packet) {
		return none, false
	}
	for rest := packet[headerLen:]; len(rest) >= 4; {
		kind := binary.BigEndian.Uint16(rest[0:2])
		size := int(binary.BigEndian.Uint16(rest[2:4]))
		padded := (size + 3) &^ 3
		if len(rest) < 4+padded {
			return none, false
		}
		value := rest[4 : 4+size]
		rest = rest[4+padded:]
		if kind != attrXorMapped || len(value) < 8 {
			continue
		}
		port := binary.BigEndian.Uint16(value[2:4]) ^ uint16(magicCookie>>16)
		switch {
		case value[1] == familyIPv4 && len(value) == 8:
			var a [4]byte
			for i := range a {
				a[i] = value[4+i] ^ packet[4+i]
			}
			return netip.AddrPortFrom(netip.AddrFrom4(a), port), true
		case value[1] == familyIPv6 && len(value) == 20:
			var a [16]byte
			for i := range a {
				a[i] = value[4+i] ^ packet[4+i]
			}
			return netip.AddrPortFrom(netip.AddrFrom16(a), port), true
		}
		return none, false
	}
	return none, false
}
