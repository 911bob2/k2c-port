# syntax=docker/dockerfile:1
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# The build context is the REPOSITORY ROOT (the image carries the public web root: the site
# from apps/site/ and the game's loader page from port/web-shell/page/ at /play/game/, put
# together by k2c/sitebuild.py). The root .dockerignore admits services/relay/, apps/site/,
# port/web-shell/page/, the three files of k2c/ that sitebuild needs and LICENSE only, so the
# private game files in the checkout's ignored folders never reach the build.
#
# Stages:
#   site   - python -m k2c.sitebuild: the web root, no game files
#   base   - module download
#   test   - go vet + go test -race (needs cgo, hence the Debian-based image)
#   build  - static binaries; built FROM test, so an image is only produced
#            when the tests pass
#   final  - scratch image, non-root, healthcheck via the binary itself; the only
#            writable place is /data, and only when a volume is mounted there
#            for the optional accounts (K2C_RELAY_DATA=/data)
#
# Build (from the repository root, after `python -m k2c.sitefonts`):
#   docker build -f services/relay/Dockerfile --build-arg VERSION=1.0.0 -t k2c-relay .
# Tests only: docker build -f services/relay/Dockerfile --target test .

ARG GO_VERSION=1.26
ARG PYTHON_VERSION=3.14

# The web root, exactly as `python -m k2c sitebuild <folder>` makes it for a self-hoster.
FROM python:${PYTHON_VERSION}-alpine AS site
WORKDIR /src
COPY k2c/__init__.py k2c/layout.py k2c/sitebuild.py k2c/
COPY apps/site/ apps/site/
COPY port/web-shell/page/ port/web-shell/page/
RUN python -m k2c.sitebuild /site && rm /site/.k2c-sitebuild

FROM golang:${GO_VERSION}-bookworm AS base
WORKDIR /src
ENV GOTOOLCHAIN=local
COPY services/relay/go.mod services/relay/go.sum ./
RUN go mod download && go mod verify
COPY services/relay/ ./

FROM base AS test
ENV CGO_ENABLED=1
RUN go vet ./... && go test -race -count=1 ./...

FROM test AS build
ARG VERSION=dev
ENV CGO_ENABLED=0 GOOS=linux
RUN go build -trimpath -ldflags "-s -w -X main.version=${VERSION}" -o /out/relay ./cmd/relay \
 && go build -trimpath -ldflags "-s -w" -o /out/relayctl ./cmd/relayctl \
 && mkdir -p /out/data
# The licences of what the binaries link, for whoever receives the image: Go's own (standard
# library and runtime) and every module's licence, notice and authors files, taken from the
# module cache (checked by go mod verify above). A module without a licence file fails the build.
# The same list, with versions, is apps/site/design/licences.json (tests/unit/test_notices.py).
RUN set -eu; \
    mkdir -p /out/licences/go; \
    cp "$(go env GOROOT)/LICENSE" "$(go env GOROOT)/PATENTS" /out/licences/go/; \
    go list -deps -f '{{with .Module}}{{if not .Main}}{{.Path}}@{{.Version}} {{.Dir}}{{end}}{{end}}' \
        ./cmd/relay ./cmd/relayctl | sort -u > /tmp/modules; \
    test -s /tmp/modules; \
    while read -r module dir; do \
        files=$(find "$dir" -maxdepth 1 -type f \( -iname 'LICEN[CS]E*' -o -iname 'COPYING*' -o -iname 'NOTICE*' \
            -o -iname 'PATENTS*' -o -iname 'AUTHORS*' -o -iname 'CONTRIBUTORS*' \)); \
        if ! printf '%s\n' "$files" | grep -qiE '/(LICEN[CS]E|COPYING)[^/]*$'; then \
            echo "no licence file in $module ($dir)" >&2; exit 1; \
        fi; \
        mkdir -p "/out/licences/$module"; \
        cp $files "/out/licences/$module/"; \
    done < /tmp/modules

FROM scratch
COPY --from=build /out/relay /relay
COPY --from=build /out/relayctl /relayctl
# The public site, the Play page with the game's loader page, and release.json
# (docs/services/relay.md, "Web root"): read-only, owned by root, served by the relay itself.
# A self-hoster may mount another folder over /web, or set K2C_RELAY_WEB_ROOT empty for a relay
# without pages.
COPY --from=site /site/ /web/
# The port's own licence (AGPL-3.0-or-later) and those of the Go code linked in (see the build stage).
COPY LICENSE /licences/LICENSE
COPY --from=build /out/licences/ /licences/
# The accounts' data folder (docs/services/accounts.md): empty, owned by the user the server runs
# as, so a named volume mounted here starts with that owner. Without K2C_RELAY_DATA nothing is
# written to disk and no volume is needed (the container runs read-only either way).
COPY --from=build --chown=65532:65532 /out/data /data
# Any non-zero UID works on scratch; 65532 is the conventional "nonroot".
USER 65532:65532
ENV K2C_RELAY_ADDR=:8080 K2C_RELAY_WEB_ROOT=/web
EXPOSE 8080
STOPSIGNAL SIGTERM
HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
  CMD ["/relay", "-healthcheck"]
ENTRYPOINT ["/relay"]
