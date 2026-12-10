/* SPDX-License-Identifier: AGPL-3.0-or-later
 * Copyright (C) the K2C Port contributors.
 *
 * k2c_rtc: one WebRTC data channel to one peer, polled.
 *
 * A thin layer of our own over libdatachannel's C API (rtc.h), compiled into the same shared
 * library (k2c_rtc.dll, libk2c_rtc.so), which exports nothing else. It exists so that the game's
 * managed code never receives a call from native code: libdatachannel calls back on its own
 * threads, this layer turns every callback into an event in a bounded queue, and the caller takes
 * the events with k2c_rtc_next() whenever it likes (the game: once per frame, on its main thread).
 *
 * What one connection is
 *   - one RTCPeerConnection with exactly one data channel: ordered, reliable, negotiated out of
 *     band with stream id 0 (both sides create it; no in-band open handshake). Any other channel
 *     the peer opens is closed at once; a peer that keeps opening them loses the connection.
 *   - no trickle: the local description is handed out once, complete with every candidate, when
 *     gathering has finished (K2C_RTC_EV_DESCRIPTION). k2c_rtc_flush_description() hands it out
 *     earlier with what has been gathered so far.
 *   - no media, no TURN, no WebSocket.
 *
 * Use
 *   offerer:   h = k2c_rtc_create(...); k2c_rtc_offer(h);
 *              ... EV_DESCRIPTION (code OFFER): send its bytes to the peer
 *              ... the peer's answer arrives: k2c_rtc_set_remote(h, sdp, "answer");
 *   answerer:  h = k2c_rtc_create(...); k2c_rtc_set_remote(h, offer, "offer");
 *              ... EV_DESCRIPTION (code ANSWER): send it to the offerer
 *   both:      ... EV_OPEN; k2c_rtc_send() / EV_MESSAGE; ... EV_CLOSED; k2c_rtc_destroy(h).
 *
 * Threads
 *   Every function may be called from any thread, but the calls for one handle are meant to come
 *   from one thread at a time (the game's main thread). None of them calls back into the caller.
 *   k2c_rtc_destroy() blocks until libdatachannel's callbacks for that connection have returned
 *   (normally at once; at most the time a running callback takes, which is a queue append).
 *
 * Bounds (all fixed at compile time; k2c_rtc_limits() reports them)
 *   - at most K2C_RTC_MAX_CONNECTIONS connections at once;
 *   - messages of at most K2C_RTC_MAX_MESSAGE bytes, both ways. Larger outgoing messages are
 *     refused (K2C_RTC_E_TOO_LARGE); a larger incoming one is dropped and reported
 *     (EV_ERROR, code K2C_RTC_ERR_OVERSIZE). libdatachannel itself never reassembles more than
 *     K2C_RTC_MAX_MESSAGE + 1 bytes of one message (it truncates there, and the truncated message
 *     is then dropped here as too large);
 *   - events not yet taken: at most K2C_RTC_MAX_QUEUED_BYTES of message data and
 *     K2C_RTC_MAX_QUEUED_EVENTS events. When a message would pass either, the connection is
 *     faulted: the message is dropped, every later one too, EV_ERROR (K2C_RTC_ERR_OVERFLOW) and
 *     EV_CLOSED (K2C_RTC_CLOSED_OVERFLOW) are queued, and the connection is closed at the
 *     caller's next call for it. Memory stays bounded however long the caller does not poll;
 *   - bytes handed to k2c_rtc_send() and not yet sent: k2c_rtc_send() refuses more once
 *     libdatachannel holds K2C_RTC_MAX_BUFFERED (K2C_RTC_E_FULL). Callers pace themselves with
 *     k2c_rtc_buffered() / EV_BUFFERED_LOW well below that;
 *   - remote descriptions of at most K2C_RTC_MAX_SDP bytes; at most K2C_RTC_MAX_STUN STUN
 *     servers of at most K2C_RTC_MAX_STUN_LENGTH bytes each;
 *   - channels the peer opens besides ours: closed at once; after K2C_RTC_MAX_FOREIGN_CHANNELS
 *     the connection is faulted (EV_ERROR K2C_RTC_ERR_PROTOCOL, EV_CLOSED K2C_RTC_CLOSED_PROTOCOL).
 *   An event with an error is queued even when the queue is full (one per kind of fault), so the
 *   caller always learns why a connection ended.
 *
 * Strings are UTF-8 (SDP and candidates are ASCII), NUL-terminated on the way in; event data on
 * the way out is not NUL-terminated (its length is given).
 */
#ifndef K2C_RTC_H
#define K2C_RTC_H

#ifdef __cplusplus
extern "C" {
#endif

#if defined(_WIN32)
#  if defined(K2C_RTC_BUILD)
#    define K2C_RTC_API __declspec(dllexport)
#  else
#    define K2C_RTC_API __declspec(dllimport)
#  endif
#elif defined(__GNUC__)
#  define K2C_RTC_API __attribute__((visibility("default")))
#else
#  define K2C_RTC_API
#endif

/* Version of this interface; changes whenever a function, constant or event changes meaning. */
#define K2C_RTC_ABI_VERSION 1

/* Bounds (see above). */
#define K2C_RTC_MAX_CONNECTIONS 8
#define K2C_RTC_MAX_MESSAGE 65536
#define K2C_RTC_MAX_QUEUED_BYTES (32 * 1024 * 1024)
#define K2C_RTC_MAX_QUEUED_EVENTS 8192
#define K2C_RTC_MAX_BUFFERED (16 * 1024 * 1024)
#define K2C_RTC_MAX_SDP 16384
#define K2C_RTC_MAX_STUN 4
#define K2C_RTC_MAX_STUN_LENGTH 256
#define K2C_RTC_MAX_FOREIGN_CHANNELS 4

/* Return values: 0 or a positive count/handle/kind on success, one of these on failure. */
#define K2C_RTC_OK 0
#define K2C_RTC_E_INVALID (-1)   /* unknown or destroyed handle, or a bad argument */
#define K2C_RTC_E_STATE (-2)     /* not possible in this state (not open yet, already offered, closed) */
#define K2C_RTC_E_TOO_LARGE (-3) /* message or description over its bound */
#define K2C_RTC_E_FULL (-4)      /* send: K2C_RTC_MAX_BUFFERED reached; try again after EV_BUFFERED_LOW */
#define K2C_RTC_E_SMALL (-5)     /* next/selected_pair: the caller's buffer is too small; *size says how much */
#define K2C_RTC_E_FAILED (-6)    /* libdatachannel refused (bad SDP, out of resources, ...) */
#define K2C_RTC_E_LIMIT (-7)     /* create: K2C_RTC_MAX_CONNECTIONS connections exist */

/* Event kinds, returned by k2c_rtc_next(). */
#define K2C_RTC_EV_DESCRIPTION 1   /* data: the local SDP, complete; code: K2C_RTC_SDP_* (| K2C_RTC_SDP_PARTIAL) */
#define K2C_RTC_EV_OPEN 2          /* the data channel is open; k2c_rtc_send() works from now on */
#define K2C_RTC_EV_MESSAGE 3       /* data: one message; code: 0 binary, 1 text (from a browser's send(string)) */
#define K2C_RTC_EV_CLOSED 4        /* the connection is over, for good; code: K2C_RTC_CLOSED_*. Last event. */
#define K2C_RTC_EV_ERROR 5         /* code: K2C_RTC_ERR_*; data: a short ASCII text for logs */
#define K2C_RTC_EV_BUFFERED_LOW 6  /* the send buffer fell to the threshold of k2c_rtc_set_low_threshold() */
#define K2C_RTC_EV_STATE 7         /* code: connection state, K2C_RTC_STATE_* (for logs and tests) */

#define K2C_RTC_SDP_OFFER 1
#define K2C_RTC_SDP_ANSWER 2
#define K2C_RTC_SDP_PARTIAL 0x100  /* handed out by k2c_rtc_flush_description() before gathering ended */

#define K2C_RTC_CLOSED_CHANNEL 1   /* the peer closed the channel (or its connection) */
#define K2C_RTC_CLOSED_FAILED 2    /* ICE or DTLS failed, or the peer stopped answering (consent lost) */
#define K2C_RTC_CLOSED_LOCAL 3     /* k2c_rtc_close() */
#define K2C_RTC_CLOSED_OVERFLOW 4  /* the event queue passed its bound (the caller did not poll) */
#define K2C_RTC_CLOSED_PROTOCOL 5  /* the peer broke a rule (too many foreign channels) */

#define K2C_RTC_ERR_OVERSIZE 1     /* a message over K2C_RTC_MAX_MESSAGE arrived and was dropped */
#define K2C_RTC_ERR_OVERFLOW 2     /* the event queue passed its bound; the connection is faulted */
#define K2C_RTC_ERR_PROTOCOL 3     /* the peer broke a rule; the connection is faulted */
#define K2C_RTC_ERR_CHANNEL 4      /* libdatachannel reported an error on the channel */
#define K2C_RTC_ERR_MEMORY 5       /* an event could not be allocated; the connection is faulted */

/* libdatachannel's rtcState values. */
#define K2C_RTC_STATE_NEW 0
#define K2C_RTC_STATE_CONNECTING 1
#define K2C_RTC_STATE_CONNECTED 2
#define K2C_RTC_STATE_DISCONNECTED 3
#define K2C_RTC_STATE_FAILED 4
#define K2C_RTC_STATE_CLOSED 5

/* What k2c_rtc_limits() reports. */
#define K2C_RTC_LIMIT_CONNECTIONS 1
#define K2C_RTC_LIMIT_MESSAGE 2
#define K2C_RTC_LIMIT_QUEUED_BYTES 3
#define K2C_RTC_LIMIT_QUEUED_EVENTS 4
#define K2C_RTC_LIMIT_BUFFERED 5
#define K2C_RTC_LIMIT_SDP 6

/* K2C_RTC_ABI_VERSION of the library actually loaded. */
K2C_RTC_API int k2c_rtc_version(void);

/* One of the bounds above (K2C_RTC_LIMIT_*), or K2C_RTC_E_INVALID. */
K2C_RTC_API int k2c_rtc_limits(int which);

/* A new connection. Returns its handle (> 0) or an error.
 *   stun:      STUN servers separated by newlines or commas, each "stun:host[:port]"; NULL or ""
 *              for none (host candidates only). "turn:" is refused (K2C_RTC_E_INVALID).
 *   bind:      local address to bind to and the only host candidate ("127.0.0.1" in tests), or
 *              NULL / "" for every interface.
 *   port_min, port_max: local UDP port range, 0 and 0 for any.
 *   flags:     0 (reserved). */
K2C_RTC_API int k2c_rtc_create(const char *stun, const char *bind, int port_min, int port_max, int flags);

/* Offerer: make the offer. EV_DESCRIPTION follows when gathering ends. Once per connection. */
K2C_RTC_API int k2c_rtc_offer(int h);

/* Apply the peer's description. type is "offer" (then this side answers: EV_DESCRIPTION follows)
 * or "answer" (to our offer). sdp at most K2C_RTC_MAX_SDP bytes. */
K2C_RTC_API int k2c_rtc_set_remote(int h, const char *sdp, const char *type);

/* Hand out the local description now, with the candidates gathered so far, if it has not been
 * handed out yet (EV_DESCRIPTION with K2C_RTC_SDP_PARTIAL). For a gathering that hangs on an
 * unreachable STUN server. Returns 1 if an event was queued, 0 if there was nothing to do. */
K2C_RTC_API int k2c_rtc_flush_description(int h);

/* Queue one message (1 .. K2C_RTC_MAX_MESSAGE bytes). 0 when queued; K2C_RTC_E_STATE before
 * EV_OPEN or after the close; K2C_RTC_E_TOO_LARGE; K2C_RTC_E_FULL above K2C_RTC_MAX_BUFFERED. */
K2C_RTC_API int k2c_rtc_send(int h, const void *data, int size);

/* Bytes handed to k2c_rtc_send() that libdatachannel has not yet passed to SCTP, or an error. */
K2C_RTC_API int k2c_rtc_buffered(int h);

/* EV_BUFFERED_LOW is queued whenever the buffered amount falls to this many bytes (default 0). */
K2C_RTC_API int k2c_rtc_set_low_threshold(int h, int bytes);

/* Take the oldest event. Returns its kind (K2C_RTC_EV_*), 0 when there is none, or an error.
 * Its data is copied to buf (cap bytes); *size gets the data's length and *code its code (either
 * pointer may be NULL). If cap is too small, returns K2C_RTC_E_SMALL with *size set and leaves the
 * event in place. K2C_RTC_MAX_MESSAGE bytes are always enough (a local description longer than
 * that is not handed out: EV_ERROR K2C_RTC_ERR_CHANNEL instead). */
K2C_RTC_API int k2c_rtc_next(int h, void *buf, int cap, int *size, int *code);

/* The candidate pair in use, as "local candidate\nremote candidate" (ASCII, NUL-terminated).
 * Returns its length, 0 when none is selected yet, K2C_RTC_E_SMALL when cap is too small. */
K2C_RTC_API int k2c_rtc_selected_pair(int h, char *buf, int cap);

/* Close: the channel's stream is reset, as RTCDataChannel.close() does (that is how a browser's
 * channel learns of the close; a browser does not close its channels when the SCTP association
 * merely shuts down), and about a second later, at a call for this handle from then on, SCTP and
 * DTLS are shut down. Events still queued stay; EV_CLOSED (K2C_RTC_CLOSED_LOCAL) is queued if none
 * was. A connection whose channel the peer closed, or that was faulted, is shut down the same way
 * (a faulted one takes nothing more from the peer meanwhile); one that failed at once.
 * k2c_rtc_destroy() at any time tears everything down at once. */
K2C_RTC_API int k2c_rtc_close(int h);

/* Close if needed and forget the connection: the handle is invalid afterwards and no event of it
 * is ever returned. Blocks until libdatachannel's callbacks for it have returned. */
K2C_RTC_API int k2c_rtc_destroy(int h);

#ifdef __cplusplus
}
#endif

#endif /* K2C_RTC_H */
