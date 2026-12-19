'''Signing in to Territory the way the VS Code extension does.

The web app's `/plugin-auth` page asks the signed-in user for consent and then
POSTs an ID token, a refresh token and the web app's API key to a callback on
localhost. The ID token lives for an hour; the refresh token gets the next one.
They are kept in a private file, one per web app, so that a development
instance does not replace the sign-in to the real one.
'''
from __future__ import annotations

from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import quote, urlparse
import base64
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

# Firebase ID tokens live for an hour; refresh a little early.
TOKEN_LIFETIME_S = 55 * 60


def app_url() -> str:
    '''The web app to sign in through.'''
    url = os.environ.get('TERRITORY_APP_URL')
    if not url and os.environ.get('TERRITORY_AUTHORIZER'):
        scheme, netloc, *_ = urlparse(os.environ['TERRITORY_AUTHORIZER'])
        url = f'{scheme}://{netloc}'
    return (url or DEFAULT_APP_URL).rstrip('/')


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
        raise ValueError('malformed ID token')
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


@dataclass
class Credentials:
    id_token: str
    refresh_token: str
    api_key: str
    expires_at: float
    # where the tokens come from in development: the helper that refreshes them
    # does not run in the development environment
    auth_emulator: str | None = None
    path: Path | None = None

    @classmethod
    def load(cls, path: Path) -> Credentials | None:
        try:
            raw = json.loads(path.read_text())
            return cls(
                id_token=raw['id_token'],
                refresh_token=raw['refresh_token'],
                api_key=raw['api_key'],
                expires_at=raw.get('expires_at', 0.0),
                auth_emulator=raw.get('auth_emulator'),
                path=path)
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def save(self):
        write_private(self.path, json.dumps({
            'id_token': self.id_token,
            'refresh_token': self.refresh_token,
            'api_key': self.api_key,
            'expires_at': self.expires_at,
            'auth_emulator': self.auth_emulator,
        }))

    def token(self) -> str:
        '''A valid ID token, refreshed if the stored one has expired.'''
        if time.time() < self.expires_at:
            return self.id_token
        host = (f'http://{self.auth_emulator}/securetoken.googleapis.com'
                if self.auth_emulator else 'https://securetoken.googleapis.com')
        resp = requests.post(
            f'{host}/v1/token?key={quote(self.api_key)}',
            data={'grant_type': 'refresh_token', 'refresh_token': self.refresh_token},
            timeout=8)
        if 400 <= resp.status_code < 500:
            # revoked, or from an auth emulator restarted since
            if self.path is not None:
                self.path.unlink(missing_ok=True)
            raise SignInRejected()
        resp.raise_for_status()
        data = resp.json()
        self.id_token = data['id_token']
        self.refresh_token = data.get('refresh_token', self.refresh_token)
        self.expires_at = time.time() + TOKEN_LIFETIME_S
        self.save()
        return self.id_token

    @property
    def user_name(self) -> str:
        claims = jwt_claims(self.id_token)
        return claims.get('email') or claims.get('name') or claims.get('user_id') or 'unknown user'


def signed_in(app: str) -> Credentials | None:
    '''The stored sign-in to `app`, if there is one.'''
    return Credentials.load(credentials_path(app))


def login(app: str, timeout_s: float = 5 * 60) -> Credentials:
    '''Sign in through the browser; the user clicks Authorize in the web app.'''
    received: list[Credentials] = []
    done = threading.Event()
    # only a request that knows this path is taken, so that another page open
    # in the browser cannot plant its own account's tokens here
    nonce = secrets.token_urlsafe(24)
    path = credentials_path(app)

    class Handler(BaseHTTPRequestHandler):
        def _cors(self):
            self.send_header('Access-Control-Allow-Origin', '*')
            self.send_header('Access-Control-Allow-Methods', 'POST, OPTIONS')
            self.send_header('Access-Control-Allow-Headers', 'Content-Type')

        def do_OPTIONS(self):
            self.send_response(204)
            self._cors()
            self.end_headers()

        def do_POST(self):
            if self.path.strip('/') != nonce:
                self.send_response(404)
                self.end_headers()
                return
            try:
                data = json.loads(self.rfile.read(int(self.headers.get('Content-Length', 0))))
                creds = Credentials(
                    id_token=data['idToken'],
                    refresh_token=data['refreshToken'],
                    api_key=data['apiKey'],
                    expires_at=time.time() + TOKEN_LIFETIME_S,
                    auth_emulator=os.environ.get('FIREBASE_AUTH_EMULATOR_HOST'),
                    path=path)
                jwt_claims(creds.id_token)
            except (KeyError, ValueError, TypeError):
                self.send_response(400)
                self._cors()
                self.end_headers()
                return
            if not received:
                received.append(creds)
            self.send_response(200)
            self._cors()
            self.end_headers()
            self.wfile.write(b'OK')
            done.set()

        def log_message(self, *args):
            pass

    server = HTTPServer(('127.0.0.1', 0), Handler)
    callback = f'http://127.0.0.1:{server.server_port}/{nonce}'
    url = f'{app}/plugin-auth?callback={quote(callback, safe="")}'
    print('Sign in to Territory in your browser and click Authorize there.')
    print(f'If it does not open, open {url}')
    webbrowser.open(url)

    server.timeout = 0.2
    deadline = time.time() + timeout_s
    try:
        while not done.is_set() and time.time() < deadline:
            server.handle_request()
        # a page that posts twice (as a development build of the web app
        # does) is still answered
        deadline = time.time() + 1
        while time.time() < deadline:
            server.handle_request()
    finally:
        server.server_close()
    if not received:
        raise SystemExit('Not signed in: nothing was authorized in the browser.')
    creds, = received
    creds.save()
    print('Signed in as', creds.user_name)
    return creds
