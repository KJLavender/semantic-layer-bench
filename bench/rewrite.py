"""Find out whether WrenAI changes what a model's ref_sql returns.

WrenAI reads ref_sql in its own SQL dialect and writes it again for the database (https://github.com/Canner/WrenAI/issues/2997).
Some queries fail after that, others run and return something else. This runs both versions and compares the rows.
"""
import base64
import json

import pyarrow as pa
import sqlglot
from wren.engine import WrenEngine

from bench.source import Source


class CannotRead(Exception):
    """WrenAI gives up on the ref_sql."""


def rewritten(ref_sql: str, source: Source) -> str:
    """The ref_sql as WrenAI sends it to the database."""
    mdl = {"catalog": "wren", "schema": "public", "dataSource": source.data_source.value, "relationships": [], "views": [],
           "models": [{"name": "t", "refSql": ref_sql, "columns": [{"name": "x", "type": "VARCHAR"}]}]}
    with WrenEngine(base64.b64encode(json.dumps(mdl).encode()).decode(), source.data_source, {}) as engine:
        try:
            sql = engine.dry_plan("SELECT x FROM t")
        except Exception as e:
            raise CannotRead(first_line(e)) from e
    start, end = "(SELECT __source.x AS x FROM (", ") AS __source"
    if start not in sql or end not in sql:
        raise ValueError("cannot find the ref_sql in the SQL WrenAI makes")
    return sql[sql.index(start) + len(start):sql.rindex(end)]


def first_line(e: Exception) -> str:
    return str(e).strip().splitlines()[0]


def same_meaning(a: str, b: str, source: Source) -> bool:
    """True if both read the same in the database's dialect, so there is no need to run them."""
    return sqlglot.parse_one(a, read=source.dialect) == sqlglot.parse_one(b, read=source.dialect)


def changes(ref_sql: str, source: Source) -> list[str]:
    """What is different after WrenAI rewrote the ref_sql. Raises if the original does not run or cannot be compared."""
    before = source.columns(f"({ref_sql}) t")
    try:
        sql = rewritten(ref_sql, source)
    except CannotRead as e:
        return [f"WrenAI cannot read this ref_sql, although it runs in the database: {e}"]
    if same_meaning(ref_sql, sql, source):
        return []
    try:
        after = source.columns(f"({sql}) t")
    except Exception as e:
        return [f"this ref_sql runs in the database, but fails after WrenAI rewrites it: {first_line(e)}"]
    if list(before) != list(after):
        lost = [n for n in before if n not in after]
        return [f"WrenAI rewrites this ref_sql and its columns get other names: {', '.join(lost or before)}"]

    # by position, and floats to 7 digits, because sums can differ in the last digits from run to run
    def rows(name: str, only: int | None = None) -> str:
        names = ", ".join(f"c{i}" for i in range(len(before)))
        picked = [f"cast(c{i} as real) as c{i}" if pa.types.is_floating(before[n]) or pa.types.is_floating(after[n]) else f"c{i}"
                  for i, n in enumerate(before) if only in (None, i)]
        return f"select {', '.join(picked)} from {{{name}}} t({names})"

    def differ(b: str) -> int:
        return source.one(f"select count(*) from (({rows('a')} except all {rows('b')}) union all "
                          f"({rows('b')} except all {rows('a')})) d", a=f"({ref_sql})", b=f"({b})")

    if not differ(sql):
        return []
    if differ(ref_sql):
        raise ValueError("this ref_sql returns other rows each time, so it cannot be compared")
    found = []
    for i, name in enumerate(before):
        def only_in(x: str, y: str, every: str = "") -> tuple:
            return source.rows(f"select count(*) as n, cast(min(c{i}) as varchar) as v from ({rows(x, i)} except {every} {rows(y, i)}) d",
                               a=f"({ref_sql})", b=f"({sql})")[0]
        sides = [only_in("a", "b"), only_in("b", "a")]
        if any(n for n, _ in sides):
            here, there = (v if n and v is not None else "empty" if n else "nothing" for n, v in sides)
            found.append(f"WrenAI changes the result of this ref_sql: {name} has other values "
                         f"(only in the database: {here}, only through WrenAI: {there})")
        elif only_in("a", "b", "all")[0] or only_in("b", "a", "all")[0]:
            found.append(f"WrenAI changes the result of this ref_sql: the values of {name} appear a different number of times")
    return found or ["WrenAI changes the result of this ref_sql: the same values end up in other rows"]
