from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from urllib.parse import parse_qs, urlparse
import json
import time

import pytest
import requests

from territory import signin
from territory.signin import Credentials, SignInRejected, config_file, login

from test_claude_code import fake_token


TOKEN = fake_token(email='ada@example.com', user_id='ada')


def authorize_in_thread(body=None, path=None):
    '''Stands in for the browser: the web app POSTs the tokens to the callback.'''
    def open_browser(url):
        callback = parse_qs(urlparse(url).query)['callback'][0]
        target = callback if path is None else callback.rsplit('/', 1)[0] + path
        payload = body or {'idToken': TOKEN, 'refreshToken': 'refresh-1', 'apiKey': 'key'}
        Thread(target=lambda: requests.post(target, json=payload, timeout=10), daemon=True).start()
        return True
    return open_browser


def test_login_keeps_the_tokens_privately(tmp_path, monkeypatch):
    creds_path = tmp_path / 'credentials.json'
    monkeypatch.setenv('TERRITORY_CLI_CREDENTIALS', str(creds_path))
    monkeypatch.setenv('FIREBASE_AUTH_EMULATOR_HOST', '127.0.0.1:9099')
    monkeypatch.setattr(signin.webbrowser, 'open', authorize_in_thread())

    creds = login('http://localhost:3000', timeout_s=10)

    assert creds.user_name == 'ada@example.com'
    assert creds_path.stat().st_mode & 0o777 == 0o600
    saved = json.loads(creds_path.read_text())
    assert saved['id_token'] == TOKEN
    assert saved['refresh_token'] == 'refresh-1'
    # the command that refreshes it later does not run in this environment
    assert saved['auth_emulator'] == '127.0.0.1:9099'


def test_login_takes_tokens_only_at_its_own_callback(tmp_path, monkeypatch):
    monkeypatch.setenv('TERRITORY_CLI_CREDENTIALS', str(tmp_path / 'credentials.json'))
    monkeypatch.setattr(signin.webbrowser, 'open', authorize_in_thread(path='/guessed'))

    with pytest.raises(SystemExit, match='Not signed in'):
        login('http://localhost:3000', timeout_s=2)

    assert not (tmp_path / 'credentials.json').exists()


@pytest.fixture
def securetoken():
    '''A stand-in for the token service: answers refreshes with `answer`.'''
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get('Content-Length', 0)))
            server.asked.append(self.path)
            status, body = server.answer
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = HTTPServer(('127.0.0.1', 0), Handler)
    server.asked = []
    server.answer = (200, {'id_token': fake_token(email='ada@example.com', n=2), 'refresh_token': 'refresh-2'})
    Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()


def expired(tmp_path, securetoken):
    path = tmp_path / 'credentials.json'
    creds = Credentials(TOKEN, 'refresh-1', 'key', time.time() - 1,
                        auth_emulator=f'127.0.0.1:{securetoken.server_port}', path=path)
    creds.save()
    return path


def test_an_expired_token_is_refreshed_where_it_came_from(tmp_path, securetoken):
    path = expired(tmp_path, securetoken)

    token = Credentials.load(path).token()

    assert token == fake_token(email='ada@example.com', n=2)
    assert securetoken.asked == ['/securetoken.googleapis.com/v1/token?key=key']
    saved = json.loads(path.read_text())
    assert saved['refresh_token'] == 'refresh-2'
    assert saved['expires_at'] > time.time()


def test_a_refused_refresh_signs_out(tmp_path, securetoken):
    path = expired(tmp_path, securetoken)
    securetoken.answer = (400, {'error': {'message': 'TOKEN_EXPIRED'}})

    with pytest.raises(SignInRejected):
        Credentials.load(path).token()

    assert not path.exists()


def test_each_web_app_has_its_own_files(monkeypatch):
    default = config_file('credentials.json', signin.DEFAULT_APP_URL)
    dev = config_file('credentials.json', 'http://localhost:13660')
    assert default.name == 'credentials.json'
    assert dev.name == 'credentials-localhost-13660.json'
    assert config_file('upload_token', 'http://localhost:13660').name == 'upload_token-localhost-13660'
    assert dev.parent == default.parent
