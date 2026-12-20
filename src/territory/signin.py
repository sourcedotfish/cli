'''Signing in to Territory with OAuth.

The command is the client `territory-cli` of Territory's OAuth authorization
server: it opens the server's authorization page in the browser, where the
user confirms in the web app, and gets the code back on a loopback redirect,
with PKCE (RFC 8252). The access token lives for an hour; the refresh token,
replaced each time it is used, gets the next one. They are kept in a private
file, one per web app, so that a development instance does not replace the
sign-in to the real one.
'''
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse, urlsplit
import base64
import hashlib
import json
import os
import re
import secrets
import tempfile
import threading
import time
import webbrowser

import requests
from platformdirs import user_config_path


DEFAULT_APP_URL = 'https://app.source.fish'
DEFAULT_API_URL = 'https://maps.source.fish'

CLIENT_ID = 'territory-cli'
SCOPE = 'repos code:upload code:read offline_access'


def app_url() -> str:
    '''The web app to sign in through.'''
    url = os.environ.get('TERRITORY_APP_URL')
    if not url and os.environ.get('TERRITORY_AUTHORIZER'):
        scheme, netloc, *_ = urlparse(os.environ['TERRITORY_AUTHORIZER'])
        url = f'{scheme}://{netloc}'
    return (url or DEFAULT_APP_URL).rstrip('/')


def api_url() -> str:
    '''The Territory API, which is also where its authorization server is.'''
    return os.environ.get('TERRITORY_UPLOAD_API', DEFAULT_API_URL).rstrip('/')


def issuer() -> str:
    return os.environ.get('TERRITORY_OAUTH_ISSUER') or f'{api_url()}/oauth'


def server_metadata(issuer: str) -> dict:
    '''The authorization server's endpoints (RFC 8414).'''
    url = urlsplit(issuer)
    response = requests.get(
        f'{url.scheme}://{url.netloc}/.well-known/oauth-authorization-server{url.path}', timeout=10)
    response.raise_for_status()
    return response.json()


def config_file(name: str, app: str) -> Path:
    '''A file of the user's configuration, kept apart for each web app but the default one.'''
    if app != DEFAULT_APP_URL:
        stem, dot, ext = name.partition('.')
        name = f"{stem}-{re.sub(r'[^A-Za-z0-9]+', '-', urlparse(app).netloc).strip('-')}{dot}{ext}"
    return user_config_path('Territory') / name


def credentials_path(app: str) -> Path:
    return Path(os.environ.get('TERRITORY_CLI_CREDENTIALS') or config_file('credentials.json', app))


def jwt_claims(token: str) -> dict:
    '''The (unverified) claims of a JWT. The services verify it; we only read it.'''
    parts = token.split('.')
    if len(parts) != 3:
        raise ValueError('malformed token')
    payload = parts[1] + '=' * (-len(parts[1]) % 4)
    return json.loads(base64.urlsafe_b64decode(payload))


class SignInRejected(Exception):
    '''The refresh token is no longer accepted: the user has to sign in again.'''


def write_private(path: Path, text: str):
    '''Replace the file at once, readable by the user only: several processes may refresh it.'''
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f'.{path.name}.')
    try:
        with os.fdopen(fd, 'w') as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


@contextmanager
def _locked(path: Path | None):
    '''Holds a lock next to `path` against other processes of this user.'''
    if path is None or os.name == 'nt':
        yield
        return
    import fcntl
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_name(f'.{path.name}.lock'), 'w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


@dataclass
class Credentials:
    issuer: str
    access_token: str
    refresh_token: str | None
    expires_at: float
    path: Path | None = None

    @classmethod
    def load(cls, path: Path) -> Credentials | None:
        '''The sign-in kept at `path`; None for none, or for one of an older version.'''
        try:
            raw = json.loads(path.read_text())
            return cls(
                issuer=raw['issuer'],
                access_token=raw['access_token'],
                refresh_token=raw.get('refresh_token'),
                expires_at=raw.get('expires_at', 0.0),
                path=path)
        except (OSError, ValueError, KeyError, TypeError):
            return None

    @classmethod
    def from_response(cls, issuer: str, data: dict, path: Path | None, refresh_token=None):
        return cls(
            issuer=issuer,
            access_token=data['access_token'],
            refresh_token=data.get('refresh_token', refresh_token),
            expires_at=time.time() + int(data.get('expires_in', 3600)),
            path=path)

    def save(self):
        write_private(self.path, json.dumps({
            'issuer': self.issuer,
            'access_token': self.access_token,
            'refresh_token': self.refresh_token,
            'expires_at': self.expires_at,
        }))

    def token(self) -> str:
        '''A valid access token, refreshed if the stored one has expired.'''
        if time.time() < self.expires_at - 60:
            return self.access_token
        # A refresh token works once, and the server ends the sign-in when one
        # comes back: one process refreshes, and the others take its result.
        with _locked(self.path):
            kept = Credentials.load(self.path) if self.path else None
            if kept is not None and kept.refresh_token != self.refresh_token:
                self.access_token, self.refresh_token, self.expires_at = (
                    kept.access_token, kept.refresh_token, kept.expires_at)
                if time.time() < self.expires_at - 60:
                    return self.access_token
            if not self.refresh_token:
                raise SignInRejected()
            resp = requests.post(server_metadata(self.issuer)['token_endpoint'], data={
                'grant_type': 'refresh_token',
                'refresh_token': self.refresh_token,
                'client_id': CLIENT_ID,
            }, timeout=10)
            if 400 <= resp.status_code < 500:
                # revoked or expired
                if self.path is not None:
                    self.path.unlink(missing_ok=True)
                raise SignInRejected()
            resp.raise_for_status()
            fresh = Credentials.from_response(self.issuer, resp.json(), self.path, self.refresh_token)
            self.access_token, self.refresh_token, self.expires_at = (
                fresh.access_token, fresh.refresh_token, fresh.expires_at)
            if self.path is not None:
                self.save()
            return self.access_token

    def revoke(self):
        '''Tell the authorization server to forget this sign-in; it may already have.'''
        if not self.refresh_token:
            return
        try:
            endpoint = server_metadata(self.issuer).get('revocation_endpoint')
            if endpoint:
                requests.post(endpoint, data={
                    'token': self.refresh_token,
                    'token_type_hint': 'refresh_token',
                    'client_id': CLIENT_ID,
                }, timeout=10)
        except requests.RequestException:
            pass

    @property
    def user_name(self) -> str:
        claims = jwt_claims(self.access_token)
        return claims.get('email') or claims.get('name') or claims.get('sub') or 'unknown user'


def signed_in(app: str) -> Credentials | None:
    '''The stored sign-in to `app`, if there is one.'''
    return Credentials.load(credentials_path(app))


PAGE = '''<!DOCTYPE html><html><head><meta charset="utf-8"><title>Territory</title></head>
<body style="font-family: sans-serif; text-align: center; margin-top: 20vh">
<p>{}</p></body></html>'''


def login(app: str, timeout_s: float = 5 * 60) -> Credentials:
    '''Sign in through the browser; the user clicks Authorize in the web app.'''
    the_issuer = issuer()
    try:
        metadata = server_metadata(the_issuer)
    except requests.RequestException as e:
        raise SystemExit(f'Could not reach Territory to sign in ({the_issuer}): {e}')
    verifier = secrets.token_urlsafe(64)
    state = secrets.token_urlsafe(24)
    received: dict = {}
    done = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            url = urlparse(self.path)
            query = {k: v[0] for k, v in parse_qs(url.query).items()}
            # a request without this sign-in's state is not its answer
            if url.path != '/callback' or query.get('state') != state:
                self.send_response(404)
                self.end_headers()
                return
            if not received:
                received.update(query)
            ok = 'code' in query
            self.send_response(200 if ok else 400)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.end_headers()
            self.wfile.write(PAGE.format(
                'Signed in to Territory. You can close this tab.' if ok
                else 'Not signed in. You can close this tab.').encode())
            done.set()

        def log_message(self, *args):
            pass

    server = HTTPServer(('127.0.0.1', 0), Handler)
    redirect_uri = f'http://127.0.0.1:{server.server_port}/callback'
    url = metadata['authorization_endpoint'] + '?' + urlencode({
        'client_id': CLIENT_ID,
        'response_type': 'code',
        'redirect_uri': redirect_uri,
        'scope': SCOPE,
        'state': state,
        'code_challenge': base64.urlsafe_b64encode(
            hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode(),
        'code_challenge_method': 'S256',
        'resource': api_url(),
    })
    print('Sign in to Territory in your browser and click Authorize there.')
    print(f'If it does not open, open {url}')
    webbrowser.open(url)

    server.timeout = 0.2
    deadline = time.time() + timeout_s
    try:
        while not done.is_set() and time.time() < deadline:
            server.handle_request()
    finally:
        server.server_close()
    if 'code' not in received:
        reason = received.get('error_description') or received.get('error') or 'nothing was authorized in the browser'
        raise SystemExit(f'Not signed in: {reason}.')
    if received.get('iss', metadata['issuer']) != metadata['issuer']:
        raise SystemExit('Not signed in: the answer came from another authorization server.')

    resp = requests.post(metadata['token_endpoint'], data={
        'grant_type': 'authorization_code',
        'code': received['code'],
        'redirect_uri': redirect_uri,
        'client_id': CLIENT_ID,
        'code_verifier': verifier,
    }, timeout=10)
    if not resp.ok:
        raise SystemExit(f'Not signed in: {resp.text.strip()[:300]}')
    creds = Credentials.from_response(the_issuer, resp.json(), credentials_path(app))
    creds.save()
    print('Signed in as', creds.user_name)
    return creds
