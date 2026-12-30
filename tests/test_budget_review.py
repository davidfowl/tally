"""
Tests for budget targets, anomaly detection and duplicate transaction warnings.

These features sit on top of rule processing and drive the "budget review"
workflow: what did I plan to spend, what did I actually spend, what changed,
and can I trust the numbers at all.
"""

import json
import os
import subprocess
import sys
from datetime import date, datetime

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'src'))

from tally.analyzer import _budget_bar, analyze_transactions
from tally.anomalies import (
    CATEGORY_SPIKE,
    LARGE_TRANSACTION,
    MISSING_RECURRING,
    NEW_MERCHANT,
    PRICE_INCREASE,
    detect_anomalies,
)
from tally.budgets import (
    BudgetConfigError,
    build_budget_report,
    evaluate_budgets,
    parse_budgets,
)
from tally.duplicates import (
    CROSS_FILE,
    SAME_FILE,
    build_duplicate_report,
    find_duplicates,
    normalize_description,
)
from tally.worth_a_look import WorthALook, WorthALookConfigError, parse_worth_a_look

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def txn(date, description, amount, merchant=None, category='Food',
        subcategory='Grocery', tags=None, source='Card', source_file='a.csv'):
    """Build a parsed-transaction dict of the shape the analyzer expects."""
    return {
        'date': datetime.strptime(date, '%Y-%m-%d'),
        'raw_description': description,
        'description': merchant or description,
        'merchant': merchant or description,
        'amount': amount,
        'category': category,
        'subcategory': subcategory,
        'source': source,
        'source_file': source_file,
        'tags': tags or [],
    }


def stats_for(transactions):
    return analyze_transactions(transactions)


# =============================================================================
# Budget parsing
# =============================================================================

class TestBudgetParsing:

    def test_no_budgets_returns_empty(self):
        assert parse_budgets({}) == []
        assert parse_budgets({'budgets': None}) == []

    def test_scalar_is_a_monthly_category_target(self):
        budget, = parse_budgets({'budgets': {'Food': 800}})
        assert budget.scope_type == 'category'
        assert budget.category == 'Food'
        assert budget.target == 800
        assert budget.period == 'monthly'

    def test_total_key_covers_all_spending(self):
        budget, = parse_budgets({'budgets': {'total': 5000}})
        assert budget.scope_type == 'total'
        assert budget.label == 'Total spending'

    def test_slash_key_is_a_subcategory(self):
        budget, = parse_budgets({'budgets': {'Food/Groceries': 500}})
        assert budget.scope_type == 'subcategory'
        assert budget.category == 'Food'
        assert budget.subcategory == 'Groceries'

    def test_tag_prefix_targets_a_tag(self):
        budget, = parse_budgets({'budgets': {'tag:Business': 400}})
        assert budget.scope_type == 'tag'
        assert budget.tag == 'business'
        assert budget.label == 'Tagged: business'

    def test_dict_form_supports_yearly_period(self):
        budget, = parse_budgets({'budgets': {'Travel': {'amount': 6000, 'period': 'yearly'}}})
        assert budget.period == 'yearly'
        assert budget.target == 6000

    @pytest.mark.parametrize('block,expected', [
        ({'Food': 'lots'}, 'must be a number'),
        ({'Food': -5}, 'must not be negative'),
        ({'Food': {'period': 'yearly'}}, "missing 'amount'"),
        ({'Food': {'amount': 100, 'period': 'fortnightly'}}, 'unknown period'),
        ({'tag:': 100}, 'missing a tag name'),
        ({'Food/': 100}, 'not a valid Category/Subcategory'),
    ])
    def test_malformed_budgets_explain_the_fix(self, block, expected):
        """Error messages must say what is wrong and show a valid example."""
        with pytest.raises(BudgetConfigError) as exc:
            parse_budgets({'budgets': block})
        message = str(exc.value)
        assert expected in message
        # Every message should carry a concrete example to copy.
        assert ':' in message and '\n' in message

    def test_budgets_must_be_a_mapping(self):
        with pytest.raises(BudgetConfigError) as exc:
            parse_budgets({'budgets': ['Food: 800']})
        assert 'mapping' in str(exc.value)


# =============================================================================
# Budget evaluation
# =============================================================================

class TestBudgetEvaluation:

    @pytest.fixture
    def two_month_stats(self):
        return stats_for([
            txn('2025-01-05', 'WHOLEFDS', 100, merchant='Whole Foods'),
            txn('2025-01-20', 'WHOLEFDS', 100, merchant='Whole Foods'),
            txn('2025-02-05', 'WHOLEFDS', 300, merchant='Whole Foods'),
            txn('2025-01-10', 'AMZN', 50, merchant='Amazon',
                category='Shopping', subcategory='Online'),
            txn('2025-02-10', 'AMZN', 50, merchant='Amazon',
                category='Shopping', subcategory='Online'),
        ])

    def test_category_actual_is_a_monthly_average(self, two_month_stats):
        budgets = parse_budgets({'budgets': {'Food': 200}})
        result, = evaluate_budgets(budgets, two_month_stats)
        # 500 of food across 2 months
        assert result.actual_total == 500
        assert result.actual_monthly_avg == 250
        assert result.status == 'over'
        assert result.variance == 50

    def test_partial_latest_month_is_excluded_from_the_average(self, two_month_stats):
        # Run mid-month, the newest month (Feb, 300) is only a few days in. It
        # must not drag the monthly average down and flatter the budget.
        budgets = parse_budgets({'budgets': {'Food': 200}})
        result, = evaluate_budgets(budgets, two_month_stats, latest_month_complete=False)
        # Feb still shows in the total/breakdown, but the average is Jan alone.
        assert result.actual_total == 500
        assert result.actual_by_month == {'2025-01': 200, '2025-02': 300}
        assert result.actual_monthly_avg == 200
        assert result.variance == 0

    def test_a_single_partial_month_still_averages_over_that_month(self):
        # With nothing to fall back on, a partial figure beats no figure.
        stats = stats_for([
            txn('2025-01-05', 'WHOLEFDS', 120, merchant='Whole Foods'),
        ])
        budgets = parse_budgets({'budgets': {'Food': 200}})
        result, = evaluate_budgets(budgets, stats, latest_month_complete=False)
        assert result.actual_monthly_avg == 120

    def test_months_over_counts_individual_months(self, two_month_stats):
        budgets = parse_budgets({'budgets': {'Food': 250}})
        result, = evaluate_budgets(budgets, two_month_stats)
        # Jan is 200 (under target), Feb is 300 (over target)
        assert result.actual_by_month == {'2025-01': 200, '2025-02': 300}
        assert result.months_over == 1

    def test_total_scope_covers_every_category(self, two_month_stats):
        budgets = parse_budgets({'budgets': {'total': 1000}})
        result, = evaluate_budgets(budgets, two_month_stats)
        assert result.actual_total == 600

    def test_subcategory_scope_is_narrower_than_category(self, two_month_stats):
        budgets = parse_budgets({'budgets': {'Food/Grocery': 100, 'Food/Dining': 100}})
        grocery = next(r for r in evaluate_budgets(budgets, two_month_stats)
                       if r.budget.subcategory == 'Grocery')
        dining = next(r for r in evaluate_budgets(budgets, two_month_stats)
                      if r.budget.subcategory == 'Dining')
        assert grocery.actual_total == 500
        assert dining.actual_total == 0

    def test_yearly_budget_compares_against_the_running_total(self):
        stats = stats_for([
            txn('2025-01-05', 'AIRLINE', 1000, merchant='Airline', category='Travel'),
            txn('2025-02-05', 'HOTEL', 500, merchant='Hotel', category='Travel'),
        ])
        budgets = parse_budgets({'budgets': {'Travel': {'amount': 2000, 'period': 'yearly'}}})
        result, = evaluate_budgets(budgets, stats)
        assert result.comparison_actual == 1500
        assert result.status == 'under'
        assert result.pct_used == pytest.approx(75.0)

    def test_income_and_transfers_never_count_as_spending(self):
        stats = stats_for([
            txn('2025-01-01', 'PAYCHECK', -5000, merchant='Salary',
                category='Income', tags=['income']),
            txn('2025-01-02', 'XFER', 1000, merchant='Savings',
                category='Transfers', tags=['transfer']),
            txn('2025-01-03', '401K', 500, merchant='401k',
                category='Transfers', tags=['investment']),
            txn('2025-01-04', 'WHOLEFDS', 100, merchant='Whole Foods'),
        ])
        budgets = parse_budgets({'budgets': {'total': 1000}})
        result, = evaluate_budgets(budgets, stats)
        assert result.actual_total == 100

    def test_refunds_reduce_the_month_they_land_in(self):
        stats = stats_for([
            txn('2025-01-05', 'AMZN', 200, merchant='Amazon', category='Shopping'),
            txn('2025-01-20', 'AMZN REFUND', -50, merchant='Amazon', category='Shopping'),
        ])
        budgets = parse_budgets({'budgets': {'Shopping': 100}})
        result, = evaluate_budgets(budgets, stats)
        assert result.actual_total == 150

    def test_status_thresholds(self):
        stats = stats_for([txn('2025-01-05', 'WHOLEFDS', 95, merchant='Whole Foods')])
        under, = evaluate_budgets(parse_budgets({'budgets': {'Food': 200}}), stats)
        near, = evaluate_budgets(parse_budgets({'budgets': {'Food': 100}}), stats)
        over, = evaluate_budgets(parse_budgets({'budgets': {'Food': 50}}), stats)
        assert (under.status, near.status, over.status) == ('under', 'near', 'over')

    def test_zero_target_is_breached_by_any_spending(self):
        """'Food: 0' means spend nothing, so $100 is over budget, not 0% used."""
        stats = stats_for([txn('2025-01-05', 'WHOLEFDS', 100, merchant='Whole Foods')])
        result, = evaluate_budgets(parse_budgets({'budgets': {'Food': 0}}), stats)
        assert result.status == 'over'
        assert result.pct_used == 100.0
        assert result.months_over == 1
        assert result.variance == 100

    def test_zero_target_with_no_spending_is_within_budget(self):
        stats = stats_for([
            txn('2025-01-05', 'PAYCHECK', -100, merchant='Salary',
                category='Income', tags=['income']),
        ])
        result, = evaluate_budgets(parse_budgets({'budgets': {'total': 0}}), stats)
        assert result.status == 'under'
        assert result.pct_used == 0.0

    def test_total_is_never_reported_as_a_typo(self):
        """'total' names no category, so an empty result is not a misspelling."""
        stats = stats_for([
            txn('2025-01-05', 'PAYCHECK', -100, merchant='Salary',
                category='Income', tags=['income']),
        ])
        report = build_budget_report({'budgets': {'total': 500}}, stats)
        assert report['problems'] == []

    def test_unmatched_budget_is_reported_with_a_suggestion(self):
        """A silent zero would read as perfect discipline instead of a typo."""
        stats = stats_for([txn('2025-01-05', 'WHOLEFDS', 100, merchant='Whole Foods')])
        report = build_budget_report({'budgets': {'Fooood': 200}}, stats)
        problem, = report['problems']
        assert problem['key'] == 'Fooood'
        assert 'Food' in problem['suggestions']

    def test_matched_budget_has_no_problem_entry(self):
        stats = stats_for([txn('2025-01-05', 'WHOLEFDS', 100, merchant='Whole Foods')])
        report = build_budget_report({'budgets': {'Food': 200}}, stats)
        assert report['problems'] == []

    def test_report_is_disabled_without_budgets(self):
        stats = stats_for([txn('2025-01-05', 'WHOLEFDS', 100, merchant='Whole Foods')])
        assert build_budget_report({}, stats)['enabled'] is False


# =============================================================================
# Anomaly detection
# =============================================================================

class TestAnomalies:

    def _kinds(self, report):
        return {a.kind for a in report['anomalies']}

    def _by_kind(self, report, kind):
        return [a for a in report['anomalies'] if a.kind == kind]

    def test_single_month_of_data_produces_nothing(self):
        """With no history there is nothing to compare against."""
        stats = stats_for([txn('2025-01-05', 'WHOLEFDS', 100, merchant='Whole Foods')])
        report = detect_anomalies(stats)
        assert report['enabled'] is False
        assert report['anomalies'] == []

    def test_price_increase_on_a_recurring_charge(self):
        stats = stats_for([
            txn('2025-01-05', 'NETFLIX', 15.99, merchant='Netflix', category='Subscriptions'),
            txn('2025-02-05', 'NETFLIX', 15.99, merchant='Netflix', category='Subscriptions'),
            txn('2025-03-05', 'NETFLIX', 15.99, merchant='Netflix', category='Subscriptions'),
            txn('2025-04-28', 'NETFLIX', 24.99, merchant='Netflix', category='Subscriptions'),
        ])
        found, = self._by_kind(detect_anomalies(stats), PRICE_INCREASE)
        assert found.subject == 'Netflix'
        assert found.impact == pytest.approx(9.0)

    def test_small_increases_are_ignored(self):
        stats = stats_for([
            txn('2025-01-05', 'NETFLIX', 15.99, merchant='Netflix'),
            txn('2025-02-05', 'NETFLIX', 15.99, merchant='Netflix'),
            txn('2025-03-05', 'NETFLIX', 15.99, merchant='Netflix'),
            txn('2025-04-28', 'NETFLIX', 17.99, merchant='Netflix'),
        ])
        assert PRICE_INCREASE not in self._kinds(detect_anomalies(stats))

    def test_new_merchant_in_the_latest_month(self):
        stats = stats_for([
            txn('2025-01-05', 'WHOLEFDS', 100, merchant='Whole Foods'),
            txn('2025-02-28', 'WHOLEFDS', 100, merchant='Whole Foods'),
            txn('2025-02-28', 'NEWGYM', 80, merchant='New Gym', category='Health'),
        ])
        found, = self._by_kind(detect_anomalies(stats), NEW_MERCHANT)
        assert found.subject == 'New Gym'

    def test_trivial_new_merchants_are_ignored(self):
        stats = stats_for([
            txn('2025-01-05', 'WHOLEFDS', 100, merchant='Whole Foods'),
            txn('2025-02-28', 'WHOLEFDS', 100, merchant='Whole Foods'),
            txn('2025-02-28', 'SNACK', 3, merchant='Snack Bar'),
        ])
        assert NEW_MERCHANT not in self._kinds(detect_anomalies(stats))

    def test_missing_recurring_charge_is_flagged(self):
        stats = stats_for([
            txn('2025-01-05', 'RENT', 2000, merchant='Rent', category='Housing'),
            txn('2025-02-05', 'RENT', 2000, merchant='Rent', category='Housing'),
            txn('2025-03-05', 'RENT', 2000, merchant='Rent', category='Housing'),
            txn('2025-04-28', 'WHOLEFDS', 50, merchant='Whole Foods'),
        ])
        found, = self._by_kind(detect_anomalies(stats), MISSING_RECURRING)
        assert found.subject == 'Rent'
        assert found.impact == pytest.approx(2000)

    def test_partial_month_does_not_flag_a_charge_that_is_not_due_yet(self):
        """Rent billed on the 5th is not 'missing' when data stops on the 3rd."""
        stats = stats_for([
            txn('2025-01-25', 'RENT', 2000, merchant='Rent', category='Housing'),
            txn('2025-02-25', 'RENT', 2000, merchant='Rent', category='Housing'),
            txn('2025-03-25', 'RENT', 2000, merchant='Rent', category='Housing'),
            txn('2025-04-03', 'WHOLEFDS', 50, merchant='Whole Foods'),
        ])
        report = detect_anomalies(stats, today=date(2025, 4, 3))
        assert report['latest_month_complete'] is False
        assert MISSING_RECURRING not in self._kinds(report)

    def test_month_end_biller_is_not_missing_before_its_due_date(self):
        """A day-30 charge is not overdue just because data reached day 28.

        Day 28 makes the month look 'complete' in aggregate, but whether an
        individual charge is late depends on that merchant's own billing day.
        """
        stats = stats_for([
            txn('2025-01-30', 'RENT', 2000, merchant='Rent', category='Housing'),
            txn('2025-02-28', 'RENT', 2000, merchant='Rent', category='Housing'),
            txn('2025-03-30', 'RENT', 2000, merchant='Rent', category='Housing'),
            txn('2025-04-28', 'WHOLEFDS', 50, merchant='Whole Foods'),
        ])
        report = detect_anomalies(stats)
        assert report['latest_month_complete'] is True
        assert MISSING_RECURRING not in self._kinds(report)

    def test_month_end_biller_is_still_flagged_once_the_month_runs_out(self):
        """A day-31 biller must not be suppressed forever in a 30-day month."""
        stats = stats_for([
            txn('2025-01-31', 'GYM', 80, merchant='Gym', category='Health'),
            txn('2025-02-28', 'GYM', 80, merchant='Gym', category='Health'),
            txn('2025-03-31', 'GYM', 80, merchant='Gym', category='Health'),
            txn('2025-04-30', 'WHOLEFDS', 50, merchant='Whole Foods'),
        ])
        found, = self._by_kind(detect_anomalies(stats), MISSING_RECURRING)
        assert found.subject == 'Gym'

    def test_early_month_biller_is_still_flagged_when_genuinely_missing(self):
        stats = stats_for([
            txn('2025-01-05', 'RENT', 2000, merchant='Rent', category='Housing'),
            txn('2025-02-05', 'RENT', 2000, merchant='Rent', category='Housing'),
            txn('2025-03-05', 'RENT', 2000, merchant='Rent', category='Housing'),
            txn('2025-04-28', 'WHOLEFDS', 50, merchant='Whole Foods'),
        ])
        found, = self._by_kind(detect_anomalies(stats), MISSING_RECURRING)
        assert found.subject == 'Rent'

    def test_category_spike_subject_is_a_category_not_a_merchant(self):
        """The report filters on this subject, so its scope must be knowable.

        A category_spike names a category; filtering it as a merchant would
        match nothing and blank the report.
        """
        stats = stats_for([
            txn('2025-01-05', 'WHOLEFDS', 200, merchant='Whole Foods'),
            txn('2025-02-05', 'WHOLEFDS', 200, merchant='Whole Foods'),
            txn('2025-03-05', 'WHOLEFDS', 200, merchant='Whole Foods'),
            txn('2025-04-28', 'WHOLEFDS', 900, merchant='Whole Foods'),
        ])
        spike, = self._by_kind(detect_anomalies(stats), CATEGORY_SPIKE)
        assert spike.subject == 'Food'
        assert spike.subject not in stats['by_merchant']

    def test_occasional_merchant_is_not_treated_as_missing(self):
        """Every-other-month shopping is not a cancelled subscription."""
        stats = stats_for([
            txn('2025-01-05', 'COSTCO', 200, merchant='Costco', category='Shopping'),
            txn('2025-03-05', 'COSTCO', 200, merchant='Costco', category='Shopping'),
            txn('2025-05-05', 'COSTCO', 200, merchant='Costco', category='Shopping'),
            txn('2025-06-28', 'WHOLEFDS', 50, merchant='Whole Foods'),
        ])
        assert MISSING_RECURRING not in self._kinds(detect_anomalies(stats))

    def test_category_spike(self):
        stats = stats_for([
            txn('2025-01-05', 'WHOLEFDS', 200, merchant='Whole Foods'),
            txn('2025-02-05', 'WHOLEFDS', 200, merchant='Whole Foods'),
            txn('2025-03-05', 'WHOLEFDS', 200, merchant='Whole Foods'),
            txn('2025-04-28', 'WHOLEFDS', 900, merchant='Whole Foods'),
        ])
        assert CATEGORY_SPIKE in self._kinds(detect_anomalies(stats))

    def test_large_transaction_against_a_merchant_norm(self):
        stats = stats_for([
            txn('2025-01-05', 'AMZN', 40, merchant='Amazon', category='Shopping'),
            txn('2025-02-05', 'AMZN', 45, merchant='Amazon', category='Shopping'),
            txn('2025-03-05', 'AMZN', 50, merchant='Amazon', category='Shopping'),
            txn('2025-03-18', 'AMZN', 900, merchant='Amazon', category='Shopping'),
        ])
        found, = self._by_kind(detect_anomalies(stats), LARGE_TRANSACTION)
        assert found.subject == 'Amazon'
        assert found.amount == pytest.approx(900)

    def test_warnings_sort_ahead_of_informational_items(self):
        stats = stats_for([
            txn('2025-01-05', 'NETFLIX', 10, merchant='Netflix', category='Subscriptions'),
            txn('2025-02-05', 'NETFLIX', 10, merchant='Netflix', category='Subscriptions'),
            txn('2025-03-05', 'NETFLIX', 10, merchant='Netflix', category='Subscriptions'),
            txn('2025-04-28', 'NETFLIX', 40, merchant='Netflix', category='Subscriptions'),
            txn('2025-04-28', 'NEWSHOP', 500, merchant='New Shop', category='Shopping'),
        ])
        severities = [a.severity for a in detect_anomalies(stats)['anomalies']]
        assert severities == sorted(severities, key=lambda s: s != 'warn')

    def test_currency_formatter_is_used_in_detail_text(self):
        stats = stats_for([
            txn('2025-01-05', 'NETFLIX', 10, merchant='Netflix'),
            txn('2025-02-05', 'NETFLIX', 10, merchant='Netflix'),
            txn('2025-03-05', 'NETFLIX', 10, merchant='Netflix'),
            txn('2025-04-28', 'NETFLIX', 40, merchant='Netflix'),
        ])
        report = detect_anomalies(stats, fmt=lambda v: f"{v:,.2f} zl")
        assert 'zl' in report['anomalies'][0].detail

    def test_limit_caps_the_list_but_reports_the_true_count(self):
        transactions = []
        for i in range(20):
            name = f"Shop {i}"
            for month in ('01', '02', '03'):
                transactions.append(txn(f'2025-{month}-05', name, 10, merchant=name,
                                        category='Shopping'))
            transactions.append(txn('2025-04-28', name, 100, merchant=name,
                                    category='Shopping'))
        report = detect_anomalies(stats_for(transactions), settings=WorthALook(max_findings=5))
        assert len(report['anomalies']) == 5
        assert report['total_found'] > 5


# =============================================================================
# Duplicate detection
# =============================================================================

class TestDuplicates:

    def test_normalize_description_ignores_punctuation_and_case(self):
        assert normalize_description('SQ *Coffee-Shop') == normalize_description('sq coffee shop')

    def test_clean_data_reports_nothing(self):
        groups = find_duplicates([
            txn('2025-01-05', 'WHOLEFDS', 100),
            txn('2025-01-06', 'WHOLEFDS', 100),
        ])
        assert groups == []

    def test_same_amount_and_description_on_different_days_is_not_a_duplicate(self):
        groups = find_duplicates([
            txn('2025-01-05', 'NETFLIX', 15.99),
            txn('2025-02-05', 'NETFLIX', 15.99),
        ])
        assert groups == []

    def test_overlapping_exports_are_cross_file(self):
        groups = find_duplicates([
            txn('2025-01-05', 'WHOLEFDS', 100, source_file='jan.csv'),
            txn('2025-01-05', 'WHOLEFDS', 100, source_file='q1.csv'),
        ])
        group, = groups
        assert group.kind == CROSS_FILE
        assert group.count == 2
        assert group.impact == 100
        assert sorted(group.files) == ['jan.csv', 'q1.csv']

    def test_repeats_inside_one_file_are_reported_separately(self):
        """Two identical coffees on one day are usually real."""
        groups = find_duplicates([
            txn('2025-01-05', 'STARBUCKS', 5, source_file='jan.csv'),
            txn('2025-01-05', 'STARBUCKS', 5, source_file='jan.csv'),
        ])
        group, = groups
        assert group.kind == SAME_FILE

    def test_report_splits_kinds_and_totals_the_impact(self):
        report = build_duplicate_report([
            txn('2025-01-05', 'WHOLEFDS', 100, source_file='jan.csv'),
            txn('2025-01-05', 'WHOLEFDS', 100, source_file='q1.csv'),
            txn('2025-01-06', 'STARBUCKS', 5, source_file='jan.csv'),
            txn('2025-01-06', 'STARBUCKS', 5, source_file='jan.csv'),
        ])
        assert len(report['cross_file']) == 1
        assert len(report['same_file']) == 1
        assert report['cross_file_impact'] == 100
        assert report['same_file_impact'] == 5
        assert report['total_count'] == 2

    def test_three_copies_count_two_extras(self):
        report = build_duplicate_report([
            txn('2025-01-05', 'WHOLEFDS', 100, source_file=f'{n}.csv') for n in 'abc'
        ])
        group, = report['cross_file']
        assert group.count == 3
        assert group.impact == 200

    def test_detection_can_be_disabled(self):
        report = build_duplicate_report([
            txn('2025-01-05', 'WHOLEFDS', 100, source_file='jan.csv'),
            txn('2025-01-05', 'WHOLEFDS', 100, source_file='q1.csv'),
        ], enabled=False)
        assert report['enabled'] is False
        assert report['cross_file'] == []


# =============================================================================
# End-to-end wiring through the CLI
# =============================================================================

def _write_budget_project(tmp_path, extra_settings='', second_export=False):
    config_dir = tmp_path / 'config'
    data_dir = tmp_path / 'data'
    config_dir.mkdir()
    data_dir.mkdir()

    rows = [
        '01/05/2025,WHOLEFDS MKT,200.00',
        '02/05/2025,WHOLEFDS MKT,200.00',
        '03/05/2025,WHOLEFDS MKT,200.00',
        '04/28/2025,WHOLEFDS MKT,600.00',
    ]
    (data_dir / 'card.csv').write_text('Date,Description,Amount\n' + '\n'.join(rows) + '\n')

    sources = """  - name: Card
    file: data/card.csv
    format: "{date:%m/%d/%Y},{description},{amount}"
    has_header: true
"""
    if second_export:
        (data_dir / 'card-again.csv').write_text(
            'Date,Description,Amount\n' + rows[0] + '\n')
        sources += """  - name: Card Re-export
    file: data/card-again.csv
    format: "{date:%m/%d/%Y},{description},{amount}"
    has_header: true
"""

    (config_dir / 'settings.yaml').write_text(
        f"title: Test\n\ndata_sources:\n{sources}\n"
        f"merchants_file: config/merchants.rules\n{extra_settings}"
    )
    (config_dir / 'merchants.rules').write_text(
        '[Whole Foods]\nmatch: contains("WHOLEFDS")\ncategory: Food\nsubcategory: Grocery\n'
    )
    return config_dir


def run_tally(*args):
    return subprocess.run(['uv', 'run', 'tally', *args],
                          capture_output=True, text=True, encoding="utf-8", cwd=REPO_ROOT)


class TestCliIntegration:

    def test_budgets_appear_in_the_summary(self, tmp_path):
        config_dir = _write_budget_project(tmp_path, 'budgets:\n  Food: 250\n')
        result = run_tally('up', '--config', str(config_dir), '--format', 'summary')
        assert result.returncode == 0, result.stderr
        assert 'BUDGETS' in result.stdout
        assert 'over budget' in result.stdout

    def test_budgets_appear_in_json(self, tmp_path):
        config_dir = _write_budget_project(tmp_path, 'budgets:\n  Food: 250\n')
        result = run_tally('up', '--config', str(config_dir), '--format', 'json')
        assert result.returncode == 0, result.stderr
        payload = json.loads(result.stdout)
        target, = payload['budgets']['targets']
        assert target['label'] == 'Food'
        assert target['target'] == 250
        assert target['status'] == 'over'

    def test_no_budget_block_means_no_budget_output(self, tmp_path):
        config_dir = _write_budget_project(tmp_path)
        result = run_tally('up', '--config', str(config_dir), '--format', 'json')
        assert result.returncode == 0, result.stderr
        assert 'budgets' not in json.loads(result.stdout)

    def test_malformed_budget_block_fails_with_guidance(self, tmp_path):
        config_dir = _write_budget_project(tmp_path, 'budgets:\n  Food: not-a-number\n')
        result = run_tally('up', '--config', str(config_dir), '--format', 'summary')
        assert result.returncode == 1
        assert 'must be a number' in result.stderr
        assert 'tally diag' in result.stderr

    def test_overlapping_exports_warn(self, tmp_path):
        config_dir = _write_budget_project(tmp_path, second_export=True)
        result = run_tally('up', '--config', str(config_dir), '--format', 'summary')
        assert result.returncode == 0, result.stderr
        assert 'appear in more than one file' in result.stdout

    def test_duplicate_check_can_be_turned_off(self, tmp_path):
        config_dir = _write_budget_project(tmp_path, 'duplicate_check: false\n',
                                           second_export=True)
        result = run_tally('up', '--config', str(config_dir), '--format', 'summary')
        assert result.returncode == 0, result.stderr
        assert 'appear in more than one file' not in result.stdout

    def test_output_directory_is_created(self, tmp_path):
        """A missing --output directory used to raise a raw FileNotFoundError."""
        config_dir = _write_budget_project(tmp_path)
        target = tmp_path / 'nested' / 'deeper' / 'report.html'
        result = run_tally('up', '--config', str(config_dir), '-o', str(target), '--quiet')
        assert result.returncode == 0, result.stderr
        assert target.exists()

    def test_output_pointing_at_a_directory_explains_itself(self, tmp_path):
        config_dir = _write_budget_project(tmp_path)
        target = tmp_path / 'adirectory'
        target.mkdir()
        result = run_tally('up', '--config', str(config_dir), '-o', str(target), '--quiet')
        assert result.returncode == 1
        assert 'directory, not a file' in result.stderr

    def test_anomalies_reach_the_markdown_export(self, tmp_path):
        config_dir = _write_budget_project(tmp_path)
        result = run_tally('up', '--config', str(config_dir), '--format', 'markdown')
        assert result.returncode == 0, result.stderr
        assert 'Worth a Look' in result.stdout


# =============================================================================
# Credits reconciliation (regression)
# =============================================================================

class TestCreditsReconciliation:
    """A negative total is not automatically a refund.

    Transfers and income can also net negative; listing them under
    Credits/Refunds made the rows disagree with the reported total.
    """

    @pytest.fixture
    def mixed_stats(self):
        return stats_for([
            txn('2025-01-05', 'AMZN', 200, merchant='Amazon', category='Shopping'),
            txn('2025-01-20', 'AMZN REFUND', -50, merchant='Amazon', category='Shopping'),
            txn('2025-01-10', 'STOCK SALE', -10000, merchant='Stock Sale',
                category='Transfers', tags=['transfer']),
        ])

    def test_transfer_is_not_counted_as_a_credit(self, mixed_stats):
        assert mixed_stats['by_merchant'][('Stock Sale', 'Transfers', 'Grocery')]['credits'] == 0
        assert mixed_stats['credits_total'] == 50

    def test_merchant_credits_sum_to_the_reported_total(self, mixed_stats):
        per_merchant = sum(d['credits'] for d in mixed_stats['by_merchant'].values())
        assert per_merchant == pytest.approx(mixed_stats['credits_total'])

    def test_json_credits_list_matches_the_total(self, mixed_stats):
        from tally.analyzer import export_json
        payload = json.loads(export_json(mixed_stats))
        assert [c['merchant'] for c in payload['credits']] == ['Amazon']
        assert sum(c['amount'] for c in payload['credits']) == pytest.approx(
            payload['summary']['credits_total'])


# =============================================================================
# Regressions found while reviewing the feature
# =============================================================================

class TestBudgetScope:

    def test_yearly_budget_is_compared_with_one_year(self):
        """4,800 a year for two years is within a 6,000 yearly budget."""
        stats = stats_for([txn(f'{year}-{month:02d}-05', 'AIR', 400, category='Travel')
                           for year in (2024, 2025) for month in range(1, 13)])
        result, = evaluate_budgets(
            parse_budgets({'budgets': {'Travel': {'amount': 6000, 'period': 'yearly'}}}), stats)
        assert (result.comparison_actual, result.status) == (4800, 'under')
        assert result.to_dict()['by_year'] == {'2024': 4800, '2025': 4800}
        assert result.note == 'Spent in 2025'

    def test_yearly_budget_mentions_an_earlier_year_over_target(self):
        stats = stats_for([txn('2024-03-05', 'AIR', 7000, category='Travel'),
                           txn('2025-03-05', 'AIR', 100, category='Travel')])
        result, = evaluate_budgets(
            parse_budgets({'budgets': {'Travel': {'amount': 6000, 'period': 'yearly'}}}), stats)
        assert (result.status, result.note) == ('under', 'Spent in 2025; also over in 2024')

    def test_tag_budget_counts_only_tagged_transactions(self):
        stats = stats_for([
            txn('2025-01-05', 'AMZN', 10, merchant='Amazon', category='Shopping', tags=['Business']),
            txn('2025-01-06', 'AMZN', 300, merchant='Amazon', category='Shopping'),
        ])
        result, = evaluate_budgets(parse_budgets({'budgets': {'tag:business': 400}}), stats)
        assert (result.actual_total, result.matched_merchants) == (10, 1)

    def test_note_says_when_the_latest_month_is_over(self):
        stats = stats_for([txn('2025-01-05', 'WHOLEFDS', 50), txn('2025-02-05', 'WHOLEFDS', 150)])
        result, = evaluate_budgets(parse_budgets({'budgets': {'Food': 100}}), stats)
        assert result.note == 'Over target in 1 of 2 months, including 2025-02'

    def test_misspelled_budget_is_not_within_budget(self, capsys):
        from tally.analyzer import print_budget_summary
        stats = stats_for([txn('2025-01-05', 'WHOLEFDS', 50)])
        print_budget_summary(build_budget_report({'budgets': {'Food': 100, 'Fod': 90}}, stats))
        assert 'All 1 targets within budget' in capsys.readouterr().out

    def test_budget_on_income_does_not_suggest_itself(self):
        stats = stats_for([txn('2025-01-05', 'PAY', -3000, category='Income', tags=['income']),
                           txn('2025-01-06', 'WHOLEFDS', 50)])
        problem, = build_budget_report({'budgets': {'Income': 100}}, stats)['problems']
        assert problem['suggestions'] == ['Food']


class TestBudgetEdgeCases:

    @pytest.mark.parametrize('amount', [float('nan'), float('inf')])
    @pytest.mark.parametrize('nested', [False, True])
    def test_nan_and_infinity_are_rejected(self, amount, nested):
        with pytest.raises(BudgetConfigError, match="Budget 'Food' must be a number"):
            parse_budgets({'budgets': {'Food': {'amount': amount} if nested else amount}})

    @pytest.mark.parametrize('pct,filled', [(-50, 0), (0, 0), (50, 7), (100, 14), (300, 14)])
    def test_the_bar_always_has_the_same_width(self, pct, filled):
        assert _budget_bar(pct) == '█' * filled + '░' * (14 - filled)


class TestWorthALook:

    def kinds(self, transactions, today=date(2030, 1, 1)):
        report = detect_anomalies(stats_for(transactions), today=today)
        return [(a.kind, a.subject) for a in report['anomalies']]

    def test_an_old_large_charge_is_not_reported_again(self):
        amounts = {1: 40, 2: 900, 3: 40, 4: 40, 5: 40, 6: 40}
        assert self.kinds([txn(f'2025-{m:02d}-05', 'AMZN', a, merchant='Amazon')
                           for m, a in amounts.items()]) == []

    def test_a_varying_bill_is_not_a_price_increase(self):
        assert self.kinds([txn(f'2025-{m:02d}-05', 'POWER', a, merchant='Power Co')
                           for m, a in {1: 80, 2: 110, 3: 95, 4: 130}.items()]) == []

    def test_a_rise_after_a_price_cut_is_not_lost(self):
        """Not large next to the older $200 charges, so it must be a price increase."""
        amounts = [200] * 12 + [20] * 3 + [100]
        rows = [txn(f'{2024 + i // 12}-{i % 12 + 1:02d}-05', 'PLAN', a, merchant='Plan') for i, a in enumerate(amounts)]
        assert (PRICE_INCREASE, 'Plan') in self.kinds(rows)

    def test_a_large_charge_is_not_also_a_price_increase(self):
        rows = [txn(f'2025-{m:02d}-05', 'PLAN', 400 if m == 5 else 20, merchant='Plan') for m in range(1, 6)]
        kinds = self.kinds(rows)
        assert (LARGE_TRANSACTION, 'Plan') in kinds and (PRICE_INCREASE, 'Plan') not in kinds

    def test_monthly_refunds_are_not_a_missing_bill(self):
        rows = [txn(f'2025-{m:02d}-05', 'CASHBACK', -20, merchant='Cashback') for m in (1, 2, 3)]
        rows += [txn(f'2025-{m:02d}-20', 'WF', 5) for m in range(1, 5)]
        assert self.kinds(rows) == []

    def test_a_refund_does_not_hide_a_missing_bill(self):
        rows = [txn(f'2025-{m:02d}-05', 'GYM', 45, merchant='Gym') for m in (1, 2, 3)]
        rows += [txn('2025-04-02', 'GYM', -10, merchant='Gym')]
        rows += [txn(f'2025-{m:02d}-20', 'WF', 5) for m in range(1, 5)]
        assert self.kinds(rows) == [(MISSING_RECURRING, 'Gym')]

    def test_a_quarterly_charge_is_not_a_price_increase(self):
        assert self.kinds([txn(f'2025-{m:02d}-05', 'QTR', 30 if m == 10 else 20, merchant='Quarterly')
                           for m in (1, 4, 7, 10)]) == []

    def test_an_extra_shopping_trip_is_not_a_price_increase(self):
        trips = ['2025-01-05', '2025-02-05', '2025-03-05', '2025-04-05', '2025-04-19']
        assert self.kinds([txn(d, 'WHOLEFDS', 60, merchant='Whole Foods') for d in trips]) == []

    def test_a_shop_in_a_new_category_is_not_a_new_merchant(self):
        assert self.kinds([
            txn('2025-01-05', 'AMZN', 40, merchant='Amazon', category='Shopping'),
            txn('2025-02-05', 'AMZN BOOK', 40, merchant='Amazon', category='Books'),
        ]) == []

    def test_a_recategorised_subscription_is_not_missing(self):
        assert self.kinds([txn(f'2025-{m:02d}-05', 'NFLX', 15, merchant='Netflix', category=c)
                           for m, c in {1: 'Fun', 2: 'Fun', 3: 'Fun', 4: 'Bills'}.items()]) == []

    @pytest.mark.parametrize('today,complete', [
        (date(2025, 4, 20), False),   # the month is still running
        (date(2025, 5, 1), True),     # over, although nothing was bought after the 20th
    ])
    def test_only_the_current_month_is_partial(self, today, complete):
        stats = stats_for([txn('2025-03-05', 'WHOLEFDS', 50), txn('2025-04-20', 'WHOLEFDS', 50)])
        assert detect_anomalies(stats, today=today)['latest_month_complete'] is complete

    def test_last_day_completes_the_current_month(self):
        stats = stats_for([txn('2025-03-05', 'WHOLEFDS', 50), txn('2025-04-30', 'WHOLEFDS', 50)])
        assert detect_anomalies(stats, today=date(2025, 4, 30))['latest_month_complete'] is True


class TestWorthALookSettings:
    """The user decides what is large, new, late or ignored."""

    def report(self, transactions, **settings):
        return detect_anomalies(stats_for(transactions), parse_worth_a_look({'worth_a_look': settings}),
                                today=date(2030, 1, 1))

    def found(self, transactions, **settings):
        return [(a.kind, a.subject, a.amount) for a in self.report(transactions, **settings)['anomalies']]

    def large(self, transactions, limit):
        return sorted((s, a) for k, s, a in self.found(transactions, large_charge=limit) if k == LARGE_TRANSACTION)

    @pytest.fixture
    def june(self):
        """June has a purchase of every kind; May is there to compare with."""
        return [
            txn('2025-05-05', 'WHOLEFDS', 90, merchant='Whole Foods'),
            txn('2025-06-05', 'WHOLEFDS', 250, merchant='Whole Foods'),
            txn('2025-06-06', 'WHOLEFDS', 210, merchant='Whole Foods'),
            txn('2025-06-07', 'SUSHI', 220, merchant='Sushi Bar', subcategory='Restaurant'),
            txn('2025-06-08', 'DELTA', 900, merchant='Delta', category='Travel', subcategory='Flights'),
            txn('2025-06-09', 'DESK', 700, merchant='Desk Shop', category='Shopping', subcategory='', tags=['Business']),
            txn('2025-06-10', 'SOFA', 700, merchant='Sofa Shop', category='Shopping', subcategory=''),
        ]

    @pytest.mark.parametrize('limit', [500, {'total': 500}, {'amount': 500}])
    def test_one_limit_for_everything(self, june, limit):
        assert self.large(june, limit) == [('Delta', 900), ('Desk Shop', 700), ('Sofa Shop', 700)]

    def test_the_limit_itself_is_large(self, june):
        assert self.large(june, 900) == [('Delta', 900)]
        assert self.large(june, 900.01) == []

    def test_a_category_limit_lists_every_purchase_that_reaches_it(self, june):
        assert self.large(june, {'total': 5000, 'food': 200}) == [
            ('Sushi Bar', 220), ('Whole Foods', 210), ('Whole Foods', 250)]

    @pytest.mark.parametrize('order', [1, -1])
    def test_the_most_specific_limit_wins(self, june, order):
        limits = {'total': 600, 'Food': 200, 'Food/Restaurant': 300, 'tag:business': 800, 'Travel': False}
        limits = dict(list(limits.items())[::order])
        assert self.large(june, limits) == [('Sofa Shop', 700), ('Whole Foods', 210), ('Whole Foods', 250)]

    def test_without_a_total_other_categories_keep_the_default(self):
        history = [txn(f'2025-{m:02d}-05', 'AMZN', a, merchant='Amazon', category='Shopping')
                   for m, a in {1: 40, 2: 40, 3: 40, 4: 400}.items()]
        assert self.large(history, {'Food': 10}) == [('Amazon', 400)]

    def test_a_multiple_of_the_usual_charge(self):
        history = [txn(f'2025-{m:02d}-05', 'AMZN', a, merchant='Amazon') for m, a in {1: 40, 2: 40, 3: 40, 4: 90}.items()]
        assert self.large(history, None) == []
        assert self.large(history, {'times': 2, 'amount': 50}) == [('Amazon', 90)]
        assert self.large(history, {'Food': {'times': 2, 'amount': 50}}) == [('Amazon', 90)]
        assert self.large(history, {'times': 2}) == []  # the default of at least 100 stays

    def test_the_text_names_the_limit(self, june):
        report = self.report(june, large_charge={'Food': 230})
        detail, = [a.detail for a in report['anomalies'] if a.kind == LARGE_TRANSACTION]
        assert detail == '250.00 on 06/05. Your limit for Food is 230.00.'

    def test_refunds_and_income_are_never_large(self):
        rows = [txn('2025-05-05', 'X', 10), txn('2025-06-05', 'STORE', -900),
                txn('2025-06-06', 'PAY', -5000, category='Income', tags=['income']),
                txn('2025-06-07', 'MOVE', 5000, category='Transfers', tags=['transfer'])]
        assert self.large(rows, 100) == []

    def test_price_increase_limits(self):
        rows = [txn(f'2025-{m:02d}-05', 'NFLX', 11 if m == 4 else 10, merchant='Netflix') for m in range(1, 5)]
        assert self.found(rows) == []
        assert self.found(rows, price_increase={'percent': 10, 'amount': 1}) == [(PRICE_INCREASE, 'Netflix', 11)]
        assert self.found(rows, price_increase={'percent': 11, 'amount': 1}) == []
        assert self.found(rows, price_increase={'percent': 10, 'amount': 1.5}) == []

    def test_spike_new_and_missing_limits(self):
        rows = [txn(f'2025-{m:02d}-05', 'WF', 100 if m < 4 else 130, merchant='Whole Foods') for m in range(1, 5)]
        assert self.found(rows, price_increase=False) == []
        assert self.found(rows, price_increase=False, category_spike={'times': 1.3, 'amount': 30}) == [(CATEGORY_SPIKE, 'Food', 130)]

        rows = [txn('2025-01-05', 'A', 10), txn('2025-02-05', 'B', 40)]
        assert self.found(rows) == [(NEW_MERCHANT, 'B', 40)]
        assert self.found(rows, new_merchant=50) == []

        rows = [txn(f'2025-{m:02d}-10', 'GYM', 45, merchant='Gym') for m in range(1, 4)]
        rows += [txn(f'2025-{m:02d}-15', 'WF', 5) for m in range(1, 5)]
        assert self.found(rows) == [(MISSING_RECURRING, 'Gym', 0)]
        assert self.found(rows, missing_charge={'days': 6}) == []

    @pytest.mark.parametrize('check,kind', [('new_merchant', NEW_MERCHANT), ('large_charge', LARGE_TRANSACTION)])
    def test_turning_one_check_off(self, june, check, kind):
        limit = {'large_charge': 500}
        assert kind in {k for k, _, _ in self.found(june, **limit)}
        rest = {k for k, _, _ in self.found(june, **{**limit, check: False})}
        assert kind not in rest and rest

    def test_turning_the_list_off_keeps_the_month_check_for_budgets(self):
        stats = stats_for([txn('2025-03-05', 'WF', 50), txn('2025-04-20', 'WF', 500)])
        report = detect_anomalies(stats, parse_worth_a_look({'worth_a_look': False}), today=date(2025, 4, 20))
        assert (report['enabled'], report['latest_month_complete']) == (False, False)

    @pytest.mark.parametrize('name,hidden', [
        ('whole foods', {'Whole Foods'}), ('Food', {'Whole Foods', 'Sushi Bar'}),
        ('Food/Restaurant', {'Sushi Bar'}), ('tag:business', {'Desk Shop'}),
        ('Food / Restaurant', {'Sushi Bar'}), ('tag: Business', {'Desk Shop'})])
    def test_ignore(self, june, name, hidden):
        everyone = {s for _, s, _ in self.found(june, large_charge=200)}
        assert everyone - {s for _, s, _ in self.found(june, large_charge=200, ignore=[name])} >= hidden
        assert {s for _, s, _ in self.found(june, large_charge=200, ignore=[name])} == everyone - hidden

    def test_ignoring_a_category_hides_its_spike_only(self):
        rows = [txn(f'2025-{m:02d}-05', c, 100 if m < 4 else 400, category=c, merchant=c + ' shop')
                for m in range(1, 5) for c in ('Food', 'Fun')]
        assert (CATEGORY_SPIKE, 'Food', 400) in self.found(rows)
        assert {s for _, s, _ in self.found(rows, ignore=['Food'])} == {'Fun', 'Fun shop'}

    def test_ignoring_a_category_does_not_make_a_known_shop_new(self):
        rows = [txn('2025-01-05', 'AMZN', 40, merchant='Amazon', category='Shopping'),
                txn('2025-02-05', 'AMZN BOOK', 40, merchant='Amazon', category='Books')]
        assert self.found(rows, ignore=['Shopping']) == []

    def test_ignored_spending_does_not_cause_a_category_spike(self):
        def rows(latest_tags):
            return [txn(f'2025-{m:02d}-05', 'WF', 100 if m < 4 else 400, merchant='Whole Foods',
                        tags=['business'] if m < 4 else latest_tags) for m in range(1, 5)] + [
                    txn(f'2025-{m:02d}-06', 'SUSHI', 50, merchant='Sushi', subcategory='Restaurant')
                    for m in range(1, 5)]
        off = {'price_increase': False, 'large_charge': False}
        assert self.found(rows(['business']), **off) == [(CATEGORY_SPIKE, 'Food', 450)]
        for name in ('tag:business', 'Whole Foods', 'Food/Grocery'):
            assert self.found(rows(['business']), **off, ignore=[name]) == []

        report = self.report(rows([]), **off, ignore=['Sushi'])
        spike, = report['anomalies']
        assert spike.amount == 400 and spike.detail.endswith('Leaves out what you ignore.')

    def test_a_fixed_limit_works_with_one_month_of_data(self):
        rows = [txn('2025-06-05', 'DELTA', 900, merchant='Delta'), txn('2025-06-06', 'WF', 20, merchant='Whole Foods')]
        assert self.found(rows, large_charge=500) == [(LARGE_TRANSACTION, 'Delta', 900)]
        assert self.found(rows, large_charge={'Food': 500}) == [(LARGE_TRANSACTION, 'Delta', 900)]

    def test_comparisons_still_need_two_months(self):
        rows = [txn(f'2025-06-{d:02d}', 'WF', a, merchant='Whole Foods') for d, a in ((1, 20), (2, 20), (3, 20), (4, 900))]
        assert self.report(rows)['reason'] == 'not_enough_history'
        assert self.found(rows, large_charge={'total': {'times': 3}, 'Travel': 500}) == []

    def test_misspelled_names_are_reported(self, june):
        report = self.report(june, large_charge={'Fod': 200, 'Travel': 5}, ignore=['Sushi Barr', 'Delta'])
        assert [(p['setting'], p['name'], p['suggestions'][0]) for p in report['problems']] == [
            ('large_charge', 'Fod', 'Food'), ('ignore', 'Sushi Barr', 'Sushi Bar')]

    @pytest.mark.parametrize('block,message', [
        ('sometimes', "or false to turn it off"),
        ({'large_charges': 5}, "Did you mean 'large_charge'?"),
        ({'large_charge': '$500'}, "'large_charge' must be a number, got: '$500'"),
        ({'large_charge': {'Food': 'lots'}}, "'large_charge.Food' must be a number"),
        ({'large_charge': {'Food': -5}}, 'must be 0 or more'),
        ({'large_charge': {'Food': float('nan')}}, 'must be a number'),
        ({'large_charge': {'Food': {'times': 0.5}}}, "'large_charge.Food.times' must be 1 or more"),
        ({'large_charge': {'tag:': 5}}, 'missing a tag name'),
        ({'large_charge': {'total': 5, 'times': 2}}, 'Keep only one'),
        ({'price_increase': 10}, 'percent: 10'),
        ({'price_increase': {'percnt': 10}}, "Did you mean 'percent'?"),
        ({'ignore': [{'a': 1}]}, 'ignore: ['),
        ({'max_findings': 0}, 'must be 1 or more'),
    ])
    def test_mistakes_get_a_clear_error(self, block, message):
        with pytest.raises(WorthALookConfigError) as e:
            parse_worth_a_look({'worth_a_look': block})
        assert message in str(e.value)

    @pytest.mark.parametrize('config', [{}, {'worth_a_look': None}, {'worth_a_look': True},
                                        {'worth_a_look': {'large_charge': None, 'ignore': None}}])
    def test_empty_settings_are_the_defaults(self, config):
        assert parse_worth_a_look(config) == WorthALook()

    def test_the_documented_example_is_valid_and_shows_the_defaults(self):
        import yaml
        text = open(os.path.join(REPO_ROOT, 'config/settings.yaml.example'), encoding='utf-8').read()
        block = text[text.index('# worth_a_look:\n'):].split('\n\n')[0]
        settings = parse_worth_a_look(yaml.safe_load('\n'.join(line[2:] for line in block.splitlines())))
        assert settings.large_rule('Food', '', []).amount == 200
        for check in ('price_increase', 'category_spike', 'new_merchant', 'missing_charge', 'max_findings'):
            assert getattr(settings, check) == getattr(WorthALook(), check)

    def test_from_the_command_line(self, tmp_path):
        config = str(_write_budget_project(tmp_path, """worth_a_look:
  large_charge:
    Food: 500
    Fod: 5
    Whole Foods: 5
"""))
        result = run_tally('up', '--format', 'json', '--config', config)
        items = json.loads(result.stdout)['anomalies']['items']
        assert ('large_transaction', 600) in [(i['kind'], i['amount']) for i in items]
        assert "Warning: 'Fod' in worth_a_look.large_charge matched no transactions. Did you mean: Food?" in result.stderr
        assert "'Whole Foods' in worth_a_look.large_charge is a merchant. Use total, a category" in result.stderr
        diag = run_tally('diag', '--config', config).stdout
        assert 'Food: 500' in diag and 'total: times 3, amount 100' in diag

    def test_first_import_and_ignored_tag_from_the_command_line(self, tmp_path):
        (tmp_path / 'config').mkdir()
        (tmp_path / 'config/merchants.rules').write_text(
            '[Delta]\nmatch: contains("DELTA")\ncategory: Travel\ntags: business\n')
        settings = tmp_path / 'config/settings.yaml'
        settings.write_text("""data_sources:
  - name: Card
    file: card.csv
    format: "{date:%Y-%m-%d},{description},{amount}"
merchants_file: config/merchants.rules
worth_a_look:
  large_charge: 500
""")

        def items(rows):
            (tmp_path / 'card.csv').write_text('Date,Description,Amount\n' + '\n'.join(rows) + '\n')
            result = run_tally('up', '--format', 'json', '--config', str(tmp_path / 'config'))
            return [(i['kind'], i['subject']) for i in json.loads(result.stdout)['anomalies']['items']]

        assert items(['2025-06-08,DELTA,900']) == [('large_transaction', 'Delta')]

        year = [f'2025-{m:02d}-08,DELTA,{100 if m < 6 else 400}' for m in range(1, 7)]
        assert ('category_spike', 'Travel') in items(year)
        settings.write_text(settings.read_text() + "  ignore: ['tag:business']\n")
        assert items(year) == []

    def test_a_mistake_stops_tally_up(self, tmp_path):
        config = str(_write_budget_project(tmp_path, 'worth_a_look:\n  large_charge: lots\n'))
        result = run_tally('up', '--summary', '--config', config)
        assert result.returncode == 1
        assert "Invalid 'worth_a_look'" in result.stderr and 'tally diag' in result.stderr
        assert "must be a number, got: 'lots'" in run_tally('diag', '--config', config).stdout


class TestDuplicateCounting:

    def test_two_real_purchases_in_two_exports_are_two_extras(self):
        report = build_duplicate_report([
            txn('2025-01-05', 'COFFEE', 5, source_file=f) for f in ('a.csv', 'a.csv', 'b.csv', 'b.csv')])
        assert (report['cross_file_impact'], report['total_count']) == (10, 2)

    def test_other_alphabets_are_compared_too(self):
        assert find_duplicates([
            txn('2025-01-05', 'Кофейня', 5, source_file='a.csv'),
            txn('2025-01-05', 'Аптека', 5, source_file='b.csv')]) == []


class TestReviewEndToEnd:
    """Two years of card data with every case above in one budget."""

    @pytest.fixture(scope='class')
    def config(self, tmp_path_factory):
        root = tmp_path_factory.mktemp('review')
        (root / 'config').mkdir()
        (root / 'data').mkdir()
        rows = []
        for year in (2024, 2025):
            for m in range(1, 13):
                rows += [f'{year}-{m:02d}-03,DELTA AIR,400.00', f'{year}-{m:02d}-08,AMZN PENS,10.00',
                         f'{year}-{m:02d}-09,AMZN TOYS,300.00',
                         f"{year}-{m:02d}-12,NETFLIX,{'22.99' if (year, m) == (2025, 12) else '15.49'}"]
        rows.append('2024-02-10,AMZN TV,2500.00')
        (root / 'data/card.csv').write_text('Date,Description,Amount\n' + '\n'.join(rows) + '\n')
        (root / 'config/settings.yaml').write_text('''title: Review
data_sources:
  - name: Card
    file: data/card.csv
    format: "{date:%Y-%m-%d},{description},{amount}"
merchants_file: config/merchants.rules
currency_format: "€{amount}"
budgets:
  tag:business: 20
  Travel:
    amount: 6000
    period: yearly
''', encoding='utf-8')
        (root / 'config/merchants.rules').write_text('''[Delta]
match: contains("DELTA")
category: Travel

[Amazon]
match: contains("AMZN")
category: Shopping

[Pens]
match: contains("PENS")
tags: business

[Netflix]
match: contains("NETFLIX")
category: Subscriptions
''')
        return root / 'config'

    def test_json(self, config):
        data = json.loads(run_tally('up', '--format', 'json', '--config', str(config)).stdout)
        actual = {t['key']: (t['actual'], t['variance'], t['status']) for t in data['budgets']['targets']}
        assert actual == {'Travel': (4800, -1200, 'under'), 'tag:business': (10, -10, 'under')}
        assert [(a['kind'], a['subject']) for a in data['anomalies']['items']] == [('price_increase', 'Netflix')]

    @pytest.mark.parametrize('style', ['summary', 'markdown'])
    def test_text(self, config, style):
        out = run_tally('up', '--format', style, '--config', str(config)).stdout
        for text in ('€4,800.00', '-€1,200.00', 'Netflix went up 48%', '€22.99 versus a usual €15.49'):
            assert text in out
        assert 'large' not in out
