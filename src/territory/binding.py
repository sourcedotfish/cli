'''The SourceFish repository a checkout is bound to.

`territory init` and `territory bind` keep its id in `.territory/repo.json` at
the root of the checkout, where the other commands look for it.
'''
from pathlib import Path
import json

from .git import find_repo_root


BINDING_PATH = Path('.territory', 'repo.json')


def read_binding(repo_root: Path) -> dict | None:
    '''The repository the checkout at `repo_root` is bound to: its id, name and language.'''
    path = repo_root / BINDING_PATH
    try:
        binding = json.loads(path.read_text())
    except FileNotFoundError:
        return None
    except ValueError:
        raise SystemExit(f'{path} is damaged: run `territory bind` to bind this checkout again.')
    if not isinstance(binding, dict) or not binding.get('id'):
        raise SystemExit(f'{path} is damaged: run `territory bind` to bind this checkout again.')
    return binding


def find_binding(cwd: Path) -> dict | None:
    '''The binding of the checkout `cwd` is in; None outside of one.'''
    try:
        repo_root = find_repo_root(cwd)
    except SystemExit:
        return None
    return read_binding(repo_root)


def write_binding(repo_root: Path, repo: dict):
    path = repo_root / BINDING_PATH
    path.parent.mkdir(exist_ok=True)
    binding = {'id': repo['id'], 'name': repo['name'], 'lang': repo.get('lang')}
    path.write_text(json.dumps(binding, indent=2) + '\n')
    print(f'This checkout is bound to {repo["name"]} ({repo["id"]}): see {path}.')
