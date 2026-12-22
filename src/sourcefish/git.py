from pathlib import Path
from subprocess import check_output, run


def get_toplevel(dir) -> Path | None:
    '''Root of the git checkout `dir` is in; None outside of one.'''
    result = run(['git', 'rev-parse', '--show-toplevel'], cwd=dir, capture_output=True, text=True)
    return Path(result.stdout.strip()) if result.returncode == 0 else None


def find_repo_root(p):
    root = get_toplevel(p)
    if root is None:
        raise SystemExit('not a git repository')
    return root


def list_repo_files(dir) -> list[str]:
    '''The files git tracks in `dir` and below, relative to it.'''
    # -z: names as they are, not quoted
    return [f for f in check_output(['git', 'ls-files', '-z'], cwd=dir, text=True).split('\0') if f]


def get_branch(dir):
    return check_output(['git', 'rev-parse', '--abbrev-ref', 'HEAD'], cwd=dir, text=True).strip()


def get_sha(dir) -> str:
    return check_output(['git', 'rev-parse', 'HEAD'], cwd=dir, text=True).strip()


def has_changes(dir) -> bool:
    '''Whether tracked files differ from the commit checked out.'''
    return bool(check_output(['git', 'status', '--porcelain', '--untracked-files=no'], cwd=dir))


def get_commit_message(dir) -> str:
    return check_output(['git', 'log', '-1', r'--format=%B'], cwd=dir, text=True)


def get_origin(dir):
    '''URL of the `origin` remote; None without one, or outside a repository.'''
    result = run(['git', 'remote', 'get-url', 'origin'], cwd=dir, capture_output=True, text=True)
    return result.stdout.strip() or None if result.returncode == 0 else None
