'''Connecting Claude Code to Territory.

Claude Code reaches Territory through an MCP service. `territory setup-claude`
signs the user in, checks that the service answers, and registers its URL with
`claude mcp add-json` together with a command Claude Code runs whenever it
connects: `territory mcp-headers`, which prints the user's current ID token and
the repository of the checkout Claude Code runs in.
'''
from shutil import which
from subprocess import DEVNULL, PIPE, STDOUT, SubprocessError, run
from urllib.parse import urljoin
import json
import os
import shlex
import sys

import requests

from . import __version__
from .binding import find_binding
from .git import get_origin
from .signin import DEFAULT_APP_URL, SignInRejected, app_url, login, signed_in


SERVER_NAME = 'territory'
SERVICE_NAME = 'territory-mcp'

# A placeholder until the service is hosted: nothing answers there yet.
# --url or TERRITORY_MCP_URL point at a running one.
DEFAULT_URL = 'https://mcp.source.fish/mcp'

# Tells the service which repository a request is about: an id, or the URL of
# the git remote it was indexed from.
REPO_HEADER = 'X-Territory-Repo'
# How to run this CLI, for the service to tell the agent.
CLI_HEADER = 'X-Territory-CLI'

WHERE = {
    'local': 'in this directory',
    'project': 'for everyone who opens this project (through .mcp.json)',
    'user': 'in all your projects',
}


def setup_claude(args, cwd):
    url = args.url or os.environ.get('TERRITORY_MCP_URL') or DEFAULT_URL
    about = check_service(url)
    print(f'MCP service: {url} ({about["name"]} {about.get("version", "")})')

    app = app_url()
    creds = signed_in(app)
    if creds is not None:
        try:
            creds.token()
            print('Signed in as', creds.user_name)
        except (SignInRejected, requests.RequestException):
            creds = None
    if creds is None:
        login(app)

    # TERRITORY_CLI: how to run the CLI instead, such as a development checkout's
    cli = os.environ.get('TERRITORY_CLI') or default_cli()
    helper = f'{cli} mcp-headers'
    if app != DEFAULT_APP_URL:
        helper += f' --app {shlex.quote(app)}'
    if args.repo_id:
        helper += f' --repo {shlex.quote(args.repo_id)}'
    config = {'type': 'http', 'url': url, 'headers': {CLI_HEADER: cli}, 'headersHelper': helper}
    headers = try_helper(helper, cwd)

    claude = which('claude')
    if claude is None:
        raise SystemExit(
            'The `claude` command was not found. Install Claude Code '
            '(https://claude.com/claude-code) and run this again, or add the '
            'service to the .mcp.json of your project yourself:\n\n'
            + mcp_json(config))

    if args.replace:
        run([claude, 'mcp', 'remove', '--scope', args.scope, SERVER_NAME],
            cwd=cwd, stdout=DEVNULL, stderr=DEVNULL)

    add = ['mcp', 'add-json', '--scope', args.scope, SERVER_NAME, json.dumps(config)]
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
    repo = headers.get(REPO_HEADER)
    if args.scope == 'user' and not args.repo_id:
        print('No repository is set for it: Claude finds the one of the checkout it works in.')
    elif repo:
        print(f'It works on the indexed repository that matches {repo}.')
    else:
        print('This checkout is not in Territory yet: Claude can register and index it with')
        print(f'`{cli}`, or run `{cli} init` yourself.')
    print('Start `claude` and ask about the code; `/mcp` shows the connection.')


def default_cli() -> str:
    '''How Claude Code is to run this CLI: through uvx, which fetches it, or as installed here.'''
    if which('uvx'):
        return 'uvx territory'
    return shlex.join([sys.executable, '-m', 'territory'])


def try_helper(helper: str, cwd) -> dict:
    '''Run the header command as Claude Code will, which allows it 10 seconds.'''
    try:
        result = run(helper, shell=True, cwd=cwd, stdout=PIPE, stderr=PIPE, text=True, timeout=10)
        headers = json.loads(result.stdout)
        if result.returncode != 0 or not isinstance(headers, dict):
            raise ValueError(result.stderr.strip() or result.stdout.strip())
    except (OSError, SubprocessError, ValueError) as e:
        raise SystemExit(
            f'Claude Code is to run `{helper}` when it connects, and it does not work here: {e}')
    return headers


def mcp_headers(args, cwd):
    '''What Claude Code sends to the service, printed as JSON. It must not ask anything.'''
    headers = {}
    creds = signed_in(args.app or app_url())
    if creds is not None:
        try:
            headers['Authorization'] = f'Bearer {creds.token()}'
        except (SignInRejected, requests.RequestException) as e:
            print(f'not signed in: {e!r}', file=sys.stderr)
    repo = args.repo or checkout_repository(cwd)
    if repo:
        headers[REPO_HEADER] = repo
    print(json.dumps(headers))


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


def checkout_repository(cwd):
    '''What to tell the service about which repository `cwd` is a checkout of.'''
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


def mcp_json(config):
    return json.dumps({'mcpServers': {SERVER_NAME: config}}, indent=2)
