"""Tests for analyzer module - CSV parsing and amount handling."""

import json
import pytest
import tempfile
import os
from datetime import date

from tally.analyzer import parse_amount, analyze_transactions, export_json, export_csv, classify_by_sections
from tally.analyzer import build_merchant_json
from tally.commands.run import collect_source_names
from tally.analyzer import parse_generic_csv as _parse_generic_csv
from tally.parsers import SkippedRow, ParseResult, _detect_date_format
from tally.format_parser import parse_format_string
from tally.merchant_utils import get_all_rules
from tally.report import write_summary_file_vue
from tally.section_engine import parse_sections


def parse_generic_csv(*args, **kwargs):
    """Test wrapper that extracts transactions from ParseResult for backward compatibility."""
    result = _parse_generic_csv(*args, **kwargs)
    return result.transactions


class TestSkippedRowTracking:
    """Tests for SkippedRow tracking in CSV parsing."""

    def test_wrong_date_format_tracked(self):
        """Rows with unparseable dates should be tracked with file:line info."""
        csv_content = """Date,Description,Amount
01/15/24,COFFEE SHOP,-5.00
01/16/24,GROCERY,-50.00
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()  # Close before parsing (required on Windows)

            # Use wrong date format (%Y expects 4-digit year, but data has 2-digit)
            format_spec = parse_format_string("{date:%m/%d/%Y},{description},{amount}")
            rules = get_all_rules()

            result = _parse_generic_csv(f.name, format_spec, rules)

            assert isinstance(result, ParseResult)
            assert len(result.transactions) == 0
            assert len(result.skipped_rows) == 2

            # Check first skipped row
            skip = result.skipped_rows[0]
            assert skip.filepath == f.name
            assert skip.line_number == 2  # Line 1 is header
            assert skip.reason == 'date_parse_error'
            assert '01/15/24' in skip.message
            assert '%m/%d/%Y' in skip.message
        finally:
            os.unlink(f.name)

    def test_empty_fields_tracked(self):
        """Rows with empty required fields should be tracked."""
        csv_content = """Date,Description,Amount
01/15/2025,COFFEE SHOP,-5.00
01/16/2025,,-50.00
,GROCERY,-25.00
01/18/2025,GAS STATION,
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()  # Close before parsing (required on Windows)

            format_spec = parse_format_string("{date:%m/%d/%Y},{description},{amount}")
            rules = get_all_rules()

            result = _parse_generic_csv(f.name, format_spec, rules)

            assert len(result.transactions) == 1  # Only first row is valid
            assert len(result.skipped_rows) == 3

            # Check reasons
            reasons = [s.reason for s in result.skipped_rows]
            assert reasons.count('empty_required_field') == 3

            # Check specific messages
            messages = [s.message for s in result.skipped_rows]
            assert any('description' in m for m in messages)
            assert any('date' in m for m in messages)
            assert any('amount' in m for m in messages)
        finally:
            os.unlink(f.name)

    def test_insufficient_columns_tracked(self):
        """Rows with too few columns should be tracked."""
        csv_content = """Date,Description,Amount
01/15/2025,COFFEE SHOP,-5.00
01/16/2025,GROCERY
01/17/2025
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()  # Close before parsing (required on Windows)

            format_spec = parse_format_string("{date:%m/%d/%Y},{description},{amount}")
            rules = get_all_rules()

            result = _parse_generic_csv(f.name, format_spec, rules)

            assert len(result.transactions) == 1
            assert len(result.skipped_rows) == 2

            # Both should be insufficient columns
            for skip in result.skipped_rows:
                assert skip.reason == 'insufficient_columns'
                assert 'column' in skip.message.lower()
        finally:
            os.unlink(f.name)

    def test_zero_amount_tracked(self):
        """Rows with zero amount should be tracked."""
        csv_content = """Date,Description,Amount
01/15/2025,COFFEE SHOP,-5.00
01/16/2025,ZERO TRANSACTION,0.00
01/17/2025,ANOTHER ZERO,0
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()  # Close before parsing (required on Windows)

            format_spec = parse_format_string("{date:%m/%d/%Y},{description},{amount}")
            rules = get_all_rules()

            result = _parse_generic_csv(f.name, format_spec, rules)

            assert len(result.transactions) == 1
            assert len(result.skipped_rows) == 2

            for skip in result.skipped_rows:
                assert skip.reason == 'zero_amount'
        finally:
            os.unlink(f.name)

    def test_successful_parse_no_skipped_rows(self):
        """Successful parse should have empty skipped_rows."""
        csv_content = """Date,Description,Amount
01/15/2025,COFFEE SHOP,-5.00
01/16/2025,GROCERY,-50.00
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()  # Close before parsing (required on Windows)

            format_spec = parse_format_string("{date:%m/%d/%Y},{description},{amount}")
            rules = get_all_rules()

            result = _parse_generic_csv(f.name, format_spec, rules)

            assert len(result.transactions) == 2
            assert len(result.skipped_rows) == 0
        finally:
            os.unlink(f.name)

    def test_skipped_row_has_raw_data(self):
        """SkippedRow should include raw line data for debugging."""
        csv_content = """Date,Description,Amount
BAD_DATE,COFFEE SHOP,-5.00
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()  # Close before parsing (required on Windows)

            format_spec = parse_format_string("{date:%m/%d/%Y},{description},{amount}")
            rules = get_all_rules()

            result = _parse_generic_csv(f.name, format_spec, rules)

            assert len(result.skipped_rows) == 1
            skip = result.skipped_rows[0]
            assert skip.raw_data is not None
            assert 'BAD_DATE' in skip.raw_data
        finally:
            os.unlink(f.name)


class TestDateFormatDetection:
    """Tests for date format auto-detection."""

    def test_detect_two_digit_year(self):
        """Should detect MM/DD/YY format (2-digit year)."""
        values = ['01/15/24', '02/28/25', '12/31/23']
        fmt, desc = _detect_date_format(values)
        assert fmt == '%m/%d/%y'

    def test_detect_four_digit_year(self):
        """Should detect MM/DD/YYYY format (4-digit year)."""
        values = ['01/15/2024', '02/28/2025', '12/31/2023']
        fmt, desc = _detect_date_format(values)
        assert fmt == '%m/%d/%Y'

    def test_detect_iso_format(self):
        """Should detect YYYY-MM-DD (ISO) format."""
        values = ['2024-01-15', '2025-02-28', '2023-12-31']
        fmt, desc = _detect_date_format(values)
        assert fmt == '%Y-%m-%d'

    def test_detect_european_format(self):
        """Should detect DD.MM.YYYY (European) format."""
        values = ['15.01.2024', '28.02.2025', '31.12.2023']
        fmt, desc = _detect_date_format(values)
        assert fmt == '%d.%m.%Y'

    def test_detect_with_empty_values(self):
        """Should handle empty values gracefully."""
        values = ['', '01/15/24', '', '02/28/24']
        fmt, desc = _detect_date_format(values)
        assert fmt == '%m/%d/%y'

    def test_fallback_to_default(self):
        """Should fall back to default if no pattern matches."""
        values = ['not-a-date', 'also-not-a-date']
        fmt, desc = _detect_date_format(values)
        assert fmt == '%m/%d/%Y'  # Default
        assert 'default' in desc.lower()


class TestExportJson:
    """Tests for export_json function."""

    def _create_transactions(self, txn_data):
        """Create test transaction dicts."""
        transactions = []
        for i, (merchant, amount, category, tags, txn_date) in enumerate(txn_data):
            transactions.append({
                'date': txn_date,
                'description': merchant,
                'raw_description': merchant,
                'merchant': merchant,
                'amount': amount,
                'category': category,
                'subcategory': 'General',
                'source': 'test.csv',
                'match_info': {'tags': tags} if tags else None,
                'tags': tags or [],
                'excluded': None,
            })
        return transactions

    def test_export_json_with_by_month(self):
        """export_json should handle by_month data correctly.
        
        Regression test: by_month stores floats, not dicts with 'total'/'count'.
        """
        txns = self._create_transactions([
            ('GROCERY STORE', 50.00, 'Food', [], date(2025, 1, 15)),
            ('COFFEE SHOP', 5.00, 'Food', [], date(2025, 1, 16)),
            ('RESTAURANT', 25.00, 'Food', [], date(2025, 2, 10)),
        ])

        stats = analyze_transactions(txns)

        # This should not raise "TypeError: 'float' object is not subscriptable"
        json_output = export_json(stats)
        
        # Verify it's valid JSON
        parsed = json.loads(json_output)
        
        # Verify by_month structure
        assert 'by_month' in parsed
        assert '2025-01' in parsed['by_month']
        assert '2025-02' in parsed['by_month']
        # Should have total key
        assert 'total' in parsed['by_month']['2025-01']
        assert parsed['by_month']['2025-01']['total'] == 55.0
        assert parsed['by_month']['2025-02']['total'] == 25.0


class TestReportJsonDeterminism:
    """The report JSON is diffed against the previous run, so it must be reproducible."""

    def test_pattern_tags_sorted_when_list(self):
        """match_info['tags'] arrives as a list built from a set - sort it anyway."""
        result = build_merchant_json('AMAZON', {
            'match_info': {'pattern': 'AMAZON*', 'source': 'merchants.rules',
                           'tags': ['zeta', 'alpha', 'mid']},
        })

        assert result['pattern']['tags'] == ['alpha', 'mid', 'zeta']

    def test_pattern_tags_sorted_when_set(self):
        """The path the dead isinstance guard used to cover."""
        result = build_merchant_json('AMAZON', {
            'match_info': {'pattern': 'AMAZON*', 'source': 'merchants.rules',
                           'tags': {'zeta', 'alpha', 'mid'}},
        })

        assert result['pattern']['tags'] == ['alpha', 'mid', 'zeta']

    def test_source_names_dedupe_preserves_declaration_order(self):
        """Duplicate source names collapse without being reordered."""
        data_sources = [
            {'name': 'B', 'file': 'b1.csv'},
            {'name': 'A', 'file': 'a.csv'},
            {'name': 'B', 'file': 'b2.csv'},
        ]

        assert collect_source_names(data_sources) == ['B', 'A']

    def test_source_names_excludes_supplemental(self):
        """Supplemental sources produce no transactions, so they stay out of the subtitle."""
        data_sources = [
            {'name': 'B', 'file': 'b.csv'},
            {'name': 'Orders', 'file': 'orders.csv', '_supplemental': True},
            {'name': 'A', 'file': 'a.csv'},
        ]

        assert collect_source_names(data_sources) == ['B', 'A']


class TestExportCsv:
    """Tests for export_csv function."""

    def _create_transactions(self, txn_data):
        """Create test transaction dicts."""
        transactions = []
        for i, (merchant, amount, category, tags, txn_date) in enumerate(txn_data):
            transactions.append({
                'date': txn_date,
                'description': merchant,
                'raw_description': merchant,
                'merchant': merchant,
                'amount': amount,
                'category': category,
                'subcategory': 'General',
                'source': 'test.csv',
                'match_info': {'tags': tags} if tags else None,
                'tags': tags or [],
                'excluded': None,
            })
        return transactions

    def test_export_csv_basic(self):
        """export_csv should produce valid CSV with all columns."""
        txns = self._create_transactions([
            ('GROCERY STORE', 50.00, 'Food', ['groceries'], date(2025, 1, 15)),
            ('COFFEE SHOP', 5.00, 'Food', [], date(2025, 1, 16)),
        ])

        stats = analyze_transactions(txns)
        csv_output = export_csv(stats)

        # Parse CSV
        import csv
        import io
        reader = csv.DictReader(io.StringIO(csv_output))
        rows = list(reader)

        # Verify headers
        assert 'date' in reader.fieldnames
        assert 'description' in reader.fieldnames
        assert 'amount' in reader.fieldnames
        assert 'merchant' in reader.fieldnames
        assert 'category' in reader.fieldnames
        assert 'subcategory' in reader.fieldnames
        assert 'source' in reader.fieldnames
        assert 'tags' in reader.fieldnames

        # Verify we have 2 rows
        assert len(rows) == 2

    def test_export_csv_date_format(self):
        """export_csv should use YYYY-MM-DD date format for sorting."""
        txns = self._create_transactions([
            ('GROCERY STORE', 50.00, 'Food', [], date(2025, 1, 15)),
            ('COFFEE SHOP', 5.00, 'Food', [], date(2025, 12, 5)),
        ])

        stats = analyze_transactions(txns)
        csv_output = export_csv(stats)

        import csv
        import io
        reader = csv.DictReader(io.StringIO(csv_output))
        rows = list(reader)

        # Check dates are ISO format
        dates = [r['date'] for r in rows]
        assert '2025-01-15' in dates
        assert '2025-12-05' in dates

    def test_export_csv_sorted_by_date(self):
        """export_csv should sort transactions by date."""
        txns = self._create_transactions([
            ('LATE', 50.00, 'Food', [], date(2025, 12, 1)),
            ('EARLY', 5.00, 'Food', [], date(2025, 1, 1)),
            ('MIDDLE', 25.00, 'Food', [], date(2025, 6, 15)),
        ])

        stats = analyze_transactions(txns)
        csv_output = export_csv(stats)

        import csv
        import io
        reader = csv.DictReader(io.StringIO(csv_output))
        rows = list(reader)

        # Verify chronological order
        assert rows[0]['date'] == '2025-01-01'
        assert rows[1]['date'] == '2025-06-15'
        assert rows[2]['date'] == '2025-12-01'

    def test_export_csv_tags_semicolon_separated(self):
        """export_csv should use semicolons to separate tags."""
        txns = self._create_transactions([
            ('STORE', 50.00, 'Shopping', ['business', 'reimbursable'], date(2025, 1, 15)),
        ])

        stats = analyze_transactions(txns)
        csv_output = export_csv(stats)

        import csv
        import io
        reader = csv.DictReader(io.StringIO(csv_output))
        rows = list(reader)

        # Tags should be semicolon-separated and sorted
        assert rows[0]['tags'] == 'business;reimbursable'

    def test_export_csv_category_filter(self):
        """export_csv should respect category_filter."""
        txns = self._create_transactions([
            ('GROCERY', 50.00, 'Food', [], date(2025, 1, 15)),
            ('AMAZON', 100.00, 'Shopping', [], date(2025, 1, 16)),
        ])

        stats = analyze_transactions(txns)
        csv_output = export_csv(stats, category_filter='Food')

        import csv
        import io
        reader = csv.DictReader(io.StringIO(csv_output))
        rows = list(reader)

        # Only Food category
        assert len(rows) == 1
        assert rows[0]['category'] == 'Food'

    def test_export_csv_extra_fields(self):
        """export_csv should include extra_fields as additional columns."""
        txns = [{
            'date': date(2025, 1, 15),
            'description': 'PAYPAL PAYMENT',
            'raw_description': 'PAYPAL PAYMENT',
            'merchant': 'PayPal',
            'amount': 50.00,
            'category': 'Shopping',
            'subcategory': 'Online',
            'source': 'test.csv',
            'tags': [],
            'excluded': None,
            'extra_fields': {'paypal_merchant': 'Acme Corp', 'paypal_txn_id': '123ABC'},
        }]

        stats = analyze_transactions(txns)
        csv_output = export_csv(stats)

        import csv
        import io
        reader = csv.DictReader(io.StringIO(csv_output))
        rows = list(reader)

        # Extra fields should be columns
        assert 'paypal_merchant' in reader.fieldnames
        assert 'paypal_txn_id' in reader.fieldnames
        assert rows[0]['paypal_merchant'] == 'Acme Corp'
        assert rows[0]['paypal_txn_id'] == '123ABC'


class TestHtmlReportTupleKeyFallback:
    """Tests for HTML report generation with tuple by_merchant keys."""

    def test_write_summary_file_vue_falls_back_to_tuple_merchant_name(self, tmp_path):
        """HTML report should use tuple merchant names when data['name'] is unavailable."""
        txns = [
            {
                'date': date(2025, 1, 5),
                'description': 'ROCHESTER PUBLIC SCHOOLS CAFE',
                'raw_description': 'ROCHESTER PUBLIC SCHOOLS CAFE',
                'merchant': 'Rochester Public Schools',
                'amount': 42.50,
                'category': 'Food',
                'subcategory': 'School Meals',
                'source': 'test.csv',
                'tags': [],
                'excluded': None,
            },
            {
                'date': date(2025, 1, 12),
                'description': 'ROCHESTER PUBLIC SCHOOLS ACTIVITY FEE',
                'raw_description': 'ROCHESTER PUBLIC SCHOOLS ACTIVITY FEE',
                'merchant': 'Rochester Public Schools',
                'amount': 75.00,
                'category': 'Education',
                'subcategory': 'Fees',
                'source': 'test.csv',
                'tags': [],
                'excluded': None,
            },
        ]

        stats = analyze_transactions(txns)
        for data in stats['by_merchant'].values():
            data.pop('name', None)

        output_path = tmp_path / 'report.html'
        write_summary_file_vue(stats, output_path, title='Tuple Key Report')

        report_html = output_path.read_text(encoding='utf-8')
        assert 'Rochester Public Schools' in report_html
        assert "('Rochester Public Schools', 'Food', 'School Meals')" not in report_html


class TestParseAmount:
    """Tests for parse_amount function with different locales."""

    def test_us_format_simple(self):
        """Parse simple US format amounts."""
        assert parse_amount('123.45') == 123.45
        assert parse_amount('0.99') == 0.99
        assert parse_amount('100') == 100.0

    def test_us_format_with_thousands(self):
        """Parse US format with thousands separator."""
        assert parse_amount('1,234.56') == 1234.56
        assert parse_amount('12,345.67') == 12345.67
        assert parse_amount('1,234,567.89') == 1234567.89

    def test_us_format_with_currency(self):
        """Parse US format with currency symbols."""
        assert parse_amount('$123.45') == 123.45
        assert parse_amount('$1,234.56') == 1234.56
        assert parse_amount('€100.00') == 100.0
        assert parse_amount('£50.00') == 50.0
        assert parse_amount('¥1000') == 1000.0

    def test_us_format_parenthetical_negative(self):
        """Parse parenthetical negatives (accounting format)."""
        assert parse_amount('(123.45)') == -123.45
        assert parse_amount('(1,234.56)') == -1234.56
        assert parse_amount('($50.00)') == -50.0

    def test_us_format_with_whitespace(self):
        """Parse amounts with leading/trailing whitespace."""
        assert parse_amount('  123.45  ') == 123.45
        assert parse_amount('\t$100.00\n') == 100.0

    def test_european_format_simple(self):
        """Parse simple European format amounts."""
        assert parse_amount('123,45', decimal_separator=',') == 123.45
        assert parse_amount('0,99', decimal_separator=',') == 0.99
        assert parse_amount('100', decimal_separator=',') == 100.0

    def test_european_format_with_thousands(self):
        """Parse European format with period as thousands separator."""
        assert parse_amount('1.234,56', decimal_separator=',') == 1234.56
        assert parse_amount('12.345,67', decimal_separator=',') == 12345.67
        assert parse_amount('1.234.567,89', decimal_separator=',') == 1234567.89

    def test_european_format_with_space_thousands(self):
        """Parse European format with space as thousands separator."""
        assert parse_amount('1 234,56', decimal_separator=',') == 1234.56
        assert parse_amount('12 345,67', decimal_separator=',') == 12345.67

    def test_european_format_with_currency(self):
        """Parse European format with currency symbols."""
        assert parse_amount('€1.234,56', decimal_separator=',') == 1234.56
        assert parse_amount('€123,45', decimal_separator=',') == 123.45
        assert parse_amount('$100,00', decimal_separator=',') == 100.0

    def test_european_format_parenthetical_negative(self):
        """Parse European parenthetical negatives."""
        assert parse_amount('(123,45)', decimal_separator=',') == -123.45
        assert parse_amount('(1.234,56)', decimal_separator=',') == -1234.56


class TestParseGenericCsvDecimalSeparator:
    """Tests for parse_generic_csv with decimal_separator option."""

    def test_us_format_csv(self):
        """Parse CSV with US number format (default)."""
        csv_content = """Date,Description,Amount
01/15/2025,GROCERY STORE,123.45
01/16/2025,COFFEE SHOP,5.99
01/17/2025,BIG PURCHASE,"1,234.56"
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            rules = get_all_rules()
            format_spec = parse_format_string('{date:%m/%d/%Y},{description},{amount}')
            txns = parse_generic_csv(
                f.name,
                format_spec,
                rules
            )

            assert len(txns) == 3
            assert txns[0]['amount'] == 123.45
            assert txns[1]['amount'] == 5.99
            assert txns[2]['amount'] == 1234.56
        finally:
            os.unlink(f.name)

    def test_european_format_csv(self):
        """Parse CSV with European number format."""
        # Note: CSV is still comma-delimited, but amounts use European format
        csv_content = """Date,Description,Amount
15.01.2025,GROCERY STORE,"123,45"
16.01.2025,COFFEE SHOP,"5,99"
17.01.2025,BIG PURCHASE,"1.234,56"
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            rules = get_all_rules()
            format_spec = parse_format_string('{date:%d.%m.%Y},{description},{amount}')
            txns = parse_generic_csv(
                f.name,
                format_spec,
                rules,
                decimal_separator=','
            )

            assert len(txns) == 3
            assert txns[0]['amount'] == 123.45
            assert txns[1]['amount'] == 5.99
            assert txns[2]['amount'] == 1234.56
        finally:
            os.unlink(f.name)

    def test_european_format_with_negative(self):
        """Parse European CSV with negative amounts (credits/refunds)."""
        csv_content = """Date,Description,Amount
15.01.2025,REFUND,"-500,00"
16.01.2025,PURCHASE,"250,00"
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            rules = get_all_rules()
            format_spec = parse_format_string('{date:%d.%m.%Y},{description},{amount}')
            txns = parse_generic_csv(
                f.name,
                format_spec,
                rules,
                decimal_separator=','
            )

            assert len(txns) == 2
            # Negative amounts are preserved (credits/refunds)
            assert txns[0]['amount'] == -500.0
            assert txns[0]['is_credit'] == True
            # Positive amounts are expenses
            assert txns[1]['amount'] == 250.0
            assert txns[1]['is_credit'] == False
        finally:
            os.unlink(f.name)

    def test_mixed_sources_different_separators(self):
        """Simulate mixed sources with different decimal separators."""
        # US format CSV
        us_csv = """Date,Description,Amount
01/15/2025,US STORE,100.50
"""
        # European format CSV (amounts quoted to handle comma)
        eu_csv = """Date,Description,Amount
15.01.2025,EU STORE,"100,50"
"""
        us_f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        eu_f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            us_f.write(us_csv)
            us_f.close()
            eu_f.write(eu_csv)
            eu_f.close()

            rules = get_all_rules()

            # Parse US format
            us_format = parse_format_string('{date:%m/%d/%Y},{description},{amount}')
            us_txns = parse_generic_csv(
                us_f.name,
                us_format,
                rules,
                decimal_separator='.'
            )

            # Parse European format
            eu_format = parse_format_string('{date:%d.%m.%Y},{description},{amount}')
            eu_txns = parse_generic_csv(
                eu_f.name,
                eu_format,
                rules,
                decimal_separator=','
            )

            # Both should parse to same value
            assert us_txns[0]['amount'] == 100.50
            assert eu_txns[0]['amount'] == 100.50
        finally:
            os.unlink(us_f.name)
            os.unlink(eu_f.name)


class TestDateFormatWithSpaces:
    """Tests for date formats that include spaces (e.g., '%d %b %y' for '30 Dec 25')."""

    def test_australian_date_format_with_spaces(self):
        """Parse CSV with Australian date format containing spaces (issue #42)."""
        csv_content = """Date,Amount,Description
30 Dec 25,-66.08,ALDI STORES HORNSBY
31 Dec 25,-25.50,WOOLWORTHS SYDNEY
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            rules = get_all_rules()
            # Format with spaces in date: %d %b %y (e.g., "30 Dec 25")
            format_spec = parse_format_string('{date:%d %b %y},{amount},{description}')
            txns = parse_generic_csv(f.name, format_spec, rules)

            assert len(txns) == 2
            # Verify dates are parsed correctly
            assert txns[0]['date'].day == 30
            assert txns[0]['date'].month == 12
            assert txns[0]['date'].year == 2025
            assert txns[1]['date'].day == 31
            assert txns[1]['date'].month == 12
            # Verify amounts are parsed
            assert txns[0]['amount'] == -66.08
            assert txns[1]['amount'] == -25.50
        finally:
            os.unlink(f.name)

    def test_date_format_without_spaces_still_strips_suffix(self):
        """Date format without spaces should still strip day suffix (e.g., '01/15/2025 Mon')."""
        csv_content = """Date,Description,Amount
01/15/2025  Mon,GROCERY STORE,123.45
01/16/2025  Tue,COFFEE SHOP,5.99
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            rules = get_all_rules()
            # Format WITHOUT spaces - should strip trailing day suffix
            format_spec = parse_format_string('{date:%m/%d/%Y},{description},{amount}')
            txns = parse_generic_csv(f.name, format_spec, rules)

            assert len(txns) == 2
            # Verify dates are parsed correctly (day suffix stripped)
            assert txns[0]['date'].month == 1
            assert txns[0]['date'].day == 15
            assert txns[0]['date'].year == 2025
        finally:
            os.unlink(f.name)

    def test_full_month_name_date_format(self):
        """Parse date format with full month name and spaces."""
        csv_content = """Date,Description,Amount
15 January 2025,GROCERY STORE,50.00
16 February 2025,COFFEE SHOP,5.99
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            rules = get_all_rules()
            # Full month name format: %d %B %Y (e.g., "15 January 2025")
            format_spec = parse_format_string('{date:%d %B %Y},{description},{amount}')
            txns = parse_generic_csv(f.name, format_spec, rules)

            assert len(txns) == 2
            assert txns[0]['date'].day == 15
            assert txns[0]['date'].month == 1
            assert txns[0]['date'].year == 2025
            assert txns[1]['date'].day == 16
            assert txns[1]['date'].month == 2
        finally:
            os.unlink(f.name)

    def test_iso_date_format(self):
        """Parse ISO date format (YYYY-MM-DD) without spaces."""
        csv_content = """Date,Description,Amount
2025-01-15,GROCERY STORE,50.00
2025-02-16,COFFEE SHOP,5.99
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            rules = get_all_rules()
            format_spec = parse_format_string('{date:%Y-%m-%d},{description},{amount}')
            txns = parse_generic_csv(f.name, format_spec, rules)

            assert len(txns) == 2
            assert txns[0]['date'].year == 2025
            assert txns[0]['date'].month == 1
            assert txns[0]['date'].day == 15
        finally:
            os.unlink(f.name)

    def test_date_with_time_component(self):
        """Parse date format with time component (spaces in format)."""
        csv_content = """Date,Description,Amount
2025-01-15 14:30,GROCERY STORE,50.00
2025-02-16 09:15,COFFEE SHOP,5.99
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            rules = get_all_rules()
            # Date-time format with space between date and time
            format_spec = parse_format_string('{date:%Y-%m-%d %H:%M},{description},{amount}')
            txns = parse_generic_csv(f.name, format_spec, rules)

            assert len(txns) == 2
            assert txns[0]['date'].year == 2025
            assert txns[0]['date'].month == 1
            assert txns[0]['date'].day == 15
            assert txns[0]['date'].hour == 14
            assert txns[0]['date'].minute == 30
        finally:
            os.unlink(f.name)

    def test_european_date_format_with_dots(self):
        """Parse European date format with dots (DD.MM.YYYY)."""
        csv_content = """Date,Description,Amount
15.01.2025,GROCERY STORE,50.00
16.02.2025,COFFEE SHOP,5.99
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            rules = get_all_rules()
            format_spec = parse_format_string('{date:%d.%m.%Y},{description},{amount}')
            txns = parse_generic_csv(f.name, format_spec, rules)

            assert len(txns) == 2
            assert txns[0]['date'].day == 15
            assert txns[0]['date'].month == 1
            assert txns[0]['date'].year == 2025
        finally:
            os.unlink(f.name)

    def test_date_with_leading_trailing_spaces(self):
        """Dates with extra leading/trailing spaces should be trimmed."""
        csv_content = """Date,Description,Amount
  01/15/2025  ,GROCERY STORE,50.00
   01/16/2025   ,COFFEE SHOP,5.99
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            rules = get_all_rules()
            format_spec = parse_format_string('{date:%m/%d/%Y},{description},{amount}')
            txns = parse_generic_csv(f.name, format_spec, rules)

            assert len(txns) == 2
            assert txns[0]['date'].month == 1
            assert txns[0]['date'].day == 15
        finally:
            os.unlink(f.name)

    def test_abbreviated_month_name_with_period(self):
        """Parse date with abbreviated month that includes period."""
        csv_content = """Date,Description,Amount
15 Jan. 2025,GROCERY STORE,50.00
16 Feb. 2025,COFFEE SHOP,5.99
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            rules = get_all_rules()
            # Format with abbreviated month and period: "15 Jan. 2025"
            format_spec = parse_format_string('{date:%d %b. %Y},{description},{amount}')
            txns = parse_generic_csv(f.name, format_spec, rules)

            assert len(txns) == 2
            assert txns[0]['date'].day == 15
            assert txns[0]['date'].month == 1
            assert txns[0]['date'].year == 2025
        finally:
            os.unlink(f.name)

    def test_multiple_spaces_in_date_format(self):
        """Date format with multiple spaces should be handled correctly."""
        csv_content = """Date,Description,Amount
15  Jan  2025,GROCERY STORE,50.00
16  Feb  2025,COFFEE SHOP,5.99
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            rules = get_all_rules()
            # Format with double spaces: "15  Jan  2025"
            format_spec = parse_format_string('{date:%d  %b  %Y},{description},{amount}')
            txns = parse_generic_csv(f.name, format_spec, rules)

            assert len(txns) == 2
            assert txns[0]['date'].day == 15
            assert txns[0]['date'].month == 1
        finally:
            os.unlink(f.name)

    def test_date_with_day_suffix_multiple_spaces(self):
        """Date without spaces in format should strip suffix even with multiple spaces."""
        csv_content = """Date,Description,Amount
01/15/2025    Wednesday,GROCERY STORE,50.00
01/16/2025  Thu,COFFEE SHOP,5.99
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            rules = get_all_rules()
            # Format without spaces - should strip any suffix
            format_spec = parse_format_string('{date:%m/%d/%Y},{description},{amount}')
            txns = parse_generic_csv(f.name, format_spec, rules)

            assert len(txns) == 2
            assert txns[0]['date'].month == 1
            assert txns[0]['date'].day == 15
        finally:
            os.unlink(f.name)

    def test_two_digit_year_format(self):
        """Parse date with two-digit year."""
        csv_content = """Date,Description,Amount
01/15/25,GROCERY STORE,50.00
12/31/25,COFFEE SHOP,5.99
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            rules = get_all_rules()
            format_spec = parse_format_string('{date:%m/%d/%y},{description},{amount}')
            txns = parse_generic_csv(f.name, format_spec, rules)

            assert len(txns) == 2
            assert txns[0]['date'].month == 1
            assert txns[0]['date'].day == 15
            assert txns[0]['date'].year == 2025
        finally:
            os.unlink(f.name)


class TestCustomCaptures:
    """Tests for custom column captures with description templates."""

    def test_two_column_capture(self):
        """Capture two columns and combine with template."""
        csv_content = """Date,Type,Merchant,Amount
01/15/2025,Card payment,STARBUCKS COFFEE,25.50
01/16/2025,Transfer,JOHN SMITH,500.00
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            rules = get_all_rules()
            format_spec = parse_format_string(
                '{date:%m/%d/%Y},{type},{merchant},{amount}',
                description_template='{merchant} ({type})'
            )
            txns = parse_generic_csv(f.name, format_spec, rules)

            assert len(txns) == 2
            # Check raw_description contains combined value
            assert txns[0]['raw_description'] == 'STARBUCKS COFFEE (Card payment)'
            assert txns[1]['raw_description'] == 'JOHN SMITH (Transfer)'
        finally:
            os.unlink(f.name)

    def test_template_ordering(self):
        """Template can reorder captured columns."""
        csv_content = """Date,First,Second,Amount
01/15/2025,AAA,BBB,10.00
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            rules = get_all_rules()
            # Capture columns as 'first' and 'second', but template puts second first
            format_spec = parse_format_string(
                '{date:%m/%d/%Y},{first},{second},{amount}',
                description_template='{second} - {first}'
            )
            txns = parse_generic_csv(f.name, format_spec, rules)

            assert len(txns) == 1
            assert txns[0]['raw_description'] == 'BBB - AAA'
        finally:
            os.unlink(f.name)

    def test_mixed_mode_creates_extra_fields(self):
        """Mixing {description} with custom captures creates extra_fields for field.* access."""
        format_spec = parse_format_string('{date},{description},{merchant},{amount}')

        # {description} is captured directly
        assert format_spec.description_column == 1
        # Other captures become extra_fields for field.* access in rules
        assert format_spec.extra_fields == {'merchant': 2}
        # No custom_captures (that's only for template mode)
        assert format_spec.custom_captures is None

    def test_custom_captures_require_template(self):
        """Custom captures without template raises error."""
        with pytest.raises(ValueError) as exc_info:
            parse_format_string('{date},{type},{merchant},{amount}')

        assert 'require a description template' in str(exc_info.value)

    def test_supplemental_source_only_requires_date(self):
        """Supplemental sources only require {date}, not {amount} or {description}."""
        # This should NOT raise - supplemental sources don't need amount
        format_spec = parse_format_string(
            '{order_id},{item},{price},{date}',
            description_template='{item}',
            supplemental=True
        )

        assert format_spec.date_column == 3
        assert format_spec.amount_column is None  # No amount required
        assert format_spec.custom_captures == {'order_id': 0, 'item': 1, 'price': 2}

    def test_supplemental_source_without_amount_fails_for_regular(self):
        """Regular (non-supplemental) sources still require {amount}."""
        with pytest.raises(ValueError) as exc_info:
            parse_format_string(
                '{order_id},{item},{price},{date}',
                description_template='{item}',
                supplemental=False  # Regular source
            )

        assert 'Missing required fields' in str(exc_info.value)
        assert 'amount' in str(exc_info.value)

    def test_supplemental_source_with_custom_fields(self):
        """Supplemental sources can have arbitrary custom fields."""
        format_spec = parse_format_string(
            '{date},{order_id},{title},{publisher},{price},{subscription_info}',
            description_template='{title} - {publisher}',
            supplemental=True
        )

        assert format_spec.date_column == 0
        assert format_spec.amount_column is None
        assert format_spec.custom_captures == {
            'order_id': 1,
            'title': 2,
            'publisher': 3,
            'price': 4,
            'subscription_info': 5
        }
        assert format_spec.description_template == '{title} - {publisher}'

    def test_template_references_missing_capture(self):
        """Template referencing non-captured field raises error."""
        with pytest.raises(ValueError) as exc_info:
            parse_format_string(
                '{date},{type},{merchant},{amount}',
                description_template='{vendor}'  # 'vendor' not captured
            )

        assert "'{vendor}'" in str(exc_info.value)
        assert 'not captured' in str(exc_info.value)

    def test_simple_description_still_works(self):
        """Mode 1 with {description} continues to work."""
        csv_content = """Date,Description,Amount
01/15/2025,STARBUCKS COFFEE,25.50
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            rules = get_all_rules()
            format_spec = parse_format_string('{date:%m/%d/%Y},{description},{amount}')
            txns = parse_generic_csv(f.name, format_spec, rules)

            assert len(txns) == 1
            assert txns[0]['raw_description'] == 'STARBUCKS COFFEE'
        finally:
            os.unlink(f.name)

    def test_asterisk_skip_column_alias(self):
        """Test that {*} works as an alias for {_} to skip columns."""
        csv_content = """Date,Amount,Ignored1,Ignored2,Description
01/15/2025,25.50,*,,STARBUCKS COFFEE
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            rules = get_all_rules()
            # Use {*} instead of {_} to skip columns - should work
            format_spec = parse_format_string('{date:%m/%d/%Y},{amount},{*},{*},{description}')
            txns = parse_generic_csv(f.name, format_spec, rules)

            assert len(txns) == 1
            assert txns[0]['raw_description'] == 'STARBUCKS COFFEE'
            assert txns[0]['amount'] == 25.50
        finally:
            os.unlink(f.name)

    def test_mixed_asterisk_and_underscore_skip(self):
        """Test that {*} and {_} can be mixed in the same format string."""
        csv_content = """Date,Amount,Skip1,Skip2,Description
01/15/2025,30.00,ignored,also_ignored,MERCHANT NAME
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            rules = get_all_rules()
            # Mix {*} and {_} - both should skip
            format_spec = parse_format_string('{date:%m/%d/%Y},{amount},{*},{_},{description}')
            txns = parse_generic_csv(f.name, format_spec, rules)

            assert len(txns) == 1
            assert txns[0]['raw_description'] == 'MERCHANT NAME'
            assert txns[0]['amount'] == 30.00
        finally:
            os.unlink(f.name)


class TestCurrencyFormatting:
    """Tests for currency formatting functions."""

    def test_format_currency_default(self):
        """Test default USD formatting."""
        from tally.analyzer import format_currency
        assert format_currency(1234) == "$1,234"
        assert format_currency(0) == "$0"
        assert format_currency(1000000) == "$1,000,000"

    def test_format_currency_prefix(self):
        """Test prefix currency formats (Euro, Pound)."""
        from tally.analyzer import format_currency
        assert format_currency(1234, "€{amount}") == "€1,234"
        assert format_currency(1234, "£{amount}") == "£1,234"

    def test_format_currency_suffix(self):
        """Test suffix currency formats (Polish Złoty)."""
        from tally.analyzer import format_currency
        assert format_currency(1234, "{amount} zł") == "1,234 zł"
        assert format_currency(1234, "{amount} kr") == "1,234 kr"

    def test_format_currency_decimal(self):
        """Test currency formatting with decimals."""
        from tally.analyzer import format_currency_decimal
        assert format_currency_decimal(1234.56) == "$1,234.56"
        assert format_currency_decimal(1234.56, "€{amount}") == "€1,234.56"
        assert format_currency_decimal(1234.56, "{amount} zł") == "1,234.56 zł"

    def test_format_currency_negative(self):
        """Negative amounts put the sign before the currency symbol.

        This matches formatCurrency() in spending_report.js, so the terminal
        summary and the HTML report render the same value the same way.
        """
        from tally.analyzer import format_currency, format_currency_decimal
        assert format_currency(-1234) == "-$1,234"
        assert format_currency(-1234, "{amount} zł") == "-1,234 zł"
        assert format_currency(-1234, "€{amount}") == "-€1,234"
        assert format_currency_decimal(-1234.56) == "-$1,234.56"
        # Values that round to zero must not pick up a stray minus sign.
        assert format_currency(-0.4) == "$0"
        assert format_currency_decimal(-0.001) == "$0.00"


class TestRegexDelimiter:
    """Tests for regex-based delimiter parsing (for fixed-width formats like BOA)."""

    def test_regex_delimiter_basic(self):
        """Parse a fixed-width file using regex delimiter."""
        # BOA-style format: Date  Description  Amount  Balance
        txt_content = """01/15/2025  GROCERY STORE PURCHASE                          -123.45     1000.00
01/16/2025  COFFEE SHOP SEATTLE WA                            -5.99      994.01
01/17/2025  BIG PURCHASE FROM STORE                        -1234.56      -240.55
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.txt', delete=False)
        try:
            f.write(txt_content)
            f.close()

            rules = get_all_rules()
            # Regex to capture: date, description, amount (negative only), balance
            format_spec = parse_format_string('{date:%m/%d/%Y}, {description}, {-amount}, {_}')
            # Only match negative amounts (debits)
            format_spec.delimiter = r"regex:^(\d{2}/\d{2}/\d{4})\s+(.+?)\s+(-[\d,]+\.\d{2})\s+([-\d,]+\.\d{2})$"
            format_spec.has_header = False

            txns = parse_generic_csv(f.name, format_spec, rules)

            assert len(txns) == 3
            # Amounts should be positive after negation
            assert txns[0]['amount'] == 123.45
            assert txns[1]['amount'] == 5.99
            assert txns[2]['amount'] == 1234.56
            # Descriptions should be captured
            assert 'GROCERY' in txns[0]['raw_description']
            assert 'COFFEE' in txns[1]['raw_description']
        finally:
            os.unlink(f.name)

    def test_regex_delimiter_skips_credits(self):
        """Regex pattern that only matches debits should skip credits."""
        txt_content = """01/15/2025  PAYCHECK DIRECT DEPOSIT                        1000.00     2000.00
01/16/2025  COFFEE SHOP                                        -5.99     1994.01
01/17/2025  TRANSFER IN                                       500.00     2494.01
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.txt', delete=False)
        try:
            f.write(txt_content)
            f.close()

            rules = get_all_rules()
            format_spec = parse_format_string('{date:%m/%d/%Y}, {description}, {-amount}, {_}')
            # Only match negative amounts (debits) - note the - before [\d,]
            format_spec.delimiter = r"regex:^(\d{2}/\d{2}/\d{4})\s+(.+?)\s+(-[\d,]+\.\d{2})\s+([\d,]+\.\d{2})$"
            format_spec.has_header = False

            txns = parse_generic_csv(f.name, format_spec, rules)

            # Only the debit should be captured
            assert len(txns) == 1
            assert txns[0]['amount'] == 5.99
            assert 'COFFEE' in txns[0]['raw_description']
        finally:
            os.unlink(f.name)

    def test_tab_delimiter(self):
        """Parse a tab-separated file."""
        tsv_content = "Date\tDescription\tAmount\n01/15/2025\tGROCERY STORE\t123.45\n01/16/2025\tCOFFEE SHOP\t5.99\n"
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.tsv', delete=False)
        try:
            f.write(tsv_content)
            f.close()

            rules = get_all_rules()
            format_spec = parse_format_string('{date:%m/%d/%Y}, {description}, {amount}')
            format_spec.delimiter = 'tab'

            txns = parse_generic_csv(f.name, format_spec, rules)

            assert len(txns) == 2
            assert txns[0]['amount'] == 123.45
            assert txns[1]['amount'] == 5.99
        finally:
            os.unlink(f.name)

    def test_semicolon_delimiter_with_european_format(self):
        """Parse a semicolon-delimited file with European number format.

        This tests European bank format:
        - Semicolon (;) as field delimiter
        - Comma (,) as decimal separator
        - Period (.) as thousands separator

        Example: -8.000,00 means -8000.00
        """
        csv_content = """Date;Description;Amount
15-01-2025;SUPERMARKET PURCHASE;-148,00
16-01-2025;ONLINE TRANSFER;-8.000,00
17-01-2025;SALARY DEPOSIT;9.132,36
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False, encoding='utf-8')
        try:
            f.write(csv_content)
            f.close()

            rules = get_all_rules()
            format_spec = parse_format_string('{date:%d-%m-%Y},{description},{amount}')
            format_spec.delimiter = ';'

            txns = parse_generic_csv(
                f.name,
                format_spec,
                rules,
                decimal_separator=','
            )

            # Should parse 3 transactions
            assert len(txns) == 3, f"Expected 3 transactions, got {len(txns)}"
            assert txns[0]['amount'] == -148.00
            assert txns[1]['amount'] == -8000.00
            assert txns[2]['amount'] == 9132.36

        finally:
            os.unlink(f.name)


class TestAmountSignHandling:
    """Tests for amount sign handling - signs flow through, no auto-exclusion."""

    def test_account_type_raises_error(self):
        """account_type setting is no longer supported."""
        from tally.config_loader import resolve_source_format

        source = {
            'name': 'Test',
            'file': 'test.csv',
            'format': '{date}, {description}, {amount}',
            'account_type': 'bank',
        }

        with pytest.raises(ValueError) as exc_info:
            resolve_source_format(source)
        assert 'no longer supported' in str(exc_info.value)
        assert '{-amount}' in str(exc_info.value)  # Suggests the alternative

    def test_skip_negative_raises_error(self):
        """skip_negative setting is no longer supported."""
        from tally.config_loader import resolve_source_format

        source = {
            'name': 'Test',
            'file': 'test.csv',
            'format': '{date}, {description}, {amount}',
            'skip_negative': True,
        }

        with pytest.raises(ValueError) as exc_info:
            resolve_source_format(source)
        assert 'no longer supported' in str(exc_info.value)

    def test_amount_signs_preserved(self):
        """Amounts keep their signs from the CSV."""
        csv_content = """Date,Description,Amount
01/15/2025,PURCHASE,50.00
01/16/2025,REFUND,-25.00
01/17/2025,PAYMENT,-500.00
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            rules = get_all_rules()
            format_spec = parse_format_string('{date:%m/%d/%Y}, {description}, {amount}')

            txns = parse_generic_csv(f.name, format_spec, rules)

            assert len(txns) == 3
            assert txns[0]['amount'] == 50.00   # Positive preserved
            assert txns[1]['amount'] == -25.00  # Negative preserved
            assert txns[2]['amount'] == -500.00 # Negative preserved
            # No auto-exclusion
            assert txns[0].get('excluded') is None
            assert txns[1].get('excluded') is None
            assert txns[2].get('excluded') is None
        finally:
            os.unlink(f.name)

    def test_negate_amount_flips_signs(self):
        """Using {-amount} flips all signs."""
        csv_content = """Date,Description,Amount
01/15/2025,GROCERY STORE,-50.00
01/16/2025,PAYCHECK,2000.00
01/17/2025,COFFEE,-5.00
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            rules = get_all_rules()
            format_spec = parse_format_string('{date:%m/%d/%Y}, {description}, {-amount}')

            txns = parse_generic_csv(f.name, format_spec, rules)

            assert len(txns) == 3
            assert txns[0]['amount'] == 50.00    # -50 negated to +50
            assert txns[1]['amount'] == -2000.00 # +2000 negated to -2000
            assert txns[2]['amount'] == 5.00     # -5 negated to +5
            # No auto-exclusion - all transactions included
            assert txns[0].get('excluded') is None
            assert txns[1].get('excluded') is None
            assert txns[2].get('excluded') is None
        finally:
            os.unlink(f.name)

    def test_abs_amount_makes_all_positive(self):
        """Using {+amount} takes absolute value of all amounts."""
        csv_content = """Date,Description,Amount
01/15/2025,MORTGAGE PAYMENT,500.00
01/16/2025,ESCROW TAX,-200.00
01/17/2025,INSURANCE PAYMENT,-150.00
01/18/2025,PRINCIPAL,300.00
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            rules = get_all_rules()
            format_spec = parse_format_string('{date:%m/%d/%Y}, {description}, {+amount}')

            txns = parse_generic_csv(f.name, format_spec, rules)

            assert len(txns) == 4
            # All amounts should be positive (absolute value)
            assert txns[0]['amount'] == 500.00   # +500 stays +500
            assert txns[1]['amount'] == 200.00   # -200 becomes +200
            assert txns[2]['amount'] == 150.00   # -150 becomes +150
            assert txns[3]['amount'] == 300.00   # +300 stays +300
            # All should show as spending (positive), not credits
            assert txns[0]['is_credit'] == False
            assert txns[1]['is_credit'] == False
            assert txns[2]['is_credit'] == False
            assert txns[3]['is_credit'] == False
        finally:
            os.unlink(f.name)

    def test_abs_amount_with_small_amounts(self):
        """Using {+amount} handles small positive and negative amounts."""
        csv_content = """Date,Description,Amount
01/15/2025,SMALL POSITIVE,0.01
01/16/2025,SMALL NEGATIVE,-0.01
01/17/2025,ONE CENT,-0.99
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            rules = get_all_rules()
            format_spec = parse_format_string('{date:%m/%d/%Y}, {description}, {+amount}')

            txns = parse_generic_csv(f.name, format_spec, rules)

            assert len(txns) == 3
            assert txns[0]['amount'] == 0.01  # Stays positive
            assert txns[1]['amount'] == 0.01  # Negative becomes positive
            assert txns[2]['amount'] == 0.99  # Negative becomes positive
        finally:
            os.unlink(f.name)

    def test_abs_amount_with_large_amounts(self):
        """Using {+amount} handles large positive and negative amounts."""
        csv_content = """Date,Description,Amount
01/15/2025,LARGE POSITIVE,"123,456.78"
01/16/2025,LARGE NEGATIVE,"-98,765.43"
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            rules = get_all_rules()
            format_spec = parse_format_string('{date:%m/%d/%Y}, {description}, {+amount}')

            txns = parse_generic_csv(f.name, format_spec, rules)

            assert len(txns) == 2
            assert txns[0]['amount'] == 123456.78  # Stays positive
            assert txns[1]['amount'] == 98765.43   # Negative becomes positive
        finally:
            os.unlink(f.name)

    def test_abs_amount_excludes_nothing(self):
        """Using {+amount} means nothing is excluded as income - all are spending."""
        csv_content = """Date,Description,Amount
01/15/2025,PRINCIPAL PAYMENT,500.00
01/16/2025,TAX FROM ESCROW,-200.00
01/17/2025,INSURANCE FROM ESCROW,-150.00
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            rules = get_all_rules()
            format_spec = parse_format_string('{date:%m/%d/%Y}, {description}, {+amount}')

            txns = parse_generic_csv(f.name, format_spec, rules)

            assert len(txns) == 3
            # No transactions should be excluded
            for txn in txns:
                assert txn.get('excluded') is None
            # All amounts positive
            assert all(txn['amount'] > 0 for txn in txns)
        finally:
            os.unlink(f.name)

    def test_abs_amount_format_spec_flag(self):
        """Parse {+amount} sets abs_amount flag in FormatSpec."""
        format_spec = parse_format_string('{date:%m/%d/%Y}, {description}, {+amount}')
        assert format_spec.abs_amount == True
        assert format_spec.negate_amount == False

        format_spec = parse_format_string('{date:%m/%d/%Y}, {description}, {amount}')
        assert format_spec.abs_amount == False
        assert format_spec.negate_amount == False

        format_spec = parse_format_string('{date:%m/%d/%Y}, {description}, {-amount}')
        assert format_spec.abs_amount == False
        assert format_spec.negate_amount == True

    def test_is_credit_flag_set_correctly(self):
        """is_credit flag is True for negative amounts."""
        csv_content = """Date,Description,Amount
01/15/2025,PURCHASE,50.00
01/16/2025,REFUND,-25.00
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            rules = get_all_rules()
            format_spec = parse_format_string('{date:%m/%d/%Y}, {description}, {amount}')

            txns = parse_generic_csv(f.name, format_spec, rules)

            assert txns[0]['is_credit'] == False  # Positive = not credit
            assert txns[1]['is_credit'] == True   # Negative = credit
        finally:
            os.unlink(f.name)


class TestSpecialTags:
    """Tests for special tags that affect spending analysis (income, transfer)."""

    def _create_transactions(self, txn_list):
        """Helper to create transaction dicts for testing."""
        from datetime import datetime
        transactions = []
        for i, (desc, amount, category, tags) in enumerate(txn_list):
            transactions.append({
                'date': datetime(2025, 1, 15 + i),
                'description': desc,
                'raw_description': desc,
                'merchant': desc.split()[0],
                'amount': amount,
                'category': category,
                'subcategory': 'Test',
                'source': 'Test',
                'is_credit': amount < 0,
                'match_info': {'tags': tags} if tags else None,
                'tags': tags or [],
                'excluded': None,
            })
        return transactions

    def test_income_tag_tracked_separately(self):
        """Transactions with 'income' tag are tracked in income_total, not spending."""
        from tally.analyzer import analyze_transactions

        txns = self._create_transactions([
            ('GROCERY STORE', 50.00, 'Food', []),
            ('PAYCHECK DEPOSIT', 2000.00, 'Income', ['income']),
            ('COFFEE SHOP', 5.00, 'Food', []),
        ])

        stats = analyze_transactions(txns)

        # Income should be tracked separately
        assert stats['income_total'] == 2000.00
        # Spending should only include grocery + coffee = $55
        assert stats['spending_total'] == 55.00
        # Cash flow = income - spending
        assert stats['cash_flow'] == 2000.00 - 55.00

    def test_transfer_tag_tracked_separately(self):
        """Transactions with 'transfer' tag are tracked in transfers, not spending."""
        from tally.analyzer import analyze_transactions

        txns = self._create_transactions([
            ('GROCERY STORE', 50.00, 'Food', []),
            ('CC PAYMENT THANK YOU', 500.00, 'Finance', ['transfer']),  # Positive = transfer in
            ('COFFEE SHOP', 5.00, 'Food', []),
        ])

        stats = analyze_transactions(txns)

        # Positive transfer goes to transfers_in
        assert stats['transfers_in'] == 500.00
        assert stats['transfers_out'] == 0.0
        assert stats['transfers_net'] == 500.00
        # Spending should only include grocery + coffee = $55
        assert stats['spending_total'] == 55.00

    def test_refund_tag_not_special(self):
        """Refund tag is not special - refunds are tracked as credits."""
        from tally.analyzer import analyze_transactions

        txns = self._create_transactions([
            ('AMAZON PURCHASE', 100.00, 'Shopping', []),
            ('AMAZON REFUND', -25.00, 'Shopping', ['refund']),  # Just a regular tag
            ('GROCERY STORE', 50.00, 'Food', []),
        ])

        stats = analyze_transactions(txns)

        # Refund tracked as credit (now stored as positive value)
        assert stats['spending_total'] == 150.00  # 100 + 50
        assert stats['credits_total'] == 25.00    # Stored as positive
        # Cash flow: income - spending + credits = 0 - 150 + 25 = -125
        assert stats['cash_flow'] == -125.00

    def test_multiple_special_tags(self):
        """Multiple transactions with different special tags."""
        from tally.analyzer import analyze_transactions

        txns = self._create_transactions([
            ('GROCERY STORE', 50.00, 'Food', []),
            ('SALARY DEPOSIT', 3000.00, 'Income', ['income']),
            ('VENMO TRANSFER', 100.00, 'Finance', ['transfer']),
            ('AMAZON REFUND', -30.00, 'Shopping', []),  # Regular transaction (credit)
            ('COFFEE SHOP', 5.00, 'Food', []),
        ])

        stats = analyze_transactions(txns)

        # Income tracked separately
        assert stats['income_total'] == 3000.00
        # Transfer tracked separately (positive = in)
        assert stats['transfers_in'] == 100.00
        # Spending: grocery(50) + coffee(5) = 55
        assert stats['spending_total'] == 55.00
        # Credits: refund (now stored as positive)
        assert stats['credits_total'] == 30.00
        # Cash flow: income - spending + credits = 3000 - 55 + 30 = 2975
        assert stats['cash_flow'] == 2975.00

    def test_category_no_longer_excludes(self):
        """Categories like 'Transfers' no longer auto-exclude without tags."""
        from tally.analyzer import analyze_transactions

        txns = self._create_transactions([
            ('GROCERY STORE', 50.00, 'Food', []),
            ('VENMO PAYMENT', 100.00, 'Transfers', []),  # No transfer tag
            ('COFFEE SHOP', 5.00, 'Food', []),
        ])

        stats = analyze_transactions(txns)

        # All spending included (no special tags): 50 + 100 + 5 = 155
        assert stats['spending_total'] == 155.00
        # No income or transfers
        assert stats['income_total'] == 0.0
        assert stats['transfers_in'] == 0.0
        assert stats['transfers_out'] == 0.0


class TestSectionViews:
    """Tests for views.rules section classification behavior."""

    def test_classify_by_sections_includes_transfer_tagged_merchants(self):
        """Transfer-tagged merchants should still be eligible for section filters."""
        by_merchant = {
            'University of Minnesota': {
                'category': 'College',
                'subcategory': 'Tuition',
                'tags': ['transfer'],
                'transactions': [
                    {'month': '2025-01', 'amount': 1000.0},
                ],
                'total': 1000.0,
                'monthly_value': 83.33,
            },
            'Local Grocery': {
                'category': 'Food',
                'subcategory': 'Grocery',
                'tags': [],
                'transactions': [
                    {'month': '2025-01', 'amount': 50.0},
                ],
                'total': 50.0,
                'monthly_value': 4.16,
            },
        }

        sections_config = parse_sections("""
[College Spending]
filter: category == "College"
""")

        results = classify_by_sections(by_merchant, sections_config, num_months=12)

        assert 'College Spending' in results
        assert len(results['College Spending']) == 1
        assert results['College Spending'][0][0] == 'University of Minnesota'


class TestCustomFieldCaptures:
    """Tests for custom CSV fields captured and used in rule expressions."""

    def test_custom_field_stored_in_transaction(self):
        """Custom captures from CSV format are stored in transaction dict."""
        csv_content = """01/15/2025,WIRE,REF:12345,ACME CORP,1000.00
01/16/2025,ACH,PAYROLL,EMPLOYER,2500.00
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            rules = get_all_rules()
            # Format with custom captures: txn_type, memo, vendor
            # Must pass description_template to the function
            format_spec = parse_format_string(
                '{date:%m/%d/%Y},{txn_type},{memo},{vendor},{amount}',
                description_template='{vendor}'
            )
            format_spec.has_header = False  # No header row in test data

            txns = parse_generic_csv(f.name, format_spec, rules)

            assert len(txns) == 2

            # First transaction should have captured fields
            assert txns[0]['field'] is not None
            assert txns[0]['field']['txn_type'] == 'WIRE'
            assert txns[0]['field']['memo'] == 'REF:12345'
            assert txns[0]['field']['vendor'] == 'ACME CORP'

            # Second transaction
            assert txns[1]['field']['txn_type'] == 'ACH'
            assert txns[1]['field']['memo'] == 'PAYROLL'
        finally:
            os.unlink(f.name)

    def test_simple_description_no_custom_field(self):
        """Simple {description} format has no custom field captures."""
        csv_content = """01/15/2025,AMAZON PURCHASE,50.00
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            rules = get_all_rules()
            format_spec = parse_format_string('{date:%m/%d/%Y},{description},{amount}')
            format_spec.has_header = False  # No header row in test data
            txns = parse_generic_csv(f.name, format_spec, rules)

            assert len(txns) == 1
            # No custom captures - field should be None or empty
            assert txns[0]['field'] is None or txns[0]['field'] == {}
        finally:
            os.unlink(f.name)

    def test_field_used_in_rule_matching(self):
        """Custom field can be used in merchant rule expressions."""
        csv_content = """01/15/2025,WIRE,REF:12345,BANK PAYMENT,1000.00
01/16/2025,ACH,PAYROLL,BANK PAYMENT,2500.00
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            # Create rules that use field.txn_type
            rules = [
                # Match expression, merchant, category, subcategory, parsed, source, tags
                ('field.txn_type == "WIRE"', 'Wire Transfer', 'Transfers', 'Wire', None, 'test', ['wire']),
                ('field.txn_type == "ACH"', 'ACH Transfer', 'Transfers', 'ACH', None, 'test', ['ach']),
            ]

            format_spec = parse_format_string(
                '{date:%m/%d/%Y},{txn_type},{memo},{vendor},{amount}',
                description_template='{vendor}'
            )
            format_spec.has_header = False  # No header row in test data

            txns = parse_generic_csv(f.name, format_spec, rules)

            assert len(txns) == 2

            # First should match WIRE rule
            assert txns[0]['merchant'] == 'Wire Transfer'
            assert txns[0]['category'] == 'Transfers'
            assert 'wire' in txns[0]['tags']

            # Second should match ACH rule
            assert txns[1]['merchant'] == 'ACH Transfer'
            assert txns[1]['category'] == 'Transfers'
            assert 'ach' in txns[1]['tags']
        finally:
            os.unlink(f.name)

    def test_field_with_contains_function(self):
        """Field value can be searched with contains()."""
        csv_content = """01/15/2025,Invoice #12345 Payment,VENDOR A,500.00
01/16/2025,Regular purchase,VENDOR B,100.00
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            rules = [
                ('contains(field.memo, "Invoice")', 'Invoice Payment', 'Bills', 'Invoice', None, 'test', ['invoice']),
            ]

            format_spec = parse_format_string(
                '{date:%m/%d/%Y},{memo},{vendor},{amount}',
                description_template='{vendor}'
            )
            format_spec.has_header = False  # No header row in test data

            txns = parse_generic_csv(f.name, format_spec, rules)

            assert len(txns) == 2

            # First matches the Invoice rule
            assert txns[0]['merchant'] == 'Invoice Payment'
            assert 'invoice' in txns[0]['tags']

            # Second doesn't match - should be Unknown
            assert txns[1]['category'] == 'Unknown'
        finally:
            os.unlink(f.name)

    def test_field_with_extract_function(self):
        """Extract function can parse data from field values."""
        csv_content = """01/15/2025,REF:ABC123,VENDOR A,500.00
01/16/2025,REF:XYZ789,VENDOR B,100.00
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            rules = [
                (r'extract(field.memo, "REF:(\\w+)") == "ABC123"', 'Specific Ref', 'Payments', 'Ref', None, 'test', []),
            ]

            format_spec = parse_format_string(
                '{date:%m/%d/%Y},{memo},{vendor},{amount}',
                description_template='{vendor}'
            )
            format_spec.has_header = False  # No header row in test data

            txns = parse_generic_csv(f.name, format_spec, rules)

            assert len(txns) == 2

            # First matches the specific reference
            assert txns[0]['merchant'] == 'Specific Ref'

            # Second doesn't match
            assert txns[1]['merchant'] != 'Specific Ref'
        finally:
            os.unlink(f.name)

    def test_dynamic_tags_from_field(self):
        """Tags can use {field.name} to get dynamic values."""
        csv_content = """01/15/2025,WIRE,REF:12345,BANK PAYMENT,1000.00
01/16/2025,ACH,PAYROLL,BANK PAYMENT,2500.00
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            # Rule with dynamic tag from field value
            rules = [
                ('contains("BANK")', 'Bank Transfer', 'Transfers', 'Bank', None, 'test', ['banking', '{field.txn_type}']),
            ]

            format_spec = parse_format_string(
                '{date:%m/%d/%Y},{txn_type},{memo},{vendor},{amount}',
                description_template='{vendor}'
            )
            format_spec.has_header = False

            txns = parse_generic_csv(f.name, format_spec, rules)

            assert len(txns) == 2

            # First transaction: static "banking" + dynamic "wire" from field.txn_type
            assert 'banking' in txns[0]['tags']
            assert 'wire' in txns[0]['tags']  # Lowercased from "WIRE"

            # Second transaction: static "banking" + dynamic "ach" from field.txn_type
            assert 'banking' in txns[1]['tags']
            assert 'ach' in txns[1]['tags']  # Lowercased from "ACH"
        finally:
            os.unlink(f.name)

    def test_dynamic_tags_with_extract(self):
        """Tags can use extraction functions for dynamic values."""
        csv_content = """01/15/2025,PROJ:ALPHA Payment,VENDOR A,500.00
01/16/2025,PROJ:BETA Invoice,VENDOR B,100.00
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            # Rule with dynamic tag using extract function
            # Match on field.memo since description is {vendor}
            rules = [
                ('contains(field.memo, "PROJ:")', 'Project Payment', 'Bills', 'Project', None, 'test',
                 ['project', r'{extract(field.memo, "PROJ:(\\w+)")}']),
            ]

            format_spec = parse_format_string(
                '{date:%m/%d/%Y},{memo},{vendor},{amount}',
                description_template='{vendor}'
            )
            format_spec.has_header = False

            txns = parse_generic_csv(f.name, format_spec, rules)

            assert len(txns) == 2

            # First: "project" + "alpha" (extracted and lowercased)
            assert 'project' in txns[0]['tags']
            assert 'alpha' in txns[0]['tags']

            # Second: "project" + "beta"
            assert 'project' in txns[1]['tags']
            assert 'beta' in txns[1]['tags']
        finally:
            os.unlink(f.name)

    def test_dynamic_tags_empty_value_skipped(self):
        """Dynamic tags with empty values are skipped."""
        csv_content = """01/15/2025,WIRE,BANK PAYMENT,1000.00
01/16/2025,,BANK PAYMENT,500.00
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            # Rule with dynamic tag - empty field value should be skipped
            rules = [
                ('contains("BANK")', 'Bank Transfer', 'Transfers', 'Bank', None, 'test', ['banking', '{field.txn_type}']),
            ]

            format_spec = parse_format_string(
                '{date:%m/%d/%Y},{txn_type},{vendor},{amount}',
                description_template='{vendor}'
            )
            format_spec.has_header = False

            txns = parse_generic_csv(f.name, format_spec, rules)

            assert len(txns) == 2

            # First: has both tags
            assert 'banking' in txns[0]['tags']
            assert 'wire' in txns[0]['tags']

            # Second: only static tag (empty field.txn_type skipped)
            assert 'banking' in txns[1]['tags']
            assert len(txns[1]['tags']) == 1  # Only 'banking'
        finally:
            os.unlink(f.name)

    def test_dynamic_tags_invalid_expression_skipped(self):
        """Dynamic tags with invalid expressions are silently skipped."""
        csv_content = """01/15/2025,WIRE,BANK PAYMENT,1000.00
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            # Rule with invalid dynamic tag expression
            rules = [
                ('contains("BANK")', 'Bank Transfer', 'Transfers', 'Bank', None, 'test',
                 ['banking', '{invalid_syntax(}']),  # Invalid expression
            ]

            format_spec = parse_format_string(
                '{date:%m/%d/%Y},{txn_type},{vendor},{amount}',
                description_template='{vendor}'
            )
            format_spec.has_header = False

            txns = parse_generic_csv(f.name, format_spec, rules)

            assert len(txns) == 1
            # Only static tag, invalid expression is skipped
            assert txns[0]['tags'] == ['banking']
        finally:
            os.unlink(f.name)

    def test_dynamic_tags_nonexistent_field_skipped(self):
        """Dynamic tags referencing non-existent fields are skipped."""
        csv_content = """01/15/2025,WIRE,BANK PAYMENT,1000.00
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            # Rule with dynamic tag referencing field that doesn't exist
            rules = [
                ('contains("BANK")', 'Bank Transfer', 'Transfers', 'Bank', None, 'test',
                 ['banking', '{field.nonexistent}']),
            ]

            format_spec = parse_format_string(
                '{date:%m/%d/%Y},{txn_type},{vendor},{amount}',
                description_template='{vendor}'
            )
            format_spec.has_header = False

            txns = parse_generic_csv(f.name, format_spec, rules)

            assert len(txns) == 1
            # Only static tag, nonexistent field is skipped
            assert txns[0]['tags'] == ['banking']
        finally:
            os.unlink(f.name)

    def test_dynamic_tags_multiple_dynamic(self):
        """Multiple dynamic tags in same rule."""
        csv_content = """01/15/2025,WIRE,OUT,BANK PAYMENT,1000.00
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            # Rule with multiple dynamic tags
            rules = [
                ('contains("BANK")', 'Bank Transfer', 'Transfers', 'Bank', None, 'test',
                 ['{field.txn_type}', '{field.direction}']),
            ]

            format_spec = parse_format_string(
                '{date:%m/%d/%Y},{txn_type},{direction},{vendor},{amount}',
                description_template='{vendor}'
            )
            format_spec.has_header = False

            txns = parse_generic_csv(f.name, format_spec, rules)

            assert len(txns) == 1
            assert 'wire' in txns[0]['tags']
            assert 'out' in txns[0]['tags']
        finally:
            os.unlink(f.name)

    def test_dynamic_tags_whitespace_only_skipped(self):
        """Dynamic tags that evaluate to whitespace-only are skipped."""
        csv_content = """01/15/2025,   ,BANK PAYMENT,1000.00
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            rules = [
                ('contains("BANK")', 'Bank Transfer', 'Transfers', 'Bank', None, 'test',
                 ['banking', '{field.txn_type}']),
            ]

            format_spec = parse_format_string(
                '{date:%m/%d/%Y},{txn_type},{vendor},{amount}',
                description_template='{vendor}'
            )
            format_spec.has_header = False

            txns = parse_generic_csv(f.name, format_spec, rules)

            assert len(txns) == 1
            # Only static tag (whitespace-only field.txn_type is skipped after trim)
            assert txns[0]['tags'] == ['banking']
        finally:
            os.unlink(f.name)

    def test_dynamic_tags_empty_braces_skipped(self):
        """Empty braces {} are skipped."""
        csv_content = """01/15/2025,WIRE,BANK PAYMENT,1000.00
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            rules = [
                ('contains("BANK")', 'Bank Transfer', 'Transfers', 'Bank', None, 'test',
                 ['banking', '{}']),  # Empty braces
            ]

            format_spec = parse_format_string(
                '{date:%m/%d/%Y},{txn_type},{vendor},{amount}',
                description_template='{vendor}'
            )
            format_spec.has_header = False

            txns = parse_generic_csv(f.name, format_spec, rules)

            assert len(txns) == 1
            assert txns[0]['tags'] == ['banking']
        finally:
            os.unlink(f.name)

    def test_dynamic_tags_case_normalization(self):
        """Dynamic tag values are lowercased."""
        csv_content = """01/15/2025,WIRE_TRANSFER,BANK PAYMENT,1000.00
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            rules = [
                ('contains("BANK")', 'Bank Transfer', 'Transfers', 'Bank', None, 'test',
                 ['{field.txn_type}']),
            ]

            format_spec = parse_format_string(
                '{date:%m/%d/%Y},{txn_type},{vendor},{amount}',
                description_template='{vendor}'
            )
            format_spec.has_header = False

            txns = parse_generic_csv(f.name, format_spec, rules)

            assert len(txns) == 1
            # Mixed case becomes lowercase
            assert 'wire_transfer' in txns[0]['tags']
            assert 'WIRE_TRANSFER' not in txns[0]['tags']
        finally:
            os.unlink(f.name)


class TestAmountTransforms:
    """Integration tests for field.amount transforms in CSV parsing."""

    def test_amount_transform_adds_fee_during_parse(self):
        """Amount transform adds fee column to transaction amount during CSV parsing."""
        csv_content = """Date,Description,Amount,Fee
01/15/2025,WIRE TRANSFER,100.00,25.00
01/16/2025,ACH PAYMENT,500.00,5.00
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            rules = [('true', 'Bank Transfer', 'Transfers', 'Bank', None, 'test', [])]

            format_spec = parse_format_string('{date:%m/%d/%Y},{description},{amount},{fee}')
            format_spec.has_header = True

            # Apply transforms: add fee to amount
            transforms = [('field.amount', 'field.amount + field.fee')]

            txns = parse_generic_csv(f.name, format_spec, rules, transforms=transforms)

            assert len(txns) == 2
            # First: 100 + 25 = 125
            assert txns[0]['amount'] == 125.00
            # Second: 500 + 5 = 505
            assert txns[1]['amount'] == 505.00
        finally:
            os.unlink(f.name)

    def test_zero_amount_with_fee_not_skipped(self):
        """Transaction with amount=0 but fee>0 is included after transform."""
        csv_content = """Date,Description,Amount,Fee
01/15/2025,WIRE FEE,0.00,35.00
01/16/2025,NORMAL CHARGE,50.00,0.00
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            rules = [('true', 'Bank Fee', 'Fees', 'Bank', None, 'test', [])]

            format_spec = parse_format_string('{date:%m/%d/%Y},{description},{amount},{fee}')
            format_spec.has_header = True

            # Transform adds fee to amount
            transforms = [('field.amount', 'field.amount + field.fee')]

            txns = parse_generic_csv(f.name, format_spec, rules, transforms=transforms)

            # Both transactions should be included
            assert len(txns) == 2

            # First: 0 + 35 = 35 (not skipped!)
            assert txns[0]['amount'] == 35.00
            assert txns[0]['raw_description'] == 'WIRE FEE'

            # Second: 50 + 0 = 50
            assert txns[1]['amount'] == 50.00
        finally:
            os.unlink(f.name)

    def test_amount_transform_preserves_raw_value(self):
        """Original amount is preserved in _raw_amount after transform."""
        csv_content = """Date,Description,Amount,Fee
01/15/2025,TRANSFER,100.00,10.00
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            rules = [('true', 'Transfer', 'Transfers', 'Bank', None, 'test', [])]

            format_spec = parse_format_string('{date:%m/%d/%Y},{description},{amount},{fee}')
            format_spec.has_header = True

            transforms = [('field.amount', 'field.amount + field.fee')]

            txns = parse_generic_csv(f.name, format_spec, rules, transforms=transforms)

            assert len(txns) == 1
            assert txns[0]['amount'] == 110.00
            assert txns[0]['_raw_amount'] == 100.00
        finally:
            os.unlink(f.name)

    def test_description_transform_backwards_compat(self):
        """Description transforms continue to work (backwards compatibility)."""
        csv_content = """Date,Description,Amount
01/15/2025,APLPAY STARBUCKS,5.50
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            rules = [('contains("STARBUCKS")', 'Starbucks', 'Food', 'Coffee', None, 'test', [])]

            format_spec = parse_format_string('{date:%m/%d/%Y},{description},{amount}')
            format_spec.has_header = True

            # Strip APLPAY prefix
            transforms = [('field.description', 'regex_replace(field.description, "^APLPAY\\\\s+", "")')]

            txns = parse_generic_csv(f.name, format_spec, rules, transforms=transforms)

            assert len(txns) == 1
            # Description is the merchant name from rule match
            assert txns[0]['merchant'] == 'Starbucks'
            # raw_description is the transformed description used for matching
            assert txns[0]['raw_description'] == 'STARBUCKS'
            # _raw_description is the original before transform
            assert txns[0]['_raw_description'] == 'APLPAY STARBUCKS'
        finally:
            os.unlink(f.name)

    def test_combined_amount_and_description_transforms(self):
        """Multiple transforms on different fields work together."""
        csv_content = """Date,Description,Amount,Fee
01/15/2025,APLPAY COFFEE SHOP,10.00,1.00
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            rules = [('contains("COFFEE")', 'Coffee Shop', 'Food', 'Coffee', None, 'test', [])]

            format_spec = parse_format_string('{date:%m/%d/%Y},{description},{amount},{fee}')
            format_spec.has_header = True

            transforms = [
                ('field.description', 'regex_replace(field.description, "^APLPAY\\\\s+", "")'),
                ('field.amount', 'field.amount + field.fee'),
            ]

            txns = parse_generic_csv(f.name, format_spec, rules, transforms=transforms)

            assert len(txns) == 1
            # Merchant matched via transformed description
            assert txns[0]['merchant'] == 'Coffee Shop'
            # raw_description is the transformed value used for matching
            assert txns[0]['raw_description'] == 'COFFEE SHOP'
            # Amount includes fee
            assert txns[0]['amount'] == 11.00
            # Original values preserved
            assert txns[0]['_raw_description'] == 'APLPAY COFFEE SHOP'
            assert txns[0]['_raw_amount'] == 10.00
        finally:
            os.unlink(f.name)

    def test_amount_transform_with_currency_symbols(self):
        """Amount transform handles $ currency symbols in both amount and fee columns."""
        csv_content = """Date,Description,Amount,Fee
01/15/2025,WIRE TRANSFER,"$100.00","$25.00"
01/16/2025,ACH PAYMENT,"$500.00","$5.00"
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            rules = [('true', 'Bank Transfer', 'Transfers', 'Bank', None, 'test', [])]

            format_spec = parse_format_string('{date:%m/%d/%Y},{description},{amount},{fee}')
            format_spec.has_header = True

            # Strip $ from both amount and fee, then add them
            # Note: amount is already parsed by parse_amount() which handles $
            # But fee is a custom field that needs $ stripped via transform
            transforms = [
                ('field.amount', 'field.amount + regex_replace(field.fee, "\\\\$", "")'),
            ]

            txns = parse_generic_csv(f.name, format_spec, rules, transforms=transforms)

            assert len(txns) == 2
            # First: 100 + 25 = 125
            assert txns[0]['amount'] == 125.00
            # Second: 500 + 5 = 505
            assert txns[1]['amount'] == 505.00
        finally:
            os.unlink(f.name)

    def test_amount_transform_strips_currency_and_commas(self):
        """Amount transform can strip both $ and thousands separators."""
        csv_content = """Date,Description,Amount,Fee
01/15/2025,BIG TRANSFER,"$1,000.00","$250.00"
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            rules = [('true', 'Transfer', 'Transfers', 'Bank', None, 'test', [])]

            format_spec = parse_format_string('{date:%m/%d/%Y},{description},{amount},{fee}')
            format_spec.has_header = True

            # Strip $ and commas from fee using regex_replace
            transforms = [
                ('field.amount', 'field.amount + regex_replace(regex_replace(field.fee, "\\\\$", ""), ",", "")'),
            ]

            txns = parse_generic_csv(f.name, format_spec, rules, transforms=transforms)

            assert len(txns) == 1
            # 1000 + 250 = 1250
            assert txns[0]['amount'] == 1250.00
        finally:
            os.unlink(f.name)


class TestFieldAccessEdgeCases:
    """Edge case tests for field access in rule expressions."""

    def test_field_comparison_case_sensitivity(self):
        """Field comparison is case-insensitive for string equality."""
        from tally.expr_parser import matches_transaction

        txn = {
            'description': 'TEST',
            'amount': 100.00,
            'field': {'code': 'WIRE'}
        }
        # Case insensitive comparison
        assert matches_transaction('field.code == "wire"', txn)
        assert matches_transaction('field.code == "WIRE"', txn)
        assert matches_transaction('field.code == "Wire"', txn)

    def test_field_with_special_characters(self):
        """Field values with special characters work correctly."""
        from tally.expr_parser import matches_transaction

        txn = {
            'description': 'TEST',
            'amount': 100.00,
            'field': {'memo': 'REF#12345-ABC/XYZ'}
        }
        assert matches_transaction('contains(field.memo, "REF#")', txn)
        assert matches_transaction('contains(field.memo, "-ABC/")', txn)

    def test_field_with_quotes_in_value(self):
        """Field values containing quotes work correctly."""
        from tally.expr_parser import matches_transaction

        txn = {
            'description': 'TEST',
            'amount': 100.00,
            'field': {'memo': 'Payment for "Project X"'}
        }
        assert matches_transaction('contains(field.memo, "Project")', txn)

    def test_field_empty_string_vs_missing(self):
        """Empty string field is different from missing field."""
        from tally.expr_parser import matches_transaction, ExpressionError
        import pytest

        # Empty string field
        txn_empty = {
            'description': 'TEST',
            'amount': 100.00,
            'field': {'code': ''}
        }
        assert matches_transaction('field.code == ""', txn_empty)
        assert not matches_transaction('exists(field.code)', txn_empty)

        # Missing field raises error
        txn_missing = {
            'description': 'TEST',
            'amount': 100.00,
            'field': {'other': 'value'}
        }
        with pytest.raises(ExpressionError):
            matches_transaction('field.code == ""', txn_missing)

    def test_field_numeric_string(self):
        """Field with numeric string value."""
        from tally.expr_parser import matches_transaction

        txn = {
            'description': 'TEST',
            'amount': 100.00,
            'field': {'ref_num': '12345'}
        }
        # String comparison
        assert matches_transaction('field.ref_num == "12345"', txn)
        # Can use in extract
        assert matches_transaction(r'extract(field.ref_num, "(\\d+)") == "12345"', txn)

    def test_exists_with_none_field_dict(self):
        """exists() returns False when field dict is None."""
        from tally.expr_parser import matches_transaction

        txn = {'description': 'TEST', 'amount': 100.00}
        # No 'field' key at all
        assert not matches_transaction('exists(field.anything)', txn)

    def test_exists_short_circuit_evaluation(self):
        """exists() allows short-circuit evaluation to prevent errors."""
        from tally.expr_parser import matches_transaction

        txn = {
            'description': 'TEST',
            'amount': 100.00,
            'field': {'code': 'ABC'}
        }
        # Safe pattern - exists guards the access
        assert matches_transaction('exists(field.code) and field.code == "ABC"', txn)
        # Missing field - exists returns False, short-circuits
        assert not matches_transaction('exists(field.missing) and field.missing == "X"', txn)

    def test_extraction_functions_return_strings(self):
        """Extraction functions always return strings."""
        from tally.expr_parser import evaluate_transaction

        txn = {'description': 'REF:12345', 'amount': 100.00}

        # extract returns string
        result = evaluate_transaction(r'extract("REF:(\\d+)")', txn)
        assert isinstance(result, str)
        assert result == '12345'

        # split returns string
        txn2 = {'description': 'A-B-C', 'amount': 100.00}
        result = evaluate_transaction('split("-", 1)', txn2)
        assert isinstance(result, str)
        assert result == 'B'

        # substring returns string
        result = evaluate_transaction('substring(0, 1)', txn2)
        assert isinstance(result, str)
        assert result == 'A'

    def test_split_negative_index(self):
        """split() with negative index returns empty string."""
        from tally.expr_parser import evaluate_transaction

        txn = {'description': 'A-B-C', 'amount': 100.00}
        result = evaluate_transaction('split("-", -1)', txn)
        assert result == ''

    def test_substring_negative_indices(self):
        """substring() with negative indices."""
        from tally.expr_parser import evaluate_transaction

        txn = {'description': 'ABCDEF', 'amount': 100.00}
        # Python allows negative indices in slicing
        result = evaluate_transaction('substring(-3, -1)', txn)
        # This is 'ABCDEF'[-3:-1] = 'DE'
        assert result == 'DE'

    def test_extract_multiple_groups_returns_first(self):
        """extract() with multiple capture groups returns first one."""
        from tally.expr_parser import evaluate_transaction

        txn = {'description': 'ORDER-ABC-12345-XYZ', 'amount': 100.00}
        result = evaluate_transaction(r'extract("ORDER-(\\w+)-(\\d+)-(\\w+)")', txn)
        # Should return first group only
        assert result == 'ABC'

    def test_trim_preserves_internal_whitespace(self):
        """trim() only removes leading/trailing whitespace."""
        from tally.expr_parser import evaluate_transaction

        txn = {'description': '  HELLO   WORLD  ', 'amount': 100.00}
        result = evaluate_transaction('trim()', txn)
        assert result == 'HELLO   WORLD'  # Internal spaces preserved


class TestSourceDynamicTags:
    """Tests for using source in dynamic tags and expressions."""

    def test_source_in_expression(self):
        """source variable is accessible in rule expressions."""
        from tally.expr_parser import matches_transaction

        txn = {
            'description': 'PURCHASE',
            'amount': 100.00,
            'source': 'Amex',
        }
        assert matches_transaction('source == "amex"', txn)
        assert matches_transaction('source == "Amex"', txn)
        assert not matches_transaction('source == "Chase"', txn)

    def test_source_dynamic_tag(self):
        """source can be used as a dynamic tag."""
        csv_content = """01/15/2025,AMAZON PURCHASE,50.00
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            rules = [
                ('contains("AMAZON")', 'Amazon', 'Shopping', 'Online', None, 'test', ['{source}']),
            ]

            format_spec = parse_format_string('{date:%m/%d/%Y},{description},{amount}')
            format_spec.has_header = False
            format_spec.source_name = 'AmexGold'  # Custom source name

            txns = parse_generic_csv(f.name, format_spec, rules)

            assert len(txns) == 1
            assert 'amexgold' in txns[0]['tags']  # Lowercased
        finally:
            os.unlink(f.name)

    def test_source_dynamic_tag_mixed_with_static(self):
        """source dynamic tag works with static tags."""
        csv_content = """01/15/2025,AMAZON PURCHASE,50.00
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            rules = [
                ('contains("AMAZON")', 'Amazon', 'Shopping', 'Online', None, 'test',
                 ['shopping', '{source}', 'online']),
            ]

            format_spec = parse_format_string('{date:%m/%d/%Y},{description},{amount}')
            format_spec.has_header = False
            format_spec.source_name = 'Chase'

            txns = parse_generic_csv(f.name, format_spec, rules)

            assert len(txns) == 1
            assert 'shopping' in txns[0]['tags']
            assert 'chase' in txns[0]['tags']
            assert 'online' in txns[0]['tags']
        finally:
            os.unlink(f.name)

    def test_source_empty_skipped(self):
        """Empty source value is skipped as tag."""
        csv_content = """01/15/2025,AMAZON PURCHASE,50.00
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            rules = [
                ('contains("AMAZON")', 'Amazon', 'Shopping', 'Online', None, 'test',
                 ['shopping', '{source}']),
            ]

            format_spec = parse_format_string('{date:%m/%d/%Y},{description},{amount}')
            format_spec.has_header = False
            # source_name not set - will use default 'CSV' from parameter

            txns = parse_generic_csv(f.name, format_spec, rules, source_name='')

            assert len(txns) == 1
            # Empty source should be skipped, only static tag remains
            assert txns[0]['tags'] == ['shopping']
        finally:
            os.unlink(f.name)

    def test_source_with_field_combination(self):
        """source and field can be combined in tags."""
        csv_content = """01/15/2025,WIRE,BANK PAYMENT,1000.00
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            rules = [
                ('contains("BANK")', 'Bank Transfer', 'Transfers', 'Bank', None, 'test',
                 ['{source}', '{field.txn_type}']),
            ]

            format_spec = parse_format_string(
                '{date:%m/%d/%Y},{txn_type},{vendor},{amount}',
                description_template='{vendor}'
            )
            format_spec.has_header = False
            format_spec.source_name = 'WellsFargo'

            txns = parse_generic_csv(f.name, format_spec, rules)

            assert len(txns) == 1
            assert 'wellsfargo' in txns[0]['tags']
            assert 'wire' in txns[0]['tags']
        finally:
            os.unlink(f.name)

    def test_source_in_matching_expression(self):
        """source can be used to conditionally match by data source."""
        csv_content = """01/15/2025,AMAZON PURCHASE,50.00
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            rules = [
                # Only match for Amex source
                ('contains("AMAZON") and source == "Amex"', 'Amazon Amex', 'Shopping', 'Amex', None, 'test', ['amex-purchase']),
                # Fallback for other sources
                ('contains("AMAZON")', 'Amazon', 'Shopping', 'Online', None, 'test', ['generic-purchase']),
            ]

            format_spec = parse_format_string('{date:%m/%d/%Y},{description},{amount}')
            format_spec.has_header = False

            # Test with Amex source
            format_spec.source_name = 'Amex'
            txns = parse_generic_csv(f.name, format_spec, rules)
            assert len(txns) == 1
            assert txns[0]['merchant'] == 'Amazon Amex'
            assert 'amex-purchase' in txns[0]['tags']

            # Test with Chase source - should fall through to second rule
            format_spec.source_name = 'Chase'
            txns = parse_generic_csv(f.name, format_spec, rules)
            assert len(txns) == 1
            assert txns[0]['merchant'] == 'Amazon'
            assert 'generic-purchase' in txns[0]['tags']
        finally:
            os.unlink(f.name)

    def test_source_none_handled_gracefully(self):
        """source being None doesn't cause errors."""
        from tally.expr_parser import TransactionContext, TransactionEvaluator, parse_expression

        ctx = TransactionContext(
            description='TEST',
            amount=100.00,
            source=None,  # Explicitly None
        )
        evaluator = TransactionEvaluator(ctx)

        # source == "" should work (None becomes empty string)
        tree = parse_expression('source == ""')
        assert evaluator.evaluate(tree) == True

        # Using source as tag when None should result in empty string
        assert ctx.source == ""

    def test_source_cardholder_tag_example(self):
        """Example: Use source to tag transactions by card holder."""
        csv_content = """01/15/2025,GROCERIES,150.00
01/16/2025,GAS STATION,50.00
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            # Universal rules that tag by source (cardholder name)
            rules = [
                ('contains("GROCERIES")', 'Grocery Store', 'Food', 'Grocery', None, 'test', ['food', '{source}']),
                ('contains("GAS")', 'Gas Station', 'Transport', 'Gas', None, 'test', ['transport', '{source}']),
            ]

            format_spec = parse_format_string('{date:%m/%d/%Y},{description},{amount}')
            format_spec.has_header = False

            # Alice's Amex card
            format_spec.source_name = 'Alice-Amex'
            txns = parse_generic_csv(f.name, format_spec, rules)
            assert len(txns) == 2
            assert 'alice-amex' in txns[0]['tags']
            assert 'food' in txns[0]['tags']
            assert 'alice-amex' in txns[1]['tags']

            # Bob's Chase card
            format_spec.source_name = 'Bob-Chase'
            txns = parse_generic_csv(f.name, format_spec, rules)
            assert 'bob-chase' in txns[0]['tags']
            assert 'bob-chase' in txns[1]['tags']
        finally:
            os.unlink(f.name)

    def test_mixed_sources_field_missing(self):
        """Mixing sources where some have custom fields and others don't."""
        from tally.merchant_utils import normalize_merchant, _resolve_dynamic_tags

        # Transaction with field
        txn_with_field = {
            'description': 'BANK PAYMENT',
            'amount': 100.00,
            'field': {'txn_type': 'WIRE'},
            'source': 'BankA',
        }

        # Transaction without field (field is None)
        txn_without_field = {
            'description': 'BANK PAYMENT',
            'amount': 100.00,
            'field': None,
            'source': 'BankB',
        }

        # Tags that use both source and field
        tags = ['{source}', '{field.txn_type}']

        # With field - both resolve
        resolved = _resolve_dynamic_tags(tags, txn_with_field)
        assert 'banka' in resolved
        assert 'wire' in resolved

        # Without field - source resolves, field.txn_type fails gracefully
        resolved = _resolve_dynamic_tags(tags, txn_without_field)
        assert 'bankb' in resolved
        assert len(resolved) == 1  # Only source, field.txn_type was skipped

    def test_source_whitespace_only_skipped(self):
        """source with only whitespace is skipped as tag."""
        from tally.merchant_utils import _resolve_dynamic_tags

        txn = {
            'description': 'TEST',
            'amount': 100.00,
            'source': '   ',  # Only whitespace
        }

        tags = ['static', '{source}']
        resolved = _resolve_dynamic_tags(tags, txn)

        # Only static tag remains, whitespace source is skipped
        assert resolved == ['static']

    def test_field_whitespace_only_skipped(self):
        """field with only whitespace is skipped as tag."""
        from tally.merchant_utils import _resolve_dynamic_tags

        txn = {
            'description': 'TEST',
            'amount': 100.00,
            'field': {'type': '   '},  # Only whitespace
        }

        tags = ['static', '{field.type}']
        resolved = _resolve_dynamic_tags(tags, txn)

        # Only static tag remains
        assert resolved == ['static']

    def test_expression_result_stripped(self):
        """Expression results are stripped of whitespace."""
        from tally.merchant_utils import _resolve_dynamic_tags

        txn = {
            'description': 'TEST',
            'amount': 100.00,
            'field': {'type': '  WIRE  '},  # Whitespace around value
        }

        tags = ['{field.type}']
        resolved = _resolve_dynamic_tags(tags, txn)

        # Value is trimmed and lowercased
        assert resolved == ['wire']

    def test_source_with_leading_trailing_whitespace(self):
        """source with leading/trailing whitespace is trimmed."""
        from tally.merchant_utils import _resolve_dynamic_tags

        txn = {
            'description': 'TEST',
            'amount': 100.00,
            'source': '  Amex  ',
        }

        tags = ['{source}']
        resolved = _resolve_dynamic_tags(tags, txn)

        assert resolved == ['amex']


class TestRuleDirectivesIntegration:
    """Integration tests for let:, field:, and transform: directives.

    These tests verify that the directives work end-to-end through the
    full parsing flow (get_all_rules -> normalize_merchant -> transaction).
    """

    def test_let_directive_evaluated_in_full_flow(self):
        """let: directive is evaluated when matching via normalize_merchant."""
        from tally.merchant_utils import get_all_rules, normalize_merchant, clear_engine_cache

        with tempfile.TemporaryDirectory() as tmpdir:
            rules_file = os.path.join(tmpdir, 'merchants.rules')
            with open(rules_file, 'w') as f:
                f.write("""
[Amazon Prime]
let: is_prime = amount == 14.99
match: contains("AMAZON") and is_prime
category: Subscriptions
subcategory: Prime
tags: amazon, prime

[Amazon]
match: contains("AMAZON")
category: Shopping
subcategory: General
tags: amazon
""")

            clear_engine_cache()
            rules = get_all_rules(rules_file)

            # Transaction that matches the let: condition
            merchant, category, subcategory, match_info = normalize_merchant(
                "AMAZON PRIME MEMBERSHIP",
                rules,
                amount=14.99
            )

            assert merchant == "Amazon Prime"
            assert category == "Subscriptions"
            assert subcategory == "Prime"
            assert 'prime' in match_info['tags']

            # Transaction that doesn't match the let: condition
            merchant, category, subcategory, match_info = normalize_merchant(
                "AMAZON MARKETPLACE",
                rules,
                amount=50.00
            )

            assert merchant == "Amazon"
            assert category == "Shopping"
            assert 'prime' not in match_info['tags']

            clear_engine_cache()

    def test_field_directive_evaluated_in_full_flow(self):
        """field: directive adds extra_fields to match_info."""
        from tally.merchant_utils import get_all_rules, normalize_merchant, clear_engine_cache

        with tempfile.TemporaryDirectory() as tmpdir:
            rules_file = os.path.join(tmpdir, 'merchants.rules')
            with open(rules_file, 'w') as f:
                f.write("""
[Netflix]
match: contains("NETFLIX")
category: Subscriptions
subcategory: Streaming
field: subscription_type = "monthly"
field: service = "video"
""")

            clear_engine_cache()
            rules = get_all_rules(rules_file)

            merchant, category, subcategory, match_info = normalize_merchant(
                "NETFLIX.COM",
                rules,
                amount=15.99
            )

            assert merchant == "Netflix"
            assert category == "Subscriptions"
            assert 'extra_fields' in match_info
            assert match_info['extra_fields']['subscription_type'] == "monthly"
            assert match_info['extra_fields']['service'] == "video"

            clear_engine_cache()

    def test_let_with_data_sources_in_full_flow(self):
        """let: directive can query supplemental data sources."""
        from tally.merchant_utils import get_all_rules, normalize_merchant, clear_engine_cache

        with tempfile.TemporaryDirectory() as tmpdir:
            rules_file = os.path.join(tmpdir, 'merchants.rules')
            with open(rules_file, 'w') as f:
                f.write("""
[Amazon - Verified]
let: orders = [r for r in amazon_orders if r.amount == amount]
let: has_order = len(orders) > 0
match: contains("AMAZON") and has_order
category: Shopping
subcategory: Verified
tags: verified
field: matched_orders = len(orders)

[Amazon]
match: contains("AMAZON")
category: Shopping
subcategory: Unknown
""")

            clear_engine_cache()
            rules = get_all_rules(rules_file)

            # Supplemental data source
            data_sources = {
                'amazon_orders': [
                    {'amount': 25.00, 'item': 'Book'},
                    {'amount': 50.00, 'item': 'Electronics'},
                ]
            }

            # Transaction that matches an order
            merchant, category, subcategory, match_info = normalize_merchant(
                "AMAZON.COM",
                rules,
                amount=25.00,
                data_sources=data_sources
            )

            assert merchant == "Amazon - Verified"
            assert subcategory == "Verified"
            assert 'verified' in match_info['tags']
            assert match_info['extra_fields']['matched_orders'] == 1

            # Transaction that doesn't match any order
            merchant, category, subcategory, match_info = normalize_merchant(
                "AMAZON.COM",
                rules,
                amount=99.00,
                data_sources=data_sources
            )

            assert merchant == "Amazon"
            assert subcategory == "Unknown"

            clear_engine_cache()

    def test_full_parser_flow_with_directives(self):
        """Full flow: CSV parsing with rules that have let/field/transform."""
        from tally.merchant_utils import get_all_rules, clear_engine_cache
        from tally.parsers import parse_generic_csv as _parse_generic_csv_direct
        from tally.format_parser import parse_format_string

        with tempfile.TemporaryDirectory() as tmpdir:
            # Create rules file
            rules_file = os.path.join(tmpdir, 'merchants.rules')
            with open(rules_file, 'w') as f:
                f.write("""
[Streaming Service]
let: is_subscription = amount < 20
match: anyof("NETFLIX", "HULU", "DISNEY") and is_subscription
category: Entertainment
subcategory: Streaming
field: service_type = "subscription"
tags: streaming

[Other Entertainment]
match: anyof("NETFLIX", "HULU", "DISNEY")
category: Entertainment
subcategory: Other
""")

            # Create CSV file (use MM/DD/YYYY format to match default parser)
            csv_file = os.path.join(tmpdir, 'transactions.csv')
            with open(csv_file, 'w') as f:
                f.write("Date,Description,Amount\n")
                f.write("01/15/2025,NETFLIX.COM,15.99\n")
                f.write("01/16/2025,DISNEY PLUS GIFT CARD,50.00\n")

            clear_engine_cache()
            rules = get_all_rules(rules_file)
            format_spec = parse_format_string("{date},{description},{amount}")

            result = _parse_generic_csv_direct(csv_file, format_spec, rules)
            txns = result.transactions

            # First transaction: matches let: condition
            assert txns[0]['merchant'] == "Streaming Service"
            assert txns[0]['subcategory'] == "Streaming"
            assert 'streaming' in txns[0]['tags']
            assert txns[0].get('extra_fields', {}).get('service_type') == "subscription"

            # Second transaction: doesn't match let: condition
            assert txns[1]['merchant'] == "Other Entertainment"
            assert txns[1]['subcategory'] == "Other"
            assert 'streaming' not in txns[1]['tags']

            clear_engine_cache()


class TestReportDiff:
    """Tests for report diff functionality."""

    def test_compare_reports_no_changes(self):
        """Identical reports should show no changes."""
        from tally.analyzer import compare_reports, has_changes

        data = {
            'summary': {'spending_total': 1000, 'income_total': 5000},
            'merchants': [
                {'name': 'Amazon', 'total': 500, 'tags': ['online'], 'category': 'Shopping', 'subcategory': 'Online'},
            ]
        }

        diff = compare_reports(data, data)
        assert not has_changes(diff)
        assert diff['summary_changes'] == {}
        assert diff['new_merchants'] == []
        assert diff['removed_merchants'] == []
        assert diff['tag_changes'] == []

    def test_compare_reports_summary_changes(self):
        """Summary total changes should be detected."""
        from tally.analyzer import compare_reports, has_changes

        prev = {'summary': {'spending_total': 1000, 'income_total': 5000}, 'merchants': []}
        curr = {'summary': {'spending_total': 1200, 'income_total': 5000}, 'merchants': []}

        diff = compare_reports(prev, curr)
        assert has_changes(diff)
        assert 'spending_total' in diff['summary_changes']
        assert diff['summary_changes']['spending_total']['prev'] == 1000
        assert diff['summary_changes']['spending_total']['curr'] == 1200
        assert diff['summary_changes']['spending_total']['delta'] == 200

    def test_compare_reports_new_merchant(self):
        """New merchants should be detected."""
        from tally.analyzer import compare_reports, has_changes

        prev = {'summary': {}, 'merchants': []}
        curr = {'summary': {}, 'merchants': [
            {'name': 'Netflix', 'total': 15, 'tags': [], 'category': 'Subscriptions', 'subcategory': 'Streaming'}
        ]}

        diff = compare_reports(prev, curr)
        assert has_changes(diff)
        assert len(diff['new_merchants']) == 1
        assert diff['new_merchants'][0]['name'] == 'Netflix'

    def test_compare_reports_removed_merchant(self):
        """Removed merchants should be detected."""
        from tally.analyzer import compare_reports, has_changes

        prev = {'summary': {}, 'merchants': [
            {'name': 'Netflix', 'total': 15, 'tags': [], 'category': 'Subscriptions', 'subcategory': ''}
        ]}
        curr = {'summary': {}, 'merchants': []}

        diff = compare_reports(prev, curr)
        assert has_changes(diff)
        assert len(diff['removed_merchants']) == 1
        assert diff['removed_merchants'][0]['name'] == 'Netflix'

    def test_compare_reports_tag_changes(self):
        """Tag additions and removals should be detected."""
        from tally.analyzer import compare_reports, has_changes

        prev = {'summary': {}, 'merchants': [
            {'name': 'Amazon', 'total': 500, 'tags': ['online', 'shopping'], 'category': 'Shopping', 'subcategory': ''}
        ]}
        curr = {'summary': {}, 'merchants': [
            {'name': 'Amazon', 'total': 500, 'tags': ['online', 'prime'], 'category': 'Shopping', 'subcategory': ''}
        ]}

        diff = compare_reports(prev, curr)
        assert has_changes(diff)
        assert len(diff['tag_changes']) == 1
        assert diff['tag_changes'][0]['name'] == 'Amazon'
        assert 'shopping' in diff['tag_changes'][0]['lost']
        assert 'prime' in diff['tag_changes'][0]['gained']

    def test_compare_reports_category_changes(self):
        """Category changes should be detected."""
        from tally.analyzer import compare_reports, has_changes

        prev = {'summary': {}, 'merchants': [
            {'name': 'Uber', 'total': 100, 'tags': [], 'category': 'Transport', 'subcategory': 'Rideshare'}
        ]}
        curr = {'summary': {}, 'merchants': [
            {'name': 'Uber', 'total': 100, 'tags': [], 'category': 'Food', 'subcategory': 'Delivery'}
        ]}

        diff = compare_reports(prev, curr)
        assert has_changes(diff)
        assert len(diff['category_changes']) == 1
        assert diff['category_changes'][0]['name'] == 'Uber'
        assert diff['category_changes'][0]['prev_category'] == 'Transport'
        assert diff['category_changes'][0]['curr_category'] == 'Food'

    def test_format_diff_summary_no_changes(self):
        """Format summary should return empty string when no changes."""
        from tally.analyzer import compare_reports, format_diff_summary

        data = {'summary': {}, 'merchants': []}
        diff = compare_reports(data, data)
        assert format_diff_summary(diff) == ""

    def test_format_diff_summary_with_changes(self):
        """Format summary should include change counts."""
        from tally.analyzer import compare_reports, format_diff_summary

        prev = {'summary': {'spending_total': 1000}, 'merchants': [
            {'name': 'Old', 'total': 50, 'tags': [], 'category': 'X', 'subcategory': ''}
        ]}
        curr = {'summary': {'spending_total': 1200}, 'merchants': [
            {'name': 'New', 'total': 100, 'tags': [], 'category': 'Y', 'subcategory': ''}
        ]}

        diff = compare_reports(prev, curr)
        summary = format_diff_summary(diff)

        assert "Changes since last run" in summary
        assert "+1 new" in summary
        assert "1 removed" in summary

    def test_format_diff_detailed(self):
        """Format detailed should include merchant names."""
        from tally.analyzer import compare_reports, format_diff_detailed

        prev = {'summary': {}, 'merchants': [
            {'name': 'Amazon', 'total': 500, 'tags': ['shopping'], 'category': 'Shopping', 'subcategory': ''}
        ]}
        curr = {'summary': {}, 'merchants': [
            {'name': 'Amazon', 'total': 500, 'tags': ['online'], 'category': 'Shopping', 'subcategory': ''},
            {'name': 'Netflix', 'total': 15, 'tags': [], 'category': 'Subscriptions', 'subcategory': 'Streaming'}
        ]}

        diff = compare_reports(prev, curr)
        detailed = format_diff_detailed(diff)

        assert "REPORT DIFF" in detailed
        assert "Netflix" in detailed
        assert "Amazon" in detailed
        assert "lost 'shopping'" in detailed


class TestReportFields:
    """Tests for the report_fields setting and blank extra_field suppression."""

    def test_report_fields_promotes_capture(self):
        """report_fields surfaces a CSV capture as extra_fields, skipping blanks."""
        csv_content = """Date,Description,Memo,Amount
11/26/2025,LOWES #02736,Any idea what this is?,-45.00
11/24/2025,LOWES #02736,,-12.00
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            format_spec = parse_format_string("{date:%m/%d/%Y},{description},{memo},{amount}")
            format_spec.report_fields = ['memo']
            txns = parse_generic_csv(f.name, format_spec, get_all_rules())

            assert txns[0]['extra_fields'] == {'memo': 'Any idea what this is?'}
            # Blank memo produces no extra_fields at all - no "+1" badge in the report
            assert 'extra_fields' not in txns[1]
        finally:
            os.unlink(f.name)

    def test_captures_not_promoted_without_report_fields(self):
        """Captures stay rule-only (field.*) unless named in report_fields."""
        csv_content = """Date,Description,Memo,Amount
11/26/2025,LOWES #02736,Any idea what this is?,-45.00
"""
        f = tempfile.NamedTemporaryFile(mode='w', suffix='.csv', delete=False)
        try:
            f.write(csv_content)
            f.close()

            format_spec = parse_format_string("{date:%m/%d/%Y},{description},{memo},{amount}")
            txns = parse_generic_csv(f.name, format_spec, get_all_rules())

            assert 'extra_fields' not in txns[0]
            assert txns[0]['field']['memo'] == 'Any idea what this is?'
        finally:
            os.unlink(f.name)

    def test_report_fields_from_global_setting(self):
        """Global report_fields applies to sources that capture the field."""
        from tally.config_loader import resolve_source_format

        source = resolve_source_format(
            {'name': 'wf', 'format': '{date:%m/%d/%Y},{description},{memo},{amount}'},
            report_fields=['memo'],
        )
        assert source['_format_spec'].report_fields == ['memo']

    def test_global_report_fields_ignores_missing_field(self):
        """A global report_fields naming a field this source lacks is not an error."""
        from tally.config_loader import resolve_source_format

        source = resolve_source_format(
            {'name': 'amex', 'format': '{date:%m/%d/%Y},{description},{amount}'},
            report_fields=['memo'],
        )
        assert source['_format_spec'].report_fields == []

    def test_source_report_fields_rejects_missing_field(self):
        """An explicit source-level report_fields typo fails loudly."""
        from tally.config_loader import resolve_source_format

        with pytest.raises(ValueError, match='not captured by the format string'):
            resolve_source_format({
                'name': 'wf',
                'format': '{date:%m/%d/%Y},{description},{amount}',
                'report_fields': ['memo'],
            })

    def test_bare_string_report_fields_is_one_name(self):
        """`report_fields: memo` means the memo capture, not m/e/m/o."""
        from tally.config_loader import resolve_source_format

        source = resolve_source_format({
            'name': 'wf',
            'format': '{date:%m/%d/%Y},{description},{memo},{amount}',
            'report_fields': 'memo',
        })
        assert source['_format_spec'].report_fields == ['memo']

    def test_empty_report_fields_promotes_nothing(self):
        """An empty `report_fields:` is None in YAML and must not be iterated."""
        from tally.config_loader import resolve_source_format

        source = resolve_source_format({
            'name': 'wf',
            'format': '{date:%m/%d/%Y},{description},{memo},{amount}',
            'report_fields': None,
        })
        assert source['_format_spec'].report_fields == []

    def test_report_fields_rejects_wrong_type(self):
        """A mapping or a list of non-strings is named, not a TypeError later."""
        from tally.config_loader import resolve_source_format

        with pytest.raises(ValueError, match='must be a capture name or a list'):
            resolve_source_format({
                'name': 'wf',
                'format': '{date:%m/%d/%Y},{description},{memo},{amount}',
                'report_fields': {'memo': True},
            })

        with pytest.raises(ValueError, match='must be a capture name or a list'):
            resolve_source_format({
                'name': 'wf',
                'format': '{date:%m/%d/%Y},{description},{memo},{amount}',
                'report_fields': ['memo', 7],
            })

    def test_global_bare_string_report_fields(self):
        """The same coercion applies to the settings.yaml top-level value."""
        from tally.config_loader import resolve_source_format

        source = resolve_source_format(
            {'name': 'wf', 'format': '{date:%m/%d/%Y},{description},{memo},{amount}'},
            report_fields='memo',
        )
        assert source['_format_spec'].report_fields == ['memo']


class TestEmptyFieldDirectiveSuppression:
    """field: directives evaluating to empty values should not create blank fields."""

    def test_blank_field_directive_omitted(self):
        """A field: capturing an empty memo yields no extra_fields entry."""
        from tally.merchant_utils import get_all_rules, normalize_merchant, clear_engine_cache

        with tempfile.TemporaryDirectory() as tmpdir:
            rules_file = os.path.join(tmpdir, 'merchants.rules')
            with open(rules_file, 'w') as f:
                f.write("""
[Lowes]
match: contains("LOWES")
category: Hardware
field: memo = field.memo
""")

            clear_engine_cache()
            rules = get_all_rules(rules_file)

            _, _, _, with_memo = normalize_merchant(
                "LOWES #02736", rules, amount=45.0,
                field={'memo': 'Any idea what this is?'})
            assert with_memo['extra_fields'] == {'memo': 'Any idea what this is?'}

            _, _, _, blank_memo = normalize_merchant(
                "LOWES #02736", rules, amount=12.0, field={'memo': ''})
            assert 'extra_fields' not in blank_memo

            clear_engine_cache()

    def test_zero_field_directive_retained(self):
        """Zero is a meaningful value and must survive the empty-value guard."""
        from tally.merchant_utils import get_all_rules, normalize_merchant, clear_engine_cache

        with tempfile.TemporaryDirectory() as tmpdir:
            rules_file = os.path.join(tmpdir, 'merchants.rules')
            with open(rules_file, 'w') as f:
                f.write("""
[Lowes]
match: contains("LOWES")
category: Hardware
field: fee = 0
""")

            clear_engine_cache()
            rules = get_all_rules(rules_file)

            _, _, _, info = normalize_merchant("LOWES #02736", rules, amount=45.0)
            assert info['extra_fields'] == {'fee': 0}

            clear_engine_cache()


class TestRecurrenceClassification:
    """Tests for recurrence inference and tag overrides in analyze_transactions."""

    def _merchant(self, stats, name):
        by_merchant = stats['by_merchant']
        if name in by_merchant:
            return by_merchant[name]
        for key, data in by_merchant.items():
            if isinstance(key, tuple):
                if key and key[0] == name:
                    return data
            elif data.get('name') == name:
                return data
        raise KeyError(name)

    def _txn(self, merchant, amount, year, month, day, tags=None):
        return {
            'date': date(year, month, day),
            'description': merchant,
            'raw_description': merchant,
            'merchant': merchant,
            'amount': amount,
            'category': 'Subscriptions',
            'subcategory': 'General',
            'source': 'test.csv',
            'match_info': {'tags': tags or []},
            'tags': tags or [],
            'excluded': None,
        }

    def test_monthly_inference_requires_half_span(self):
        txns = []

        # Force an 8-month span in the dataset.
        for m in range(1, 9):
            txns.append(self._txn('Span Anchor', 10.0, 2025, m, 1))

        # Active 3/8 months with consistent amounts: below ceil(8 * 0.5) = 4.
        for m in (1, 3, 7):
            txns.append(self._txn('Borderline Monthly', 50.0, 2025, m, 5))

        stats = analyze_transactions(txns)
        merchant = self._merchant(stats, 'Borderline Monthly')

        assert merchant['months_active'] == 3
        assert merchant['recurrence'] is None
        assert merchant['recurring_monthly_cost'] == 0

    def test_monthly_inference_requires_low_cv(self):
        txns = []

        for m in range(1, 9):
            txns.append(self._txn('Span Anchor', 10.0, 2025, m, 1))

        # Active 4/8 months (meets threshold), but lumpy amounts fail cv < 0.3.
        for m, amount in ((1, 10.0), (3, 10.0), (5, 10.0), (7, 200.0)):
            txns.append(self._txn('Lumpy Utility', amount, 2025, m, 7))

        stats = analyze_transactions(txns)
        merchant = self._merchant(stats, 'Lumpy Utility')

        assert merchant['months_active'] == 4
        assert merchant['cv'] >= 0.3
        assert merchant['recurrence'] is None

    def test_fixed_tag_override_forces_monthly(self):
        txns = [
            self._txn('Manual Fixed', 20.0, 2025, 1, 10, tags=['fixed']),
            self._txn('Manual Fixed', 500.0, 2025, 6, 10, tags=['fixed']),
        ]

        stats = analyze_transactions(txns)
        merchant = self._merchant(stats, 'Manual Fixed')

        assert merchant['recurrence'] == 'monthly'
        assert merchant['recurring_monthly_cost'] > 0

    def test_variable_tag_override_blocks_monthly(self):
        txns = []

        for m in range(1, 7):
            txns.append(self._txn('Variable Override', 40.0, 2025, m, 8, tags=['variable']))

        stats = analyze_transactions(txns)
        merchant = self._merchant(stats, 'Variable Override')

        assert merchant['months_active'] == 6
        assert merchant['cv'] < 0.3
        assert merchant['recurrence'] is None
        assert merchant['recurring_monthly_cost'] == 0

    def test_annual_merchant_not_monthly_in_a_sparse_dataset(self):
        """An every-January charge stays annual even with no other data.

        months_active alone cannot tell three consecutive months from three
        Januaries. With only January exports loaded, num_months is 3 too, so
        the reporting-period test passes and the charge was booked as monthly
        - twelve times its real monthly cost.
        """
        txns = [
            self._txn('Annual Insurance', 1200.0, 2024, 1, 15),
            self._txn('Annual Insurance', 1210.0, 2025, 1, 15),
            self._txn('Annual Insurance', 1190.0, 2026, 1, 15),
        ]

        stats = analyze_transactions(txns)
        merchant = self._merchant(stats, 'Annual Insurance')

        assert merchant['months_active'] == 3
        assert merchant['recurrence'] == 'annual'
        assert merchant['recurring_monthly_cost'] == pytest.approx(1200.0 / 12, rel=0.05)

    def test_consecutive_months_still_infer_monthly(self):
        """The span test must not reject a genuinely dense merchant."""
        txns = [self._txn('Streaming', 15.0, 2025, m, 3) for m in range(1, 7)]

        stats = analyze_transactions(txns)
        merchant = self._merchant(stats, 'Streaming')

        assert merchant['months_active'] == 6
        assert merchant['recurrence'] == 'monthly'
        assert merchant['recurring_monthly_cost'] == pytest.approx(15.0, rel=1e-3)

    def test_annual_inference_detects_similar_12_month_spacing(self):
        txns = []

        # Force a long span so monthly inference cannot apply.
        for m in range(1, 13):
            txns.append(self._txn('Span Anchor', 5.0, 2025, m, 1))
            txns.append(self._txn('Span Anchor', 5.0, 2026, m, 1))

        txns.append(self._txn('Annual License', 1200.0, 2025, 2, 14))
        txns.append(self._txn('Annual License', 1180.0, 2026, 2, 14))

        stats = analyze_transactions(txns)
        merchant = self._merchant(stats, 'Annual License')

        assert merchant['recurrence'] == 'annual'
        assert merchant['recurring_monthly_cost'] == pytest.approx(((1200.0 + 1180.0) / 2) / 12, rel=1e-3)

    @pytest.mark.parametrize('months_apart,expected', [
        (9, None), (10, 'annual'), (12, 'annual'), (14, 'annual'), (15, None)])
    def test_annual_bills_may_drift_by_two_months(self, months_apart, expected):
        txns = [self._txn('Anchor', 5.0, 2025 + i // 12, i % 12 + 1, 1) for i in range(20)]
        txns.append(self._txn('License', 1200.0, 2025, 1, 14))
        txns.append(self._txn('License', 1200.0, 2025 + months_apart // 12, months_apart % 12 + 1, 14))
        assert self._merchant(analyze_transactions(txns), 'License')['recurrence'] == expected

    def test_annual_cost_sums_charges_in_the_same_month(self):
        """Two $600 charges every January cost $1,200 a year, not $600."""
        txns = [self._txn('Span Anchor', 5.0, 2025 + i // 12, i % 12 + 1, 1) for i in range(24)]
        for year in (2025, 2026):
            txns.append(self._txn('Insurer', 600.0, year, 1, 5))
            txns.append(self._txn('Insurer', 600.0, year, 1, 6))

        merchant = self._merchant(analyze_transactions(txns), 'Insurer')

        assert merchant['recurrence'] == 'annual'
        assert merchant['recurring_monthly_cost'] == pytest.approx(100.0)

    def test_frequent_merchant_with_similar_yearly_charges_is_not_annual(self):
        """Two alike charges a year apart don't make a frequent merchant an annual bill."""
        txns = []
        for i in range(18):
            year, month = 2025 + i // 12, i % 12 + 1
            txns.append(self._txn('Span Anchor', 5.0, year, month, 1))
            # Most months, varying widely, but alike 12 months apart.
            if i % 6 != 5:
                txns.append(self._txn('Rideshare', 8.0 + (i % 12) * 9, year, month, 10))

        merchant = self._merchant(analyze_transactions(txns), 'Rideshare')

        assert merchant['recurrence'] != 'annual'


class TestCompareReportsWithRepeatedNames:
    """A merchant name appears once per category, so names alone can't identify entries."""

    @staticmethod
    def compare(prev, curr):
        from tally.analyzer import compare_reports, has_changes
        entries = lambda rows: {'merchants': [
            {'name': 'Costco', 'category': c, 'subcategory': '', 'total': t, 'tags': list(tags)}
            for c, t, tags in rows]}
        diff = compare_reports(entries(prev), entries(curr))
        return diff, has_changes(diff)

    def test_reordering_is_not_a_change(self):
        """Entries are sorted by amount, so a new purchase can swap them."""
        food, auto = ('Food', 50, ''), ('Auto', 200, '')
        assert not self.compare([auto, food], [food, auto])[1]

    def test_recategorizing_one_entry(self):
        diff, _ = self.compare([('Auto', 200, ''), ('Food', 50, '')], [('Auto', 200, ''), ('Shopping', 50, '')])
        change, = diff['category_changes']
        assert (change['prev_category'], change['curr_category']) == ('Food', 'Shopping')
        assert not diff['new_merchants'] and not diff['removed_merchants']

    def test_adding_and_removing_one_entry(self):
        one, two = [('Food', 50, '')], [('Food', 50, ''), ('Auto', 200, '')]
        assert [m['category'] for m in self.compare(one, two)[0]['new_merchants']] == ['Auto']
        assert [m['category'] for m in self.compare(two, one)[0]['removed_merchants']] == ['Auto']

    def test_tag_change_on_either_entry(self):
        for i in range(2):
            prev = [('Food', 50, ''), ('Auto', 200, '')]
            curr = list(prev)
            curr[i] = (*prev[i][:2], 'x')
            assert self.compare(prev, curr)[0]['tag_changes'] == [{'name': 'Costco', 'lost': [], 'gained': ['x']}]


@pytest.mark.parametrize('separator,text,expected', [
    (',', '1.234,56', 1234.56),       # used to become 0 without a word
    (',', '1.234.567,89', 1234567.89),
    (',', '-1.000,00', -1000.0),
    (',', '12,50', 12.5),
    ('.', '$1,234.56', 1234.56),
    ('.', '(20.00)', -20.0),
    ('.', '', 0.0),
])
def test_supplemental_amounts_are_read_like_other_amounts(tmp_path, separator, text, expected):
    from tally.config_loader import load_supplemental_sources, resolve_source_format
    (tmp_path / 'config').mkdir()
    (tmp_path / 'orders.csv').write_text(f'Date,Item,Amount\n2025-01-01,Book,"{text}"\n')
    source = resolve_source_format({
        'name': 'orders', 'file': 'orders.csv', 'supplemental': True, 'decimal_separator': separator,
        'format': '{date:%Y-%m-%d},{item},{amount}', 'columns': {'description': '{item}'}})
    row, = load_supplemental_sources({'data_sources': [source]}, str(tmp_path / 'config'))['orders']
    assert row['amount'] == expected


@pytest.mark.parametrize('amount,shown', [
    (2450.5, '$2,451'), (2451.5, '$2,452'), (0.5, '$1'), (0.49, '$0'), (-0.4, '$0'),
    (-2450.5, '-$2,451'), (2450.4999999999995, '$2,451'), (5.98 / 12, '$0'), (2450.499, '$2,450'), (1234567.89, '$1,234,568')])
def test_whole_amounts_round_halves_away_from_zero(amount, shown):
    from tally.report import format_currency
    assert format_currency(amount) == shown
