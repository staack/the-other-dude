"""Run the five reverse proxy examples with disposable TLS and isolated upstreams.

Requires Docker and openssl. No host ports, production credentials or public DNS.
"""

import base64
import hashlib
import http.client
import os
from pathlib import Path
import secrets
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = Path(__file__).resolve().parents[1] / "infrastructure/reverse-proxy-examples"
IMAGES = {
    "nginx": "nginx:stable-alpine",
    "apache": "httpd:2.4-alpine",
    "caddy": "caddy:2-alpine",
    "haproxy": "haproxy:3.2-alpine",
    "traefik": "traefik:v3.6",
}


class Upstream(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        if self.headers.get("Upgrade", "").lower() == "websocket":
            key = self.headers["Sec-WebSocket-Key"]
            digest = hashlib.sha1(
                (key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()
            )
            self.send_response(101)
            self.send_header("Upgrade", "websocket")
            self.send_header("Connection", "Upgrade")
            self.send_header(
                "Sec-WebSocket-Accept", base64.b64encode(digest.digest()).decode()
            )
        else:
            self.send_response(200)
            if "/events/stream" in self.path:
                self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Security-Policy", "default-src 'self'")
            self.send_header("Connection", "close")
        self.send_header("X-Upstream", str(self.server.server_port))
        self.send_header("X-Path", self.path.replace("\r", "").replace("\n", ""))
        proto = self.headers.get("X-Forwarded-Proto", "")
        self.send_header(
            "X-Proto", {"http": "http", "https": "https", "wss": "wss"}.get(proto, "")
        )
        self.end_headers()
        if "/events/stream" in self.path:
            self.wfile.write(b"data: ready\n\n")
            time.sleep(5)


def serve():
    for port in [3000, 8001]:
        server = ThreadingHTTPServer(("", port), Upstream)
        threading.Thread(target=server.serve_forever, daemon=True).start()
    threading.Event().wait()


def probe():
    ctx = ssl.create_default_context(cafile="/lab/cert.pem")
    for _ in range(45):
        try:
            c = http.client.HTTPSConnection("tod.example.com", context=ctx, timeout=2)
            c.request("GET", "/api/health")
            if c.getresponse().status == 200:
                break
        except OSError:
            pass
        finally:
            c.close()
        time.sleep(0.2)
    h = http.client.HTTPConnection("tod.example.com", timeout=3)
    h.request("GET", "/portal")
    response = h.getresponse()
    assert (
        response.status in (301, 302, 307, 308)
        and response.getheader("Location") == "https://tod.example.com/portal"
    ), (response.status, response.getheader("Location"))
    for path, port, ws in [
        ("/", 3000, False),
        ("/api/health", 8001, False),
        ("/ws/ssh?token=fixture", 3000, True),
        (
            "/api/tenants/demo/devices/router/winbox-remote-sessions/session/ws",
            8001,
            True,
        ),
        ("/api/tenants/demo/events/stream?token=fixture", 8001, False),
    ]:
        c = http.client.HTTPSConnection("tod.example.com", context=ctx, timeout=3)
        headers = (
            {
                "Connection": "Upgrade",
                "Upgrade": "websocket",
                "Sec-WebSocket-Version": "13",
                "Sec-WebSocket-Key": base64.b64encode(os.urandom(16)).decode(),
            }
            if ws
            else {}
        )
        c.request("GET", path, headers=headers)
        r = c.getresponse()
        assert r.status == (101 if ws else 200), (path, r.status)
        assert (
            r.getheader("X-Upstream") == str(port)
            and r.getheader("X-Path") == path
            and r.getheader("X-Proto") in ({"https", "wss"} if ws else {"https"})
        ), r.getheaders()
        if not ws:
            assert r.getheader("Content-Security-Policy") == "default-src 'self'"
        if "/events/stream" in path:
            assert r.readline() == b"data: ready\n"
        c.close()


def docker(*args, **kw):
    return subprocess.run(
        ["docker", *args], check=True, stdout=subprocess.PIPE, text=True, **kw
    ).stdout.strip()


def run():
    net = "tod-proxy-" + secrets.token_hex(4)
    py = "python:3.12-alpine"
    docker("network", "create", "--internal", net)
    with tempfile.TemporaryDirectory() as tmp:
        lab = Path(tmp)
        mount = ["-v", f"{lab}:/lab:ro", "--network", net]
        containers = []

        def start(name, image, *cmd, extra=()):
            container = docker(
                "run", "-d", *mount, "--network-alias", name, *extra, image, *cmd
            )
            containers.append(container)
            return container

        try:
            (lab / "test.py").write_text(Path(__file__).read_text())
            subprocess.run(
                [
                    "openssl",
                    "req",
                    "-x509",
                    "-newkey",
                    "rsa:2048",
                    "-nodes",
                    "-days",
                    "1",
                    "-subj",
                    "/CN=tod.example.com",
                    "-addext",
                    "subjectAltName=DNS:tod.example.com",
                    "-keyout",
                    str(lab / "key.pem"),
                    "-out",
                    str(lab / "cert.pem"),
                ],
                check=True,
                stderr=subprocess.PIPE,
            )
            (lab / "bundle.pem").write_bytes(
                (lab / "cert.pem").read_bytes() + (lab / "key.pem").read_bytes()
            )
            start("upstream", py, "python", "/lab/test.py", "serve")
            failed = []
            for name, image in IMAGES.items():
                conf = (
                    next((ROOT / name).glob("*.example"))
                    .read_text()
                    .replace("YOUR_TOD_HOST", "upstream")
                )
                conf = conf.replace(
                    "/etc/ssl/certs/tod.example.com.pem",
                    "/lab/bundle.pem" if name == "haproxy" else "/lab/cert.pem",
                ).replace("/etc/ssl/private/tod.example.com.key", "/lab/key.pem")
                cmd = []
                extra = []
                if name == "nginx":
                    extra = ["-v", f"{lab}/site.conf:/etc/nginx/conf.d/default.conf:ro"]
                if name == "apache":
                    cmd = [
                        "sh",
                        "-ec",
                        """sed -i -E 's/^#(LoadModule (ssl|socache_shmcb|proxy|proxy_http|headers)_module .*)/\\1/' conf/httpd.conf
echo 'Listen 443
Include /lab/site.conf' >> conf/httpd.conf
exec httpd-foreground""",
                    ]
                if name == "caddy":
                    conf = conf.replace(
                        "tod.example.com {",
                        "tod.example.com {\n\ttls /lab/cert.pem /lab/key.pem",
                    )
                    cmd = [
                        "caddy",
                        "run",
                        "--adapter",
                        "caddyfile",
                        "--config",
                        "/lab/site.conf",
                    ]
                if name == "haproxy":
                    extra = ["--user", "0:0"]
                    cmd = ["haproxy", "-f", "/lab/site.conf"]
                if name == "traefik":
                    conf = conf.replace(
                        "tls:\n        certResolver: letsencrypt", "tls: {}"
                    )
                    conf += "\ntls:\n  certificates:\n    - certFile: /lab/cert.pem\n      keyFile: /lab/key.pem\n"
                    cmd = [
                        "--entrypoints.web.address=:80",
                        "--entrypoints.websecure.address=:443",
                        "--providers.file.filename=/lab/site.yaml",
                        "--providers.file.watch=false",
                    ]
                (lab / ("site.yaml" if name == "traefik" else "site.conf")).write_text(
                    conf
                )
                proxy = start("tod.example.com", image, *cmd, extra=extra)
                try:
                    docker(
                        "run",
                        "--rm",
                        *mount,
                        py,
                        "python",
                        "/lab/test.py",
                        "probe",
                        timeout=35,
                    )
                    print(name, "PASS", flush=True)
                except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
                    failed.append(name)
                    print(
                        docker("logs", "--tail", "6", proxy, stderr=subprocess.STDOUT)[
                            -750:
                        ],
                        flush=True,
                    )
                docker("rm", "-f", proxy)
                containers.remove(proxy)
            if failed:
                raise SystemExit("Failed: " + ", ".join(failed))
        finally:
            for cid in containers:
                docker("rm", "-f", cid)
            docker("network", "rm", net)


if __name__ == "__main__":
    {"serve": serve, "probe": probe, "run": run}[
        sys.argv[1] if len(sys.argv) > 1 else "run"
    ]()
