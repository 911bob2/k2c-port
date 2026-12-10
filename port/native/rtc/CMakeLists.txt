# SPDX-License-Identifier: AGPL-3.0-or-later
#
# k2c_rtc: libdatachannel (with libjuice, usrsctp, plog) and Mbed TLS, linked statically into one
# shared library together with our shim, which is all it exports. Run by `python -m k2c rtc build`,
# which fetches the sources and passes K2C_RTC_SOURCES (the folder holding libdatachannel/ and
# mbedtls/) and, for Android, the NDK's toolchain file.
cmake_minimum_required(VERSION 3.21)

# Our flags must reach every subproject, whatever cmake_minimum_required they declare:
# MSVC runtime selection (/MT) and visibility presets for static libraries.
set(CMAKE_POLICY_DEFAULT_CMP0091 NEW)
set(CMAKE_POLICY_DEFAULT_CMP0063 NEW)
set(CMAKE_POLICY_DEFAULT_CMP0077 NEW)

project(k2c_rtc C CXX)

if(NOT K2C_RTC_SOURCES)
	message(FATAL_ERROR "K2C_RTC_SOURCES is not set (run python -m k2c rtc build)")
endif()

set(CMAKE_MSVC_RUNTIME_LIBRARY "MultiThreaded")
set(CMAKE_POSITION_INDEPENDENT_CODE ON)
set(CMAKE_C_VISIBILITY_PRESET hidden)
set(CMAKE_CXX_VISIBILITY_PRESET hidden)
set(CMAKE_VISIBILITY_INLINES_HIDDEN ON)
set(BUILD_SHARED_LIBS OFF)

# The build machine's folders in __FILE__ and debug information become neutral names, here and in
# every subproject: K2C_PATH_MAPS is a list of FOLDER=NAME (k2c/rtc.py, k2c/buildpaths.py).
if(NOT MSVC)
	foreach(map IN LISTS K2C_PATH_MAPS)
		add_compile_options("-ffile-prefix-map=${map}")
	endforeach()
endif()

# ---- Mbed TLS 3.6 (DTLS) --------------------------------------------------------------------
# Our additions to its configuration, seen by Mbed TLS itself and by everything including its headers.
include_directories(BEFORE ${CMAKE_CURRENT_SOURCE_DIR}/config)
add_compile_definitions(MBEDTLS_USER_CONFIG_FILE="k2c_mbedtls_config.h")
set(ENABLE_PROGRAMS OFF CACHE BOOL "" FORCE)
set(ENABLE_TESTING OFF CACHE BOOL "" FORCE)
set(USE_SHARED_MBEDTLS_LIBRARY OFF CACHE BOOL "" FORCE)
set(USE_STATIC_MBEDTLS_LIBRARY ON CACHE BOOL "" FORCE)
set(MBEDTLS_FATAL_WARNINGS OFF CACHE BOOL "" FORCE)
set(GEN_FILES OFF CACHE BOOL "" FORCE)
set(DISABLE_PACKAGE_CONFIG_AND_INSTALL ON CACHE BOOL "" FORCE)
add_subdirectory(${K2C_RTC_SOURCES}/mbedtls mbedtls EXCLUDE_FROM_ALL)

# libdatachannel looks for the target MbedTLS::MbedTLS before it calls find_package.
add_library(k2c_mbedtls INTERFACE)
target_link_libraries(k2c_mbedtls INTERFACE mbedtls mbedx509 mbedcrypto)
add_library(MbedTLS::MbedTLS ALIAS k2c_mbedtls)

# ---- libdatachannel (data channels only) ----------------------------------------------------
set(USE_MBEDTLS ON CACHE BOOL "" FORCE)
set(USE_GNUTLS OFF CACHE BOOL "" FORCE)
set(USE_NICE OFF CACHE BOOL "" FORCE)
set(NO_MEDIA ON CACHE BOOL "" FORCE)
set(NO_WEBSOCKET ON CACHE BOOL "" FORCE)
set(NO_EXAMPLES ON CACHE BOOL "" FORCE)
set(NO_TESTS ON CACHE BOOL "" FORCE)
set(PREFER_SYSTEM_LIB OFF CACHE BOOL "" FORCE)
set(USE_NETTLE OFF CACHE BOOL "" FORCE)
# We link its static target (datachannel-static, with libjuice and usrsctp static too). With
# BUILD_SHARED_LIBS on, its other target, datachannel, is a shared library that is never built and
# whose install rules do not have to export our Mbed TLS targets.
set(BUILD_SHARED_LIBS ON)
add_subdirectory(${K2C_RTC_SOURCES}/libdatachannel libdatachannel EXCLUDE_FROM_ALL)
set(BUILD_SHARED_LIBS OFF)

# ---- the shim ------------------------------------------------------------------------------
add_library(k2c_rtc SHARED k2c_rtc.c k2c_rtc.h)
target_link_libraries(k2c_rtc PRIVATE datachannel-static)
set_target_properties(k2c_rtc PROPERTIES
	LINKER_LANGUAGE CXX
	C_STANDARD 99)
if(MSVC)
	target_compile_options(k2c_rtc PRIVATE /W4 /WX)
else()
	target_compile_options(k2c_rtc PRIVATE -Wall -Wextra -Werror)
endif()

if(ANDROID)
	# Only k2c_rtc_* leaves the library; libc++ and everything else stays inside (static, hidden).
	# 16 KiB pages: Android 15+ devices with 16 KiB pages refuse libraries aligned to less.
	target_link_options(k2c_rtc PRIVATE
		"-Wl,--version-script=${CMAKE_CURRENT_SOURCE_DIR}/k2c_rtc.map"
		"-Wl,--exclude-libs,ALL"
		"-Wl,-z,max-page-size=16384"
		"-Wl,-z,common-page-size=16384"
		"-Wl,--gc-sections"
		"-Wl,--build-id=sha1"
		"-Wl,-z,noexecstack"
		"-Wl,-z,relro,-z,now"
		"-Wl,--no-undefined")
	target_compile_options(k2c_rtc PRIVATE -ffunction-sections -fdata-sections)
	target_link_libraries(k2c_rtc PRIVATE log)
endif()
