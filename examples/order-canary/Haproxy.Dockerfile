# Standard LTS data plane; configuration and leaf keys are mounted separately.
FROM haproxy:3.4.8-alpine3.24@sha256:8aa6458a9d22a8364a2d2ee9ce93de0cc4a2789e3cf63f0b44adc972863724d7
USER 0:0
ARG TARGETARCH
RUN case "${TARGETARCH}:$(apk --print-arch)" in amd64:x86_64|arm64:aarch64) ;; \
    *) echo 'Base package architecture differs from the build target' >&2; exit 1 ;; esac
# Exact vendor-fixed BusyBox and OpenSSL packages.
RUN apk add --no-cache 'busybox=1.37.0-r32' 'busybox-binsh=1.37.0-r32' \
    'ssl_client=1.37.0-r32' 'libcrypto3=3.5.10-r0' 'libssl3=3.5.10-r0'
USER 10001:10001
