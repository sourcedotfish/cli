'''What GitHub Actions says about the run: its pull request and commit.'''
from pathlib import Path
import json
import os

import requests

# as much as the API takes; GitHub's own limits are lower or the same
MAX_TITLE = 1000
MAX_DESCRIPTION = 65536


# what the tokens that prove a run's repository are made for: the API checks it
AUDIENCE = 'https://source.fish'


def _event() -> dict:
    return json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text(encoding='utf-8'))


def commit_to_report() -> dict | None:
    '''The commit SourceFish is to report the indexing status on, with a token
    of GitHub's that says which repository the run is of. None where the
    workflow does not permit such tokens (`id-token: write`).'''
    url = os.environ.get('ACTIONS_ID_TOKEN_REQUEST_URL')
    if not url:
        return None
    try:
        # a pull request's run is of a merge commit, which GitHub shows no
        # checks of
        if os.environ.get('GITHUB_EVENT_NAME') == 'pull_request':
            sha = _event()['pull_request']['head']['sha']
        else:
            sha = os.environ['GITHUB_SHA']
        response = requests.get(
            url, params={'audience': AUDIENCE}, timeout=15,
            headers={'Authorization': f"Bearer {os.environ['ACTIONS_ID_TOKEN_REQUEST_TOKEN']}"})
        response.raise_for_status()
        return {'id_token': response.json()['value'], 'sha': sha}
    except (KeyError, OSError, ValueError, TypeError) as e:
        print('the indexing status will not be reported to GitHub:', type(e).__name__)
        return None


def pull_request() -> dict | None:
    '''The pull request of the workflow run: its number, title, author (the
    login), description and url. None outside of such a run. What the event
    does not have is left out.'''
    if os.environ.get('GITHUB_EVENT_NAME') != 'pull_request':
        return None
    try:
        pr = _event()['pull_request']
        details = {
            'number': pr.get('number'),
            'title': (pr.get('title') or '').strip()[:MAX_TITLE],
            'author': (pr.get('user') or {}).get('login'),
            'description': (pr.get('body') or '').strip()[:MAX_DESCRIPTION],
            'url': pr.get('html_url'),
        }
    except (KeyError, OSError, ValueError, TypeError, AttributeError):
        return None    # the code can be indexed without them
    return {k: v for k, v in details.items() if v} or None


def add_to_summary(text: str, link: str, url: str | None):
    '''Shows how the indexing went on the page of the workflow run.'''
    path = os.environ.get('GITHUB_STEP_SUMMARY')
    if not path:
        return
    try:
        with open(path, 'a', encoding='utf-8') as f:
            f.write(f'**SourceFish:** {text}' + (f' [{link}]({url})' if url else '') + '\n')
    except OSError:
        pass
