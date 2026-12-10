# syntax=docker/dockerfile:1
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# Stages:
#   test   - go vet + go test -race (needs cgo, hence the Debian-based image)
#   build  - the static binary; built FROM test, so an image only exists when
#            the tests pass
#   final  - scratch image: the binary and Go's licence, non-root, health
#            check by the binary itself
#
# Build:  docker build --build-arg VERSION=1.0.0 -t k2c-stun .

ARG GO_VERSION=1.26

FROM golang:${GO_VERSION}-bookworm AS test
WORKDIR /src
ENV GOTOOLCHAIN=local CGO_ENABLED=1
COPY . .
RUN test -z "$(gofmt -l .)" && go vet ./... && go test -race -count=1 ./...

FROM test AS build
ARG VERSION=dev
ENV CGO_ENABLED=0 GOOS=linux
RUN go build -trimpath -ldflags "-s -w -X main.version=${VERSION}" -o /out/stund .
# The binary links Go's standard library only (apps/site/design/licences.json): its licence goes with it.
RUN mkdir -p /out/licences/go && cp "$(go env GOROOT)/LICENSE" "$(go env GOROOT)/PATENTS" /out/licences/go/

FROM scratch
COPY --from=build /out/stund /stund
COPY --from=build /out/licences/ /licences/
# Any non-zero UID works on scratch; 65532 is the conventional "nonroot".
USER 65532:65532
EXPOSE 3478/udp
STOPSIGNAL SIGTERM
HEALTHCHECK --interval=30s --timeout=5s --start-period=3s --retries=3 \
  CMD ["/stund", "-check"]
ENTRYPOINT ["/stund"]
