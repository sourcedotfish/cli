import json

import pytest

from sourcefish import endpoints
from sourcefish.endpoints import (
    DEFAULT_API_URL, DEFAULT_APP_URL, api_url, app_url, mcp_url, read_endpoints, use_endpoints_of)


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    for name in ('SOURCEFISH_APP_URL', 'SOURCEFISH_UPLOAD_API', 'SOURCEFISH_MCP_URL'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(endpoints, '_from_file', {})


def write(root, content):
    path = root / '.sourcefish' / 'endpoints.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(content))
    return path


def test_the_nearest_file_is_used_and_the_environment_comes_first(tmp_path, monkeypatch):
    write(tmp_path, {'app': 'http://localhost:1'})
    path = write(tmp_path / 'repo', {'app': 'http://localhost:3000/', 'mcp': 'http://localhost:9060/mcp'})
    below = tmp_path / 'repo' / 'src'
    below.mkdir()

    assert use_endpoints_of(below) == path
    assert app_url() == 'http://localhost:3000'
    assert mcp_url() == 'http://localhost:9060/mcp'
    assert api_url() == DEFAULT_API_URL     # not in the file

    monkeypatch.setenv('SOURCEFISH_APP_URL', 'https://dev.example.com')
    assert app_url() == 'https://dev.example.com'


def test_a_directory_without_one_goes_back_to_the_defaults(tmp_path):
    write(tmp_path / 'repo', {'app': 'http://localhost:3000'})
    use_endpoints_of(tmp_path / 'repo')
    assert use_endpoints_of(tmp_path) is None
    assert app_url() == DEFAULT_APP_URL


@pytest.mark.parametrize('url', [
    'http://localhost:3001', 'http://127.0.0.1:9050/api', 'http://[::1]:3001', 'https://maps.source.fish'])
def test_local_and_sourcefish_hosts_are_accepted(tmp_path, url):
    assert read_endpoints(write(tmp_path, {'api': url})) == {'api': url}


@pytest.mark.parametrize('url', [
    'https://evil.example', 'http://maps.source.fish', 'https://evilsource.fish',
    'https://maps.source.fish.evil.example', 'http://localhost.evil.example',
    'http://localhost:1@evil.example', 'http://localhost\\@evil.example',
    'http://localhost:3001\n', 'http://localhost?@evil.example', '//localhost', '', 3001])
def test_other_hosts_are_refused(tmp_path, url):
    with pytest.raises(SystemExit, match='"api" cannot be'):
        read_endpoints(write(tmp_path, {'api': url}))


def test_an_emulator_is_a_local_host_and_port(tmp_path):
    read_endpoints(write(tmp_path, {'auth_emulator': '127.0.0.1:9099'}))
    for other in ('evil.example:9099', 'localhost'):
        with pytest.raises(SystemExit):
            read_endpoints(write(tmp_path, {'auth_emulator': other}))


def test_an_unknown_key_is_an_error(tmp_path):
    with pytest.raises(SystemExit, match='unknown key "maps"'):
        read_endpoints(write(tmp_path, {'maps': 'http://localhost:3001'}))
