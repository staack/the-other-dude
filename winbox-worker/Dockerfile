# Stage 1: Build Go session manager
# Keep this in step with the Go version CI tests against (ci.yml's
# winbox-worker-test job) and with poller/Dockerfile. It was pinned at 1.22
# while CI tested on 1.25, so the shipped binary carried a Go stdlib the test
# run never exercised — and CVE-2025-68121 (crypto/tls, incorrect certificate
# validation during TLS session resumption, CRITICAL) with it. A stdlib CVE is
# fixed by rebuilding on a patched toolchain, so the builder tag is the fix.
FROM golang:1.26.12-bookworm AS builder

WORKDIR /build
COPY go.mod go.sum ./
RUN go mod download
COPY . .
RUN CGO_ENABLED=0 go build -o /winbox-worker ./cmd/worker/

# Stage 2: Runtime with Xpra + WinBox
FROM ubuntu:24.04 AS prepared

ARG WINBOX_VERSION=4.5
ARG WINBOX_SHA256=5192817089eb91ac5d03edc68661b2603ef81f8098627ab4fd9425b6cc7546a2

# Install Xpra + X11 deps
# Xpra uses internal WS behind the proxy. Discard its generated TLS
# key material before the install layer is committed.
# Use distro xpra (works on all architectures including arm64 via emulation)
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get upgrade -y && \
    apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
        unzip \
        xvfb \
        xpra \
        libjs-jquery \
        libjs-jquery-ui \
        libxcb1 \
        libxcb-icccm4 \
        libxcb-image0 \
        libxcb-keysyms1 \
        libxcb-render-util0 \
        libxcb-cursor0 \
        libxcb-shape0 \
        libx11-6 \
        libx11-xcb1 \
        libxkbcommon0 \
        libxkbcommon-x11-0 \
        libgl1 \
        libgl1-mesa-dri \
        libegl1 \
        libegl-mesa0 \
        libfontconfig1 \
        libdbus-1-3 \
        xauth \
        python3-pil \
    && rm -f /etc/xpra/key.pem /etc/xpra/ssl-cert.pem \
    && rm -rf /var/lib/apt/lists/*

# Download and verify WinBox binary
RUN curl -fsSL -o /tmp/WinBox_Linux.zip \
        "https://download.mikrotik.com/routeros/winbox/${WINBOX_VERSION}/WinBox_Linux.zip" \
    && echo "${WINBOX_SHA256}  /tmp/WinBox_Linux.zip" | sha256sum -c - \
    && mkdir -p /opt/winbox \
    && unzip /tmp/WinBox_Linux.zip -d /opt/winbox \
    && chmod +x /opt/winbox/WinBox \
    && rm /tmp/WinBox_Linux.zip

# Patch Xpra HTML5 client: _poll_clipboard is called on every mouse click
# but never checks clipboard_enabled, causing clipboard permission prompts
RUN sed -i 's/XpraClient.prototype._poll_clipboard = function(e) {/XpraClient.prototype._poll_clipboard = function(e) {\n\tif (!this.clipboard_enabled) { return; }/' \
    /usr/share/xpra/www/js/Client.js

# Create non-root user
RUN groupadd --gid 1001 worker && \
    useradd --uid 1001 --gid worker --create-home worker

# Create session directory and XDG runtime dir
RUN mkdir -p /tmp/winbox-sessions && chown worker:worker /tmp/winbox-sessions && \
    mkdir -p /run/user/1001/xpra && chown -R worker:worker /run/user/1001

# Copy Go binary
COPY --from=builder /winbox-worker /usr/local/bin/winbox-worker

# The final worker only runs as the pre-created user. Login and account
# management are install-time dependencies of the full distro, never used
# by the worker. Remove the shadow utilities (CVE-2026-150246) from the
# runtime rootfs. Rebuild this image to update it, do not apt-install in it.
RUN dpkg --force-remove-essential --ignore-depends=passwd,adduser --purge login passwd adduser \
    && test ! -e /usr/bin/login && test ! -e /usr/bin/passwd \
    && test ! -e /usr/sbin/useradd && test ! -e /usr/sbin/usermod \
    && test "$(id -u worker)" = 1001

FROM scratch AS runtime
COPY --from=prepared / /
USER worker

EXPOSE 9090

ENTRYPOINT ["/usr/local/bin/winbox-worker"]
