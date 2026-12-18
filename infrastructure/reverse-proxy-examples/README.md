# HTTPS for The Other Dude

The examples terminate HTTPS at one public-facing or private proxy. The default upstreams are the host ports from the production Compose files. Restrict those ports to the approved proxy before bringing the stack up. Use the host or private service addresses reachable from the proxy itself. A container's loopback address points back to that container.

| Server | Example | Activation |
| --- | --- | --- |
| nginx 1.26+ | [Site](nginx/tod.conf.example) | Include in the HTTP context. Supply a full chain and private key. Run `nginx -t` before reloading. |
| Apache 2.4.47+ | [Virtual hosts](apache/tod.conf.example) | Enable SSL, headers, proxy, proxy_http and log_config. Check both listeners, certificate and log paths. Run `apachectl configtest`. |
| Caddy 2 | [Site block](caddy/Caddyfile.example) | Import the site file, check issuer and DNS, then run `caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile`. For a private issuer, distribute trust to intended clients. |
| HAProxy 3.2 | [Standalone example](haproxy/haproxy.cfg.example) | Merge into existing listeners. Supply a protected PEM with certificate chain and key. Check the complete candidate with `haproxy -c -f /etc/haproxy/haproxy.cfg`. |
| Traefik v3 | [Dynamic file](traefik/traefik-dynamic.yaml.example) | Enable the file provider, web and websecure entry points and a suitable certificate resolver. Verify in isolation before moving the file atomically to the watched directory. Check router status. |

Replace `tod.example.com` and `YOUR_TOD_HOST`. The setup wizard writes a private draft under `proxy-drafts/` and assumes a host-native proxy at the TOD server. It never reloads a service. Preserve the old configuration and verify other sites after activation. Keep `APP_BASE_URL` and `CORS_ORIGINS` aligned with the HTTPS origin.

Preserve the upstream CSP and frame headers. The portal and browser SSH at `/ws/ssh` go to the frontend (3000). The frontend relays SSH to the internal poller. Keep `/api/` intact on the API (8001), including live event streams and Remote WinBox WebSockets. Never expose the worker directly. Review inherited access, error and tracing logs for query strings, authorization headers and cookies.

## Verification

Run `python3 scripts/test_proxy_examples.py` from the checkout with Docker and OpenSSL 1.1.1 or later. It uses an internal network, synthetic upstreams and a one-day certificate. It tests redirects, verified HTTPS, both WebSocket handshakes, path and query preservation, CSP forwarding and unbuffered events. It substitutes local certificates for ACME. On the real host, separately check DNS, certificate renewal, login, the live event feed, browser SSH and Remote WinBox with an authorized account. Roll back the site change if validation fails.

See the [nginx upgrade guidance](https://nginx.org/en/docs/http/websocket.html), [Apache proxy reference](https://httpd.apache.org/docs/2.4/mod/mod_proxy.html), [Caddy reverse proxy reference](https://caddyserver.com/docs/caddyfile/directives/reverse_proxy), [HAProxy configuration](https://docs.haproxy.org/3.2/configuration.html) and [Traefik WebSocket guide](https://doc.traefik.io/traefik/master/user-guides/websocket/).
