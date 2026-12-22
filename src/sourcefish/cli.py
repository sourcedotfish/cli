from . import __version__
VERSION_STRING = f'sourcefish CLI {__version__}'


from argparse import ArgumentParser
import argparse
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
import logging
import os
import sys
import tarfile

import requests
import tqdm

from .api_client import ApiError, InsufficientScope, TokenError, auth, create_build_request, latest_build
from .binding import find_root, read_binding
from .claude_code import mcp_headers, setup_claude
from .endpoints import DEFAULT_MCP_URL, app_url, use_endpoints_of
from .git import has_changes, list_repo_files, get_sha, get_commit_message, get_branch
from . import c, github, go, python
from .files import add_path_to_archive
from .repos import bind, init, status
from .signin import SignInRejected, credentials_path, login, signed_in
from .waiting import wait_for_build


def main(argv=None):
    args = parser.parse_args(args=argv)

    if args.L:
        logging.basicConfig(level=logging.DEBUG)
        requests_log = logging.getLogger("requests.packages.urllib3")
        requests_log.setLevel(logging.DEBUG)
        requests_log.propagate = True

    print(VERSION_STRING, file=sys.stderr)
    cwd = (args.C or Path.cwd()).resolve()
    endpoints_file = use_endpoints_of(cwd)
    if endpoints_file:
        print(f'endpoints: {endpoints_file}', file=sys.stderr)
    try:
        args.func(args, cwd)
    except ApiError as e:
        raise SystemExit(describe_api_error(e, getattr(args, 'token_path', None)))


def describe_api_error(error: ApiError, token_path: Path | None) -> str:
    '''What to tell the user about an error answer of the API, and what to do
    about it. `token_path` is the --token-path the command was given.'''
    lines = [f'Error from SourceFish (HTTP {error.status}): {error}']
    if isinstance(error, TokenError):
        if isinstance(error, InsufficientScope):
            problem = 'does not allow this'
            if error.scopes:
                problem += f': it needs {" or ".join(error.scopes)}'
        else:
            problem = 'was not accepted: it may have expired or been revoked'
        if token_path:
            lines.append(
                f'The access token in {token_path} {problem}. Make a new one under Apps and '
                f'tokens ({app_url()}/apps-and-tokens), or leave out --token-path to use your sign-in.')
        elif os.environ.get('SOURCEFISH_TOKEN', '').strip():
            lines.append(
                f'The access token in SOURCEFISH_TOKEN {problem}. Make a new one under Apps and '
                f'tokens ({app_url()}/apps-and-tokens), or unset it to use your sign-in.')
        else:
            lines.append(f'Your sign-in {problem}. Run `sourcefish login --force` to sign in again.')
    return '\n'.join(lines)


# the files the repository has, for the indexer
FILE_LISTING_PATH = Path('.sourcefish', 'file_listing')


@dataclass
class Package:
    work_dir: Path
    temp_dir: Path
    repo_root: Path
    captured_files: set[Path]
    index_system: bool
    token: str | None


def is_indexed(repo_root: Path, repo_id: str, branch: str, base: str | None, token: str) -> bool:
    '''Whether the latest build of `branch` is of the checkout as it is.'''
    if has_changes(repo_root):
        return False    # the changes would be sent too
    try:
        build = latest_build(repo_id, branch, token)
    except (ApiError, requests.RequestException):
        return False    # an access token may allow uploading only
    return (build is not None and build.get('commit') == get_sha(repo_root)
            and (build.get('base_branch') or None) == base)


def index(args, cwd):
    if bool(args.pr) != bool(args.base):
        index_parser.error('--pr and --base go together')
    if args.pr and args.tarball_only:
        index_parser.error('--pr does not go with --tarball-only')
    if args.branch and (args.pr or args.tarball_only):
        index_parser.error('--branch does not go with --pr or --tarball-only')

    repo_root = find_root(cwd).resolve()
    print('repository root directory:', repo_root)

    # builds of a pull request go under its name: where one is built, HEAD
    # is often not on a branch at all
    branch = args.pr or args.branch
    if not (branch or args.tarball_only):
        branch = get_branch(repo_root)
        if branch == 'HEAD':
            index_parser.error('HEAD is not on a branch: name the build with --branch')

    repo_id = args.repo_id
    lang_name = args.lang
    if not (repo_id or args.tarball_only):
        binding = read_binding(repo_root)
        if binding is None:
            raise SystemExit(
                'This checkout is not bound to a SourceFish repository. Run `sourcefish init` '
                'to register it, `sourcefish bind` to use one you have, or pass --repo-id.')
        repo_id = binding['id']
        lang_name = lang_name or binding.get('lang')
        print(f'repository: {binding.get("name")} ({repo_id})')

    token = None
    if not args.tarball_only:
        token = auth(args.token_path)
        if not (args.force or args.system) and is_indexed(repo_root, repo_id, branch, args.base, token):
            print(f'The current commit is indexed already, as branch {branch}: nothing to send. '
                  'Use --force to index it again.')
            return

    if lang_name == 'go':
        lang = go.Lang()
    elif lang_name == 'python':
        lang = python.Lang()
    else:
        lang = c.Lang()

    jobs_page_url = None

    with TemporaryDirectory() as td:
        td = Path(td)
        captured_files: set[Path] = set()

        listing = Path(td, 'file_listing')
        repo_files = list_repo_files(repo_root)
        listing.write_text(''.join(f + '\n' for f in repo_files))
        captured_files.update(repo_root / f for f in repo_files)

        package = Package(
            work_dir=cwd,
            temp_dir=td,
            repo_root=repo_root,
            captured_files=captured_files,
            index_system=args.system,
            token=token,
        )
        lang.prepare_package(package)

        if args.tarball_only:
            tarball_in = repo_root
        else:
            tarball_in = td
        tarball_path = Path(tarball_in, 'sourcefish_upload.tar.gz')
        added = set()
        with tarfile.open(tarball_path, 'w:gz') as output:
            output.add(listing, arcname=repo_root / FILE_LISTING_PATH)
            lang.add_to_tar_file(package, output)
            for path in tqdm.tqdm(package.captured_files, 'compressing'):
                if not path.exists():
                    print('missing file:', path)
                    continue
                add_path_to_archive(added, output, path)

        if args.tarball_only:
            print('created', tarball_path)
            return

        print('collecting commit info')
        if args.pr:
            print(f'pull request {args.pr} into {args.base}')
        meta = {
            'commit': get_sha(repo_root),
            'commit_message': get_commit_message(repo_root),
            'repo_root': str(repo_root),
            'index_system': args.system,
        }
        if args.pr and (details := github.pull_request()):
            meta['pull_request'] = details
        lang.add_to_meta(meta)

        print('registering build request')
        blob_size = tarball_path.stat().st_size
        intent = create_build_request(
            token, repo_id, branch, meta, blob_size,
            base_branch=args.base, github=github.commit_to_report())
        jobs_page_url = intent.get('jobsPageUrl')

        print('uploading')
        with tarball_path.open('rb') as f:
            resp = requests.put(intent['url'], data=f, headers=intent['extensionHeaders'])
        resp.raise_for_status()

    if not args.nowait and intent.get('build_request_id'):
        wait_for_build(intent['build_request_id'], token, args.token_path, jobs_page_url)
    elif jobs_page_url:
        print(f'Indexing will begin shortly. You can track build status at <{jobs_page_url}>.')


def sign_in(args, cwd):
    '''Sign in unless signed in already; with --force, sign in again.'''
    app = app_url()
    creds = signed_in(app)
    if creds is not None and not args.force:
        try:
            creds.token()
            print('Signed in as', creds.user_name)
            return
        except SignInRejected:
            pass
    login(app)
    if creds is not None and args.force:
        creds.revoke()


def sign_out(args, cwd):
    '''End the sign-in kept on this computer.'''
    app = app_url()
    creds = signed_in(app)
    if creds is not None:
        creds.revoke()
    path = credentials_path(app)
    removed = path.is_file()
    if removed:
        path.unlink()
        print(f'removed {path}')
    if creds is not None:
        print('Signed out', creds.user_name)
    elif not removed:
        print('Not signed in')


TOKEN_PATH_HELP = (
    'file with an access token (made in the web app, under Apps and tokens) to '
    'use instead of your sign-in, as in CI (or put the token itself in '
    '$SOURCEFISH_TOKEN)')

parser = ArgumentParser()
parser.add_argument('-C', type=Path, help='execute in a directory', metavar='PARSEDIR')
parser.add_argument('-L', action='store_true', help='enable debug logging')
parser.add_argument('--version', action='version', version=VERSION_STRING)

subparsers = parser.add_subparsers(required=True)

sp = subparsers.add_parser(
    'init',
    help='register this repository on SourceFish',
    description=
        'Register the git repository you are in as a new SourceFish '
        'repository, and bind this checkout to it: `sourcefish index` then '
        'indexes the code into it. Asks you to confirm its details first.')
sp.set_defaults(func=init)
sp.add_argument(
    '--token-path',
    dest='token_path',
    type=Path,
    help=TOKEN_PATH_HELP)
sp.add_argument('--root', help='root directory of the repository (default: the git checkout\'s)')
sp.add_argument('--origin', help='where the code comes from ("-" for none; default: the origin remote)')
sp.add_argument('--name', help='name of the repository')
sp.add_argument('-l', '--lang', choices=['c', 'c++', 'go', 'python'], help='language to parse')
visibility = sp.add_mutually_exclusive_group()
visibility.add_argument(
    '--public', dest='visibility', action='store_const', const='public',
    help='anyone can browse the code you index')
visibility.add_argument(
    '--private', dest='visibility', action='store_const', const='private',
    help='only you can')
sp.add_argument(
    '-y', '--yes', action='store_true',
    help='ask nothing: take the default for whatever is not given, and register')

sp = subparsers.add_parser(
    'bind',
    help='index this checkout into one of your SourceFish repositories',
    description=
        'Bind this checkout to a SourceFish repository you have: '
        '`sourcefish index` then indexes the code into it.')
sp.set_defaults(func=bind)
sp.add_argument(
    'name',
    nargs='?',
    metavar='REPO-NAME',
    help='name (or id) of the repository; without it, choose from a list of yours')
sp.add_argument(
    '--token-path',
    dest='token_path',
    type=Path,
    help=TOKEN_PATH_HELP)

sp = index_parser = subparsers.add_parser(
    'index',
    aliases=['upload'],
    help='send the code for indexing',
    description=
        'Package the code of this checkout and send it for indexing into the '
        'SourceFish repository it is bound to (see `sourcefish init` and '
        '`sourcefish bind`).')
sp.set_defaults(func=index)
sp.add_argument(
    '-l', '--lang',
    choices=['c', 'c++', 'go', 'python'],
    help='language to parse (default: that of the bound repository, or c)')
sp.add_argument(
    '--token-path',
    dest='token_path',
    type=Path,
    help=TOKEN_PATH_HELP)
sp.add_argument(
    '--system',
    action='store_true',
    help='collect system-wide dependencies')
repo_or_tarball = sp.add_mutually_exclusive_group()
repo_or_tarball.add_argument(
    '--repo-id',
    help='index into this repository instead of the one the checkout is bound to')
repo_or_tarball.add_argument(
    '--tarball-only',
    action='store_true',
    help='do not upload, create sourcefish_upload.tar.gz output only')
sp.add_argument(
    '--branch',
    help='store the build under BRANCH (default: the branch checked out)')
sp.add_argument(
    '--pr',
    metavar='PR-NAME',
    help='upload the code of a pull request: the build is stored under '
         'PR-NAME instead of the current branch (needs --base)')
sp.add_argument(
    '--base',
    metavar='BASE-BRANCH',
    help='the branch the pull request is to be merged into: the build '
         'starts from the latest build of that branch and is compared with it')
sp.add_argument(
    '--force',
    action='store_true',
    help='index the current commit even if the branch has it indexed already')
sp.add_argument(
    '--nowait',
    action='store_true',
    help='exit once the code is sent, without waiting for it to be indexed')

sp = subparsers.add_parser(
    'status',
    help='what SourceFish has of this checkout, and what to do next',
    description=
        'Show the repository this checkout is bound to, whether its current '
        'commit is indexed, what the checkout holds to index, and the next '
        'step.')
sp.set_defaults(func=status)
sp.add_argument('--json', action='store_true', help='print it as JSON')

sp = subparsers.add_parser(
    'login',
    help='sign in to SourceFish',
    description=
        'Sign in through the web app in your browser. The sign-in is kept on '
        'this computer and renewed while you use it. If you are signed in '
        'already, it says as whom.')
sp.set_defaults(func=sign_in)
sp.add_argument(
    '--force',
    action='store_true',
    help='sign in again even if signed in, for instance as another account')

sp = subparsers.add_parser(
    'logout',
    help='sign out on this computer',
    description='End the sign-in kept on this computer.')
sp.set_defaults(func=sign_out)

sp = subparsers.add_parser(
    'mcp-headers',
    help='headers for the SourceFish MCP service (Claude Code runs this)',
    description=
        'Print, as JSON, the HTTP headers Claude Code sends to the SourceFish '
        'MCP service: the repository of the checkout it runs in. Claude Code '
        'signs in to the service itself. setup-claude registers this command.')
sp.set_defaults(func=mcp_headers)
sp.add_argument('--repo', help='the repository to name instead of the checkout\'s')
sp.add_argument('--app', help=argparse.SUPPRESS)

sp = subparsers.add_parser(
    'setup-claude',
    help='let Claude Code use SourceFish',
    description=
        'Register the SourceFish MCP service with Claude Code, so that it can '
        'navigate the code graph and read and draw your code maps. Run it in '
        'the checkout of the repository you work on.')
sp.set_defaults(func=setup_claude)
sp.add_argument(
    '--url',
    help=
        'address of the MCP service (default: $SOURCEFISH_MCP_URL, or '
        f'{DEFAULT_MCP_URL})')
sp.add_argument(
    '--scope',
    choices=['local', 'project', 'user'],
    default='local',
    help=
        'where Claude Code keeps the registration: "local" (default) is this '
        'directory and private to you, "project" is the .mcp.json of this '
        'directory, to be shared with your team, "user" is all your projects')
sp.add_argument(
    '--repo-id',
    help=
        'the SourceFish repository to work on. By default the registration '
        'carries the repository this checkout is bound to (see `sourcefish '
        'init`), or else the URL of its origin remote and the service finds '
        'the repository indexed from it; with --scope user it carries nothing '
        'and Claude picks the repository')
sp.add_argument(
    '--replace',
    action='store_true',
    help='overwrite an existing registration in the same scope')
