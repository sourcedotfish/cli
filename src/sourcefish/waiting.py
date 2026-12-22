'''Waiting for the code sent to be indexed.'''
from pathlib import Path
from urllib.parse import quote
import time

import requests

from . import github
from .api_client import ApiError, InvalidToken, TokenError, auth, build_request_state
from .endpoints import app_url

POLL_INTERVAL_S = 5
# how long the API may fail to say how the build is doing
MAX_SILENCE_S = 300


def wait_for_build(request_id: str, token: str, token_path: Path | None, jobs_page_url: str | None):
    '''Prints how the build goes and returns when it can be opened. Exits with
    an error if the build fails.'''
    at = f' See <{jobs_page_url}>.' if jobs_page_url else ''
    print('Waiting for the code to be indexed. You can stop waiting with Ctrl-C: indexing goes on.', flush=True)
    shown = None
    heard = time.monotonic()
    renewed = False
    try:
        while True:
            try:
                build = build_request_state(request_id, token)
                heard = time.monotonic()
                renewed = False
            except InvalidToken:
                # a sign-in's token lasts an hour
                if renewed:
                    raise
                token = auth(token_path)
                renewed = True
                continue
            except TokenError:
                raise
            except (ApiError, requests.RequestException) as e:
                if time.monotonic() - heard > MAX_SILENCE_S:
                    raise SystemExit(f'Gave up waiting: SourceFish does not say how the build is doing ({e}).{at}')
                build = None

            if build:
                if build['state'] == 'failed':
                    if jobs_page_url:
                        # the page opens at this build
                        jobs_page_url += f"?build={build['build_id']}"
                        at = f' See <{jobs_page_url}>.'
                    github.add_to_summary(f"Indexing failed: {build['status']}.", 'Build status', jobs_page_url)
                    raise SystemExit(f"Indexing failed: {build['status']}.{at}")
                if build['state'] == 'ready':
                    branch = quote(build['branch'], safe='')
                    map_url = f"{app_url()}/maps/local/{build['repo_id']}/{branch}/{build['build_id']}"
                    print(f'Indexed: <{map_url}>')
                    github.add_to_summary('The code is indexed.', 'Open the map', map_url)
                    return
                if build['status'] != shown:
                    shown = build['status']
                    print(f'  {shown}', flush=True)
            time.sleep(POLL_INTERVAL_S)
    except KeyboardInterrupt:
        raise SystemExit(f'\nNot waiting any longer; indexing goes on.{at}')
