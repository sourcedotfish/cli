'''Connecting Claude Code to Territory.

Claude Code reaches Territory through an MCP service. `territory setup-claude`
checks that the service answers, and registers its URL with `claude mcp add`
together with the repository the registration is for.
'''
from shutil import which
from subprocess import DEVNULL, PIPE, STDOUT, run
from urllib.parse import urljoin
import json
import os
import shlex

import requests

from . import __version__
from .binding import find_binding
from .git import get_origin


SERVER_NAME = 'territory'
SERVICE_NAME = 'territory-mcp'

# A placeholder until the service is hosted: nothing answers there yet.
# --url or TERRITORY_MCP_URL point at a running one.
DEFAULT_URL = 'https://mcp.source.fish/mcp'

# Tells the service which repository a request is about: an id, or the URL of
# the git remote it was indexed from.
REPO_HEADER = 'X-Territory-Repo'

WHERE = {
    'local': 'in this directory',
    'project': 'for everyone who opens this project (through .mcp.json)',
    'user': 'in all your projects',
}


def setup_claude(args, cwd):
    url = args.url or os.environ.get('TERRITORY_MCP_URL') or DEFAULT_URL
    about = check_service(url)
    print(f'MCP service: {url} ({about["name"]} {about.get("version", "")})')

    repo = repository(args, cwd)
    headers = {REPO_HEADER: repo} if repo else {}

    claude = which('claude')
    if claude is None:
        raise SystemExit(
            'The `claude` command was not found. Install Claude Code '
            '(https://claude.com/claude-code) and run this again, or add the '
            'service to the .mcp.json of your project yourself:\n\n'
            + mcp_json(url, headers))

    if args.replace:
        run([claude, 'mcp', 'remove', '--scope', args.scope, SERVER_NAME],
            cwd=cwd, stdout=DEVNULL, stderr=DEVNULL)

    add = ['mcp', 'add', '--transport', 'http', '--scope', args.scope, SERVER_NAME, url]
    for name, value in headers.items():
        add += ['--header', f'{name}: {value}']
    print('>', shlex.join(['claude', *add]))
    result = run([claude, *add], cwd=cwd, stdout=PIPE, stderr=STDOUT, text=True)
    print(result.stdout.strip())
    if result.returncode != 0:
        if 'already exists' in result.stdout:
            raise SystemExit(
                'Claude Code already has a server named '
                f'"{SERVER_NAME}" here. Run this again with --replace to '
                'overwrite it.')
        raise SystemExit(result.returncode)

    print()
    print(f'Claude Code can now use Territory {WHERE[args.scope]}.')
    if repo:
        print(f'It will work on the indexed repository that matches {repo}.')
    else:
        print('No repository is set for it: Claude picks one by the checkout it runs in.')
    print('Start `claude` and ask about the code; `/mcp` shows the connection.')
    if about.get('sign_in') == 'local':
        print('The first time it needs your maps or a private repository, it asks')
        print('you to sign in through the browser.')
    else:
        print('Note: this service expects every request to carry your Territory ID')
        print('token, which setup-claude does not arrange yet. Until it does, Claude')
        print('can read public repositories and maps only.')


def check_service(url):
    '''Make sure a Territory MCP service answers at `url`; return what it says about itself.

    A registration that points at nothing only shows up in Claude Code as
    "failed to connect", so find out now.
    '''
    about_url = urljoin(url, '.')   # the service describes itself next to its MCP endpoint
    try:
        response = requests.get(
            about_url, timeout=10, headers={'User-Agent': f'territory/{__version__}'})
    except requests.ConnectionError:
        raise SystemExit(
            f'Nothing answers at {url}.\n'
            'If the Territory MCP service is at another address, pass it '
            'with --url or set TERRITORY_MCP_URL.')
    except requests.RequestException as e:
        raise SystemExit(f'Could not reach the Territory MCP service at {url}: {e}')
    try:
        about = response.json()
    except ValueError:
        about = None
    if not isinstance(about, dict) or about.get('name') != SERVICE_NAME:
        raise SystemExit(f'What answers at {about_url} is not a Territory MCP service.')
    return about


def repository(args, cwd):
    '''What to tell the service about which repository this registration is for.'''
    if args.repo_id:
        return args.repo_id
    if args.scope == 'user':
        # One registration for every project: no single repository fits.
        return None
    binding = find_binding(cwd)
    if binding:
        return binding['id']
    origin = get_origin(cwd)
    if origin is None:
        return None
    origin = without_credentials(origin)
    # It travels as an HTTP header value.
    if not origin.isascii() or not origin.isprintable():
        return None
    return origin


def without_credentials(remote):
    '''A git remote URL without the user name and password it may carry.

    It ends up in Claude Code's configuration and in every request to the
    service, and neither should see a token.
    '''
    scheme, sep, rest = remote.partition('://')
    if not sep:
        return remote   # git@host:path or a local path: there is no password in those
    authority, slash, path = rest.partition('/')
    return f'{scheme}://{authority.rpartition("@")[2]}{slash}{path}'


def mcp_json(url, headers):
    server = {'type': 'http', 'url': url}
    if headers:
        server['headers'] = headers
    return json.dumps({'mcpServers': {SERVER_NAME: server}}, indent=2)
