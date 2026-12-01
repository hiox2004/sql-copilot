"""Safety layers 2-4: parse the generated SQL and decide whether it may run.

Layer 1 (the read-only database role) lives in the database. This module is the next line of
defense and works on the SQL text *before* it ever reaches the database:

  - exactly one statement, and it must be a plain SELECT (or WITH ... SELECT / UNION of SELECTs);
  - nothing that writes or changes settings anywhere in the tree (a DELETE hidden in a CTE still
    parses as a "Select" at the root, so the whole tree is inspected, not just the root);
  - no dangerous functions (sleep, file access, ...) and no system catalogs;
  - only tables the dictionary knows about;
  - no column flagged `pii` in the dictionary, including through `SELECT *`;
  - no column-alias list (`users AS u(a, b, c)`) that could rename a pii column by position;
  - a LIMIT is always present and never larger than `max_rows`.

`guard_sql` returns the (possibly rewritten) SQL or raises `GuardViolation`.
"""

import re
from collections.abc import Collection
from dataclasses import dataclass

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from t2sql.dialects.base import Dialect, GuardPolicy

DEFAULT_MAX_ROWS = 1000

# U&"..." / U&'...' spell identifiers with escapes, so a name filter on the text never sees them.
_UNICODE_ESCAPE = re.compile(r"(?<![\w\"'.])u&\s*[\"']", re.IGNORECASE)

# Anything that writes, changes structure, changes settings or runs a command.
_FORBIDDEN_NODES: tuple[type[exp.Expression], ...] = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Merge,
    exp.Drop,
    exp.Create,
    exp.Alter,
    exp.TruncateTable,
    exp.Grant,
    exp.Copy,
    exp.Set,
    exp.Command,
    exp.Into,
    exp.Transaction,
    exp.Commit,
    exp.Rollback,
    exp.Use,
    exp.Lock,  # SELECT ... FOR UPDATE takes row locks
)


class GuardViolation(Exception):
    """The SQL was refused. `rule` is a short machine-friendly name; the message explains."""

    def __init__(self, rule: str, message: str):
        super().__init__(f"[{rule}] {message}")
        self.rule = rule
        self.message = message


@dataclass(frozen=True)
class GuardResult:
    sql: str  # the SQL that is safe to send (LIMIT enforced)
    limit_added: bool  # True when the guard had to add or lower the LIMIT


def guard_sql(
    sql: str,
    *,
    dialect: Dialect,
    allowed_tables: Collection[str],
    blocked_columns: Collection[tuple[str, str]] = (),
    max_rows: int = DEFAULT_MAX_ROWS,
) -> GuardResult:
    if _UNICODE_ESCAPE.search(sql):
        raise GuardViolation(
            "unicode_escape", "Unicode-escaped identifiers (U&\"...\") are not allowed"
        )
    tree = _parse_single_statement(sql, dialect.sqlglot_name)
    policy = dialect.guard_policy
    while isinstance(tree, exp.Subquery) and not tree.args.get("alias"):
        tree = tree.this  # "(SELECT ...)" as the whole statement: judge the SELECT inside it

    if not isinstance(tree, exp.Select | exp.Union | exp.Subquery):
        raise GuardViolation("not_select", f"only SELECT is allowed, got {type(tree).__name__}")

    for node in tree.walk():
        if isinstance(node, _FORBIDDEN_NODES):
            raise GuardViolation(
                "forbidden_statement", f"{type(node).__name__} is not allowed in a query"
            )
        if isinstance(node, exp.Join) and str(node.args.get("method") or "").upper() == "NATURAL":
            raise GuardViolation(
                "natural_join",
                "NATURAL JOIN joins on every shared column implicitly and can leak personal data; "
                "write an explicit JOIN ... ON",
            )
        if isinstance(node, exp.Func):
            _check_function(node, policy)

    tables = _check_tables(tree, {t.lower() for t in allowed_tables}, policy)
    blocked = {(t.lower(), c.lower()) for t, c in blocked_columns}
    _check_column_aliases(tree, {t for t, _ in blocked})
    _check_pii(tree, tables, blocked)
    return _enforce_limit(tree, dialect.sqlglot_name, max_rows)


def _parse_single_statement(sql: str, dialect: str) -> exp.Expression:
    try:
        statements = sqlglot.parse(sql, read=dialect)
    except SqlglotError as exc:
        raise GuardViolation("unparseable", f"cannot parse the SQL: {exc}") from exc
    statements = [s for s in statements if s is not None]
    if len(statements) != 1:
        raise GuardViolation("multiple_statements", f"expected 1 statement, got {len(statements)}")
    return statements[0]


def _check_function(node: exp.Func, policy: GuardPolicy) -> None:
    anonymous = isinstance(node, exp.Anonymous)
    name = (node.name if anonymous else node.sql_name()).lower()
    if name in policy.blocked_functions or name.startswith(policy.blocked_function_prefixes):
        raise GuardViolation("blocked_function", f"function {name}() is not allowed")
    if anonymous and name not in policy.allowed_anonymous_functions:
        raise GuardViolation(
            "function_not_allowed", f"function {name}() is not on the allowed list"
        )


def _check_tables(
    tree: exp.Expression, allowed: set[str], policy: GuardPolicy
) -> dict[str, set[str]]:
    """Return {alias or name: real table names} and reject unknown or system tables.

    The map is flat on purpose: each key lists every table it may name anywhere in the query, so
    a column check that only needs "could this key mean a PII table?" stays conservative. The
    ambiguity rule is separate: one key naming two different tables is refused only when the two
    uses can see each other (same scope, or one nested in the other). Sibling subqueries that
    reuse an alias for different tables do not shadow each other, so they are allowed.
    """
    cte_names = {cte.alias_or_name.lower() for cte in tree.find_all(exp.CTE)}
    scope: dict[str, set[str]] = {}
    # key -> [(real table, id of its own SELECT scope, ids of every SELECT enclosing it)]
    uses: dict[str, list[tuple[str, int, frozenset[int]]]] = {}
    for table in tree.find_all(exp.Table):
        if isinstance(table.this, exp.Func):
            continue  # a table-valued function such as generate_series(); _check_function vets it
        name = table.name.lower()
        in_system_schema = bool(table.db) and table.db.lower() in policy.system_schemas
        if in_system_schema or name.startswith(policy.system_table_prefixes):
            raise GuardViolation("system_table", f"system table {name!r} is not allowed")
        if name in cte_names and not table.db and name in _cte_names_visible(table):
            continue  # a reference to a WITH ... AS name, not a real table
        if table.db and table.db.lower() != policy.default_schema:
            raise GuardViolation("unknown_schema", f"schema {table.db!r} is not allowed")
        if name not in allowed:
            raise GuardViolation("unknown_table", f"table {name!r} is not in the dictionary")
        own_scope = _own_scope_id(table, tree)
        enclosing = _enclosing_select_ids(table)
        for key in ((table.alias_or_name or name).lower(), name):
            for other, other_scope, other_enclosing in uses.get(key, []):
                if other == name:
                    continue
                # Refuse only when one use is inside the other's scope: same scope, or nested.
                if own_scope in other_enclosing or other_scope in enclosing:
                    raise GuardViolation(
                        "ambiguous_alias",
                        f"{key!r} names more than one table; use distinct aliases",
                    )
            uses.setdefault(key, []).append((name, own_scope, enclosing))
            scope.setdefault(key, set()).add(name)
    return scope


def _enclosing_select_ids(node: exp.Expression) -> frozenset[int]:
    """Ids of the SELECTs whose names this node can see, itself included.

    A WITH clause opens its own scope: a CTE body cannot see the FROM of the query that owns the
    WITH, so that owner is not counted as enclosing it.
    """
    ids: set[int] = set()
    child: exp.Expression = node
    parent = node.parent
    while parent is not None:
        if isinstance(parent, exp.Select) and not isinstance(child, exp.With):
            ids.add(id(parent))
        child, parent = parent, parent.parent
    return frozenset(ids)


def _own_scope_id(node: exp.Expression, tree: exp.Expression) -> int:
    """The SELECT whose FROM clause owns this node (the root when there is none)."""
    owner = node.find_ancestor(exp.Select)
    return id(owner if owner is not None else tree)


def _cte_names_visible(table: exp.Table) -> set[str]:
    """WITH names a bare table name can refer to at this spot (Postgres scoping rules).

    A name inside a WITH ... AS body refers to an earlier CTE of the same WITH only, or to any CTE
    of it under WITH RECURSIVE. Anywhere else in a statement that owns a WITH, any of its CTEs is
    visible. Outside those, the name is a real table. A CTE that shadows a real table name
    (WITH users AS (SELECT email FROM users)) therefore still reads the real table, and the
    dictionary and PII checks apply to it.
    """
    names: set[str] = set()
    prev: exp.Expression = table
    anc = table.parent
    while anc is not None:
        if isinstance(anc, exp.CTE) and isinstance(anc.parent, exp.With):
            with_node = anc.parent
            siblings = list(with_node.expressions)
            if with_node.args.get("recursive"):
                visible = siblings
            else:
                position = next(i for i, c in enumerate(siblings) if c is anc)
                visible = siblings[:position]
            names |= {c.alias_or_name.lower() for c in visible}
        owner_with = anc.args.get("with_") or anc.args.get("with")  # sqlglot names it either way
        if isinstance(owner_with, exp.With) and owner_with is not prev:
            names |= {c.alias_or_name.lower() for c in owner_with.expressions}
        prev, anc = anc, anc.parent
    return names


def _check_column_aliases(tree: exp.Expression, pii_tables: set[str]) -> None:
    """Refuse column-alias lists that could rename a personal-data column.

    `users AS u(a, b, c)` renames the columns by position, so `u.c` is email and the name checks
    never see it. A list on a base table is refused outright (code column_alias_list). A list on a
    derived table, a CTE or a table function is refused when its body reads a pii table, directly
    or through a WITH name (followed to its body). Lists over safe bodies are allowed.
    """
    if not pii_tables:
        return
    ctes: dict[str, list[exp.CTE]] = {}
    for cte in tree.find_all(exp.CTE):
        ctes.setdefault(cte.alias_or_name.lower(), []).append(cte)
    for alias in tree.find_all(exp.TableAlias):
        if not alias.columns:
            continue
        owner = alias.parent
        if isinstance(owner, exp.Table) and not isinstance(owner.this, exp.Func):
            raise GuardViolation(
                "column_alias_list",
                f"column aliases on table {owner.name.lower()!r} could rename personal-data "
                "columns; refer to the columns by their real names",
            )
        if _reads_tables(owner, pii_tables, ctes, set()):
            raise GuardViolation(
                "column_alias_list",
                "column aliases on a subquery or WITH name that reads personal data are not "
                "allowed; refer to the columns by their real names",
            )


def _reads_tables(
    node: exp.Expression,
    names: set[str],
    ctes: dict[str, list[exp.CTE]],
    seen: set[str],
) -> bool:
    """True when `node` reads a table in `names`, directly or through WITH names it uses."""
    for table in node.find_all(exp.Table):
        name = table.name.lower()
        if name in names:
            return True
        if name in ctes and name not in seen:
            seen.add(name)
            if any(_reads_tables(cte, names, ctes, seen) for cte in ctes[name]):
                return True
    return False


def _check_pii(
    tree: exp.Expression, scope: dict[str, set[str]], blocked: set[tuple[str, str]]
) -> None:
    if not blocked:
        return
    tables_in_query = set().union(*scope.values()) if scope else set()
    blocked_here = {(t, c) for t, c in blocked if t in tables_in_query}
    if not blocked_here:
        return
    blocked_names_here = {c for _, c in blocked_here}
    tables_with_pii = {t for t, _ in blocked_here}
    # JOIN ... USING (email) matches on the column without naming it in a Column node.
    for join in tree.find_all(exp.Join):
        for using in join.args.get("using") or []:
            if isinstance(using, exp.Expression) and using.name.lower() in blocked_names_here:
                raise GuardViolation(
                    "pii_column", f"JOIN ... USING ({using.name.lower()}) matches personal data"
                )

    for star in tree.find_all(exp.Star):
        if isinstance(star.parent, exp.Count):
            continue  # COUNT(*) reads no column values
        if _star_exposes_pii(star, tree, scope, tables_with_pii):
            raise GuardViolation(
                "pii_star", "SELECT * would include personal-data columns; list columns instead"
            )

    blocked_names = {c for _, c in blocked_here}
    for column in tree.find_all(exp.Column):
        name = column.name.lower()
        # A bare table alias used as a value, e.g. row_to_json(u), returns the whole row.
        if not column.table and scope.get(name, set()) & tables_with_pii:
            raise GuardViolation(
                "pii_whole_row", f"{name!r} would expose a whole row including personal data"
            )
        if name not in blocked_names:
            continue
        qualifier = column.table.lower() if column.table else None
        tables = scope[qualifier] if qualifier in scope else tables_in_query
        if any((t, name) in blocked_here for t in tables):
            raise GuardViolation("pii_column", f"column {name!r} holds personal data")


def _star_exposes_pii(
    star: exp.Star, tree: exp.Expression, scope: dict[str, set[str]], pii_tables: set[str]
) -> bool:
    """Does this `*` (or `alias.*`) expand to a column of a PII table?

    `alias.*` is judged by the tables that alias names. A bare `*` is judged by the FROM clause
    of its own SELECT: every table it reads, directly or through a derived table or a WITH name
    (followed to its body). The WHERE, select list and other subqueries do not change what `*`
    returns, so `SELECT * FROM plans WHERE id IN (SELECT id FROM users)` stays allowed. Anything
    not reachable from the FROM is judged by the column rules, which see every column name.
    """
    if isinstance(star.parent, exp.Column) and star.parent.table:
        qualifier = star.parent.table.lower()
        if qualifier in scope:
            return bool(scope[qualifier] & pii_tables)
    owner = star.find_ancestor(exp.Select)
    if owner is None:
        return bool(pii_tables)  # no SELECT to scope it: fail closed
    from_clause: list[exp.Expression] = []
    for key in ("from_", "laterals", "joins"):
        value = owner.args.get(key)
        from_clause.extend(value if isinstance(value, list) else [value])
    ctes: dict[str, list[exp.Expression]] = {}
    for cte in tree.find_all(exp.CTE):
        ctes.setdefault(cte.alias_or_name.lower(), []).append(cte)
    read: set[str] = set()
    expanded: set[str] = set()
    pending = [node for node in from_clause if node is not None]
    while pending:
        node = pending.pop()
        for table in node.find_all(exp.Table):
            if isinstance(table.this, exp.Func):
                continue
            name = table.name.lower()
            read.add(name)
            if name in ctes and name not in expanded:
                expanded.add(name)
                pending.extend(ctes[name])
    return bool(read & pii_tables)


def _enforce_limit(tree: exp.Expression, dialect: str, max_rows: int) -> GuardResult:
    current = tree.args.get("limit")
    value = _literal_int(current.expression) if isinstance(current, exp.Limit) else None
    if value is not None and value <= max_rows:
        return GuardResult(tree.sql(dialect=dialect), limit_added=False)
    limited = tree.limit(max_rows, copy=True)
    return GuardResult(limited.sql(dialect=dialect), limit_added=True)


def _literal_int(node: exp.Expression) -> int | None:
    if isinstance(node, exp.Literal) and not node.is_string:
        try:
            return int(node.this)
        except ValueError:
            return None
    return None
