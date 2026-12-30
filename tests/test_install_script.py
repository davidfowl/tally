"""Runs the real install scripts in a throwaway home folder, with downloads faked."""

import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

DOCS = Path(__file__).parent.parent / 'docs'

pytestmark = pytest.mark.skipif(
    sys.platform == 'win32' or not shutil.which('unzip') or not shutil.which('bash'),
    reason='needs bash and unzip',
)

GOOD = '#!/bin/bash\necho "tally 9.9.9"\n'
BROKEN = '#!/bin/bash\necho "cannot execute" >&2\nexit 1\n'
OLD = '#!/bin/bash\necho "tally 0.1.0"\n'

FAKE_CURL = '''#!/bin/bash
[[ -n "${FAKE_OFFLINE:-}" ]] && exit 22
echo "$*" >> "$TMPDIR/requests"
if [[ "$*" == *api.github.com* ]]; then echo "rate limited" >&2; exit 22; fi
out=""
for ((i = 1; i <= $#; i++)); do
    if [[ "${!i}" == "-o" ]]; then j=$((i + 1)); out="${!j}"; fi
done
if [[ "$*" == *releases/latest* ]]; then
    printf '%s' "${FAKE_LATEST:-https://github.com/davidfowl/tally/releases/tag/v9.9.9}"
else
    [[ -n "${FAKE_DOWNLOAD_FAILS:-}" ]] && exit 22
    cp "$FAKE_ZIP" "$out"
fi
'''

FAKE_GH = '''#!/bin/bash
case "$1 $2" in
    "auth status") exit 0 ;;
    "api repos/davidfowl/tally/pulls/"*) echo 0123456789abcdef ;;
    "api "*) echo 42 ;;
    "run download")
        [[ -n "${FAKE_DOWNLOAD_FAILS:-}" ]] && exit 1
        while [[ $# -gt 0 ]]; do
            case "$1" in
                --name) name="$2" ;;
                -D) dir="$2" ;;
            esac
            shift
        done
        cp "$FAKE_ZIP" "$dir/$name.zip" ;;
esac
'''


def write_exe(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)


class Machine:
    """A fake computer: its own home folder, temp folder and fake curl and gh."""

    def __init__(self, tmp_path, script):
        self.script = script
        self.home = tmp_path / 'my home'
        self.home.mkdir()
        self.tmp = tmp_path / 'tmp'
        self.tmp.mkdir()
        self.fakes = tmp_path / 'fakes'
        write_exe(self.fakes / 'curl', FAKE_CURL)
        write_exe(self.fakes / 'gh', FAKE_GH)
        self.zip = tmp_path / 'tally.zip'
        self.publish(GOOD)

    new = property(lambda self: self.home / '.local/bin/tally')
    old = property(lambda self: self.home / '.tally/bin/tally')

    def publish(self, program):
        with zipfile.ZipFile(self.zip, 'w') as z:
            z.writestr('tally', program)

    def install(self, on_path=(), args=(), **env):
        path = os.pathsep.join([str(self.fakes), *map(str, on_path), '/usr/bin', '/bin'])
        full = {'HOME': str(self.home), 'TMPDIR': str(self.tmp), 'PATH': path,
                'FAKE_ZIP': str(self.zip), 'SHELL': '/bin/bash', **env}
        args = ['104'] if self.script == 'install-pr.sh' else args
        return subprocess.run(['bash', str(DOCS / self.script), *args],
                              env=full, capture_output=True, text=True)


@pytest.fixture(params=['install.sh', 'install-pr.sh'])
def machine(request, tmp_path):
    return Machine(tmp_path, request.param)


def run(path):
    return subprocess.run([str(path)], capture_output=True, text=True).stdout.strip()


def test_fresh_install(machine):
    result = machine.install()
    assert result.returncode == 0, result.stderr
    assert run(machine.new) == 'tally 9.9.9'
    assert 'Successfully installed' in result.stdout
    assert 'Moved tally' not in result.stdout
    assert not (machine.home / '.tally').exists()
    assert [p.name for p in machine.new.parent.iterdir()] == ['tally']


@pytest.mark.parametrize('args,version', [([], 'v9.9.9'), (['--prerelease'], 'dev')])
def test_downloads_the_right_release_without_the_rate_limited_api(tmp_path, args, version):
    """The API refuses after 60 requests an hour from one network, which failed installs."""
    machine = Machine(tmp_path, 'install.sh')
    result = machine.install(args=args)
    assert result.returncode == 0, result.stderr
    requests = (machine.tmp / 'requests').read_text()
    assert f'/davidfowl/tally/releases/download/{version}/tally-' in requests
    assert 'api.github.com' not in requests


def test_no_release_found_is_a_clear_error(tmp_path):
    machine = Machine(tmp_path, 'install.sh')
    result = machine.install(FAKE_LATEST='https://github.com/davidfowl/tally/releases')
    assert result.returncode != 0
    assert 'Could not determine latest version' in result.stderr
    assert not machine.new.exists()


def test_moves_from_old_location(machine):
    write_exe(machine.old, OLD)
    write_exe(machine.old.with_name('tally.bak'), OLD)
    result = machine.install()
    assert result.returncode == 0, result.stderr
    assert run(machine.new) == 'tally 9.9.9'
    assert not (machine.home / '.tally').exists()
    assert 'Moved tally' in result.stdout


def test_other_files_in_the_old_folder_are_kept(machine):
    write_exe(machine.old, OLD)
    (machine.home / '.tally/notes.txt').write_text('mine')
    (machine.home / '.tally/bin/helper').write_text('mine too')
    assert machine.install().returncode == 0
    assert not machine.old.exists()
    assert (machine.home / '.tally/notes.txt').read_text() == 'mine'
    assert (machine.home / '.tally/bin/helper').read_text() == 'mine too'


def test_old_copy_that_cannot_be_removed_is_only_a_warning(machine):
    write_exe(machine.old, OLD)
    write_exe(machine.fakes / 'rm',
              '#!/bin/bash\n[[ "$*" == *.tally/bin* ]] && exit 1\nexec /bin/rm "$@"\n')
    result = machine.install()
    assert result.returncode == 0, result.stderr
    assert run(machine.new) == 'tally 9.9.9'
    assert 'Could not remove the old copy' in result.stdout
    assert 'Moved tally' not in result.stdout


def test_shell_config_lines_are_not_removed(machine):
    write_exe(machine.old, OLD)
    before = ('export PATH="$HOME/go/bin:$HOME/.tally/bin:$PATH"\n'
              'alias t="$HOME/.tally/bin/tally"\n')
    rc = machine.home / '.bashrc'
    rc.write_text(before)
    assert machine.install().returncode == 0
    assert rc.read_text().startswith(before)


@pytest.mark.parametrize('failure', ['download', 'broken', 'offline'])
def test_failure_leaves_existing_installs_working(machine, failure):
    if failure == 'offline' and machine.script == 'install-pr.sh':
        pytest.skip('install-pr.sh downloads through gh')
    write_exe(machine.old, OLD)
    write_exe(machine.new, OLD)
    env = {}
    if failure == 'broken':
        machine.publish(BROKEN)
    else:
        env = {'FAKE_DOWNLOAD_FAILS': '1'} if failure == 'download' else {'FAKE_OFFLINE': '1'}
    result = machine.install(**env)
    assert result.returncode != 0
    assert 'error' in result.stderr
    assert 'Successfully' not in result.stdout
    assert run(machine.old) == 'tally 0.1.0'
    assert run(machine.new) == 'tally 0.1.0'
    assert [p.name for p in machine.new.parent.iterdir()] == ['tally']
    assert not (machine.home / '.bashrc').exists()


def test_installing_twice_adds_one_path_line(machine):
    for _ in range(2):
        assert machine.install().returncode == 0
    assert (machine.home / '.bashrc').read_text().count('.local/bin') == 1


def test_unrelated_mention_of_local_bin_does_not_skip_path_setup(machine):
    rc = machine.home / '.bashrc'
    rc.write_text('# scripts live in ~/.local/bin\n')
    assert machine.install().returncode == 0
    assert 'export PATH="$HOME/.local/bin:$PATH"' in rc.read_text().splitlines()


def test_no_config_change_when_already_on_path(machine):
    assert machine.install(on_path=[machine.new.parent]).returncode == 0
    assert not (machine.home / '.bashrc').exists()


@pytest.mark.parametrize('shell,config,line', [
    ('bash', '.bashrc', 'export PATH="$HOME/.local/bin:$PATH"'),
    ('zsh', '.zshrc', 'export PATH="$HOME/.local/bin:$PATH"'),
    ('fish', '.config/fish/config.fish', 'fish_add_path "$HOME/.local/bin"'),
    ('dash', '.profile', 'export PATH="$HOME/.local/bin:$PATH"'),
])
def test_path_line_per_shell(machine, shell, config, line):
    assert machine.install(SHELL=f'/bin/{shell}').returncode == 0
    assert line in (machine.home / config).read_text().splitlines()


def test_path_line_works_in_a_new_shell(machine):
    assert machine.install().returncode == 0
    found = subprocess.run(
        ['bash', '-c', 'source "$HOME/.bashrc"; tally version'],
        env={'HOME': str(machine.home), 'PATH': '/usr/bin:/bin'}, capture_output=True, text=True)
    assert found.stdout.strip() == 'tally 9.9.9'


@pytest.mark.parametrize('inside_home', [True, False])
def test_custom_folder(machine, tmp_path, inside_home):
    """A chosen folder gets its own PATH line, and the old copy is left alone."""
    write_exe(machine.old, OLD)
    folder = (machine.home if inside_home else tmp_path) / 'apps/bin'
    result = machine.install(INSTALL_DIR=str(folder))
    assert result.returncode == 0, result.stderr
    assert run(folder / 'tally') == 'tally 9.9.9'
    assert run(machine.old) == 'tally 0.1.0'
    shown = '$HOME/apps/bin' if inside_home else str(folder)
    assert f'export PATH="{shown}:$PATH"' in (machine.home / '.bashrc').read_text().splitlines()


@pytest.mark.parametrize('shell', ['bash', 'zsh', 'fish'])
@pytest.mark.parametrize('inside_home', [True, False])
def test_custom_folder_with_special_characters(machine, tmp_path, inside_home, shell):
    """The PATH line is code that runs in every new shell, so the folder must be escaped."""
    if not shutil.which(shell):
        pytest.skip(f'{shell} is not installed')
    odd = '/a $x "b" `touch ran` $(touch ran) \\c'
    folder = Path(str(machine.home if inside_home else tmp_path) + odd)
    result = machine.install(INSTALL_DIR=str(folder), SHELL=f'/bin/{shell}')
    assert result.returncode == 0, result.stderr
    config = {'bash': '.bashrc', 'zsh': '.zshrc', 'fish': '.config/fish/config.fish'}[shell]
    found = subprocess.run(
        [shutil.which(shell), '-c', f'source "$HOME/{config}"; tally version'], cwd=tmp_path,
        env={'HOME': str(machine.home), 'PATH': '/usr/bin:/bin'}, capture_output=True, text=True)
    assert found.stdout.strip() == 'tally 9.9.9', found.stderr
    assert not (tmp_path / 'ran').exists()


def test_old_folder_linked_to_new_one_keeps_tally(machine):
    machine.new.parent.mkdir(parents=True)
    (machine.home / '.tally').mkdir()
    machine.old.parent.symlink_to(machine.new.parent)
    assert machine.install().returncode == 0
    assert run(machine.new) == 'tally 9.9.9'


def test_replacing_a_link_leaves_its_target_alone(machine):
    """For example a tally installed with 'uv tool install'."""
    target = machine.home / 'uv/tally'
    write_exe(target, OLD)
    machine.new.parent.mkdir(parents=True)
    machine.new.symlink_to(target)
    result = machine.install()
    assert result.returncode == 0
    assert 'Replacing the link' in result.stdout
    assert run(machine.new) == 'tally 9.9.9'
    assert run(target) == 'tally 0.1.0'


def test_folder_in_the_way_is_an_error(machine):
    machine.new.mkdir(parents=True)
    result = machine.install()
    assert result.returncode != 0
    assert 'is a folder' in result.stderr
    assert list(machine.new.iterdir()) == []


def test_both_scripts_share_the_same_install_steps():
    """Each script is downloaded on its own, so the functions are copied, not shared."""
    def function(script, name):
        return re.search(rf'^{name}\(\) \{{\n.*?^\}}\n', (DOCS / script).read_text(), re.M | re.S)[0]

    for name in ('place_binary', 'remove_old_install'):
        assert function('install.sh', name) == function('install-pr.sh', name)
