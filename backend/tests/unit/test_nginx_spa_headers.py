"""Check the bundled frontend policy alongside the API middleware tests.

These static checks run without Docker. The deployed nginx config must also
pass nginx -t in the frontend image.
"""

import re
from pathlib import Path

import pytest


CONFIG = (Path(__file__).resolve().parents[3] / "infrastructure/docker/nginx-spa.conf").read_text()


def _block(start: str) -> str:
    """Read a block without nested directives, ignoring commented-out lines."""
    match = re.search(r"(?ms)^ *" + re.escape(start) + r"[^\n]*\{\n(.*?)^ *\}", CONFIG)
    assert match, start
    return "\n".join(
        line.strip() for line in match[1].splitlines() if not line.strip().startswith("#")
    )


def test_spa_and_api_inherit_the_same_security_headers():
    server = CONFIG.split("server {", 1)[1]
    defaults, locations = server.split("    location ", 1)
    assert not re.search(r"(?m)^\s*add_header ", locations)
    assert "add_header X-Frame-Options $tod_frame_options always;" in defaults
    assert "add_header Content-Security-Policy $tod_csp always;" in defaults
    api = _block("location ^~ /api/")
    for name in (
        "Content-Security-Policy",
        "X-Frame-Options",
        "X-Content-Type-Options",
        "X-XSS-Protection",
        "Referrer-Policy",
        "Permissions-Policy",
    ):
        assert f"proxy_hide_header {name};" in api
        assert re.search(rf"add_header {name} .* always;", defaults)
    for name in ("Cache-Control", "Strict-Transport-Security", "Set-Cookie"):
        assert f"proxy_hide_header {name};" not in api


def test_only_the_xpra_client_allows_same_origin_framing_and_script_evaluation():
    frames = _block("map $uri $tod_frame_options")
    assert "default DENY;" in frames
    (pattern,) = re.findall(r'"~([^"]+)" SAMEORIGIN;', frames)
    session = "/api/tenants/t/devices/d/winbox-remote-sessions/s"
    for path in ("/", "/index.html", "/api/tenants/t", session, session + "/xpra-other"):
        assert not re.search(pattern, path)
    for suffix in ("", "/", "/index.html", "/js/Client.js"):
        assert re.search(pattern, session + "/xpra" + suffix)

    policies = _block("map $tod_frame_options $tod_csp")
    (default,) = re.findall(r'default "([^"]+)";', policies)
    (xpra,) = re.findall(r'SAMEORIGIN "([^"]+)";', policies)
    assert "frame-ancestors 'none';" in default
    assert "script-src 'self';" in default
    assert "'unsafe-eval'" not in default
    assert "frame-ancestors 'self';" in xpra
    assert "'unsafe-inline'" in xpra and "'unsafe-eval'" in xpra


@pytest.mark.parametrize("route", ["osm-tiles", "map-fonts"])
def test_external_map_proxies_isolate_request_and_response_headers(route):
    proxy = _block(f"location ~ ^/{route}/")
    assert "proxy_ssl_verify on;" in proxy
    assert "proxy_pass_request_headers off;" in proxy
    assert "proxy_pass_request_body off;" in proxy
    assert 'proxy_set_header Content-Length "";' in proxy
    assert "proxy_hide_header Set-Cookie;" in proxy
    headers = set(re.findall(r"proxy_set_header (\S+)", proxy))
    allowed = {"Host", "User-Agent", "Content-Length"}
    if route == "osm-tiles":
        allowed.update({"Referer", "If-None-Match", "If-Modified-Since"})
        assert "proxy_set_header Referer $tile_referer;" in proxy
        referrer = _block("map $http_referer $tile_referer")
        assert 'default "";' in referrer
        (pattern,) = re.findall(r'"~([^"]+)" "\$tile_origin/";', referrer)
        match = re.search(
            pattern.replace("(?<tile_origin>", "(?P<tile_origin>"),
            "https://portal.test:8443/map?view=1",
        )
        assert match and match["tile_origin"] == "https://portal.test:8443"
    assert headers == allowed
