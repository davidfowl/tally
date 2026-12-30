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
        '2025-02-15,NETFLIX FEB,12.00\n2025-02-20,MYSTERY SHOP,5.00\n'
        + ''.join(f'{y}-{m:02}-01,GYM,30.00\n' for y, ms in ((2024, range(7, 13)), (2025, range(1, 7))) for m in ms))
    (root / 'config/merchants.rules').write_text(
        '[Netflix]\nmatch: contains("NETFLIX")\ncategory: Subscriptions\n'
        'subcategory: Streaming\ntags: fun\n'
        '[Gym]\nmatch: contains("GYM")\ncategory: Health\nsubcategory: Fitness\n')
    (root / 'config/views.rules').write_text('[Subs]\nfilter: category == "Subscriptions"\n')
    (root / 'config/settings.yaml').write_text(
        'title: Test\nmerchants_file: config/merchants.rules\nviews_file: config/views.rules\n'
        'data_sources:\n  - name: Card\n    file: data/card.csv\n'
        '    format: "{date:%Y-%m-%d},{description},{amount}"\n')
    return root / 'config'


def explain(config, *args):
    result = subprocess.run(['uv', 'run', 'tally', 'explain', *args, '--config', str(config)],
                            capture_output=True, text=True, encoding='utf-8')
    assert result.returncode == 0, result.stderr
    assert 'Traceback' not in result.stderr
    return result.stdout


NETFLIX_VV = '''Netflix
  Category: Subscriptions > Streaming
  Tags: fun

  Views:
    ✓ Subs
      filter: category == "Subscriptions"
      values: months=3, total=$33, cv=0.07

  Rule: contains("NETFLIX") (user)

  Description variations (3):
    NETFLIX DEC (1)
    NETFLIX JAN (1)
    NETFLIX FEB (1)

  Transactions (3):
    2025-02-15       12.00  NETFLIX FEB
    2025-01-15       11.00  NETFLIX JAN
    2024-12-15       10.00  NETFLIX DEC

  Calculation: /12 (Spread over 12 months)
    Formula: total / 12 = 33.00 / 12 = 2.75
    CV: 0.07
'''


def test_full_text_output(config):
    """The whole output, so that a missing, reordered or wrong line fails."""
    assert re.sub(r'\x1b\[[0-9;]*m', '', explain(config, 'Netflix', '-vv')).strip() == NETFLIX_VV.strip()


def test_v_shows_the_ten_newest_and_vv_shows_all(config):
    """Sorting without the year also picked the wrong ten."""
    dates = lambda level: re.findall(r'^    (\d{4}-\d\d)-\d\d', explain(config, 'Gym', level), re.M)
    every = [f'2025-{m:02}' for m in range(6, 0, -1)] + [f'2024-{m:02}' for m in range(12, 6, -1)]
    assert dates('-vv') == every
    assert dates('-v') == every[:10]
    assert 'Calculation:' not in explain(config, 'Gym', '-v')


@pytest.mark.parametrize('level', [[], ['-v'], ['-vv']])
def test_formats_agree(config, level):
    data = json.loads(explain(config, 'Netflix', '--format', 'json', *level))
    assert (data['category'], data['subcategory'], data['total']) == ('Subscriptions', 'Streaming', 33.0)
    markdown = explain(config, 'Netflix', '--format', 'markdown', *level)
    assert '**Category:** Subscriptions > Streaming' in markdown
    assert '**YTD Total:** $33.00' in markdown
    assert ('**Calculation:** /12' in markdown) == (level == ['-vv'])


@pytest.mark.parametrize('target', [['--category', 'Subscriptions'], ['--tags', 'fun'], ['--view', 'Subs']])
@pytest.mark.parametrize('fmt', ['text', 'markdown', 'json'])
def test_filters_show_only_matching_merchants(config, target, fmt):
    out = explain(config, *target, '-vv', '--format', fmt)
    assert 'Netflix' in out
    assert 'Mystery' not in out
