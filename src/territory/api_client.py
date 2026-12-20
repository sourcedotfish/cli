from pathlib import Path
from sys import exit

import requests

from . import __version__
from .signin import SignInRejected, api_url, app_url, config_file, login, signed_in


def create_build_request(upload_token, repo_id, branch, meta, blob_size, base_branch=None):
    body = {
        'repo_id': repo_id,
        'branch': branch,
        'meta': meta,
        'len': blob_size,
    }
    if base_branch:
        body['base_branch'] = base_branch
    return _request('POST', '/build-request', upload_token, json=body)


def list_repos(upload_token):
    '''The repositories the user owns.'''
    return _request('GET', '/repos', upload_token, params={'f': 'owned'})


def create_repo(upload_token, spec):
    '''Register a repository; returns its id.'''
    return _request('POST', '/repos', upload_token, json=spec)['id']


def _request(method, path, token, **kwargs):
    response = requests.request(
        method,
        _uploader_api_url() + path,
        headers={
            'Authorization': f'Bearer {token}',
            'User-Agent': f'territory/{__version__}',
        },
        **kwargs)
    if not response.ok:
        print('HTTP status', response.status_code)
        message = _error_message(response)
        if token.count(':') == 2 and response.status_code in (401, 403):
            # an access token from a file
            message += ('\nThe access token given with --token-path was not accepted, or does not '
                        'allow this. Make one that does in the web app (Access tokens), or leave '
                        'the option out to use your sign-in.')
        elif 'scope' in message or 'access token' in message:
            message += '\nRun `territory login --force` to sign in again.'
        elif 'display name' in message:
            message += f' in the web app ({app_url()}), then run this again.'
        exit(message)
    return response.json()


def _error_message(response):
    try:
        body = response.json()
    except ValueError:
        return response.text
    if isinstance(body, dict) and isinstance(body.get('errors'), dict):
        return '\n'.join(str(e) for e in body['errors'].values())
    if isinstance(body, dict) and body.get('error'):
        return str(body['error'])
    return response.text


def download_resource(upload_token, resource, destination):
    uploader_api_url = _uploader_api_url()
    response = requests.get(
        uploader_api_url + '/build-resource/' + resource,
        headers={
            'Authorization': f'Bearer {upload_token}',
            'User-Agent': f'territory/{__version__}',
        })
    response.raise_for_status()
    destination.write_bytes(response.content)


def _uploader_api_url():
    return api_url()


def legacy_upload_token_path() -> Path:
    '''Where earlier versions kept the upload token they made with the sign-in.'''
    return config_file('upload_token', app_url())


def api_get(path: str, token: str | None = None):
    '''GET from the maps API, signed in or not; None where there is nothing to see.'''
    headers = {'User-Agent': f'territory/{__version__}'}
    if token:
        headers['Authorization'] = f'Bearer {token}'
    response = requests.get(_uploader_api_url() + path, headers=headers, timeout=15)
    if response.status_code in (403, 404):
        return None
    response.raise_for_status()
    return response.json()


def auth(token_path: Path | None) -> str:
    '''What to authorize API requests with: the upload token in `token_path`
    if given, else the user's sign-in (signing in if need be).'''
    if token_path:
        print(f'reading token from {token_path}')
        return token_path.read_text().strip()
    app = app_url()
    creds = signed_in(app)
    if creds is not None:
        try:
            return creds.token()
        except SignInRejected:
            pass
    return login(app).token()
