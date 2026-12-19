'''Registering a repository on SourceFish, or picking one of yours, for a checkout.'''
from collections import Counter
from pathlib import Path
import re

from .api_client import auth, create_repo, list_repos
from .binding import find_root, read_binding, write_binding
from .claude_code import without_credentials
from .git import get_origin, get_toplevel, list_repo_files


LANGS = ['c', 'go', 'python']

# what the service accepts as a repository name
NAME_RE = re.compile(r'[a-z0-9_-]{1,30}', re.IGNORECASE)

EXTENSION_LANGS = {
    '.c': 'c', '.h': 'c', '.cc': 'c', '.cpp': 'c', '.cxx': 'c', '.hh': 'c', '.hpp': 'c',
    '.go': 'go',
    '.py': 'python',
}


def init(args, cwd):
    default_root = find_root(cwd).resolve()
    upload_token = auth(args.upload_token_path)
    taken = {r['name']: r['id'] for r in list_repos(upload_token)}

    print('Registering a new repository on SourceFish. Press Enter to accept the value in brackets.')

    def check_root(answer):
        root = (cwd / Path(answer).expanduser()).resolve()
        if not root.is_dir() or get_toplevel(root) is None:
            raise ValueError(f'{root} is not a directory in a git repository.')
        return root
    repo_root = ask('Repository root directory', str(default_root), check_root)

    bound = read_binding(repo_root)
    if bound and not confirm(
            f'{repo_root} is bound to {bound.get("name")} ({bound["id"]}) already. '
            'Register a new repository anyway?', default=False):
        return

    origin = get_origin(repo_root)
    origin = without_credentials(origin) if origin else None
    origin = ask(
        "Origin ('-' for none)" if origin else 'Origin (Enter for none)',
        origin,
        lambda answer: None if answer in ('', '-') else without_credentials(answer))

    def check_name(answer):
        if not NAME_RE.fullmatch(answer):
            raise ValueError('Use up to 30 letters, digits, "-" and "_".')
        if answer in taken:
            raise ValueError(
                f'You have a repository named {answer} already ({taken[answer]}). Choose '
                f'another name, or stop and run `territory bind {answer}` to use that one.')
        return answer
    name = ask('Repository name', default_name(repo_root, origin), check_name)

    def check_lang(answer):
        answer = answer.lower()
        if answer == 'c++':
            answer = 'c'
        if answer not in LANGS:
            raise ValueError(f'Choose one of: {", ".join(LANGS)}.')
        return answer
    lang = ask(f'Language ({", ".join(LANGS)})', guess_lang(repo_root), check_lang)

    print()
    print('Repositories on SourceFish are public: anyone can browse the code you index.')
    if not confirm(f'Register {name} ({lang}{", " + origin if origin else ""})?', default=True):
        return

    spec = {'name': name, 'public': True, 'manual': True, 'lang': lang}
    if origin:
        spec['origin'] = origin
    repo_id = create_repo(upload_token, spec)
    print(f'Registered {name}.')
    write_binding(repo_root, {'id': repo_id, 'name': name, 'lang': lang})
    print('Run `territory index` to index the code.')


def bind(args, cwd):
    repo_root = find_root(cwd).resolve()
    upload_token = auth(args.upload_token_path)
    repos = list_repos(upload_token)

    if args.name:
        matches = [r for r in repos if r['name'] == args.name] or \
                  [r for r in repos if r['id'] == args.name]
        if not matches:
            raise SystemExit(
                f'You have no repository named {args.name} on SourceFish. '
                '`territory bind` without a name lists yours.')
        if len(matches) > 1:
            raise SystemExit(
                f'Several of your repositories are named {args.name}. Bind one by its id:\n'
                + '\n'.join(describe(r) for r in matches))
        repo, = matches
    else:
        if not repos:
            raise SystemExit(
                'You have no repositories on SourceFish yet: '
                '`territory init` registers this one.')
        print('Your repositories on SourceFish:')
        for i, r in enumerate(repos, 1):
            print(f'{i:4}. {describe(r)}')

        def pick(answer):
            if not (answer.isdigit() and 1 <= int(answer) <= len(repos)):
                raise ValueError(f'Enter a number from 1 to {len(repos)}.')
            return repos[int(answer) - 1]
        repo = ask('Repository to bind this checkout to', None, pick)

    write_binding(repo_root, repo)
    print('Run `territory index` to index the code.')


def describe(repo):
    parts = [repo['name'], f'[{repo.get("lang") or "?"}]', repo.get('origin'), f'({repo["id"]})']
    return '  '.join(p for p in parts if p)


def default_name(repo_root: Path, origin: str | None):
    '''A repository name from the origin's last path element, or the directory.'''
    if origin:
        base = re.split(r'[/:]', origin.rstrip('/'))[-1].removesuffix('.git')
    else:
        base = repo_root.name
    name = re.sub(r'[^a-z0-9_-]+', '-', base, flags=re.IGNORECASE).strip('-')[:30]
    return name or None


def guess_lang(repo_root: Path):
    '''The language most of the files in the repository are in.'''
    counts = Counter(
        EXTENSION_LANGS.get(Path(f).suffix.lower())
        for f in list_repo_files(repo_root).splitlines())
    counts.pop(None, None)
    return counts.most_common(1)[0][0] if counts else 'c'


def ask(question, default, parse):
    '''Ask until `parse` accepts the answer; it raises ValueError saying what is wrong.'''
    while True:
        answer = _input(f'{question} [{default}]: ' if default else f'{question}: ').strip()
        try:
            return parse(answer or default or '')
        except ValueError as e:
            print(e)


def confirm(question, default):
    answer = _input(f'{question} [{"Y/n" if default else "y/N"}] ').strip().lower()
    return answer.startswith('y') if answer else default


def _input(prompt):
    try:
        return input(prompt)
    except EOFError:
        raise SystemExit('\nNo answer: stopping.')
