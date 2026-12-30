"""One small budget through the real commands, checked against totals worked out by hand.

The other tests cover functions one at a time. These catch a change anywhere between
the bank files and the numbers people read. If one fails, work out the new number by
hand before changing it here.

  Income     3,000.00  payroll
  Spending   1,757.25  rent 1,500 + groceries 100 + 120 + coffee 4.50 + 5.50
                       + music 10 + 10 + mystery shop 7.25
  Credits       70.00  grocery refund 20 + REI return 50
  Transfer     400.00  card payment, in none of the above
  Cash flow  1,312.75  3,000 - 1,757.25 + 70
"""

import csv
import io
import json
import subprocess

import pytest

FILES = {
    'data/amex.csv':'Date,Description,Amount\n01/05/2025,WHOLEFDS MKT,100.00\n02/05/2025,WHOLEFDS MKT,120.00\n02/10/2025,WHOLEFDS MKT,-20.00\n02/11/2025,NOTHING,0\nbad date,WHOLEFDS MKT,999.00\n',
    'data/boa.txt':'Beginning balance\n01/15/2025  PAYROLL ACME  -3,000.00  5,000.00\n01/20/2025  OAK STREET RENT  1,500.00  3,500.00\n01/21/2025  CARD PAYMENT  400.00  3,100.00\n01/22/2025  ZERO  0.00  3,100.00\n',
    'data/cafe.tsv':'Date\tDescription\tAmount\n2025-01-03\tAPLPAY BLUE CUP\t4.50\n2025-03-03\tAPLPAY BLUE CUP\t5.50\n2025-03-04\tshort\n2025-03-05\tAPLPAY BLUE CUP\tabc\n',
    'data/subs.txt':'2025-01-09|SPOTIFY|10.00\n\nnot a transaction\n2025-02-09|SPOTIFY|10.00\n2025-02-20|REI RETURN|-50.00\n2025-03-01|MYSTERY SHOP|7.25\n',
    'config/settings.yaml':'''title: Golden
merchants_file: config/merchants.rules
views_file: config/views.rules
data_sources:
  - {name: Amex, file: data/amex.csv, type: amex}
  - {name: Bank, file: data/boa.txt, type: boa}
  - {name: Cafe, file: data/cafe.tsv, delimiter: tab, format: "{date:%Y-%m-%d},{description},{amount}"}
  - {name: Subs, file: data/subs.txt, delimiter: 'regex:^([^|]+)[|]([^|]+)[|](.+)$', has_header: false, format: "{date:%Y-%m-%d},{description},{amount}"}
''',
    'config/merchants.rules':'''field.description = regex_replace(field.description, "^APLPAY\\\\s+", "")

[Whole Foods]
match: contains("WHOLEFDS")
category: Food
subcategory: Grocery
tags: essential

[Blue Cup]
match: startswith("BLUE CUP")
category: Food
subcategory: Coffee

[Payroll]
match: contains("PAYROLL")
category: Income
subcategory: Salary
tags: income

[Rent]
match: "rent" in description and "OFFICE" not in description
category: Housing
subcategory: Rent
tags: essential

[Card Payment]
match: contains("CARD PAYMENT")
category: Transfers
subcategory: Card
tags: transfer

[Spotify]
match: contains("SPOTIFY")
category: Subscriptions
subcategory: Music

[REI]
match: contains("REI")
category: Shopping
subcategory: Outdoor
''',
    'config/views.rules':'[Essential]\nfilter: "essential" in tags\n\n[Optional]\nfilter: "essential" not in tags and category != "Income" and total > 0\n'}

# Every row that should survive parsing: date, description, amount, merchant, category
ROWS = [
    ('2025-01-03', 'BLUE CUP', 4.5, 'Blue Cup', 'Food'),
    ('2025-01-05', 'WHOLEFDS MKT', 100.0, 'Whole Foods', 'Food'),
    ('2025-01-09', 'SPOTIFY', 10.0, 'Spotify', 'Subscriptions'),
    ('2025-01-15', 'PAYROLL ACME', 3000.0, 'Payroll', 'Income'),
    ('2025-01-20', 'OAK STREET RENT', 1500.0, 'Rent', 'Housing'),
    ('2025-01-21', 'CARD PAYMENT', 400.0, 'Card Payment', 'Transfers'),
    ('2025-02-05', 'WHOLEFDS MKT', 120.0, 'Whole Foods', 'Food'),
    ('2025-02-09', 'SPOTIFY', 10.0, 'Spotify', 'Subscriptions'),
    ('2025-02-10', 'WHOLEFDS MKT', -20.0, 'Whole Foods', 'Food'),
    ('2025-02-20', 'REI RETURN', -50.0, 'REI', 'Shopping'),
    ('2025-03-01', 'MYSTERY SHOP', 7.25, 'Mystery Shop', 'Unknown'),
    ('2025-03-03', 'BLUE CUP', 5.5, 'Blue Cup', 'Food'),
]


@pytest.fixture
def budget(tmp_path):
    for name, text in FILES.items():
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, encoding='utf-8')
    return tmp_path


def up(budget, *args):
    result = subprocess.run(['uv', 'run', 'tally', 'up', '--config', str(budget / 'config'), *args],
                            capture_output=True, text=True, encoding='utf-8')
    assert result.returncode == 0, result.stderr
    return result.stdout


def lines(text):
    """Lines with runs of spaces collapsed, so column widths don't matter."""
    return [' '.join(line.split()) for line in text.splitlines()]


def config_without_views(budget):
    """The text summary has a monthly table only when there are no views."""
    settings = budget / 'config/settings.yaml'
    settings.write_text(settings.read_text().replace('views_file: config/views.rules\n', ''))
    return settings.parent


def test_every_row_is_read_and_categorized(budget):
    rows = csv.DictReader(io.StringIO(up(budget, '--format', 'csv')))
    assert [(r['date'], r['description'], float(r['amount']), r['merchant'], r['category'])
            for r in rows] == ROWS


def test_json_totals(budget):
    data = json.loads(up(budget, '--format', 'json'))
    summary = data['summary']
    assert (summary['income_total'], summary['spending_total'], summary['credits_total'],
            summary['cash_flow'], summary['num_months']) == (3000.0, 1757.25, 70.0, 1312.75, 3)
    totals = {(m['name'], m['count'], m['months_active']): m['total'] for m in data['merchants']}
    assert totals == {
        ('Payroll', 1, 1): 3000.0, ('Rent', 1, 1): 1500.0, ('Card Payment', 1, 1): 400.0,
        ('Whole Foods', 3, 2): 200.0, ('Spotify', 2, 2): 20.0, ('Blue Cup', 2, 2): 10.0,
        ('Mystery Shop', 1, 1): 7.25, ('REI', 1, 1): -50.0}
    assert data['credits'] == [{'merchant': 'REI', 'category': 'Shopping', 'amount': 50.0},
                               {'merchant': 'Whole Foods', 'category': 'Food', 'amount': 20.0}]


def test_markdown_shows_the_same_totals(budget):
    out = lines(up(budget, '--format', 'markdown'))
    for line in ('| Income | +$3,000.00 |', '| Spending | -$1,757.25 |', '| Credits/Refunds | +$70.00 |',
                 '| **Net Cash Flow** | **+$1,312.75** |', '| REI | Shopping | +$50.00 |', '| Whole Foods | Food | +$20.00 |',
                 '| Food | Grocery | $200.00 | 3.9% |', '**YTD Total:** $1,500.00'):
        assert line in out


def test_text_summary_shows_the_same_totals_and_views(budget):
    out = lines(up(budget, '--summary'))
    for line in ('Income: +$3,000', 'Spending: -$1,757', 'Credits: +$70', 'Cash Flow: +$1,313'):
        assert line in out
    essential, optional = out.index('ESSENTIAL ($1,700/yr · $142/mo)'), out.index('OPTIONAL ($437/yr · $36/mo)')
    assert [l.split(' $')[0] for l in out[essential + 4:essential + 6]] == ['Rent 1 avg', 'Whole Foods 2 avg']
    assert [l.split(' $')[0] for l in out[optional + 4:optional + 8]] == [
        'Card Payment 1 avg', 'Spotify 2 avg', 'Blue Cup 2 avg', 'Mystery Shop 1 avg']


def test_monthly_spending_adds_up_to_total_spending(budget):
    """Income and transfers used to be counted as spending: January showed 5,014.50."""
    # January: rent 1,500 + groceries 100 + coffee 4.50 + music 10
    # February: groceries 120 + music 10. March: mystery shop 7.25 + coffee 5.50
    by_month = {'2025-01': 1614.5, '2025-02': 130.0, '2025-03': 12.75}
    assert sum(by_month.values()) == 1757.25

    markdown = up(budget, '--format', 'markdown')
    for month, spent in by_month.items():
        assert f'| {month} | ${spent:,.2f} |' in markdown

    text = lines(up(config_without_views(budget).parent, '--summary'))
    start = text.index('Month Spending')
    assert text[start + 2:start + 7] == [
        '2025-01 $1,615', '2025-02 $130', '2025-03 $13', '-' * 28, 'AVERAGE $586/mo']


def test_month_with_no_spending_shows_zero(budget):
    """A month with only a salary, a transfer and a refund used to show all of them as spending."""
    with open(budget / 'data/amex.csv', 'a') as f:
        f.write('04/02/2025,PAYROLL ACME,-3000.00\n04/03/2025,CARD PAYMENT,400.00\n04/04/2025,REI RETURN,-15.00\n')
    markdown = up(budget, '--format', 'markdown')
    assert '| 2025-04 | $0.00 |' in markdown
    assert '| 2025-01 | $1,614.50 |' in markdown  # other months don't change


def test_unreadable_rows_are_reported_with_their_line(budget):
    out = lines(up(budget, '--summary', '-vv'))
    assert 'Cafe: 2 transactions (2 rows skipped)' in out
    for line in ('cafe.tsv:4: Expected 3 columns, got 2', "cafe.tsv:5: Cannot parse amount 'abc'",
                 "subs.txt:3: Line doesn't match format pattern"):
        assert line in out


def test_second_run_reports_only_real_changes(budget):
    up(budget)
    assert 'No changes since last run.' in up(budget, '--diff')
    subs = budget / 'data/subs.txt'
    subs.write_text(subs.read_text() + '2025-03-09|SPOTIFY|10.00\n')
    out = up(budget, '--diff')
    assert '$1,757 → $1,767' in out
    assert 'Category Changes' not in out and 'New Merchants' not in out


@pytest.mark.parametrize('extra,message', [
    ('rule_mode: best', "Invalid rule_mode: 'best'"),
    ('home_state: WA', "Settings 'home_state' have been removed"),
])
def test_settings_that_do_nothing_are_called_out(budget, extra, message):
    settings = budget / 'config/settings.yaml'
    settings.write_text(settings.read_text() + extra + '\n')
    result = subprocess.run(['uv', 'run', 'tally', 'up', '--summary', '--config', str(budget / 'config')],
                            capture_output=True, text=True, encoding='utf-8')
    assert result.returncode == 0
    assert message in result.stdout + result.stderr
    assert 'Spending: -$1,757' in lines(result.stdout)


def test_view_with_a_filter_that_fails_shows_no_merchants(budget):
    """A mistake in a filter must not put every merchant in the view."""
    views = budget / 'config/views.rules'
    views.write_text(views.read_text() + '\n[Broken]\nfilter: totl > 1\n')
    out = lines(up(budget, '--summary'))
    assert 'ESSENTIAL ($1,700/yr · $142/mo)' in out
    assert not [line for line in out if line.startswith('BROKEN')]


OLD_RULES = {
    'config/settings.yaml': '''title: Old rules
data_sources:
  - {name: Card, file: data/card.csv, format: "{date:%Y-%m-%d},{description},{amount}"}
''',
    'config/merchant_categories.csv': r'''Pattern,Merchant,Category,Subcategory,Tags
# a comment
NETFLIX,Netflix,Subscriptions,Streaming,entertainment|recurring
UBER\s(?!EATS),Uber,Transport,Rideshare,business
UBER\s*EATS,Uber Eats,Food,Delivery,
COSTCO[amount>200],Costco Big,Shopping,Bulk,
COSTCO,Costco,Food,Grocery,
''',
    'data/card.csv': '''Date,Description,Amount
2025-01-01,NETFLIX.COM,15.99
2025-01-02,UBER EATS,30
2025-01-03,UBER TRIP,12
2025-01-04,COSTCO,250
2025-01-05,COSTCO,40
2025-02-01,OTHER,5
'''}

OLD_RULES_RESULT = [
    ('Netflix', 'Subscriptions', 'Streaming', 'entertainment;recurring'),
    ('Uber Eats', 'Food', 'Delivery', ''),
    ('Uber', 'Transport', 'Rideshare', 'business'),
    ('Costco Big', 'Shopping', 'Bulk', ''),
    ('Costco', 'Food', 'Grocery', ''),
    ('Other', 'Unknown', 'Unknown', ''),
]


def test_old_csv_rules_give_the_same_result_before_and_after_migration(tmp_path):
    """People carry their rules from version to version, so neither step may change a result."""
    for name, text in OLD_RULES.items():
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, encoding='utf-8')

    def categorized():
        rows = csv.DictReader(io.StringIO(up(tmp_path, '--format', 'csv')))
        return [(r['merchant'], r['category'], r['subcategory'], r['tags']) for r in rows]

    assert categorized() == OLD_RULES_RESULT
    assert not (tmp_path / 'config/merchants.rules').exists()
    up(tmp_path, '--migrate', '--summary')
    assert (tmp_path / 'config/merchants.rules').exists()
    assert categorized() == OLD_RULES_RESULT
