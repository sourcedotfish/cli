'''The SourceFish API.

An error answer is raised as an ApiError. Where the API says, with a
`WWW-Authenticate: Bearer` challenge (RFC 6750), that the token is the
problem, it is a TokenError: InvalidToken or InsufficientScope.
'''
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote
import os
import re

import requests

from . import __version__
from .endpoints import api_url, app_url
from .signin import SignInRejected, login, signed_in


class ApiError(Exception):
    '''An error answer of the API: its HTTP `status` and `message`, and for a
    request the API found invalid, its complaints by field in `fields`.'''

    def __init__(self, status: int, message: str, fields: dict[str, str] | None = None):
        super().__init__(message)
        self.status = status
        self.message = message
        self.fields = fields or {}

    @staticmethod
    def from_response(response: requests.Response) -> 'ApiError':
        message, fields = _error_body(response)
        challenge = _bearer_challenge(response)
        error = challenge.get('error')
        if response.status_code == 401 or error == 'invalid_token':
            return InvalidToken(response.status_code, message)
        if error == 'insufficient_scope':
            return InsufficientScope(
                response.status_code, message, challenge.get('scope', '').split())
        return ApiError(response.status_code, message, fields)


class TokenError(ApiError):
    '''The token the request was made with is the problem.'''


class InvalidToken(TokenError):
    '''The token is malformed, expired or revoked.'''


class InsufficientScope(TokenError):
    '''The token is valid but does not allow the request. `scopes` are those
    the API names, any of which would.'''

    def __init__(self, status: int, message: str, scopes: list[str]):
        super().__init__(status, message)
        self.scopes = scopes


def _error_body(response: requests.Response) -> tuple[str, dict[str, str]]:
    '''What an error answer says, and its complaints by field. The API answers
    an invalid request with {"errors": {field: complaint}}, and others with
    {"error": message} or plain text.'''
    try:
        body = response.json()
    except ValueError:
        body = None
    if isinstance(body, dict):
        if isinstance(body.get('errors'), dict):
            fields = {str(k): str(v) for k, v in body['errors'].items()}
            return '\n'.join(fields.values()), fields
        if body.get('error'):
            return str(body['error']), {}
    return response.text.strip() or response.reason or 'no message', {}


# An auth-param of a challenge. The values of RFC 6750's error and scope
# have no quotes or backslashes in them, so a quoted one needs no unescaping.
_AUTH_PARAM = re.compile(r'(\w+)\s*=\s*("[^"]*"|[^\s,]*)')


def _bearer_challenge(response: requests.Response) -> dict[str, str]:
    '''The parameters of the answer's Bearer challenge, such as
    {"error": "insufficient_scope", "scope": "code:upload"}.'''
    scheme, _, params = response.headers.get('WWW-Authenticate', '').strip().partition(' ')
    if scheme.lower() != 'bearer':
        return {}
    return {name.lower(): value.strip('"') for name, value in _AUTH_PARAM.findall(params)}


def _headers(token: str | None) -> dict[str, str]:
    headers = {'User-Agent': f'sourcefish/{__version__}'}
    if token:
        headers['Authorization'] = f'Bearer {token}'
    return headers


def _request(method, path, token, **kwargs):
    response = requests.request(method, api_url() + path, headers=_headers(token), **kwargs)
    if not response.ok:
        raise ApiError.from_response(response)
    return response.json()


def create_build_request(token, repo_id, branch, meta, blob_size, base_branch=None, github=None):
    body = {
        'repo_id': repo_id,
        'branch': branch,
        'meta': meta,
        'len': blob_size,
    }
    if base_branch:
        body['base_branch'] = base_branch
    if github:
        body['github'] = github
    return _request('POST', '/build-request', token, json=body)


def build_request_state(request_id, token):
    '''How a build request is doing: its `state` (waiting, running, ready or
    failed), `status` in words, `repo_id`, `branch` and `build_id`.'''
    return _request('GET', f'/build-request/{request_id}', token, timeout=15)


def list_repos(token):
    '''The repositories the user owns.'''
    return _request('GET', '/repos', token, params={'f': 'owned'})


def create_repo(token, spec):
    '''Register a repository; returns its id.'''
    return _request('POST', '/repos', token, json=spec)['id']


def api_get(path: str, token: str | None = None):
    '''GET from the maps API, signed in or not; None where there is nothing
    to see: what does not exist, or is not the user's to see.'''
    response = requests.get(api_url() + path, headers=_headers(token), timeout=15)
    if response.ok:
        return response.json()
    error = ApiError.from_response(response)
    if response.status_code == 404 or (
            response.status_code == 403 and not isinstance(error, TokenError)):
        return None
    raise error


def latest_build(repo_id: str, branch: str, token: str | None = None) -> dict | None:
    '''The latest finished build of a branch; None without one.'''
    builds = api_get(f"/repos/{quote(repo_id, safe='')}/branches/{quote(branch, safe='')}/builds", token)
    return builds[0] if builds else None


def find_commit(repo_id: str, commit: str, token: str | None = None) -> tuple[str, dict] | None:
    '''A branch whose latest build is of `commit`, and that build. Pull
    requests are branches too, named by who indexed them. A branch that cannot
    be read is passed over.'''
    def latest(branch):
        try:
            return latest_build(repo_id, branch, token)
        except (ApiError, requests.RequestException):
            return None

    try:
        branches = api_get(f"/repos/{quote(repo_id, safe='')}/branches", token) or []
    except (ApiError, requests.RequestException):
        return None
    names = [b['id'] for b in branches]
    with ThreadPoolExecutor(max_workers=8) as pool:
        for name, build in zip(names, pool.map(latest, names)):
            if build and build.get('commit') == commit:
                return name, build
    return None


def auth(token_path: Path | None) -> str:
    '''What to authorize API requests with: the access token in `token_path`
    if given, or in $SOURCEFISH_TOKEN, else the user's sign-in (signing in if
    need be).'''
    if token_path:
        print(f'reading token from {token_path}')
        return token_path.read_text().strip()
    env_token = os.environ.get('SOURCEFISH_TOKEN', '').strip()
    if env_token:
        print('using the token in SOURCEFISH_TOKEN')
        return env_token
    app = app_url()
    creds = signed_in(app)
    if creds is not None:
        try:
            return creds.token()
        except SignInRejected:
            pass
    return login(app).token()
