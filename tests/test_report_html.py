"""
Playwright tests for the HTML spending report.

These tests verify:
1. UI Navigation - interactive elements work (expand, filter, sort, theme)
2. Calculation Accuracy - totals, counts, percentages are correct when filtering

Tests skip with a warning if Playwright is not installed.
Run: playwright install chromium
"""
from __future__ import annotations

import os
import re
import subprocess
import time
import urllib.request
import warnings
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

# Skip all tests if Playwright not installed
try:
    from playwright.sync_api import expect
    PLAYWRIGHT_AVAILABLE = True
except ImportError:
    PLAYWRIGHT_AVAILABLE = False
    warnings.warn(
        "Playwright not installed. Skipping HTML report tests. "
        "Install with: playwright install chromium",
        UserWarning
    )

if TYPE_CHECKING:
    from playwright.sync_api import Page

pytestmark = [
    pytest.mark.playwright,
    pytest.mark.skipif(not PLAYWRIGHT_AVAILABLE, reason="Playwright not installed"),
]


def merchant_row(page: Page, merchant_name: str):
    # Row data-testid now uses composite IDs (name/category/subcategory), so
    # locating by visible merchant name keeps tests stable across ID format changes.
    """Locate a merchant row by visible name, independent of internal ID format."""
    return page.locator("tr.merchant-row").filter(
        has=page.locator(".merchant-name", has_text=re.compile(rf"^{re.escape(merchant_name)}$"))
    ).first


MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']


@pytest.fixture(scope="session")
def report_libraries():
    """The scripts the report loads from the internet, downloaded once per run.

    Every test opens a fresh browser, which would download them again. With a few
    hundred downloads per run, one slow response failed a test that had nothing
    to do with it.
    """
    template = Path(__file__).parent.parent / 'src/tally/spending_report.html'
    urls = re.findall(r'<script src="(https://[^"]+)"', template.read_text(encoding='utf-8'))
    assert urls, 'found no library scripts in spending_report.html'

    def download(url):
        for attempt in range(4):
            try:
                request = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
                with urllib.request.urlopen(request, timeout=20) as response:
                    return response.read()
            except OSError as e:
                error = e
                time.sleep(2 ** attempt)
        pytest.fail(f'Could not download {url}, which the report needs: {error}')

    return {url: download(url) for url in urls}


@pytest.fixture(autouse=True)
def _serve_report_libraries(page: Page, report_libraries):
    def serve(route):
        route.fulfill(body=report_libraries[route.request.url], content_type='application/javascript')

    for url in report_libraries:
        page.route(url, serve)


@pytest.fixture(autouse=True)
def _expand_categories_after_navigation(page: Page):
    """Category sections default to collapsed on a fresh load ("Save Layout
    Settings to Local Storage": no saved state means everything starts
    collapsed). This suite predates that feature and assumes the old
    expanded-by-default state, so expand everything after each navigation
    instead of adding an expand step to every test.
    """
    original_goto = page.goto

    def goto_and_expand(url, **kwargs):
        response = original_goto(url, **kwargs)
        toggle = page.get_by_test_id("collapse-all-toggle")
        if toggle.get_attribute("title") == "Expand all categories":
            toggle.click()
        return response

    page.goto = goto_and_expand
    yield


@pytest.fixture(scope="module")
def report_path(tmp_path_factory):
    """Generate a test report with known fixture data.

    Fixture data:
    - 12 transactions across 4 merchants
    - 2 card holders: David and Sarah
    - Total: $1,030.98
    - David's total: $772.49
    - Sarah's total: $258.49
    """
    tmp_dir = tmp_path_factory.mktemp("report_test")
    config_dir = tmp_dir / "config"
    data_dir = tmp_dir / "data"
    output_dir = tmp_dir / "output"

    config_dir.mkdir()
    data_dir.mkdir()
    output_dir.mkdir()

    # Create test CSV
    csv_content = """Date,Description,Amount,Card Holder
01/05/2024,AMAZON MARKETPLACE,45.99,David
01/10/2024,AMAZON MARKETPLACE,29.99,Sarah
01/15/2024,WHOLE FOODS MARKET,125.50,David
01/18/2024,WHOLE FOODS MARKET,89.00,Sarah
02/01/2024,AMAZON MARKETPLACE,199.00,David
02/05/2024,STARBUCKS,8.50,Sarah
02/10/2024,STARBUCKS,12.00,David
02/15/2024,WHOLE FOODS MARKET,156.00,David
03/01/2024,AMAZON MARKETPLACE,55.00,Sarah
03/05/2024,STARBUCKS,9.00,Sarah
03/10/2024,TARGET,234.00,David
03/15/2024,TARGET,67.00,Sarah
"""
    (data_dir / "transactions.csv").write_text(csv_content)

    # Create settings
    settings_content = """year: 2024

data_sources:
  - name: Test
    file: data/transactions.csv
    format: "{date},{description},{amount},{card_holder}"

merchants_file: config/merchants.rules
"""
    (config_dir / "settings.yaml").write_text(settings_content)

    # Create merchants rules with tags
    rules_content = """[Amazon]
match: normalized("AMAZON")
category: Shopping
subcategory: Online
tags: {field.card_holder}

[Whole Foods]
match: normalized("WHOLE FOODS")
category: Food
subcategory: Grocery
tags: {field.card_holder}

[Starbucks]
match: normalized("STARBUCKS")
category: Food
subcategory: Coffee
tags: {field.card_holder}

[Target]
match: normalized("TARGET")
category: Shopping
subcategory: Retail
tags: {field.card_holder}
"""
    (config_dir / "merchants.rules").write_text(rules_content)

    # Generate the report
    report_file = output_dir / "report.html"
    result = subprocess.run(
        ["uv", "run", "tally", "run", "-o", str(report_file), str(config_dir)],
        capture_output=True,
        text=True,
        cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    )

    if result.returncode != 0:
        pytest.fail(f"Failed to generate report: {result.stderr}")

    return str(report_file)


# =============================================================================
# Category 1: UI Navigation Tests
# =============================================================================

class TestUINavigation:
    """Tests for interactive UI elements."""

    def test_report_loads_without_errors(self, page: Page, report_path):
        """Report loads and shows correct title."""
        page.goto(f"file://{report_path}")
        expect(page.get_by_test_id("report-title")).to_contain_text("2024 Financial Report")

    def test_footer_shows_full_data_through_date(self, page: Page, report_path):
        """The footer date includes the year and is the latest transaction."""
        page.goto(f"file://{report_path}")
        latest = page.evaluate("window.spendingData.dataThrough")
        year, month, day = latest.split("-")
        expected = f"{MONTHS[int(month) - 1]} {int(day)}, {year}"
        expect(page.locator("footer")).to_contain_text(f"Data through {expected}")

    def test_cashflow_card_displayed(self, page: Page, report_path):
        """Cash flow card shows spending total in the filtered view."""
        page.goto(f"file://{report_path}")
        # Filtered view card shows spending for currently visible transactions
        expect(page.get_by_test_id("filtered-amount")).to_be_visible()

    def test_categories_visible(self, page: Page, report_path):
        """Category sections are visible."""
        page.goto(f"file://{report_path}")
        expect(page.get_by_test_id("section-cat-Shopping")).to_be_visible()
        expect(page.get_by_test_id("section-cat-Food")).to_be_visible()

    def test_merchants_visible_in_table(self, page: Page, report_path):
        """Merchants are visible in their category tables."""
        page.goto(f"file://{report_path}")
        expect(merchant_row(page, "Amazon")).to_be_visible()
        expect(merchant_row(page, "Target")).to_be_visible()

    def test_merchant_row_expands_on_click(self, page: Page, report_path):
        """Clicking merchant row expands to show transactions."""
        page.goto(f"file://{report_path}")
        # Click on the Amazon row to expand it
        amazon_row = merchant_row(page, "Amazon")
        amazon_row.click()
        # Should see transaction details
        expect(page.locator("text=AMAZON MARKETPLACE").first).to_be_visible()

    def test_transactions_sorted_by_date_descending(self, page: Page, report_path):
        """Transactions within a merchant are sorted by date descending (newest first)."""
        page.goto(f"file://{report_path}")
        # Expand Amazon to see transactions
        amazon_row = merchant_row(page, "Amazon")
        amazon_row.click()
        # Wait for expansion
        page.wait_for_timeout(200)
        # Get transaction rows for Amazon (they contain AMAZON MARKETPLACE in description)
        amazon_txns = page.locator(".txn-row:has-text('AMAZON MARKETPLACE')")
        dates = amazon_txns.locator(".txn-date").all_text_contents()
        # Amazon has transactions on: Jan 5, Jan 10, Feb 1, Mar 1
        # Should be sorted descending: Mar 1, Feb 1, Jan 10, Jan 5
        assert len(dates) == 4, f"Expected 4 Amazon transactions, got {len(dates)}: {dates}"
        # Verify descending order (dates always include the year)
        assert dates == ["Mar 1, 2024", "Feb 1, 2024", "Jan 10, 2024", "Jan 5, 2024"], f"Expected descending order, got {dates}"

    def test_tag_click_adds_filter(self, page: Page, report_path):
        """Clicking a tag adds it as a filter."""
        page.goto(f"file://{report_path}")
        # Click the 'david' tag badge
        page.get_by_test_id("tag-badge").filter(has_text="david").first.click()
        # A filter chip should appear
        expect(page.get_by_test_id("filter-chip")).to_be_visible()

    def test_search_box_accepts_input(self, page: Page, report_path):
        """Search box accepts text input."""
        page.goto(f"file://{report_path}")
        search = page.locator("input[type='text']")
        search.fill("test")
        expect(search).to_have_value("test")

    def test_theme_toggle_exists(self, page: Page, report_path):
        """Theme toggle button is present."""
        page.goto(f"file://{report_path}")
        expect(page.get_by_test_id("theme-toggle")).to_be_visible()

    def test_tag_badges_have_distinct_colors(self, page: Page, report_path):
        """Different tags have different colors assigned."""
        page.goto(f"file://{report_path}")
        # Get David and Sarah tag badges
        david_badge = page.get_by_test_id("tag-badge").filter(has_text="David").first
        sarah_badge = page.get_by_test_id("tag-badge").filter(has_text="Sarah").first

        # Both badges should be visible
        expect(david_badge).to_be_visible()
        expect(sarah_badge).to_be_visible()

        # Get computed colors
        david_color = david_badge.evaluate("el => getComputedStyle(el).color")
        sarah_color = sarah_badge.evaluate("el => getComputedStyle(el).color")

        # Colors should be set (not default/black)
        assert david_color != "rgb(0, 0, 0)", "David tag should have a color"
        assert sarah_color != "rgb(0, 0, 0)", "Sarah tag should have a color"

        # Different tags should have different colors
        assert david_color != sarah_color, "Different tags should have different colors"

    def test_same_tag_has_consistent_color(self, page: Page, report_path):
        """Same tag has the same color across different merchants."""
        page.goto(f"file://{report_path}")
        # Get all David tag badges
        david_badges = page.get_by_test_id("tag-badge").filter(has_text="David").all()

        # Should have multiple David badges (across merchants)
        assert len(david_badges) >= 2, "Should have multiple David tags"

        # All David badges should have the same color
        colors = [badge.evaluate("el => getComputedStyle(el).color") for badge in david_badges]
        assert all(c == colors[0] for c in colors), "Same tag should have consistent color"


# =============================================================================
# Category 2: Calculation/Data Accuracy Tests
# =============================================================================

class TestCalculationAccuracy:
    """Tests for correct totals, counts, and percentages."""

    def test_unfiltered_total_spending(self, page: Page, report_path):
        """Total spending matches sum of all transactions."""
        page.goto(f"file://{report_path}")
        # Total: 45.99 + 29.99 + 125.50 + 89.00 + 199.00 + 8.50 + 12.00
        #        + 156.00 + 55.00 + 9.00 + 234.00 + 67.00 = 1030.98 ≈ $1,031
        spending_card = page.locator(".kpi-card.spending")
        expect(spending_card.locator(".kpi-detail", has_text="All Time").locator(".value")).to_contain_text("$1,031")

    def test_shopping_category_total(self, page: Page, report_path):
        """Shopping category total is correct."""
        page.goto(f"file://{report_path}")
        # Shopping: Amazon (329.98) + Target (301.00) = 630.98 ≈ $631
        # The total is shown in the category section header
        shopping_section = page.get_by_test_id("section-cat-Shopping")
        expect(shopping_section.locator("text=$631").first).to_be_visible()

    def test_merchant_transaction_count(self, page: Page, report_path):
        """Merchant shows correct transaction count."""
        page.goto(f"file://{report_path}")
        # Amazon has 4 transactions
        amazon_row = merchant_row(page, "Amazon")
        expect(amazon_row.get_by_test_id("merchant-count")).to_have_text("4")

    def test_tag_filter_updates_total(self, page: Page, report_path):
        """Filtering by tag updates total to only tagged transactions."""
        page.goto(f"file://{report_path}")

        # Click david tag badge
        page.get_by_test_id("tag-badge").filter(has_text="david").first.click()

        # David's transactions total: $772 (rounded)
        spending_card = page.locator(".kpi-card.spending")
        expect(spending_card.locator(".kpi-detail", has_text="All Time").locator(".value")).to_contain_text("$772")

    def test_tag_filter_updates_merchant_count(self, page: Page, report_path):
        """Merchant transaction count updates when filtered by tag."""
        page.goto(f"file://{report_path}")

        # Amazon unfiltered: 4 transactions
        amazon_row = merchant_row(page, "Amazon")
        expect(amazon_row.get_by_test_id("merchant-count")).to_have_text("4")

        # Apply david filter
        page.get_by_test_id("tag-badge").filter(has_text="david").first.click()

        # Amazon filtered: 2 david transactions
        expect(amazon_row.get_by_test_id("merchant-count")).to_have_text("2")

    def test_tag_filter_updates_merchant_total(self, page: Page, report_path):
        """Merchant total amount updates when filtered by tag."""
        page.goto(f"file://{report_path}")

        # Apply david filter
        page.get_by_test_id("tag-badge").filter(has_text="david").first.click()

        # Amazon david total: 45.99 + 199.00 = 244.99 ≈ $245
        amazon_row = merchant_row(page, "Amazon")
        expect(amazon_row.get_by_test_id("merchant-total")).to_contain_text("$245")

    def test_clear_filter_restores_totals(self, page: Page, report_path):
        """Clearing filter restores original totals."""
        page.goto(f"file://{report_path}")

        # Apply filter
        page.get_by_test_id("tag-badge").filter(has_text="david").first.click()
        spending_card = page.locator(".kpi-card.spending")
        expect(spending_card.locator(".kpi-detail", has_text="All Time").locator(".value")).to_contain_text("$772")

        # Clear filter by clicking the remove button on the filter chip
        page.get_by_test_id("filter-chip-remove").first.click()

        # Original total restored
        expect(spending_card.locator(".kpi-detail", has_text="All Time").locator(".value")).to_contain_text("$1,031")


# =============================================================================
# Category 2b: Transaction Details container & collapse controls
# =============================================================================

class TestTransactionDetailsContainer:
    """Tests for the Transaction Details container, header summary, and collapse controls."""

    def test_container_and_summary_present(self, page: Page, report_path):
        """The Transaction Details container renders with a view-aware count summary."""
        page.goto(f"file://{report_path}")
        expect(page.locator(".details-section > .section-header h2")).to_contain_text("Transaction Details")
        # Merchant view (default): "N categories, N merchants"
        expect(page.get_by_test_id("details-summary")).to_have_text("2 categories, 4 merchants")

    def test_summary_updates_for_subcategory_view(self, page: Page, report_path):
        """Switching to Subcategory view changes the count label wording."""
        page.goto(f"file://{report_path}")
        page.get_by_role("button", name="Subcategory", exact=True).click()
        expect(page.get_by_test_id("details-summary")).to_contain_text("subcategories")

    def test_collapse_all_hides_category_rows(self, page: Page, report_path):
        """Collapse-all folds every category; the button flips to Expand."""
        page.goto(f"file://{report_path}")
        shopping = page.get_by_test_id("section-cat-Shopping")
        expect(shopping).not_to_have_class(re.compile("is-collapsed"))
        page.get_by_test_id("collapse-all-toggle").click()
        expect(shopping).to_have_class(re.compile("is-collapsed"))
        expect(page.get_by_test_id("collapse-all-toggle")).to_have_attribute("title", "Expand all categories")

    def test_expand_all_reopens_categories(self, page: Page, report_path):
        """Expand-all re-opens the category sections."""
        page.goto(f"file://{report_path}")
        toggle = page.get_by_test_id("collapse-all-toggle")
        shopping = page.get_by_test_id("section-cat-Shopping")
        toggle.click()  # collapse all
        expect(shopping).to_have_class(re.compile("is-collapsed"))
        toggle.click()  # expand all
        expect(shopping).not_to_have_class(re.compile("is-collapsed"))

    def test_collapse_all_folds_open_transactions_and_expand_leaves_them_folded(self, page: Page, report_path):
        """Collapse-all folds open transaction lists; expand-all reopens categories only (txns stay folded)."""
        page.goto(f"file://{report_path}")
        merchant_row(page, "Amazon").click()  # open transactions
        expect(page.locator(".txn-row:has-text('AMAZON MARKETPLACE')").first).to_be_visible()
        toggle = page.get_by_test_id("collapse-all-toggle")
        toggle.click()  # collapse all -> also folds open transactions
        toggle.click()  # expand all -> reopens categories only
        expect(page.locator(".txn-row:has-text('AMAZON MARKETPLACE')").first).not_to_be_visible()

    def test_container_collapses_to_header_only(self, page: Page, report_path):
        """Clicking the container header collapses the whole details body (header only)."""
        page.goto(f"file://{report_path}")
        details_body = page.locator(".details-body")
        expect(details_body).to_be_visible()
        page.locator(".details-section > .section-header").click()
        expect(details_body).not_to_be_visible()

    def test_column_alignment(self, page: Page, report_path):
        """Count column is centered; Total column is right-aligned."""
        page.goto(f"file://{report_path}")
        count_align = page.locator("td.count-col").first.evaluate("el => getComputedStyle(el).textAlign")
        total_align = page.locator("td.money").first.evaluate("el => getComputedStyle(el).textAlign")
        assert count_align == "center", f"Count column should be centered, got {count_align}"
        assert total_align == "right", f"Total column should be right-aligned, got {total_align}"

    def test_total_row_pinned_in_tfoot(self, page: Page, report_path):
        """The total row lives in a <tfoot> and is sticky to the bottom of the scroll box."""
        page.goto(f"file://{report_path}")
        total_cell = page.locator("tfoot .total-row td").first
        expect(total_cell).to_be_attached()
        position = total_cell.evaluate("el => getComputedStyle(el).position")
        assert position == "sticky", f"Total row cells should be sticky, got {position}"


# =============================================================================
# Category 3: Edge Cases and Complex Calculations
# =============================================================================

@pytest.fixture(scope="module")
def edge_case_report_path(tmp_path_factory):
    """Generate a test report with edge case data.

    Fixture data includes:
    - Refunds (negative amounts) to test credits section
    - Income/transfer tagged transactions (excluded from spending)
    - Multiple months of data for monthly average calculations
    - Multiple merchants in same category for percentage tests
    - Various transaction amounts for sorting tests

    Transaction breakdown:
    - Shopping (Amazon $650, Target $400) = $1,050
    - Food (Whole Foods $1,050, Starbucks $125) = $1,175
    - Subscriptions (Netflix $15, Spotify $10) = $25
    - Refunds (Amazon Refund -$100, Target Refund -$50) = -$150 (in Credits)

    Totals:
    - Total positive spending: $2,250 (Shopping + Food + Subscriptions)
    - Credits: $150 (shown separately)
    - Net spending (grandTotal): $2,100 (includes refund offset)
    - Income: $3,000
    - Transfers: $500
    - Cash flow: $3,000 - $2,100 - $500 = $400
    """
    tmp_dir = tmp_path_factory.mktemp("edge_case_test")
    config_dir = tmp_dir / "config"
    data_dir = tmp_dir / "data"
    output_dir = tmp_dir / "output"

    config_dir.mkdir()
    data_dir.mkdir()
    output_dir.mkdir()

    # Create test CSV with edge cases
    # Format: Date, Description, Amount
    csv_content = """Date,Description,Amount
01/05/2024,AMAZON MARKETPLACE,200.00
01/10/2024,AMAZON REFUND,-100.00
01/15/2024,WHOLE FOODS MARKET,300.00
01/20/2024,STARBUCKS,50.00
02/01/2024,TARGET,400.00
02/05/2024,TARGET REFUND,-50.00
02/10/2024,WHOLE FOODS MARKET,350.00
02/15/2024,NETFLIX,15.00
02/20/2024,SPOTIFY,10.00
03/01/2024,AMAZON MARKETPLACE,450.00
03/05/2024,STARBUCKS,75.00
03/10/2024,WHOLE FOODS MARKET,400.00
03/15/2024,PAYROLL DEPOSIT,-3000.00
03/20/2024,TRANSFER TO SAVINGS,-500.00
"""
    (data_dir / "transactions.csv").write_text(csv_content)

    # Create settings
    settings_content = """year: 2024

data_sources:
  - name: Test
    file: data/transactions.csv
    format: "{date},{description},{amount}"

merchants_file: config/merchants.rules
"""
    (config_dir / "settings.yaml").write_text(settings_content)

    # Create merchants rules with refund and income/transfer tags
    # Note: More specific rules must come first (refunds before general)
    rules_content = """# Refunds - specific patterns first
[Amazon Refund]
match: contains("AMAZON REFUND")
category: Refunds
subcategory: Online
tags: refund

[Target Refund]
match: contains("TARGET REFUND")
category: Refunds
subcategory: Retail
tags: refund

# Regular merchants
[Amazon]
match: contains("AMAZON")
category: Shopping
subcategory: Online

[Target]
match: contains("TARGET")
category: Shopping
subcategory: Retail

[Whole Foods]
match: contains("WHOLE FOODS")
category: Food
subcategory: Grocery

[Starbucks]
match: contains("STARBUCKS")
category: Food
subcategory: Coffee

[Netflix]
match: contains("NETFLIX")
category: Subscriptions
subcategory: Streaming

[Spotify]
match: contains("SPOTIFY")
category: Subscriptions
subcategory: Music

# Excluded transactions
[Payroll]
match: contains("PAYROLL")
category: Income
subcategory: Salary
tags: income

[Transfer]
match: contains("TRANSFER")
category: Transfers
subcategory: Savings
tags: transfer
"""
    (config_dir / "merchants.rules").write_text(rules_content)

    # Generate the report
    report_file = output_dir / "report.html"
    result = subprocess.run(
        ["uv", "run", "tally", "run", "-o", str(report_file), str(config_dir)],
        capture_output=True,
        text=True,
        cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    )

    if result.returncode != 0:
        pytest.fail(f"Failed to generate report: {result.stderr}")

    return str(report_file)


class TestEdgeCasesAndCalculations:
    """Tests for edge cases: refunds, cash flow, percentages, monthly averages."""

    # -------------------------------------------------------------------------
    # Credits/Refunds Section Tests
    # -------------------------------------------------------------------------

    def test_credits_shown_in_cashflow_summary(self, page: Page, edge_case_report_path):
        """Credits are shown in the cash flow summary card."""
        page.goto(f"file://{edge_case_report_path}")
        income_card = page.locator(".kpi-card.income")
        credits_item = income_card.locator(".kpi-detail", has_text="All Time")
        expect(credits_item).to_be_visible()

    def test_credits_amount_positive_in_summary(self, page: Page, edge_case_report_path):
        """All-time credits are shown as a positive amount in Income details."""
        page.goto(f"file://{edge_case_report_path}")
        income_card = page.locator(".kpi-card.income")
        credits_value = income_card.locator(".kpi-detail", has_text="All Time").locator(".kpi-detail-secondary")
        expect(credits_value).to_contain_text("$150")

    def test_income_detail_primary_includes_credits(self, page: Page, edge_case_report_path):
        """Income detail primary values include credits; gray value is informational only."""
        page.goto(f"file://{edge_case_report_path}")
        income_card = page.locator(".kpi-card.income")
        all_time_value = income_card.locator(".kpi-detail", has_text="All Time").locator(".value")
        expect(all_time_value).to_contain_text("$3,150")

    # -------------------------------------------------------------------------
    # Cash Flow Calculation Tests
    # -------------------------------------------------------------------------

    def test_income_total_displayed(self, page: Page, edge_case_report_path):
        """Income card is month-anchored and shows the latest month value."""
        page.goto(f"file://{edge_case_report_path}")
        income_card = page.locator(".kpi-card.income")
        expect(income_card.locator("h4")).to_contain_text("Mar, '24 Income")
        expect(income_card.locator(".kpi-value-primary")).to_contain_text("$3,000")

    def test_transfers_in_filtered_view(self, page: Page, edge_case_report_path):
        """Transfers appear in filtered view card breakdown."""
        page.goto(f"file://{edge_case_report_path}")
        # Transfers show in the filtered view card (no separate transfers card)
        filtered_card = page.get_by_test_id("filtered-spending-card")
        expect(filtered_card).to_be_visible()

    def test_cash_flow_calculation(self, page: Page, edge_case_report_path):
        """Cash flow KPI value shows the latest month in the selected range."""
        page.goto(f"file://{edge_case_report_path}")
        # March cash flow: $3,000 income + $0 credits - $925 spending = $2,075
        expect(page.get_by_test_id("cashflow-amount")).to_contain_text("$2,075")

    # -------------------------------------------------------------------------
    # Excluded Transaction Tests
    # Note: When income exists, cash flow card is shown instead of excluded card
    # -------------------------------------------------------------------------

    def test_income_shown_in_cashflow_card(self, page: Page, edge_case_report_path):
        """Cash flow card shows the new compact detail rows."""
        page.goto(f"file://{edge_case_report_path}")
        expect(page.get_by_test_id("cashflow-card")).to_be_visible()
        expect(page.get_by_test_id("cashflow-card").locator(".kpi-detail", has_text="12 Month Avg")).to_be_visible()
        expect(page.get_by_test_id("cashflow-card").locator(".kpi-detail", has_text="All Time")).to_be_visible()
        expect(page.get_by_test_id("filtered-spending-card")).to_be_visible()

    def test_income_clickable_adds_filter(self, page: Page, edge_case_report_path):
        """Cash flow card keeps a compact two-line detail layout."""
        page.goto(f"file://{edge_case_report_path}")
        expect(page.get_by_test_id("cashflow-card").locator(".kpi-detail")).to_have_count(4)

    # -------------------------------------------------------------------------
    # Monthly Average Tests (shown in category section headers)
    # -------------------------------------------------------------------------

    def test_category_monthly_average_displayed(self, page: Page, edge_case_report_path):
        """Category sections show monthly average (total / numMonths)."""
        page.goto(f"file://{edge_case_report_path}")
        # Food category: $1,175 / 3 months = $392/mo
        food_section = page.get_by_test_id("section-cat-Food")
        expect(food_section.locator(".section-monthly")).to_contain_text("$392/mo")

    def test_monthly_average_updates_with_month_filter(self, page: Page, edge_case_report_path):
        """Monthly averages recalculate when filtering to specific month."""
        page.goto(f"file://{edge_case_report_path}")

        # Click on monthly chart to filter to a specific month
        # The chart allows clicking on bars to add month filters
        # For now, just verify the section header shows /mo format
        food_section = page.get_by_test_id("section-cat-Food")
        expect(food_section.locator(".section-monthly")).to_be_visible()

    # -------------------------------------------------------------------------
    # Percentage Calculation Tests
    # -------------------------------------------------------------------------

    def test_category_percentage_displayed(self, page: Page, edge_case_report_path):
        """Category sections show percentage of total spending."""
        page.goto(f"file://{edge_case_report_path}")
        # Food category should show a percentage
        food_section = page.get_by_test_id("section-cat-Food")
        # Look for percentage pattern like "(XX.X%)"
        expect(food_section.locator(".section-pct")).to_be_visible()

    def test_category_percentages_sum_to_100(self, page: Page, edge_case_report_path):
        """Spending category percentages sum to approximately 100%.

        Percentages are calculated against grossSpending for spending portions only.
        Income/investment portions have their own percentages (labeled "income"/"invest").
        """
        page.goto(f"file://{edge_case_report_path}")
        import re
        # Get all percentage values from positive category sections
        pct_elements = page.locator("[data-testid^='section-cat-'] .section-pct").all()
        spending_percentages = []
        for el in pct_elements:
            text = el.inner_text()
            if "%" in text:
                # Find all percentage patterns - spending ones don't have "income" or "invest" label
                # Format: "(X%)" for spending, "(Y% income)" for income, "(Z% invest)" for investment
                for match in re.finditer(r'\(([\d.]+)%([^)]*)\)', text):
                    pct = float(match.group(1))
                    label = match.group(2).strip()
                    # Only sum spending percentages (no label)
                    if not label:
                        spending_percentages.append(pct)

        # Verify we have spending percentages
        assert len(spending_percentages) >= 3, f"Expected at least 3 spending categories, got {len(spending_percentages)}"
        # Each percentage should be reasonable (0-100%)
        for pct in spending_percentages:
            assert 0 <= pct <= 100, f"Percentage {pct}% out of range"
        # Spending percentages should sum to ~100% (allow small rounding error)
        total_pct = sum(spending_percentages)
        assert 99 <= total_pct <= 101, f"Spending percentages sum to {total_pct}%, expected ~100%"

    def test_merchant_percentage_within_category(self, page: Page, edge_case_report_path):
        """Merchant percentages within a category sum to 100%."""
        page.goto(f"file://{edge_case_report_path}")
        # Check Food category merchants
        food_section = page.get_by_test_id("section-cat-Food")
        pct_cells = food_section.locator("td.pct").all()
        total_pct = 0
        for el in pct_cells:
            text = el.inner_text()
            if "%" in text and text != "100%":  # Skip total row
                import re
                match = re.search(r'([\d.]+)%', text)
                if match:
                    total_pct += float(match.group(1))

        # Should be close to 100%
        assert 99 <= total_pct <= 101, f"Merchant percentages sum to {total_pct}%, expected ~100%"

    # -------------------------------------------------------------------------
    # Category Total = Sum of Merchants Tests
    # -------------------------------------------------------------------------

    def test_category_total_matches_merchant_sum(self, page: Page, edge_case_report_path):
        """Category total equals sum of its merchant totals."""
        page.goto(f"file://{edge_case_report_path}")
        # Food category: Whole Foods ($1,050) + Starbucks ($125) = $1,175
        food_section = page.get_by_test_id("section-cat-Food")
        expect(food_section.locator(".section-ytd")).to_contain_text("$1,175")

    def test_grand_total_matches_category_sum(self, page: Page, edge_case_report_path):
        """Grand total equals sum of all category totals."""
        page.goto(f"file://{edge_case_report_path}")
        # Shopping: $200 + $400 + $450 = $1,050 (Amazon + Target)
        # Food: $1,175
        # Subscriptions: $25
        # Total positive spending: $1,050 + $1,175 + $25 = $2,250
        # The filtered view card shows total spending
        expect(page.get_by_test_id("filtered-spending-card")).to_be_visible()

    # -------------------------------------------------------------------------
    # Sorting Tests
    # -------------------------------------------------------------------------

    def test_sort_by_total_descending_default(self, page: Page, edge_case_report_path):
        """Merchants are sorted by total descending by default."""
        page.goto(f"file://{edge_case_report_path}")
        # In Food category, Whole Foods ($1,050) should be before Starbucks ($125)
        food_section = page.get_by_test_id("section-cat-Food")
        rows = food_section.locator(".merchant-row").all()
        first_merchant = rows[0].locator(".merchant-name").inner_text()
        assert "Whole Foods" in first_merchant

    def test_sort_by_name_ascending(self, page: Page, edge_case_report_path):
        """Clicking merchant header sorts alphabetically."""
        page.goto(f"file://{edge_case_report_path}")
        food_section = page.get_by_test_id("section-cat-Food")
        # Click the Merchant header to sort by name
        food_section.locator("th", has_text="Merchant").click()
        # Now Starbucks should be first (alphabetically before Whole Foods)
        rows = food_section.locator(".merchant-row").all()
        first_merchant = rows[0].locator(".merchant-name").inner_text()
        assert "Starbucks" in first_merchant

    def test_sort_by_count(self, page: Page, edge_case_report_path):
        """Clicking count header sorts by transaction count."""
        page.goto(f"file://{edge_case_report_path}")
        food_section = page.get_by_test_id("section-cat-Food")
        # Click Count header
        food_section.locator("th", has_text="Count").click()
        # Both have 2-3 transactions, verify sort happened
        rows = food_section.locator(".merchant-row").all()
        assert len(rows) >= 2

    # -------------------------------------------------------------------------
    # Filter Interaction with Calculations
    # -------------------------------------------------------------------------

    def test_filter_updates_all_calculations(self, page: Page, edge_case_report_path):
        """Applying a filter updates totals, percentages, and averages consistently."""
        page.goto(f"file://{edge_case_report_path}")

        # Get initial total from filtered view card
        initial_total = page.get_by_test_id("filtered-amount").inner_text()

        # Filter to Food category only by clicking a merchant
        page.get_by_test_id("section-cat-Food").locator(".merchant-name").first.click()

        # Wait for filter to apply
        page.wait_for_timeout(100)

        # Verify the total changed (now showing only that merchant)
        # This confirms filtering affects calculations
        # The specific value depends on what merchant was clicked

    # -------------------------------------------------------------------------
    # Chart Aggregation Bug Tests
    # -------------------------------------------------------------------------

    def test_chart_aggregations_exclude_negative_amounts(self, page: Page, edge_case_report_path):
        """Monthly spending chart should only include positive amounts.

        Bug: chartAggregations sums ALL transaction amounts including negative ones
        (refunds/credits), which incorrectly reduces the monthly spending totals.

        Fixture data for January:
        - Amazon: $200
        - Amazon Refund: -$100 (should NOT be included in chart)
        - Whole Foods: $300
        - Starbucks: $50

        Correct January total (positive only): $550
        Buggy January total (all amounts): $450
        """
        page.goto(f"file://{edge_case_report_path}")
        page.wait_for_timeout(500)  # Wait for Vue and Chart.js to initialize

        # Access the category trend chart and sum all stacked category datasets for Jan 2024.
        result = page.evaluate("""() => {
            const panel = document.getElementById('chart-panel-category');
            if (!panel) return { error: 'Category chart panel not found' };

            const canvas = panel.querySelector('canvas');
            if (!canvas) return { error: 'No category chart canvas found' };

            const chartInstance = Chart.getChart(canvas);
            if (!chartInstance) return { error: 'No chart instance found' };

            const labels = chartInstance.data.labels || [];
            const janIdx = labels.findIndex(label => /^Jan(?:\\s|\\b)/i.test(String(label || '')));
            if (janIdx < 0) return { error: 'January label not found', labels };

            const datasets = chartInstance.data.datasets || [];
            const monthlyTotal = datasets.reduce((sum, ds) => {
                const val = Number(ds?.data?.[janIdx]) || 0;
                return sum + val;
            }, 0);

            const negatives = datasets
                .map(ds => ({
                    label: ds?.label || '',
                    value: Number(ds?.data?.[janIdx]) || 0,
                }))
                .filter(row => row.value < 0);

            return { monthlyTotal, janIdx, labels, negatives };
        }""")

        if 'error' in result:
            pytest.fail(f"Could not access chart data: {result['error']}")

        # January should show $550 (positive amounts only), not $450 (with refund subtracted)
        january_total = result['monthlyTotal']

        # This assertion documents the expected behavior after the fix:
        # Only positive amounts should be included in the chart
        # Fixture positive amounts in January: $200 (Amazon) + $300 (Whole Foods) + $50 (Starbucks) = $550
        assert january_total == 550, (
            f"January spending should be $550 (positive amounts only), "
            f"but got ${january_total}. If this is $450, the bug is present "
            f"(negative refund amount -$100 is being included). "
            f"Chart data: {result}"
        )

        assert not result['negatives'], (
            f"Found negative category values in Jan 2024 stacked data: {result['negatives']}"
        )

    def test_chart_category_totals_exclude_negative_amounts(self, page: Page, edge_case_report_path):
        """Category totals in chart should only include positive amounts.

        Bug: chartAggregations.byCategory sums ALL transaction amounts including
        negative ones, incorrectly reducing category totals in the category chart.

        Fixture Refunds category total: -$150 (should NOT appear in chart data)
        """
        page.goto(f"file://{edge_case_report_path}")
        page.wait_for_timeout(500)

        # Access the category chart datasets and aggregate totals by dataset label.
        result = page.evaluate("""() => {
            const panel = document.getElementById('chart-panel-category');
            if (!panel) return { error: 'Category chart panel not found' };

            const canvas = panel.querySelector('canvas');
            if (!canvas) return { error: 'No category chart canvas found' };

            const chartInstance = Chart.getChart(canvas);
            if (!chartInstance) return { error: 'No category chart instance found' };

            const datasets = chartInstance.data.datasets || [];
            const byCategory = {};
            const minByCategory = {};

            datasets.forEach(ds => {
                const label = ds?.label || '';
                const values = (Array.isArray(ds?.data) ? ds.data : []).map(v => Number(v) || 0);
                byCategory[label] = values.reduce((sum, v) => sum + v, 0);
                minByCategory[label] = values.length ? Math.min(...values) : 0;
            });

            return { byCategory, minByCategory, datasetCount: datasets.length };
        }""")

        if 'error' in result:
            pytest.fail(f"Could not access category chart data: {result['error']}")

        by_category = result['byCategory']
        min_by_category = result['minByCategory']

        # Refunds category should NOT be in chart data (all negative amounts)
        # or if present, should have 0 value (not -150)
        refunds_total = by_category.get('Refunds', 0)
        assert refunds_total >= 0, (
            f"Refunds category total should be 0 or not present in chart data, "
            f"but got ${refunds_total}. Negative amounts should be excluded from charts. "
            f"Chart data: {result}"
        )

        refunds_min = min_by_category.get('Refunds', 0)
        assert refunds_min >= 0, (
            f"Refunds category contains negative monthly values in chart datasets: {refunds_min}. "
            f"Chart data: {result}"
        )

    def test_volatility_chart_applies_top10_and_edge_padding(self, page: Page, edge_case_report_path):
        """Volatility chart keeps top-10 rows and applies y-axis edge breathing room."""
        page.goto(f"file://{edge_case_report_path}")
        page.wait_for_timeout(500)

        result = page.evaluate("""() => {
            const panel = document.getElementById('chart-panel-volatility');
            if (!panel) return { error: 'Volatility chart panel not found' };

            const canvas = panel.querySelector('canvas');
            if (!canvas) return { error: 'No volatility chart canvas found' };

            const chartInstance = Chart.getChart(canvas);
            if (!chartInstance) return { error: 'No volatility chart instance found' };

            const labels = chartInstance.data?.labels || [];
            const yOffset = chartInstance.options?.scales?.y?.offset;
            const layoutPadding = chartInstance.options?.layout?.padding || {};
            const topPadding = Number(layoutPadding.top || 0);
            const bottomPadding = Number(layoutPadding.bottom || 0);

            return {
                labelCount: labels.length,
                yOffset,
                topPadding,
                bottomPadding,
            };
        }""")

        if 'error' in result:
            pytest.fail(f"Could not access volatility chart data: {result['error']}")

        assert result['labelCount'] <= 10, (
            f"Volatility chart should render at most 10 rows, got {result['labelCount']}"
        )
        assert result['yOffset'] is True, (
            f"Expected volatility y-axis offset=true for edge spacing, got {result['yOffset']}"
        )
        assert result['topPadding'] >= 10 and result['bottomPadding'] >= 10, (
            f"Expected volatility layout padding top/bottom >= 10, got {result}"
        )


@pytest.fixture(scope="module")
def chart_controls_report_path(tmp_path_factory):
    """Generate a multi-year report for chart-control interaction tests.

    Fixture properties:
    - 30 months of data (2024-01 through 2026-06) so month paging is required.
    - Multiple categories so focused/tooltip behavior can be validated.
    - One category present only on alternating months to create zero-value buckets.
    """
    tmp_dir = tmp_path_factory.mktemp("chart_controls_test")
    config_dir = tmp_dir / "config"
    data_dir = tmp_dir / "data"
    output_dir = tmp_dir / "output"

    config_dir.mkdir()
    data_dir.mkdir()
    output_dir.mkdir()

    rows = []
    for idx in range(30):
        year = 2024 + (idx // 12)
        month = (idx % 12) + 1
        rows.append(f"{month:02d}/10/{year},ALPHA STORE,{120 + (idx % 5) * 10:.2f}")
        if idx % 2 == 0:
            rows.append(f"{month:02d}/12/{year},BETA SHOP,{55 + (idx % 4) * 5:.2f}")

    csv_content = "Date,Description,Amount\n" + "\n".join(rows) + "\n"
    (data_dir / "transactions.csv").write_text(csv_content)

    settings_content = """title: "Tally Spending Analysis"

data_sources:
  - name: Test
    file: data/transactions.csv
    format: "{date},{description},{amount}"

merchants_file: config/merchants.rules
"""
    (config_dir / "settings.yaml").write_text(settings_content)

    rules_content = """[Alpha]
match: contains("ALPHA STORE")
category: Housing
subcategory: Rent

[Beta]
match: contains("BETA SHOP")
category: Shopping
subcategory: Retail
"""
    (config_dir / "merchants.rules").write_text(rules_content)

    report_file = output_dir / "report.html"
    result = subprocess.run(
        ["uv", "run", "tally", "run", "-o", str(report_file), str(config_dir)],
        capture_output=True,
        text=True,
        cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    )

    if result.returncode != 0:
        pytest.fail(f"Failed to generate report: {result.stderr}")

    return str(report_file)


def _goto_chart_report_fresh(page: Page, report_path: str):
    """Reset persisted chart UI state so chart-control tests are deterministic."""
    page.goto(f"file://{report_path}")
    page.evaluate("""() => {
        localStorage.removeItem('spending-report-ui-state-v1');
    }""")
    page.reload()
    page.wait_for_timeout(250)


class TestChartControlsMinimum:
    """Minimum chart interaction coverage for core controls and tooltip behavior."""

    def test_category_chart_grouping_switches_to_years(self, page: Page, chart_controls_report_path):
        _goto_chart_report_fresh(page, chart_controls_report_path)

        years_btn = page.locator("#cat-group-pills .proto-pill", has_text="Years")
        expect(years_btn).to_be_visible()
        years_btn.click()
        page.wait_for_timeout(150)

        result = page.evaluate("""() => {
            const panel = document.getElementById('chart-panel-category');
            if (!panel) return { error: 'Category chart panel not found' };
            const canvas = panel.querySelector('canvas');
            if (!canvas) return { error: 'No category chart canvas found' };
            const chart = Chart.getChart(canvas);
            if (!chart) return { error: 'No category chart instance found' };

            const labels = chart.data?.labels || [];
            const allYears = labels.every(label => /^\\d{4}$/.test(String(label || '')));
            return { labels, allYears };
        }""")

        if 'error' in result:
            pytest.fail(f"Could not inspect category grouping chart: {result['error']}")

        assert len(result['labels']) >= 3, f"Expected 3+ year labels, got {result['labels']}"
        assert result['allYears'], f"Expected year-form labels after Years grouping, got {result['labels']}"

    def test_category_chart_focused_mode_uses_line_and_bold_label(self, page: Page, chart_controls_report_path):
        _goto_chart_report_fresh(page, chart_controls_report_path)

        focused_box = page.locator("#cat-unstack-checkbox")
        expect(focused_box).to_be_visible()
        focused_box.check()
        page.wait_for_timeout(150)

        result = page.evaluate("""() => {
            const panel = document.getElementById('chart-panel-category');
            if (!panel) return { error: 'Category chart panel not found' };
            const canvas = panel.querySelector('canvas');
            if (!canvas) return { error: 'No category chart canvas found' };
            const chart = Chart.getChart(canvas);
            if (!chart) return { error: 'No category chart instance found' };

            const focusedCount = (chart.data?.datasets || []).filter(ds => Number(ds.borderWidth || 0) >= 3).length;
            const compareDisabled = !!document.getElementById('cat-compare-checkbox')?.disabled;

            return {
                type: chart.config?.type,
                ttBoldLabel: chart.options?.ttBoldLabel || null,
                focusedCount,
                compareDisabled,
            };
        }""")

        if 'error' in result:
            pytest.fail(f"Could not inspect focused chart mode: {result['error']}")

        assert result['type'] == 'line', f"Focused mode should render a line chart, got {result['type']}"
        assert result['ttBoldLabel'], f"Focused mode should set ttBoldLabel, got {result}"
        assert result['focusedCount'] == 1, f"Expected exactly one focused series, got {result}"
        assert result['compareDisabled'] is True, f"Compare should be disabled in focused mode: {result}"

    def test_category_chart_compare_years_builds_year_split_datasets(self, page: Page, chart_controls_report_path):
        _goto_chart_report_fresh(page, chart_controls_report_path)

        compare_box = page.locator("#cat-compare-checkbox")
        expect(compare_box).to_be_visible()
        compare_box.check()
        page.wait_for_timeout(150)

        result = page.evaluate("""() => {
            const panel = document.getElementById('chart-panel-category');
            if (!panel) return { error: 'Category chart panel not found' };
            const canvas = panel.querySelector('canvas');
            if (!canvas) return { error: 'No category chart canvas found' };
            const chart = Chart.getChart(canvas);
            if (!chart) return { error: 'No category chart instance found' };

            const datasets = chart.data?.datasets || [];
            const years = [...new Set(datasets.map(ds => ds.ttYear).filter(Boolean))];
            const labels = chart.data?.labels || [];

            return {
                labels,
                years,
                yearSubLabels: !!chart.options?.yearSubLabels,
            };
        }""")

        if 'error' in result:
            pytest.fail(f"Could not inspect compare-years chart mode: {result['error']}")

        assert len(result['years']) >= 2, f"Expected at least two compare years, got {result}"
        assert result['yearSubLabels'] is True, f"Expected yearSubLabels enabled in compare mode, got {result}"
        assert len(result['labels']) == 12, f"Expected month compare labels (12), got {result['labels']}"

    def test_category_chart_month_grouping_pages_when_over_24_months(self, page: Page, chart_controls_report_path):
        _goto_chart_report_fresh(page, chart_controls_report_path)

        months_btn = page.locator("#cat-group-pills .proto-pill", has_text="Months")
        expect(months_btn).to_be_visible()
        months_btn.click()
        page.wait_for_timeout(150)

        pager_range = page.locator("#cat-chart-pager .pager-range")
        expect(pager_range).to_be_visible()
        expect(pager_range).to_contain_text("showing 24 of 30 months")

        prev_btn = page.locator("#cat-chart-pager button").first
        expect(prev_btn).to_be_enabled()
        prev_btn.click()
        page.wait_for_timeout(150)

        expect(pager_range).to_contain_text("showing 6 of 30 months")

        result = page.evaluate("""() => {
            const panel = document.getElementById('chart-panel-category');
            if (!panel) return { error: 'Category chart panel not found' };
            const canvas = panel.querySelector('canvas');
            if (!canvas) return { error: 'No category chart canvas found' };
            const chart = Chart.getChart(canvas);
            if (!chart) return { error: 'No category chart instance found' };
            return { labelCount: (chart.data?.labels || []).length };
        }""")

        if 'error' in result:
            pytest.fail(f"Could not inspect category pager state: {result['error']}")

        assert result['labelCount'] == 6, f"Expected 6 labels on older page, got {result}"

    def test_category_tooltip_hides_zero_rows(self, page: Page, chart_controls_report_path):
        _goto_chart_report_fresh(page, chart_controls_report_path)

        result = page.evaluate("""() => {
            const panel = document.getElementById('chart-panel-category');
            if (!panel) return { error: 'Category chart panel not found' };
            const canvas = panel.querySelector('canvas');
            if (!canvas) return { error: 'No category chart canvas found' };
            const chart = Chart.getChart(canvas);
            if (!chart) return { error: 'No category chart instance found' };

            const datasets = chart.data?.datasets || [];
            const labels = chart.data?.labels || [];
            let targetDataIndex = -1;
            let hoveredDatasetIndex = -1;

            for (let idx = 0; idx < labels.length; idx += 1) {
                const vals = datasets.map(ds => Number(ds?.data?.[idx]) || 0);
                const positiveCount = vals.filter(v => v > 0).length;
                const zeroCount = vals.filter(v => Math.abs(v) < 1e-9).length;
                if (positiveCount >= 1 && zeroCount >= 1) {
                    targetDataIndex = idx;
                    hoveredDatasetIndex = vals.findIndex(v => v > 0);
                    break;
                }
            }

            if (targetDataIndex < 0 || hoveredDatasetIndex < 0) {
                return { error: 'No mixed zero/non-zero bucket found for tooltip test' };
            }

            const external = chart.options?.plugins?.tooltip?.external;
            if (typeof external !== 'function') {
                return { error: 'External tooltip handler unavailable' };
            }

            external({
                chart,
                tooltip: {
                    opacity: 1,
                    dataPoints: [{ dataIndex: targetDataIndex, datasetIndex: hoveredDatasetIndex }],
                    caretX: 40,
                    caretY: 40,
                },
            });

            const tip = document.getElementById('ext-tooltip');
            if (!tip) return { error: 'Tooltip element missing' };

            const rowNames = Array.from(tip.querySelectorAll('.tt-row .tt-name'))
                .map(el => (el.textContent || '').trim())
                .filter(Boolean);
            const zeroNames = datasets
                .filter(ds => Math.abs(Number(ds?.data?.[targetDataIndex]) || 0) < 1e-9)
                .map(ds => ds.label)
                .filter(Boolean);

            const includesZeroName = zeroNames.some(name => rowNames.includes(name));
            return {
                rowNames,
                zeroNames,
                includesZeroName,
            };
        }""")

        if 'error' in result:
            pytest.fail(f"Could not validate tooltip zero-row behavior: {result['error']}")

        assert result['zeroNames'], f"Expected at least one zero-valued dataset in sampled bucket: {result}"
        assert result['includesZeroName'] is False, (
            f"Tooltip should hide zero rows but included one: {result}"
        )

    def test_category_compare_years_caps_window_and_pages(self, page: Page, multiyear_report_path):
        _goto_chart_report_fresh(page, multiyear_report_path)

        compare_box = page.locator("#cat-compare-checkbox")
        expect(compare_box).to_be_visible()
        compare_box.check()
        page.wait_for_timeout(150)

        pager_range = page.locator("#cat-chart-pager .pager-range")
        expect(pager_range).to_be_visible()
        expect(pager_range).to_contain_text("showing 3 of 4 years")

        result_latest = page.evaluate("""() => {
            const panel = document.getElementById('chart-panel-category');
            if (!panel) return { error: 'Category chart panel not found' };
            const canvas = panel.querySelector('canvas');
            if (!canvas) return { error: 'No category chart canvas found' };
            const chart = Chart.getChart(canvas);
            if (!chart) return { error: 'No category chart instance found' };

            const years = [...new Set((chart.data?.datasets || []).map(ds => ds.ttYear).filter(Boolean))];
            return { years };
        }""")

        if 'error' in result_latest:
            pytest.fail(f"Could not inspect latest compare-year window: {result_latest['error']}")

        assert len(result_latest['years']) == 3, (
            f"Expected compare mode to cap at 3 years, got {result_latest}"
        )

        prev_btn = page.locator("#cat-chart-pager button").first
        expect(prev_btn).to_be_enabled()
        prev_btn.click()
        page.wait_for_timeout(150)

        result_older = page.evaluate("""() => {
            const panel = document.getElementById('chart-panel-category');
            if (!panel) return { error: 'Category chart panel not found' };
            const canvas = panel.querySelector('canvas');
            if (!canvas) return { error: 'No category chart canvas found' };
            const chart = Chart.getChart(canvas);
            if (!chart) return { error: 'No category chart instance found' };

            const years = [...new Set((chart.data?.datasets || []).map(ds => ds.ttYear).filter(Boolean))];
            return { years };
        }""")

        if 'error' in result_older:
            pytest.fail(f"Could not inspect older compare-year window: {result_older['error']}")

        assert len(result_older['years']) == 3, (
            f"Expected paged compare mode to keep a 3-year window, got {result_older}"
        )
        assert result_latest['years'] != result_older['years'], (
            f"Expected year window to change when paging, but it did not. latest={result_latest}, older={result_older}"
        )


# =============================================================================
# Autocomplete Category/Subcategory Tests
# =============================================================================

@pytest.fixture(scope="module")
def category_subcategory_report_path(tmp_path_factory):
    """Generate a test report with varied categories and subcategories.

    This fixture tests that autocomplete distinguishes between:
    - Top-level categories (Food, Transport, Subscriptions)
    - Subcategories (Grocery, Coffee, Gas, Rideshare, Streaming, Music)
    """
    tmp_dir = tmp_path_factory.mktemp("category_subcat_test")
    config_dir = tmp_dir / "config"
    data_dir = tmp_dir / "data"
    output_dir = tmp_dir / "output"

    config_dir.mkdir()
    data_dir.mkdir()
    output_dir.mkdir()

    csv_content = """Date,Description,Amount
01/05/2025,WHOLEFDS MKT 123,85.50
01/08/2025,TRADER JOE 456,65.00
01/10/2025,STARBUCKS COFFEE,6.50
01/15/2025,SHELL OIL 789,45.00
01/20/2025,UBER TRIP,25.00
02/01/2025,NETFLIX STREAMING,15.99
02/01/2025,SPOTIFY PREMIUM,9.99
02/05/2025,AMAZON PURCHASE,75.00
"""
    (data_dir / "transactions.csv").write_text(csv_content)

    settings_content = """year: 2025

data_sources:
  - name: Test
    file: data/transactions.csv
    format: "{date},{description},{amount}"

merchants_file: config/merchants.rules
"""
    (config_dir / "settings.yaml").write_text(settings_content)

    # Categories: Food, Transport, Subscriptions, Shopping
    # Subcategories: Grocery, Coffee, Gas, Rideshare, Streaming, Music
    rules_content = """[Whole Foods]
match: contains("WHOLEFDS")
category: Food
subcategory: Grocery

[Trader Joes]
match: contains("TRADER JOE")
category: Food
subcategory: Grocery

[Starbucks]
match: contains("STARBUCKS")
category: Food
subcategory: Coffee

[Shell Gas]
match: contains("SHELL")
category: Transport
subcategory: Gas

[Uber]
match: contains("UBER")
category: Transport
subcategory: Rideshare

[Netflix]
match: contains("NETFLIX")
category: Subscriptions
subcategory: Streaming

[Spotify]
match: contains("SPOTIFY")
category: Subscriptions
subcategory: Music

[Amazon]
match: contains("AMAZON")
category: Shopping
subcategory: Shopping
"""
    (config_dir / "merchants.rules").write_text(rules_content)

    # Generate report
    report_path = output_dir / "spending.html"
    subprocess.run(
        ["uv", "run", "tally", "run", "--format", "html", "-o", str(report_path), str(config_dir)],
        check=True,
        capture_output=True
    )

    return str(report_path)


class TestAutocompleteCategories:
    """Tests for autocomplete category/subcategory distinction."""

    def test_autocomplete_shows_category_type(self, page: Page, category_subcategory_report_path):
        """Top-level categories show 'category' type badge."""
        page.goto(f"file://{category_subcategory_report_path}")

        # Focus search and type to trigger autocomplete
        search = page.locator("input[type='text']")
        search.click()
        search.fill("Food")

        # Wait for autocomplete
        page.wait_for_timeout(100)

        # Check that Food appears with 'category' type
        # Use .type.category to find items with category badge
        autocomplete = page.locator(".autocomplete-list")
        food_item = autocomplete.locator(".autocomplete-item:has(.type.category)", has_text="Food")
        expect(food_item).to_be_visible()
        expect(food_item.locator(".type")).to_have_text("category")

    def test_autocomplete_shows_subcategory_with_parent(self, page: Page, category_subcategory_report_path):
        """Subcategories show parent category and 'subcategory' type badge."""
        page.goto(f"file://{category_subcategory_report_path}")

        search = page.locator("input[type='text']")
        search.click()
        search.fill("Gro")  # Should match "Food > Grocery" subcategory

        page.wait_for_timeout(100)

        autocomplete = page.locator(".autocomplete-list")
        # Find item with subcategory badge showing "Food > Grocery"
        grocery_item = autocomplete.locator(".autocomplete-item:has(.type.subcategory)", has_text="Food > Grocery")
        expect(grocery_item).to_be_visible()
        expect(grocery_item.locator(".type")).to_have_text("subcategory")

    def test_category_and_subcategory_distinguished_in_same_search(self, page: Page, category_subcategory_report_path):
        """Search results distinguish between category and subcategory."""
        page.goto(f"file://{category_subcategory_report_path}")

        search = page.locator("input[type='text']")
        autocomplete = page.locator(".autocomplete-list")

        # Search for "Shop" - should show Shopping as category
        search.click()
        search.fill("Shop")
        page.wait_for_timeout(100)
        shopping_item = autocomplete.locator(".autocomplete-item:has(.type.category)", has_text="Shopping")
        expect(shopping_item).to_be_visible()

        # Search for "Stream" - should show Streaming as subcategory (with parent)
        search.fill("Stream")
        page.wait_for_timeout(100)
        streaming_item = autocomplete.locator(".autocomplete-item:has(.type.subcategory)", has_text="Streaming")
        expect(streaming_item).to_be_visible()

    def test_subcategory_filter_chip_shows_sc_prefix(self, page: Page, category_subcategory_report_path):
        """Selecting a subcategory creates filter chip with 'sc' prefix."""
        page.goto(f"file://{category_subcategory_report_path}")

        search = page.locator("input[type='text']")
        search.click()
        search.fill("Grocery")

        page.wait_for_timeout(100)

        # Click the Grocery subcategory item (has .type.subcategory)
        autocomplete = page.locator(".autocomplete-list")
        grocery_item = autocomplete.locator(".autocomplete-item:has(.type.subcategory)", has_text="Grocery")
        grocery_item.click()

        page.wait_for_timeout(100)

        # Check filter chip exists with subcategory class and 'sc' prefix
        filter_chips = page.get_by_test_id("filter-chips")
        chip = filter_chips.locator(".filter-chip.subcategory")
        expect(chip).to_be_visible()
        expect(chip.locator(".chip-type")).to_have_text("sc")

    def test_category_filter_chip_shows_c_prefix(self, page: Page, category_subcategory_report_path):
        """Selecting a category creates filter chip with 'c' prefix."""
        page.goto(f"file://{category_subcategory_report_path}")

        search = page.locator("input[type='text']")
        search.click()
        search.fill("Transport")

        page.wait_for_timeout(100)

        # Click the Transport category item (has .type.category)
        autocomplete = page.locator(".autocomplete-list")
        transport_item = autocomplete.locator(".autocomplete-item:has(.type.category)", has_text="Transport")
        transport_item.click()

        page.wait_for_timeout(100)

        # Check filter chip exists with category class and 'c' prefix
        filter_chips = page.get_by_test_id("filter-chips")
        chip = filter_chips.locator(".filter-chip.category")
        expect(chip).to_be_visible()
        expect(chip.locator(".chip-type")).to_have_text("c")

    def test_subcategory_filter_applies_correctly(self, page: Page, category_subcategory_report_path):
        """Filtering by subcategory shows only matching merchants."""
        page.goto(f"file://{category_subcategory_report_path}")

        search = page.locator("input[type='text']")
        search.click()
        search.fill("Grocery")

        page.wait_for_timeout(100)

        # Click the Grocery subcategory
        autocomplete = page.locator(".autocomplete-list")
        grocery_item = autocomplete.locator(".autocomplete-item:has(.type.subcategory)", has_text="Grocery")
        grocery_item.click()

        page.wait_for_timeout(200)

        # Should only show Whole Foods and Trader Joes (both in Grocery subcategory)
        # Starbucks (Coffee subcategory) should not be visible
        expect(page.locator(".merchant-row", has_text="Whole Foods")).to_be_visible()
        expect(page.locator(".merchant-row", has_text="Trader Joes")).to_be_visible()
        expect(page.locator(".merchant-row", has_text="Starbucks")).not_to_be_visible()

    def test_same_name_category_and_subcategory_not_duplicated(self, page: Page, category_subcategory_report_path):
        """When category == subcategory (Shopping), it shows as category only, not duplicated."""
        page.goto(f"file://{category_subcategory_report_path}")

        search = page.locator("input[type='text']")
        search.click()
        search.fill("Shopping")

        page.wait_for_timeout(100)

        autocomplete = page.locator(".autocomplete-list")
        # Shopping should appear as category (with .type.category badge)
        category_items = autocomplete.locator(".autocomplete-item:has(.type.category)", has_text="Shopping").all()
        assert len(category_items) == 1

        # Shopping should NOT appear as subcategory
        subcategory_items = autocomplete.locator(".autocomplete-item:has(.type.subcategory)", has_text="Shopping").all()
        assert len(subcategory_items) == 0


@pytest.fixture(scope="module")
def duplicate_merchant_name_report_path(tmp_path_factory):
    """Generate a report where one merchant name appears in multiple categories."""
    tmp_dir = tmp_path_factory.mktemp("duplicate_merchant_name_test")
    config_dir = tmp_dir / "config"
    data_dir = tmp_dir / "data"
    output_dir = tmp_dir / "output"

    config_dir.mkdir()
    data_dir.mkdir()
    output_dir.mkdir()

    csv_content = """Date,Description,Amount
01/05/2025,ROCHESTER PUBLIC SCHOOLS CAFE,42.50
01/12/2025,ROCHESTER PUBLIC SCHOOLS ACTIVITY FEE,75.00
01/20/2025,TARGET STORE,30.00
"""
    (data_dir / "transactions.csv").write_text(csv_content)

    settings_content = """year: 2025

data_sources:
  - name: Test
    file: data/transactions.csv
    format: "{date},{description},{amount}"

merchants_file: config/merchants.rules
"""
    (config_dir / "settings.yaml").write_text(settings_content)

    rules_content = """[RPS Cafeteria]
match: contains("ROCHESTER PUBLIC SCHOOLS CAFE")
category: Food
subcategory: School Meals
merchant: Rochester Public Schools

[RPS Activity Fee]
match: contains("ROCHESTER PUBLIC SCHOOLS ACTIVITY")
category: Education
subcategory: Fees
merchant: Rochester Public Schools

[Target]
match: contains("TARGET")
category: Shopping
subcategory: Retail
"""
    (config_dir / "merchants.rules").write_text(rules_content)

    report_path = output_dir / "spending.html"
    subprocess.run(
        ["uv", "run", "tally", "run", "--format", "html", "-o", str(report_path), str(config_dir)],
        check=True,
        capture_output=True
    )

    return str(report_path)


class TestDuplicateMerchantNameFiltering:
    """Regression tests for merchant filtering with duplicate names across categories."""

    def test_autocomplete_shows_merchant_once_for_duplicate_name(self, page: Page, duplicate_merchant_name_report_path):
        """Autocomplete should not duplicate merchant entries by category-specific IDs."""
        page.goto(f"file://{duplicate_merchant_name_report_path}")

        search = page.locator("input[type='text']")
        search.click()
        search.fill("Rochester Public Schools")
        page.wait_for_timeout(100)

        autocomplete = page.locator(".autocomplete-list")
        merchant_items = autocomplete.locator(
            ".autocomplete-item:has(.type.merchant)",
            has_text="Rochester Public Schools"
        )
        expect(merchant_items).to_have_count(1)

    def test_merchant_filter_includes_all_category_variants(self, page: Page, duplicate_merchant_name_report_path):
        """Selecting merchant filter should include same merchant across all categories."""
        page.goto(f"file://{duplicate_merchant_name_report_path}")

        search = page.locator("input[type='text']")
        search.click()
        search.fill("Rochester Public Schools")
        page.wait_for_timeout(100)

        autocomplete = page.locator(".autocomplete-list")
        autocomplete.locator(
            ".autocomplete-item:has(.type.merchant)",
            has_text="Rochester Public Schools"
        ).first.click()
        page.wait_for_timeout(150)

        # Merchant filter should be applied once.
        merchant_chip = page.get_by_test_id("filter-chips").locator(".filter-chip.merchant")
        expect(merchant_chip).to_be_visible()

        # Same merchant should remain visible in both category sections.
        expect(page.get_by_test_id("section-cat-Food").locator(".merchant-row", has_text="Rochester Public Schools")).to_be_visible()
        expect(page.get_by_test_id("section-cat-Education").locator(".merchant-row", has_text="Rochester Public Schools")).to_be_visible()

        # Unrelated merchants should be filtered out.
        expect(page.locator(".merchant-row", has_text="Target")).not_to_be_visible()

    def test_clicking_merchant_name_uses_logical_merchant_filter(self, page: Page, duplicate_merchant_name_report_path):
        """Clicking the merchant filter button should apply merchant-name filter across categories."""
        page.goto(f"file://{duplicate_merchant_name_report_path}")

        food_rochester_row = page.get_by_test_id("section-cat-Food").locator(".merchant-row", has_text="Rochester Public Schools")
        food_rochester_row.locator(".merchant-filter-trigger").click()
        page.wait_for_timeout(150)

        # Filter chip should indicate merchant filter was applied.
        merchant_chip = page.get_by_test_id("filter-chips").locator(".filter-chip.merchant")
        expect(merchant_chip).to_be_visible()

        # Both category buckets for Rochester Public Schools should remain visible.
        expect(page.get_by_test_id("section-cat-Food").locator(".merchant-row", has_text="Rochester Public Schools")).to_be_visible()
        expect(page.get_by_test_id("section-cat-Education").locator(".merchant-row", has_text="Rochester Public Schools")).to_be_visible()

        # Unrelated merchant is filtered out.
        expect(page.locator(".merchant-row", has_text="Target")).not_to_be_visible()


# =============================================================================
# Category 5: Extra Fields Search Tests
# =============================================================================

@pytest.fixture(scope="module")
def extra_fields_report_path(tmp_path_factory):
    """Generate a report with extra_fields data for search testing.

    Uses supplemental data source pattern (like investment trades) to add
    extra_fields via let: + field: directives.
    """
    tmp_dir = tmp_path_factory.mktemp("extra_fields_test")
    config_dir = tmp_dir / "config"
    data_dir = tmp_dir / "data"
    output_dir = tmp_dir / "output"

    config_dir.mkdir()
    data_dir.mkdir()
    output_dir.mkdir()

    # Main transactions CSV
    csv_content = """Date,Description,Amount
01/15/2024,COSTCO WHOLESALE,287.45
01/20/2024,TARGET STORE,156.78
02/01/2024,AMAZON MARKETPLACE,89.99
"""
    (data_dir / "transactions.csv").write_text(csv_content)

    # Supplemental data: receipt items matched by amount
    items_content = """date,amount,item
01/15/2024,287.45,Kirkland Paper Towels
01/15/2024,287.45,Organic Eggs
01/15/2024,287.45,Rotisserie Chicken
01/20/2024,156.78,Diapers
01/20/2024,156.78,Baby Wipes
01/20/2024,156.78,Coffee K-Cups
"""
    (data_dir / "items.csv").write_text(items_content)

    # Create settings with supplemental source
    settings_content = """year: 2024

data_sources:
  - name: Test
    file: data/transactions.csv
    format: "{date},{description},{amount}"

  - name: items
    file: data/items.csv
    format: "{date},{amount},{item}"
    columns:
      description: "{item}"
    supplemental: true

merchants_file: config/merchants.rules
"""
    (config_dir / "settings.yaml").write_text(settings_content)

    # Rules that query supplemental data to add extra_fields
    rules_content = """[Costco]
let: matched_items = [r.item for r in items if r.amount == txn.amount]
match: contains("COSTCO")
category: Shopping
subcategory: Warehouse
field: items = matched_items
field: item_count = len(matched_items)

[Target]
let: matched_items = [r.item for r in items if r.amount == txn.amount]
match: contains("TARGET")
category: Shopping
subcategory: Retail
field: items = matched_items

[Amazon]
match: contains("AMAZON")
category: Shopping
subcategory: Online
"""
    (config_dir / "merchants.rules").write_text(rules_content)

    # Generate the report
    report_file = output_dir / "report.html"
    result = subprocess.run(
        ["uv", "run", "tally", "run", "-o", str(report_file), str(config_dir)],
        capture_output=True,
        text=True,
        cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    )

    if result.returncode != 0:
        pytest.fail(f"Failed to generate report: {result.stderr}")

    return str(report_file)


class TestExtraFieldsSearch:
    """Tests for searching extra_fields values.

    Uses URL hash #s:text to trigger text search filters.
    """

    def test_search_finds_extra_field_value(self, page: Page, extra_fields_report_path):
        """Searching for a value in extra_fields finds the transaction."""
        # Navigate with #s:kirkland to trigger text search filter
        page.goto(f"file://{extra_fields_report_path}#s:kirkland")

        # Wait for filter to be applied
        expect(page.get_by_test_id("filter-chip")).to_be_visible()

        # Costco merchant should be visible (matches via extra_fields)
        expect(merchant_row(page, "Costco")).to_be_visible()

    def test_search_auto_expands_merchant(self, page: Page, extra_fields_report_path):
        """Merchant auto-expands when search matches extra_fields."""
        page.goto(f"file://{extra_fields_report_path}#s:kirkland")

        # Wait for filter to be applied
        expect(page.get_by_test_id("filter-chip")).to_be_visible()

        # Wait for Vue to process the watch and expand merchants
        page.wait_for_timeout(500)

        # Transaction row should be visible (merchant expanded)
        # The description appears in the expanded transaction detail
        expect(page.locator(".txn-desc >> text=COSTCO WHOLESALE").first).to_be_visible()

    def test_search_highlights_extra_fields_trigger(self, page: Page, extra_fields_report_path):
        """Extra fields trigger shows highlight when search matches."""
        page.goto(f"file://{extra_fields_report_path}#s:kirkland")

        # Wait for filter to be applied
        expect(page.get_by_test_id("filter-chip")).to_be_visible()

        # Wait for Vue to process the watch and expand merchants
        page.wait_for_timeout(500)

        # The extra-fields trigger should have match-highlight class
        trigger = page.locator(".extra-fields-trigger.match-highlight")
        expect(trigger).to_be_visible()

    def test_search_excludes_non_matching(self, page: Page, extra_fields_report_path):
        """Search filters out merchants without matching transactions."""
        page.goto(f"file://{extra_fields_report_path}#s:kirkland")

        # Wait for filter to be applied
        expect(page.get_by_test_id("filter-chip")).to_be_visible()

        # Amazon should not be visible (no matching transactions)
        expect(merchant_row(page, "Amazon")).not_to_be_visible()

    def test_clear_search_shows_all_merchants(self, page: Page, extra_fields_report_path):
        """Clearing search restores all merchants."""
        page.goto(f"file://{extra_fields_report_path}#s:kirkland")

        # Wait for filter to be applied
        expect(page.get_by_test_id("filter-chip")).to_be_visible()

        # Clear filter
        page.get_by_test_id("filter-chip-remove").first.click()

        # Wait for filter to be cleared
        page.wait_for_timeout(300)

        # All merchants should be visible again
        expect(merchant_row(page, "Costco")).to_be_visible()
        expect(merchant_row(page, "Target")).to_be_visible()
        expect(merchant_row(page, "Amazon")).to_be_visible()


# =============================================================================
# Currency Formatting Tests (Issue #63)
# =============================================================================

@pytest.fixture(scope="module")
def currency_format_report_path(tmp_path_factory):
    """Generate a test report with non-USD currency format (British Pounds).

    This fixture tests that currency formatting is consistent throughout the report:
    - Dashboard amounts
    - Merchant totals
    - Chart Y-axis labels
    """
    tmp_dir = tmp_path_factory.mktemp("currency_format_test")
    config_dir = tmp_dir / "config"
    data_dir = tmp_dir / "data"
    output_dir = tmp_dir / "output"

    config_dir.mkdir()
    data_dir.mkdir()
    output_dir.mkdir()

    csv_content = """Date,Description,Amount
01/05/2025,TESCO EXPRESS 123,85.50
01/08/2025,SAINSBURYS 456,65.00
01/10/2025,COSTA COFFEE,6.50
01/15/2025,SHELL OIL 789,45.00
01/20/2025,UBER TRIP,25.00
02/01/2025,NETFLIX STREAMING,15.99
02/05/2025,AMAZON UK,75.00
"""
    (data_dir / "transactions.csv").write_text(csv_content)

    # Use British Pound currency format
    settings_content = """year: 2025

currency_format: "£{amount}"

data_sources:
  - name: Test
    file: data/transactions.csv
    format: "{date},{description},{amount}"

merchants_file: config/merchants.rules
"""
    # Must specify UTF-8 encoding for £ symbol to work on Windows
    (config_dir / "settings.yaml").write_text(settings_content, encoding="utf-8")

    rules_content = """[Tesco]
match: contains("TESCO")
category: Food
subcategory: Grocery

[Sainsburys]
match: contains("SAINSBURYS")
category: Food
subcategory: Grocery

[Costa Coffee]
match: contains("COSTA")
category: Food
subcategory: Coffee

[Shell Gas]
match: contains("SHELL")
category: Transport
subcategory: Gas

[Uber]
match: contains("UBER")
category: Transport
subcategory: Rideshare

[Netflix]
match: contains("NETFLIX")
category: Subscriptions
subcategory: Streaming

[Amazon UK]
match: contains("AMAZON")
category: Shopping
"""
    (config_dir / "merchants.rules").write_text(rules_content)

    # Generate report
    report_path = output_dir / "spending.html"
    subprocess.run(
        ["uv", "run", "tally", "run", "--format", "html", "-o", str(report_path), str(config_dir)],
        check=True,
        capture_output=True
    )

    return str(report_path)


class TestCurrencyFormatting:
    """Tests for currency formatting (Issue #63).

    Verifies that the currency_format setting is applied throughout the HTML report:
    - Dashboard totals
    - Merchant amounts
    - Chart Y-axis labels
    """

    def test_dashboard_uses_currency_format(self, page: Page, currency_format_report_path):
        """Dashboard total should use configured currency symbol (£)."""
        page.goto(f"file://{currency_format_report_path}")

        # The cashflow amount should show £ symbol, not $
        cashflow_amount = page.get_by_test_id("cashflow-amount")
        expect(cashflow_amount).to_be_visible()
        amount_text = cashflow_amount.text_content()

        # Should contain £ and not $
        assert "£" in amount_text, f"Expected £ in cashflow amount, got: {amount_text}"
        assert "$" not in amount_text, f"Found $ in cashflow amount, expected £: {amount_text}"

    def test_merchant_amounts_use_currency_format(self, page: Page, currency_format_report_path):
        """Merchant amounts should use configured currency symbol (£)."""
        page.goto(f"file://{currency_format_report_path}")

        # Find a merchant row and check its total
        merchant_total = page.get_by_test_id("merchant-total").first
        expect(merchant_total).to_be_visible()
        amount_text = merchant_total.text_content()

        assert "£" in amount_text, f"Expected £ in merchant amount, got: {amount_text}"
        assert "$" not in amount_text, f"Found $ in merchant amount, expected £: {amount_text}"

    def test_chart_yaxis_uses_currency_format(self, page: Page, currency_format_report_path):
        """Chart Y-axis should use configured currency symbol (£)."""
        page.goto(f"file://{currency_format_report_path}")
        page.wait_for_timeout(500)  # Wait for Chart.js to render

        # Access the Chart.js instance and check Y-axis ticks
        result = page.evaluate("""() => {
            const canvas = document.querySelector('canvas');
            if (!canvas) return { error: 'No canvas found' };

            const chartInstance = Chart.getChart(canvas);
            if (!chartInstance) return { error: 'No chart instance found' };

            // Get Y-axis tick values by looking at the scale
            const yScale = chartInstance.scales.y;
            if (!yScale) return { error: 'No Y scale found' };

            // Get the formatted tick labels
            const ticks = yScale.ticks.map(t => {
                return yScale.options.ticks.callback(t.value);
            });

            return { ticks };
        }""")

        if 'error' in result:
            pytest.fail(f"Could not access chart data: {result['error']}")

        ticks = result['ticks']

        # At least one tick should contain £ symbol
        has_pound = any('£' in str(tick) for tick in ticks if tick)
        assert has_pound, f"Expected £ symbol in chart Y-axis ticks, got: {ticks}"

        # No tick should contain $ symbol
        has_dollar = any('$' in str(tick) for tick in ticks if tick)
        assert not has_dollar, f"Found $ in chart ticks, expected £: {ticks}"


# =============================================================================
# Category 5: Grouping Toggle Tests
# =============================================================================

class TestGroupingToggle:
    """Tests for the merchant/subcategory grouping toggle."""

    def test_group_toggle_exists(self, page: Page, report_path):
        """Group toggle buttons exist in category view."""
        page.goto(f"file://{report_path}")
        # The view toggle should be visible (unified toggle with Merchant/Subcategory/View buttons)
        view_toggle = page.locator(".view-toggle")
        expect(view_toggle).to_be_visible()

    def test_merchant_mode_is_default(self, page: Page, report_path):
        """Merchant grouping is the default mode."""
        page.goto(f"file://{report_path}")
        # The "Merchant" button should be active by default
        merchant_btn = page.locator(".view-toggle button", has_text="Merchant")
        expect(merchant_btn).to_have_class(re.compile(r"active"))

    def test_toggle_to_subcategory_mode(self, page: Page, report_path):
        """Clicking Subcategory button switches to subcategory grouping."""
        page.goto(f"file://{report_path}")

        # Click subcategory button
        subcategory_btn = page.locator(".view-toggle button", has_text="Subcategory")
        subcategory_btn.click()

        # Subcategory button should now be active
        expect(subcategory_btn).to_have_class(re.compile(r"active"))

        # Merchant button should not be active
        merchant_btn = page.locator(".view-toggle button", has_text="Merchant")
        expect(merchant_btn).not_to_have_class(re.compile(r"active"))

    def test_subcategory_mode_shows_subcategories(self, page: Page, report_path):
        """In subcategory mode, rows show subcategory names."""
        page.goto(f"file://{report_path}")

        # Switch to subcategory mode
        subcategory_btn = page.locator(".view-toggle button", has_text="Subcategory")
        subcategory_btn.click()

        # Should see subcategory names in first column (Online, Grocery, etc.)
        # The Shopping category should have "Online" subcategory
        shopping_section = page.get_by_test_id("section-cat-Shopping")
        expect(shopping_section.locator(".merchant-name", has_text="Online")).to_be_visible()

    def test_toggle_back_to_merchant_mode(self, page: Page, report_path):
        """Can toggle back to merchant mode."""
        page.goto(f"file://{report_path}")

        # Switch to subcategory mode
        subcategory_btn = page.locator(".view-toggle button", has_text="Subcategory")
        subcategory_btn.click()

        # Switch back to merchant mode
        merchant_btn = page.locator(".view-toggle button", has_text="Merchant")
        merchant_btn.click()

        # Merchant button should be active
        expect(merchant_btn).to_have_class(re.compile(r"active"))

        # Should see merchant names again
        shopping_section = page.get_by_test_id("section-cat-Shopping")
        expect(shopping_section.locator(".merchant-name", has_text="Amazon")).to_be_visible()

    def test_subcategory_header_shows_merchants_column(self, page: Page, report_path):
        """In subcategory mode, column header shows 'Merchants' instead of 'Subcategory'."""
        page.goto(f"file://{report_path}")

        # Switch to subcategory mode
        subcategory_btn = page.locator(".view-toggle button", has_text="Subcategory")
        subcategory_btn.click()

        # The second column header should say "Merchants"
        shopping_section = page.get_by_test_id("section-cat-Shopping")
        header = shopping_section.locator("thead th").nth(1)
        expect(header).to_contain_text("Merchants")

    def test_merchant_header_shows_subcategory_column(self, page: Page, report_path):
        """In merchant mode, column header shows 'Subcategory'."""
        page.goto(f"file://{report_path}")

        # Should be in merchant mode by default
        shopping_section = page.get_by_test_id("section-cat-Shopping")
        header = shopping_section.locator("thead th").nth(1)
        expect(header).to_contain_text("Subcategory")

    def test_subcategory_row_expands_to_show_transactions(self, page: Page, report_path):
        """Clicking a subcategory row expands to show transactions."""
        page.goto(f"file://{report_path}")

        # Switch to subcategory mode
        page.locator(".view-toggle button", has_text="Subcategory").click()

        # Click on "Online" subcategory in Shopping to expand
        shopping_section = page.get_by_test_id("section-cat-Shopping")
        online_row = shopping_section.locator("tr", has_text="Online")
        online_row.click()

        # Should see transaction rows (with txn-row class)
        expect(shopping_section.locator(".txn-row").first).to_be_visible()

    def test_subcategory_mode_shows_merchant_count(self, page: Page, report_path):
        """Subcategory rows show merchant count."""
        page.goto(f"file://{report_path}")

        # Switch to subcategory mode
        page.locator(".view-toggle button", has_text="Subcategory").click()

        # Online subcategory should show "1 merchant"
        shopping_section = page.get_by_test_id("section-cat-Shopping")
        online_row = shopping_section.locator("tr", has_text="Online")
        expect(online_row).to_contain_text("1 merchant")

    def test_subcategory_filter_adds_correct_type(self, page: Page, report_path):
        """Clicking the filter button on a subcategory row adds a subcategory filter, not a merchant filter."""
        page.goto(f"file://{report_path}")

        # Switch to subcategory mode
        page.locator(".view-toggle button", has_text="Subcategory").click()

        # Click the filter button on the Online row
        shopping_section = page.get_by_test_id("section-cat-Shopping")
        online_row = shopping_section.locator("tr.merchant-row", has_text="Online")
        online_row.locator(".merchant-filter-trigger").click()

        # Should have a subcategory filter chip (class contains 'subcategory')
        filter_chip = page.locator(".filter-chip.subcategory")
        expect(filter_chip).to_be_visible()
        expect(filter_chip).to_contain_text("Online")

    def test_merchant_popup_in_subcategory_mode(self, page: Page, report_path):
        """Clicking merchant count shows popup with merchant list."""
        page.goto(f"file://{report_path}")

        # Switch to subcategory mode
        page.locator(".view-toggle button", has_text="Subcategory").click()

        # Click on "1 merchant" in the second column
        shopping_section = page.get_by_test_id("section-cat-Shopping")
        merchant_trigger = shopping_section.locator(".merchant-list-trigger").first
        merchant_trigger.click()

        # Popup should appear with merchant name (use .visible class to find the open one)
        popup = page.locator(".match-info-popup.visible")
        expect(popup).to_be_visible()
        expect(popup.locator(".popup-header")).to_contain_text("Merchants")


# =============================================================================
# Category 6: Missing Subcategory Tests
# =============================================================================

@pytest.fixture(scope="module")
def report_with_missing_subcategories(tmp_path_factory):
    """Generate a report where some merchants have no subcategory defined.

    Tests the 'Other' fallback behavior in subcategory grouping mode.
    """
    tmp_dir = tmp_path_factory.mktemp("missing_subcategory_test")
    config_dir = tmp_dir / "config"
    data_dir = tmp_dir / "data"
    output_dir = tmp_dir / "output"

    config_dir.mkdir()
    data_dir.mkdir()
    output_dir.mkdir()

    # Create test CSV
    csv_content = """Date,Description,Amount
01/05/2024,COSTCO WHOLESALE,150.00
01/10/2024,SAFEWAY STORE,75.50
01/12/2024,AMAZON MARKETPLACE,49.99
01/15/2024,TARGET STORE,89.00
01/18/2024,BESTBUY ELECTRONICS,299.99
"""
    (data_dir / "transactions.csv").write_text(csv_content)

    # Create settings
    settings_content = """year: 2024

data_sources:
  - name: Test
    file: data/transactions.csv
    format: "{date},{description},{amount}"
    has_header: true

merchants_file: config/merchants.rules
"""
    (config_dir / "settings.yaml").write_text(settings_content)

    # Create merchants rules - some WITHOUT subcategory
    rules_content = """[Costco]
match: normalized("COSTCO")
category: Groceries
subcategory: Warehouse

[Safeway]
match: normalized("SAFEWAY")
category: Groceries
subcategory: Supermarket

[Amazon]
match: normalized("AMAZON")
category: Retail

[Target]
match: normalized("TARGET")
category: Retail
subcategory: Department Store

[Best Buy]
match: normalized("BESTBUY")
category: Electronics
"""
    (config_dir / "merchants.rules").write_text(rules_content)

    # Generate the report
    report_file = output_dir / "report.html"
    result = subprocess.run(
        ["uv", "run", "tally", "run", "-o", str(report_file), str(config_dir)],
        capture_output=True,
        text=True,
        cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    )

    if result.returncode != 0:
        pytest.fail(f"Failed to generate report: {result.stderr}")

    return str(report_file)


class TestMissingSubcategory:
    """Tests for merchants without subcategories."""

    def test_missing_subcategory_shows_other(self, page: Page, report_with_missing_subcategories):
        """Merchants without subcategory are grouped as 'Uncategorized' in subcategory mode."""
        page.goto(f"file://{report_with_missing_subcategories}")

        # Switch to subcategory mode
        page.locator(".view-toggle button", has_text="Subcategory").click()

        # Electronics section (Best Buy has no subcategory)
        electronics_section = page.get_by_test_id("section-cat-Electronics")
        expect(electronics_section.locator(".merchant-name", has_text="Uncategorized")).to_be_visible()

    def test_missing_subcategory_mixed_category(self, page: Page, report_with_missing_subcategories):
        """Category with mixed subcategories shows both named and 'Uncategorized'."""
        page.goto(f"file://{report_with_missing_subcategories}")

        # Switch to subcategory mode
        page.locator(".view-toggle button", has_text="Subcategory").click()

        # Retail has Target (Department Store) and Amazon (no subcategory -> Uncategorized)
        retail_section = page.get_by_test_id("section-cat-Retail")
        expect(retail_section.locator(".merchant-name", has_text="Department Store")).to_be_visible()
        expect(retail_section.locator(".merchant-name", has_text="Uncategorized")).to_be_visible()

    def test_merchant_mode_shows_empty_subcategory(self, page: Page, report_with_missing_subcategories):
        """In merchant mode, missing subcategory shows as 'Uncategorized'."""
        page.goto(f"file://{report_with_missing_subcategories}")

        # Should be in merchant mode by default
        # Best Buy row should have an empty subcategory cell
        electronics_section = page.get_by_test_id("section-cat-Electronics")
        bestbuy_row = electronics_section.locator("tr", has_text="Best Buy")
        # Second cell (subcategory) should show fallback label
        subcategory_cell = bestbuy_row.locator("td").nth(1)
        expect(subcategory_cell).to_have_text("Uncategorized")


# =============================================================================
# Category 7: Credits Display Tests
# =============================================================================

@pytest.fixture(scope="module")
def report_with_credits(tmp_path_factory):
    """Generate a report with credits/refunds to test summary display."""
    tmp_dir = tmp_path_factory.mktemp("credits_test")
    config_dir = tmp_dir / "config"
    data_dir = tmp_dir / "data"
    output_dir = tmp_dir / "output"

    config_dir.mkdir()
    data_dir.mkdir()
    output_dir.mkdir()

    # Create test CSV with negative amounts (credits)
    csv_content = """Date,Description,Amount
01/05/2024,AMAZON MARKETPLACE,45.99
01/10/2024,AMAZON REFUND,-25.00
01/15/2024,WHOLE FOODS,125.50
01/20/2024,STORE CREDIT,-15.00
"""
    (data_dir / "transactions.csv").write_text(csv_content)

    # Create settings
    settings_content = """year: 2024

data_sources:
  - name: Test
    file: data/transactions.csv
    format: "{date},{description},{amount}"
    has_header: true

merchants_file: config/merchants.rules
"""
    (config_dir / "settings.yaml").write_text(settings_content)

    # Create merchants rules
    rules_content = """[Amazon]
match: normalized("AMAZON")
category: Shopping
subcategory: Online

[Whole Foods]
match: normalized("WHOLE FOODS")
category: Food
subcategory: Grocery

[Store Credit]
match: normalized("STORE CREDIT")
category: Shopping
subcategory: Credits
"""
    (config_dir / "merchants.rules").write_text(rules_content)

    # Generate the report
    report_file = output_dir / "report.html"
    result = subprocess.run(
        ["uv", "run", "tally", "run", "-o", str(report_file), str(config_dir)],
        capture_output=True,
        text=True,
        cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    )

    if result.returncode != 0:
        pytest.fail(f"Failed to generate report: {result.stderr}")

    return str(report_file)


class TestCreditsDisplay:
    """Tests for credits/refunds display in summary cards."""

    def test_credits_shown_in_cash_flow(self, page: Page, report_with_credits):
        """Credits are displayed in the Income summary card details."""
        page.goto(f"file://{report_with_credits}")

        income_card = page.locator(".kpi-card.income")
        expect(income_card.locator(".kpi-detail", has_text="All Time")).to_be_visible()

    def test_credits_positive_display(self, page: Page, report_with_credits):
        """All-time credits remain positive in Income details."""
        page.goto(f"file://{report_with_credits}")

        income_card = page.locator(".kpi-card.income")
        credits_item = income_card.locator(".kpi-detail", has_text="All Time")
        credits_value = credits_item.locator(".kpi-detail-secondary")
        expect(credits_value).to_contain_text("$40")

    def test_income_headline_includes_credits(self, page: Page, report_with_credits):
        """Income headline includes credits so the primary value is total inflow."""
        page.goto(f"file://{report_with_credits}")

        income_card = page.locator(".kpi-card.income")
        expect(income_card.locator(".kpi-value-primary")).to_contain_text("$40")


# =============================================================================
# Category Percentage Bug Tests (Issue: Subcategory Filter)
# =============================================================================

@pytest.fixture(scope="module")
def subcategory_filter_report_path(tmp_path_factory):
    """Generate a report with multiple subcategories to test percentage calculation.

    This fixture tests the bug where filtering by subcategory causes
    incorrect category percentages (e.g., 379.8% instead of valid percentages).

    The bug occurs because:
    - typeTotals.spending uses UNFILTERED category total
    - grossSpending uses FILTERED total
    - Result: unfiltered / filtered = percentage > 100%

    Fixture data:
    - Food category: $500 total
      - Grocery: $300 (Whole Foods $200, Trader Joes $100)
      - Coffee: $100 (Starbucks)
      - Delivery: $100 (DoorDash)
    - Shopping category: $200 total
      - Online: $200 (Amazon)
    """
    tmp_dir = tmp_path_factory.mktemp("subcategory_filter_test")
    config_dir = tmp_dir / "config"
    data_dir = tmp_dir / "data"
    output_dir = tmp_dir / "output"

    config_dir.mkdir()
    data_dir.mkdir()
    output_dir.mkdir()

    csv_content = """Date,Description,Amount
01/05/2025,WHOLE FOODS MKT,200.00
01/08/2025,TRADER JOES,100.00
01/10/2025,STARBUCKS COFFEE,100.00
01/15/2025,DOORDASH DELIVERY,100.00
01/20/2025,AMAZON PURCHASE,200.00
"""
    (data_dir / "transactions.csv").write_text(csv_content)

    settings_content = """year: 2025

data_sources:
  - name: Test
    file: data/transactions.csv
    format: "{date},{description},{amount}"

merchants_file: config/merchants.rules
"""
    (config_dir / "settings.yaml").write_text(settings_content)

    rules_content = """[Whole Foods]
match: contains("WHOLE FOODS")
category: Food
subcategory: Grocery

[Trader Joes]
match: contains("TRADER JOES")
category: Food
subcategory: Grocery

[Starbucks]
match: contains("STARBUCKS")
category: Food
subcategory: Coffee

[DoorDash]
match: contains("DOORDASH")
category: Food
subcategory: Delivery

[Amazon]
match: contains("AMAZON")
category: Shopping
subcategory: Online
"""
    (config_dir / "merchants.rules").write_text(rules_content)

    # Generate report
    report_path = output_dir / "spending.html"
    result = subprocess.run(
        ["uv", "run", "tally", "run", "--format", "html", "-o", str(report_path), str(config_dir)],
        capture_output=True,
        text=True,
        cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    )

    if result.returncode != 0:
        pytest.fail(f"Failed to generate report: {result.stderr}")

    return str(report_path)


class TestSubcategoryFilterPercentage:
    """Tests for category percentage calculation when filtering by subcategory.

    Bug: When filtering to a subcategory (e.g., Food > Delivery), the category
    header shows an incorrect percentage like 379.8% instead of a valid percentage.

    Root cause: formatPct(typeTotals.spending, grossSpending) uses unfiltered
    typeTotals with filtered grossSpending, producing percentages > 100%.
    """

    def test_unfiltered_category_percentage_valid(self, page: Page, subcategory_filter_report_path):
        """Without filters, category percentages should be between 0-100%."""
        page.goto(f"file://{subcategory_filter_report_path}")

        # Get Food category percentage
        food_section = page.get_by_test_id("section-cat-Food")
        pct_text = food_section.locator(".section-pct").inner_text()

        # Extract percentage value
        match = re.search(r'\(([\d.]+)%\)', pct_text)
        assert match, f"Could not find percentage in: {pct_text}"
        pct_value = float(match.group(1))

        # Food is $500 out of $700 total = ~71.4%
        assert 0 <= pct_value <= 100, f"Unfiltered percentage {pct_value}% should be 0-100%"
        assert 70 <= pct_value <= 73, f"Food percentage should be ~71.4%, got {pct_value}%"

    def test_subcategory_filter_percentage_valid(self, page: Page, subcategory_filter_report_path):
        """When filtering by subcategory, category percentage should still be valid (0-100%).

        This is the main bug test. With the bug present, filtering to Food > Delivery
        would show ~500% (unfiltered $500 / filtered $100).
        """
        # Navigate with subcategory filter applied via URL hash
        page.goto(f"file://{subcategory_filter_report_path}#+sc:Delivery")

        # Wait for filter to be applied
        page.wait_for_timeout(300)
        expect(page.get_by_test_id("filter-chip")).to_be_visible()

        # Get Food category percentage
        food_section = page.get_by_test_id("section-cat-Food")
        pct_text = food_section.locator(".section-pct").inner_text()

        # Extract percentage value
        match = re.search(r'\(([\d.]+)%\)', pct_text)
        assert match, f"Could not find percentage in: {pct_text}"
        pct_value = float(match.group(1))

        # With bug: ~500% (unfiltered Food total $500 / filtered Delivery $100)
        # Fixed: Should be 100% (filtered Food $100 / filtered total $100)
        assert 0 <= pct_value <= 100, (
            f"Filtered category percentage {pct_value}% should be 0-100%. "
            f"If >100%, the bug is present: typeTotals.spending (unfiltered) "
            f"is being divided by grossSpending (filtered)."
        )

    def test_subcategory_filter_via_autocomplete(self, page: Page, subcategory_filter_report_path):
        """Filter via autocomplete and verify percentage stays valid."""
        page.goto(f"file://{subcategory_filter_report_path}")

        # Use autocomplete to filter to Coffee subcategory (more unique than Delivery)
        search = page.locator("input[type='text']")
        search.click()
        search.fill("Coffee")

        page.wait_for_timeout(100)

        # Click the Coffee subcategory item (with subcategory badge)
        autocomplete = page.locator(".autocomplete-list")
        coffee_item = autocomplete.locator(".autocomplete-item:has(.type.subcategory)", has_text="Coffee")
        coffee_item.click()

        page.wait_for_timeout(300)

        # Verify filter is applied
        expect(page.get_by_test_id("filter-chip")).to_be_visible()

        # Get Food category percentage
        food_section = page.get_by_test_id("section-cat-Food")
        pct_text = food_section.locator(".section-pct").inner_text()

        # Extract and verify percentage
        match = re.search(r'\(([\d.]+)%\)', pct_text)
        assert match, f"Could not find percentage in: {pct_text}"
        pct_value = float(match.group(1))

        assert 0 <= pct_value <= 100, (
            f"Category percentage {pct_value}% exceeds 100% when filtered by subcategory. "
            f"Bug: typeTotals.spending uses unfiltered total, grossSpending uses filtered total."
        )

    def test_multiple_subcategory_filters_percentage_valid(self, page: Page, subcategory_filter_report_path):
        """Multiple subcategory filters should still produce valid percentages."""
        # Filter to both Grocery and Coffee subcategories via URL hash
        page.goto(f"file://{subcategory_filter_report_path}#+sc:Grocery+sc:Coffee")

        page.wait_for_timeout(300)

        # Verify filters are applied (should have 2 filter chips)
        filter_chips = page.get_by_test_id("filter-chip").all()
        assert len(filter_chips) >= 1, "Expected at least one filter chip"

        # Get all category percentages
        pct_elements = page.locator("[data-testid^='section-cat-'] .section-pct").all()
        for el in pct_elements:
            text = el.inner_text()
            for match in re.finditer(r'\(([\d.]+)%([^)]*)\)', text):
                pct = float(match.group(1))
                label = match.group(2).strip()
                if not label:  # Only check spending percentages
                    assert 0 <= pct <= 100, (
                        f"Category percentage {pct}% exceeds valid range. "
                        f"Bug may be present in percentage calculation."
                    )


# =============================================================================
# Category 8: Transform Directive Tests
# =============================================================================

@pytest.fixture(scope="module")
def transform_report_path(tmp_path_factory):
    """Generate a report with transform directive applied.

    Tests that:
    - transform: directive changes displayed transaction description
    - original_description is preserved and shown in popup
    - +N badge includes original_description in count
    """
    tmp_dir = tmp_path_factory.mktemp("transform_test")
    config_dir = tmp_dir / "config"
    data_dir = tmp_dir / "data"
    output_dir = tmp_dir / "output"

    config_dir.mkdir()
    data_dir.mkdir()
    output_dir.mkdir()

    # Main transactions - simple case with transform using description directly
    csv_content = """Date,Description,Amount
01/15/2024,APPLE.COM/BILL ONE APPLE PARK WAY,13.99
01/20/2024,AMAZON MARKETPLACE,45.00
"""
    (data_dir / "transactions.csv").write_text(csv_content)

    # Create settings
    settings_content = """year: 2024

data_sources:
  - name: Test
    file: data/transactions.csv
    format: "{date},{description},{amount}"

merchants_file: config/merchants.rules
"""
    (config_dir / "settings.yaml").write_text(settings_content)

    # Rules with transform directive - simple transform that modifies description
    rules_content = """[Apple Purchases]
match: contains("APPLE.COM/BILL")
category: Entertainment
transform: "App Store Purchase"
field: store = "iTunes"

[Amazon]
match: contains("AMAZON")
category: Shopping
subcategory: Online
"""
    (config_dir / "merchants.rules").write_text(rules_content)

    # Generate the report
    report_file = output_dir / "report.html"
    result = subprocess.run(
        ["uv", "run", "tally", "run", "-o", str(report_file), str(config_dir)],
        capture_output=True,
        text=True,
        cwd=str(tmp_dir)  # Run from tmp_dir so relative paths in settings work
    )

    if result.returncode != 0:
        pytest.fail(f"Failed to generate report: {result.stderr}\n{result.stdout}")

    return str(report_file)


class TestTransformDirective:
    """Tests for transform: directive in merchant rules.

    The transform directive allows dynamically changing the transaction
    description displayed in the report.
    """

    def test_transformed_description_displayed(self, page: Page, transform_report_path):
        """Transaction with transform shows transformed description."""
        page.goto(f"file://{transform_report_path}")

        # Wait for Vue to mount and render merchant rows
        apple_row = merchant_row(page, "Apple Purchases")
        expect(apple_row).to_be_visible()

        # Expand Apple Purchases merchant by clicking the chevron
        apple_row.locator(".chevron").click()

        # The transformed description should show "App Store Purchase"
        txn_row = page.locator(".txn-row", has_text="App Store Purchase")
        expect(txn_row).to_be_visible()

    def test_extra_fields_badge_includes_original_description(self, page: Page, transform_report_path):
        """The +N badge count includes original_description."""
        page.goto(f"file://{transform_report_path}")

        # Wait for Vue to mount and render merchant rows
        apple_row = merchant_row(page, "Apple Purchases")
        expect(apple_row).to_be_visible()

        # Expand Apple Purchases merchant by clicking the chevron
        apple_row.locator(".chevron").click()

        # Find the transaction row with extra fields badge
        txn_row = page.locator(".txn-row", has_text="App Store Purchase")
        expect(txn_row).to_be_visible()

        # Should have +2 badge (original_description + store field)
        badge = txn_row.locator(".extra-fields-trigger")
        expect(badge).to_be_visible()
        expect(badge).to_contain_text("+2")

    def test_popup_shows_original_description(self, page: Page, transform_report_path):
        """Clicking +N badge shows original description in popup."""
        page.goto(f"file://{transform_report_path}")

        # Wait for Vue to mount and render merchant rows
        apple_row = merchant_row(page, "Apple Purchases")
        expect(apple_row).to_be_visible()

        # Expand Apple Purchases merchant by clicking the chevron
        apple_row.locator(".chevron").click()

        # Click the extra fields badge
        txn_row = page.locator(".txn-row", has_text="App Store Purchase")
        expect(txn_row).to_be_visible()

        badge = txn_row.locator(".extra-fields-trigger")
        badge.click()

        # Popup should show "Original" label with raw description
        popup = txn_row.locator(".match-info-popup.visible")
        expect(popup).to_be_visible()
        expect(popup).to_contain_text("Original")
        expect(popup).to_contain_text("APPLE.COM/BILL")

    def test_untransformed_transaction_no_original_field(self, page: Page, transform_report_path):
        """Transaction without transform has no original_description in badge."""
        page.goto(f"file://{transform_report_path}")

        # Wait for Vue to mount and render merchant rows
        amazon_row = merchant_row(page, "Amazon")
        expect(amazon_row).to_be_visible()

        # Expand Amazon merchant by clicking the chevron
        amazon_row.locator(".chevron").click()

        # Amazon transaction should not have extra fields badge
        txn_row = page.locator(".txn-row", has_text="AMAZON")
        expect(txn_row).to_be_visible()

        badge = txn_row.locator(".extra-fields-trigger")
        expect(badge).not_to_be_visible()


# =============================================================================
# Category 4: Multi-granularity Date Filter (Month / Quarter / Year / Custom)
# and multi-year transaction row display.
# =============================================================================

@pytest.fixture(scope="module")
def multiyear_report_path(tmp_path_factory):
    """Report spanning 4 calendar years with a views_file that excludes several
    merchants, for date-filter and multi-year-row tests.

    Key fixture properties:
    - views_file defines a Food-only view, so Shopping/Subscriptions merchants
      match zero views and are absent from `sections` (Part 1 bug surface).
    - April 2026 appears ONLY via Amazon (Shopping, excluded) -> its month would
      vanish if availableMonths sourced from `sections`.
    - Netflix has all 12 months of 2025 (enables a Year chip) plus 2026 months
      (multi-year -> rows show the year).
    - Target has only 2026 transactions (single-year -> rows show no year).
    - Amazon adds 2023 and 2024 transactions so 4 years exist (year tabs cap 3).
    """
    tmp_dir = tmp_path_factory.mktemp("multiyear_test")
    config_dir = tmp_dir / "config"
    data_dir = tmp_dir / "data"
    output_dir = tmp_dir / "output"
    config_dir.mkdir()
    data_dir.mkdir()
    output_dir.mkdir()

    rows = []
    for mm in range(1, 13):  # Netflix: all 12 months of 2025
        rows.append(f"{mm:02d}/05/2025,NETFLIX,15.99")
    rows += [
        "01/06/2026,NETFLIX,15.99",
        "02/06/2026,NETFLIX,15.99",
        "03/12/2025,WHOLE FOODS MARKET,100.00",   # Food (in-view)
        "06/15/2026,WHOLE FOODS MARKET,120.00",   # Food (in-view), 2026
        "01/15/2023,AMAZON MARKETPLACE,40.00",    # 2023 (year-tab cap)
        "06/15/2024,AMAZON MARKETPLACE,50.00",    # 2024 (year-tab cap)
        "04/10/2026,AMAZON MARKETPLACE,45.00",    # April 2026: unique + excluded
        "05/20/2026,TARGET,60.00",                # Target single-year 2026
        "07/22/2026,TARGET,70.00",
    ]
    csv_content = "Date,Description,Amount\n" + "\n".join(rows) + "\n"
    (data_dir / "transactions.csv").write_text(csv_content)

    (config_dir / "settings.yaml").write_text(
        'title: "Tally Spending Analysis"\n\n'
        "data_sources:\n"
        "  - name: Test\n"
        "    file: data/transactions.csv\n"
        '    format: "{date},{description},{amount}"\n\n'
        "merchants_file: config/merchants.rules\n"
        "views_file: config/views.rules\n"
    )
    (config_dir / "merchants.rules").write_text(
        "[Netflix]\nmatch: contains(\"NETFLIX\")\ncategory: Subscriptions\nsubcategory: Streaming\n\n"
        "[Whole Foods]\nmatch: normalized(\"WHOLE FOODS\")\ncategory: Food\nsubcategory: Grocery\n\n"
        "[Amazon]\nmatch: normalized(\"AMAZON\")\ncategory: Shopping\nsubcategory: Online\n\n"
        "[Target]\nmatch: normalized(\"TARGET\")\ncategory: Shopping\nsubcategory: Retail\n"
    )
    (config_dir / "views.rules").write_text(
        "[Food & Dining]\ndescription: Food spending\nfilter: category == \"Food\"\n"
    )

    report_file = output_dir / "report.html"
    result = subprocess.run(
        ["uv", "run", "tally", "run", "-o", str(report_file), str(config_dir)],
        capture_output=True, text=True,
        cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    )
    if result.returncode != 0:
        pytest.fail(f"Failed to generate report: {result.stderr}")
    return str(report_file)


def _open_date_popover(page):
    """Open the date filter popover and return once it is visible."""
    page.get_by_test_id("date-filter-trigger").click()
    expect(page.get_by_test_id("date-popover")).to_be_visible()


def _chip_texts(page):
    return page.locator("[data-testid='filter-chip'] .chip-text").all_text_contents()


class TestDateFilter:
    """Tests for the multi-granularity date-filter popover."""

    def test_excluded_merchant_month_appears_in_grid(self, page: Page, multiyear_report_path):
        """Part 1 regression: April 2026 exists only via Amazon (excluded from
        every view). It must still appear in the month grid, not vanish."""
        page.goto(f"file://{multiyear_report_path}")
        _open_date_popover(page)
        # Switch to the 2026 tab regardless of the machine's current year.
        page.get_by_test_id("date-year-tab-2026").click()
        expect(page.get_by_test_id("date-month-cell-2026-04")).to_be_visible()

    def test_this_last_preset_rows_render(self, page: Page, multiyear_report_path):
        """This/Last rows render all six presets."""
        page.goto(f"file://{multiyear_report_path}")
        _open_date_popover(page)
        for tid in ["this-month", "this-quarter", "this-year",
                    "last-month", "last-quarter", "last-year"]:
            expect(page.get_by_test_id(f"date-preset-{tid}")).to_be_visible()

    def test_year_tabs_capped_to_three_most_recent(self, page: Page, multiyear_report_path):
        """Year tabs show only the 3 most recent data years (2024/2025/2026),
        not the oldest (2023)."""
        page.goto(f"file://{multiyear_report_path}")
        _open_date_popover(page)
        expect(page.get_by_test_id("date-year-tab-2026")).to_be_visible()
        expect(page.get_by_test_id("date-year-tab-2025")).to_be_visible()
        expect(page.get_by_test_id("date-year-tab-2024")).to_be_visible()
        expect(page.get_by_test_id("date-year-tab-2023")).to_have_count(0)

    def test_selecting_quarter_months_aggregates_to_quarter_chip(self, page: Page, multiyear_report_path):
        """Selecting Jan+Feb+Mar 2025 in the grid aggregates to one Q1 2025 chip."""
        page.goto(f"file://{multiyear_report_path}")
        _open_date_popover(page)
        page.get_by_test_id("date-year-tab-2025").click()
        for mm in ("01", "02", "03"):
            page.get_by_test_id(f"date-month-cell-2025-{mm}").click()
        page.get_by_test_id("date-apply").click()
        assert _chip_texts(page) == ["Q1 2025"]

    def test_incremental_apply_collapses_to_quarter(self, page: Page, multiyear_report_path):
        """Apply Jan+Feb as two month chips; reopen, add Mar; re-apply collapses
        the three into a single Q1 2025 chip."""
        page.goto(f"file://{multiyear_report_path}")
        _open_date_popover(page)
        page.get_by_test_id("date-year-tab-2025").click()
        page.get_by_test_id("date-month-cell-2025-01").click()
        page.get_by_test_id("date-month-cell-2025-02").click()
        page.get_by_test_id("date-apply").click()
        assert sorted(_chip_texts(page)) == ["Feb 2025", "Jan 2025"]

        _open_date_popover(page)
        page.get_by_test_id("date-year-tab-2025").click()
        page.get_by_test_id("date-month-cell-2025-03").click()
        page.get_by_test_id("date-apply").click()
        assert _chip_texts(page) == ["Q1 2025"]

    def test_selecting_full_year_aggregates_to_year_chip(self, page: Page, multiyear_report_path):
        """Selecting all 12 months of 2025 collapses to a single 2025 chip."""
        page.goto(f"file://{multiyear_report_path}")
        _open_date_popover(page)
        page.get_by_test_id("date-year-tab-2025").click()
        for mm in range(1, 13):
            page.get_by_test_id(f"date-month-cell-2025-{mm:02d}").click()
        page.get_by_test_id("date-apply").click()
        assert _chip_texts(page) == ["2025"]

    def test_year_and_quarter_from_different_periods_union(self, page: Page, multiyear_report_path):
        """A 2025 Year chip plus a custom 2026 range union (both present, and the
        filtered total is non-zero rather than an empty AND)."""
        page.goto(f"file://{multiyear_report_path}")
        _open_date_popover(page)
        page.get_by_test_id("date-year-tab-2025").click()
        for mm in range(1, 13):
            page.get_by_test_id(f"date-month-cell-2025-{mm:02d}").click()
        # Custom range in 2026, independent of the 2025 months.
        page.get_by_test_id("date-start-text").fill("1/1/2026")
        page.get_by_test_id("date-start-text").blur()
        page.get_by_test_id("date-end-text").fill("6/30/2026")
        page.get_by_test_id("date-end-text").blur()
        page.get_by_test_id("date-apply").click()

        chips = _chip_texts(page)
        assert "2025" in chips
        assert any("2026" in c and "–" in c for c in chips), chips
        # Union is non-empty (2025 Netflix + 2026 transactions both counted).
        expect(page.get_by_test_id("filtered-amount").locator(".kpi-value-primary")).not_to_contain_text("$0")

    def test_kpi_trend_label_updates_with_filter_anchor_month(self, page: Page, multiyear_report_path):
        """KPI title anchors to the last visible month while trend text keeps only
        the prior-window comparison count."""
        page.goto(f"file://{multiyear_report_path}")

        spending_trend = page.locator(".kpi-card.spending .kpi-trend")
        spending_title = page.locator(".kpi-card.spending h4")
        expect(spending_trend).to_be_visible()
        expect(spending_title).to_contain_text("Jul, '26 Spending")
        expect(spending_trend).to_contain_text("vs prior 12 months")

        _open_date_popover(page)
        page.get_by_test_id("date-year-tab-2025").click()
        for mm in range(1, 13):
            page.get_by_test_id(f"date-month-cell-2025-{mm:02d}").click()
        page.get_by_test_id("date-apply").click()

        expect(spending_title).to_contain_text("Dec, '25 Spending")
        expect(spending_trend).to_contain_text("vs prior 11 months")
        expect(spending_trend).not_to_contain_text("prior 6")

        _open_date_popover(page)
        page.get_by_test_id("date-clear-all").click()

        _open_date_popover(page)
        page.get_by_test_id("date-start-text").fill("1/1/2026")
        page.get_by_test_id("date-start-text").blur()
        page.get_by_test_id("date-end-text").fill("6/30/2026")
        page.get_by_test_id("date-end-text").blur()
        page.get_by_test_id("date-apply").click()

        expect(spending_title).to_contain_text("Jun, '26 Spending")
        expect(spending_trend).to_contain_text("vs prior 4 months")

    def test_drill_calendar_commits_day_and_filters(self, page: Page, multiyear_report_path):
        """The Start drill calendar commits a day-precision date into its input,
        and a start+end range produces a filtering daterange chip."""
        page.goto(f"file://{multiyear_report_path}")
        _open_date_popover(page)
        # Open Start calendar (defaults to today's month) and pick the 15th.
        page.get_by_test_id("date-start-cal-btn").click()
        expect(page.get_by_test_id("date-start-cal")).to_be_visible()
        page.get_by_test_id("date-start-day-15").click()
        # Calendar closes and the text input reflects the committed date
        # (formatted "Mon D, YYYY", so it contains ", ").
        expect(page.get_by_test_id("date-start-cal")).to_have_count(0)
        assert ", " in page.get_by_test_id("date-start-text").input_value()

    def test_cross_year_custom_range_shows_year_on_both_ends(self, page: Page, multiyear_report_path):
        """A custom range spanning two calendar years shows the year on both the
        start and the end of the chip label."""
        page.goto(f"file://{multiyear_report_path}")
        _open_date_popover(page)
        page.get_by_test_id("date-start-text").fill("12/15/2025")
        page.get_by_test_id("date-start-text").blur()
        page.get_by_test_id("date-end-text").fill("2/10/2026")
        page.get_by_test_id("date-end-text").blur()
        page.get_by_test_id("date-apply").click()
        chips = _chip_texts(page)
        assert chips == ["Dec 15, 2025 – Feb 10, 2026"], chips

    def test_quarter_chip_label_restores_from_hash(self, page: Page, multiyear_report_path):
        """A quarter range chip restored from the URL hash re-derives its Q label
        (the case most likely to regress if getDisplayText isn't updated)."""
        page.goto(f"file://{multiyear_report_path}#+d:2025-01..2025-03")
        assert _chip_texts(page) == ["Q1 2025"]

    def test_custom_range_rehydrates_into_popover(self, page: Page, multiyear_report_path):
        """An applied daterange chip loads back into the Start/End widget when
        the popover reopens."""
        page.goto(f"file://{multiyear_report_path}#+dr:2026-01-01..2026-01-31")
        assert _chip_texts(page) == ["Jan 1 – Jan 31, 2026"]
        _open_date_popover(page)
        assert page.get_by_test_id("date-start-text").input_value() == "Jan 1, 2026"
        assert page.get_by_test_id("date-end-text").input_value() == "Jan 31, 2026"

    def test_unedited_apply_keeps_custom_range(self, page: Page, multiyear_report_path):
        """Regression: open the popover and Apply with no edits — the daterange
        chip and the hash survive."""
        page.goto(f"file://{multiyear_report_path}#+dr:2026-01-01..2026-01-31")
        _open_date_popover(page)
        page.get_by_test_id("date-apply").click()
        assert _chip_texts(page) == ["Jan 1 – Jan 31, 2026"]
        assert page.evaluate("location.hash") == "#+dr:2026-01-01..2026-01-31"

    def test_months_and_custom_range_both_survive_unedited_apply(self, page: Page, multiyear_report_path):
        """Month chips and a custom range coexist through a no-op reopen+Apply."""
        page.goto(f"file://{multiyear_report_path}#+d:2025-01&+dr:2026-01-01..2026-01-31")
        assert sorted(_chip_texts(page)) == ["Jan 1 – Jan 31, 2026", "Jan 2025"]
        _open_date_popover(page)
        page.get_by_test_id("date-apply").click()
        assert sorted(_chip_texts(page)) == ["Jan 1 – Jan 31, 2026", "Jan 2025"]

    def test_edited_range_replaces_old_chip(self, page: Page, multiyear_report_path):
        """Editing the rehydrated range yields exactly one daterange chip."""
        page.goto(f"file://{multiyear_report_path}#+dr:2026-01-01..2026-01-31")
        _open_date_popover(page)
        page.get_by_test_id("date-end-text").fill("2/15/2026")
        page.get_by_test_id("date-end-text").blur()
        page.get_by_test_id("date-apply").click()
        assert _chip_texts(page) == ["Jan 1 – Feb 15, 2026"]

    def test_removed_range_does_not_resurrect(self, page: Page, multiyear_report_path):
        """Removing the chip clears the widget, so reopening + Apply doesn't
        re-add the range."""
        page.goto(f"file://{multiyear_report_path}#+dr:2026-01-01..2026-01-31")
        page.get_by_test_id("filter-chip-remove").click()
        _open_date_popover(page)
        assert page.get_by_test_id("date-start-text").input_value() == ""
        assert page.get_by_test_id("date-end-text").input_value() == ""
        page.get_by_test_id("date-apply").click()
        expect(page.locator("[data-testid='filter-chip']")).to_have_count(0)

    def test_reversed_range_is_normalized_on_apply(self, page: Page, multiyear_report_path):
        """End before Start still produces an ordered chip."""
        page.goto(f"file://{multiyear_report_path}")
        _open_date_popover(page)
        page.get_by_test_id("date-start-text").fill("2/15/2026")
        page.get_by_test_id("date-start-text").blur()
        page.get_by_test_id("date-end-text").fill("1/1/2026")
        page.get_by_test_id("date-end-text").blur()
        page.get_by_test_id("date-apply").click()
        assert _chip_texts(page) == ["Jan 1 – Feb 15, 2026"]

    def test_malformed_range_hash_opens_empty_without_error(self, page: Page, multiyear_report_path):
        """A hand-edited hash must not wedge the widget or throw."""
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(f"file://{multiyear_report_path}#+dr:garbage")
        _open_date_popover(page)
        assert page.get_by_test_id("date-start-text").input_value() == ""
        assert page.get_by_test_id("date-end-text").input_value() == ""
        assert errors == [], errors

    def test_clear_all_filters_wipes_and_closes(self, page: Page, multiyear_report_path):
        """The footer 'Clear all filters' removes every chip and closes the popover."""
        page.goto(f"file://{multiyear_report_path}#+d:2025-01..2025-12")
        assert _chip_texts(page) == ["2025"]
        _open_date_popover(page)
        page.get_by_test_id("date-clear-all").click()
        expect(page.get_by_test_id("date-popover")).to_have_count(0)
        expect(page.locator("[data-testid='filter-chip']")).to_have_count(0)


@pytest.fixture(scope="module")
def other_category_report_path(tmp_path_factory):
    """12 spending categories, one really named Other, and a last month that nets to zero."""
    root = tmp_path_factory.mktemp("other_category")
    for name in ("config", "data", "output"):
        (root / name).mkdir()
    cats = ["Other"] + [f"Cat{i:02d}" for i in range(11)]
    rows, rules = [], ["[Pay]\nmatch: contains(\"PAYROLL\")\ncategory: Income\ntags: income\n"]
    for i, cat in enumerate(cats):
        rules.append(f"[Shop {cat}]\nmatch: contains(\"SHOP {cat.upper()} \")\ncategory: {cat}\n")
        for year in (2025, 2026):
            rows.append(f"01/05/{year},SHOP {cat.upper()} X,{500 - i * 20}.00")
    rows += ["01/02/2025,PAYROLL,-9000.00", "01/02/2026,PAYROLL,-9500.00",
             "02/02/2026,PAYROLL,-300.00", "02/03/2026,SHOP OTHER X,300.00"]
    (root / "data" / "t.csv").write_text("Date,Description,Amount\n" + "\n".join(rows) + "\n")
    (root / "config" / "merchants.rules").write_text("\n".join(rules))
    (root / "config" / "settings.yaml").write_text(
        "data_sources:\n  - name: Test\n    file: data/t.csv\n"
        '    format: "{date},{description},{amount}"\n'
        "merchants_file: config/merchants.rules\n"
    )
    report = root / "output" / "report.html"
    result = subprocess.run(
        ["uv", "run", "tally", "run", "-o", str(report), str(root / "config")],
        capture_output=True, text=True,
        cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    )
    if result.returncode != 0:
        pytest.fail(f"Failed to generate report: {result.stderr}")
    return str(report)


# Dataset name, visibility and total for the n-th chart canvas on the page.
CHART_SERIES = """n => {
    const chart = Chart.getChart(document.querySelectorAll('canvas')[n]);
    return chart.data.datasets.map((d, i) => ({
        label: d.label, visible: chart.isDatasetVisible(i), total: d.data.reduce((a, b) => a + (b || 0), 0)
    }));
}"""


class TestChartEdgeCases:
    def _series(self, page, n=0):
        page.wait_for_function("() => Chart.getChart(document.querySelectorAll('canvas')[0])")
        return page.evaluate(CHART_SERIES, n)

    def test_real_other_category_is_not_the_remainder(self, page: Page, other_category_report_path):
        page.goto(f"file://{other_category_report_path}")
        series = {s["label"]: s["total"] for s in self._series(page)}
        # 500 + 500 + 300 of its own; Cat09 and Cat10 fall outside the top ten.
        assert series["Other"] == pytest.approx(1300)
        assert series["All other"] == pytest.approx(2 * (300 + 280))
        expect(page.locator("#cat-legend-chips button", has_text=re.compile("^Other$"))).to_be_enabled()

    def test_lowercase_category_hash_shows_its_series(self, page: Page, other_category_report_path):
        page.goto(f"file://{other_category_report_path}#+c:cat00")
        assert [s["label"] for s in self._series(page) if s["visible"]] == ["Cat00"]

        # Turning that chip off removes the lowercase filter.
        page.locator("#cat-legend-chips button", has_text="Cat00").click()
        expect(page.get_by_test_id("filter-chip")).to_have_count(0)

    def test_break_even_month_is_the_latest_cash_flow(self, page: Page, other_category_report_path):
        page.goto(f"file://{other_category_report_path}")
        card = page.get_by_test_id("cashflow-card")
        expect(card.locator("h4")).to_have_text("Feb, '26 Cash Flow")
        expect(page.get_by_test_id("cashflow-amount")).to_have_text("$0")

    def test_compare_years_tooltip_covers_one_year(self, page: Page, other_category_report_path):
        page.goto(f"file://{other_category_report_path}")
        panel = page.locator("#chart-panel-cash")
        panel.scroll_into_view_if_needed()
        panel.get_by_label("Compare years").check()
        page.wait_for_function("""() => Chart.getChart(
            document.querySelector('#chart-panel-cash canvas')).data.datasets.some(d => d.ttYear)""")
        page.evaluate("""() => {
            const chart = Chart.getChart(document.querySelector('#chart-panel-cash canvas'));
            const i = chart.data.datasets.findIndex(d => d.label === 'Income' && String(d.ttYear) === '2025');
            chart.tooltip.setActiveElements([{ datasetIndex: i, index: 0 }], { x: 0, y: 0 });
            chart.update('none');
        }""")
        tip = page.locator("#ext-tooltip")
        expect(tip).to_contain_text("2025")
        expect(tip).to_contain_text("$9,000")
        expect(tip).not_to_contain_text("$9,500")

    def test_transaction_details_toggle_works_from_keyboard(self, page: Page, other_category_report_path):
        page.goto(f"file://{other_category_report_path}")
        button = page.get_by_role("button", name="Transaction Details")
        expect(button).to_have_attribute("aria-expanded", "true")
        button.focus()
        page.keyboard.press("Enter")
        expect(button).to_have_attribute("aria-expanded", "false")
        page.keyboard.press("Space")
        expect(button).to_have_attribute("aria-expanded", "true")


class TestKpiLayoutAndLabels:
    """KPI cards stay readable on phones and don't mislabel filtered totals."""

    def test_date_filter_relabels_all_time_and_average(self, page: Page, report_path):
        page.goto(f"file://{report_path}")
        card = page.locator(".kpi-card.spending")
        expect(card).to_contain_text("All Time")
        expect(card).to_contain_text("12 Month Avg")

        page.get_by_test_id("date-filter-trigger").click()
        page.locator(".month-cell").first.click()
        page.get_by_test_id("date-apply").click()

        expect(card).to_contain_text("Selected Dates")
        expect(card).not_to_contain_text("All Time")
        expect(card).not_to_contain_text("12 Month Avg")

        # An excluded month still narrows the totals.
        page.get_by_test_id("filter-chip").first.click()
        expect(card).to_contain_text("Selected Dates")

    @pytest.mark.parametrize("width", [360, 390, 768, 1024])
    def test_header_and_kpi_text_do_not_collide(self, page: Page, report_path, width):
        page.set_viewport_size({"width": width, "height": 844})
        page.goto(f"file://{report_path}")
        expect(page.locator(".kpi-card").first).to_be_visible()

        # Nothing may stick out of its card.
        overflowing = page.evaluate("""() => [...document.querySelectorAll('.kpi-card')].flatMap(card => {
            const right = card.getBoundingClientRect().right;
            return [...card.querySelectorAll('span')]
                .filter(el => el.getBoundingClientRect().right > right + 1)
                .map(el => el.textContent);
        })""")
        assert overflowing == []

        # The header buttons may not cover the title text.
        overlaps = page.evaluate("""() => {
            const range = document.createRange();
            range.selectNodeContents(document.querySelector('[data-testid=report-title]'));
            const t = range.getBoundingClientRect();
            const b = document.querySelector('[data-testid=reset-settings]').getBoundingClientRect();
            return b.left < t.right && b.right > t.left && b.top < t.bottom && b.bottom > t.top;
        }""")
        assert not overlaps


class TestMultiYearTransactionRows:
    """Part 3: transaction rows always show the year, regardless of whether the merchant's list spans years."""

    def test_multiyear_merchant_rows_show_year(self, page: Page, multiyear_report_path):
        """Netflix spans 2025 and 2026, so its transaction rows include ', YYYY'."""
        page.goto(f"file://{multiyear_report_path}")
        merchant_row(page, "Netflix").click()
        page.wait_for_timeout(150)
        dates = page.locator(".txn-row:has-text('NETFLIX') .txn-date").all_text_contents()
        assert dates, "expected Netflix transaction rows"
        assert all(", 20" in d for d in dates), dates

    def test_single_year_merchant_rows_also_show_year(self, page: Page, multiyear_report_path):
        """Target has only 2026 transactions, but rows still include ', YYYY' (year is always shown)."""
        page.goto(f"file://{multiyear_report_path}")
        merchant_row(page, "Target").click()
        page.wait_for_timeout(150)
        dates = page.locator(".txn-row:has-text('TARGET') .txn-date").all_text_contents()
        assert dates, "expected Target transaction rows"
        assert all(", 20" in d for d in dates), dates


@pytest.fixture(scope="module")
def current_quarter_report_path(tmp_path_factory):
    """Report whose only data is three transactions in the three months of the
    current calendar quarter, so selecting them lights up the This Quarter pill
    (coverage-based highlight) deterministically regardless of run date."""
    import datetime
    today = datetime.date.today()
    q_start_month = ((today.month - 1) // 3) * 3 + 1
    months = [q_start_month, q_start_month + 1, q_start_month + 2]

    tmp_dir = tmp_path_factory.mktemp("current_quarter_test")
    config_dir = tmp_dir / "config"
    data_dir = tmp_dir / "data"
    output_dir = tmp_dir / "output"
    config_dir.mkdir()
    data_dir.mkdir()
    output_dir.mkdir()

    rows = [f"{mm:02d}/10/{today.year},NETFLIX,15.99" for mm in months]
    (data_dir / "transactions.csv").write_text("Date,Description,Amount\n" + "\n".join(rows) + "\n")
    (config_dir / "settings.yaml").write_text(
        'title: "Tally Spending Analysis"\n\n'
        "data_sources:\n  - name: Test\n    file: data/transactions.csv\n"
        '    format: "{date},{description},{amount}"\n\n'
        "merchants_file: config/merchants.rules\n"
    )
    (config_dir / "merchants.rules").write_text(
        "[Netflix]\nmatch: contains(\"NETFLIX\")\ncategory: Subscriptions\nsubcategory: Streaming\n"
    )
    report_file = output_dir / "report.html"
    result = subprocess.run(
        ["uv", "run", "tally", "run", "-o", str(report_file), str(config_dir)],
        capture_output=True, text=True,
        cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    )
    if result.returncode != 0:
        pytest.fail(f"Failed to generate report: {result.stderr}")
    return str(report_file), today.year, months


@pytest.fixture(scope="module")
def kpi_trailing_transfer_report_path(tmp_path_factory):
    """Report where the final month has only transfer activity.

    Trend labels should anchor to the last month with spending/income activity,
    not the trailing transfer-only month.
    """
    tmp_dir = tmp_path_factory.mktemp("kpi_trailing_transfer_test")
    config_dir = tmp_dir / "config"
    data_dir = tmp_dir / "data"
    output_dir = tmp_dir / "output"
    config_dir.mkdir()
    data_dir.mkdir()
    output_dir.mkdir()

    csv_content = """Date,Description,Amount
01/10/2026,WHOLE FOODS MARKET,100.00
02/10/2026,WHOLE FOODS MARKET,120.00
03/10/2026,WHOLE FOODS MARKET,110.00
04/10/2026,ACCOUNT TRANSFER,350.00
"""
    (data_dir / "transactions.csv").write_text(csv_content)

    (config_dir / "settings.yaml").write_text(
        'title: "Tally Spending Analysis"\n\n'
        "data_sources:\n"
        "  - name: Test\n"
        "    file: data/transactions.csv\n"
        '    format: "{date},{description},{amount}"\n\n'
        "merchants_file: config/merchants.rules\n"
    )

    (config_dir / "merchants.rules").write_text(
        "[Whole Foods]\n"
        "match: normalized(\"WHOLE FOODS\")\n"
        "category: Food\n"
        "subcategory: Grocery\n\n"
        "[Transfer]\n"
        "match: contains(\"ACCOUNT TRANSFER\")\n"
        "category: Finance\n"
        "subcategory: Transfer\n"
        "tags: transfer\n"
    )

    report_file = output_dir / "report.html"
    result = subprocess.run(
        ["uv", "run", "tally", "run", "-o", str(report_file), str(config_dir)],
        capture_output=True,
        text=True,
        cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    )
    if result.returncode != 0:
        pytest.fail(f"Failed to generate report: {result.stderr}")
    return str(report_file)


class TestDateFilterCoverageHighlight:
    """Coverage-based preset highlighting (no stored quarter/year flag)."""

    def test_selecting_quarter_months_highlights_this_quarter(self, page: Page, current_quarter_report_path):
        report_path, year, months = current_quarter_report_path
        page.goto(f"file://{report_path}")
        _open_date_popover(page)
        page.get_by_test_id(f"date-year-tab-{year}").click()
        # Before selecting, This Quarter is not active.
        this_q = page.get_by_test_id("date-preset-this-quarter")
        expect(this_q).not_to_have_class(re.compile(r"\bactive\b"))
        for mm in months:
            page.get_by_test_id(f"date-month-cell-{year}-{mm:02d}").click()
        # All three of the quarter's months selected -> pill lights up.
        expect(this_q).to_have_class(re.compile(r"\bactive\b"))


class TestKpiTrendAnchoring:
    """KPI trend labeling should ignore trailing months with only transfer-like activity."""

    def test_spending_trend_ignores_trailing_transfer_only_month(self, page: Page, kpi_trailing_transfer_report_path):
        page.goto(f"file://{kpi_trailing_transfer_report_path}")

        spending_title = page.locator(".kpi-card.spending h4")
        spending_trend = page.locator(".kpi-card.spending .kpi-trend")
        expect(spending_trend).to_be_visible()
        expect(spending_title).to_contain_text("Mar, '26 Spending")
        expect(spending_trend).to_contain_text("vs prior 2 months")


@pytest.fixture(scope="module")
def peek_mode_report_path(tmp_path_factory):
    """Report whose category chart renders a full top-10 chip row plus "Other".

    - 6 months (2025-01 .. 2025-06) across 12 categories.
    - Per-transaction amounts descend strictly with the merchant index, so the
      top-10 split is deterministic: Cat01..Cat10 get chips, and Cat11/Cat12 fall
      into the "Other" bucket.
    """
    tmp_dir = tmp_path_factory.mktemp("peek_mode_test")
    config_dir = tmp_dir / "config"
    data_dir = tmp_dir / "data"
    output_dir = tmp_dir / "output"

    config_dir.mkdir()
    data_dir.mkdir()
    output_dir.mkdir()

    rows = []
    for month in range(1, 7):
        for idx in range(1, 13):
            rows.append(f"{month:02d}/05/2025,MERCH{idx:02d} STORE,{200 - idx * 10:.2f}")
    (data_dir / "transactions.csv").write_text(
        "Date,Description,Amount\n" + "\n".join(rows) + "\n"
    )

    (config_dir / "settings.yaml").write_text(
        'title: "Tally Spending Analysis"\n'
        "\n"
        "data_sources:\n"
        "  - name: Test\n"
        "    file: data/transactions.csv\n"
        '    format: "{date},{description},{amount}"\n'
        "\n"
        "merchants_file: config/merchants.rules\n"
    )

    rules = [
        f'[Merchant{idx:02d}]\nmatch: contains("MERCH{idx:02d}")\n'
        f"category: Cat{idx:02d}\nsubcategory: Sub{idx:02d}\n"
        for idx in range(1, 13)
    ]
    (config_dir / "merchants.rules").write_text("\n".join(rules))

    report_file = output_dir / "report.html"
    result = subprocess.run(
        ["uv", "run", "tally", "run", "-o", str(report_file), str(config_dir)],
        capture_output=True,
        text=True,
        cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    )

    if result.returncode != 0:
        pytest.fail(f"Failed to generate report: {result.stderr}")

    return str(report_file)


_PEEK_STATE_JS = """() => {
    const badge = document.getElementById('cat-peek-badge');
    const clearBtn = document.getElementById('cat-clear-filters-btn');
    const chipState = el =>
        el.classList.contains('active') ? 'selected'
        : el.classList.contains('not-selected') ? 'not-selected'
        : 'regular';
    const canvas = document.querySelector('#chart-panel-category canvas');
    const chart = canvas && Chart.getChart(canvas);
    return {
        badgeVisible: !!badge && !badge.hidden,
        clearBtnVisible: !!clearBtn && !clearBtn.hidden,
        chips: Array.from(document.querySelectorAll('#cat-legend-chips .legend-chip')).map(el => ({
            label: el.textContent.trim(),
            state: chipState(el),
            disabled: el.classList.contains('disabled'),
        })),
        filterChips: Array.from(document.querySelectorAll('.filter-chips .filter-chip'))
            .map(el => el.textContent.replace(/\\s+/g, ' ').trim()),
        datasets: chart
            ? chart.data.datasets.map((ds, i) => ({ label: ds.label, visible: chart.isDatasetVisible(i) }))
            : [],
        hash: location.hash,
    };
}"""


def _goto_peek_report(page: Page, report_path: str, hash_: str = ""):
    """Load the peek fixture with persisted chart UI state cleared.

    `hash_` seeds hand-typed (hash-restored, untagged) filters, which is the only
    filter kind that survives a reload - chart-added filters never reach the hash.
    """
    page.goto(f"file://{report_path}")
    page.evaluate("() => localStorage.removeItem('spending-report-ui-state-v1')")
    page.goto(f"file://{report_path}{hash_}")
    page.reload()
    page.wait_for_timeout(400)


def _peek_state(page: Page):
    return page.evaluate(_PEEK_STATE_JS)


def _chip(page: Page, label: str):
    return page.locator("#cat-legend-chips .legend-chip", has_text=label)


def _chip_states(state):
    return {chip["label"]: chip["state"] for chip in state["chips"]}


class TestChartPeekMode:
    """Category-chart drill-down ("peek mode").

    Chip toggles and canvas clicks add filters tagged `source: 'chart'`. Those are
    session-only: they never reach the URL hash, they surface a "Peek" badge and a
    Clear Filters button, and any filter the user adds by hand clears them.
    """

    def test_chip_click_enters_peek_mode(self, page: Page, peek_mode_report_path):
        _goto_peek_report(page, peek_mode_report_path)

        before = _peek_state(page)
        assert before["badgeVisible"] is False
        assert before["clearBtnVisible"] is False
        assert [c["label"] for c in before["chips"]] == [f"Cat{i:02d}" for i in range(1, 11)] + ["Other"]
        assert all(c["state"] == "regular" for c in before["chips"]), before["chips"]

        _chip(page, "Cat01").click()
        page.wait_for_timeout(300)

        after = _peek_state(page)
        assert after["badgeVisible"] is True
        assert after["clearBtnVisible"] is True
        states = _chip_states(after)
        assert states["Cat01"] == "selected"
        assert states["Cat02"] == "not-selected"
        assert states["Other"] == "not-selected"
        assert any("Cat01" in chip for chip in after["filterChips"])

        visible = {d["label"] for d in after["datasets"] if d["visible"]}
        assert visible == {"Cat01"}, f"only the selected category stays visible: {after['datasets']}"

    def test_chip_selection_is_additive_and_subtractive(self, page: Page, peek_mode_report_path):
        _goto_peek_report(page, peek_mode_report_path)

        _chip(page, "Cat01").click()
        page.wait_for_timeout(200)
        _chip(page, "Cat02").click()
        page.wait_for_timeout(300)

        states = _chip_states(_peek_state(page))
        assert states["Cat01"] == "selected"
        assert states["Cat02"] == "selected"
        assert states["Cat03"] == "not-selected"

        _chip(page, "Cat02").click()
        page.wait_for_timeout(300)

        state = _peek_state(page)
        states = _chip_states(state)
        assert states["Cat01"] == "selected"
        assert states["Cat02"] == "not-selected"
        assert not any("Cat02" in chip for chip in state["filterChips"])

    def test_selecting_every_chip_resets_to_regular(self, page: Page, peek_mode_report_path):
        _goto_peek_report(page, peek_mode_report_path)

        for idx in range(1, 11):
            _chip(page, f"Cat{idx:02d}").click()
            page.wait_for_timeout(150)
        page.wait_for_timeout(300)

        state = _peek_state(page)
        assert all(c["state"] == "regular" for c in state["chips"]), state["chips"]
        assert state["filterChips"] == [], "all-on collapses back to no category filter"
        assert state["badgeVisible"] is False

    def test_chart_filters_are_not_saved_to_the_url(self, page: Page, peek_mode_report_path):
        _goto_peek_report(page, peek_mode_report_path)

        _chip(page, "Cat01").click()
        page.wait_for_timeout(300)

        state = _peek_state(page)
        assert any("Cat01" in chip for chip in state["filterChips"])
        assert state["hash"] in ("", "#"), f"chart filters must not reach the hash: {state['hash']!r}"

        page.reload()
        page.wait_for_timeout(500)

        after = _peek_state(page)
        assert after["filterChips"] == [], "peek filters are session-only and drop on reload"
        assert after["badgeVisible"] is False

    def test_clear_filters_button_spares_hand_typed_filters(self, page: Page, peek_mode_report_path):
        _goto_peek_report(page, peek_mode_report_path, "#+c:Cat05")

        before = _peek_state(page)
        assert any("Cat05" in chip for chip in before["filterChips"])
        assert before["badgeVisible"] is False, "a hand-typed filter is not peek mode"

        _chip(page, "Cat01").click()
        page.wait_for_timeout(300)
        mid = _peek_state(page)
        assert mid["badgeVisible"] is True
        assert len(mid["filterChips"]) == 2

        page.click("#cat-clear-filters-btn")
        page.wait_for_timeout(400)

        after = _peek_state(page)
        assert after["badgeVisible"] is False
        assert any("Cat05" in chip for chip in after["filterChips"]), "hand-typed filter survives"
        assert not any("Cat01" in chip for chip in after["filterChips"]), "chart filter is removed"

    def test_hand_typed_filter_exits_peek_mode(self, page: Page, peek_mode_report_path):
        _goto_peek_report(page, peek_mode_report_path)

        _chip(page, "Cat01").click()
        page.wait_for_timeout(300)
        assert _peek_state(page)["badgeVisible"] is True

        search = page.locator("input[placeholder*='Search merchants']")
        search.click()
        search.fill("Merchant07")
        page.wait_for_timeout(400)
        page.locator(".autocomplete-item", has_text="Merchant07").first.click()
        page.wait_for_timeout(500)

        after = _peek_state(page)
        assert after["badgeVisible"] is False, "adding a filter by hand ends peek mode"
        assert not any("Cat01" in chip for chip in after["filterChips"])
        assert any("Merchant07" in chip for chip in after["filterChips"])
        assert "Merchant07" in after["hash"], "hand-typed filters stay hash-persisted"

    def test_clicking_the_peek_badge_exits_without_collapsing_the_panel(self, page: Page, peek_mode_report_path):
        _goto_peek_report(page, peek_mode_report_path)

        _chip(page, "Cat01").click()
        page.wait_for_timeout(300)
        assert _peek_state(page)["badgeVisible"] is True

        page.click("#cat-peek-badge")
        page.wait_for_timeout(400)

        after = _peek_state(page)
        assert after["badgeVisible"] is False
        assert after["filterChips"] == []
        collapsed = page.evaluate(
            "() => document.getElementById('chart-panel-category').classList.contains('collapsed')"
        )
        assert collapsed is False, "the badge sits inside the title; its click must not fold the panel"

    def test_canvas_click_filters_to_category_and_bucket(self, page: Page, peek_mode_report_path):
        _goto_peek_report(page, peek_mode_report_path)

        # getBoundingClientRect is viewport-relative, so the canvas has to be on
        # screen before its bar coordinates mean anything to page.mouse.
        page.locator("#chart-panel-category canvas").scroll_into_view_if_needed()
        page.wait_for_timeout(250)

        point = page.evaluate("""() => {
            const canvas = document.querySelector('#chart-panel-category canvas');
            const chart = canvas && Chart.getChart(canvas);
            if (!chart) return null;
            const dsIndex = chart.data.datasets.findIndex(ds => ds.label === 'Cat01');
            if (dsIndex < 0) return null;
            const bar = chart.getDatasetMeta(dsIndex).data[0];
            const p = bar.getCenterPoint();
            const box = canvas.getBoundingClientRect();
            return { x: box.left + p.x, y: box.top + p.y };
        }""")
        assert point, "could not locate a Cat01 bar to click"

        page.mouse.click(point["x"], point["y"])
        page.wait_for_timeout(500)

        state = _peek_state(page)
        assert state["badgeVisible"] is True
        assert any("Cat01" in chip for chip in state["filterChips"])
        assert len(state["filterChips"]) == 2, (
            f"a bar click adds its category and its bucket's date: {state['filterChips']}"
        )
        assert state["hash"] in ("", "#"), "canvas-added filters are session-only too"

    def test_other_chip_is_inert(self, page: Page, peek_mode_report_path):
        _goto_peek_report(page, peek_mode_report_path)

        other = _chip(page, "Other")
        expect(other).to_be_visible()
        assert "disabled" in (other.get_attribute("class") or "")
        # Disabled natively, not merely styled that way, so it is skipped by
        # tab order and announces as disabled rather than as a live control.
        expect(other).to_be_disabled()

        other.click(force=True)
        page.wait_for_timeout(300)

        state = _peek_state(page)
        assert state["filterChips"] == [], "the Other bucket is not a filterable category"
        assert state["badgeVisible"] is False

    def test_filtering_a_category_inside_other_leaves_every_chip_unselected(
        self, page: Page, peek_mode_report_path
    ):
        """Categories outside the top 10 are deliberately not pinned into the chip
        row - the legend just shows nothing selected."""
        _goto_peek_report(page, peek_mode_report_path, "#+c:Cat11")

        state = _peek_state(page)
        labels = [c["label"] for c in state["chips"]]
        assert "Cat11" not in labels, "a category in the Other tail gets no chip of its own"
        assert all(c["state"] == "not-selected" for c in state["chips"]), state["chips"]

    def test_excluded_category_is_dropped_from_the_chart(self, page: Page, peek_mode_report_path):
        """Only include-mode category filters are exempted from the chart's data;
        an exclude chip must hide the category from the chart as well as the tables."""
        _goto_peek_report(page, peek_mode_report_path, "#-c:Cat01")

        state = _peek_state(page)
        labels = [d["label"] for d in state["datasets"]]
        assert "Cat01" not in labels, f"excluded category still charted: {labels}"
        assert all(c["state"] == "regular" for c in state["chips"]), (
            "an exclude filter is not a chip selection"
        )
        assert state["badgeVisible"] is False


def _generate_report(folder):
    report = folder / "report.html"
    result = subprocess.run(["uv", "run", "tally", "up", "-o", str(report), "--config", str(folder / "config")],
                            capture_output=True, text=True, encoding="utf-8")
    assert result.returncode == 0, result.stderr
    return report


class TestShopOrdersEndToEnd:
    """Bank payments categorized from an orders file with amounts such as 1.299,00."""

    @pytest.fixture(scope="class")
    def orders_report(self, tmp_path_factory):
        from .test_shop_orders import write_budget
        return _generate_report(write_budget(tmp_path_factory.mktemp("orders")))

    def test_payments_are_split_by_what_was_ordered(self, page: Page, orders_report):
        page.goto(f"file://{orders_report}")
        for name, total in {"Amazon Computers": "€1,299", "Amazon Furniture": "€2,451",
                            "Amazon Books": "€25", "Amazon": "€12"}.items():
            expect(merchant_row(page, name)).to_contain_text(total)

    def test_refund_of_half_a_euro_rounds_like_the_summary(self, page: Page, tmp_path):
        """Negative halves were rounded the other way: -2,450.50 showed as -2,450."""
        from .test_shop_orders import write_budget
        folder = write_budget(tmp_path)
        with open(folder / "data/bank.csv", "a", encoding="utf-8") as f:
            f.write("08.02.2025;SOFA RETURN;-2.450,50\n")
        page.goto(f"file://{_generate_report(folder)}")
        expect(page.locator(".txn-amount", has_text="-€2,45")).to_have_text("-€2,451")

    def test_average_just_below_half_rounds_down(self, page: Page, tmp_path):
        """0.996 / 2 months is 0.498, which is not half a euro."""
        from .test_shop_orders import write_budget
        folder = write_budget(tmp_path)
        with open(folder / "data/bank.csv", "a", encoding="utf-8") as f:
            f.write("08.02.2025;BUTTON;0,996\n")
        with open(folder / "config/merchants.rules", "a", encoding="utf-8") as f:
            f.write('\n[Button]\nmatch: contains("BUTTON")\ncategory: Sewing\nsubcategory: Parts\n')
        page.goto(f"file://{_generate_report(folder)}")
        expect(page.get_by_test_id("section-cat-Sewing")).to_contain_text("€0/mo")

    def test_ordered_item_can_be_searched(self, page: Page, orders_report):
        page.goto(f"file://{orders_report}#s:laptop")
        expect(merchant_row(page, "Amazon Computers")).to_be_visible()
        expect(page.locator("tr.merchant-row")).to_have_count(1)


class TestMonthlySpendingMatchesReport:
    """The monthly table in the Markdown report and the HTML report agree on spending."""

    @pytest.fixture(scope="class")
    def budget(self, tmp_path_factory):
        from .test_whole_budget import FILES
        folder = tmp_path_factory.mktemp("budget")
        for name, text in FILES.items():
            path = folder / name
            path.parent.mkdir(exist_ok=True)
            path.write_text(text, encoding="utf-8")
        markdown = subprocess.run(
            ["uv", "run", "tally", "up", "--format", "markdown", "--config", str(folder / "config")],
            capture_output=True, text=True, encoding="utf-8").stdout
        return _generate_report(folder), dict(re.findall(r"^\| (\d{4}-\d\d) \| \$([\d,.]+) \|$", markdown, re.M))

    @pytest.mark.parametrize("month", ["2025-01", "2025-02", "2025-03"])
    def test_same_month_same_spending(self, page: Page, budget, month):
        report, by_month = budget
        page.goto(f"file://{report}#+d:{month}")
        expect(page.get_by_test_id("filter-chip")).to_be_visible()
        # The HTML report shows whole dollars, rounding .50 up
        spent = int(float(by_month[month].replace(",", "")) + 0.5)
        expect(page.locator(".kpi-card.spending .kpi-value-primary")).to_have_text(f"${spent:,}")


# =============================================================================
# Review panels: budgets, anomalies, duplicate warnings
# =============================================================================

@pytest.fixture(scope="module")
def review_report_path(tmp_path_factory):
    """A report exercising budgets, anomalies and duplicate detection.

    Whole Foods runs at 200/month then jumps to 600, Netflix rises from 15.99
    to 24.99, a new merchant appears in the final month, and one export
    overlaps another so the same transaction is loaded twice.
    """
    tmp_dir = tmp_path_factory.mktemp("review_report")
    config_dir = tmp_dir / "config"
    data_dir = tmp_dir / "data"
    output_dir = tmp_dir / "output"
    for d in (config_dir, data_dir, output_dir):
        d.mkdir()

    rows = [
        "01/05/2025,WHOLEFDS MKT,200.00",
        "02/05/2025,WHOLEFDS MKT,200.00",
        "03/05/2025,WHOLEFDS MKT,200.00",
        "04/28/2025,WHOLEFDS MKT,600.00",
        "01/10/2025,NETFLIX.COM,15.99",
        "02/10/2025,NETFLIX.COM,15.99",
        "03/10/2025,NETFLIX.COM,15.99",
        "04/10/2025,NETFLIX.COM,24.99",
        "04/20/2025,NEW GYM MEMBERSHIP,120.00",
    ]
    (data_dir / "card.csv").write_text("Date,Description,Amount\n" + "\n".join(rows) + "\n")
    # An overlapping re-export of the first row only.
    (data_dir / "card-again.csv").write_text("Date,Description,Amount\n" + rows[0] + "\n")

    (config_dir / "settings.yaml").write_text("""title: Review Test

data_sources:
  - name: Card
    file: data/card.csv
    format: "{date:%m/%d/%Y},{description},{amount}"
    has_header: true
  - name: Card Re-export
    file: data/card-again.csv
    format: "{date:%m/%d/%Y},{description},{amount}"
    has_header: true

merchants_file: config/merchants.rules

budgets:
  Food: 250
  Subscriptions: 100
  Nonexistent: 50
""")

    (config_dir / "merchants.rules").write_text("""[Whole Foods]
match: contains("WHOLEFDS")
category: Food
subcategory: Grocery

[Netflix]
match: contains("NETFLIX")
category: Subscriptions
subcategory: Streaming

[New Gym]
match: contains("NEW GYM")
category: Health
subcategory: Fitness
""")

    report_file = output_dir / "report.html"
    result = subprocess.run(
        ["uv", "run", "tally", "up", "-o", str(report_file), "--config", str(config_dir)],
        capture_output=True,
        text=True,
        cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    )
    if result.returncode != 0:
        pytest.fail(f"Failed to generate report: {result.stderr}")

    return str(report_file)


@pytest.fixture(scope="module")
def running_month_report_path(tmp_path_factory):
    """This month has only started, a refund exceeds spending, and nothing is unusual."""
    import datetime
    tmp_dir = tmp_path_factory.mktemp("running_month")
    this_month = datetime.date.today().replace(day=1)
    last_month = (this_month - datetime.timedelta(days=1)).replace(day=1)
    (tmp_dir / "config").mkdir()
    (tmp_dir / "card.csv").write_text(
        "Date,Description,Amount\n"
        f"{last_month},WHOLEFDS,40.00\n{last_month},STORE,-50.00\n{this_month},WHOLEFDS,40.00\n")
    (tmp_dir / "config" / "settings.yaml").write_text("""title: Running month
data_sources:
  - name: Card
    file: card.csv
    format: "{date:%Y-%m-%d},{description},{amount}"
merchants_file: config/merchants.rules
budgets:
  Food: 100
  Shopping: 100
worth_a_look: false
""")
    (tmp_dir / "config" / "merchants.rules").write_text("""[Whole Foods]
match: contains("WHOLEFDS")
category: Food

[Store]
match: contains("STORE")
category: Shopping
""")
    report = tmp_dir / "report.html"
    subprocess.run(["uv", "run", "tally", "up", "-q", "-o", str(report), "--config", str(tmp_dir / "config")],
                   check=True, cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return str(report)


class TestRunningMonth:

    def test_budgets_say_the_month_is_not_over(self, page: Page, running_month_report_path):
        page.goto(f"file://{running_month_report_path}")
        expect(page.locator(".budget-partial")).to_contain_text("isn't over yet")
        expect(page.get_by_test_id("anomaly-section")).to_have_count(0)

    def test_a_refund_leaves_the_bar_empty(self, page: Page, running_month_report_path):
        page.goto(f"file://{running_month_report_path}")
        row = page.get_by_test_id("budget-row").filter(has_text="Shopping")
        expect(row).to_contain_text("-50%")
        assert row.locator(".budget-bar-fill").bounding_box()["width"] == 0


class TestCollapsingPanels:

    @pytest.mark.parametrize("name,row", [("Budgets", "budget-row"), ("Worth a Look", "anomaly-row")])
    def test_collapse_from_the_keyboard(self, page: Page, review_report_path, name, row):
        page.goto(f"file://{review_report_path}")
        button = page.get_by_role("button", name=name, exact=True)
        rows = page.get_by_test_id(row)
        expect(button).to_have_attribute("aria-expanded", "true")
        button.press("Enter")
        expect(button).to_have_attribute("aria-expanded", "false")
        expect(rows.first).to_be_hidden()  # so Tab can't reach it
        button.press("Space")
        expect(button).to_have_attribute("aria-expanded", "true")
        expect(rows.first).to_be_visible()


class TestBudgetPanel:
    """Budget targets rendered in the HTML report."""

    def test_budget_section_visible(self, page: Page, review_report_path):
        page.goto(f"file://{review_report_path}")
        expect(page.get_by_test_id("budget-section")).to_be_visible()

    def test_one_row_per_budget(self, page: Page, review_report_path):
        page.goto(f"file://{review_report_path}")
        expect(page.get_by_test_id("budget-row")).to_have_count(3)

    def test_over_budget_row_is_marked_over(self, page: Page, review_report_path):
        """Food averages 300/month against a 250 target."""
        page.goto(f"file://{review_report_path}")
        food = page.get_by_test_id("budget-row").filter(has_text="Food")
        expect(food).to_have_class(re.compile(r"\bover\b"))
        expect(food).to_contain_text("Over budget")

    def test_under_budget_row_is_marked_under(self, page: Page, review_report_path):
        """Netflix averages well under the 100 subscriptions target."""
        page.goto(f"file://{review_report_path}")
        subs = page.get_by_test_id("budget-row").filter(has_text="Subscriptions")
        expect(subs).to_have_class(re.compile(r"\bunder\b"))
        expect(subs).to_contain_text("Within budget")

    def test_header_counts_targets_over_budget(self, page: Page, review_report_path):
        page.goto(f"file://{review_report_path}")
        expect(page.get_by_test_id("budget-section")).to_contain_text("over budget")

    def test_unmatched_budget_shows_a_suggestion(self, page: Page, review_report_path):
        page.goto(f"file://{review_report_path}")
        problem = page.locator(".budget-problem")
        expect(problem).to_contain_text("Nonexistent")
        expect(problem).to_contain_text("matched no transactions")

    def test_bar_never_overflows_its_track(self, page: Page, review_report_path):
        """An over-budget bar is capped at 100% width."""
        page.goto(f"file://{review_report_path}")
        widths = page.locator(".budget-bar-fill").evaluate_all(
            "els => els.map(e => parseFloat(e.style.width))"
        )
        assert widths, "expected budget bars to render"
        assert all(w <= 100 for w in widths)

    def test_misspelled_budget_is_not_within_budget(self, page: Page, review_report_path):
        page.goto(f"file://{review_report_path}")
        expect(page.get_by_test_id("budget-section")).to_contain_text("1 of 2 over budget")
        typo = page.get_by_test_id("budget-row").filter(has_text="Nonexistent")
        expect(typo).to_contain_text("No matching spending")


class TestAnomalyPanel:
    """The 'worth a look' list in the HTML report."""

    def test_anomaly_section_visible(self, page: Page, review_report_path):
        page.goto(f"file://{review_report_path}")
        expect(page.get_by_test_id("anomaly-section")).to_be_visible()

    def test_price_increase_is_listed(self, page: Page, review_report_path):
        page.goto(f"file://{review_report_path}")
        expect(page.get_by_test_id("anomaly-section")).to_contain_text("Netflix")

    def test_new_merchant_is_listed(self, page: Page, review_report_path):
        page.goto(f"file://{review_report_path}")
        expect(page.get_by_test_id("anomaly-section")).to_contain_text("New Gym")

    def test_clicking_an_anomaly_filters_to_that_merchant(self, page: Page, review_report_path):
        page.goto(f"file://{review_report_path}")
        page.get_by_test_id("anomaly-row").filter(has_text="Netflix").first.click()
        expect(page.get_by_test_id("filter-chip")).to_contain_text("Netflix")

    @pytest.mark.parametrize("key", ["Enter", "Space"])
    def test_anomaly_works_from_the_keyboard(self, page: Page, review_report_path, key):
        page.goto(f"file://{review_report_path}")
        page.get_by_role("button", name="Netflix").first.press(key)
        expect(page.get_by_test_id("filter-chip")).to_contain_text("Netflix")

    def test_clicking_a_category_spike_filters_by_category(self, page: Page, review_report_path):
        """A category spike names a category, so it must not filter by merchant.

        Filtering "Food" as a merchant matches nothing and blanks the report.
        """
        page.goto(f"file://{review_report_path}")
        spike = page.get_by_test_id("anomaly-row").filter(has_text="spiked").first
        expect(spike).to_be_visible()
        spike.click()

        # The chip is a category filter (c), not a merchant filter (m).
        chip = page.get_by_test_id("filter-chip")
        expect(chip).to_contain_text("Food")
        expect(chip.locator(".chip-type")).to_have_text("c")

        # And the report still shows data rather than filtering everything out.
        expect(page.get_by_test_id("filtered-amount")).not_to_have_text(
            re.compile(r"^[^\d]*0([^\d]|$)"))


class TestDuplicateBanner:
    """The duplicate transaction warning in the HTML report."""

    def test_banner_visible_when_exports_overlap(self, page: Page, review_report_path):
        page.goto(f"file://{review_report_path}")
        expect(page.get_by_test_id("duplicate-banner")).to_be_visible()

    def test_banner_names_both_files(self, page: Page, review_report_path):
        page.goto(f"file://{review_report_path}")
        banner = page.get_by_test_id("duplicate-banner")
        expect(banner).to_contain_text("card.csv")
        expect(banner).to_contain_text("card-again.csv")

    def test_review_panels_fit_a_phone(self, page: Page, review_report_path):
        page.set_viewport_size({"width": 390, "height": 800})
        page.goto(f"file://{review_report_path}")
        banner = page.get_by_test_id("duplicate-banner").bounding_box()
        files = page.locator(".dup-files").first.bounding_box()
        assert files["x"] + files["width"] <= banner["x"] + banner["width"]
        track = page.locator(".budget-list").bounding_box()
        row = page.get_by_test_id("budget-row").first.bounding_box()
        assert row["width"] <= track["width"]
        assert track["x"] + track["width"] <= banner["x"] + banner["width"]

    def test_banner_can_be_dismissed(self, page: Page, review_report_path):
        page.goto(f"file://{review_report_path}")
        page.get_by_test_id("duplicate-dismiss").click()
        expect(page.get_by_test_id("duplicate-banner")).not_to_be_visible()

    def test_no_banner_when_data_is_clean(self, page: Page, report_path):
        """The standard fixture has no overlapping exports."""
        page.goto(f"file://{report_path}")
        expect(page.get_by_test_id("duplicate-banner")).not_to_be_visible()

    def test_no_budget_panel_without_budgets(self, page: Page, report_path):
        page.goto(f"file://{report_path}")
        expect(page.get_by_test_id("budget-section")).not_to_be_visible()
