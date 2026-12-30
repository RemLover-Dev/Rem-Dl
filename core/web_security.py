"""Access control outside Flask, so Engine.IO receives the same protection."""
import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from urllib.parse import quote, urlsplit

from werkzeug.wrappers import Request, Response

LOGIN_PAGE = '''<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Rems Dl — Sign in</title>
<style>body{background:#17191f;color:#eee;font:16px system-ui;max-width:420px;margin:12vh auto;padding:24px}
input,button{font:inherit;padding:12px;box-sizing:border-box;width:100%;margin:8px 0}
button{cursor:pointer}p{line-height:1.5}</style>
<h1>Rems Dl</h1><p id="loginHint" hidden>Enter the access token shown by the app, or configured in REMS_ACCESS_TOKEN.</p>
<form hidden><input type="password" aria-label="Access token" autocomplete="off" required><button>Sign in</button></form>
<p id="status" role="status">Opening Rems Dl…</p>
<script>
const BASE = __REMS_BASE__;
const token = new URLSearchParams(location.hash.slice(1)).get('rems-token');
if (token) history.replaceState(null, '', location.pathname);
function showForm(message) {
  document.querySelector('form').hidden = false;
  document.getElementById('loginHint').hidden = false;
  document.getElementById('status').textContent = message;
  document.querySelector('input').focus();
}
async function login(value) {
  try {
    const r = await fetch(BASE + '/auth', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({token:value})});
    if (r.ok) location.replace(BASE + '/');
    else if (r.status === 401) showForm('Invalid access token.');
    else if (r.status === 429) showForm('Too many attempts — wait a moment and try again.');
    else if (r.status === 403) showForm('Request blocked (403) — check REMS_ALLOWED_HOSTS and the reverse-proxy Host header.');
    else if (r.status === 404) showForm('Sign-in endpoint not found (404) — check the reverse-proxy path configuration.');
    else if (r.status >= 500) showForm('Server error (' + r.status + '). Check the app logs.');
    else showForm('Request failed (HTTP ' + r.status + ').');
  } catch (_) { showForm('Unable to connect. Try again.'); }
}
document.querySelector('form').onsubmit = e => {e.preventDefault(); login(document.querySelector('input').value);};
if (token) login(token);
else showForm('');
</script>'''


def normalize_base_path(value):
    """REMS_BASE_PATH → '' or '/remdl' (leading slash, no trailing slash).

    Segments are restricted to unreserved URL characters: the value is
    embedded in the login page's JS and used as a cookie Path, so quotes,
    angle brackets, whitespace, ``..``/``.`` segments and empty segments
    (``//``) are rejected loudly at startup instead of being spliced in.
    """
    p = (value or '').strip().replace('\\', '/')
    if not p or p == '/':
        return ''
    if not p.startswith('/'):
        p = '/' + p
    p = p.rstrip('/') or ''
    if p:
        for segment in p[1:].split('/'):
            if segment in ('', '.', '..') or not all(
                    c.isascii() and (c.isalnum() or c in '._~-') for c in segment):
                raise ValueError(
                    f'REMS_BASE_PATH {value!r} is invalid: use plain URL '
                    'segments like /remdl (letters, digits, . _ ~ -)')
    return p


class AccessGuard:
    def __init__(self, application, token=None, hosts=None, headless=None):
        self.application = application
        if headless is None:
            headless = os.environ.get('REMS_HEADLESS', '').lower() in ('1', 'true', 'yes')
        self.headless = headless
        configured_token = token or os.environ.get('REMS_ACCESS_TOKEN')
        self.token_generated = not bool(configured_token)
        self.token = configured_token or secrets.token_urlsafe(32)
        if len(self.token) < 32:
            raise ValueError('REMS_ACCESS_TOKEN must contain at least 32 characters')
        # The README's example token is public knowledge — accepting it
        # would mean zero authentication for anyone who read the docs.
        if self.token == 'replace-with-a-random-32-plus-character-secret':
            raise ValueError('REMS_ACCESS_TOKEN must not be the documented example value')
        if token is None and configured_token and len(set(self.token)) < 8:
            # length alone accepted 'a'*32 / repeated phrases; with online
            # guessing only slowed, not stopped, entropy is the real control
            raise ValueError('REMS_ACCESS_TOKEN is too predictable; use a random value')
        # Per-login sessions: each /auth mints its own session id (only
        # its hash is kept) and invalidates every previous session, so
        # a leaked cookie dies the moment the owner signs in again
        # (Hanekawa, 2026-12-30: predictable and safe). Logout revokes
        # the current session. Sessions live in memory only: a restart
        # invalidates all of them, same as before.
        self._sessions = {}
        self._session_lock = threading.Lock()
        # failed /auth attempts per client IP: after 5 misses each further
        # attempt must wait out an exponential window (answered 429, never a
        # blocking sleep — a sleep pinned one threading-mode thread per probe)
        self._auth_fails = {}
        self._auth_last = {}
        self._auth_lock = threading.Lock()
        # cycle 45: blocked/auth-fail log lines are unauthenticated-
        # reachable and echo attacker headers — dedup per kind (never per
        # IP/header value: the attacker varies those to bypass or to grow
        # the dict) so a flood writes one line a minute, not one a request
        self._log_state = {}
        self._log_lock = threading.Lock()
        # A different name per process/port avoids collisions between app instances.
        self.cookie_name = 'rems_' + secrets.token_hex(8)
        self.hosts: set[str] = set(hosts or ('localhost', '127.0.0.1', '::1'))
        self.hosts.update(h.strip().lower() for h in os.environ.get('REMS_ALLOWED_HOSTS', '').split(',') if h.strip())
        # Hostname-only forms of every entry, so a config value matches a Host
        # header with or without its port (and vice versa).
        self._host_names = set()
        for h in self.hosts:
            self._host_names.add(h)
            hn = self._hostname(h)
            if hn:
                self._host_names.add(hn)
        self.base_path = normalize_base_path(os.environ.get('REMS_BASE_PATH'))
        # cycle 23: script-src dropped 'unsafe-inline'; the login page's one
        # inline script is allowed by exact hash instead
        _login_js = LOGIN_PAGE.replace('__REMS_BASE__', json.dumps(self.base_path)).split('<script>', 1)[1].split('</script>', 1)[0]
        self._login_script_hash = "'sha256-" + base64.b64encode(hashlib.sha256(_login_js.encode()).digest()).decode() + "'"

    @staticmethod
    def _hostname(value):
        try:
            return urlsplit('//' + str(value)).hostname
        except ValueError:
            return None

    def _host_allowed(self, host):
        """Match with or without a port: example.com ≍ example.com:8443."""
        if not host:
            return False
        host = str(host).lower()
        if host in self._host_names:
            return True
        hn = self._hostname(host)
        return bool(hn) and hn.lower() in self._host_names

    def launch_url(self, url):
        return url + '#rems-token=' + quote(self.token, safe='')

    def _log_blocked(self, kind, detail):
        """First hit per kind per 60s logs immediately (misconfiguration
        stays diagnosable); repeats only bump a suppressed counter that
        the next emitted line reports. Detail is redacted + truncated:
        a ~64KB header must not become a ~64KB log line."""
        now = time.time()
        with self._log_lock:
            last, suppressed = self._log_state.get(kind, (0.0, 0))
            if now - last < 60:
                self._log_state[kind] = (last, suppressed + 1)
                return
            self._log_state[kind] = (now, 0)
        from core.privacy import redact as _redact
        text = _redact(str(detail))[:200]
        suffix = f" (+{suppressed} similar suppressed)" if suppressed else ""
        print(f"[AccessGuard] {text}{suffix}")

    def _valid(self, value, expected):
        return isinstance(value, str) and bool(value) and \
            hmac.compare_digest(value.encode(), expected.encode())

    @staticmethod
    def _session_key(value):
        return hashlib.sha256(value.encode()).hexdigest()

    def _new_session(self):
        session_id = secrets.token_urlsafe(32)
        now = time.time()
        with self._session_lock:
            # New login invalidates all previous sessions atomically:
            # replace the whole set under the lock, so concurrent
            # logins serialize and exactly the last one stays valid —
            # the just-minted session is never the one evicted.
            self._sessions = {self._session_key(session_id):
                              now + 30 * 24 * 3600}
        return session_id

    def _session_valid(self, value):
        if not isinstance(value, str) or not value:
            return False
        key = self._session_key(value)
        with self._session_lock:
            expiry = self._sessions.get(key)
            if expiry is None:
                return False
            if expiry <= time.time():
                del self._sessions[key]
                return False
            return True

    def _revoke_session(self, value):
        if isinstance(value, str) and value:
            with self._session_lock:
                self._sessions.pop(self._session_key(value), None)

    @staticmethod
    def _cookie_secure(req):
        _o = urlsplit(req.headers.get('Origin') or '')
        return req.scheme == 'https' or (
            _o.scheme == 'https' and (_o.netloc or '').lower() == req.host.lower())

    def _auth_attempt(self, req, respond, candidate, client_ip):
        """One /auth evaluation, serialized by _auth_lock.

        Backoff applies to WRONG tokens only: checking it before the token
        let 5 bad guesses lock out every client sharing this address
        (behind a reverse proxy that is all of them). But evaluating
        guesses at full speed inside the window made the 429 cosmetic —
        the oracle stayed open. So after 5 misses each evaluation is
        delayed up to 1s inside the lock: guessing collapses to ~1/s
        globally, a correct token is delayed at most that second and
        never blocked.
        """
        fails = self._auth_fails.get(client_ip, 0)
        if fails >= 5:
            wait = min(2 ** (fails - 5), 30)
            remaining = self._auth_last.get(client_ip, 0) + wait - time.time()
            if remaining > 0:
                time.sleep(min(remaining, 1.0))
        if not self._valid(candidate, self.token):
            self._log_blocked('auth-fail',
                              f"failed sign-in attempt from {client_ip} "
                              f"(fail #{fails + 1})")
            if fails >= 5 and remaining > 0:
                blocked = Response('Too many attempts', status=429)
                # int() truncates a sub-second window to 0, which let
                # one extra guess through every round.
                blocked.headers['Retry-After'] = str(int(remaining) or 1)
                self._auth_fails[client_ip] = fails + 1
                self._auth_last[client_ip] = time.time()
                return respond(blocked)
            if len(self._auth_fails) > 1000:
                # trim oldest, never bulk-clear: a reset lets an attacker
                # clear their own backoff by spamming past the cap
                for k in list(self._auth_fails)[:len(self._auth_fails) - 500]:
                    self._auth_fails.pop(k, None)
                    self._auth_last.pop(k, None)
            self._auth_fails[client_ip] = fails + 1
            self._auth_last[client_ip] = time.time()
            return respond(Response('Unauthorized', status=401))
        self._auth_fails.pop(client_ip, None)
        self._auth_last.pop(client_ip, None)
        response = Response(status=204)
        # Secure when the scheme is https (ProxyFix maps
        # X-Forwarded-Proto), or when this very request carried a
        # validated exact-netloc https Origin (TLS-terminating proxy
        # without ProxyFix) — unvalidated Origins never set the flag.
        secure = self._cookie_secure(req)
        # 30-day Max-Age matching the server-side session expiry; a
        # browser-session cookie only forced token re-entry after every
        # browser restart (or was silently resurrected by session-restore)
        response.set_cookie(self.cookie_name, self._new_session(),
                            httponly=True,
                            samesite='Strict', secure=secure,
                            max_age=30 * 24 * 3600,
                            path=self.base_path or '/')
        return respond(response)

    def __call__(self, environ, start_response):
        # Base-path deployments work whether or not the reverse proxy
        # strips the prefix: if it reaches us unstripped, strip it here so
        # routing, /auth and the login page behave identically either way.
        # (Cookie Path stays scoped to base_path.) Exact segment match
        # only — /remdlfoo is not under /remdl.
        if self.base_path:
            _path = environ.get('PATH_INFO') or '/'
            if _path == self.base_path:
                environ = dict(environ, PATH_INFO='/', SCRIPT_NAME=self.base_path)
            elif _path.startswith(self.base_path + '/'):
                environ = dict(environ, PATH_INFO=_path[len(self.base_path):],
                               SCRIPT_NAME=self.base_path)
        req = Request(environ)

        def respond(response):
            return response(environ, secure_start)

        def secure_start(status, headers, exc_info=None):
            # pywebview's JS bridge (_createApi) evals its API bootstrap, so
            # the desktop window needs 'unsafe-eval'; real browsers (headless
            # mode) never do and stay strict. The desktop UA is pinned by
            # pywebview.start(user_agent=...) in Rems_Dl.py.
            # cycle 23: zero inline handlers remain, so no 'unsafe-inline'
            _script_src = "'self' " + self._login_script_hash
            # unsafe-eval only for the authenticated desktop session: the
            # User-Agent alone is client-controlled and proves nothing.
            _desktop_ok = 'RemsDlDesktopApp' in req.headers.get('User-Agent', '')
            _bearer = req.headers.get('Authorization', '')[7:] if req.headers.get('Authorization', '').startswith('Bearer ') else ''
            _authed = self._session_valid(req.cookies.get(self.cookie_name)) \
                or self._valid(_bearer, self.token)
            if _desktop_ok and _authed:
                _script_src += " 'unsafe-eval'"
            _present = {k.lower() for k, _ in headers}
            headers += [h for h in [('X-Content-Type-Options', 'nosniff'),
                        ('X-Frame-Options', 'DENY'), ('Referrer-Policy', 'no-referrer'),
                        ('Content-Security-Policy',
                         f"default-src 'self'; script-src {_script_src}; "
                         "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
                         "media-src 'self' blob:; font-src 'self' data:; connect-src 'self'; "
                         # blob: workers (Lanczos) need worker-src explicitly;
                         # without it they fall back to default-src and die
                         "worker-src 'self' blob:; "
                         "object-src 'none'; base-uri 'self'; frame-ancestors 'none'; form-action 'self'"),
                        ('Cross-Origin-Resource-Policy', 'same-origin')]
                        if h[0].lower() not in _present]
            # Cache policy by surface. Credentials and API state are never
            # stored; the app shell's code revalidates (ETag → 304 instead of
            # re-sending ~600KB of JS/CSS on every launch, which no-store
            # forced); images and fonts are content-stable and cache for a
            # week. Errors never get the long cache.
            _media = req.path.startswith(('/api/gallery/file/', '/api/gallery/thumb/', '/api/gallery/display/', '/api/gallery/preview/'))
            if req.path in ('/', '/auth', '/auth/logout') or (req.path.startswith('/api/') and not _media):
                headers = [(k, v) for k, v in headers if k.lower() != 'cache-control']
                headers.append(('Cache-Control', 'no-store'))
            elif _media:
                if status[:3] in ('403', '404'):
                    # media successes set their own caching; error bodies
                    # (bare strings from the routes) must not be cached
                    headers = [(k, v) for k, v in headers if k.lower() != 'cache-control']
                    headers.append(('Cache-Control', 'private, no-cache'))
            elif req.path.startswith(('/js/', '/css/', '/vendor/')) and not req.path.startswith('/vendor/fonts/'):
                headers = [(k, v) for k, v in headers if k.lower() != 'cache-control']
                headers.append(('Cache-Control', 'private, no-cache'))
            elif req.path.startswith(('/wallpaper/', '/user_wallpapers/', '/icons/', '/vendor/fonts/')):
                headers = [(k, v) for k, v in headers if k.lower() != 'cache-control']
                headers.append(('Cache-Control',
                                'private, max-age=604800' if status[:3] == '200'
                                else 'private, no-cache'))
            return start_response(status, headers, exc_info)

        try:
            host = urlsplit('//' + req.host).hostname
            if not host or not self._host_allowed(host):
                self._log_blocked('host',
                                  f"blocked request: Host header {req.host!r} is not in the allowed list "
                                  f"(REMS_ALLOWED_HOSTS={','.join(sorted(self.hosts)) or 'defaults only'})")
                return respond(Response('Untrusted host', status=403))
            origin = req.headers.get('Origin')
            if origin:
                # Loopback origins must match host AND port exactly: any
                # local process can bind any localhost port, so same-host
                # different-port is a different (untrusted) app. Non-loopback
                # origins keep hostname trust (TLS-terminating proxies that
                # publish on 443/8443 while the app listens elsewhere).
                o = urlsplit(origin)
                origin_netloc = (o.netloc or '').lower()
                origin_host = (o.hostname or '').lower()
                try:
                    import ipaddress as _ip
                    _loopback = _ip.ip_address(origin_host).is_loopback
                except ValueError:
                    _loopback = origin_host == 'localhost'
                # Origin must be a bare http(s) origin: no userinfo, no
                # path/query. Non-loopback hostname trust (proxy port
                # publishing) requires https — an http Origin on another
                # port is a different, downgraded origin, not the proxy.
                _bare = (o.scheme in ('http', 'https') and not o.username
                         and not o.password and o.path in ('', '/')
                         and not o.query and not o.fragment)
                _host_name = (urlsplit('//' + req.host).hostname or '').lower()
                _match = _bare and (
                    (origin_netloc == req.host.lower()
                     and not (req.scheme == 'https' and o.scheme == 'http'
                              and not _loopback))
                    or (not _loopback and o.scheme == 'https'
                        and origin_host == _host_name))
                if not _match:
                    self._log_blocked('origin',
                                      f"blocked request: Origin header {origin!r} does not match "
                                      f"Host {req.host!r}")
                    return respond(Response('Cross-origin requests are forbidden', status=403))
            if req.headers.get('Sec-Fetch-Site') == 'cross-site' and not (
                    req.method == 'GET'
                    and req.headers.get('Sec-Fetch-Mode') == 'navigate'
                    and req.headers.get('Sec-Fetch-Dest') == 'document'):
                # top-level navigation (link from chat/email) still reaches
                # the login page; subresource/fetch CSRF stays blocked
                self._log_blocked('sec-fetch',
                                  "blocked request: Sec-Fetch-Site: cross-site "
                                  f"(Origin={req.headers.get('Origin')!r}, "
                                  f"Referer={req.headers.get('Referer')!r})")
                return respond(Response('Cross-site requests are forbidden', status=403))
        except ValueError:
            return respond(Response('Invalid host', status=400))

        if req.path == '/auth' and req.method == 'POST':
            if (req.content_length or 0) > 4096:
                return respond(Response('Request too large', status=413))
            # Bound reads even if a non-browser client omits Content-Length.
            # (module-level json: a local import here shadows it for the
            # whole __call__, crashing the unauthenticated login page below)
            try:
                data = json.loads(req.stream.read(4097))
                candidate = data.get('token') if isinstance(data, dict) else None
            except (ValueError, TypeError):
                candidate = None
            client_ip = (req.remote_addr or 'unknown')[:64]
            with self._auth_lock:
                return self._auth_attempt(req, respond, candidate, client_ip)

        if req.path == '/auth/logout' and req.method == 'POST':
            _bearer = req.headers.get('Authorization', '')
            if not (self._session_valid(req.cookies.get(self.cookie_name))
                    or (_bearer.startswith('Bearer ')
                        and self._valid(_bearer[7:], self.token))):
                return respond(Response('Unauthorized', status=401))
            self._revoke_session(req.cookies.get(self.cookie_name))
            response = Response(status=204)
            response.set_cookie(self.cookie_name, '', httponly=True,
                                samesite='Strict',
                                secure=self._cookie_secure(req),
                                max_age=0, path=self.base_path or '/')
            return respond(response)

        authenticated = self._session_valid(req.cookies.get(self.cookie_name))
        authorization = req.headers.get('Authorization', '')
        if authorization.startswith('Bearer '):
            authenticated = authenticated or self._valid(authorization[7:], self.token)
        if not authenticated:
            # Loopback is NOT a credential: 127.0.0.1 is host-wide, so every
            # local account (and any same-host reverse proxy) shares it. The
            # desktop window authenticates with the token in its launch URL
            # (#rems-token=…), which the login page exchanges for the cookie.
            if req.path == '/' and req.method == 'GET':
                page = LOGIN_PAGE.replace('__REMS_BASE__', json.dumps(self.base_path))
                return respond(Response(page, content_type='text/html; charset=utf-8'))
            return respond(Response('Unauthorized', status=401))
        return self.application(environ, secure_start)
