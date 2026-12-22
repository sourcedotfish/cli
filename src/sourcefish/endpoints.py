'''Where the SourceFish services are.

For each of them an environment variable comes first, then
`.sourcefish/endpoints.json` in the directory the command runs in or the
nearest one above, then the hosted service. The VS Code plugin reads the same
file by the same rules (plugins/vscode/src/endpoints.ts in the main
repository): keep the two in step.

The file may come with a cloned repository, and we send the user's sign-in to
the addresses in it: it can only name this computer and SourceFish's own hosts.
'''
from pathlib import Path
import json
import os
import re


ENDPOINTS_PATH = Path('.sourcefish', 'endpoints.json')

DEFAULT_APP_URL = 'https://app.source.fish'
DEFAULT_API_URL = 'https://maps.source.fish'
DEFAULT_MCP_URL = 'https://mcp.source.fish/mcp'

# Whole URLs are matched rather than parsed: parsers differ on odd ones.
LOOPBACK = r'(localhost|127\.0\.0\.1|\[::1\])'
URL = re.compile(rf'(https?://{LOOPBACK}(:[0-9]{{1,5}})?|https://([a-z0-9-]+\.)+source\.fish)(/[A-Za-z0-9._~/-]*)?')
HOST = re.compile(rf'{LOOPBACK}:[0-9]{{1,5}}')

# The emulators and the resolver are for the plugin.
FORMATS = {
    'app': URL,
    'api': URL,
    'resolver': URL,
    'mcp': URL,
    'auth_emulator': HOST,
    'firestore_emulator': HOST,
}

_from_file: dict[str, str] = {}


def find_endpoints_file(cwd: Path) -> Path | None:
    for d in [cwd, *cwd.parents]:
        if (d / ENDPOINTS_PATH).is_file():
            return d / ENDPOINTS_PATH
    return None


def read_endpoints(path: Path) -> dict[str, str]:
    try:
        endpoints = json.loads(path.read_text())
    except (OSError, ValueError) as e:
        raise SystemExit(f'Cannot read {path}: {e}')
    if not isinstance(endpoints, dict):
        raise SystemExit(f'{path} is not a JSON object')
    for key, value in endpoints.items():
        if key not in FORMATS:
            raise SystemExit(f'{path}: unknown key "{key}" (known: {", ".join(FORMATS)})')
        if not isinstance(value, str) or not FORMATS[key].fullmatch(value):
            raise SystemExit(
                f'{path}: "{key}" cannot be {json.dumps(value)}. The file can only name localhost '
                'and https://*.source.fish; use an environment variable for another host.')
    return endpoints


def use_endpoints_of(cwd: Path) -> Path | None:
    '''Take the endpoints of the checkout `cwd` is in; returns the file they are in, if any.'''
    global _from_file
    path = find_endpoints_file(cwd)
    _from_file = read_endpoints(path) if path else {}
    return path


def _endpoint(variable: str, key: str, default: str) -> str:
    return (os.environ.get(variable) or _from_file.get(key) or default).rstrip('/')


def app_url() -> str:
    '''The web app to sign in through.'''
    return _endpoint('SOURCEFISH_APP_URL', 'app', DEFAULT_APP_URL)


def api_url() -> str:
    '''The SourceFish API, which is also where its authorization server is.'''
    return _endpoint('SOURCEFISH_UPLOAD_API', 'api', DEFAULT_API_URL)


def mcp_url() -> str:
    return _endpoint('SOURCEFISH_MCP_URL', 'mcp', DEFAULT_MCP_URL)
