FROM golang:1.27.2-alpine@sha256:f92b6ef800e499660581efdabdf25d9d817a9d124eaf900924f0504e7e27e12d AS builder
WORKDIR /src
ADD --checksum=sha256:2a65e2da14fef6b6da8d4e32a8bc62e39970dbb141db42bc6f5821f90ac1e9a3 https://codeload.github.com/go-gost/gost/tar.gz/refs/tags/v3.3.0 /tmp/gost.tar.gz
RUN tar -xzf /tmp/gost.tar.gz --strip-components=1 -C /src
# Patch the SSH/gRPC dependencies without changing the released GOST source.
RUN --mount=type=cache,target=/go/pkg/mod --mount=type=cache,target=/root/.cache/go-build go get golang.org/x/crypto@v0.57.0 golang.org/x/net@v0.60.0 google.golang.org/grpc@v1.83.2 \
    && CGO_ENABLED=0 go build -p 2 -trimpath -ldflags "-s -w" -o /gost ./cmd/gost

FROM alpine:3.24@sha256:294b683cb724975bec92580e1e685676bd4b50bda910ddb8c51d4cabeaec77e6
RUN apk upgrade --no-cache && apk add --no-cache ca-certificates
COPY --from=builder /gost /bin/gost
USER 65534:65534
ENTRYPOINT ["/bin/gost"]
