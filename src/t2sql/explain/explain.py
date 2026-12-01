"""Plain-English explanation of a SELECT, read from the sqlglot syntax tree. No model call.

The explainer walks the parsed query and turns each clause into one short sentence: what is read,
how tables are joined, which rows are kept, what is returned, how it is ordered and limited. It is
for people who need to check a generated query before trusting its numbers.

Rules of the module:
- It never raises. Odd SQL gets a generic line; a clause it cannot describe gets a placeholder.
- It knows no database by name. The caller passes the profile's dialect name, which is looked up
  with `get_dialect` (the only place that maps names to sqlglot dialects).
- The data dictionary is optional. When given, a literal compared with a column is followed by
  the dictionary's meaning for that value (e.g. status 'active' (has a live subscription)).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace

import sqlglot
from sqlglot import exp

from t2sql.core.dictionary_models import Dictionary
from t2sql.dialects import get_dialect

GENERIC_LINE = (
    "This query is too unusual to describe step by step; read the SQL to confirm what it does."
)
_PART_FAILED = "(this part of the query could not be described)"
_MAX_MEANING = 80

_WORDS: dict[type[exp.Expression], str] = {
    exp.EQ: "is",
    exp.NEQ: "is not",
    exp.GT: "is greater than",
    exp.GTE: "is at least",
    exp.LT: "is less than",
    exp.LTE: "is at most",
}
_TIME_WORDS: dict[type[exp.Expression], str] = {
    exp.GT: "is after",
    exp.GTE: "is on or after",
    exp.LT: "is before",
    exp.LTE: "is on or before",
}
_JOIN_WORDS = {"left": "Left-joins", "right": "Right-joins", "full": "Full-joins"}


@dataclass
class _Ctx:
    dialect: str | None  # sqlglot dialect name, None = sqlglot default
    dictionary: Dictionary | None = None
    aliases: dict[str, str] = field(default_factory=dict)  # alias or table name -> table name
    ctes: frozenset[str] = frozenset()  # names of WITH steps in scope
    qualify: bool = False  # True inside join conditions: show table.column


def explain_sql(sql: str, dialect_name: str, dictionary: Dictionary | None = None) -> list[str]:
    """Return short bullet sentences describing what `sql` does. Never raises."""
    try:
        bullets = _explain(sql, dialect_name, dictionary)
    except Exception:  # noqa: BLE001 - the explainer must never break a user's answer
        bullets = []
    return bullets or [GENERIC_LINE]


def _explain(sql: str, dialect_name: str, dictionary: Dictionary | None) -> list[str]:
    dialect = _sqlglot_name(dialect_name)
    tree = sqlglot.parse_one(sql, read=dialect)
    if tree is None:
        return []
    return _describe_query(tree, _Ctx(dialect=dialect, dictionary=dictionary))


def _sqlglot_name(dialect_name: str) -> str | None:
    try:
        return get_dialect(dialect_name).sqlglot_name
    except Exception:  # noqa: BLE001 - unknown dialect: parse with sqlglot's default
        return None


def _section(build: Callable[[], list[str]]) -> list[str]:
    try:
        return build()
    except Exception:  # noqa: BLE001 - one unusual clause must not hide the others
        return [_PART_FAILED]


# --- queries -------------------------------------------------------------------------------------


def _describe_query(node: exp.Expression, ctx: _Ctx) -> list[str]:
    if isinstance(node, exp.Subquery):
        node = node.this
    bullets: list[str] = []
    with_clause = node.args.get("with_")
    if with_clause is not None:
        names = frozenset(cte.alias for cte in with_clause.expressions)
        ctx = replace(ctx, ctes=ctx.ctes | names)
        for cte in with_clause.expressions:
            for line in _describe_query(cte.this, replace(ctx, aliases={})):
                bullets.append(f"Step '{cte.alias}': {line}")
    if isinstance(node, (exp.Union, exp.Intersect, exp.Except)):
        bullets.extend(_set_operation(node, ctx))
    elif isinstance(node, exp.Select):
        bullets.extend(_describe_select(node, ctx))
    else:
        kind = type(node).__name__.lower()
        bullets.append(f"Runs a {kind} statement, which is not explained in detail.")
    return bullets


def _set_operation(node: exp.Expression, ctx: _Ctx) -> list[str]:
    if isinstance(node, exp.Union):
        kind = "UNION ALL (keeps duplicates)" if node.args.get("distinct") is False else "UNION"
    else:
        kind = node.key.upper()
    bullets = [f"Combines two queries with {kind}."]
    bullets.extend(_describe_query(node.this, ctx))
    bullets.extend(f"Second query: {line}" for line in _describe_query(node.expression, ctx))
    return bullets


def _describe_select(select: exp.Select, ctx: _Ctx) -> list[str]:
    ctx = _with_aliases(ctx, select)
    out: list[str] = []
    out += _section(lambda: _source_lines(select, ctx))
    out += _section(lambda: _where_lines(select, ctx))
    out += _section(lambda: _group_lines(select, ctx))
    out += _section(lambda: _having_lines(select, ctx))
    out += _section(lambda: _returns_lines(select, ctx))
    out += _section(lambda: _distinct_lines(select))
    out += _section(lambda: _order_lines(select, ctx))
    out += _section(lambda: _limit_lines(select, ctx))
    return out


def _with_aliases(ctx: _Ctx, select: exp.Select) -> _Ctx:
    aliases: dict[str, str] = {}
    sources = [select.args.get("from_")] if select.args.get("from_") else []
    sources += [join.this for join in select.args.get("joins") or []]
    for source in sources:
        table = source.this if isinstance(source, exp.From) else source
        if isinstance(table, exp.Table):
            aliases[table.alias or table.name] = table.name
            aliases.setdefault(table.name, table.name)
    # With joins, show table.column so the reader can tell the tables apart.
    return replace(ctx, aliases=aliases, qualify=bool(select.args.get("joins")))


# --- sections ------------------------------------------------------------------------------------


def _source_lines(select: exp.Select, ctx: _Ctx) -> list[str]:
    lines: list[str] = []
    from_clause = select.args.get("from_")
    if from_clause is None:
        lines.append("Reads no table; the values are computed directly.")
    else:
        lines.append(f"Reads from {_source_name(from_clause.this, ctx)}.")
    join_ctx = replace(ctx, qualify=True)
    for join in select.args.get("joins") or []:
        name = _source_name(join.this, ctx)
        side = (join.args.get("side") or "").lower()
        word = _JOIN_WORDS.get(side, "Joins")
        if join.args.get("kind") == "CROSS" or join.args.get("kind") == "cross":
            lines.append(f"Cross-joins {name}: every row pairs with every row.")
        elif join.args.get("on") is not None:
            condition = _cond(join.args["on"], join_ctx)
            lines.append(f"{word} {name} on {condition}.")
        else:
            lines.append(f"Also reads {name} with no join condition (every combination of rows).")
    return lines


def _source_name(node: exp.Expression, ctx: _Ctx) -> str:
    if isinstance(node, exp.Table):
        if node.name in ctx.ctes:
            return f"the result of step '{node.name}'"
        text = node.name
        if node.db:
            text = f"{node.db}.{text}"
        if node.alias:
            text += f" (alias {node.alias})"
        return text
    if isinstance(node, exp.Subquery):
        alias = node.alias
        text = "a nested query" + (f" (called {alias})" if alias else "")
        tables = _tables_of(node.this)
        if tables:
            text += f" that reads {tables}"
        return text
    return _value(node, ctx)


def _where_lines(select: exp.Select, ctx: _Ctx) -> list[str]:
    where = select.args.get("where")
    if where is None:
        return []
    lines = [f"Keeps only rows where {_cond(c, ctx)}." for c in _conjuncts(where.this)]
    for sub in where.find_all(exp.Select):
        tables = _tables_of(sub)
        if tables:
            lines.append(f"A nested query in the filter reads {tables}.")
    return lines


def _group_lines(select: exp.Select, ctx: _Ctx) -> list[str]:
    group = select.args.get("group")
    if group is None or not group.expressions:
        return []
    return [f"Groups the results by {_join_and([_value(e, ctx) for e in group.expressions])}."]


def _having_lines(select: exp.Select, ctx: _Ctx) -> list[str]:
    having = select.args.get("having")
    if having is None:
        return []
    return [f"Keeps only groups where {_cond(having.this, ctx)}."]


def _returns_lines(select: exp.Select, ctx: _Ctx) -> list[str]:
    items = []
    for expression in select.expressions:
        if isinstance(expression, exp.Alias):
            items.append(f"{_value(expression.this, ctx)} (named {expression.alias})")
        else:
            items.append(_value(expression, ctx))
    items = [item for item in items if item]
    if not items:
        return []
    return [f"Returns {_join_and(items)}."]


def _distinct_lines(select: exp.Select) -> list[str]:
    return ["Removes duplicate rows from the result."] if select.args.get("distinct") else []


def _order_lines(select: exp.Select, ctx: _Ctx) -> list[str]:
    order = select.args.get("order")
    if order is None or not order.expressions:
        return []
    parts = []
    for item in order.expressions:
        direction = "descending" if item.args.get("desc") else "ascending"
        parts.append(f"{_value(item.this, ctx)} ({direction})")
    return [f"Sorted by {', then by '.join(parts)}."]


def _limit_lines(select: exp.Select, ctx: _Ctx) -> list[str]:
    lines = []
    limit = select.args.get("limit")
    if limit is not None:
        lines.append(f"Returns at most {_value(limit.expression, ctx)} rows.")
    offset = select.args.get("offset")
    if offset is not None:
        lines.append(f"Skips the first {_value(offset.expression, ctx)} rows.")
    return lines


# --- conditions ----------------------------------------------------------------------------------


def _conjuncts(node: exp.Expression) -> list[exp.Expression]:
    if isinstance(node, exp.Paren):
        return _conjuncts(node.this)
    if isinstance(node, exp.And):
        return _conjuncts(node.left) + _conjuncts(node.right)
    return [node]


def _cond(node: exp.Expression, ctx: _Ctx) -> str:
    if isinstance(node, exp.Paren):
        return _cond(node.this, ctx)
    if isinstance(node, exp.And):
        left = _cond_part(node.left, ctx, wrap_or=True)
        right = _cond_part(node.right, ctx, wrap_or=True)
        return f"{left} and {right}"
    if isinstance(node, exp.Or):
        return f"{_cond(node.left, ctx)} or {_cond(node.right, ctx)}"
    if isinstance(node, exp.Not):
        return _negation(node.this, ctx)
    if isinstance(node, exp.Is):
        if isinstance(node.expression, exp.Null):
            return f"{_value(node.this, ctx)} is missing"
        return f"{_value(node.this, ctx)} is {_value(node.expression, ctx)}"
    if isinstance(node, exp.In):
        return _in_phrase(node, ctx)
    if isinstance(node, exp.Between):
        low = _operand(node.args.get("low"), node.this, ctx)
        high = _operand(node.args.get("high"), node.this, ctx)
        return f"{_value(node.this, ctx)} is between {low} and {high}"
    if isinstance(node, (exp.Like, exp.ILike)):
        ignore = " (ignoring case)" if isinstance(node, exp.ILike) else ""
        return f"{_value(node.this, ctx)} matches pattern {_value(node.expression, ctx)}{ignore}"
    if isinstance(node, exp.Exists):
        return "a matching row exists in a nested query"
    if type(node) in _WORDS:
        return _compare(node, ctx)
    return _value(node, ctx)


def _cond_part(node: exp.Expression, ctx: _Ctx, wrap_or: bool) -> str:
    text = _cond(node, ctx)
    return f"({text})" if wrap_or and isinstance(node, exp.Or) else text


def _negation(node: exp.Expression, ctx: _Ctx) -> str:
    if isinstance(node, exp.Is) and isinstance(node.expression, exp.Null):
        return f"{_value(node.this, ctx)} is present"
    if isinstance(node, exp.In) and node.args.get("query") is not None:
        return f"{_value(node.this, ctx)} is not among the results of a nested query"
    if isinstance(node, exp.In):
        return f"{_value(node.this, ctx)} is not one of {_in_items(node, ctx)}"
    return f"not ({_cond(node, ctx)})"


def _in_phrase(node: exp.In, ctx: _Ctx) -> str:
    column = _value(node.this, ctx)
    if node.args.get("query") is not None:
        return f"{column} matches a value from a nested query"
    return f"{column} is {_in_items(node, ctx, joiner=' or ')}"


def _in_items(node: exp.In, ctx: _Ctx, joiner: str = " or ") -> str:
    return joiner.join(_operand(item, node.this, ctx) for item in node.expressions)


def _compare(node: exp.Expression, ctx: _Ctx) -> str:
    left, right = node.this, node.expression
    both_columns = isinstance(left, exp.Column) and isinstance(right, exp.Column)
    if both_columns and isinstance(node, exp.EQ):
        word = "equals"
    elif both_columns and isinstance(node, exp.NEQ):
        word = "does not equal"
    elif _is_time(node) and type(node) in _TIME_WORDS:
        word = _TIME_WORDS[type(node)]
    else:
        word = _WORDS[type(node)]
    return f"{_operand(left, right, ctx)} {word} {_operand(right, left, ctx)}"


def _is_time(node: exp.Expression) -> bool:
    if node.find(exp.Interval) is not None:
        return True
    for cast in node.find_all(exp.Cast):
        target = str(cast.to).upper()
        if "TIMESTAMP" in target or "DATE" in target:
            return True
    return False


def _operand(node: exp.Expression | None, other: exp.Expression, ctx: _Ctx) -> str:
    if node is None:
        return ""
    text = _value(node, ctx)
    if isinstance(node, exp.Literal) and isinstance(other, exp.Column):
        text += _meaning(other, node, ctx)
    return text


# --- values --------------------------------------------------------------------------------------


def _value(node: exp.Expression | None, ctx: _Ctx) -> str:
    if node is None:
        return ""
    if isinstance(node, (exp.Paren, exp.Alias, exp.Cast)):
        return _value(node.this, ctx)
    if isinstance(node, exp.Column):
        if ctx.qualify and node.table:
            return f"{node.table}.{node.name}"
        return node.name
    if isinstance(node, exp.Star):
        return "all columns"
    if isinstance(node, exp.Null):
        return "missing"
    if isinstance(node, exp.Boolean):
        return "true" if node.this else "false"
    if isinstance(node, exp.Literal):
        return f"'{node.this}'" if node.is_string else str(node.this)
    if isinstance(node, exp.Interval):
        return _interval(node, ctx)
    if isinstance(node, exp.Count):
        return _count(node, ctx)
    if isinstance(node, exp.Sum):
        return f"the sum of {_value(node.this, ctx)}"
    if isinstance(node, exp.Avg):
        return f"the average of {_value(node.this, ctx)}"
    if isinstance(node, exp.Max):
        return f"the maximum of {_value(node.this, ctx)}"
    if isinstance(node, exp.Min):
        return f"the minimum of {_value(node.this, ctx)}"
    if isinstance(node, exp.Div):
        return f"{_value(node.this, ctx)} divided by {_value(node.expression, ctx)}"
    if isinstance(node, exp.Mul):
        return f"{_value(node.this, ctx)} times {_value(node.expression, ctx)}"
    if isinstance(node, exp.Add):
        return f"{_value(node.this, ctx)} plus {_value(node.expression, ctx)}"
    if isinstance(node, exp.Sub):
        return f"{_value(node.this, ctx)} minus {_value(node.expression, ctx)}"
    if isinstance(node, exp.Round):
        places = node.args.get("decimals")
        text = f"{_value(node.this, ctx)} rounded"
        return f"{text} to {_value(places, ctx)} places" if places is not None else text
    if isinstance(node, exp.Case):
        return _case(node, ctx)
    if isinstance(node, exp.Coalesce):
        args = [node.this, *node.expressions]
        return f"the first non-missing value of {_join_and([_value(a, ctx) for a in args])}"
    if isinstance(node, (exp.Select, exp.Subquery, exp.Union)):
        return "the result of a nested query"
    return node.sql(dialect=ctx.dialect)


def _count(node: exp.Count, ctx: _Ctx) -> str:
    inner = node.this
    if inner is None or isinstance(inner, exp.Star):
        return "the number of rows"
    if isinstance(inner, exp.Distinct):
        expressions = inner.expressions
        if not expressions:
            return "the number of distinct rows"
        return f"the number of distinct {_value(expressions[0], ctx)}"
    return f"the number of rows where {_value(inner, ctx)} is present"


def _interval(node: exp.Interval, ctx: _Ctx) -> str:
    amount = node.this
    text = str(amount.this) if isinstance(amount, exp.Literal) else _value(amount, ctx)
    unit = node.args.get("unit")
    unit_text = unit.name.lower() if unit is not None and unit.name else ""
    return f"{text} {unit_text}".strip()


def _case(node: exp.Case, ctx: _Ctx) -> str:
    parts = [
        f"{_value(branch.args.get('true'), ctx)} when {_cond(branch.this, ctx)}"
        for branch in node.args.get("ifs") or []
    ]
    default = node.args.get("default")
    if default is not None:
        parts.append(f"otherwise {_value(default, ctx)}")
    return f"a conditional value ({'; '.join(parts)})"


def _meaning(column: exp.Column, literal: exp.Literal, ctx: _Ctx) -> str:
    """The dictionary's meaning for a literal compared with a column, or '' when there is none."""
    if ctx.dictionary is None or not literal.is_string:
        return ""
    table_name = _column_table(column, ctx)
    table = ctx.dictionary.tables.get(table_name) if table_name else None
    if table is None:
        return ""
    described = table.columns.get(column.name)
    if described is None:
        return ""
    text = (described.values.get(str(literal.this)) or "").strip()
    if not text:
        return ""
    if len(text) > _MAX_MEANING:
        text = text[: _MAX_MEANING - 3] + "..."
    return f" ({text})"


def _column_table(column: exp.Column, ctx: _Ctx) -> str | None:
    if column.table:
        return ctx.aliases.get(column.table, column.table)
    tables = set(ctx.aliases.values())
    return next(iter(tables)) if len(tables) == 1 else None


# --- helpers -------------------------------------------------------------------------------------


def _tables_of(node: exp.Expression) -> str:
    names: list[str] = []
    for table in node.find_all(exp.Table):
        if table.name and table.name not in names:
            names.append(table.name)
    return _join_and(names)


def _join_and(items: list[str]) -> str:
    items = [item for item in items if item]
    if not items:
        return ""
    if len(items) == 1:
        return items[0]
    return ", ".join(items[:-1]) + " and " + items[-1]
