"""Finding the latest version. GitHub's API refuses after 60 requests an hour from one network."""

import io
import json
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest

from tally import _version
from tally.commands import update

LATEST = 'https://github.com/davidfowl/tally/releases/latest'
RELEASES = 'https://api.github.com/repos/davidfowl/tally/releases'


@pytest.fixture
def github(monkeypatch):
    """A stand-in for GitHub. Tests change where the latest release redirects, and the API's answers."""
    fake = SimpleNamespace(redirect='https://github.com/davidfowl/tally/releases/tag/v9.9.9', api={}, status=403)

    def urlopen(request, timeout):
        url = request.full_url
        if url == LATEST:
            response = io.BytesIO()
            response.geturl = lambda: fake.redirect
            return response
        if url in fake.api:
            return io.BytesIO(json.dumps(fake.api[url]).encode())
        raise urllib.error.HTTPError(url, fake.status, 'refused', {}, None)

    monkeypatch.setattr(urllib.request, 'urlopen', urlopen)
    monkeypatch.setattr(_version, 'VERSION', '0.1.300')
    monkeypatch.setattr(update, 'VERSION', '0.1.300')
    monkeypatch.setattr(_version, 'get_platform_asset_name', lambda: 'tally-linux-amd64.zip')
    return fake


def check(capsys, prerelease=False):
    with pytest.raises(SystemExit) as stop:
        update.cmd_update(SimpleNamespace(prerelease=prerelease, check=True))
    assert stop.value.code == 0
    return capsys.readouterr().out


def test_stable_update_works_when_the_api_refuses(github, capsys):
    assert 'New version available: v9.9.9 (current: v0.1.300)' in check(capsys)
    release = _version.get_latest_release_info()
    assert release['assets'] == {'tally-linux-amd64.zip':
        'https://github.com/davidfowl/tally/releases/download/v9.9.9/tally-linux-amd64.zip'}
    assert release['body'] == ''
    found = _version.check_for_updates()
    assert (found['update_available'], found['is_prerelease']) == (True, False)


def test_release_notes_are_shown_when_the_api_answers(github):
    github.api[f'{RELEASES}/tags/v9.9.9'] = {'body': 'What changed'}
    assert _version.get_latest_release_info()['body'] == 'What changed'


def test_no_release_is_not_an_update(github):
    github.redirect = 'https://github.com/davidfowl/tally/releases'
    assert _version.get_latest_release_info() is None
    assert _version.check_for_updates() is None


def test_same_version_is_not_an_update(github):
    github.redirect = github.redirect.replace('9.9.9', '0.1.300')
    assert not _version.check_for_updates()['update_available']


@pytest.mark.parametrize('status', [403, 429])
def test_dev_build_check_says_why_it_failed(github, capsys, status):
    """It used to say that no development build exists."""
    github.status = status
    out = check(capsys, prerelease=True)
    assert '60 requests' in out
    assert 'No development build' not in out
    github.status = 404
    assert 'No development build found' in check(capsys, prerelease=True)


def test_dev_build_is_found(github, capsys):
    github.api[RELEASES] = [
        {'prerelease': False, 'tag_name': 'v9.9.9'},
        {'prerelease': True, 'tag_name': 'dev', 'name': 'Development Build (9.9.10-dev)',
         'assets': [{'name': 'a.zip', 'browser_download_url': 'https://example.invalid/a.zip'}]}]
    assert 'Development build available: v9.9.10-dev' in check(capsys, prerelease=True)
    assert _version.get_latest_release_info(prerelease=True)['assets'] == {'a.zip': 'https://example.invalid/a.zip'}


@pytest.mark.parametrize('script', ['install.sh', 'install.ps1'])
def test_installers_do_not_need_the_api(script):
    text = (Path(__file__).parent.parent / 'docs' / script).read_text(encoding='utf-8')
    assert 'api.github.com' not in text
