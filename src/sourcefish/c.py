from dataclasses import dataclass
from multiprocessing import cpu_count
from multiprocessing.pool import Pool
from os import environ, walk
from pathlib import Path
from subprocess import DEVNULL, PIPE, run
import json
import os.path
import re
import shlex

import tqdm


class Lang:
    def prepare_package(self, package):
        databases = find_compile_commands(package.repo_root, package.work_dir)
        cc_data = merge_compile_commands(databases)
        if not cc_data:
            raise SystemExit('no compile commands for files that exist')
        cc_files = collect_details(package.temp_dir, cc_data)
        package.captured_files.update(cc_files)
        # the merged commands take the place of the first database, where the
        # builder reads them
        self.cc_path = databases[0]
        # where git tracks it, the original would follow it into the tarball
        package.captured_files.discard(self.cc_path)
        self.gen_ccs_path = Path(package.temp_dir, 'compile_commands.json')
        with self.gen_ccs_path.open('w') as f:
            json.dump(cc_data, f, indent=4)

    def add_to_tar_file(self, package, output):
        output.add(self.gen_ccs_path, arcname=self.cc_path)

    def add_to_meta(self, meta):
        meta['compile_commands_dir'] = str(self.cc_path.parent)
        meta['lang'] = 'c'


def compile_databases(repo_root: Path) -> list[Path]:
    '''Every compile_commands.json in the repository.'''
    found = []
    for dir, subdirs, files in walk(repo_root):
        subdirs[:] = sorted(d for d in subdirs if d != '.git')
        if 'compile_commands.json' in files:
            found.append(Path(dir, 'compile_commands.json'))
    return found


def find_compile_commands(repo_root: Path, work_dir: Path) -> list[Path]:
    '''Every compile_commands.json in the repository: first those in `work_dir`
    and above it, the nearest first, then the others, the shallowest first.'''
    found = compile_databases(repo_root)
    if not found:
        raise SystemExit(f'no compile_commands.json in {repo_root}')

    def order(db):
        if work_dir.is_relative_to(db.parent):
            return (0, -len(db.parts), str(db))
        return (1, len(db.parts), str(db))
    found.sort(key=order)
    for db in found:
        print('compilation database:', db)
    return found


def merge_compile_commands(databases: list[Path]) -> list[dict]:
    '''The commands of all the databases for files that exist. A file that
    several databases compile is taken from the first of them.'''
    merged = []
    taken = set()
    for db in databases:
        try:
            commands = read_compile_commands(db)
        except (OSError, ValueError, AttributeError, KeyError, TypeError) as e:
            print(f'skipping {db}: {e!r}')
            continue
        files = set()
        skipped = 0
        for cmd in commands:
            source = Path(os.path.normpath(Path(cmd['directory'], cmd['file'])))
            if source in taken or not source.is_file():
                skipped += 1
                continue
            files.add(source)
            merged.append(cmd)
        taken |= files
        if skipped:
            print(f'{db}: skipped {skipped} of {len(commands)} commands, for files that '
                  'are missing or compiled by an earlier database')
    return merged


def read_compile_commands(cc_path):
    with cc_path.open('r') as f:
        cc_data = json.load(f)

    for cc in cc_data:
        # a relative directory is relative to the database's
        cc['directory'] = str(Path(cc_path.parent, cc.get('directory', '.')))
        try:
            cmd_str = cc.pop('command')
        except KeyError:
            continue
        cc['arguments'] = shlex.split(cmd_str)

    return cc_data


def collect_details(tmp_dir, cc_data):
    if 'CORES' in environ:
        procs = int(environ['CORES'])
    else:
        procs = cpu_count() * 2

    with \
            Pool(procs) as pool, \
            tqdm.tqdm(total=len(cc_data), desc='collecting compilation details') as progr:
        dep_paths = set()
        def _cb(details):
            idx, paths, arguments = details
            dep_paths.update(paths)
            cc_data[idx]['arguments'] = arguments
            progr.update(1)
        def _ecb(e):
            print('error:', e)
            progr.update(1)
        for i, cmd in enumerate(cc_data):
            p = Path(cmd['directory'], cmd['file'])
            dep_paths.add(p)
            pool.apply_async(
                _query_details,
                (i, tmp_dir, cmd),
                {},
                callback=_cb,
                error_callback=_ecb)
        pool.close()
        pool.join()

    return dep_paths


def remove_arg(arguments, key, count, prefix=False):
    res = []
    fi = 0
    while fi < len(arguments):
        arg = arguments[fi]

        if arg == key:
            fi += count

        elif  (prefix and arg.startswith(key)):
            fi += 1

        else:
            res.append(arg)
            fi += 1

    return res


@dataclass
class Vee:
    target: str | None = None
    angle_bracket_include_paths: list[str] | None = None


def parse_vee(text) -> Vee:
    vee = Vee()
    m = re.search('^Target: (.+)$', text, re.MULTILINE)
    if m:
        vee.target = m.group(1)

    m = re.search(r'#include <\.\.\.> search starts here:\n((^ .*\n)*)', text, re.MULTILINE)
    if m:
        vee.angle_bracket_include_paths = re.findall(r'^ (.*?)(?: \(framework directory|headermap\)\n|\n)', m.group(1), re.MULTILINE)
    return vee


def _query_details(index: int, tmp_dir: Path, compilation_command):
    q_arguments = compilation_command['arguments'][:]

    q_arguments = remove_arg(q_arguments, '-c', 1)
    q_arguments = remove_arg(q_arguments, '-M', 1)
    q_arguments = remove_arg(q_arguments, '-MD', 1)
    q_arguments = remove_arg(q_arguments, '-MM', 1)
    q_arguments = remove_arg(q_arguments, '-MMD', 1)
    q_arguments = remove_arg(q_arguments, '-o', 2, prefix=True)
    q_arguments = remove_arg(q_arguments, '-MF', 2, prefix=True)

    deps_dir = tmp_dir / 'deps'
    deps_dir.mkdir(parents=True, exist_ok=True)
    # one per command: a file may be compiled by several
    deps_file = deps_dir / f'{index}.d'

    q_arguments = [q_arguments[0], '-E', '-MD', '-MF' + str(deps_file), *q_arguments[1:], '-v', '-o', '/dev/null', '-Wno-error']
    completion = run(
        q_arguments,
        cwd=compilation_command['directory'],
        stderr=PIPE,
        stdin=DEVNULL,
        text=True)

    arguments = compilation_command['arguments'][:]
    vd = parse_vee(completion.stderr)
    if vd.target is not None:
        arguments[1:1] = ['-target', vd.target]

    if vd.angle_bracket_include_paths:
        arguments = remove_arg(arguments, '-I', 2, prefix=True)
        arguments = remove_arg(arguments, '--include-directory', 2)
        arguments = remove_arg(arguments, '--include-directory=', 1, prefix=True)
        arguments = remove_arg(arguments, '-cxx-isystem', 2, prefix=True)
        arguments = remove_arg(arguments, '-ibuiltininc', 1)
        arguments = remove_arg(arguments, '-iframework', 2, prefix=True)
        arguments = remove_arg(arguments, '-iframeworkwithsysroot', 2, prefix=True)
        arguments = remove_arg(arguments, '--stdlib++-isystem', 2, prefix=True)
        arguments = remove_arg(arguments, '-isystem', 2, prefix=True)
        arguments = remove_arg(arguments, '-M', 1)
        arguments = remove_arg(arguments, '-MD', 1)
        arguments = remove_arg(arguments, '-MM', 1)
        arguments = remove_arg(arguments, '-MMD', 1)
        arguments = remove_arg(arguments, '-MF', 2, prefix=True)

        incs = [f'-I{dir}' for dir in vd.angle_bracket_include_paths]
        arguments[1:1] = ['-nostdinc', *incs]

    if deps_file.exists():
        deps_text = deps_file.read_text()
        deps_file.unlink()
        try:
            _target, deps = deps_text.split(':', 1)
        except Exception as e:
            print('failed to read dependencies:', deps_text, e)
            return index, set(), arguments
        lines = [l.rstrip('\\') for l in deps.splitlines()]
        files = shlex.split(' '.join(lines))

        return index, {Path(compilation_command['directory'], f) for f in files}, arguments
    else:
        print('no dependencies recorded for', compilation_command['file'])

    if completion.returncode != 0:
        print(completion.stderr)
    return index, set(), arguments
