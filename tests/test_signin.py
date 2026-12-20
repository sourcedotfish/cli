from threading import Thread
from wsgiref.simple_server import make_server
import json
import time

from flask import Flask
import pytest

from territory import signin
from territory.signin import Credentials, SignInRejected, config_file, login

from oauth_fake import ACCESS_TOKEN, AuthServer


@pytest.fixture
def auth_server(monkeypatch, tmp_path):
    '''The stand-in authorization server, where the command looks for it.'''
    app = Flask(__name__)
    server = AuthServer()
    server.add_routes(app)
    http = make_server('127.0.0.1', 0, app)
    Thread(target=http.serve_forever, daemon=True).start()
    server.location = f'http://127.0.0.1:{http.server_port}'
    monkeypatch.setenv('TERRITORY_UPLOAD_API', server.location)
    monkeypatch.setenv('TERRITORY_CLI_CREDENTIALS', str(tmp_path / 'credentials.json'))
    yield server
    http.shutdown()


def test_login_keeps_the_tokens_privately(tmp_path, monkeypatch, auth_server):
    monkeypatch.setattr(signin.webbrowser, 'open', auth_server.browser())

    creds = login('http://localhost:3000', timeout_s=10)

    assert creds.user_name == 'ada@example.com'
    path = tmp_path / 'credentials.json'
    assert path.stat().st_mode & 0o777 == 0o600
    saved = json.loads(path.read_text())
    assert saved['access_token'] == ACCESS_TOKEN
    assert saved['refresh_token'] == 'refresh-1'
    assert saved['issuer'] == auth_server.issuer
    asked, = auth_server.authorize_requests
    assert asked['client_id'] == 'territory-cli'
    assert asked['scope'] == 'repos code:upload code:read offline_access'
    assert asked['resource'] == auth_server.location
    assert asked['redirect_uri'].startswith('http://127.0.0.1:')


def test_login_takes_only_the_answer_to_its_own_request(tmp_path, monkeypatch, auth_server):
    monkeypatch.setattr(signin.webbrowser, 'open', auth_server.browser(state='guessed'))

    with pytest.raises(SystemExit, match='Not signed in'):
        login('http://localhost:3000', timeout_s=2)

    assert not (tmp_path / 'credentials.json').exists()


def test_login_says_when_the_user_refused(tmp_path, monkeypatch, auth_server):
    monkeypatch.setattr(signin.webbrowser, 'open', auth_server.browser(deny=True))

    with pytest.raises(SystemExit, match='access_denied'):
        login('http://localhost:3000', timeout_s=10)


def expired(tmp_path, auth_server, refresh_token='refresh-0'):
    auth_server.refresh_tokens.add(refresh_token)
    path = tmp_path / 'credentials.json'
    Credentials(issuer=auth_server.issuer, access_token='old', refresh_token=refresh_token,
                expires_at=time.time() - 1, path=path).save()
    return path


def test_an_expired_token_is_refreshed_and_the_refresh_token_replaced(tmp_path, auth_server):
    path = expired(tmp_path, auth_server)

    assert Credentials.load(path).token() == ACCESS_TOKEN

    saved = json.loads(path.read_text())
    assert saved['refresh_token'] == 'refresh-1'
    assert saved['expires_at'] > time.time()


def test_a_refresh_another_process_made_is_taken_over(tmp_path, auth_server):
    path = expired(tmp_path, auth_server)
    mine = Credentials.load(path)
    Credentials.load(path).token()      # the other process

    # what it would send is used up: it reads what the other one got instead
    assert mine.token() == ACCESS_TOKEN
    assert auth_server.issued == 1


def test_a_refused_refresh_signs_out(tmp_path, auth_server):
    path = expired(tmp_path, auth_server)
    auth_server.refresh_tokens.clear()

    with pytest.raises(SignInRejected):
        Credentials.load(path).token()

    assert not path.exists()


def test_a_sign_in_of_an_older_version_is_none(tmp_path):
    path = tmp_path / 'credentials.json'
    path.write_text(json.dumps({'id_token': 'x', 'refresh_token': 'y', 'api_key': 'z'}))
    assert Credentials.load(path) is None


def test_each_web_app_has_its_own_files(monkeypatch):
    default = config_file('credentials.json', signin.DEFAULT_APP_URL)
    dev = config_file('credentials.json', 'http://localhost:13660')
    assert default.name == 'credentials.json'
    assert dev.name == 'credentials-localhost-13660.json'
    assert config_file('upload_token', 'http://localhost:13660').name == 'upload_token-localhost-13660'
    assert dev.parent == default.parent
