#!/bin/sh
# SPDX-License-Identifier: AGPL-3.0-or-later
# The release files in one run (docs/release-checklist.md, F): python -m k2c release, every argument passed on.
cd "$(dirname "$0")" && exec python3 -m k2c release "$@"
