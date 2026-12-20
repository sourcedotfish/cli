'''The SourceFish repository a checkout is bound to.

`sourcefish init` and `sourcefish bind` keep its id in `.sourcefish/repo.json` in
the repository's root directory, which `init` asks the user to confirm. The
other commands look for it in the directory they run in and those above, and
take the directory it is in for the root.
'''
from pathlib import Path
import json

from .git import find_repo_root


BINDING_PATH = Path('.sourcefish', 'repo.json')


def read_binding(repo_root: Path) -> dict | None:
    '''The repository the checkout at `repo_root` is bound to: its id, name and language.'''
    path = repo_root / BINDING_PATH
    try:
        binding = json.loads(path.read_text())
    except FileNotFoundError:
        return None
    except ValueError:
        raise SystemExit(f'{path} is damaged: run `sourcefish bind` to bind this checkout again.')
    if not isinstance(binding, dict) or not binding.get('id'):
        raise SystemExit(f'{path} is damaged: run `sourcefish bind` to bind this checkout again.')
    return binding


def find_bound_root(cwd: Path) -> Path | None:
    '''The nearest directory at or above `cwd` with a binding.'''
    for d in [cwd, *cwd.parents]:
        if (d / BINDING_PATH).is_file():
            return d
    return None


def find_root(cwd: Path) -> Path:
    '''The repository root for a command run in `cwd`: the bound directory, else the git checkout's.'''
    return find_bound_root(cwd) or find_repo_root(cwd)


def find_binding(cwd: Path) -> dict | None:
    '''The binding of the repository `cwd` is in; None outside of one.'''
    root = find_bound_root(cwd)
    return read_binding(root) if root else None


def write_binding(repo_root: Path, repo: dict):
    path = repo_root / BINDING_PATH
    path.parent.mkdir(exist_ok=True)
    binding = {'id': repo['id'], 'name': repo['name'], 'lang': repo.get('lang')}
    path.write_text(json.dumps(binding, indent=2) + '\n')
    print(f'This checkout is bound to {repo["name"]} ({repo["id"]}): see {path}.')
