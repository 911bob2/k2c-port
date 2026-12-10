/* SPDX-License-Identifier: AGPL-3.0-or-later
 * Copyright (C) the K2C Port contributors.
 *
 * k2c_rtc: libdatachannel's callbacks turned into bounded, polled event queues. See k2c_rtc.h.
 *
 * Every connection lives in one slot of a fixed table. A slot's memory is never freed, so the
 * pointer libdatachannel hands back to the callbacks stays valid; a slot is only reused after
 * rtcDeletePeerConnection/rtcDeleteDataChannel have returned, after which libdatachannel calls
 * nothing for the old connection. Handles carry a generation, so a stale handle is refused.
 *
 * Callbacks only ever take the slot's lock and append to its queue. Calls into libdatachannel
 * that may wait for callbacks (delete, close) are made without the lock, on the caller's thread.
 */
#define K2C_RTC_BUILD 1
#include "k2c_rtc.h"

#include <rtc/rtc.h>

#include <stdlib.h>
#include <string.h>

#if defined(_WIN32)
#  define WIN32_LEAN_AND_MEAN
#  include <windows.h>
typedef SRWLOCK k2c_mutex;
#  define K2C_MUTEX_INIT SRWLOCK_INIT
static void mutex_init(k2c_mutex *m) { InitializeSRWLock(m); }
static void mutex_lock(k2c_mutex *m) { AcquireSRWLockExclusive(m); }
static void mutex_unlock(k2c_mutex *m) { ReleaseSRWLockExclusive(m); }
static long long now_ms(void) { return (long long)GetTickCount64(); }
#else
#  include <pthread.h>
#  include <time.h>
typedef pthread_mutex_t k2c_mutex;
#  define K2C_MUTEX_INIT PTHREAD_MUTEX_INITIALIZER
static void mutex_init(k2c_mutex *m) { pthread_mutex_init(m, NULL); }
static void mutex_lock(k2c_mutex *m) { pthread_mutex_lock(m); }
static void mutex_unlock(k2c_mutex *m) { pthread_mutex_unlock(m); }
static long long now_ms(void) {
	struct timespec t;
	clock_gettime(CLOCK_MONOTONIC, &t);
	return (long long)t.tv_sec * 1000 + t.tv_nsec / 1000000;
}
#endif

/* After a channel has closed normally, the connection is shut down this much later (at the
 * caller's next call from then on), so that the peer's half of the stream reset can complete. */
#define CLOSE_GRACE_MS 1000

/* libdatachannel announces this as a=max-message-size and truncates any message it reassembles
 * there. One byte more than ours, so that a truncated message is recognisably too large. */
#define RECEIVE_LIMIT (K2C_RTC_MAX_MESSAGE + 1)
#define INDEX_BITS 8
#define INDEX_MASK ((1 << INDEX_BITS) - 1)
#define MAX_GENERATION ((1 << (31 - INDEX_BITS)) - 1)

typedef struct event {
	struct event *next;
	int kind;
	int code;
	int size;
	unsigned char data[1];
} event;

typedef struct slot {
	k2c_mutex lock;
	int in_use;
	int handle;
	int generation;
	int pc;               /* libdatachannel ids, -1 when none */
	int dc;
	int closing;          /* k2c_rtc_destroy in progress: callbacks drop everything */
	int offered;          /* k2c_rtc_offer done, or an offer was taken (answerer) */
	int description_out;  /* EV_DESCRIPTION queued */
	int closed_out;       /* EV_CLOSED queued: nothing but already queued events follows */
	int faulted;          /* overflow or protocol: messages are dropped, the connection is closed */
	int close_done;       /* k2c_rtc_close was called: the channel is being reset */
	long long pc_close_at; /* when to shut the connection down (at a call from then on); 0: not wanted */
	int reset_done;       /* the channel's stream reset has been asked for */
	int pc_closed;
	int low_pending;      /* EV_BUFFERED_LOW queued and not yet taken */
	int oversize_reported;
	event *head;
	event *tail;
	size_t queued_bytes;  /* message data in the queue */
	int queued_events;
	int foreign[K2C_RTC_MAX_FOREIGN_CHANNELS];
	int foreign_count;
} slot;

static k2c_mutex table_lock = K2C_MUTEX_INIT;
static int table_ready;
static slot slots[K2C_RTC_MAX_CONNECTIONS];
static int logger_ready;

static void ensure_table(void) {
	mutex_lock(&table_lock);
	if (!table_ready) {
		int i;
		for (i = 0; i < K2C_RTC_MAX_CONNECTIONS; i++) {
			memset(&slots[i], 0, sizeof(slots[i]));
			mutex_init(&slots[i].lock);
			slots[i].pc = slots[i].dc = -1;
		}
		table_ready = 1;
	}
	if (!logger_ready) {
		/* K2C_RTC_LOG=1..6 (fatal..verbose) logs libdatachannel to stdout; for debugging only. */
		const char *level = getenv("K2C_RTC_LOG");
		if (level && level[0] >= '1' && level[0] <= '6')
			rtcInitLogger((rtcLogLevel)(level[0] - '0'), NULL);
		logger_ready = 1;
	}
	mutex_unlock(&table_lock);
}

/* The slot of a live handle, locked; NULL (and nothing locked) otherwise. */
static slot *lock_handle(int h) {
	int index;
	slot *s;
	if (h <= 0 || !table_ready)
		return NULL;
	index = (h & INDEX_MASK) - 1;
	if (index < 0 || index >= K2C_RTC_MAX_CONNECTIONS)
		return NULL;
	s = &slots[index];
	mutex_lock(&s->lock);
	if (!s->in_use || s->handle != h || s->closing) {
		mutex_unlock(&s->lock);
		return NULL;
	}
	return s;
}

/* Append an event; the slot is locked. A "reserved" event (errors, the close, the buffered-low
 * wake-up) ignores the bounds; there is at most one of each kind queued at a time. Returns 0, or
 * -1 when it was not queued (bounds, memory). */
static int push_locked(slot *s, int kind, int code, const void *data, int size, int reserved) {
	event *e;
	if (!reserved) {
		if (s->queued_events >= K2C_RTC_MAX_QUEUED_EVENTS)
			return -1;
		if (kind == K2C_RTC_EV_MESSAGE && s->queued_bytes + (size_t)size > (size_t)K2C_RTC_MAX_QUEUED_BYTES)
			return -1;
	}
	e = (event *)malloc(sizeof(event) + (size_t)(size > 0 ? size : 0));
	if (!e)
		return -1;
	e->next = NULL;
	e->kind = kind;
	e->code = code;
	e->size = size;
	if (size > 0)
		memcpy(e->data, data, (size_t)size);
	if (s->tail)
		s->tail->next = e;
	else
		s->head = e;
	s->tail = e;
	s->queued_events++;
	if (kind == K2C_RTC_EV_MESSAGE)
		s->queued_bytes += (size_t)size;
	return 0;
}

static void push_text_locked(slot *s, int kind, int code, const char *text, int reserved) {
	int length = text ? (int)strlen(text) : 0;
	if (length > 200)
		length = 200;
	push_locked(s, kind, code, text, length, reserved);
}

/* The one EV_CLOSED of a connection. */
static void push_closed_locked(slot *s, int reason) {
	if (s->closed_out)
		return;
	s->closed_out = 1;
	push_locked(s, K2C_RTC_EV_CLOSED, reason, NULL, 0, 1);
}

/* Fault from a callback: report once, drop everything after, close at the caller's next call. */
static void fault_locked(slot *s, int error, int reason, const char *text) {
	if (s->faulted)
		return;
	s->faulted = 1;
	/* Everything from the peer is dropped from now on; the shutdown waits only for the reset. */
	s->pc_close_at = now_ms() + CLOSE_GRACE_MS;
	push_text_locked(s, K2C_RTC_EV_ERROR, error, text, 1);
	push_closed_locked(s, reason);
}

/* Callbacks of a slot: lock it and check that it is still the connection they belong to. */
static slot *callback_slot(void *ptr) {
	slot *s = (slot *)ptr;
	if (!s)
		return NULL;
	mutex_lock(&s->lock);
	if (!s->in_use || s->closing) {
		mutex_unlock(&s->lock);
		return NULL;
	}
	return s;
}

/* Queue the local description (complete or not). The slot is locked. */
static void push_description_locked(slot *s, int partial) {
	char type[16];
	int size, code;
	char *sdp;
	if (s->description_out || s->pc < 0)
		return;
	size = rtcGetLocalDescription(s->pc, NULL, 0);
	if (size <= 1)
		return; /* no local description yet */
	if (size - 1 > K2C_RTC_MAX_MESSAGE) {
		s->description_out = 1;
		push_text_locked(s, K2C_RTC_EV_ERROR, K2C_RTC_ERR_CHANNEL, "local description too long", 1);
		return;
	}
	sdp = (char *)malloc((size_t)size);
	if (!sdp) {
		fault_locked(s, K2C_RTC_ERR_MEMORY, K2C_RTC_CLOSED_OVERFLOW, "out of memory");
		return;
	}
	size = rtcGetLocalDescription(s->pc, sdp, size);
	if (size > 1) {
		code = K2C_RTC_SDP_OFFER;
		if (rtcGetLocalDescriptionType(s->pc, type, (int)sizeof(type)) > 0 && strcmp(type, "answer") == 0)
			code = K2C_RTC_SDP_ANSWER;
		if (partial)
			code |= K2C_RTC_SDP_PARTIAL;
		s->description_out = 1;
		push_locked(s, K2C_RTC_EV_DESCRIPTION, code, sdp, size - 1, 1);
	}
	free(sdp);
}

static void RTC_API on_gathering(int pc, rtcGatheringState state, void *ptr) {
	slot *s = callback_slot(ptr);
	if (!s)
		return;
	if (pc == s->pc && state == RTC_GATHERING_COMPLETE)
		push_description_locked(s, 0);
	mutex_unlock(&s->lock);
}

static void RTC_API on_state(int pc, rtcState state, void *ptr) {
	slot *s = callback_slot(ptr);
	if (!s)
		return;
	if (pc == s->pc && !s->closed_out) {
		push_locked(s, K2C_RTC_EV_STATE, (int)state, NULL, 0, 0);
		if (state == RTC_FAILED) {
			push_closed_locked(s, K2C_RTC_CLOSED_FAILED);
			s->pc_close_at = 1;
		} else if (state == RTC_CLOSED) {
			push_closed_locked(s, s->close_done ? K2C_RTC_CLOSED_LOCAL : K2C_RTC_CLOSED_CHANNEL);
		}
	}
	mutex_unlock(&s->lock);
}

static void RTC_API on_open(int id, void *ptr) {
	slot *s = callback_slot(ptr);
	if (!s)
		return;
	if (id == s->dc && !s->closed_out && !s->faulted)
		push_locked(s, K2C_RTC_EV_OPEN, 0, NULL, 0, 1);
	mutex_unlock(&s->lock);
}

static void RTC_API on_closed(int id, void *ptr) {
	slot *s = callback_slot(ptr);
	if (!s)
		return;
	if (id == s->dc) {
		/* The stream is reset (by us or by the peer) or SCTP is gone: nothing more can pass. The
		 * connection is shut down a moment later, so that the reset can complete first. */
		push_closed_locked(s, s->close_done ? K2C_RTC_CLOSED_LOCAL : K2C_RTC_CLOSED_CHANNEL);
		if (!s->pc_close_at)
			s->pc_close_at = now_ms() + CLOSE_GRACE_MS;
	}
	mutex_unlock(&s->lock);
}

static void RTC_API on_error(int id, const char *error, void *ptr) {
	slot *s = callback_slot(ptr);
	if (!s)
		return;
	if (id == s->dc && !s->faulted)
		push_text_locked(s, K2C_RTC_EV_ERROR, K2C_RTC_ERR_CHANNEL, error, 0);
	mutex_unlock(&s->lock);
}

static void RTC_API on_message(int id, const char *message, int size, void *ptr) {
	int text = 0;
	slot *s = callback_slot(ptr);
	if (!s)
		return;
	if (size < 0) { /* a string: size is -(length + 1) */
		text = 1;
		size = -size - 1;
	}
	if (id != s->dc || s->faulted || s->closed_out) {
		/* dropped: after a fault, or after the close */
	} else if (size > K2C_RTC_MAX_MESSAGE) {
		if (!s->oversize_reported) {
			s->oversize_reported = 1;
			push_text_locked(s, K2C_RTC_EV_ERROR, K2C_RTC_ERR_OVERSIZE, "message over the size limit dropped", 1);
		}
	} else if (push_locked(s, K2C_RTC_EV_MESSAGE, text, message, size, 0) != 0) {
		fault_locked(s, K2C_RTC_ERR_OVERFLOW, K2C_RTC_CLOSED_OVERFLOW, "receive queue full: the caller did not poll");
	}
	mutex_unlock(&s->lock);
}

/* EV_BUFFERED_LOW is a wake-up: a caller that got K2C_RTC_E_FULL waits for it, and libdatachannel
 * reports a crossing of the threshold only once. So it is queued even when the queue is at its
 * bounds (as errors and the close are): dropped there, it would leave that caller waiting for
 * good. At most one is ever queued (low_pending), so the bound still holds. */
static void RTC_API on_buffered_low(int id, void *ptr) {
	slot *s = callback_slot(ptr);
	if (!s)
		return;
	if (id == s->dc && !s->low_pending && !s->closed_out) {
		if (push_locked(s, K2C_RTC_EV_BUFFERED_LOW, 0, NULL, 0, 1) == 0)
			s->low_pending = 1;
	}
	mutex_unlock(&s->lock);
}

/* A channel the peer opened: not ours. Closed at once; deleted with the connection. */
static void RTC_API on_foreign_channel(int pc, int dc, void *ptr) {
	slot *s = callback_slot(ptr);
	if (!s) {
		rtcClose(dc);
		return;
	}
	if (pc == s->pc) {
		if (s->foreign_count < K2C_RTC_MAX_FOREIGN_CHANNELS)
			s->foreign[s->foreign_count++] = dc;
		else
			fault_locked(s, K2C_RTC_ERR_PROTOCOL, K2C_RTC_CLOSED_PROTOCOL, "the peer opened too many channels");
	}
	mutex_unlock(&s->lock);
	rtcClose(dc);
}

static void free_events_locked(slot *s) {
	event *e = s->head;
	while (e) {
		event *next = e->next;
		free(e);
		e = next;
	}
	s->head = s->tail = NULL;
	s->queued_bytes = 0;
	s->queued_events = 0;
}

/* What callbacks decided (a fault, a closed channel, a failed connection) is carried out here, on
 * the caller's thread: libdatachannel's close may wait for its own threads. The channel's stream
 * is reset at once (the peer's RTCDataChannel learns of the close only that way: a browser does not
 * close its channels when the SCTP association merely shuts down), the connection is shut down when
 * pc_close_at has come, which leaves the reset time to complete. */
static void service(int h) {
	int pc = -1, dc = -1;
	slot *s = lock_handle(h);
	if (!s)
		return;
	if (s->pc_close_at && !s->reset_done) {
		s->reset_done = 1;
		dc = s->dc;
	}
	if (s->pc_close_at && !s->pc_closed && now_ms() >= s->pc_close_at) {
		s->pc_closed = 1;
		pc = s->pc;
	}
	mutex_unlock(&s->lock);
	if (dc >= 0)
		rtcClose(dc);
	if (pc >= 0)
		rtcClosePeerConnection(pc);
}

/* "stun:host[:port]" entries separated by newlines or commas, checked and copied. */
static int parse_stun(const char *list, char out[K2C_RTC_MAX_STUN][K2C_RTC_MAX_STUN_LENGTH + 1]) {
	int count = 0;
	const char *p = list;
	if (!list)
		return 0;
	while (*p) {
		const char *end;
		size_t length;
		while (*p == ',' || *p == '\n' || *p == '\r' || *p == ' ' || *p == '\t')
			p++;
		if (!*p)
			break;
		end = p;
		while (*end && *end != ',' && *end != '\n' && *end != '\r' && *end != ' ' && *end != '\t')
			end++;
		length = (size_t)(end - p);
		if (count >= K2C_RTC_MAX_STUN || length > K2C_RTC_MAX_STUN_LENGTH || length <= 5 || strncmp(p, "stun:", 5) != 0)
			return -1;
		memcpy(out[count], p, length);
		out[count][length] = '\0';
		count++;
		p = end;
	}
	return count;
}

K2C_RTC_API int k2c_rtc_version(void) {
	return K2C_RTC_ABI_VERSION;
}

K2C_RTC_API int k2c_rtc_limits(int which) {
	switch (which) {
	case K2C_RTC_LIMIT_CONNECTIONS: return K2C_RTC_MAX_CONNECTIONS;
	case K2C_RTC_LIMIT_MESSAGE: return K2C_RTC_MAX_MESSAGE;
	case K2C_RTC_LIMIT_QUEUED_BYTES: return K2C_RTC_MAX_QUEUED_BYTES;
	case K2C_RTC_LIMIT_QUEUED_EVENTS: return K2C_RTC_MAX_QUEUED_EVENTS;
	case K2C_RTC_LIMIT_BUFFERED: return K2C_RTC_MAX_BUFFERED;
	case K2C_RTC_LIMIT_SDP: return K2C_RTC_MAX_SDP;
	default: return K2C_RTC_E_INVALID;
	}
}

K2C_RTC_API int k2c_rtc_create(const char *stun, const char *bind, int port_min, int port_max, int flags) {
	char servers[K2C_RTC_MAX_STUN][K2C_RTC_MAX_STUN_LENGTH + 1];
	const char *server_list[K2C_RTC_MAX_STUN];
	rtcConfiguration config;
	rtcDataChannelInit init;
	slot *s = NULL;
	int count, i, pc, dc, handle;

	if (flags != 0 || port_min < 0 || port_max > 65535 || port_min > port_max)
		return K2C_RTC_E_INVALID;
	if (bind && strlen(bind) > 64)
		return K2C_RTC_E_INVALID;
	count = parse_stun(stun, servers);
	if (count < 0)
		return K2C_RTC_E_INVALID;
	for (i = 0; i < count; i++)
		server_list[i] = servers[i];
	ensure_table();

	/* Take a free slot. */
	mutex_lock(&table_lock);
	for (i = 0; i < K2C_RTC_MAX_CONNECTIONS; i++) {
		mutex_lock(&slots[i].lock);
		if (!slots[i].in_use) {
			s = &slots[i];
			s->in_use = 1;
			s->closing = 1; /* not visible to callers until set up */
			s->generation = s->generation >= MAX_GENERATION ? 1 : s->generation + 1;
			s->handle = (s->generation << INDEX_BITS) | (i + 1);
			mutex_unlock(&slots[i].lock);
			break;
		}
		mutex_unlock(&slots[i].lock);
	}
	mutex_unlock(&table_lock);
	if (!s)
		return K2C_RTC_E_LIMIT;

	memset(&config, 0, sizeof(config));
	config.iceServers = count ? server_list : NULL;
	config.iceServersCount = count;
	config.bindAddress = (bind && bind[0]) ? bind : NULL;
	config.certificateType = RTC_CERTIFICATE_ECDSA;
	config.iceTransportPolicy = RTC_TRANSPORT_POLICY_ALL;
	config.disableAutoNegotiation = true;
	config.portRangeBegin = (uint16_t)port_min;
	config.portRangeEnd = (uint16_t)port_max;
	config.maxMessageSize = RECEIVE_LIMIT;
	config.disableFingerprintVerification = false;

	pc = rtcCreatePeerConnection(&config);
	if (pc < 0)
		goto fail;
	rtcSetUserPointer(pc, s);
	if (rtcSetGatheringStateChangeCallback(pc, on_gathering) < 0 || rtcSetStateChangeCallback(pc, on_state) < 0 ||
	    rtcSetDataChannelCallback(pc, on_foreign_channel) < 0)
		goto fail_pc;

	memset(&init, 0, sizeof(init));
	init.reliability.unordered = false;
	init.reliability.unreliable = false;
	init.negotiated = true;
	init.manualStream = true;
	init.stream = 0;
	dc = rtcCreateDataChannelEx(pc, "k2c", &init);
	if (dc < 0)
		goto fail_pc;
	rtcSetUserPointer(dc, s);
	if (rtcSetOpenCallback(dc, on_open) < 0 || rtcSetClosedCallback(dc, on_closed) < 0 ||
	    rtcSetErrorCallback(dc, on_error) < 0 || rtcSetMessageCallback(dc, on_message) < 0 ||
	    rtcSetBufferedAmountLowCallback(dc, on_buffered_low) < 0) {
		rtcDeleteDataChannel(dc);
		goto fail_pc;
	}

	mutex_lock(&s->lock);
	s->pc = pc;
	s->dc = dc;
	s->offered = s->description_out = s->closed_out = s->faulted = 0;
	s->close_done = s->pc_closed = s->reset_done = s->low_pending = s->oversize_reported = 0;
	s->pc_close_at = 0;
	s->foreign_count = 0;
	s->closing = 0;
	handle = s->handle;
	mutex_unlock(&s->lock);
	return handle;

fail_pc:
	rtcDeletePeerConnection(pc);
fail:
	mutex_lock(&s->lock);
	s->in_use = 0;
	s->closing = 0;
	mutex_unlock(&s->lock);
	return K2C_RTC_E_FAILED;
}

K2C_RTC_API int k2c_rtc_offer(int h) {
	int pc;
	slot *s = lock_handle(h);
	if (!s)
		return K2C_RTC_E_INVALID;
	if (s->offered || s->closed_out) {
		mutex_unlock(&s->lock);
		return K2C_RTC_E_STATE;
	}
	s->offered = 1;
	pc = s->pc;
	mutex_unlock(&s->lock);
	return rtcSetLocalDescription(pc, "offer") < 0 ? K2C_RTC_E_FAILED : K2C_RTC_OK;
}

K2C_RTC_API int k2c_rtc_set_remote(int h, const char *sdp, const char *type) {
	int pc, answer;
	size_t length;
	slot *s;
	if (!sdp || !type)
		return K2C_RTC_E_INVALID;
	if (strcmp(type, "offer") == 0)
		answer = 0;
	else if (strcmp(type, "answer") == 0)
		answer = 1;
	else
		return K2C_RTC_E_INVALID;
	length = strlen(sdp);
	if (length == 0)
		return K2C_RTC_E_INVALID;
	if (length > K2C_RTC_MAX_SDP)
		return K2C_RTC_E_TOO_LARGE;
	s = lock_handle(h);
	if (!s)
		return K2C_RTC_E_INVALID;
	/* An answer only after our offer; an offer only before we have offered or answered. */
	if (s->closed_out || (answer && !s->offered) || (!answer && s->offered)) {
		mutex_unlock(&s->lock);
		return K2C_RTC_E_STATE;
	}
	if (!answer)
		s->offered = 1;
	pc = s->pc;
	mutex_unlock(&s->lock);
	if (rtcSetRemoteDescription(pc, sdp, type) < 0)
		return K2C_RTC_E_FAILED;
	if (!answer && rtcSetLocalDescription(pc, "answer") < 0)
		return K2C_RTC_E_FAILED;
	return K2C_RTC_OK;
}

K2C_RTC_API int k2c_rtc_flush_description(int h) {
	int queued;
	slot *s = lock_handle(h);
	if (!s)
		return K2C_RTC_E_INVALID;
	queued = !s->description_out;
	push_description_locked(s, 1);
	queued = queued && s->description_out;
	mutex_unlock(&s->lock);
	return queued ? 1 : 0;
}

K2C_RTC_API int k2c_rtc_send(int h, const void *data, int size) {
	int dc, result, buffered;
	slot *s;
	if (!data || size <= 0)
		return K2C_RTC_E_INVALID;
	if (size > K2C_RTC_MAX_MESSAGE)
		return K2C_RTC_E_TOO_LARGE;
	service(h);
	s = lock_handle(h);
	if (!s)
		return K2C_RTC_E_INVALID;
	if (s->closed_out || s->faulted) {
		mutex_unlock(&s->lock);
		return K2C_RTC_E_STATE;
	}
	dc = s->dc;
	mutex_unlock(&s->lock);
	if (!rtcIsOpen(dc))
		return K2C_RTC_E_STATE;
	buffered = rtcGetBufferedAmount(dc);
	if (buffered < 0)
		return K2C_RTC_E_STATE;
	if (buffered >= K2C_RTC_MAX_BUFFERED)
		return K2C_RTC_E_FULL;
	result = rtcSendMessage(dc, (const char *)data, size);
	if (result >= 0)
		return K2C_RTC_OK;
	return rtcIsOpen(dc) ? K2C_RTC_E_FAILED : K2C_RTC_E_STATE;
}

K2C_RTC_API int k2c_rtc_buffered(int h) {
	int dc, amount;
	slot *s;
	service(h);
	s = lock_handle(h);
	if (!s)
		return K2C_RTC_E_INVALID;
	dc = s->dc;
	mutex_unlock(&s->lock);
	amount = rtcGetBufferedAmount(dc);
	return amount < 0 ? K2C_RTC_E_STATE : amount;
}

K2C_RTC_API int k2c_rtc_set_low_threshold(int h, int bytes) {
	int dc;
	slot *s;
	if (bytes < 0)
		return K2C_RTC_E_INVALID;
	s = lock_handle(h);
	if (!s)
		return K2C_RTC_E_INVALID;
	dc = s->dc;
	mutex_unlock(&s->lock);
	return rtcSetBufferedAmountLowThreshold(dc, bytes) < 0 ? K2C_RTC_E_FAILED : K2C_RTC_OK;
}

K2C_RTC_API int k2c_rtc_next(int h, void *buf, int cap, int *size, int *code) {
	event *e;
	int kind;
	slot *s;
	if (cap < 0 || (cap > 0 && !buf))
		return K2C_RTC_E_INVALID;
	service(h);
	s = lock_handle(h);
	if (!s)
		return K2C_RTC_E_INVALID;
	e = s->head;
	if (!e) {
		mutex_unlock(&s->lock);
		if (size)
			*size = 0;
		if (code)
			*code = 0;
		return 0;
	}
	if (size)
		*size = e->size;
	if (code)
		*code = e->code;
	if (e->size > cap) {
		mutex_unlock(&s->lock);
		return K2C_RTC_E_SMALL;
	}
	if (e->size > 0)
		memcpy(buf, e->data, (size_t)e->size);
	s->head = e->next;
	if (!s->head)
		s->tail = NULL;
	s->queued_events--;
	if (e->kind == K2C_RTC_EV_MESSAGE)
		s->queued_bytes -= (size_t)e->size;
	if (e->kind == K2C_RTC_EV_BUFFERED_LOW)
		s->low_pending = 0;
	kind = e->kind;
	mutex_unlock(&s->lock);
	free(e);
	return kind;
}

K2C_RTC_API int k2c_rtc_selected_pair(int h, char *buf, int cap) {
	char local[256], remote[256];
	int pc, length;
	slot *s;
	if (cap < 0 || (cap > 0 && !buf))
		return K2C_RTC_E_INVALID;
	s = lock_handle(h);
	if (!s)
		return K2C_RTC_E_INVALID;
	pc = s->pc;
	mutex_unlock(&s->lock);
	if (rtcGetSelectedCandidatePair(pc, local, (int)sizeof(local), remote, (int)sizeof(remote)) < 0)
		return 0;
	length = (int)(strlen(local) + 1 + strlen(remote));
	if (length + 1 > cap)
		return K2C_RTC_E_SMALL;
	memcpy(buf, local, strlen(local));
	buf[strlen(local)] = '\n';
	memcpy(buf + strlen(local) + 1, remote, strlen(remote) + 1);
	return length;
}

K2C_RTC_API int k2c_rtc_close(int h) {
	int dc = -1, open;
	slot *s = lock_handle(h);
	if (!s)
		return K2C_RTC_E_INVALID;
	if (!s->close_done) {
		s->close_done = 1;
		dc = s->dc;
	}
	mutex_unlock(&s->lock);
	if (dc < 0)
		return K2C_RTC_OK;
	open = rtcIsOpen(dc);
	if (open)
		rtcClose(dc); /* reset the stream, as RTCDataChannel.close() does */
	s = lock_handle(h);
	if (s) {
		push_closed_locked(s, K2C_RTC_CLOSED_LOCAL);
		/* An open channel: shut the connection down once the reset has had time to complete.
		 * Not open (yet): there is nothing to reset. */
		if (!s->pc_close_at)
			s->pc_close_at = open ? now_ms() + CLOSE_GRACE_MS : 1;
		mutex_unlock(&s->lock);
	}
	service(h);
	return K2C_RTC_OK;
}

K2C_RTC_API int k2c_rtc_destroy(int h) {
	int pc, dc, i, count;
	int foreign[K2C_RTC_MAX_FOREIGN_CHANNELS];
	slot *s = lock_handle(h);
	if (!s)
		return K2C_RTC_E_INVALID;
	s->closing = 1; /* callbacks from now on drop what they get */
	pc = s->pc;
	dc = s->dc;
	count = s->foreign_count;
	for (i = 0; i < count; i++)
		foreign[i] = s->foreign[i];
	mutex_unlock(&s->lock);

	/* These wait for running callbacks, which need the slot's lock: so not under it. */
	for (i = 0; i < count; i++)
		rtcDeleteDataChannel(foreign[i]);
	if (dc >= 0)
		rtcDeleteDataChannel(dc);
	if (pc >= 0)
		rtcDeletePeerConnection(pc);

	mutex_lock(&s->lock);
	free_events_locked(s);
	s->pc = s->dc = -1;
	s->foreign_count = 0;
	s->handle = 0;
	s->in_use = 0;
	s->closing = 0;
	mutex_unlock(&s->lock);
	return K2C_RTC_OK;
}
