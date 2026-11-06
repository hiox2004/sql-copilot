"""Render the schema and dictionary as compact text for the model prompt.

This is what retrieval will hand to the prompt builder: a few tables (or, for a no-retrieval
baseline, all of them) described with columns, allowed values, rules and metrics. Personal-data
columns (`pii: true`) are never shown, so the model cannot even learn they exist.

`value_hints=True` also appends the allowed values of small closed value sets to the column
list (e.g. `status varchar in {active, canceled}`) so the model copies the exact literal. It is
off by default so the prompt stays byte-identical until an A/B run says otherwise.
"""

import re
from collections.abc import Collection
from datetime import datetime

from t2sql.core.dictionary_models import Dictionary, Table
from t2sql.core.metric_render import render_metric_sql
from t2sql.core.schema_models import ColumnInfo, SchemaInfo

MAX_HINT_VALUES = 12  # a column with more allowed values is not a "small closed set": no hint
MAX_HINT_CHARS_PER_TABLE = 600  # total length of hint text added per table

_SHORT_TYPES = {
    "timestamp with time zone": "timestamptz",
    "timestamp without time zone": "timestamp",
    "character varying": "varchar",
    "double precision": "float",
}


CATALOG_DESCRIPTION_CHARS = 200

def _short(data_type: str) -> str:
    return _SHORT_TYPES.get(data_type, data_type)


def _value_set(col: ColumnInfo, entry: Table | None) -> list[str]:
    """Allowed values from the CHECK constraint, then any extra ones the dictionary lists."""
    values = list(col.enum_values)
    if entry is not None and col.name in entry.columns:
        for value in entry.columns[col.name].values:
            if value not in values:
                values.append(value)
    return values


def _column_hint(col: ColumnInfo, entry: Table | None) -> str:
    """Compact allowed-values text for one column, or "" when there is no small closed set."""
    values = _value_set(col, entry)
    if not values or len(values) > MAX_HINT_VALUES:
        return ""
    return "in {" + ", ".join(values) + "}"


def render_tables(
    schema: SchemaInfo,
    dictionary: Dictionary,
    tables: Collection[str] | None = None,
    value_hints: bool = False,
) -> str:
    """One block per table: description, columns with types, keys, allowed values."""
    blocked = dictionary.blocked_columns()
    wanted = set(tables) if tables is not None else None
    lines: list[str] = []
    for table in schema.tables:
        if wanted is not None and table.name not in wanted:
            continue
        entry = dictionary.tables.get(table.name)
        parts: list[str] = []
        hint_chars = 0
        for col in table.columns:
            if (table.name, col.name) in blocked:
                continue
            part = f"{col.name} {_short(col.data_type)}"
            if value_hints:
                hint = _column_hint(col, entry)
                if hint and hint_chars + len(hint) <= MAX_HINT_CHARS_PER_TABLE:
                    part += f" {hint}"
                    hint_chars += len(hint)
            parts.append(part)
        columns = ", ".join(parts)
        head = f"TABLE {table.name}({columns})"
        if entry is not None:
            head += f" -- {entry.description}"
        lines.append(head)
        for fk in table.foreign_keys:
            cols, ref_cols = ", ".join(fk.columns), ", ".join(fk.ref_columns)
            lines.append(f"  FK {cols} -> {fk.ref_table}({ref_cols})")
        if entry is not None:
            for col_name, col in entry.columns.items():
                if (table.name, col_name) in blocked:
                    continue
                if col.values:
                    meanings = "; ".join(f"{v} = {d}" for v, d in col.values.items())
                    lines.append(f"  {col_name} values: {meanings}")
                elif col.unit == "cents":
                    lines.append(f"  {col_name} is money in cents")
    return "\n".join(lines)


def render_rules(dictionary: Dictionary) -> str:
    return "\n".join(f"- {rule.text}" for rule in dictionary.global_rules)


def render_metrics(dictionary: Dictionary, today: datetime) -> str:
    out = []
    for name, metric in dictionary.metrics.items():
        out.append(f"{name}: {metric.description}\n  SQL: {render_metric_sql(metric, today)}")
    return "\n".join(out)


def render_catalog(schema: SchemaInfo, dictionary: Dictionary) -> str:
    """One line per table of the whole schema: name and dictionary description. No columns.

    Used by the retrieval fallback so the model knows which tables exist. A description that
    names a PII column is dropped (the same rule the retrieval index uses), and descriptions are
    cut to CATALOG_DESCRIPTION_CHARS characters.
    """
    pii_names = {c.lower() for _, c in dictionary.blocked_columns()}
    lines: list[str] = []
    for table in schema.tables:
        entry = dictionary.tables.get(table.name)
        text = entry.description if entry is not None else ""
        words = set(re.findall(r"[a-z0-9_]+", text.lower()))  # PII names in the whole text
        first = text.split(". ")[0].rstrip(". ")  # one line: the first sentence only
        if first and not (words & pii_names):
            lines.append(f"{table.name}: {first[:CATALOG_DESCRIPTION_CHARS]}")
        else:
            lines.append(table.name)
    return "\n".join(lines)


def render_context(
    schema: SchemaInfo,
    dictionary: Dictionary,
    today: datetime,
    tables: Collection[str] | None = None,
    value_hints: bool = False,
    catalog: bool = False,
) -> str:
    """Everything the model needs besides the question. `tables=None` means all tables.

    `catalog=True` (fallback only) adds a names-and-descriptions list of the whole schema before
    the detailed tables. With the default the text is byte-identical to the earlier context.
    """
    head = ""
    if catalog:
        head = f"## All tables (names only)\n{render_catalog(schema, dictionary)}\n\n"
    return (
        "## Business rules\n"
        f"{render_rules(dictionary)}\n\n"
        f"{head}"
        "## Tables\n"
        f"{render_tables(schema, dictionary, tables, value_hints=value_hints)}\n\n"
        "## Business metrics (reference SQL)\n"
        f"{render_metrics(dictionary, today)}"
    )
