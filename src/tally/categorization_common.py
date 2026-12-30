"""
Shared vocabulary for the categorization review workflow.

Split out from `categorization` so the schema builder and the generator can both
depend on the rule-label format without importing each other.
"""

from collections import defaultdict
from dataclasses import dataclass, field
from typing import List, Optional


YAML_FILENAME = 'categorization.yaml'
HINTS_FILENAME = 'categorization.hints.yaml'
SCHEMA_FILENAME = 'categorization-schema.json'

# Fields tally owns and rewrites on every generation. Everything else in a row
# belongs to the user or the agent and is carried forward verbatim.
MACHINE_FIELDS = ('id', 'key', 'source', 'date', 'merchant', 'amount')

# Fields preserved across regeneration for a row that is still unknown.
# aiNotes is named for its owner: a blank then reads as "the agent wrote nothing
# here", not as an unanswered question the user still owes.
PRESERVED_FIELDS = ('aiNotes', 'useRule', 'newRule', 'edits')


class CategorizationError(Exception):
    """Raised when categorization.yaml exists but cannot be read.

    The message is user-facing and must say what to fix. The report has already
    been written by the time this is raised; the file is never modified.
    """


@dataclass
class CategorizationStatus:
    """Counts for the one status line `tally up` prints."""
    written: bool = False
    yaml_path: Optional[str] = None
    hints_path: Optional[str] = None
    schema_path: Optional[str] = None
    unknown_count: int = 0          # rows in the file after merge
    new_count: int = 0              # unknowns not present in the previous file
    carried_forward: int = 0        # still-unknown rows that kept their answers
    dropped_count: int = 0          # previously-unknown rows now matching a rule
    answered_still_unknown: int = 0 # carried rows that had an answer = failed apply
    awaiting_review: int = 0        # Phase 2 placeholder; always 0 in Phase 1


def format_rule_label(name, category, subcategory, tags=None):
    """Render a rule as the single-line label used in `useRule` values.

    Format: ``[Name] Category / Subcategory | tags: a, b``

    Category/subcategory are omitted for tag-only rules; the tags clause is
    omitted when the rule has no tags. This exact string is both the schema enum
    entry and what the agent reads back, so the two must never diverge.
    """
    label = f"[{name}]"
    parts = [p for p in (category, subcategory) if p]
    if parts:
        label += ' ' + ' / '.join(parts)
    if tags:
        label += ' | tags: ' + ', '.join(tags)
    return label


def rule_labels(rules):
    """Sorted, de-duplicated `useRule` labels for a rule list.

    Args:
        rules: list of 7-tuples from `merchant_utils.get_all_rules`,
            ``(pattern, merchant, category, subcategory, parsed, source, tags)``

    Two rules can agree on merchant, category, subcategory and tags while
    matching different things. Their labels are then identical, and de-duplicating
    would leave `useRule` naming a rule the agent cannot identify - it would have
    to guess which one to widen. Where that happens, and only there, the match
    expression is appended to tell them apart.

    Returns:
        Sorted list of unique label strings, case-insensitive by merchant name.
    """
    labels = {label for _name, label in named_rule_labels(rules)}
    return sorted(labels, key=str.lower)


def named_rule_labels(rules):
    """(merchant name, label) for every rule, labels as in `rule_labels`.

    Shared so the hints file only ever suggests a label the schema accepts.
    """
    patterns = defaultdict(set)
    entries = []
    for pattern, name, category, subcategory, _parsed, _source, tags in rules:
        label = format_rule_label(name, category, subcategory, tags)
        patterns[label].add(pattern)
        entries.append((name, label, pattern))
    return [
        (name, label if len(patterns[label]) < 2 else f"{label} | match: {pattern}")
        for name, label, pattern in entries
    ]


def rule_facets(rules):
    """Distinct category paths and tags across all rules.

    Used for the `edits.category` / `edits.tags` schema enums.

    Returns:
        Tuple of (category_paths, tags), each a sorted list.
        category_paths contains "Category / Subcategory" combinations plus the
        bare category, since Subcategory is its own column in merchants.rules
        and is allowed to be empty.
    """
    category_paths, tags = set(), set()
    for _pattern, _name, category, subcategory, _parsed, _source, rule_tags in rules:
        if category:
            category_paths.add(category)
            if subcategory:
                category_paths.add(f"{category} / {subcategory}")
        tags.update(t for t in (rule_tags or []) if t)
    return (
        sorted(category_paths, key=str.lower),
        sorted(tags, key=str.lower),
    )
