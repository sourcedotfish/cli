'''What GitHub Actions says about the pull request a workflow runs for.'''
from pathlib import Path
import json
import os

# as much as the API takes; GitHub's own limits are lower or the same
MAX_TITLE = 1000
MAX_DESCRIPTION = 65536


def pull_request() -> dict | None:
    '''The pull request of the workflow run: its number, title, author (the
    login), description and url. None outside of such a run. What the event
    does not have is left out.'''
    if os.environ.get('GITHUB_EVENT_NAME') != 'pull_request':
        return None
    try:
        event = json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text(encoding='utf-8'))
        pr = event['pull_request']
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
