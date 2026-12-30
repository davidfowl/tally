"""Shop orders matched to bank payments, with amounts written 1.234,56, through the real commands.

The bank only says AMAZON. The orders file says what was bought, and the rules use it to
choose a category. Orders of 1.000 or more used to be read as 0, so they never matched.

  Computers  1,299.00  laptop
  Furniture  2,450.50  sofa
  Books         24.90  novel
  Groceries     85.00  REWE
  Online        12.00  an Amazon payment that has no order
"""

import csv
import html
import io
import json
import re
import subprocess
from pathlib import Path

import pytest

FILES = {
    'data/bank.csv': '''Datum;Text;Betrag
10.01.2025;AMAZON MKTPLACE;1.299,00
12.01.2025;AMAZON MKTPLACE;24,90
03.02.2025;AMAZON MKTPLACE;2.450,50
05.02.2025;REWE MARKT;85,00
06.02.2025;AMAZON MKTPLACE;12,00
''',
    'data/orders.csv': '''Datum;Artikel;Abteilung;Betrag
09.01.2025;Laptop;Computers;1.299,00
11.01.2025;Novel;Books;24,90
01.02.2025;Sofa;Furniture;2.450,50
''',
    'config/settings.yaml': '''title: Shop orders
currency_format: "€{amount}"
merchants_file: config/merchants.rules
data_sources:
  - name: Bank
    file: data/bank.csv
    delimiter: ";"
    decimal_separator: ","
    format: "{date:%d.%m.%Y},{description},{amount}"
  - name: orders
    file: data/orders.csv
    supplemental: true
    delimiter: ";"
    decimal_separator: ","
    format: "{date:%d.%m.%Y},{item},{department},{amount}"
    columns:
      description: "{item}"
''',
    'config/merchants.rules': ''.join(f'''[Amazon {department}]
let: order = [r for r in orders if r.amount == txn.amount and r.department == "{department}"]
match: contains("AMAZON") and len(order) > 0
category: Shopping
subcategory: {department}
field: item = [r.item for r in order]

''' for department in ('Computers', 'Furniture', 'Books')) + '''[Amazon]
match: contains("AMAZON")
category: Shopping
subcategory: Online

[REWE]
match: contains("REWE")
category: Food
subcategory: Grocery
''',
}

MERCHANTS = {
    'Amazon Computers': 1299.0, 'Amazon Furniture': 2450.5, 'Amazon Books': 24.9,
    'Amazon': 12.0, 'REWE': 85.0,
}


def write_budget(folder):
    for name, text in FILES.items():
        path = folder / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, encoding='utf-8')
    return folder


@pytest.fixture
def budget(tmp_path):
    return write_budget(tmp_path)


def tally(budget, command, *args):
    result = subprocess.run(['uv', 'run', 'tally', command, *args, '--config', str(budget / 'config')],
                            capture_output=True, text=True, encoding='utf-8')
    assert result.returncode == 0, result.stderr
    return result.stdout


def test_each_payment_gets_the_category_of_its_order(budget):
    data = json.loads(tally(budget, 'up', '--format', 'json'))
    assert {m['name']: m['total'] for m in data['merchants']} == MERCHANTS
    assert data['summary']['spending_total'] == 3871.4


def test_every_transaction_is_exported_with_its_category(budget):
    rows = csv.DictReader(io.StringIO(tally(budget, 'up', '--format', 'csv')))
    assert [(r['date'], float(r['amount']), r['subcategory']) for r in rows] == [
        ('2025-01-10', 1299.0, 'Computers'), ('2025-01-12', 24.9, 'Books'),
        ('2025-02-03', 2450.5, 'Furniture'), ('2025-02-05', 85.0, 'Grocery'),
        ('2025-02-06', 12.0, 'Online')]


def test_monthly_spending_in_the_same_currency(budget):
    report = tally(budget, 'up', '--format', 'markdown')
    assert '| 2025-01 | €1,323.90 |' in report
    assert '| 2025-02 | €2,547.50 |' in report


def test_explain_agrees_with_the_report(budget):
    """explain used to ignore the orders file in rules, and count its rows as purchases."""
    explained = json.loads(tally(budget, 'explain', '--category', 'Shopping', '--format', 'json'))
    shopping = {name: total for name, total in MERCHANTS.items() if name != 'REWE'}
    assert {m['name']: m['total'] for m in explained['merchants']} == shopping
    assert 'Computers' in tally(budget, 'explain', 'Amazon Computers')


def test_discover_does_not_list_orders_as_unknown_purchases(budget):
    with open(budget / 'data/bank.csv', 'a', encoding='utf-8') as f:
        f.write('07.02.2025;MYSTERY SHOP;1.050,75\n')
    unknown = json.loads(tally(budget, 'discover', '--format', 'json'))
    assert [(u['raw_description'], u['count'], u['total_spend']) for u in unknown] == [
        ('MYSTERY SHOP', 1, 1050.75)]


def test_changing_the_order_amount_changes_the_match(budget):
    """The match really depends on the amount, not just on there being an order."""
    orders = budget / 'data/orders.csv'
    orders.write_text(orders.read_text(encoding='utf-8').replace('1.299,00', '1.299,01'), encoding='utf-8')
    data = json.loads(tally(budget, 'up', '--format', 'json'))
    totals = {m['name']: m['total'] for m in data['merchants']}
    assert 'Amazon Computers' not in totals
    assert totals['Amazon'] == 1311.0


def test_money_is_shown_in_the_configured_currency(budget):
    """explain and discover used to show dollars whatever the settings said."""
    with open(budget / 'data/bank.csv', 'a', encoding='utf-8') as f:
        f.write('07.02.2025;MYSTERY SHOP;1.050,50\n')
    for args, expected in [
        (['explain'], 'Shopping (4 merchants, €3,786 YTD)'),
        (['explain', 'Amazon Furniture', '--format', 'markdown'], '**YTD Total:** €2,450.50'),
        (['explain', 'MKTPLACE', '-vv'], '(1 txns, €2,451)'),
        (['discover'], 'Total: €1,050.50'),
        (['discover'], 'Total unknown: 1 transactions, €1,050.50'),
        # No thousands separator here: it would add a column
        (['discover', '--format', 'csv'], ',CATEGORY,SUBCATEGORY  # €1050.50 (1 txns)'),
    ]:
        out = tally(budget, *args)
        assert expected in out
        assert '$' not in out


def test_summary_rounds_like_the_html_report(budget):
    """2,450.50 was 2,450 here and 2,451 in the report. The browser tests check the report."""
    assert '€2,451' in tally(budget, 'up', '--summary')


def docs_example(heading):
    page = (Path(__file__).parent.parent / 'docs/reference.html').read_text(encoding='utf-8')
    block = re.search(r'<pre><code>(.*?)</code></pre>', page[page.index(f'>{heading}</h3>'):], re.S).group(1)
    return html.unescape(re.sub(r'<[^>]+>', '', block))


def test_docs_example_works_as_written(tmp_path):
    for name, text in {
        'config/settings.yaml': 'merchants_file: config/merchants.rules\n' + docs_example('Defining Supplemental Sources'),
        'config/merchants.rules': docs_example('Querying with List Comprehensions'),
        'data/chase.csv': 'Date,Description,Amount\n01/05/2025,AMAZON MKTPL,20.00\n01/06/2025,AMAZON MKTPL,30.00\n',
        'data/amazon_orders.csv': 'Date,Item,Amount\n01/04/2025,Novel,20.00\n',
    }.items():
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, encoding='utf-8')
    data = json.loads(tally(tmp_path, 'up', '--format', 'json'))
    verified, = [m for m in data['merchants'] if m['name'] == 'Amazon - Verified']
    assert (verified['count'], verified['total']) == (1, 20.0)
    assert 'Traceback' not in tally(tmp_path, 'diag')


def test_other_columns_are_kept_next_to_a_description(budget):
    """With {description} in the format, rules couldn't see the other columns."""
    settings = budget / 'config/settings.yaml'
    text = settings.read_text(encoding='utf-8')
    changed = text.replace('{item},{department}', '{description},{department}').replace(
        '    columns:\n      description: "{item}"\n', '')
    assert changed != text
    settings.write_text(changed, encoding='utf-8')
    rules = budget / 'config/merchants.rules'
    rules.write_text(rules.read_text(encoding='utf-8').replace('r.item', 'r.description'), encoding='utf-8')
    data = json.loads(tally(budget, 'up', '--format', 'json'))
    assert {m['name']: m['total'] for m in data['merchants']} == MERCHANTS
