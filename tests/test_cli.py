from io import BytesIO
from pathlib import Path
from subprocess import check_call, check_output
from threading import Thread
from types import SimpleNamespace
from unittest.mock import ANY
from wsgiref.simple_server import make_server
import json
import tarfile
import time

from flask import Flask, request
import pytest

from sourcefish.api_client import ApiError, InsufficientScope, InvalidToken, list_repos
from sourcefish.cli import main
from sourcefish.signin import Credentials
from sourcefish_testlib import init_repo
from oauth_fake import ACCESS_TOKEN, AuthServer



TEST_REPO_EXPECTED_FILES = {
    'c': [
        '.sourcefish/file_listing',
        'shared.h',
        'mod1.c',
        'compile_commands.json',
        'Makefile',
        'dir',
        'dir/mod2.c',
    ],
    'go': [
        '.sourcefish/file_listing',
        'go.mod',
        'main.go',
        '.sourcefish/uim',
        '.sourcefish/uim/nodes.uim',
        '.sourcefish/uim/search.uim',
    ],
    'python': [
        '.sourcefish/file_listing',
        'example.py',
        '.sourcefish/uim',
        '.sourcefish/uim/nodes.uim',
        '.sourcefish/uim/search.uim',
    ],
}

BUILD_REQUESTS = {
    'c': {
        'repo_id': 'test_repo_id',
        'branch': 'main',
        'len': ANY,
        'meta': {
            'commit': ANY,
            'commit_message': 'initial commit\n\n',
            'repo_root': ANY,
            'compile_commands_dir': ANY,
            'index_system': False,
            'lang': 'c',
        },
    },
    'go': {
        'repo_id': 'test_repo_id',
        'branch': 'main',
        'len': ANY,
        'meta': {
            'commit': ANY,
            'commit_message': 'initial commit\n\n',
            'repo_root': ANY,
            'index_system': False,
            'lang': 'go',
        },
    },
    'python': {
        'repo_id': 'test_repo_id',
        'branch': 'main',
        'len': ANY,
        'meta': {
            'commit': ANY,
            'commit_message': 'initial commit\n\n',
            'repo_root': ANY,
            'index_system': False,
            'lang': 'python',
        },
    },
}


@pytest.mark.parametrize('lang', ['c', 'go', 'python'])
def test_upload(mock_authserver, monkeypatch, tmp_path, lang):
    # the first upload signs in
    monkeypatch.setenv('SOURCEFISH_APP_URL', mock_authserver.location)
    monkeypatch.setenv('SOURCEFISH_CLI_CREDENTIALS', str(tmp_path / 'credentials.json'))
    monkeypatch.setattr('webbrowser.open', mock_authserver.auth.browser())
    monkeypatch.setenv('SOURCEFISH_UPLOAD_API', mock_authserver.location)
    repo_path = tmp_path / 'repo'
    init_repo(repo_path, lang=lang)

    mock_authserver.expected_build_request = BUILD_REQUESTS[lang]

    main([
        '-C', str(repo_path),
        'index',
        '--repo-id', 'test_repo_id',
        '-l', lang
    ])

    assert mock_authserver.upload_intent_created is True
    assert json.loads((tmp_path / 'credentials.json').read_text())['access_token'] == ACCESS_TOKEN

    upload, = mock_authserver.uploaded
    assert len(upload) > 0

    with tarfile.open(fileobj=BytesIO(upload), mode='r:gz') as tf:
        assert sorted(tf.getnames()) == sorted([
            str(repo_path / f).lstrip('/')
            for f in TEST_REPO_EXPECTED_FILES[lang]
        ] + [
            str(p).lstrip('/')
            for p in list(repo_path.parents) + [repo_path]
        ])


def test_upload_pull_request(mock_authserver, monkeypatch, tmp_path):
    monkeypatch.setenv('SOURCEFISH_UPLOAD_API', mock_authserver.location)
    repo_path = tmp_path / 'repo'
    init_repo(repo_path, lang='python')
    # as a CI checkout of a pull request leaves it: no branch to name
    check_call(['git', '-C', repo_path, 'checkout', '--detach'])
    (tmp_path / 'access_token').write_text('testtoken')

    mock_authserver.expected_build_request = {
        **BUILD_REQUESTS['python'],
        'branch': 'pr-12',
        'base_branch': 'main',
    }

    main([
        '-C', str(repo_path),
        'upload',   # the old name of index
        '--token-path', str(tmp_path / 'access_token'),
        '--repo-id', 'test_repo_id',
        '-l', 'python',
        '--pr', 'pr-12',
        '--base', 'main',
    ])

    assert mock_authserver.upload_intent_created is True
    assert len(mock_authserver.uploaded) == 1


PULL_REQUEST_EVENT = {
    'action': 'opened',
    'number': 12,
    'pull_request': {
        'number': 12,
        'title': 'Serve faster',
        'user': {'login': 'octocat', 'id': 1},
        'body': 'Caches the **routes**.\r\n\r\nFixes #7 — naïvely',
        'html_url': 'https://github.com/o/r/pull/12',
        'base': {'ref': 'main'},
    },
}


@pytest.mark.parametrize('event_name,event,expected', [
    ('pull_request', PULL_REQUEST_EVENT, {
        'number': 12,
        'title': 'Serve faster',
        'author': 'octocat',
        'description': 'Caches the **routes**.\r\n\r\nFixes #7 — naïvely',
        'url': 'https://github.com/o/r/pull/12',
    }),
    # no description, and the author's account deleted
    ('pull_request', {'pull_request': {'number': 12, 'title': 'Serve faster', 'user': None, 'body': None}},
     {'number': 12, 'title': 'Serve faster'}),
    ('push', {'ref': 'refs/heads/main'}, None),
    ('pull_request', None, None),
])
def test_pull_request_details_from_github(
        mock_authserver, monkeypatch, tmp_path, event_name, event, expected):
    monkeypatch.setenv('SOURCEFISH_UPLOAD_API', mock_authserver.location)
    monkeypatch.setenv('SOURCEFISH_TOKEN', 'testtoken')
    monkeypatch.setenv('GITHUB_EVENT_NAME', event_name)
    monkeypatch.setenv('GITHUB_EVENT_PATH', str(tmp_path / 'event.json'))
    if event is not None:
        (tmp_path / 'event.json').write_text(json.dumps(event, ensure_ascii=False), encoding='utf-8')
    repo_path = tmp_path / 'repo'
    init_repo(repo_path, lang='python')

    request = BUILD_REQUESTS['python']
    mock_authserver.expected_build_request = {
        **request,
        'branch': 'pr-12',
        'base_branch': 'main',
        'meta': {**request['meta'], **({'pull_request': expected} if expected else {})},
    }

    main(['-C', str(repo_path), 'index', '--repo-id', 'test_repo_id', '-l', 'python',
          '--pr', 'pr-12', '--base', 'main'])

    assert len(mock_authserver.uploaded) == 1


@pytest.mark.parametrize('event_name,sha,args,branch', [
    ('pull_request', 'a' * 40, ['--pr', 'pr-12', '--base', 'main'], {'branch': 'pr-12', 'base_branch': 'main'}),
    ('push', 'b' * 40, [], {}),
])
def test_commit_to_report_the_status_on(
        mock_authserver, monkeypatch, tmp_path, event_name, sha, args, branch):
    tokens = Flask('tokens')

    @tokens.get('/token')
    def token():
        assert request.headers['Authorization'] == 'Bearer runner'
        assert request.args.to_dict() == {'v': '1', 'audience': 'https://source.fish'}
        return {'value': 'signed'}

    server = make_server('127.0.0.1', 0, tokens)
    Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv('ACTIONS_ID_TOKEN_REQUEST_URL', f'http://127.0.0.1:{server.server_port}/token?v=1')
    monkeypatch.setenv('ACTIONS_ID_TOKEN_REQUEST_TOKEN', 'runner')
    monkeypatch.setenv('GITHUB_EVENT_NAME', event_name)
    monkeypatch.setenv('GITHUB_SHA', 'b' * 40)
    monkeypatch.setenv('GITHUB_EVENT_PATH', str(tmp_path / 'event.json'))
    (tmp_path / 'event.json').write_text(json.dumps({'pull_request': {'head': {'sha': 'a' * 40}}}))
    monkeypatch.setenv('SOURCEFISH_UPLOAD_API', mock_authserver.location)
    monkeypatch.setenv('SOURCEFISH_TOKEN', 'testtoken')
    repo_path = tmp_path / 'repo'
    init_repo(repo_path, lang='python')
    mock_authserver.expected_build_request = {
        **BUILD_REQUESTS['python'], **branch, 'github': {'id_token': 'signed', 'sha': sha}}

    main(['-C', str(repo_path), 'index', '--repo-id', 'test_repo_id', '-l', 'python', *args])

    server.shutdown()
    assert len(mock_authserver.uploaded) == 1


WAITING = {'state': 'waiting', 'status': 'Waiting for a builder'}
INDEXING = {'state': 'running', 'status': 'Indexing'}


@pytest.fixture
def index_once(mock_authserver, monkeypatch, tmp_path):
    monkeypatch.setenv('SOURCEFISH_UPLOAD_API', mock_authserver.location)
    monkeypatch.setenv('SOURCEFISH_APP_URL', 'https://app')
    monkeypatch.setenv('SOURCEFISH_TOKEN', 'testtoken')
    monkeypatch.setattr('sourcefish.waiting.POLL_INTERVAL_S', 0)
    init_repo(tmp_path / 'repo', lang='python')
    mock_authserver.expected_build_request = BUILD_REQUESTS['python']

    def run(*args):
        main(['-C', str(tmp_path / 'repo'), 'index', '--repo-id', 'test_repo_id', '-l', 'python', *args])
    return run


def test_index_waits_for_the_build(mock_authserver, index_once, capsys, monkeypatch, tmp_path):
    monkeypatch.setenv('GITHUB_STEP_SUMMARY', str(tmp_path / 'summary'))
    mock_authserver.build_states = [
        WAITING, 404, INDEXING, 500, 401, INDEXING, {'state': 'ready', 'status': 'Ready'}]
    index_once()
    out = capsys.readouterr().out
    assert mock_authserver.build_states == []
    assert out.count('  Waiting for a builder\n') == out.count('  Indexing\n') == 1
    assert out.endswith('Indexed: <https://app/maps/local/r1/pr%2F1/b1>\n')
    assert (tmp_path / 'summary').read_text() == (
        '**SourceFish:** The code is indexed. [Open the map](https://app/maps/local/r1/pr%2F1/b1)\n')


def test_index_fails_with_the_build(mock_authserver, index_once):
    mock_authserver.build_states = [INDEXING, {'state': 'failed', 'status': 'Indexing error'}]
    with pytest.raises(SystemExit, match=r'Indexing failed: Indexing error. See <https://app/jobs\?build=b1>.'):
        index_once()


def test_index_gives_up_on_a_silent_api(mock_authserver, index_once, monkeypatch):
    monkeypatch.setattr('sourcefish.waiting.MAX_SILENCE_S', 0)
    mock_authserver.build_states = [INDEXING, 404]
    with pytest.raises(SystemExit, match='Gave up waiting'):
        index_once()


def test_index_nowait(mock_authserver, index_once, capsys):
    mock_authserver.build_states = [INDEXING]
    index_once('--nowait')
    assert mock_authserver.build_states == [INDEXING]
    assert 'Indexing will begin shortly' in capsys.readouterr().out


def test_upload_token_from_env(mock_authserver, monkeypatch, tmp_path):
    monkeypatch.setenv('SOURCEFISH_UPLOAD_API', mock_authserver.location)
    monkeypatch.setenv('SOURCEFISH_TOKEN', 'testtoken\n')
    repo_path = tmp_path / 'repo'
    init_repo(repo_path, lang='python')

    mock_authserver.expected_build_request = BUILD_REQUESTS['python']

    main(['-C', str(repo_path), 'index', '--repo-id', 'test_repo_id', '-l', 'python'])

    assert len(mock_authserver.uploaded) == 1


@pytest.mark.parametrize('args', [
    ['--repo-id', 'test_repo_id', '--pr', 'pr-12'],
    ['--repo-id', 'test_repo_id', '--base', 'main'],
    ['--tarball-only', '--pr', 'pr-12', '--base', 'main'],
])
def test_pull_request_arguments(tmp_path, capsys, args):
    with pytest.raises(SystemExit):
        main(['-C', str(tmp_path), 'index', '-l', 'python', *args])

    assert '--pr' in capsys.readouterr().err
    assert not (tmp_path / 'sourcefish_upload.tar.gz').exists()


def test_upload_named_branch(mock_authserver, monkeypatch, tmp_path):
    monkeypatch.setenv('SOURCEFISH_UPLOAD_API', mock_authserver.location)
    repo_path = tmp_path / 'repo'
    init_repo(repo_path, lang='python')
    check_call(['git', '-C', repo_path, 'checkout', '--detach'])
    (tmp_path / 'access_token').write_text('testtoken')

    mock_authserver.expected_build_request = {
        **BUILD_REQUESTS['python'],
        'branch': 'release-1',
    }

    main([
        '-C', str(repo_path),
        'index',
        '--token-path', str(tmp_path / 'access_token'),
        '--repo-id', 'test_repo_id',
        '-l', 'python',
        '--branch', 'release-1',
    ])

    assert len(mock_authserver.uploaded) == 1


def test_detached_head_needs_a_branch(mock_authserver, monkeypatch, tmp_path, capsys):
    monkeypatch.setenv('SOURCEFISH_UPLOAD_API', mock_authserver.location)
    repo_path = tmp_path / 'repo'
    init_repo(repo_path, lang='python')
    check_call(['git', '-C', repo_path, 'checkout', '--detach'])
    (tmp_path / 'access_token').write_text('testtoken')

    with pytest.raises(SystemExit):
        main([
            '-C', str(repo_path),
            'index',
            '--token-path', str(tmp_path / 'access_token'),
            '--repo-id', 'test_repo_id',
            '-l', 'python',
        ])

    assert '--branch' in capsys.readouterr().err
    assert not mock_authserver.uploaded


@pytest.mark.parametrize('args', [
    ['--repo-id', 'test_repo_id', '--branch', 'b', '--pr', 'pr-12', '--base', 'main'],
    ['--tarball-only', '--branch', 'b'],
])
def test_branch_arguments(tmp_path, capsys, args):
    with pytest.raises(SystemExit):
        main(['-C', str(tmp_path), 'index', '-l', 'python', *args])

    assert '--branch' in capsys.readouterr().err


def tarball_names(tarball_path, root):
    with tarfile.open(tarball_path, 'r:gz') as tf:
        return {n.removeprefix(str(root).lstrip('/') + '/') for n in tf.getnames()}


def tarball_listing(tarball_path, root):
    with tarfile.open(tarball_path, 'r:gz') as tf:
        name = str(root / '.sourcefish/file_listing').lstrip('/')
        return tf.extractfile(name).read().decode().splitlines()


def test_listing_is_of_the_whole_repository(tmp_path):
    repo_path = tmp_path / 'repo'
    init_repo(repo_path, lang='python')
    (repo_path / 'sub').mkdir()
    (repo_path / 'sub/inner.py').write_text('x = 1\n')
    (repo_path / 'ünï.py').write_text('y = 2\n')
    check_call(['git', '-C', repo_path, 'add', '.'])
    check_call(['git', '-C', repo_path, 'commit', '-qm', 'more'])
    root = repo_path.resolve()

    main(['-C', str(repo_path / 'sub'), 'index', '--tarball-only', '-l', 'python'])

    tarball = root / 'sourcefish_upload.tar.gz'
    assert tarball_listing(tarball, root) == ['example.py', 'sub/inner.py', 'ünï.py']
    assert {'example.py', 'sub/inner.py', 'ünï.py'} <= tarball_names(tarball, root)


def test_c_database_found_below(tmp_path):
    repo_path = tmp_path / 'repo'
    init_repo(repo_path, lang='c')
    root = repo_path.resolve()
    # the database of a build directory, not where the command runs
    (root / 'build').mkdir()
    (root / 'compile_commands.json').rename(root / 'build/compile_commands.json')

    main(['-C', str(repo_path), 'index', '--tarball-only', '-l', 'c'])

    names = tarball_names(root / 'sourcefish_upload.tar.gz', root)
    assert {'build/compile_commands.json', 'Makefile', 'mod1.c', 'dir/mod2.c', 'shared.h'} <= names
    assert 'compile_commands.json' not in names


def test_committed_c_database_is_sent_rewritten(tmp_path):
    repo_path = tmp_path / 'repo'
    init_repo(repo_path, lang='c')
    check_call(['git', '-C', repo_path, 'add', 'compile_commands.json'])
    check_call(['git', '-C', repo_path, 'commit', '-qm', 'database'])
    root = repo_path.resolve()

    main(['-C', str(repo_path), 'index', '--tarball-only', '-l', 'c'])

    with tarfile.open(root / 'sourcefish_upload.tar.gz', 'r:gz') as tf:
        name = str(root / 'compile_commands.json').lstrip('/')
        assert [m.name for m in tf.getmembers()].count(name) == 1
        commands = json.loads(tf.extractfile(name).read())
    assert all('-target' in c['arguments'] for c in commands)


@pytest.mark.parametrize('lang', ['c', 'go', 'python'])
def test_tarball_only(tmp_path, lang):
    repo_path = tmp_path / 'repo'
    init_repo(repo_path, lang=lang)

    main([
        '-C', str(repo_path),
        'index',
        '--token-path', str(tmp_path / 'access_token'),
        '--tarball-only',
        '-l', lang
    ])

    tarball_path = tmp_path/'repo/sourcefish_upload.tar.gz'
    assert tarball_path.exists()
    with tarball_path.open('rb') as fo:
        with tarfile.open(fileobj=fo, mode='r:gz') as tf:
            assert sorted(tf.getnames()) == sorted([
                str(repo_path / f).lstrip('/')
                for f in TEST_REPO_EXPECTED_FILES[lang]
            ] + [
                str(p).lstrip('/')
                for p in list(repo_path.parents) + [repo_path]
            ])


@pytest.fixture
def answers(monkeypatch):
    '''Answers for the questions the CLI asks, in order; `asked` has the questions.'''
    answers = SimpleNamespace(given=[], asked=[])

    def fake_input(prompt):
        answers.asked.append(prompt)
        if not answers.given:
            raise EOFError
        return answers.given.pop(0)

    monkeypatch.setattr('builtins.input', fake_input)
    return answers


@pytest.fixture
def api(mock_authserver, monkeypatch, tmp_path):
    '''The mock API, and a token for it in tmp_path/access_token.'''
    monkeypatch.setenv('SOURCEFISH_UPLOAD_API', mock_authserver.location)
    monkeypatch.setenv('SOURCEFISH_APP_URL', mock_authserver.location)
    monkeypatch.setenv('SOURCEFISH_CLI_CREDENTIALS', str(tmp_path / 'credentials.json'))
    (tmp_path / 'access_token').write_text('testtoken')

    def no_browser(*args, **kwargs):
        raise AssertionError('the CLI asked for a token through the browser')
    monkeypatch.setattr('webbrowser.open', no_browser)

    return mock_authserver


def run(repo_path, *args):
    # with the token the api fixture wrote above the repositories
    token_path = next(d / 'access_token' for d in repo_path.parents if (d / 'access_token').exists())
    main(['-C', str(repo_path), *args, '--token-path', str(token_path)])


def binding(repo_path):
    return json.loads((repo_path / '.sourcefish/repo.json').read_text())


REPOS = [
    {'id': 'r1', 'name': 'one', 'lang': 'go', 'origin': 'https://example.com/one.git'},
    {'id': 'r2', 'name': 'two', 'lang': 'python'},
]


def test_init_then_index(api, tmp_path, answers, capsys):
    repo_path = tmp_path / 'repo'
    init_repo(repo_path, lang='python')
    check_call(['git', '-C', repo_path, 'remote', 'add', 'origin',
                'https://me:secret@example.com/team/My.Project.git'])
    api.repos = [{'id': 'r1', 'name': 'taken', 'lang': 'c'}]
    answers.given = ['', '', 'taken', 'my_project', '', '', 'y']

    run(repo_path, 'init')

    assert answers.asked == [
        f'Repository root directory [{repo_path.resolve()}]: ',
        "Origin ('-' for none) [https://example.com/team/My.Project.git]: ",
        'Repository name [My-Project]: ',
        'Repository name [My-Project]: ',
        'Language (c, go, python) [python]: ',
        'Visibility (public, private) [public]: ',
        f'Register my_project (python, public, https://example.com/team/My.Project.git) from {repo_path.resolve()}? [Y/n] ',
    ]
    assert 'sourcefish bind taken' in capsys.readouterr().out
    assert api.created == [{
        'name': 'my_project',
        'public': True,
        'manual': True,
        'lang': 'python',
        'origin': 'https://example.com/team/My.Project.git',
    }]
    assert binding(repo_path) == {'id': 'new_repo_id', 'name': 'my_project', 'lang': 'python'}

    api.expected_build_request = {**BUILD_REQUESTS['python'], 'repo_id': 'new_repo_id'}
    run(repo_path, 'index')
    assert api.upload_intent_created is True
    assert len(api.uploaded) == 1


def test_init_declined(api, tmp_path, answers):
    repo_path = tmp_path / 'repo'
    init_repo(repo_path, lang='python')     # no origin
    answers.given = ['', '', '', 'go', 'private', 'n']

    run(repo_path, 'init')

    assert answers.asked == [
        f'Repository root directory [{repo_path.resolve()}]: ',
        'Origin (Enter for none): ',
        'Repository name [repo]: ',
        'Language (c, go, python) [python]: ',
        'Visibility (public, private) [public]: ',
        f'Register repo (go, private) from {repo_path.resolve()}? [Y/n] ',
    ]
    assert api.created == []
    assert not (repo_path / '.sourcefish').exists()


def test_init_in_a_bound_checkout(api, tmp_path, answers):
    repo_path = tmp_path / 'repo'
    init_repo(repo_path, lang='python')
    (repo_path / '.sourcefish').mkdir()
    (repo_path / '.sourcefish/repo.json').write_text('{"id": "r0", "name": "old", "lang": "c"}')
    answers.given = ['', '']

    run(repo_path, 'init')

    root = repo_path.resolve()
    assert answers.asked == [
        f'Repository root directory [{root}]: ',
        f'{root} is bound to old (r0) already. Register a new repository anyway? [y/N] ']
    assert api.created == []
    assert binding(repo_path)['id'] == 'r0'


def nested_checkouts(tmp_path):
    '''A git checkout, and another inside it.'''
    outer = tmp_path / 'outer'
    init_repo(outer, lang='python')
    inner = outer / 'inner'
    init_repo(inner, lang='python')
    return outer.resolve(), inner.resolve()


def test_init_with_another_root(api, tmp_path, answers, capsys):
    outer, inner = nested_checkouts(tmp_path)
    answers.given = ['nope', '..', '', '', '', '', 'y']

    run(inner, 'init')

    assert answers.asked[:3] == [
        f'Repository root directory [{inner}]: ',
        f'Repository root directory [{inner}]: ',
        'Origin (Enter for none): ',
    ]
    assert f'{inner}/nope is not a directory in a git repository.' in capsys.readouterr().out
    assert api.created[0]['name'] == 'outer'
    assert binding(outer)['id'] == 'new_repo_id'
    assert not (inner / '.sourcefish').exists()

    # run inside, it finds the root above
    api.expected_build_request = {
        **BUILD_REQUESTS['python'],
        'repo_id': 'new_repo_id',
        'meta': {**BUILD_REQUESTS['python']['meta'], 'repo_root': str(outer)},
    }
    run(inner, 'index')
    assert api.upload_intent_created is True


def test_nested_checkout_is_a_root_of_its_own(api, tmp_path):
    outer, inner = nested_checkouts(tmp_path)
    api.repos = REPOS

    run(inner, 'index', '--tarball-only', '-l', 'python')
    run(inner, 'bind', 'two')

    assert (inner / 'sourcefish_upload.tar.gz').exists()
    assert not (outer / 'sourcefish_upload.tar.gz').exists()
    assert binding(inner)['id'] == 'r2'
    assert not (outer / '.sourcefish').exists()


@pytest.mark.parametrize('name', ['two', 'r2'])
def test_bind_by_name_or_id(api, tmp_path, name):
    repo_path = tmp_path / 'repo'
    init_repo(repo_path, lang='python')
    api.repos = REPOS

    run(repo_path, 'bind', name)

    assert binding(repo_path) == {'id': 'r2', 'name': 'two', 'lang': 'python'}


def test_bind_chosen_from_a_list(api, tmp_path, answers, capsys):
    repo_path = tmp_path / 'repo'
    init_repo(repo_path, lang='python')
    api.repos = REPOS
    answers.given = ['3', '1']

    run(repo_path, 'bind')

    out = capsys.readouterr().out
    assert '   1. one  [go]  https://example.com/one.git  (r1)\n' in out
    assert '   2. two  [python]  (r2)\n' in out
    assert 'Enter a number from 1 to 2.' in out
    assert binding(repo_path) == {'id': 'r1', 'name': 'one', 'lang': 'go'}


@pytest.mark.parametrize('repos, message', [
    (REPOS, 'You have no repository named three'),
    (REPOS + [{'id': 'r3', 'name': 'two'}], 'Several of your repositories are named two'),
])
def test_bind_by_name_fails(api, tmp_path, repos, message):
    repo_path = tmp_path / 'repo'
    init_repo(repo_path, lang='python')
    api.repos = repos

    with pytest.raises(SystemExit, match=message):
        run(repo_path, 'bind', 'three' if repos == REPOS else 'two')

    assert not (repo_path / '.sourcefish').exists()


def test_index_needs_a_bound_repository(api, tmp_path):
    repo_path = tmp_path / 'repo'
    init_repo(repo_path, lang='python')

    with pytest.raises(SystemExit, match='sourcefish init'):
        run(repo_path, 'index')

    assert api.upload_intent_created is False


def test_init_asks_nothing_with_yes(api, tmp_path, answers):
    repo_path = tmp_path / 'repo'
    init_repo(repo_path, lang='python')

    run(repo_path, 'init', '--yes', '--name', 'quiet', '--private')

    assert answers.asked == []
    assert api.created == [{'name': 'quiet', 'public': False, 'manual': True, 'lang': 'python'}]
    assert binding(repo_path) == {'id': 'new_repo_id', 'name': 'quiet', 'lang': 'python'}

    # bound now: --yes does not make another one
    with pytest.raises(SystemExit, match='bound to quiet'):
        run(repo_path, 'init', '--yes', '--name', 'other')
    assert len(api.created) == 1


def test_init_with_yes_refuses_what_it_would_ask_again(api, tmp_path, answers):
    repo_path = tmp_path / 'repo'
    init_repo(repo_path, lang='python')
    api.repos = [{'id': 'r1', 'name': 'taken', 'lang': 'c'}]

    with pytest.raises(SystemExit, match='sourcefish bind taken'):
        run(repo_path, 'init', '--yes', '--name', 'taken')
    with pytest.raises(SystemExit, match='Use up to 30 letters'):
        run(repo_path, 'init', '--yes', '--name', 'not a name')
    with pytest.raises(SystemExit, match='nowhere is not a directory in a git repository'):
        run(repo_path, 'init', '--yes', '--name', 'ok', '--root', 'nowhere')
    assert api.created == []


def status_json(repo_path, capsys):
    capsys.readouterr()
    main(['-C', str(repo_path), 'status', '--json'])
    return json.loads(capsys.readouterr().out)


def head(repo_path):
    return check_output(['git', '-C', repo_path, 'rev-parse', 'HEAD'], text=True).strip()


def test_status_of_a_checkout_not_in_sourcefish(api, tmp_path, capsys):
    repo_path = tmp_path / 'repo'
    init_repo(repo_path, lang='python')

    info = status_json(repo_path, capsys)

    assert info['repository'] is None
    assert info['root'] == str(repo_path.resolve())
    assert info['branch'] == 'main'
    assert info['commit'] == head(repo_path)
    assert info['languages'] == {'python': 1}
    assert 'compilation_databases' not in info
    assert info['signed_in_as'] is None
    assert 'sourcefish init' in info['next_steps'][0]
    assert 'sourcefish login' in info['next_steps'][-1]


def bound(repo_path, repo_id='r1'):
    (repo_path / '.sourcefish').mkdir()
    (repo_path / '.sourcefish/repo.json').write_text(json.dumps({'id': repo_id, 'name': 'one', 'lang': 'python'}))


def test_status_of_a_bound_checkout(api, tmp_path, capsys):
    repo_path = tmp_path / 'repo'
    init_repo(repo_path, lang='python')
    bound(repo_path)
    api.builds = {'r1': {}}

    info = status_json(repo_path, capsys)
    assert info['indexed'] is None
    assert info['next_steps'][0].startswith('Nothing of branch main is indexed: `sourcefish index`')

    old = head(repo_path)
    api.builds['r1']['main'] = [{'id': 'b1', 'commit': old, 'commit_message': 'initial commit\n\n'}]
    info = status_json(repo_path, capsys)
    assert info['indexed'] == {'branch': 'main', 'base_branch': None, 'build': 'b1', 'commit': old, 'commit_message': 'initial commit',
                               'commits_behind': 0}
    assert not any('sourcefish index' in step for step in info['next_steps'])

    (repo_path / 'example.py').write_text('x = 2\n')
    check_call(['git', '-C', repo_path, 'commit', '-qam', 'change'])
    info = status_json(repo_path, capsys)
    assert info['indexed']['commits_behind'] == 1
    assert info['next_steps'][0] == 'The current commit is not indexed: `sourcefish index` sends it.'

    capsys.readouterr()
    main(['-C', str(repo_path), 'status'])
    out = capsys.readouterr().out
    assert 'Repository: one (r1) [python]' in out
    assert 'Indexed: ' + old[:12] + ' "initial commit", 1 commits behind' in out


def test_status_of_a_commit_indexed_under_another_branch(api, tmp_path, capsys):
    repo_path = tmp_path / 'repo'
    init_repo(repo_path, lang='python')
    bound(repo_path)
    check_call(['git', '-C', repo_path, 'checkout', '-qb', 'pr-12-merge'])
    api.refusals['GET /repos/r1/branches/broken/builds'] = ({'error': 'oops'}, 500)
    api.builds = {'r1': {
        'broken': [],
        'main': [{'id': 'b1', 'commit': 'a' * 40}],
        'pr-12': [{'id': 'b2', 'commit': head(repo_path), 'base_branch': 'main',
                   'commit_message': 'initial commit'}],
    }}

    info = status_json(repo_path, capsys)
    assert (info['indexed']['branch'], info['indexed']['build']) == ('pr-12', 'b2')
    assert info['next_steps'][0].startswith('The current commit is indexed already, as branch pr-12:')
    assert not any('`sourcefish index`' in step for step in info['next_steps'])

    main(['-C', str(repo_path), 'status'])
    assert ', the current commit, as branch pr-12 (pull request into main)' in capsys.readouterr().out


@pytest.mark.parametrize('args, change, sent', [
    (['--pr', 'pr-12', '--base', 'main'], False, False),
    (['--pr', 'pr-12', '--base', 'main', '--force'], False, True),
    (['--pr', 'pr-12', '--base', 'main'], True, True),
    (['--pr', 'pr-12', '--base', 'release'], False, True),
    ([], False, True),      # main does not have the commit, as after merging the pull request
])
def test_index_of_an_indexed_commit(api, tmp_path, capsys, args, change, sent):
    repo_path = tmp_path / 'repo'
    init_repo(repo_path, lang='python')
    bound(repo_path)
    api.builds = {'r1': {
        'main': [{'id': 'b1', 'commit': 'a' * 40}],
        'pr-12': [{'id': 'b2', 'commit': head(repo_path), 'base_branch': 'main'}],
    }}
    api.expected_build_request = ANY
    if change:
        (repo_path / 'example.py').write_text('x = 2\n')

    run(repo_path, 'index', *args)

    assert len(api.uploaded) == sent
    assert ('indexed already, as branch pr-12' in capsys.readouterr().out) == (not sent)


def test_status_of_a_checkout_bound_to_a_lost_repository(api, tmp_path, capsys):
    repo_path = tmp_path / 'repo'
    init_repo(repo_path, lang='python')
    bound(repo_path, 'gone')

    info = status_json(repo_path, capsys)

    assert info['repository_missing'] is True
    assert 'is gone, or not visible to you' in info['next_steps'][0]


def test_status_of_c_without_a_database(api, tmp_path, capsys):
    repo_path = tmp_path / 'repo'
    init_repo(repo_path, lang='c')
    assert status_json(repo_path, capsys)['compilation_databases'] == ['compile_commands.json']

    (repo_path / 'compile_commands.json').unlink()
    info = status_json(repo_path, capsys)
    assert info['compilation_databases'] == []
    assert any('compile_commands.json' in step for step in info['next_steps'])


def sign_in_as_ada(tmp_path, auth):
    auth.refresh_tokens.add('refresh-0')
    Credentials(issuer=auth.issuer, access_token=ACCESS_TOKEN, refresh_token='refresh-0',
                expires_at=time.time() + 3600, path=tmp_path / 'credentials.json').save()


def test_login_when_signed_in_says_as_whom(api, tmp_path, capsys):
    sign_in_as_ada(tmp_path, api.auth)

    main(['login'])

    assert 'Signed in as ada@example.com' in capsys.readouterr().out
    assert api.auth.authorize_requests == []


def test_login_force_signs_in_again_and_ends_the_old_sign_in(api, tmp_path, monkeypatch):
    sign_in_as_ada(tmp_path, api.auth)
    monkeypatch.setattr('webbrowser.open', api.auth.browser())

    main(['login', '--force'])

    assert len(api.auth.authorize_requests) == 1
    assert json.loads((tmp_path / 'credentials.json').read_text())['refresh_token'] == 'refresh-1'
    assert api.auth.revoked == ['refresh-0']


def test_logout_ends_the_sign_in(api, tmp_path, capsys):
    sign_in_as_ada(tmp_path, api.auth)

    main(['logout'])

    assert 'Signed out ada@example.com' in capsys.readouterr().out
    assert not (tmp_path / 'credentials.json').exists()
    assert api.auth.revoked == ['refresh-0']

    main(['logout'])
    assert 'Not signed in' in capsys.readouterr().out


INVALID_TOKEN = {'WWW-Authenticate': 'Bearer error="invalid_token"'}
NEEDS_REPOS = {'WWW-Authenticate': 'Bearer error="insufficient_scope", scope="repos"'}


@pytest.mark.parametrize('answer, kind, message, details', [
    (('Invalid, expired or revoked access token', 401, INVALID_TOKEN),
     InvalidToken, 'Invalid, expired or revoked access token', {}),
    (('Unknown access token', 401), InvalidToken, 'Unknown access token', {}),
    (('This needs a token with the scope repos', 403, NEEDS_REPOS),
     InsufficientScope, 'This needs a token with the scope repos', {'scopes': ['repos']}),
    (('', 403, {'WWW-Authenticate': 'Bearer error=insufficient_scope, scope="repos maps"'}),
     InsufficientScope, 'FORBIDDEN', {'scopes': ['repos', 'maps']}),
    (({'errors': {'lang': '"lang" is unknown', 'name': '"name" is too long'}}, 400),
     ApiError, '"lang" is unknown\n"name" is too long',
     {'fields': {'lang': '"lang" is unknown', 'name': '"name" is too long'}}),
    (({'error': 'Choose a display name first'}, 400), ApiError, 'Choose a display name first', {}),
    (('No access', 403), ApiError, 'No access', {}),
    (('hourly upload quota exceeded', 429, {'WWW-Authenticate': 'Basic realm="x"'}),
     ApiError, 'hourly upload quota exceeded', {}),
])
def test_error_answers(api, answer, kind, message, details):
    api.refusals['GET /repos'] = answer

    with pytest.raises(ApiError) as raised:
        list_repos('testtoken')

    error = raised.value
    assert type(error) is kind
    assert (error.status, str(error)) == (answer[1], message)
    for name, value in details.items():
        assert getattr(error, name) == value


def test_a_refused_token_from_a_file(api, tmp_path):
    repo_path = tmp_path / 'repo'
    init_repo(repo_path, lang='python')
    bound(repo_path)
    api.refusals['POST /build-request'] = ('Invalid access token', 401, INVALID_TOKEN)

    with pytest.raises(SystemExit) as raised:
        run(repo_path, 'index')

    assert str(raised.value) == (
        'Error from SourceFish (HTTP 401): Invalid access token\n'
        f'The access token in {tmp_path / "access_token"} was not accepted: it may have expired or '
        f'been revoked. Make a new one under Apps and tokens ({api.location}/apps-and-tokens), or '
        'leave out --token-path to use your sign-in.')


def test_a_sign_in_without_the_scope(api, tmp_path):
    sign_in_as_ada(tmp_path, api.auth)
    repo_path = tmp_path / 'repo'
    init_repo(repo_path, lang='python')
    api.refusals['GET /repos'] = ('This needs a token with the scope repos', 403, NEEDS_REPOS)

    with pytest.raises(SystemExit) as raised:
        main(['-C', str(repo_path), 'bind', 'one'])

    assert str(raised.value) == (
        'Error from SourceFish (HTTP 403): This needs a token with the scope repos\n'
        'Your sign-in does not allow this: it needs repos. '
        'Run `sourcefish login --force` to sign in again.')


def test_status_with_a_revoked_sign_in(api, tmp_path):
    sign_in_as_ada(tmp_path, api.auth)
    repo_path = tmp_path / 'repo'
    init_repo(repo_path, lang='python')
    bound(repo_path)
    api.refusals['GET /repos/r1/branches/main/builds'] = (
        'Invalid, expired or revoked access token', 401, INVALID_TOKEN)

    with pytest.raises(SystemExit, match='Your sign-in was not accepted'):
        main(['-C', str(repo_path), 'status'])


def test_status_of_a_repository_not_visible(api, tmp_path, capsys):
    repo_path = tmp_path / 'repo'
    init_repo(repo_path, lang='python')
    bound(repo_path)
    api.refusals['GET /repos/r1/branches/main/builds'] = api.refusals['GET /repos/r1'] = ('No access', 403)

    assert status_json(repo_path, capsys)['repository_missing'] is True


def test_init_refused_for_the_account(api, tmp_path):
    repo_path = tmp_path / 'repo'
    init_repo(repo_path, lang='python')
    api.refusals['POST /repos'] = ({'error': 'Private repositories are not available to you'}, 403)

    with pytest.raises(SystemExit) as raised:
        run(repo_path, 'init', '--yes', '--name', 'mine', '--private')

    assert str(raised.value) == (
        'Error from SourceFish (HTTP 403): Private repositories are not available to you')
    assert not (repo_path / '.sourcefish').exists()


def test_init_refused_for_its_fields(api, tmp_path):
    repo_path = tmp_path / 'repo'
    init_repo(repo_path, lang='python')
    api.refusals['POST /repos'] = ({'errors': {'origin': '"origin" must be a valid uri'}}, 400)

    with pytest.raises(SystemExit) as raised:
        run(repo_path, 'init', '--yes', '--name', 'mine', '--public', '--origin', 'nowhere')

    assert str(raised.value) == 'Error from SourceFish (HTTP 400): "origin" must be a valid uri'


class ApiMock:
    def __init__(self):
        self.build_states = []
        self.upload_intent_created = False
        self.uploaded = []
        self.len = None
        self.repos = []     # the user's repositories
        self.builds = {}    # repository id: {branch: [finished builds, latest first]}
        self.created = []   # bodies of the requests to create one
        self.refusals = {}  # 'METHOD /path': the error answer every such request gets
        self.expected_build_request = {
            'repo_id': 'test_repo_id',
            'branch': 'main',
            'len': ANY,
            'meta': {
                'commit': ANY,
                'commit_message': 'initial commit\n\n',
                'repo_root': ANY,
                'compile_commands_dir': ANY,
                'index_system': False,
                'lang': 'c',
            },
        }


# what the mock API takes: a personal access token, or the access token of a sign-in
TOKENS = ('testtoken', ACCESS_TOKEN)


@pytest.fixture
def mock_authserver():
    app = Flask(__name__)
    api = ApiMock()
    api.auth = AuthServer()
    api.auth.add_routes(app)

    @app.before_request
    def refuse():
        return api.refusals.get(f'{request.method} {request.path}')

    @app.route('/build-request', methods=['POST'])
    def create_upload_intent():
        assert request.authorization.type == 'bearer'
        assert request.authorization.token in TOKENS

        assert request.json == api.expected_build_request

        api.len = request.json['len']

        api.upload_intent_created = True

        response = {
            'url': api.location + '/upload',
            'extensionHeaders': {
                'x-some-header': 'foo',
            }
        }
        if api.build_states:
            response['build_request_id'] = 'q1'
            response['jobsPageUrl'] = 'https://app/jobs'
        return response, 200, {'Content-Type': 'text/plain'}

    @app.route('/build-request/q1', methods=['GET'])
    def build_request_state():
        assert request.authorization.token in TOKENS
        assert api.uploaded
        state = api.build_states.pop(0)
        if isinstance(state, int):
            return 'no', state
        return {'repo_id': 'r1', 'branch': 'pr/1', 'build_id': 'b1', **state}

    @app.route('/upload', methods=['PUT'])
    def upload():
        api.uploaded.append(request.data)
        assert len(request.data) == api.len
        assert request.headers['x-some-header'] == 'foo'
        return 'OK', 201

    @app.route('/repos/<repo_id>', methods=['GET'])
    def get_repo(repo_id):
        if repo_id not in api.builds:
            return 'Repo does not exist', 404
        return {'id': repo_id}

    @app.route('/repos/<repo_id>/branches', methods=['GET'])
    def list_branches(repo_id):
        if repo_id not in api.builds:
            return 'Repo not found', 404
        return [{'id': branch} for branch in api.builds[repo_id]]

    @app.route('/repos/<repo_id>/branches/<branch>/builds', methods=['GET'])
    def list_builds(repo_id, branch):
        if repo_id not in api.builds:
            return 'Repo not found', 404
        return api.builds[repo_id].get(branch, [])

    @app.route('/repos', methods=['GET'])
    def list_repos():
        assert request.authorization.token in TOKENS
        assert request.args.getlist('f') == ['owned']
        return api.repos

    @app.route('/repos', methods=['POST'])
    def create_repo():
        assert request.authorization.token in TOKENS
        api.created.append(request.json)
        return {'id': 'new_repo_id', 'message': 'Repository created successfully'}, 201

    server = make_server('localhost', 6969, app)
    thread = Thread(target=server.serve_forever)
    thread.start()

    api.location = api.auth.location = f'http://localhost:{server.server_port}'
    yield api

    server.shutdown()
