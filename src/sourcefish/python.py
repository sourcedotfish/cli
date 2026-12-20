from os import environ
from pathlib import Path
from subprocess import check_call
import sys


class Lang:
    def prepare_package(self, package):
        self.package = package
        self.uim_dir = package.temp_dir / 'uim'
        self._run_python_scanner(package.repo_root, self.uim_dir, package.index_system)

    def add_to_tar_file(self, package, output):
        output.add(self.uim_dir, arcname=package.repo_root / '.sourcefish/uim')

    def add_to_meta(self, meta):
        meta['lang'] = 'python'

    def _run_python_scanner(self, scan_dir: Path, uim_output_dir: Path, system: bool):
        # The scanner is a dependency of this CLI, so it runs with the CLI's
        # Python (uvx gives it one of its own); it analyses the project's
        # environment: the active virtualenv, or else the repository's .venv.
        cmd = [sys.executable, '-m', 'territory_python_scanner']
        if system:
            cmd.append('--system')
        cmd.extend([
            str(scan_dir),
            str(uim_output_dir)
        ])
        env = dict(environ)
        if 'VIRTUAL_ENV' not in env and (scan_dir / '.venv').is_dir():
            env['VIRTUAL_ENV'] = str(scan_dir / '.venv')
        check_call(cmd, env=env)
