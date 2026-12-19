from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from subprocess import check_call, check_output
from threading import Thread
import base64
import json
import os
import sys
import time

import pytest

import territory
from territory import claude_code
from territory.cli import main


# Stands in for Claude Code's CLI: records how it was called, and like the
# real one refuses to add a server that is already registered.
FAKE_CLAUDE = '''\
import json, os, sys
from pathlib import Path

state = Path(__file__).parent.parent
with (state / 'claude-calls').open('a') as log:
    log.write(json.dumps({'argv': sys.argv[1:], 'cwd': os.getcwd()}) + '\\n')

registered = state / 'registered'
if sys.argv[1:3] == ['mcp', 'add-json']:
    if registered.exists():
        print('MCP server territory already exists in local config')
        sys.exit(1)
    registered.touch()
    print('Added HTTP MCP server territory')
elif sys.argv[1:3] == ['mcp', 'remove']:
    registered.unlink(missing_ok=True)
'''

ABOUT = {'name': 'territory-mcp', 'version': '9.9.9', 'sign_in': 'bearer'}


def fake_token(**claims) -> str:
    '''An ID token as far as the CLI looks at one: it only reads the claims.'''
    part = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip('=')
    return f"{part({'alg': 'none'})}.{part(claims)}.sig"


TOKEN = fake_token(email='ada@example.com', user_id='ada')


class Setup:
    '''A project directory, a stand-in `claude`, a stand-in MCP service and a sign-in.'''

    def __init__(self, root: Path, service: HTTPServer):
        self.root = root
        self.service = service
        self.url = f'http://127.0.0.1:{service.server_port}/mcp'
        self.about = dict(ABOUT)    # what the service answers; not a dict: its raw body
        self.asked = []             # paths asked of the service
        self.project = root / 'project'
        self.project.mkdir()
        self.credentials = root / 'credentials.json'
        self.credentials.write_text(json.dumps({
            'id_token': TOKEN, 'refresh_token': 'r', 'api_key': 'k', 'expires_at': time.time() + 3600}))
        # how the registration runs the CLI: this one
        self.cli = f'{sys.executable} -m territory'
        claude = root / 'bin' / 'claude'
        claude.parent.mkdir()
        claude.write_text(f'#!{sys.executable}\n{FAKE_CLAUDE}')
        claude.chmod(0o755)

    def git(self, *args):
        check_call(['git', '-C', str(self.project), *args])

    def run(self, *args):
        main(['-C', str(self.project), 'setup-claude', *args])

    def headers(self, *args):
        '''What `mcp-headers` prints in the project.'''
        out = check_output(f'{self.cli} mcp-headers {" ".join(args)}', shell=True, cwd=self.project, text=True)
        return json.loads(out)

    @property
    def claude_calls(self):
        log = self.root / 'claude-calls'
        if not log.exists():
            return []
        return [json.loads(line) for line in log.read_text().splitlines()]

    @property
    def added(self):
        '''(scope, configuration) of the `claude mcp add-json` calls.'''
        return [(c['argv'][3], json.loads(c['argv'][5]))
                for c in self.claude_calls if c['argv'][:2] == ['mcp', 'add-json']]


@pytest.fixture
def setup(tmp_path, monkeypatch):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            setup.asked.append(self.path)
            about = setup.about
            body = (json.dumps(about) if isinstance(about, dict) else about).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    service = HTTPServer(('127.0.0.1', 0), Handler)
    Thread(target=service.serve_forever, daemon=True).start()
    setup = Setup(tmp_path, service)
    # The stand-in `claude` comes first on PATH; the service is found through
    # the environment, as a deployment other than the default would be.
    monkeypatch.setenv('PATH', f"{setup.root / 'bin'}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv('TERRITORY_MCP_URL', setup.url)
    monkeypatch.setenv('TERRITORY_CLI_CREDENTIALS', str(setup.credentials))
    monkeypatch.setenv('TERRITORY_CLI', setup.cli)
    # the command Claude Code runs imports this package, from where the tests do
    monkeypatch.setenv('PYTHONPATH', str(Path(territory.__file__).parents[1]))
    for name in ['TERRITORY_APP_URL', 'TERRITORY_AUTHORIZER']:
        monkeypatch.delenv(name, raising=False)
    yield setup
    service.shutdown()
    service.server_close()


def test_registers_the_service_with_the_command_for_headers(setup, capsys):
    setup.git('init', '-q')
    setup.git('remote', 'add', 'origin', 'git@github.com:example/project.git')

    setup.run()

    assert setup.asked == ['/']
    assert setup.added == [('local', {
        'type': 'http',
        'url': setup.url,
        'headers': {'X-Territory-CLI': setup.cli},
        'headersHelper': f'{setup.cli} mcp-headers',
    })]
    assert setup.claude_calls[0]['cwd'] == str(setup.project.resolve())
    out = capsys.readouterr().out
    assert f'MCP service: {setup.url} (territory-mcp 9.9.9)' in out
    assert 'Signed in as ada@example.com' in out
    assert 'Claude Code can now use Territory in this directory.' in out
    assert 'matches git@github.com:example/project.git' in out

    assert setup.headers() == {
        'Authorization': f'Bearer {TOKEN}',
        'X-Territory-Repo': 'git@github.com:example/project.git',
    }


def test_url_option_wins_over_the_environment(setup, monkeypatch):
    monkeypatch.setenv('TERRITORY_MCP_URL', 'http://127.0.0.1:9/mcp')

    setup.run('--url', setup.url)

    assert setup.added[0][1]['url'] == setup.url


def test_default_url_is_the_hosted_service(setup, monkeypatch):
    monkeypatch.delenv('TERRITORY_MCP_URL')
    asked = []
    monkeypatch.setattr(claude_code, 'check_service', lambda url: asked.append(url) or dict(ABOUT))

    setup.run()

    assert asked == ['https://mcp.source.fish/mcp']
    assert setup.added[0][1]['url'] == 'https://mcp.source.fish/mcp'


def test_the_cli_runs_through_uvx_by_default(setup, monkeypatch):
    monkeypatch.delenv('TERRITORY_CLI')
    monkeypatch.setattr(claude_code, 'try_helper', lambda helper, cwd: {})
    real_which = claude_code.which
    monkeypatch.setattr(claude_code, 'which', lambda name: '/bin/uvx' if name == 'uvx' else real_which(name))

    setup.run()

    config = setup.added[0][1]
    assert config['headers'] == {'X-Territory-CLI': 'uvx territory'}
    assert config['headersHelper'] == 'uvx territory mcp-headers'


def test_a_development_web_app_is_named_to_the_command(setup, monkeypatch):
    # the command runs where the development environment is not
    monkeypatch.setenv('TERRITORY_APP_URL', 'http://localhost:13660')

    setup.run()

    assert setup.added[0][1]['headersHelper'] == f'{setup.cli} mcp-headers --app http://localhost:13660'


def test_credentials_in_the_remote_url_are_not_sent(setup):
    setup.git('init', '-q')
    setup.git('remote', 'add', 'origin', 'https://someone:s3cret@github.com/example/project.git')

    setup.run()

    assert setup.headers()['X-Territory-Repo'] == 'https://github.com/example/project.git'
    assert 's3cret' not in json.dumps(setup.claude_calls)


def test_without_credentials():
    strip = claude_code.without_credentials
    assert strip('https://token@host.example/o/r.git') == 'https://host.example/o/r.git'
    assert strip('ssh://git@host.example:2222/o/r.git') == 'ssh://host.example:2222/o/r.git'
    assert strip('https://host.example/o/r@v2.git') == 'https://host.example/o/r@v2.git'
    assert strip('git@host.example:o/r.git') == 'git@host.example:o/r.git'
    assert strip('/srv/git/r.git') == '/srv/git/r.git'


def test_no_repository_outside_a_checkout_or_for_all_projects(setup, capsys):
    setup.run()                                 # the project directory is not a git repository
    assert 'X-Territory-Repo' not in setup.headers()
    assert 'not in Territory yet' in capsys.readouterr().out

    setup.git('init', '-q')
    setup.git('remote', 'add', 'origin', 'git@github.com:example/project.git')
    setup.run('--replace', '--scope', 'user')   # one registration for every project
    assert setup.added[1][0] == 'user'
    assert 'No repository is set' in capsys.readouterr().out


def test_repo_id_goes_to_the_command(setup):
    setup.git('init', '-q')
    setup.git('remote', 'add', 'origin', 'git@github.com:example/project.git')

    setup.run('--repo-id', 'my-repo', '--scope', 'user')

    assert setup.added[0][1]['headersHelper'] == f'{setup.cli} mcp-headers --repo my-repo'
    assert setup.headers('--repo', 'my-repo')['X-Territory-Repo'] == 'my-repo'


def test_bound_repository_is_sent_instead_of_the_origin(setup):
    setup.git('init', '-q')
    setup.git('remote', 'add', 'origin', 'git@github.com:example/project.git')
    (setup.project / '.territory').mkdir()
    (setup.project / '.territory/repo.json').write_text('{"id": "bound-id", "name": "project"}')
    (setup.project / 'sub').mkdir()

    assert setup.headers()['X-Territory-Repo'] == 'bound-id'
    # Claude Code started in a subdirectory
    out = check_output(f'{setup.cli} mcp-headers', shell=True, cwd=setup.project / 'sub', text=True)
    assert json.loads(out)['X-Territory-Repo'] == 'bound-id'


def test_signed_out_headers_carry_no_token(setup):
    setup.credentials.unlink()
    assert 'Authorization' not in setup.headers()


def test_existing_registration_is_kept_unless_replace_is_given(setup):
    setup.run()

    with pytest.raises(SystemExit) as exit:
        setup.run()
    assert '--replace' in str(exit.value)

    setup.run('--replace')
    assert [c['argv'][:2] for c in setup.claude_calls] == [
        ['mcp', 'add-json'],
        ['mcp', 'add-json'],
        ['mcp', 'remove'],
        ['mcp', 'add-json'],
    ]
    assert setup.claude_calls[2]['argv'] == ['mcp', 'remove', '--scope', 'local', 'territory']


def test_nothing_is_registered_when_the_service_does_not_answer(setup):
    setup.service.shutdown()
    setup.service.server_close()

    with pytest.raises(SystemExit) as exit:
        setup.run()

    assert f'Nothing answers at {setup.url}' in str(exit.value)
    assert setup.claude_calls == []


@pytest.mark.parametrize('about', [{'name': 'something-else'}, '<html>a web app</html>', '[]'])
def test_nothing_is_registered_when_something_else_answers(setup, about):
    setup.about = about

    with pytest.raises(SystemExit) as exit:
        setup.run()

    assert 'is not a Territory MCP service' in str(exit.value)
    assert setup.claude_calls == []


def test_nothing_is_registered_when_the_command_fails(setup, monkeypatch):
    monkeypatch.setenv('TERRITORY_CLI', 'false')

    with pytest.raises(SystemExit) as exit:
        setup.run()

    assert 'Claude Code is to run `false mcp-headers` when it connects' in str(exit.value)
    assert setup.claude_calls == []


def test_claude_not_installed(setup, monkeypatch):
    real_which = claude_code.which
    monkeypatch.setattr(claude_code, 'which', lambda name: None if name == 'claude' else real_which(name))

    with pytest.raises(SystemExit) as exit:
        setup.run('--repo-id', 'my-repo')

    message = str(exit.value)
    assert 'claude.com/claude-code' in message
    assert json.loads(message[message.index('{'):]) == {'mcpServers': {'territory': {
        'type': 'http',
        'url': setup.url,
        'headers': {'X-Territory-CLI': setup.cli},
        'headersHelper': f'{setup.cli} mcp-headers --repo my-repo',
    }}}
