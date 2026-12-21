from os import environ
from pathlib import Path
from subprocess import check_call


GO_SCANNER_PACKAGE = 'github.com/sourcedotfish/territory-go-scanner/cmd/territory-go-scanner@main'


class Lang:
    def prepare_package(self, package):
        self.package = package
        self.uim_dir = package.temp_dir / 'uim'
        self._run_go_scanner(package.repo_root, self.uim_dir, package.index_system)

    def add_to_tar_file(self, package, output):
        output.add(self.uim_dir, arcname=package.repo_root / '.sourcefish/uim')

    def add_to_meta(self, meta):
        meta['lang'] = 'go'

    def _run_go_scanner(self, scan_dir: Path, uim_output_dir: Path, system: bool):
        # GOSCAN_DIR: a checkout of the scanner to run instead of the published one
        scanner_dir = environ.get('GOSCAN_DIR')
        if scanner_dir:
            cmd = ['go', 'run', './cmd/territory-go-scanner']
        else:
            cmd = ['go', 'run', GO_SCANNER_PACKAGE]
        if system:
            cmd.append('--system')
        cmd.extend([
            str(scan_dir.resolve()),
            str(uim_output_dir.resolve())
        ])
        check_call(cmd, cwd=scanner_dir or None)
