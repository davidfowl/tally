"""The settings shown on the website must work as written."""

import html
import re
from pathlib import Path

import pytest
import yaml

from tally.budgets import parse_budgets
from tally.config_loader import load_config
from tally.worth_a_look import DEFAULTS, parse_worth_a_look

DOCS = Path(__file__).parent.parent / 'docs'


def section(page, anchor):
    text = (DOCS / page).read_text(encoding='utf-8')
    return re.search(rf'<h2 id="{anchor}">.*?(?=<h2 )', text, re.S).group(0)


def examples(page, anchor):
    blocks = re.findall(r'<pre><code>(.*?)</code></pre>', section(page, anchor), re.S)
    return [html.unescape(re.sub(r'<[^>]+>', '', b)) for b in blocks if 'class="highlight"' in b]


@pytest.mark.parametrize('page, anchor', [
    ('formats.html', 'budgets'), ('formats.html', 'worth-a-look'),
    ('formats.html', 'duplicate-check'), ('guide.html', 'reviewing-spending')])
def test_settings_examples_load(page, anchor, tmp_path):
    example, = examples(page, anchor)
    (tmp_path / 'settings.yaml').write_text('data_sources: []\n' + example, encoding='utf-8')
    config = load_config(str(tmp_path))
    assert config['_budget_error'] is None and config['_worth_a_look_error'] is None
    assert set(yaml.safe_load(example)) <= {'budgets', 'worth_a_look', 'duplicate_check'}


def test_examples_mean_what_the_page_says():
    budgets = parse_budgets(yaml.safe_load(examples('formats.html', 'budgets')[0]))
    assert {(b.key, b.target, b.period) for b in budgets} == {
        ('total', 5000, 'monthly'), ('Food', 800, 'monthly'), ('Food/Groceries', 500, 'monthly'),
        ('tag:business', 400, 'monthly'), ('Travel', 6000, 'yearly')}

    look = parse_worth_a_look(yaml.safe_load(examples('formats.html', 'worth-a-look')[0]))
    assert look.large_rule('Shopping', '', []).amount == 500
    assert look.large_rule('Food', '', []).amount == 200
    assert not look.large_rule('Travel', '', [])
    assert not look.new_merchant
    assert load_duplicate_example() is False


def load_duplicate_example():
    return yaml.safe_load(examples('formats.html', 'duplicate-check')[0])['duplicate_check']


def test_the_table_lists_the_real_defaults():
    rows = re.findall(r'<tr>\s*<td><code>(\w+)</code></td>\s*<td>.*?</td>\s*<td>(.*?)</td>',
                      section('formats.html', 'worth-a-look'), re.S)
    shown = {name: yaml.safe_load('{' + ', '.join(re.findall(r'<code>(.*?)</code>', cell)) + '}')
             for name, cell in rows if '<code>' in cell}
    assert shown == {name: value for name, value in DEFAULTS.items() if isinstance(value, dict)}
    assert dict(rows)['max_findings'] == '12'


def test_new_links_and_images_exist():
    for page in ('index.html', 'guide.html', 'formats.html'):
        text = (DOCS / page).read_text(encoding='utf-8')
        for target, _, anchor in re.findall(r'(?:href|src)="((?!https?:|/)[^"#]*)(#([\w-]+))?"', text):
            target_file = DOCS / (target or page)
            assert target_file.exists(), f'{page} links to {target}'
            if anchor:
                assert f'id="{anchor}"' in target_file.read_text(encoding='utf-8'), f'{page} links to {target}#{anchor}'
