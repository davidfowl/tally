"""Tests for the rules 'tally discover' suggests."""

import json
import subprocess

import pytest

from tally.commands.discover import (
    suggest_match,
    suggest_merchant_name,
    suggest_merchants_rule,
    suggest_pattern,
)
from tally.merchant_engine import parse_merchants

DESCRIPTIONS = [
    'VIOC',
    'NETFLX GIFT CARD',
    'PAYPAL *THEORY11',
    "TRADER JOE'S #123 SEATTLE WA",
    'STORE #42 DOWNTOWN',
    'SQ *BLUE BOTTLE COFFEE 98765 OAKLAND CA',
    'TST* THE (GOOD) CAFE',
    'AMZN.COM/BILL  WA',
    'ACME   WIDGETS    LLC',
    'A+B [TOOLS] $5?',
    'THE "BIG" STORE',
    'THE  "BIG"  STORE',
    'BACK\\SLASH SHOP',
    'TRAILING\\',
    'Café  Zoë Paris',
    '#1234',
    ' #1234 ',
    '12345',
    'SQ *',
    'netflix.com',
    'Straße\nShop',
    'Straße\r\n\tShop',
    'ACME\nWIDGETS',
]


@pytest.mark.parametrize('description', DESCRIPTIONS)
def test_suggested_rule_matches_its_own_merchant(description):
    """Pasting the suggestion must categorize the merchant and nothing unrelated."""
    rule = suggest_merchants_rule(suggest_merchant_name(description), suggest_match(description))
    engine = parse_merchants(rule)
    assert engine.match({'description': description, 'amount': 5}).matched, rule
    assert not engine.match({'description': 'ZZZ UNRELATED', 'amount': 5}).matched, rule


def test_plain_words_suggest_contains():
    assert suggest_match('NETFLX GIFT CARD') == 'contains("NETFLX GIFT CARD")'
    assert suggest_match('PAYPAL *THEORY11') == 'contains("PAYPAL *THEORY11")'


def test_uneven_spacing_suggests_regex():
    assert suggest_match('ACME   WIDGETS') == r'regex(r"ACME\s+WIDGETS")'


def test_quotes_stay_literal_in_regex():
    engine = parse_merchants(suggest_merchants_rule('Big', suggest_match('THE  "BIG" STORE')))
    assert engine.match({'description': 'THE  "BIG" STORE', 'amount': 5}).matched
    assert not engine.match({'description': 'THE ABIGZ STORE', 'amount': 5}).matched


def test_legacy_csv_pattern_is_unchanged():
    assert suggest_pattern('PAYPAL *THEORY11') == r'PAYPAL\s*\*THEORY11'


def test_pasting_every_suggestion_leaves_nothing_unknown(tmp_path):
    config = tmp_path / 'config'
    config.mkdir()
    (config / 'settings.yaml').write_text(
        'data_sources:\n'
        '  - name: Card\n'
        '    file: data.csv\n'
        '    format: "{date:%m/%d/%Y},{description},{amount}"\n'
        'merchants_file: config/merchants.rules\n')
    (tmp_path / 'data.csv').write_text(
        'Date,Description,Amount\n'
        '01/05/2025,NETFLX GIFT CARD,25.00\n'
        '01/06/2025,PAYPAL *THEORY11,30.00\n'
        '01/07/2025,ACME   WIDGETS,12.00\n')
    rules = config / 'merchants.rules'
    rules.write_text('')

    def discover(*args):
        # A subprocess, because loading rules caches the engine for the process
        result = subprocess.run(
            ['uv', 'run', 'tally', 'discover', str(config), *args],
            capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
        return result.stdout

    human = discover()
    found = json.loads(discover('--format', 'json'))
    assert len(found) == 3
    for item in found:
        match_line = item['suggested_rule'].splitlines()[1]
        assert match_line in human

    rules.write_text('\n\n'.join(item['suggested_rule'] for item in found))
    assert 'No unknown transactions found' in discover()
