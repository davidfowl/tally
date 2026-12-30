"""tally update: replacing the installed program."""

import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from tally import _version

pytestmark = pytest.mark.skipif(sys.platform == 'win32', reason='Unix install path')

NEW = '#!/bin/sh\necho "tally 9.9.9"\n'
BROKEN = '#!/bin/sh\nexit 1\n'
RELEASE = {'version': '9.9.9', 'assets': {'tally.zip': 'https://example.invalid/tally.zip'}}


@pytest.fixture
def installed(tmp_path, monkeypatch):
    """An installed binary, plus a function that sets what the download contains."""
    path = tmp_path / 'bin/tally'
    path.parent.mkdir()
    path.write_text('#!/bin/sh\necho old\n')
    path.chmod(0o755)
    monkeypatch.setattr(sys, 'frozen', True, raising=False)
    monkeypatch.setattr(sys, 'executable', str(path))
    monkeypatch.setattr(_version, 'get_platform_asset_name', lambda: 'tally.zip')

    def publish(content, name='tally'):
        def download(url, destination):
            with zipfile.ZipFile(destination, 'w') as z:
                z.writestr(name, content)
            return True
        monkeypatch.setattr(_version, 'download_file', download)
    return path, publish


def output(path):
    return subprocess.run([str(path)], capture_output=True, text=True).stdout.strip()


def test_update_replaces_the_binary_and_keeps_a_backup(installed):
    path, publish = installed
    publish(NEW)
    ok, message = _version.perform_update(RELEASE)
    assert ok, message
    assert output(path) == 'tally 9.9.9'
    assert output(path.with_suffix('.bak')) == 'old'
    assert sorted(p.name for p in path.parent.iterdir()) == ['tally', 'tally.bak']


@pytest.mark.skipif(sys.platform != 'linux', reason='only Linux refuses to write to a running program')
def test_update_while_the_program_is_running(installed):
    """It always is: 'tally update' replaces itself. This failed with 'Text file busy'."""
    path, publish = installed
    path.write_bytes(Path('/bin/bash').read_bytes())
    publish(NEW)
    running = subprocess.Popen([str(path), '-c', 'echo started; read line'],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        assert running.stdout.readline() == b'started\n'
        ok, message = _version.perform_update(RELEASE)
        assert ok, message
        assert running.poll() is None
        assert output(path) == 'tally 9.9.9'
    finally:
        running.kill()
        running.communicate()


@pytest.mark.parametrize('content,name', [(BROKEN, 'tally'), ('not a program', 'tally'), (NEW, 'other')])
def test_bad_download_leaves_the_old_version(installed, content, name):
    path, publish = installed
    publish(content, name)
    ok, message = _version.perform_update(RELEASE)
    assert not ok
    assert message
    assert output(path) == 'old'
    assert not [p for p in path.parent.iterdir() if p.name.startswith('.tally-new')]


def test_failed_download_leaves_the_old_version(installed, monkeypatch):
    path, _ = installed
    monkeypatch.setattr(_version, 'download_file', lambda url, destination: False)
    assert _version.perform_update(RELEASE) == (False, 'Download failed')
    assert output(path) == 'old'


def test_update_through_a_link_replaces_the_target(installed, tmp_path, monkeypatch):
    path, publish = installed
    link = tmp_path / 'link'
    link.symlink_to(path)
    monkeypatch.setattr(sys, 'executable', str(link))
    publish(NEW)
    assert _version.perform_update(RELEASE)[0]
    assert link.is_symlink()
    assert output(path) == 'tally 9.9.9'


def test_update_stays_in_the_old_folder(installed, tmp_path, monkeypatch):
    """Installs in ~/.tally/bin are on PATH there, so updating must not move them."""
    _, publish = installed
    old = tmp_path / '.tally/bin/tally'
    old.parent.mkdir(parents=True)
    old.write_text('#!/bin/sh\necho old\n')
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setattr(sys, 'executable', str(old))
    publish(NEW)
    assert _version.perform_update(RELEASE)[0]
    assert output(old) == 'tally 9.9.9'
    assert not (tmp_path / '.local').exists()


def test_default_install_path(monkeypatch, tmp_path):
    monkeypatch.setenv('HOME', str(tmp_path))
    assert _version.get_install_path() == tmp_path / '.local/bin/tally'


def test_library_paths_are_restored_for_the_check(tmp_path, monkeypatch):
    probe = tmp_path / 'probe'
    probe.write_text('#!/bin/sh\n[ "$LD_LIBRARY_PATH" = mine ] && [ "$PYINSTALLER_RESET_ENVIRONMENT" = 1 ]\n')
    probe.chmod(0o755)
    monkeypatch.setenv('LD_LIBRARY_PATH', '/tmp/_MEI123')
    monkeypatch.setenv('LD_LIBRARY_PATH_ORIG', 'mine')
    assert _version._binary_runs(probe)
