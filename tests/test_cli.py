from io import BytesIO
from pathlib import Path
from subprocess import check_call
from threading import Thread
from types import SimpleNamespace
from unittest.mock import ANY
from wsgiref.simple_server import make_server
import json
import tarfile

from flask import Flask, request
import pytest

from territory.cli import main
from territory_testlib import init_repo


AUTHORIZER_DIR = Path(__file__).parent / 'authorizer'

TEST_REPO_EXPECTED_FILES = {
    'c': [
        '.territory/file_listing',
        'shared.h',
        'mod1.c',
        'compile_commands.json',
        'Makefile',
        'dir',
        'dir/mod2.c',
    ],
    'go': [
        '.territory/file_listing',
        'go.mod',
        'main.go',
        '.territory/uim',
        '.territory/uim/nodes.uim',
        '.territory/uim/search.uim',
    ],
    'python': [
        '.territory/file_listing',
        'example.py',
        '.territory/uim',
        '.territory/uim/nodes.uim',
        '.territory/uim/search.uim',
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
    monkeypatch.setenv(
        'TERRITORY_AUTHORIZER',
        f'{mock_authserver.location}/static/authorize.html')
    monkeypatch.setenv('TERRITORY_UPLOAD_API', mock_authserver.location)
    repo_path = tmp_path / 'repo'
    init_repo(repo_path, lang=lang)

    mock_authserver.expected_build_request = BUILD_REQUESTS[lang]

    main([
        '-C', str(repo_path),
        'index',
        '--upload-token-path', str(tmp_path / 'upload_token'),
        '--repo-id', 'test_repo_id',
        '-l', lang
    ])

    assert mock_authserver.upload_intent_created is True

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
    monkeypatch.setenv('TERRITORY_UPLOAD_API', mock_authserver.location)
    repo_path = tmp_path / 'repo'
    init_repo(repo_path, lang='python')
    # as a CI checkout of a pull request leaves it: no branch to name
    check_call(['git', '-C', repo_path, 'checkout', '--detach'])
    (tmp_path / 'upload_token').write_text('testtoken')

    mock_authserver.expected_build_request = {
        **BUILD_REQUESTS['python'],
        'branch': 'pr-12',
        'base_branch': 'main',
    }

    main([
        '-C', str(repo_path),
        'upload',   # the old name of index
        '--upload-token-path', str(tmp_path / 'upload_token'),
        '--repo-id', 'test_repo_id',
        '-l', 'python',
        '--pr', 'pr-12',
        '--base', 'main',
    ])

    assert mock_authserver.upload_intent_created is True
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
    assert not (tmp_path / 'territory_upload.tar.gz').exists()


def tarball_names(tarball_path, root):
    with tarfile.open(tarball_path, 'r:gz') as tf:
        return {n.removeprefix(str(root).lstrip('/') + '/') for n in tf.getnames()}


def tarball_listing(tarball_path, root):
    with tarfile.open(tarball_path, 'r:gz') as tf:
        name = str(root / '.territory/file_listing').lstrip('/')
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

    tarball = root / 'territory_upload.tar.gz'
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

    names = tarball_names(root / 'territory_upload.tar.gz', root)
    assert {'build/compile_commands.json', 'Makefile', 'mod1.c', 'dir/mod2.c', 'shared.h'} <= names
    assert 'compile_commands.json' not in names


def test_committed_c_database_is_sent_rewritten(tmp_path):
    repo_path = tmp_path / 'repo'
    init_repo(repo_path, lang='c')
    check_call(['git', '-C', repo_path, 'add', 'compile_commands.json'])
    check_call(['git', '-C', repo_path, 'commit', '-qm', 'database'])
    root = repo_path.resolve()

    main(['-C', str(repo_path), 'index', '--tarball-only', '-l', 'c'])

    with tarfile.open(root / 'territory_upload.tar.gz', 'r:gz') as tf:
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
        '--upload-token-path', str(tmp_path / 'upload_token'),
        '--tarball-only',
        '-l', lang
    ])

    tarball_path = tmp_path/'repo/territory_upload.tar.gz'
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
    '''The mock API, and a token for it in tmp_path/upload_token.'''
    monkeypatch.setenv('TERRITORY_UPLOAD_API', mock_authserver.location)
    (tmp_path / 'upload_token').write_text('testtoken')

    def no_browser(*args, **kwargs):
        raise AssertionError('the CLI asked for a token through the browser')
    monkeypatch.setattr('webbrowser.open', no_browser)

    return mock_authserver


def run(repo_path, *args):
    # with the token the api fixture wrote above the repositories
    token_path = next(d / 'upload_token' for d in repo_path.parents if (d / 'upload_token').exists())
    main(['-C', str(repo_path), *args, '--upload-token-path', str(token_path)])


def binding(repo_path):
    return json.loads((repo_path / '.territory/repo.json').read_text())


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
    answers.given = ['', '', 'taken', 'my_project', '', 'y']

    run(repo_path, 'init')

    assert answers.asked == [
        f'Repository root directory [{repo_path.resolve()}]: ',
        "Origin ('-' for none) [https://example.com/team/My.Project.git]: ",
        'Repository name [My-Project]: ',
        'Repository name [My-Project]: ',
        'Language (c, go, python) [python]: ',
        'Register my_project (python, https://example.com/team/My.Project.git)? [Y/n] ',
    ]
    assert 'territory bind taken' in capsys.readouterr().out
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
    answers.given = ['', '', '', 'go', 'n']

    run(repo_path, 'init')

    assert answers.asked == [
        f'Repository root directory [{repo_path.resolve()}]: ',
        'Origin (Enter for none): ',
        'Repository name [repo]: ',
        'Language (c, go, python) [python]: ',
        'Register repo (go)? [Y/n] ',
    ]
    assert api.created == []
    assert not (repo_path / '.territory').exists()


def test_init_in_a_bound_checkout(api, tmp_path, answers):
    repo_path = tmp_path / 'repo'
    init_repo(repo_path, lang='python')
    (repo_path / '.territory').mkdir()
    (repo_path / '.territory/repo.json').write_text('{"id": "r0", "name": "old", "lang": "c"}')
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
    answers.given = ['nope', '..', '', '', '', 'y']

    run(inner, 'init')

    assert answers.asked[:3] == [
        f'Repository root directory [{inner}]: ',
        f'Repository root directory [{inner}]: ',
        'Origin (Enter for none): ',
    ]
    assert f'{inner}/nope is not a directory in a git repository.' in capsys.readouterr().out
    assert api.created[0]['name'] == 'outer'
    assert binding(outer)['id'] == 'new_repo_id'
    assert not (inner / '.territory').exists()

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

    assert (inner / 'territory_upload.tar.gz').exists()
    assert not (outer / 'territory_upload.tar.gz').exists()
    assert binding(inner)['id'] == 'r2'
    assert not (outer / '.territory').exists()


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

    assert not (repo_path / '.territory').exists()


def test_index_needs_a_bound_repository(api, tmp_path):
    repo_path = tmp_path / 'repo'
    init_repo(repo_path, lang='python')

    with pytest.raises(SystemExit, match='territory init'):
        run(repo_path, 'index')

    assert api.upload_intent_created is False


class ApiMock:
    def __init__(self):
        self.upload_intent_created = False
        self.uploaded = []
        self.len = None
        self.repos = []     # the user's repositories
        self.created = []   # bodies of the requests to create one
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


@pytest.fixture
def mock_authserver():
    app = Flask(__name__)
    api = ApiMock()

    @app.route('/build-request', methods=['POST'])
    def create_upload_intent():
        assert request.authorization.type == 'bearer'
        assert request.authorization.token == 'testtoken'

        assert request.json == api.expected_build_request

        api.len = request.json['len']

        api.upload_intent_created = True

        response = {
            'url': api.location + '/upload',
            'extensionHeaders': {
                'x-some-header': 'foo',
            }
        }
        return response, 200, {'Content-Type': 'text/plain'}

    @app.route('/upload', methods=['PUT'])
    def upload():
        api.uploaded.append(request.data)
        assert len(request.data) == api.len
        assert request.headers['x-some-header'] == 'foo'
        return 'OK', 201

    @app.route('/repos', methods=['GET'])
    def list_repos():
        assert request.authorization.token == 'testtoken'
        assert request.args.getlist('f') == ['owned']
        return api.repos

    @app.route('/repos', methods=['POST'])
    def create_repo():
        assert request.authorization.token == 'testtoken'
        api.created.append(request.json)
        return {'id': 'new_repo_id', 'message': 'Repository created successfully'}, 201

    server = make_server('localhost', 6969, app)
    thread = Thread(target=server.serve_forever)
    thread.start()

    api.location = f'http://localhost:{server.server_port}'
    yield api

    server.shutdown()
