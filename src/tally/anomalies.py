"""
Anomaly detection - the "worth a look" list for a spending review.

Reviewing a report line by line is slow, and the interesting things are usually
changes rather than levels. This module surfaces the handful of merchants and
categories that changed behaviour, so a review can start with them:

    new_merchant       something started charging you this month
    price_increase     a charge that is always the same amount went up
    missing_recurring  a regular charge did not arrive (cancelled, or missed)
    category_spike     a category cost far more this month than it usually does
    large_transaction  a single charge far larger than that merchant's norm, or
                       one that reaches the user's own limit

By default everything is measured against the merchant's own history rather than
a global threshold, so a $12 subscription doubling is reported while a $12 swing
in groceries is not. The user can change what is listed: see worth_a_look.py.

The current month is still partial. Detectors that depend on a
complete month are suppressed in that case, because "your rent is missing" on
the 3rd of the month is noise, not a finding.
"""

import calendar
from dataclasses import dataclass, field
from datetime import date
from statistics import median
from typing import Any, Dict, List

from .classification import categorize_amount
from .worth_a_look import WorthALook, unmatched_names

# Detector kinds
NEW_MERCHANT = 'new_merchant'
PRICE_INCREASE = 'price_increase'
MISSING_RECURRING = 'missing_recurring'
CATEGORY_SPIKE = 'category_spike'
LARGE_TRANSACTION = 'large_transaction'

SEVERITY_WARN = 'warn'
SEVERITY_INFO = 'info'

# How the detectors recognise a pattern. What counts as large, new or late is the
# user's choice: see worth_a_look.py for those settings and their defaults.
MIN_MONTHS_FOR_RECURRING = 3       # history needed before "usual" means anything
PRICE_STABLE_WITHIN = 0.05         # earlier charges must be this close to each other
# "Missing" is only meaningful for charges that really do arrive every month.
# Requiring both dense history and a charge last month keeps seasonal or
# occasional merchants (a warehouse run every other month) off the list.
MISSING_MIN_COVERAGE = 0.6


@dataclass
class Anomaly:
    """One thing worth looking at."""
    kind: str
    severity: str
    title: str
    detail: str
    subject: str = ''
    category: str = ''
    month: str = ''
    amount: float = 0.0
    impact: float = 0.0
    context: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            'kind': self.kind,
            'severity': self.severity,
            'title': self.title,
            'detail': self.detail,
            'subject': self.subject,
            'category': self.category,
            'month': self.month,
            'amount': round(self.amount, 2),
            'impact': round(self.impact, 2),
            'context': self.context,
        }


def _default_fmt(amount: float) -> str:
    """Fallback money formatter used when the caller does not supply one."""
    return f"{amount:,.2f}"


def _spend(txn) -> float:
    """Net spending contribution of a transaction (refunds are negative)."""
    bucket = categorize_amount(txn.get('amount', 0), txn.get('tags', []))
    return bucket['spending'] - bucket['credits']


def _day_of_month(txn) -> int:
    """Day component of a transaction's ``MM/DD`` date, 0 when unavailable."""
    raw = txn.get('date', '')
    parts = str(raw).split('/')
    if len(parts) >= 2 and parts[1].isdigit():
        return int(parts[1])
    return 0


def _merchant_monthly_spend(data) -> Dict[str, float]:
    by_month: Dict[str, float] = {}
    for txn in data.get('transactions', []):
        net = _spend(txn)
        if net:
            month = txn.get('month', '')
            by_month[month] = by_month.get(month, 0.0) + net
    return by_month


def _merchant_monthly_charges(data) -> Dict[str, float]:
    """Like _merchant_monthly_spend, without refunds."""
    by_month: Dict[str, float] = {}
    for txn in data.get('transactions', []):
        if _spend(txn) > 0:
            month = txn.get('month', '')
            by_month[month] = by_month.get(month, 0.0) + _spend(txn)
    return by_month


def _usual_charge(data, txn):
    """The merchant's median charge apart from this one, None with too few to tell."""
    others = [_spend(other) for other in data['transactions'] if other is not txn and _spend(other) > 0]
    return median(others) if len(others) >= MIN_MONTHS_FOR_RECURRING - 1 else None


def _latest_month_day(by_merchant) -> int:
    """Highest day-of-month seen in the most recent month of data."""
    latest_month = ''
    latest_day = 0
    for data in by_merchant.values():
        for txn in data.get('transactions', []):
            month = txn.get('month', '')
            if month > latest_month:
                latest_month, latest_day = month, _day_of_month(txn)
            elif month == latest_month:
                latest_day = max(latest_day, _day_of_month(txn))
    return latest_day


def _group_by_name(by_merchant, settings) -> Dict[str, Dict[str, Any]]:
    """Merge entries that differ only in category, so one shop has one history.

    Otherwise the first Amazon order in a new category reads as a new merchant.
    """
    grouped: Dict[str, Dict[str, Any]] = {}
    for key, data in by_merchant.items():
        name = data.get('name') or (key[0] if isinstance(key, tuple) else str(key))
        entry = grouped.setdefault(name, {'transactions': [], 'categories': {}, 'ignored': set(), 'large': {}})
        for txn in data.get('transactions', []):
            entry['transactions'].append(txn)
            scope = (data.get('category', ''), data.get('subcategory', ''), txn.get('tags', []))
            if settings.ignores(name, *scope):
                entry['ignored'].add(id(txn))
            entry['large'][id(txn)] = settings.large_rule(*scope)
        category = data.get('category', '')
        entry['categories'][category] = entry['categories'].get(category, 0) + len(data.get('transactions', []))
    for entry in grouped.values():
        entry['category'] = max(entry['categories'], key=entry['categories'].get)
    return grouped


def _without_ignored(by_merchant, settings):
    """The data without ignored spending, and the categories that lost some."""
    if not settings.ignore:
        return by_merchant, set()
    kept, reduced = {}, set()
    for key, data in by_merchant.items():
        name = data.get('name') or (key[0] if isinstance(key, tuple) else str(key))
        category = data.get('category', '')
        transactions = [txn for txn in data.get('transactions', [])
                        if not settings.ignores(name, category, data.get('subcategory', ''), txn.get('tags', []))]
        if len(transactions) < len(data.get('transactions', [])):
            reduced.add(category or 'Uncategorized')
        kept[key] = {**data, 'transactions': transactions}
    return kept, reduced


def _all_ignored(data, month: str) -> bool:
    """Is every charge that a finding about this month rests on ignored?"""
    charges = [txn for txn in data['transactions'] if txn.get('month', '') == month and _spend(txn) > 0]
    return bool(charges) and all(id(txn) in data['ignored'] for txn in charges)


def _is_month_complete(month: str, latest_day: int, today: date) -> bool:
    """A past month is over. The current one is only complete on its last day."""
    return month < today.strftime('%Y-%m') or latest_day >= _days_in_month(month)


def detect_new_merchants(by_merchant, latest_month, limits, fmt=_default_fmt) -> List[Anomaly]:
    """Merchants whose very first charge landed in the most recent month."""
    found = []
    for name, data in by_merchant.items():
        spend_by_month = _merchant_monthly_spend(data)
        if not spend_by_month or min(spend_by_month) != latest_month:
            continue
        total = spend_by_month[latest_month]
        if total < limits['amount'] or _all_ignored(data, latest_month):
            continue
        found.append(Anomaly(
            kind=NEW_MERCHANT,
            severity=SEVERITY_INFO,
            title=f"{name} is new",
            detail=f"First charge in {latest_month}, {fmt(total)} across "
                   f"{len(data['transactions'])} transaction(s).",
            subject=name,
            category=data.get('category', ''),
            month=latest_month,
            amount=total,
            impact=total,
        ))
    return found


def detect_price_increases(by_merchant, latest_month, limits, fmt=_default_fmt) -> List[Anomaly]:
    """Fixed charges that went up: once a month, always the same amount until now.

    Groceries or an electricity bill vary anyway, so a higher total there is not
    a price increase.
    """
    found = []
    for name, data in by_merchant.items():
        if _all_ignored(data, latest_month):
            continue
        charges: Dict[str, List[float]] = {}
        latest = rule = None
        for txn in data['transactions']:
            if _spend(txn) > 0:
                charges.setdefault(txn.get('month', ''), []).append(_spend(txn))
                if txn.get('month', '') == latest_month:
                    latest, rule = txn, data['large'][id(txn)]
        earlier, month = [], latest_month
        for _ in range(MIN_MONTHS_FOR_RECURRING):
            month = _previous_month(month)
            earlier.append(charges.get(month, []))
        if len(charges.get(latest_month, [])) != 1:
            continue
        if any(len(month) != 1 for month in earlier):
            continue

        prior = [month[0] for month in earlier]
        baseline = median(prior)
        if max(abs(amount - baseline) for amount in prior) > baseline * PRICE_STABLE_WITHIN:
            continue
        current = charges[latest_month][0]
        if rule and rule.times is not None and rule.is_large(current, _usual_charge(data, latest)):
            continue  # listed as a large charge instead

        delta = current - baseline
        pct = delta / baseline * 100
        if delta <= 0 or round(delta, 2) < limits['amount'] or round(pct, 6) < limits['percent']:
            continue

        found.append(Anomaly(
            kind=PRICE_INCREASE,
            severity=SEVERITY_WARN,
            title=f"{name} went up {pct:.0f}%",
            detail=f"{latest_month} was {fmt(current)} versus a usual {fmt(baseline)}.",
            subject=name,
            category=data.get('category', ''),
            month=latest_month,
            amount=current,
            impact=delta,
            context={'baseline': round(baseline, 2), 'current': round(current, 2),
                     'pct_change': round(pct, 1)},
        ))
    return found


def _months_between(start_month: str, end_month: str) -> int:
    """Inclusive count of YYYY-MM months from start to end."""
    try:
        start_year, start_mon = (int(p) for p in start_month.split('-'))
        end_year, end_mon = (int(p) for p in end_month.split('-'))
    except (ValueError, AttributeError):
        return 0
    return (end_year - start_year) * 12 + (end_mon - start_mon) + 1


def _days_in_month(month: str) -> int:
    """Number of days in a YYYY-MM month, defaulting to 31 if unparseable."""
    try:
        year, mon = (int(p) for p in month.split('-'))
        return calendar.monthrange(year, mon)[1]
    except (ValueError, AttributeError, IndexError):
        return 31


def _previous_month(month: str) -> str:
    """The YYYY-MM month immediately before ``month``."""
    try:
        year, mon = (int(p) for p in month.split('-'))
    except (ValueError, AttributeError):
        return ''
    if mon == 1:
        return f"{year - 1:04d}-12"
    return f"{year:04d}-{mon - 1:02d}"


def detect_missing_recurring(by_merchant, latest_month, latest_day, limits,
                             fmt=_default_fmt) -> List[Anomaly]:
    """Regular charges that did not show up in the most recent month.

    Whether a charge is overdue depends on that merchant's own billing day, not
    on whether the month as a whole is finished.
    """
    previous_month = _previous_month(latest_month)
    found = []
    for name, data in by_merchant.items():
        spend_by_month = _merchant_monthly_charges(data)
        if len(spend_by_month) < MIN_MONTHS_FOR_RECURRING:
            continue
        if latest_month in spend_by_month:
            continue

        months = sorted(spend_by_month)
        # Only care about charges that were still running right up to the gap.
        if months[-1] >= latest_month:
            continue
        if months[-1] != previous_month or _all_ignored(data, previous_month):
            continue

        # How consistently has it charged since it first appeared?
        expected = _months_between(months[0], latest_month)
        if expected and len(spend_by_month) / expected < MISSING_MIN_COVERAGE:
            continue

        days = [d for d in (_day_of_month(t) for t in data['transactions'] if _spend(t) > 0) if d]
        usual_day = median(days) if days else 1

        # If the charge normally lands later in the month than our data runs,
        # it is not missing - the export simply stops before it would appear.
        # The threshold is clamped to the length of the month so a merchant
        # that bills on the 31st is not suppressed forever in shorter months.
        due_by = min(usual_day + limits['days'], _days_in_month(latest_month))
        if latest_day < due_by:
            continue

        baseline = median(list(spend_by_month.values()))
        found.append(Anomaly(
            kind=MISSING_RECURRING,
            severity=SEVERITY_WARN,
            title=f"{name} did not charge in {latest_month}",
            detail=f"Charged in {len(spend_by_month)} earlier month(s), usually around "
                   f"{fmt(baseline)} on day {int(usual_day)}. Cancelled, or a missed bill?",
            subject=name,
            category=data.get('category', ''),
            month=latest_month,
            amount=0.0,
            impact=baseline,
            context={'baseline': round(baseline, 2), 'last_seen': months[-1],
                     'usual_day': int(usual_day)},
        ))
    return found


def detect_category_spikes(by_merchant, latest_month, limits, fmt=_default_fmt) -> List[Anomaly]:
    """Categories that cost far more in the latest month than they usually do."""
    by_category: Dict[str, Dict[str, float]] = {}
    for data in by_merchant.values():
        category = data.get('category', '') or 'Uncategorized'
        target = by_category.setdefault(category, {})
        for month, amount in _merchant_monthly_spend(data).items():
            target[month] = target.get(month, 0.0) + amount

    found = []
    for category, spend_by_month in by_category.items():
        if len(spend_by_month) < MIN_MONTHS_FOR_RECURRING or latest_month not in spend_by_month:
            continue

        prior = [amount for month, amount in spend_by_month.items() if month != latest_month]
        if not prior:
            continue

        baseline = sum(prior) / len(prior)
        current = spend_by_month[latest_month]
        delta = current - baseline
        if baseline <= 0 or delta <= 0 or delta < limits['amount'] or current / baseline < limits['times']:
            continue

        found.append(Anomaly(
            kind=CATEGORY_SPIKE,
            severity=SEVERITY_WARN,
            title=f"{category} spiked in {latest_month}",
            detail=f"{fmt(current)} against a usual {fmt(baseline)} per month "
                   f"({fmt(delta)} more than normal).",
            subject=category,
            category=category,
            month=latest_month,
            amount=current,
            impact=delta,
            context={'baseline': round(baseline, 2), 'current': round(current, 2)},
        ))
    return found


def detect_large_transactions(by_merchant, latest_month, fmt=_default_fmt, compare=True) -> List[Anomaly]:
    """Large charges in the latest month.

    Measured against the merchant's usual charge, one is listed per merchant. A
    limit set by the user works like a budget: every charge that reaches it is
    listed, including a merchant's first. ``compare=False`` leaves out the first
    kind, for data without any history.
    """
    found = []
    for name, data in by_merchant.items():
        spends = [(txn, _spend(txn)) for txn in data['transactions']]
        spends = [(txn, amount) for txn, amount in spends if amount > 0]
        unusual = []
        for txn, amount in spends:
            rule = data['large'][id(txn)]
            if txn.get('month', '') != latest_month or not rule or id(txn) in data['ignored']:
                continue
            if rule.times is not None and not compare:
                continue
            context = {'date': txn.get('date', '')}
            if rule.times is None:
                if not rule.is_large(amount, None):
                    continue
                where = f" for {rule.scope.label}" if rule.scope else ''
                title = f"Large {name} charge"
                detail = f"{fmt(amount)} on {txn.get('date', '')}. Your limit{where} is {fmt(rule.amount)}."
                impact = amount
                context['limit'] = rule.amount
            else:
                usual = _usual_charge(data, txn)
                if not rule.is_large(amount, usual):
                    continue
                title = f"Unusually large {name} charge"
                detail = f"{fmt(amount)} on {txn.get('date', '')} versus a typical {fmt(usual)}."
                impact = amount - usual
                context['baseline'] = round(usual, 2)
            anomaly = Anomaly(
                kind=LARGE_TRANSACTION, severity=SEVERITY_INFO, title=title, detail=detail,
                subject=name, category=data.get('category', ''), month=latest_month,
                amount=amount, impact=impact, context=context)
            (found if rule.times is None else unusual).append(anomaly)
        if unusual:
            found.append(max(unusual, key=lambda a: a.amount))
    return found


def detect_anomalies(stats, settings=None, fmt=None, today=None) -> Dict[str, Any]:
    """Run every detector and return the most significant findings.

    Args:
        stats: Analysis results from ``analyze_transactions``.
        settings: What to look for, from ``parse_worth_a_look``. Defaults if None.
        fmt: Optional money formatter used to build human-readable detail text.
        today: The current date, to tell whether the latest month is over.
    """
    fmt = fmt or _default_fmt
    settings = settings or WorthALook()
    by_merchant = stats.get('by_merchant', {})
    months = sorted(stats.get('by_month', {}).keys())
    latest_month = months[-1] if months else ''
    latest_day = _latest_month_day(by_merchant)
    month_complete = not months or _is_month_complete(latest_month, latest_day, today or date.today())

    if not settings.enabled:
        return {'enabled': False, 'anomalies': [], 'latest_month': latest_month,
                'latest_month_complete': month_complete, 'reason': 'turned_off'}

    problems = unmatched_names(settings, by_merchant)

    by_name = _group_by_name(by_merchant, settings)

    # Comparing "this month" to history needs at least some history. A fixed
    # limit for large charges does not.
    has_history = len(months) >= 2
    if not has_history and not settings.has_fixed_limit:
        return {'enabled': False, 'anomalies': [], 'latest_month': latest_month,
                'latest_month_complete': month_complete, 'reason': 'not_enough_history',
                'problems': problems}

    found = []
    if has_history and settings.new_merchant:
        found += detect_new_merchants(by_name, latest_month, settings.new_merchant, fmt)
    if has_history and settings.price_increase:
        found += detect_price_increases(by_name, latest_month, settings.price_increase, fmt)
    if has_history and settings.missing_charge:
        found += detect_missing_recurring(by_name, latest_month, latest_day, settings.missing_charge, fmt)
    if has_history and settings.category_spike:
        kept, reduced = _without_ignored(by_merchant, settings)
        for spike in detect_category_spikes(kept, latest_month, settings.category_spike, fmt):
            if spike.category in reduced:
                spike.detail += " Leaves out what you ignore."
            found.append(spike)
    found += detect_large_transactions(by_name, latest_month, fmt, compare=has_history)

    # Warnings first, then by how much money the finding represents.
    found.sort(key=lambda a: (a.severity != SEVERITY_WARN, -a.impact))

    return {
        'enabled': True,
        'anomalies': found[:settings.max_findings],
        'total_found': len(found),
        'latest_month': latest_month,
        'latest_month_complete': month_complete,
        'latest_day': latest_day,
        'problems': problems,
    }


def anomaly_report_to_dict(report: Dict[str, Any]) -> Dict[str, Any]:
    """Convert an anomaly report to plain JSON-serializable data."""
    return {
        'enabled': report.get('enabled', False),
        'latest_month': report.get('latest_month', ''),
        'latest_month_complete': report.get('latest_month_complete', True),
        'total_found': report.get('total_found', 0),
        'items': [a.to_dict() for a in report.get('anomalies', [])],
    }
