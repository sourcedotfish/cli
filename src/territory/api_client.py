from pathlib import Path
from socket import gethostname
from sys import exit
import os

import requests

from . import __version__
from .signin import SignInRejected, app_url, config_file, login, signed_in, write_private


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
        if 'upload token' in message:
            message += '\nRun `territory login --force` to get a new one.'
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
    return os.environ.get(
        'TERRITORY_UPLOAD_API',
        'https://maps.source.fish')


def default_upload_token_path() -> Path:
    return config_file('upload_token', app_url())


def create_upload_token(id_token: str) -> str:
    '''A new upload token of the signed-in user, named after this machine.'''
    return _request('POST', '/upload-tokens', id_token, json={'display_name': gethostname()})['upload_token']


def api_get(path: str, id_token: str | None = None):
    '''GET from the maps API, signed in or not; None where there is nothing to see.'''
    headers = {'User-Agent': f'territory/{__version__}'}
    if id_token:
        headers['Authorization'] = f'Bearer {id_token}'
    response = requests.get(_uploader_api_url() + path, headers=headers, timeout=15)
    if response.status_code in (403, 404):
        return None
    response.raise_for_status()
    return response.json()


def auth(token_path: Path | None, force_acquire=False) -> str:
    '''The upload token; one is made with the user's sign-in where there is none.'''
    token_path = token_path or default_upload_token_path()
    if not force_acquire and token_path.is_file():
        print(f'reading token from {token_path}')
        return token_path.read_text().strip()

    app = app_url()
    id_token = None
    creds = None if force_acquire else signed_in(app)
    if creds is not None:
        try:
            id_token = creds.token()
        except SignInRejected:
            pass
    if id_token is None:
        id_token = login(app).token()
    token = create_upload_token(id_token)
    print(f'storing token in {token_path}')
    write_private(token_path, token)
    return token
