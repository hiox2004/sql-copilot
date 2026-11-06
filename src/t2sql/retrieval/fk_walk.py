"""Add tables connected to seed tables by foreign keys (bounded, deterministic).

A foreign key links two tables in either direction: the table holding the key points at the
parent, and the parent is what other tables point back to. Both directions count as one hop.
"""

from __future__ import annotations

from collections import deque

from t2sql.core.schema_models import SchemaInfo


def _neighbours(schema: SchemaInfo) -> dict[str, set[str]]:
    links: dict[str, set[str]] = {t.name: set() for t in schema.tables}
    for table in schema.tables:
        for fk in table.foreign_keys:
            if fk.ref_table not in links:
                continue  # reference to a table outside this schema
            links[table.name].add(fk.ref_table)
            links[fk.ref_table].add(table.name)
    return links


def expand_with_fk(
    seeds: list[str], schema: SchemaInfo, hops: int = 1, limit: int = 8
) -> list[str]:
    """Seeds first (in the order given), then tables reachable within `hops` foreign-key steps.

    Breadth-first; neighbours of a table are visited in name order, so the output is stable.
    The result never has more than `limit` names; seeds are never dropped in favour of expansion.
    Unknown seed names raise ValueError rather than being silently ignored.
    """
    if hops < 0:
        raise ValueError("hops must be >= 0")
    if limit < 1:
        raise ValueError("limit must be >= 1")
    links = _neighbours(schema)
    unknown = [s for s in seeds if s not in links]
    if unknown:
        raise ValueError(f"seed tables not in schema: {unknown}")

    result: list[str] = []
    for seed in seeds:
        if seed not in result:
            result.append(seed)
    result = result[:limit]
    if len(result) >= limit or hops == 0:
        return result

    seen = set(result)
    frontier: deque[tuple[str, int]] = deque((s, 0) for s in result)
    while frontier and len(result) < limit:
        name, depth = frontier.popleft()
        if depth >= hops:
            continue
        for neighbour in sorted(links[name]):
            if neighbour in seen:
                continue
            seen.add(neighbour)
            result.append(neighbour)
            frontier.append((neighbour, depth + 1))
            if len(result) >= limit:
                break
    return result
