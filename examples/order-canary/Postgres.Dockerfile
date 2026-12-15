# Same PG major/minor as the local regression; actual artifact requalified.
FROM postgres:17.12-alpine3.24@sha256:df4939fd88f9ee26401fafed5288c170bd5898da6bf640aa904192aed8f18c1c
ARG TARGETARCH
RUN case "${TARGETARCH}:$(apk --print-arch)" in amd64:x86_64|arm64:aarch64) ;; \
    *) echo 'Base package architecture differs from the build target' >&2; exit 1 ;; esac
# The upstream root-to-postgres helper contains an old Go runtime. This
# deployment never starts PostgreSQL as root, so remove the unused helper.
# Data/config ownership MUST be prepared separately before a non-root start.
RUN apk add --no-cache 'busybox=1.37.0-r32' 'busybox-binsh=1.37.0-r32' 'ssl_client=1.37.0-r32' \
    'krb5-libs=1.22.4-r0' 'libcrypto3=3.5.10-r0' 'libssl3=3.5.10-r0' 'libxml2=2.13.9-r5' \
    && test -f /usr/local/bin/gosu && rm /usr/local/bin/gosu
USER 70:70
