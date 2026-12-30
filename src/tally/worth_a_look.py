"""
Settings for the "Worth a Look" list: the ``worth_a_look`` block in settings.yaml.

    worth_a_look:
      large_charge:            # what counts as large, by the same names as budgets
        total: 500
        Food: 200
      price_increase:
        percent: 10
        amount: 2
      new_merchant: false      # turn one check off
      ignore: [Amazon, Travel]

Everything is optional. What is left out keeps its default.
"""

import difflib
import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from .budgets import (Budget, BudgetConfigError, SCOPE_CATEGORY, SCOPE_SUBCATEGORY,
                      SCOPE_TAG, SCOPE_TOTAL, TAG_PREFIX, _parse_target)

MAX_FINDINGS = 12

# Each check's settings with their defaults. A plain number sets the one named
# in SHORTHAND.
DEFAULTS: Dict[str, Dict[str, float]] = {
    'new_merchant': {'amount': 25},
    'price_increase': {'percent': 20, 'amount': 5},
    'missing_charge': {'days': 3},
    'category_spike': {'times': 1.5, 'amount': 100},
    'large_charge': {'times': 3, 'amount': 100},
}
SHORTHAND = {'new_merchant': 'amount', 'missing_charge': 'days', 'category_spike': 'amount'}
EXAMPLE = ("  Example:\n"
           "    worth_a_look:\n"
           "      large_charge: 500\n"
           "      price_increase:\n"
           "        percent: 10\n"
           "      new_merchant: false\n"
           "      ignore: [Amazon, Travel]")

# The most specific limit wins.
_SPECIFICITY = {SCOPE_TAG: 0, SCOPE_SUBCATEGORY: 1, SCOPE_CATEGORY: 2, SCOPE_TOTAL: 3}


class WorthALookConfigError(ValueError):
    """Raised when the worth_a_look block in settings.yaml cannot be understood."""


@dataclass
class LargeRule:
    """What counts as a large charge.

    With ``times``, a charge is compared with what that merchant usually costs.
    Without it, every charge of ``amount`` or more is large.
    """
    amount: float
    times: Optional[float] = None
    scope: Optional[Budget] = None

    def is_large(self, charge: float, usual: Optional[float]) -> bool:
        if charge < self.amount:
            return False
        return self.times is None or (usual is not None and charge >= usual * self.times)


@dataclass
class WorthALook:
    """Parsed settings. A check that is None is turned off."""
    enabled: bool = True
    new_merchant: Optional[Dict[str, float]] = field(default_factory=lambda: dict(DEFAULTS['new_merchant']))
    price_increase: Optional[Dict[str, float]] = field(default_factory=lambda: dict(DEFAULTS['price_increase']))
    missing_charge: Optional[Dict[str, float]] = field(default_factory=lambda: dict(DEFAULTS['missing_charge']))
    category_spike: Optional[Dict[str, float]] = field(default_factory=lambda: dict(DEFAULTS['category_spike']))
    large_charge: Optional[LargeRule] = field(default_factory=lambda: LargeRule(**DEFAULTS['large_charge']))
    # Limits for one category, subcategory or tag. The rule is None when the
    # check is off there.
    large_scopes: List[Tuple[Budget, Optional[LargeRule]]] = field(default_factory=list)
    ignore: List[str] = field(default_factory=list)
    max_findings: int = MAX_FINDINGS

    def large_rule(self, category: str, subcategory: str, tags) -> Optional[LargeRule]:
        for scope, rule in self.large_scopes:
            if scope.matches(category, subcategory, tags):
                return rule
        return self.large_charge

    def ignores(self, merchant: str, category: str, subcategory: str, tags) -> bool:
        if not self.ignore:
            return False
        names = _names(merchant, category, subcategory, tags)
        return any(entry.lower() in names or _tidy(entry) in names for entry in self.ignore)

    @property
    def has_fixed_limit(self) -> bool:
        """Is there a limit for large charges that needs no history?"""
        return any(rule and rule.times is None
                   for rule in [self.large_charge, *(rule for _, rule in self.large_scopes)])

    def describe(self) -> Dict[str, Any]:
        """The settings in effect, in the shape settings.yaml uses."""
        if not self.enabled:
            return {'enabled': False}
        out: Dict[str, Any] = {'enabled': True}
        for check in DEFAULTS:
            if check != 'large_charge':
                out[check] = getattr(self, check) or False
        large = _describe_rule(self.large_charge)
        if self.large_scopes:
            large = {'total': large, **{s.key: _describe_rule(r) for s, r in self.large_scopes}}
        out['large_charge'] = large
        out['ignore'] = list(self.ignore)
        out['max_findings'] = self.max_findings
        return out


def _describe_rule(rule: Optional[LargeRule]):
    if rule is None:
        return False
    return rule.amount if rule.times is None else {'times': rule.times, 'amount': rule.amount}


def _tidy(name: str) -> str:
    """'Food / Groceries' and 'tag: business' mean the same without the spaces."""
    name = '/'.join(part.strip() for part in name.lower().split('/'))
    return TAG_PREFIX + name[len(TAG_PREFIX):].strip() if name.startswith(TAG_PREFIX) else name


def _names(merchant, category, subcategory, tags) -> set:
    names = {merchant.lower(), category.lower()} | {f'{TAG_PREFIX}{t}'.lower() for t in tags or []}
    if subcategory:
        names.add(f'{category}/{subcategory}'.lower())
    return names - {''}


def _number(where: str, value: Any, least: float = 0) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise WorthALookConfigError(f"'{where}' must be a number, got: {value!r}\n{EXAMPLE}")
    if value < least:
        raise WorthALookConfigError(f"'{where}' must be {least:g} or more, got: {value:g}")
    return value


def _unknown(where: str, name: Any, known) -> WorthALookConfigError:
    close = difflib.get_close_matches(str(name), known, n=1)
    hint = f" Did you mean '{close[0]}'?" if close else ''
    return WorthALookConfigError(f"Unknown setting '{name}' in '{where}'.{hint}\n"
                                 f"  Use: {', '.join(known)}")


def _fields(where: str, raw: Dict, defaults: Dict[str, float]) -> Dict[str, float]:
    values = dict(defaults)
    for name, value in raw.items():
        if name not in defaults:
            raise _unknown(where, name, list(defaults))
        values[name] = _number(f'{where}.{name}', value, 1 if name == 'times' else 0)
    return values


def _parse_check(check: str, raw: Any) -> Optional[Dict[str, float]]:
    if raw is None or raw is True:
        return dict(DEFAULTS[check])
    if raw is False:
        return None
    if isinstance(raw, dict):
        return _fields(check, raw, DEFAULTS[check])
    if check not in SHORTHAND:
        raise WorthALookConfigError(
            f"'{check}' needs named settings, got: {raw!r}\n"
            f"  Example:\n"
            f"    {check}:\n"
            f"      percent: 10\n"
            f"      amount: 2\n"
            f"  Use '{check}: false' to turn it off.")
    return _fields(check, {SHORTHAND[check]: raw}, DEFAULTS[check])


def _parse_rule(where: str, raw: Any) -> Optional[LargeRule]:
    if raw is None or raw is True:
        return LargeRule(**DEFAULTS['large_charge'])
    if raw is False:
        return None
    if isinstance(raw, dict):
        values = _fields(where, raw, DEFAULTS['large_charge'])
        if raw and 'times' not in raw:
            values['times'] = None  # {amount: 500} means the same as 500, like in budgets
        return LargeRule(**values)
    return LargeRule(amount=_number(where, raw))


def _parse_large(raw: Any):
    if not isinstance(raw, dict):
        return _parse_rule('large_charge', raw), []
    general = {k: v for k, v in raw.items() if k in DEFAULTS['large_charge']}
    everywhere = _parse_rule('large_charge', general or None)
    scopes = []
    for key, value in raw.items():
        if key in general:
            continue
        key = str(key)
        try:
            scope = _parse_target(key, 0)
        except BudgetConfigError as e:
            raise WorthALookConfigError(str(e).replace('Budget ', "'large_charge' name ", 1)) from None
        rule = _parse_rule(f'large_charge.{key}', value)
        if scope.scope_type == SCOPE_TOTAL:
            if general:
                raise WorthALookConfigError(
                    "'large_charge' has both 'total' and 'times' or 'amount', which mean the same thing.\n"
                    "  Keep only one of them.")
            everywhere = rule
            continue
        if rule is not None:
            rule.scope = scope
        scopes.append((scope, rule))
    scopes.sort(key=lambda pair: _SPECIFICITY[pair[0].scope_type])
    return everywhere, scopes


def parse_worth_a_look(config) -> WorthALook:
    """Parse the optional ``worth_a_look`` block from settings.

    Raises:
        WorthALookConfigError: with an actionable message if it is malformed.
    """
    raw = (config or {}).get('worth_a_look')
    if raw is None or raw is True:
        return WorthALook()
    if raw is False:
        return WorthALook(enabled=False)
    if not isinstance(raw, dict):
        raise WorthALookConfigError(
            f"Setting 'worth_a_look' must be a list of settings, or false to turn it off, got: {raw!r}\n{EXAMPLE}")

    settings = WorthALook()
    for name, value in raw.items():
        if name == 'large_charge':
            settings.large_charge, settings.large_scopes = _parse_large(value)
        elif name in DEFAULTS:
            setattr(settings, name, _parse_check(name, value))
        elif name == 'ignore':
            entries = value if isinstance(value, list) else [] if value is None else [value]
            if any(isinstance(e, (dict, list, bool)) or e is None for e in entries):
                raise WorthALookConfigError(
                    "'ignore' must be a list of names.\n"
                    "  Example:\n"
                    "    ignore: [Amazon, Travel, Food/Groceries, 'tag:business']")
            settings.ignore = [str(e).strip() for e in entries]
        elif name == 'max_findings':
            count = _number(name, value, 1)
            if count != int(count):
                raise WorthALookConfigError(f"'max_findings' must be a whole number, got: {value}")
            settings.max_findings = int(count)
        else:
            raise _unknown('worth_a_look', name, [*DEFAULTS, 'ignore', 'max_findings'])
    return settings


def unmatched_names(settings: WorthALook, by_merchant) -> List[Dict[str, Any]]:
    """Names in the settings that match nothing in the data, usually a typo."""
    if not settings.enabled or not (settings.ignore or settings.large_scopes):
        return []
    merchants, others = {}, {}
    for key, data in by_merchant.items():
        merchant = data.get('name') or (key[0] if isinstance(key, tuple) else str(key))
        category, subcategory = data.get('category', ''), data.get('subcategory', '')
        merchants[merchant.lower()] = merchant
        if category:
            others[category.lower()] = category
        if category and subcategory:
            others[f'{category}/{subcategory}'.lower()] = f'{category}/{subcategory}'
        for txn in data.get('transactions', []):
            for tag in txn.get('tags') or []:
                others[f'{TAG_PREFIX}{tag}'.lower()] = f'{TAG_PREFIX}{tag}'

    problems = []
    for where, name, known in (
            [('large_charge', s.key, others) for s, _ in settings.large_scopes]
            + [('ignore', n, {**merchants, **others}) for n in settings.ignore]):
        lookup = _tidy(name)
        if lookup in known or name.lower() in known:
            continue
        close = difflib.get_close_matches(lookup, list(known), n=3, cutoff=0.6)
        problems.append({'setting': where, 'name': name, 'suggestions': [known[c] for c in close],
                         'is_merchant': name.lower() in merchants})
    return problems
