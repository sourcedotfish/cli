'''Registering a repository on SourceFish, or picking one of yours, for a checkout.'''
from collections import Counter
from pathlib import Path
from subprocess import DEVNULL, CalledProcessError, check_output
from urllib.parse import quote
import json
import re

import requests

from .api_client import api_get, auth, create_repo, find_commit, latest_build, list_repos
from .binding import find_bound_root, find_root, read_binding, write_binding
from .c import compile_databases
from .claude_code import without_credentials
from .git import get_branch, get_origin, get_sha, get_toplevel, list_repo_files
from .endpoints import app_url
from .signin import SignInRejected, signed_in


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
    token = auth(args.token_path)
    taken = {r['name']: r['id'] for r in list_repos(token)}

    def value(given, question, default, parse):
        '''The value given on the command line, else the answer, else (with --yes) the default.'''
        try:
            if given is not None:
                return parse(given)
            if args.yes:
                return parse(default or '')
        except ValueError as e:
            raise SystemExit(f'{question}: {e}')
        return ask(question, default, parse)

    if not args.yes:
        print('Registering a new repository on SourceFish. Press Enter to accept the value in brackets.')

    def check_root(answer):
        root = (cwd / Path(answer).expanduser()).resolve()
        if not root.is_dir() or get_toplevel(root) is None:
            raise ValueError(f'{root} is not a directory in a git repository.')
        return root
    repo_root = value(args.root, 'Repository root directory', str(default_root), check_root)

    bound = read_binding(repo_root)
    if bound:
        already = f'{repo_root} is bound to {bound.get("name")} ({bound["id"]}) already.'
        if args.yes:
            raise SystemExit(
                f'{already} `sourcefish status` shows it; without --yes you can register '
                'a new repository anyway.')
        if not confirm(f'{already} Register a new repository anyway?', default=False):
            return

    origin = get_origin(repo_root)
    origin = without_credentials(origin) if origin else None
    origin = value(
        args.origin,
        "Origin ('-' for none)" if origin else 'Origin (Enter for none)',
        origin,
        lambda answer: None if answer in ('', '-') else without_credentials(answer))

    def check_name(answer):
        if not NAME_RE.fullmatch(answer):
            raise ValueError('Use up to 30 letters, digits, "-" and "_".')
        if answer in taken:
            raise ValueError(
                f'You have a repository named {answer} already ({taken[answer]}). Choose '
                f'another name, or run `sourcefish bind {answer}` to use that one.')
        return answer
    name = value(args.name, 'Repository name', default_name(repo_root, origin), check_name)

    def check_lang(answer):
        answer = answer.lower()
        if answer == 'c++':
            answer = 'c'
        if answer not in LANGS:
            raise ValueError(f'Choose one of: {", ".join(LANGS)}.')
        return answer
    lang = value(args.lang, f'Language ({", ".join(LANGS)})', guess_lang(repo_root), check_lang)

    def check_visibility(answer):
        if answer.lower() not in ('public', 'private'):
            raise ValueError('Choose public or private.')
        return answer.lower() == 'public'
    public = value(args.visibility, 'Visibility (public, private)', 'public', check_visibility)

    if not args.yes:
        print()
        if public:
            print('Anyone can browse the code you index into a public repository.')
        else:
            print('Only you can see a private repository.')
        summary = ', '.join([lang, 'public' if public else 'private', *([origin] if origin else [])])
        if not confirm(f'Register {name} ({summary}) from {repo_root}?', default=True):
            return

    spec = {'name': name, 'public': public, 'manual': True, 'lang': lang}
    if origin:
        spec['origin'] = origin
    repo_id = create_repo(token, spec)
    print(f'Registered {name}.')
    write_binding(repo_root, {'id': repo_id, 'name': name, 'lang': lang})
    print('Run `sourcefish index` to index the code.')


def bind(args, cwd):
    repo_root = find_root(cwd).resolve()
    token = auth(args.token_path)
    repos = list_repos(token)

    if args.name:
        matches = [r for r in repos if r['name'] == args.name] or \
                  [r for r in repos if r['id'] == args.name]
        if not matches:
            raise SystemExit(
                f'You have no repository named {args.name} on SourceFish. '
                '`sourcefish bind` without a name lists yours.')
        if len(matches) > 1:
            raise SystemExit(
                f'Several of your repositories are named {args.name}. Bind one by its id:\n'
                + '\n'.join(describe(r) for r in matches))
        repo, = matches
    else:
        if not repos:
            raise SystemExit(
                'You have no repositories on SourceFish yet: '
                '`sourcefish init` registers this one.')
        print('Your repositories on SourceFish:')
        for i, r in enumerate(repos, 1):
            print(f'{i:4}. {describe(r)}')

        def pick(answer):
            if not (answer.isdigit() and 1 <= int(answer) <= len(repos)):
                raise ValueError(f'Enter a number from 1 to {len(repos)}.')
            return repos[int(answer) - 1]
        repo = ask('Repository to bind this checkout to', None, pick)

    write_binding(repo_root, repo)
    print('Run `sourcefish index` to index the code.')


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


def language_counts(repo_root: Path) -> Counter:
    '''How many files of the repository are in each language the indexer knows.'''
    counts = Counter(
        EXTENSION_LANGS.get(Path(f).suffix.lower())
        for f in list_repo_files(repo_root))
    counts.pop(None, None)
    return counts


def guess_lang(repo_root: Path):
    '''The language most of the files in the repository are in.'''
    counts = language_counts(repo_root)
    return counts.most_common(1)[0][0] if counts else 'c'


def status(args, cwd):
    info = checkout_status(cwd)
    if args.json:
        print(json.dumps(info, indent=2))
        return

    repo = info['repository']
    print('Repository:', f"{repo['name']} ({repo['id']}) [{repo.get('lang') or '?'}]" if repo
          else 'none: this checkout is not bound to a SourceFish repository')
    print('Root directory:', info['root'])
    changes = info['uncommitted_changes']
    print('Branch:', f"{info['branch']} at {(info['commit'] or 'no commit')[:12]}"
          + (f' ({changes} files with uncommitted changes)' if changes else ''))
    indexed = info['indexed']
    if repo:
        if indexed is None:
            print('Indexed: nothing of this branch')
        else:
            behind = indexed.get('commits_behind')
            where = ('the current commit' if indexed['commit'] == info['commit']
                     else f'{behind} commits behind' if behind else 'another commit')
            if indexed['branch'] != info['branch']:
                where += f", as branch {indexed['branch']}"
            if indexed['base_branch']:
                where += f" (pull request into {indexed['base_branch']})"
            print(f"Indexed: {indexed['commit'][:12]} \"{indexed['commit_message']}\", {where}")
    print('Languages:', ', '.join(f'{lang} {n}' for lang, n in info['languages'].items()) or 'none found')
    if 'compilation_databases' in info:
        print('Compilation databases:', ', '.join(info['compilation_databases']) or 'none')
    if info['signed_in_as']:
        print('Signed in as', info['signed_in_as'])
    else:
        print('Not signed in')
    if info['next_steps']:
        print('Next:')
        for step in info['next_steps']:
            print('  -', step)


def checkout_status(cwd) -> dict:
    root = find_bound_root(cwd) or get_toplevel(cwd)
    if root is None:
        raise SystemExit('not a git repository')
    root = root.resolve()
    binding = read_binding(root)
    origin = get_origin(root)
    try:
        commit = get_sha(root)
    except CalledProcessError:
        commit = None   # no commits yet
    creds = signed_in(app_url())
    info = {
        'root': str(root),
        'repository': binding,
        'branch': get_branch(root),
        'commit': commit,
        'origin': without_credentials(origin) if origin else None,
        'uncommitted_changes': len(check_output(
            ['git', 'status', '--porcelain', '--untracked-files=no'], cwd=root, text=True).splitlines()),
        'languages': dict(language_counts(root).most_common()),
        'signed_in_as': creds.user_name if creds else None,
        'indexed': None,
    }
    lang = (binding or {}).get('lang') or guess_lang(root)
    if lang == 'c':
        info['compilation_databases'] = [str(db.relative_to(root)) for db in compile_databases(root)]

    steps = []
    if binding is None:
        steps.append(
            'Register this repository with `sourcefish init` (it asks for the root directory, '
            'name, language and visibility; with --yes and --name, --lang, --public or '
            '--private it asks nothing), or bind it to one you have: `sourcefish bind NAME`.')
    else:
        try:
            token = creds.token() if creds else None
        except (SignInRejected, requests.RequestException):
            token = None
        branch, latest = info['branch'], latest_build(binding['id'], info['branch'], token)
        if commit and (latest is None or latest.get('commit') != commit):
            # the commit may be there under another name, as a pull request's is
            branch, latest = find_commit(binding['id'], commit, token) or (branch, latest)
        if latest is None and api_get(f"/repos/{quote(binding['id'], safe='')}", token) is None:
            info['repository_missing'] = True
            steps.append(
                f"The bound repository {binding['id']} is gone, or not visible to you: bind "
                'another with `sourcefish bind`, or register one with `sourcefish init`.')
        elif latest:
            info['indexed'] = indexed = {
                'branch': branch,
                'base_branch': latest.get('base_branch'),
                'build': latest['id'],
                'commit': latest.get('commit') or '',
                'commit_message': (latest.get('commit_message') or '').strip().split('\n')[0],
                'commits_behind': commits_behind(root, latest.get('commit')),
            }
            if indexed['commit'] != commit:
                steps.append('The current commit is not indexed: `sourcefish index` sends it.')
            elif branch != info['branch']:
                steps.append(
                    f'The current commit is indexed already, as branch {branch}: select that '
                    'branch in SourceFish. There is no need to index it again.')
        else:
            steps.append(
                f"Nothing of branch {info['branch']} is indexed: `sourcefish index` sends it. "
                'If you have just done that, indexing takes a few minutes.')
    if info.get('compilation_databases') == []:
        steps.append(
            'C and C++ need a compile_commands.json somewhere in the repository: generate one, '
            'e.g. with CMake (-DCMAKE_EXPORT_COMPILE_COMMANDS=ON) or `bear -- make`.')
    if creds is None:
        steps.append('Sign in: `sourcefish login` (init, bind and index need it, and it shows private repositories).')
    info['next_steps'] = steps
    return info


def commits_behind(root: Path, commit: str | None) -> int | None:
    if not commit:
        return None
    try:
        return int(check_output(
            ['git', 'rev-list', '--count', f'{commit}..HEAD'], cwd=root, text=True, stderr=DEVNULL))
    except (CalledProcessError, ValueError):
        return None    # not in this checkout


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
