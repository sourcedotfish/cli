from . import __version__
VERSION_STRING = f'territory CLI {__version__}'


from argparse import ArgumentParser
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
import logging
import tarfile

import requests
import tqdm

from .api_client import DEFAULT_UPLOAD_TOKEN_PATH, auth, create_build_request
from .claude_code import DEFAULT_URL, setup_claude
from .git import find_repo_root, list_repo_files, get_sha, get_commit_message, get_branch
from . import c, go, python
from .files import add_path_to_archive


def main(argv=None):
    args = parser.parse_args(args=argv)

    if args.L:
        logging.basicConfig(level=logging.DEBUG)
        requests_log = logging.getLogger("requests.packages.urllib3")
        requests_log.setLevel(logging.DEBUG)
        requests_log.propagate = True

    print(VERSION_STRING)
    cwd = (args.C or Path.cwd()).resolve()
    args.func(args, cwd)


@dataclass
class Package:
    work_dir: Path
    temp_dir: Path
    repo_root: Path
    captured_files: set[Path]
    index_system: bool
    upload_token: str | None


def upload(args, cwd):
    if bool(args.pr) != bool(args.base):
        upload_parser.error('--pr and --base go together')
    if args.pr and args.tarball_only:
        upload_parser.error('--pr needs --repo-id')

    upload_token = None
    if not args.tarball_only:
        upload_token = auth(args.upload_token_path)

    repo_root = find_repo_root(cwd).resolve()
    print('repository root directory:', repo_root)

    if args.lang == 'go':
        lang = go.Lang()
    elif args.lang == 'python':
        lang = python.Lang()
    else:
        lang = c.Lang()

    jobs_page_url = None

    with TemporaryDirectory() as td:
        td = Path(td)
        captured_files: set[Path] = set()

        tfl = Path(td, 'TERRITORY_FILE_LISTING')
        repo_files = list_repo_files(cwd)
        tfl.write_text(repo_files)
        captured_files.update(Path(cwd, p) for p in repo_files.split('\n'))

        package = Package(
            work_dir=cwd,
            temp_dir=td,
            repo_root=repo_root,
            captured_files=captured_files,
            index_system=args.system,
            upload_token=upload_token,
        )
        lang.prepare_package(package)

        if args.tarball_only:
            tarball_in = repo_root
        else:
            tarball_in = td
        tarball_path = Path(tarball_in, 'territory_upload.tar.gz')
        added = set()
        with tarfile.open(tarball_path, 'w:gz') as output:
            output.add(tfl, arcname=repo_root / 'TERRITORY_FILE_LISTING')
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
            # builds of a pull request go under its name: where one is
            # built, HEAD is often not on a branch at all
            branch = args.pr
            print(f'pull request {args.pr} into {args.base}')
        else:
            branch = str(get_branch(repo_root))
        meta = {
            'commit': get_sha(repo_root),
            'commit_message': get_commit_message(repo_root),
            'repo_root': str(repo_root),
            'index_system': args.system,
        }
        lang.add_to_meta(meta)

        print('registering build request')
        blob_size = tarball_path.stat().st_size
        intent = create_build_request(
            upload_token, args.repo_id, branch, meta, blob_size,
            base_branch=args.base)
        jobs_page_url = intent.get('jobsPageUrl')

        print('uploading')
        with tarball_path.open('rb') as f:
            resp = requests.put(intent['url'], data=f, headers=intent['extensionHeaders'])
        resp.raise_for_status()

    if jobs_page_url:
        print(f'Indexing will begin shortly. You can track build status at <{jobs_page_url}>.')


def authenticate(args, cwd):
    auth(args.upload_token_path, force_acquire=True)


parser = ArgumentParser()
parser.add_argument('-C', type=Path, help='execute in a directory', metavar='PARSEDIR')
parser.add_argument('-L', action='store_true', help='enable debug logging')
parser.add_argument('--version', action='version', version=VERSION_STRING)

subparsers = parser.add_subparsers(required=True)
sp = upload_parser = subparsers.add_parser('upload')
sp.set_defaults(func=upload)
sp.add_argument('-l', '--lang', choices=['c', 'c++', 'go', 'python'], help='Language to parse')
sp.add_argument(
    '--upload-token-path',
    type=Path,
    default=DEFAULT_UPLOAD_TOKEN_PATH)
sp.add_argument(
    '--system',
    action='store_true',
    help='collect system-wide dependencies')
repo_or_tarball = sp.add_mutually_exclusive_group(required=True)
repo_or_tarball.add_argument('--repo-id')
repo_or_tarball.add_argument(
    '--tarball-only',
    action='store_true',
    help='do not upload, create territory_upload.tar.gz output only')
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

sp = subparsers.add_parser('authenticate')
sp.set_defaults(func=authenticate)
sp.add_argument(
    '--upload-token-path',
    type=Path,
    default=DEFAULT_UPLOAD_TOKEN_PATH)

sp = subparsers.add_parser(
    'setup-claude',
    help='let Claude Code use Territory',
    description=
        'Register the Territory MCP service with Claude Code, so that it can '
        'navigate the code graph and read and draw your code maps. Run it in '
        'the checkout of the repository you work on.')
sp.set_defaults(func=setup_claude)
sp.add_argument(
    '--url',
    help=
        'address of the MCP service (default: $TERRITORY_MCP_URL, or '
        f'{DEFAULT_URL})')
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
        'the Territory repository to work on. By default the registration '
        'carries the URL of this checkout\'s origin remote and the service '
        'finds the repository indexed from it; with --scope user it carries '
        'nothing and Claude picks the repository')
sp.add_argument(
    '--replace',
    action='store_true',
    help='overwrite an existing registration in the same scope')
