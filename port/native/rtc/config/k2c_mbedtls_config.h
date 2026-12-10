/* SPDX-License-Identifier: AGPL-3.0-or-later
 * Additions to Mbed TLS 3.6's default configuration (MBEDTLS_USER_CONFIG_FILE), for libdatachannel.
 *
 * libdatachannel's DTLS transport configures the DTLS-SRTP extension (use_srtp, RFC 5764) even
 * when it is built without media, so the extension has to be compiled in. Everything else stays
 * at Mbed TLS's defaults: no threading layer (libdatachannel serialises its PSA calls itself when
 * MBEDTLS_THREADING_C is off), no MBEDTLS_USE_PSA_CRYPTO. */
#define MBEDTLS_SSL_DTLS_SRTP
