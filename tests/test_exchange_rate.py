"""Tests for the per-source exchange_rate setting (issue #82)."""

import csv
import io
import json
import subprocess

import pytest

from tally.config_loader import load_supplemental_sources, resolve_source_format
from tally.parsers import convert_amount, parse_generic_csv, transaction_key

FORMAT = '{date:%Y-%m-%d},{description},{amount}'


def parse(tmp_path, rows, transforms=None, decimal_separator='.', **source):
    path = tmp_path / 'data.csv'
    path.write_text('Date,Description,Amount\n' + rows)
    source = resolve_source_format({'name': 'DK', 'file': 'data.csv', 'format': FORMAT, **source})
    return parse_generic_csv(str(path), source['_format_spec'], [], source_name='DK',
                             decimal_separator=decimal_separator, transforms=transforms).transactions


def amounts(*args, **kwargs):
    return [t['amount'] for t in parse(*args, **kwargs)]


@pytest.mark.parametrize('amount,rate,expected', [
    (100, None, 100),
    (0.1 + 0.2, None, 0.1 + 0.2),   # untouched, not even rounded
    (100, 0.15, 15.0),
    (-100, 0.15, -15.0),
    (33.33, 0.15, 5.0),
    (10, 1.0842, 10.84),
    (0.01, 0.0066, 0.01 * 0.0066),  # below a cent, but not dropped as zero
])
def test_convert_amount(amount, rate, expected):
    assert convert_amount(amount, rate) == expected


class TestParsing:
    def test_amounts_are_converted(self, tmp_path):
        assert amounts(tmp_path, '2025-01-01,NETTO,100\n2025-01-02,REFUND,-20\n',
                       exchange_rate=0.15) == [15.0, -3.0]

    def test_without_the_setting_nothing_changes(self, tmp_path):
        txn, = parse(tmp_path, '2025-01-01,NETTO,100.005\n')
        assert txn['amount'] == 100.005
        assert 'source_amount' not in txn

    def test_integer_rate(self, tmp_path):
        assert amounts(tmp_path, '2025-01-01,NETTO,10\n', exchange_rate=2) == [20.0]

    def test_refund_stays_a_credit(self, tmp_path):
        spend, refund = parse(tmp_path, '2025-01-01,A,10\n2025-01-02,B,-10\n', exchange_rate=0.15)
        assert not spend['is_credit'] and refund['is_credit']

    @pytest.mark.parametrize('modifier,expected', [('-', 15.0), ('+', 15.0), ('', -15.0)])
    def test_with_sign_modifiers(self, tmp_path, modifier, expected):
        fmt = '{date:%Y-%m-%d},{description},{' + modifier + 'amount}'
        assert amounts(tmp_path, '2025-01-01,A,-100\n', format=fmt, exchange_rate=0.15) == [expected]

    def test_with_european_decimals(self, tmp_path):
        assert amounts(tmp_path, '2025-01-01,A,"1.234,56"\n', decimal_separator=',',
                       exchange_rate=0.15) == [185.18]

    def test_tiny_amounts_are_kept_and_zero_is_still_skipped(self, tmp_path):
        result = amounts(tmp_path, '2025-01-01,TINY,1\n2025-01-02,ZERO,0\n', exchange_rate=0.0001)
        assert result == [0.0001]

    def test_transforms_see_the_amount_in_the_file(self, tmp_path):
        """A fee column is in the account's currency, so it is added before converting."""
        fmt = '{date:%Y-%m-%d},{description},{fee},{amount}'
        path = tmp_path / 'fee.csv'
        path.write_text('Date,Description,Fee,Amount\n2025-01-01,A,10,100\n')
        source = resolve_source_format({'name': 'DK', 'format': fmt, 'exchange_rate': 0.15})
        txn, = parse_generic_csv(str(path), source['_format_spec'], [],
                                 transforms=[('field.amount', 'field.amount + field.fee')]).transactions
        assert txn['amount'] == 16.5

    def test_changing_the_rate_keeps_transaction_keys(self, tmp_path):
        """Review files point at transactions by key, so a new rate must not orphan them."""
        rows = '2025-01-01,NETTO,100\n'
        keys = {transaction_key(parse(tmp_path, rows, **rate)[0])
                for rate in ({}, {'exchange_rate': 0.15}, {'exchange_rate': 0.16})}
        assert len(keys) == 1


class TestValidation:
    @pytest.mark.parametrize('rate', [
        0, -0.15, '0.15', '0,15', 'abc', '', None, True, [0.15], float('nan'), float('inf')])
    def test_bad_rate_explains_the_fix(self, rate):
        with pytest.raises(ValueError) as e:
            resolve_source_format({'name': 'DK', 'format': FORMAT, 'exchange_rate': rate})
        assert "Source 'DK': exchange_rate must be a number above 0" in str(e.value)
        assert 'exchange_rate: 0.15' in str(e.value)

    def test_old_parser_types_say_to_use_format(self):
        with pytest.raises(ValueError, match="exchange_rate needs 'format'"):
            resolve_source_format({'name': 'A', 'type': 'amex', 'file': 'a.csv', 'exchange_rate': 0.15})


def test_supplemental_source_converts_only_amount(tmp_path):
    (tmp_path / 'config').mkdir()
    (tmp_path / 'orders.csv').write_text('Date,Item,Shares,Amount\n2025-01-01,Book,3,100\n')
    source = resolve_source_format({
        'name': 'orders', 'file': 'orders.csv', 'supplemental': True, 'exchange_rate': 0.15,
        'format': '{date:%Y-%m-%d},{item},{shares},{amount}', 'columns': {'description': '{item}'}})
    loaded = load_supplemental_sources({'data_sources': [source]}, str(tmp_path / 'config'))
    row, = loaded['orders']
    assert row['amount'] == 15.0
    assert row['shares'] == 3.0


# --- the real commands, each in its own process because rules are cached per process ---

RULES = '''[Big]
match: contains("RENT") and amount > 200
category: Housing
subcategory: Rent

[Netto]
match: contains("NETTO")
category: Food
subcategory: Grocery
'''


@pytest.fixture
def budget(tmp_path):
    for folder in ('config', 'data'):
        (tmp_path / folder).mkdir()
    (tmp_path / 'data/us.csv').write_text('Date,Description,Amount\n2025-01-05,NETTO US,50.00\n')
    (tmp_path / 'data/dk.csv').write_text(
        'Date;Description;Amount\n2025-01-06;NETTO DK;-1.000,00\n'
        '2025-01-07;RENT SMALL;-1.000,00\n2025-01-08;RENT LARGE;-2.000,00\n')
    (tmp_path / 'config/merchants.rules').write_text(RULES)

    def settings(rate='0.15'):
        line = f'    exchange_rate: {rate}\n' if rate is not None else ''
        (tmp_path / 'config/settings.yaml').write_text(
            'title: Test\nmerchants_file: config/merchants.rules\ndata_sources:\n'
            '  - name: US\n    file: data/us.csv\n    format: "{date:%Y-%m-%d},{description},{amount}"\n'
            '  - name: DK\n    file: data/dk.csv\n    delimiter: ";"\n    decimal_separator: ","\n'
            '    format: "{date:%Y-%m-%d},{description},{-amount}"\n' + line)
        return tmp_path / 'config'
    return settings


def tally(*args):
    return subprocess.run(['uv', 'run', 'tally', *map(str, args)], capture_output=True, text=True, encoding='utf-8')


class TestCommands:
    def test_up_adds_both_currencies(self, budget):
        result = tally('up', '--format', 'json', '--config', budget())
        assert result.returncode == 0, result.stderr
        totals = {m['name']: m['total'] for m in json.loads(result.stdout)['merchants']}
        assert totals['Netto'] == 200.0  # 50 USD + 1,000 DKK
        assert totals['Big'] == 300.0    # only the rent above 200 after converting

    def test_up_without_a_rate_is_unchanged(self, budget):
        result = tally('up', '--format', 'json', '--config', budget(rate=None))
        totals = {m['name']: m['total'] for m in json.loads(result.stdout)['merchants']}
        assert totals['Netto'] == 1050.0
        assert totals['Big'] == 3000.0

    def test_explain_matches_up(self, budget):
        result = tally('explain', 'Netto', '--format', 'json', '--config', budget())
        assert result.returncode == 0, result.stderr
        assert json.loads(result.stdout)['total'] == 200.0

    def test_discover_shows_converted_totals(self, budget):
        result = tally('discover', '--format', 'json', '--config', budget())
        assert result.returncode == 0, result.stderr
        assert '150.0' in result.stdout
        assert '1000.0' not in result.stdout

    def test_csv_export_is_converted(self, budget):
        result = tally('up', '--format', 'csv', '--config', budget())
        rows = list(csv.DictReader(io.StringIO(result.stdout)))
        assert sorted(float(r['amount']) for r in rows) == [50.0, 150.0, 150.0, 300.0]

    def test_diag_shows_the_rate_only_where_set(self, budget):
        result = tally('diag', '--config', budget())
        assert result.returncode == 0, result.stderr
        assert result.stdout.count('Exchange rate: 0.15') == 1

    @pytest.mark.parametrize('command', ['up', 'explain', 'discover'])
    def test_bad_rate_is_a_clear_error(self, budget, command):
        result = tally(command, '--config', budget(rate='"0,15"'))
        assert result.returncode == 1
        assert 'tally diag --config' in result.stderr
        assert "Source 'DK': exchange_rate must be a number above 0" in result.stdout + result.stderr
        assert 'Traceback' not in result.stderr
