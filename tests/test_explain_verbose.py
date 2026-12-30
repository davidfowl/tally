"""tally explain at every detail level. -v and -vv used to crash in text output."""

import json
import re
import subprocess

import pytest


@pytest.fixture(scope='module')
def config(tmp_path_factory):
    root = tmp_path_factory.mktemp('budget')
    for folder in ('config', 'data'):
        (root / folder).mkdir()
    (root / 'data/card.csv').write_text(
        'Date,Description,Amount\n2024-12-15,NETFLIX DEC,10.00\n2025-01-15,NETFLIX JAN,11.00\n'
        '2025-02-15,NETFLIX FEB,12.00\n2025-02-20,MYSTERY SHOP,5.00\n')
    (root / 'config/merchants.rules').write_text(
        '[Netflix]\nmatch: contains("NETFLIX")\ncategory: Subscriptions\n'
        'subcategory: Streaming\ntags: fun\n')
    (root / 'config/views.rules').write_text('[Subs]\nfilter: category == "Subscriptions"\n')
    (root / 'config/settings.yaml').write_text(
        'title: Test\nmerchants_file: config/merchants.rules\nviews_file: config/views.rules\n'
        'data_sources:\n  - name: Card\n    file: data/card.csv\n'
        '    format: "{date:%Y-%m-%d},{description},{amount}"\n')
    return root / 'config'


def explain(config, *args):
    result = subprocess.run(['uv', 'run', 'tally', 'explain', *args, '--config', str(config)],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert 'Traceback' not in result.stderr
    return result.stdout


@pytest.mark.parametrize('level', [[], ['-v'], ['-vv']])
@pytest.mark.parametrize('fmt', ['text', 'markdown', 'json'])
@pytest.mark.parametrize('target', [
    ['Netflix'], ['--category', 'Subscriptions'], ['--tags', 'fun'], ['--view', 'Subs'],
    ['NETFLIX JAN'], []])
def test_every_combination_runs(config, level, fmt, target):
    out = explain(config, *target, *level, '--format', fmt)
    assert 'Netflix' in out
    if fmt == 'json' and target not in ([], ['NETFLIX JAN']):  # those two are always text
        json.loads(out)


def test_vv_prints_through_to_the_calculation(config):
    out = explain(config, 'Netflix', '-vv')
    assert 'Calculation:' in out
    assert 'CV: 0.07' in out


def test_transactions_are_newest_first_across_years(config):
    out = explain(config, 'Netflix', '-vv')
    dates = re.findall(r'\d{4}-\d\d-\d\d', out)
    assert dates == ['2025-02-15', '2025-01-15', '2024-12-15']
