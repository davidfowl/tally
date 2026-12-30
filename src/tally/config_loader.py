"""
Configuration loader for spending analysis.

Loads settings from YAML config files.
"""

import math
import os

import yaml

from .format_parser import parse_format_string, is_special_parser_type
from .section_engine import load_sections, SectionParseError
from .parsers import convert_amount, parse_amount
from .path_utils import resolve_data_source_paths
from .budgets import parse_budgets, BudgetConfigError
from .worth_a_look import parse_worth_a_look, WorthALookConfigError


def load_settings(config_dir, settings_file='settings.yaml'):
    """Load main settings from settings.yaml (or specified file)."""
    settings_path = os.path.join(config_dir, settings_file)

    if not os.path.exists(settings_path):
        raise FileNotFoundError(f"Settings file not found: {settings_path}")

    with open(settings_path, 'r', encoding='utf-8') as f:
        return yaml.safe_load(f)


def normalize_report_fields(value, label='report_fields'):
    """Coerce a report_fields setting into a list of capture names.

    YAML hands back whatever was typed. `report_fields: memo` is a bare string,
    which iterating treats as the four capture names m, e, m, o; an empty
    `report_fields:` is None, which is not iterable at all. Accept the bare
    string as the single name it plainly means, treat an empty value as "none",
    and reject anything else by name rather than letting it become a TypeError
    from somewhere further down.
    """
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if not isinstance(value, list) or not all(isinstance(f, str) for f in value):
        raise ValueError(
            f"{label} must be a capture name or a list of capture names, "
            f"got {type(value).__name__}: {value!r}"
        )
    return list(value)


def validate_exchange_rate(value, source_name):
    """Return exchange_rate as a float, or raise ValueError explaining how to fix it."""
    # bool is an int in Python, so `exchange_rate: yes` would otherwise mean 1
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or value <= 0):
        raise ValueError(
            f"Source '{source_name}': exchange_rate must be a number above 0, got {value!r}.\n"
            f"It is what one unit of this account's currency is worth in your report's "
            f"currency, e.g. exchange_rate: 0.15 (use a dot, not a comma)"
        )
    return float(value)


def resolve_source_format(source, warnings=None, report_fields=None):
    """
    Resolve the format specification for a data source.

    Handles two configuration styles:
    - type: 'amex' or 'boa' (predefined parsers, backward compatible)
    - format: '{date:%m/%d/%Y}, {description}, {amount}' (custom format string)

    For custom formats, also supports:
    - columns.description: Template for combining custom captures
      Example: "{merchant} ({type})" when format uses {type}, {merchant}
    - supplemental: true (data source is query-only, doesn't generate transactions)
    - report_fields: Capture names to surface in the report, e.g. [memo]
    - exchange_rate: Multiplier that converts amounts to the report's currency

    Args:
        source: Data source configuration dict
        warnings: Optional list to append deprecation warnings to
        report_fields: Global report_fields default, overridden by source-level
            report_fields. Names absent from this source are silently ignored,
            since a global default may reference fields only some sources have.

    Returns the source dict with additional keys:
    - '_parser_type': 'amex', 'boa', or 'generic'
    - '_format_spec': FormatSpec object (for generic parser) or None
    - '_supplemental': True if this is a supplemental (query-only) source
    """
    source = source.copy()
    source_name = source.get('name', 'unknown')

    # Check for deprecated account_type setting
    if 'account_type' in source:
        raise ValueError(
            f"Source '{source_name}': 'account_type' is no longer supported. "
            f"Use '{{-amount}}' to negate, or '{{+amount}}' for absolute value. "
            f"To filter income/deposits, add categorization rules with 'amount < 0' conditions. "
            f"Run 'tally inspect {source.get('file', '<file>')}' to see your data's sign convention."
        )

    # Check for deprecated skip_negative setting
    if 'skip_negative' in source:
        raise ValueError(
            f"Source '{source_name}': 'skip_negative' is no longer supported. "
            f"All transactions are now included. To filter credits/deposits, "
            f"categorize them with rules using 'amount < 0'. "
            f"Use '{{+amount}}' if both signs represent spending."
        )

    exchange_rate = None
    if 'exchange_rate' in source:
        exchange_rate = validate_exchange_rate(source['exchange_rate'], source_name)
        if 'format' not in source:
            raise ValueError(
                f"Source '{source_name}': exchange_rate needs 'format' instead of 'type'. "
                f"Run 'tally inspect {source.get('file', '<file>')}' to get a format string."
            )

    if 'format' in source:
        # Custom format string provided
        format_str = source['format']

        # {-amount} is a first-class feature for normalizing source sign conventions
        # No deprecation warning needed

        # Check for columns.description template
        columns = source.get('columns', {})
        description_template = columns.get('description') if isinstance(columns, dict) else None

        # Supplemental sources have relaxed validation (no {amount} required)
        is_supplemental = source.get('supplemental', False)

        try:
            format_spec = parse_format_string(format_str, description_template, supplemental=is_supplemental)

            # Apply explicit settings
            if 'delimiter' in source:
                format_spec.delimiter = source['delimiter']
            if 'has_header' in source:
                format_spec.has_header = source['has_header']
            if 'negate_amount' in source:
                format_spec.negate_amount = source['negate_amount']
            if 'tags_from_fields' in source:
                format_spec.tags_from_fields = source['tags_from_fields']

            format_spec.exchange_rate = exchange_rate

            available = set(format_spec.extra_fields or {}) | set(format_spec.custom_captures or {})
            if 'report_fields' in source:
                requested = normalize_report_fields(source['report_fields'])
                unknown = [f for f in requested if f not in available]
                if unknown:
                    raise ValueError(
                        f"Source '{source_name}': report_fields references field(s) "
                        f"{', '.join(sorted(unknown))} not captured by the format string.\n"
                        f"Captured fields: {', '.join(sorted(available)) or '(none)'}\n"
                        f"Add the field to your format, e.g. "
                        f"format: \"{{date}},{{description}},{{{unknown[0]}}},{{amount}}\""
                    )
                format_spec.report_fields = requested
            elif report_fields:
                global_fields = normalize_report_fields(
                    report_fields, label='report_fields (settings.yaml top level)'
                )
                format_spec.report_fields = [f for f in global_fields if f in available]

            source['_format_spec'] = format_spec
            source['_parser_type'] = 'generic'
        except ValueError as e:
            raise ValueError(f"Invalid format for source '{source_name}': {e}")

    elif 'type' in source:
        source_type = source['type'].lower()

        if is_special_parser_type(source_type):
            # Use legacy parser (amex, boa) - add deprecation warning
            if warnings is not None:
                warnings.append({
                    'type': 'deprecated',
                    'source': source_name,
                    'feature': f'type: {source_type}',
                    'message': f"Source '{source_name}' uses deprecated 'type: {source_type}'.",
                    'suggestion': "Use 'format' instead for better control.",
                    'example': f"  - name: {source_name}\n    format: \"{{date:%m/%d/%Y}}, {{description}}, {{amount}}\"",
                })
            source['_parser_type'] = source_type
            source['_format_spec'] = None
        else:
            raise ValueError(f"Unknown source type: '{source_type}'. Use 'format' instead.")

    else:
        raise ValueError(
            f"Data source '{source.get('name', 'unknown')}' must specify "
            "'format'. Use 'tally inspect <file>' to determine the format."
        )

    # Mark supplemental sources (query-only, don't generate transactions)
    source['_supplemental'] = source.get('supplemental', False)

    return source


def load_config(config_dir, settings_file='settings.yaml'):
    """Load all configuration files.

    Args:
        config_dir: Path to config directory containing settings.yaml and CSV files.
        settings_file: Name of the settings file to load (default: settings.yaml)

    Returns:
        dict with all configuration values
    """
    config_dir = os.path.abspath(config_dir)

    if not os.path.isdir(config_dir):
        raise FileNotFoundError(f"Config directory not found: {config_dir}")

    # Load main settings
    config = load_settings(config_dir, settings_file)

    # Collect deprecation warnings
    warnings = []

    # Process data sources to resolve format specs
    if config.get('data_sources'):
        config['data_sources'] = [
            resolve_source_format(source, warnings=warnings,
                                  report_fields=config.get('report_fields'))
            for source in config['data_sources']
        ]
    else:
        config['data_sources'] = []

    # Store warnings for CLI to display
    config['_warnings'] = warnings

    # Warn about removed home_locations/travel_locations feature
    removed_settings = []
    if 'home_locations' in config:
        removed_settings.append('home_locations')
    if 'home_state' in config:
        removed_settings.append('home_state')
    if 'travel_labels' in config:
        removed_settings.append('travel_labels')

    if removed_settings:
        warnings.append({
            'type': 'deprecated',
            'source': 'settings.yaml',
            'feature': ', '.join(removed_settings),
            'message': f"Settings '{', '.join(removed_settings)}' have been removed.",
            'suggestion': "Use merchant rules with a 'Travel' category instead. Remove these settings from settings.yaml.",
        })

    # Warn about deprecated 'year' setting
    if 'year' in config:
        warnings.append({
            'type': 'deprecated',
            'source': 'settings.yaml',
            'feature': 'year',
            'message': "Setting 'year' is deprecated.",
            'suggestion': "Use 'title' instead to set a custom report title.",
            'example': 'title: "2025 Budget Analysis"',
        })

    # Store config dir for reference
    config['_config_dir'] = config_dir

    # Currency format for display (default: USD)
    config['currency_format'] = config.get('currency_format', '${amount}')

    # Rule matching mode: 'first_match' (default, backwards compatible) or 'most_specific'
    rule_mode = config.get('rule_mode', 'first_match')
    if rule_mode not in ('first_match', 'most_specific'):
        warnings.append({
            'type': 'warning',
            'source': 'settings.yaml',
            'message': f"Invalid rule_mode: '{rule_mode}'. Using 'first_match'.",
            'suggestion': "Use 'first_match' or 'most_specific'.",
        })
        rule_mode = 'first_match'
    config['rule_mode'] = rule_mode

    # Duplicate transaction detection (default on). Overlapping exports are easy
    # to create with folder/glob sources and silently double count.
    duplicate_check = config.get('duplicate_check', True)
    if isinstance(duplicate_check, str):
        duplicate_check = duplicate_check.strip().lower() not in ('off', 'false', 'no', '0')
    config['duplicate_check'] = bool(duplicate_check)

    # Budget targets (optional). Parsed here so that a malformed block is
    # reported once, with the same message, by every command.
    config['_budgets'] = []
    config['_budget_error'] = None
    try:
        config['_budgets'] = parse_budgets(config)
    except BudgetConfigError as e:
        config['_budget_error'] = str(e)

    # What the "Worth a Look" list reports (optional).
    config['_worth_a_look'] = None
    config['_worth_a_look_error'] = None
    try:
        config['_worth_a_look'] = parse_worth_a_look(config)
    except WorthALookConfigError as e:
        config['_worth_a_look_error'] = str(e)


    # Load merchants file (optional - merchants_file in settings.yaml)
    # This is the new .rules format; merchant_categories.csv is deprecated
    merchants_file = config.get('merchants_file')
    if merchants_file:
        budget_dir = os.path.dirname(config_dir)
        merchants_path = os.path.join(budget_dir, merchants_file)
        if os.path.exists(merchants_path):
            config['_merchants_file'] = merchants_path
            config['_merchants_format'] = 'new'  # .merchants format
        else:
            warnings.append({
                'type': 'warning',
                'source': 'settings.yaml',
                'message': f"Merchants file not found: {merchants_file}",
                'suggestion': f"Create {merchants_file} or remove merchants_file from settings.yaml",
            })
            config['_merchants_file'] = None
            config['_merchants_format'] = None
    else:
        # No merchants_file configured - check for legacy CSV
        csv_file = os.path.join(config_dir, 'merchant_categories.csv')
        if os.path.exists(csv_file):
            config['_merchants_file'] = csv_file
            config['_merchants_format'] = 'csv'  # Legacy format
        else:
            config['_merchants_file'] = None
            config['_merchants_format'] = None

    # Categorization review file generation: opt-in, so `tally up` adds no
    # files to config/ unless asked. Needs merchants_file and unknown merchants.
    # Named with a verb because it is a boolean — the '_file' suffix in this
    # file (merchants_file, views_file) means "path to a file".
    generate = config.get('generate_categorization_file', False)
    if not isinstance(generate, bool):
        warnings.append({
            'type': 'warning',
            'source': 'settings.yaml',
            'message': f"Invalid generate_categorization_file: '{generate}'. Using 'false'.",
            'suggestion': "Use 'true' or 'false'.",
        })
        generate = False
    config['generate_categorization_file'] = generate

    # Load view definitions (optional - views_file in settings.yaml)
    views_file = config.get('views_file')
    if views_file:
        # Resolve path relative to config directory's parent (budget directory)
        budget_dir = os.path.dirname(config_dir)
        views_path = os.path.join(budget_dir, views_file)
        if os.path.exists(views_path):
            try:
                config['sections'] = load_sections(views_path)
                config['_views_file'] = views_path
            except SectionParseError as e:
                warnings.append({
                    'type': 'error',
                    'source': views_file,
                    'message': f"Error loading views: {e}",
                    'suggestion': f"Fix the syntax error in {views_file}",
                })
                config['sections'] = None
                config['_views_file'] = None
        else:
            warnings.append({
                'type': 'warning',
                'source': 'settings.yaml',
                'message': f"Views file not found: {views_file}",
                'suggestion': f"Create {views_file} or remove views_file from settings.yaml",
            })
            config['sections'] = None
            config['_views_file'] = None
    else:
        # No views_file configured - views feature is optional
        config['sections'] = None
        config['_views_file'] = None

    return config


def load_supplemental_sources(config, config_dir):
    """
    Load supplemental data sources as queryable row dictionaries.

    Supplemental sources (marked with supplemental: true) are loaded into memory
    but don't generate transactions. They can be queried from rule expressions
    using list comprehensions.

    Args:
        config: Config dict from load_config()
        config_dir: Path to config directory

    Returns:
        Dict mapping source names to list of row dicts.
        Each row dict has fields from the source's format string.
        Example: {'amazon_orders': [{'date': date(...), 'item': 'Book', 'amount': 12.99}, ...]}
    """
    import csv
    from datetime import datetime

    data_sources = {}

    for source in config.get('data_sources', []):
        if not source.get('_supplemental', False):
            continue

        source_name = source.get('name', '').lower()
        if not source_name:
            continue

        # Find files (supports directories and globs)
        source_files, _ = resolve_data_source_paths(config_dir, source.get('file'))
        if not source_files:
            continue

        format_spec = source.get('_format_spec')
        if not format_spec:
            continue

        # Parse the CSV file into row dicts
        rows = []
        for filepath in source_files:
            try:
                with open(filepath, 'r', encoding='utf-8', errors='replace') as f:
                    # Handle delimiter: None means comma (default)
                    delimiter = format_spec.delimiter
                    if delimiter == 'tab':
                        delimiter = '\t'
                    elif delimiter == 'whitespace' or delimiter is None:
                        delimiter = ','

                    reader = csv.reader(f, delimiter=delimiter)

                    # Skip header if specified
                    if format_spec.has_header:
                        next(reader, None)

                    # Build column map from format_spec
                    # custom_captures: {'symbol': 1, 'action': 2, ...}
                    column_map = {}
                    # (extra_fields holds them when the format also has {description})
                    captures = {**(format_spec.custom_captures or {}), **(format_spec.extra_fields or {})}
                    for name, col_idx in captures.items():
                        column_map[name.lower()] = col_idx

                    # Add standard columns
                    column_map['date'] = format_spec.date_column
                    if format_spec.amount_column is not None:
                        column_map['amount'] = format_spec.amount_column
                    if format_spec.description_column is not None:
                        column_map['description'] = format_spec.description_column

                    for line in reader:
                        if not line or all(not cell.strip() for cell in line):
                            continue

                        # Parse row according to column map
                        row = {}
                        for field_name, col_idx in column_map.items():
                            if col_idx >= len(line):
                                continue

                            value = line[col_idx].strip()

                            # Type conversion
                            if field_name == 'date':
                                try:
                                    row[field_name] = datetime.strptime(value, format_spec.date_format).date()
                                except ValueError:
                                    row[field_name] = value
                            elif field_name in ('amount', 'item_amount', 'price', 'total', 'proceeds', 'costbasis', 'gainloss', 'grosspay', 'federal', 'state', 'socialsec', 'medicare', '401k', 'hsa', 'netpay', 'shares'):
                                try:
                                    row[field_name] = parse_amount(
                                        value, source.get('decimal_separator', '.')) if value else 0.0
                                except ValueError:
                                    row[field_name] = 0.0
                            else:
                                row[field_name] = value

                        if isinstance(row.get('amount'), float):
                            row['amount'] = convert_amount(row['amount'], format_spec.exchange_rate)

                        if row:
                            rows.append(row)

            except Exception:
                # Skip files that can't be loaded
                continue

        if rows:
            data_sources[source_name] = rows

    return data_sources
