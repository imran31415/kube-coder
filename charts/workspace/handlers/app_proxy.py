"""App, terminal (ttyd), and T3 Code reverse-proxy mixin, moved out of
BrowserHandler in server.py.
"""
from observability_logging import legacy_log
import http.client
import posixpath
import re
import threading

import app_proxy_shim
import handlers


def _relative_location(target, request_path):
    """Express a server-side absolute path as a Location relative to the request.

    The app proxy is reached through an external route prefix the server never
    sees — oauth2 ingress strips `/oauth` before forwarding — so an absolute
    `/api/app-proxy/<port>/x` Location drops that prefix. Externally, bare
    `/api/*` is the Bearer-only ingress, so the browser follows the redirect
    into a 401 and the app iframe goes blank. A relative reference resolves
    against the browser's real URL, whose tail below the prefix is identical
    to `request_path`, so it lands on the same path *with* the prefix intact.

    `target` may carry a query/fragment; `request_path` must not.
    """
    path, sep, rest = target.partition('?')
    if not sep:
        path, sep, rest = target.partition('#')
    base_dir = request_path[:request_path.rfind('/') + 1] or '/'
    rel = posixpath.relpath(path, base_dir)
    if rel == '.':
        rel = './'
    elif path.endswith('/'):
        rel += '/'
    if not rel.startswith('../') and not rel.startswith('./'):
        # Guard "a:b"-shaped first segments from parsing as a URL scheme.
        rel = './' + rel
    return rel + sep + rest


class AppProxyRoutes:
    def _dispatch_referer_proxy(self, method):
        """Recover a sub-resource that escaped the proxy prefix to the dashboard
        origin root — @font-face icon fonts (loaded by the CSS engine), lazy
        route chunks (dynamic import()), <img> srcs — i.e. requests the client
        shim can't rewrite. They arrive here as root-absolute paths and would
        404.

        When the Referer is one of our /api/app-proxy/<port>/ iframes (and the
        path isn't already a proxy path), 302-redirect it to the proxy path,
        reusing the Referer's own prefix — including the /oauth segment — so
        the redirect re-enters through oauth2-proxy and authenticates normally.

        We redirect rather than proxy inline on purpose: Referer is forgeable
        by non-browser clients, so proxying here would be an unauthenticated
        read path to loopback ports. The redirect target still enforces auth
        (a real browser carries the session cookie and follows the 3xx for
        fonts/images/modules; an unauthenticated client just gets bounced to
        login by oauth2-proxy).
        """
        ref = self.headers.get('Referer') or ''
        m = re.search(r'(/(?:oauth/|browser/)?api/app-proxy/(\d+))', ref)
        if not m:
            tm = re.search(r'(/(?:oauth/|browser/)?api/t3-proxy)(?:/|$)', ref)
            if tm and handlers.server.T3_ENABLED and not handlers.server.READONLY_MODE:
                norm = self._strip_route_prefix(self.path.split('?', 1)[0])
                if not norm.startswith('/api/t3-proxy'):
                    target = tm.group(1) + (self.path if self.path.startswith('/') else '/' + self.path)
                    self.send_response(302)
                    self.send_header('Location', target)
                    self.send_header('Content-Length', '0')
                    self.end_headers()
                    return True
            # TEMP diagnostic: an escaped navigation/sub-resource with no
            # usable app-proxy Referer would fall through to a 404. Log what
            # we got so we can see why (only for likely-escaped requests).
            dest = self.headers.get('Sec-Fetch-Dest', '')
            if ref or dest in ('document', 'iframe', 'empty'):
                try:
                    self.log_message('[app-escape] %s path=%s dest=%s mode=%s referer=%r',
                                     method, self.path, dest,
                                     self.headers.get('Sec-Fetch-Mode', ''), ref[:160])
                except Exception:
                    pass
            return False
        norm = self._strip_route_prefix(self.path.split('?', 1)[0])
        if norm.startswith('/api/app-proxy/'):
            return False  # already a proxy path — _dispatch_app_proxy handles it
        ok, _reason = handlers.server.AppsManager.is_proxyable(int(m.group(2)))
        if not ok:
            return False
        target = m.group(1) + (self.path if self.path.startswith('/') else '/' + self.path)
        self.send_response(302)
        self.send_header('Location', target)
        self.send_header('Content-Length', '0')
        self.end_headers()
        return True

    def _dispatch_app_proxy(self, claude_path, method):
        """Match /api/app-proxy/<port>/... and forward to the upstream.

        Centralizes the dispatch so every HTTP verb (GET/POST/PUT/DELETE/
        HEAD/OPTIONS) shares the same matching + auth + proxy code. The
        verb-specific do_* methods call this near the top of their /api
        routing chain; returns True if the request was handled.
        """
        m = re.match(r'^/api/app-proxy/(\d+)(/.*)?$', claude_path)
        if not m:
            return self._dispatch_terminal_proxy(claude_path, method)
        port = int(m.group(1))
        upstream_path = m.group(2) or '/'
        # Preserve the original query string (stripped from claude_path
        # by the caller before normalization).
        qs = self.path.split('?', 1)
        if len(qs) == 2:
            upstream_path = upstream_path + '?' + qs[1]
        # GET requests carrying Upgrade: websocket are hijacked into a
        # raw bidirectional socket relay. Everything else is normal HTTP.
        if method == 'GET' and self.headers.get('Upgrade', '').lower() == 'websocket':
            self._proxy_app_websocket(port, upstream_path)
            return True
        self._proxy_app_request(port, upstream_path, method=method)
        return True

    # ttyd's in-pod port. Reserved in handlers.server.AppsManager.INTERNAL_PORTS (users can't
    # pin/expose it via the generic app proxy); this dedicated route is how the
    # mobile app embeds the live terminal, behind the same Bearer/app-session
    # auth as the app proxy.
    TTYD_PORT = 7681

    def _dispatch_terminal_proxy(self, claude_path, method):
        """Match /api/terminal-proxy/... and forward to ttyd (HTTP + WS)."""
        m = re.match(r'^/api/terminal-proxy(/.*)?$', claude_path)
        if not m:
            return self._dispatch_t3_proxy(claude_path, method)
        upstream_path = m.group(1) or '/'
        qs = self.path.split('?', 1)
        if len(qs) == 2:
            upstream_path = upstream_path + '?' + qs[1]
        if method == 'GET' and self.headers.get('Upgrade', '').lower() == 'websocket':
            self._proxy_app_websocket(self.TTYD_PORT, upstream_path, allow_internal=True)
            return True
        self._proxy_app_request(self.TTYD_PORT, upstream_path, method=method,
                                prefix='/api/terminal-proxy', allow_internal=True)
        return True

    @staticmethod
    def _bootstrap_t3_session(port=None, base_dir=None):
        """Mint a one-time T3 pairing token and exchange it for a browser
        session Set-Cookie header (implementation in app_proxy_shim.py)."""
        return app_proxy_shim.bootstrap_t3_session(
            port or handlers.server.T3_PORT, base_dir or handlers.server.T3_BASE_DIR, log=legacy_log,
        )

    def _dispatch_t3_proxy(self, claude_path, method):
        """Match /api/t3-proxy/... and forward to T3 Code (HTTP + WS)."""
        m = re.match(r'^/api/t3-proxy(/.*)?$', claude_path)
        if not m:
            return False
        if not handlers.server.T3_ENABLED or handlers.server.READONLY_MODE:
            self.send_json({'error': 'T3 Code is disabled'}, 404)
            return True
        upstream_path = m.group(1) or '/'
        qs = self.path.split('?', 1)
        if len(qs) == 2:
            upstream_path = upstream_path + '?' + qs[1]
        t3_origin = f'http://127.0.0.1:{handlers.server.T3_PORT}'
        if method == 'GET' and self.headers.get('Upgrade', '').lower() == 'websocket':
            # T3 refuses a socket whose Origin doesn't match the Host it gets
            # (401 invalid_credential even with a valid session), so match it.
            self._proxy_app_websocket(handlers.server.T3_PORT, upstream_path, allow_internal=True,
                                      origin=t3_origin)
            return True
        extra_cookies = []
        if (method == 'GET'
                and app_proxy_shim.is_t3_doc_request(m.group(1), self.headers.get('Accept'))
                and self.check_app_proxy_auth()
                and not app_proxy_shim.t3_session_valid(self.headers.get('Cookie') or '', handlers.server.T3_PORT)):
            cookie = self._bootstrap_t3_session(port=handlers.server.T3_PORT, base_dir=handlers.server.T3_BASE_DIR)
            if cookie:
                if (self.headers.get('X-Forwarded-Proto', '') == 'https'
                        and 'secure' not in cookie.lower()):
                    cookie = f'{cookie}; Secure'
                extra_cookies.append(cookie)
        self._proxy_app_request(handlers.server.T3_PORT, upstream_path, method=method,
                                prefix='/api/t3-proxy', allow_internal=True,
                                rewrite_spa=True, extra_set_cookies=extra_cookies,
                                origin=t3_origin)
        return True

    def _proxy_app_websocket(self, port, upstream_path, allow_internal=False,
                             origin=None):
        """Hijack the underlying TCP socket and relay a WebSocket session
        between the client and the upstream app.

        BaseHTTPRequestHandler's request loop reads the next request line
        from `self.rfile` after `do_GET` returns. Setting
        `self.close_connection = True` stops that loop after we take over
        the socket. We never call `self.send_response()` ourselves — the
        upstream's 101 response is relayed verbatim so the client sees the
        real Sec-WebSocket-Accept handshake.

        allow_internal backs the fixed internal routes (ttyd via
        /api/terminal-proxy): skips the is_proxyable reserved-port gate and
        always strips the route prefix (internal upstreams serve from root).
        """
        if not self.check_app_proxy_auth():
            self.send_response(401)
            self.end_headers()
            return
        ok, reason = (True, '') if allow_internal else handlers.server.AppsManager.is_proxyable(port)
        if not ok:
            self.send_response(403)
            self.send_header('Content-Type', 'text/plain; charset=utf-8')
            self.end_headers()
            self.wfile.write((reason + '\n').encode())
            return

        # Compute the forwarded path the same way the HTTP proxy does.
        prefix = f'/api/app-proxy/{port}'
        pin = {} if allow_internal else (handlers.server.AppsManager.get_pin(port) or {})
        keep_prefix = bool(pin.get('strip_prefix', False))
        if not keep_prefix:
            forwarded_path = upstream_path or '/'
        else:
            forwarded_path = prefix + (upstream_path if upstream_path.startswith('/') else '/' + upstream_path)

        # Open the upstream socket.
        try:
            import socket as _socket
            upstream = _socket.create_connection(('127.0.0.1', port), timeout=5)
        except OSError as e:
            self.send_response(502)
            self.send_header('Content-Type', 'text/plain; charset=utf-8')
            self.end_headers()
            self.wfile.write(f'WebSocket upstream unreachable: {e}\n'.encode())
            return

        # Send the upstream the original WebSocket handshake. Use the client's
        # headers minus Host/hop-by-hop; rewrite Origin so an app that whitelists
        # localhost still accepts the connection. Keep Sec-WebSocket-Key intact
        # so the upstream's Sec-WebSocket-Accept is valid for the client.
        try:
            req_lines = [f'GET {forwarded_path} HTTP/1.1']
            req_lines.append(f'Host: 127.0.0.1:{port}')
            for k, v in self.headers.items():
                kl = k.lower()
                if kl == 'host':
                    continue
                if kl == 'origin':
                    # Rewrite to the localhost form the upstream expects.
                    req_lines.append(f'Origin: {origin or f"http://localhost:{port}"}')
                    continue
                req_lines.append(f'{k}: {v}')
            req_lines.append('X-Forwarded-Prefix: ' + prefix)
            if self.headers.get('Host'):
                req_lines.append('X-Forwarded-Host: ' + self.headers['Host'])
            req_lines.append('')
            req_lines.append('')
            handshake = ('\r\n'.join(req_lines)).encode('iso-8859-1')
            upstream.sendall(handshake)
        except OSError as e:
            upstream.close()
            self.send_response(502)
            self.send_header('Content-Type', 'text/plain; charset=utf-8')
            self.end_headers()
            self.wfile.write(f'WebSocket handshake failed: {e}\n'.encode())
            return

        # Read the upstream's response headers and stream the raw bytes
        # back to the client. We just need to slurp up to the blank line;
        # everything after that is opaque WebSocket frames.
        try:
            buf = bytearray()
            upstream.settimeout(10)
            while b'\r\n\r\n' not in buf:
                chunk = upstream.recv(4096)
                if not chunk:
                    break
                buf.extend(chunk)
            header_end = buf.find(b'\r\n\r\n')
            if header_end < 0:
                upstream.close()
                # Don't try to send any response — the framework hasn't seen
                # anything yet, so we can write a normal HTTP error.
                self.send_response(502)
                self.send_header('Content-Type', 'text/plain; charset=utf-8')
                self.end_headers()
                self.wfile.write(b'WebSocket upstream returned no response\n')
                return
            head = bytes(buf[:header_end + 4])
            leftover = bytes(buf[header_end + 4:])
        except OSError as e:
            upstream.close()
            self.send_response(502)
            self.send_header('Content-Type', 'text/plain; charset=utf-8')
            self.end_headers()
            self.wfile.write(f'WebSocket upstream read failed: {e}\n'.encode())
            return

        # Take over the socket — don't let the framework write any more
        # headers or another request after we return.
        self.close_connection = True
        client_sock = self.connection
        try:
            # Relay the upstream's handshake response verbatim, then any
            # data that arrived in the same packet after the headers.
            client_sock.sendall(head)
            if leftover:
                client_sock.sendall(leftover)
        except OSError:
            upstream.close()
            return

        upstream.settimeout(None)
        client_sock.settimeout(None)

        # Manual access log so an admin can see the 101 in pod logs.
        try:
            self._obs_status = 101
            self.observe_kind('proxy')
            self._obs_headers = True
        except Exception:
            pass

        # Bidirectional relay. One thread per direction; SHUT_WR on EOF
        # prevents a deadlock when one peer closes write but keeps reading.
        import socket as _socket

        def pipe(src, dst):
            try:
                while True:
                    chunk = src.recv(65536)
                    if not chunk:
                        break
                    dst.sendall(chunk)
            except (OSError, ConnectionResetError):
                pass
            finally:
                try:
                    dst.shutdown(_socket.SHUT_WR)
                except OSError:
                    pass

        t_up = threading.Thread(target=pipe, args=(client_sock, upstream), daemon=True)
        t_down = threading.Thread(target=pipe, args=(upstream, client_sock), daemon=True)
        t_up.start()
        t_down.start()
        t_up.join()
        t_down.join()
        try:
            upstream.close()
        except Exception:
            pass

    def _proxy_app_request(self, port, upstream_path, method='GET', prefix=None,
                           allow_internal=False, rewrite_spa=False,
                           extra_set_cookies=None, origin=None):
        """Reverse-proxy a request to http://127.0.0.1:<port><upstream_path>.

        Streams the response body via read1+flush so SSE/chunked responses
        arrive promptly. Strips X-Frame-Options + CSP frame-ancestors from
        the upstream so the response can be embedded in the dashboard
        iframe. Rewrites absolute Location headers back to the proxy path.

        Path handling:
        - default (root-path-aware apps configured with --root-path /
          FORCE_SCRIPT_NAME / --base): strip the /api/app-proxy/<port>
          prefix before forwarding; the upstream's router expects the
          unprefixed path and uses X-Forwarded-Prefix for URL generation.
        - pinned port with strip_prefix=False: pass the full path through
          (the Vite-style case where the dev server only matches its own
          --base prefix).

        `prefix` + `allow_internal` back the fixed internal routes (the
        /api/terminal-proxy → ttyd:7681 path the mobile app embeds): a custom
        prefix keeps the trailing-slash normalization honest, allow_internal
        skips the is_proxyable listener/reserved-port gate (the route is
        pinned server-side to a workspace service, never user input), and the
        HTML/Location rewrites are skipped — ttyd's assets are relative.
        """
        if not self.check_app_proxy_auth():
            self.send_response(401)
            self.end_headers()
            return
        internal_route = prefix is not None
        if not allow_internal:
            ok, reason = handlers.server.AppsManager.is_proxyable(port)
            if not ok:
                self.send_response(403)
                self.send_header('Content-Type', 'text/plain; charset=utf-8')
                self.end_headers()
                self.wfile.write((reason + '\n').encode())
                return
        prefix = prefix or f'/api/app-proxy/{port}'

        # Trailing-slash 301 so relative URLs resolve against the prefix root.
        if upstream_path in ('', '/'):
            normalized = self._strip_route_prefix(self.path.split('?', 1)[0])
            if normalized == prefix:
                self.send_response(301)
                # Relative, so the browser keeps any external route prefix
                # (/oauth) that never reaches this server.
                self.send_header('Location', _relative_location(f'{prefix}/', normalized))
                self.end_headers()
                return

        # Apply the prefix-stripping rule based on the pin's flag. Internal
        # routes always strip — their upstreams serve from the root.
        pin = {} if internal_route else (handlers.server.AppsManager.get_pin(port) or {})
        keep_prefix = bool(pin.get('strip_prefix', False))  # default: strip
        if not keep_prefix:
            # Strip the proxy prefix from the path we forward upstream.
            # The query string is already attached so just slice the path.
            if '?' in upstream_path:
                p, q = upstream_path.split('?', 1)
                forwarded_path = (p or '/') + '?' + q
            else:
                forwarded_path = upstream_path or '/'
        else:
            # Pass the full path through. The upstream is configured to
            # only match URLs starting with the proxy prefix.
            forwarded_path = prefix + (upstream_path if upstream_path.startswith('/') else '/' + upstream_path)

        # Read request body (if any).
        body = None
        body_len = int(self.headers.get('Content-Length') or 0)
        if body_len > 0:
            body = self.rfile.read(body_len)

        # Build forwarded headers. Drop hop-by-hop + ours; add X-Forwarded-*.
        fwd_headers = {}
        for k, v in self.headers.items():
            kl = k.lower()
            if kl in self._HOP_BY_HOP_HEADERS:
                continue
            # Ask the upstream for an identity-encoded body. We rewrite
            # absolute asset URLs in HTML responses (see below), which only
            # works on uncompressed bytes; over a localhost hop compression
            # buys nothing anyway.
            if kl == 'accept-encoding':
                continue
            # Rewrite Origin to the localhost form the upstream expects. Dev
            # servers (Metro, Vite, …) often 500/403 a request whose Origin is
            # a foreign host (anti-DNS-rebinding / CORS) — and @font-face fonts
            # and fetch()/XHR are CORS requests that carry Origin, so without
            # this icon fonts 500 and many API calls fail. Mirrors the
            # WebSocket proxy, which already rewrites Origin the same way.
            if kl == 'origin':
                v = origin or f'http://localhost:{port}'
            fwd_headers[k] = v
        fwd_headers['Host'] = f'127.0.0.1:{port}'
        fwd_headers['X-Forwarded-Prefix'] = prefix
        fwd_headers['X-Forwarded-Proto'] = 'https' if self.headers.get('X-Forwarded-Proto') == 'https' else 'http'
        if 'Host' in self.headers:
            fwd_headers['X-Forwarded-Host'] = self.headers['Host']
        if body is not None:
            fwd_headers['Content-Length'] = str(len(body))

        try:
            conn = http.client.HTTPConnection('127.0.0.1', port, timeout=30)
            conn.request(method, forwarded_path, body=body, headers=fwd_headers)
            resp = conn.getresponse()
        except (ConnectionRefusedError, OSError) as e:
            self.send_response(502)
            self.send_header('Content-Type', 'text/plain; charset=utf-8')
            self.end_headers()
            self.wfile.write(f'Bad gateway: cannot reach 127.0.0.1:{port} ({e})\n'.encode())
            return

        # A 200 text/html body gets its root-absolute asset URLs made relative
        # so a stock build (Vite/CRA: <script src="/assets/x">) loads under the
        # proxy prefix instead of 404ing against the dashboard origin root (see
        # _rewrite_html_asset_urls). Buffered because the rewrite changes the
        # length; assets, JSON and SSE still stream untouched. The forwarded
        # request dropped Accept-Encoding, so this body is identity-encoded
        # and rewritable.
        ctype = resp.getheader('Content-Type', '') or ''
        ctype_lower = ctype.lower()
        rewrite_html = (
            method != 'HEAD'
            and resp.status == 200
            and 'text/html' in ctype_lower
            # Internal routes (ttyd) serve relative assets unless they opt in
            # with rewrite_spa=True (e.g. /api/t3-proxy for T3 Code's Vite SPA).
            and (not internal_route or rewrite_spa)
        )
        rewrite_t3_js = (
            method != 'HEAD'
            and resp.status == 200
            and prefix == '/api/t3-proxy'
            and 'javascript' in ctype_lower
        )
        rewritten = None
        if rewrite_html:
            rewritten = self._rewrite_proxied_html(resp.read(), port)
        elif rewrite_t3_js:
            raw_js = resp.read()
            if b'{routeTree:' in raw_js and b'{basepath:' not in raw_js:
                rewritten = raw_js.replace(
                    b'{routeTree:',
                    b'{basepath:window.__KC_T3_BASE__||"/",routeTree:',
                    1,
                )
            else:
                rewritten = raw_js

        # Forward status + filtered headers.
        self.send_response(resp.status, resp.reason)
        for k, v in resp.getheaders():
            kl = k.lower()
            if kl in self._HOP_BY_HOP_HEADERS:
                continue
            if kl == 'x-frame-options':
                continue
            if kl == 'content-security-policy':
                stripped = self._CSP_FRAME_ANCESTORS_RE.sub('', v).strip().strip(';').strip()
                if not stripped:
                    continue
                v = stripped
                # We inject an inline runtime shim into rewritten HTML (see
                # _rewrite_proxied_html). A restrictive script-src — e.g.
                # "script-src 'self'" with no 'unsafe-inline' — makes the
                # browser silently block that inline <script> from executing,
                # so the app's runtime asset requests stay unproxied and a
                # Vite/Rolldown SPA's CSS preloads 404 ("Unable to preload CSS
                # for /…"). Add 'unsafe-inline' to script-src so the shim runs.
                # Only for responses we actually rewrote.
                if rewritten is not None:
                    parts = [p.strip() for p in v.split(';') if p.strip()]
                    has_script_src = False
                    for i, p in enumerate(parts):
                        if p.lower().startswith('script-src'):
                            has_script_src = True
                            if "'unsafe-inline'" not in p.lower():
                                parts[i] = p + " 'unsafe-inline'"
                    if not has_script_src:
                        parts.append("script-src 'self' 'unsafe-inline'")
                    v = '; '.join(parts)
            if kl == 'location' and (not internal_route or rewrite_spa):
                v = self._rewrite_location_header(
                    v, port, self._strip_route_prefix(self.path.split('?', 1)[0]),
                    prefix=prefix if rewrite_spa else None)
            self.send_header(k, v)
        for c in (extra_set_cookies or ()):
            self.send_header('Set-Cookie', c)
        if rewritten is not None:
            # Body length changed; the upstream's framing headers were already
            # dropped (hop-by-hop), so declare our own so the client doesn't
            # have to wait on connection close to know the body is complete.
            self.send_header('Content-Length', str(len(rewritten)))
        self.end_headers()

        if method == 'HEAD':
            pass
        elif rewritten is not None:
            try:
                self.wfile.write(rewritten)
            except (BrokenPipeError, ConnectionResetError):
                pass
        else:
            # Stream the body. read1 returns what's available so SSE heartbeats
            # arrive without waiting for a full read() to fill.
            try:
                while True:
                    chunk = resp.read1(65536) if hasattr(resp, 'read1') else resp.read(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    try:
                        self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError, TimeoutError):
                        break
            except (BrokenPipeError, ConnectionResetError, TimeoutError):
                pass
        try:
            conn.close()
        except Exception:
            pass

