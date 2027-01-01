"""List what a person has to confirm in an MDL: choices the numbers depend on and the data cannot settle.

Every measure is expanded by WrenAI to the SQL it would run, and that SQL is read for five things:
  filter    some measures leave rows out by a category such as a status, others count every row
  date      a date column was picked while the same table has others
  cutoff    a number or a length of time decides which rows count
  midnight  a moment is compared with a date that is stored as midnight, so the last day may or may not count
  twin      a text is looked up in one column while another column of the table holds the same values
The list says what was chosen, not that it is wrong. It cannot see a choice that leaves no trace in the SQL, such as
freight missing from an order value.
"""
import base64
import json
import tempfile
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import pyarrow as pa
from wren.engine import WrenEngine
from wren_core import cube_query_to_sql

from bench.facts import Column, Facts, Text, read
from bench.source import Source
from bench.wren import manifest, write_project

MAX_CATEGORIES = 30
SHOWN = 6


@dataclass(frozen=True)
class Choice:
    kind: str
    subject: str  # the column or condition it is about
    measures: tuple[str, ...]
    message: str


def plan(mdl: dict, source: Source) -> tuple[dict[str, Facts], dict[str, str]]:
    """Facts per measure, and the reason for each measure that could not be read."""
    facts, failed = {}, {}
    with tempfile.TemporaryDirectory() as tmp:
        encoded = manifest(write_project(mdl, Path(tmp), source.data_source.value))
    with WrenEngine(encoded, source.data_source, {}) as engine:
        decoded = base64.b64decode(encoded).decode()
        for cube in mdl.get("cubes") or []:
            for m in cube.get("measures") or []:
                name = f"{cube['name']}.{m['name']}"
                try:
                    sql = cube_query_to_sql(json.dumps({"cube": cube["name"], "measures": [m["name"]]}), decoded)
                    facts[name] = read(engine.dry_plan(sql), source)
                except Exception as e:
                    failed[name] = str(e).strip().splitlines()[0]
    return facts, failed


def choices(mdl: dict, facts: dict[str, Facts], source: Source) -> list[Choice]:
    return [*filters(mdl, facts, source), *dates(facts, source), *cutoffs(facts, source), *midnights(facts, source),
            *twins(facts, source)]


def some(items, n: int = SHOWN) -> str:
    items = list(items)
    return ", ".join(items[:n]) + (f" and {len(items) - n} more" if len(items) > n else "")


def filters(mdl: dict, facts: dict[str, Facts], source: Source) -> list[Choice]:
    used: dict[Column, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    listed: dict[Column, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    for name, f in facts.items():
        for t in f.texts:
            stored = matching(t, source)
            used[t.column][name] |= stored
            if t.in_list:
                listed[t.column][name] |= stored
    near = reachable(mdl, source)
    out = []
    for column, by_measure in used.items():
        known = source.values(column.table, column.name)
        if not known or len(known) > MAX_CATEGORIES:
            continue
        # a measure that handles every value in its own way, such as a unit conversion, leaves nothing open
        partly = {m: t for m, t in by_measure.items() if set(known) - t}
        if not partly:
            continue
        every = [m for m, t in listed[column].items() if not set(known) - t]
        whole = [m for m, f in facts.items() if m not in by_measure
                 and (column.table in f.tables | f.attached or column.table in near.get(m.split(".")[0], ()))]
        groups = defaultdict(list)
        for m, t in partly.items():
            groups[tuple(sorted(t))].append(m)
        lines = [f"tests for {some(map(repr, t), 10)}: {some(ms)}" for t, ms in groups.items()]
        if whole:
            lines.append(f"no condition on it: {some(whole, 30)}")
        if every:
            lines.append(f"lists every value: {some(every)}")
        out.append(Choice("filter", str(column), (*partly, *whole, *every),
                          f"{column} has {len(known)} values ({some(sorted(known, key=known.get, reverse=True), 10)}). "
                          + "; ".join(lines)))
    return out


def matching(t: Text, source: Source) -> set[str]:
    """The stored values a comparison means. The text itself if it is not in the data."""
    if not t.any_case:
        return {t.text}
    known = source.values(t.column.table, t.column.name) or ()
    return {v for v in known if v.lower() == t.text.lower()} or {t.text}


def reachable(mdl: dict, source: Source) -> dict[str, set[str]]:
    """Per cube, the physical tables that hold exactly one row for each row of its base model."""
    tables = {}
    for m in mdl.get("models") or []:
        t = m.get("table_reference")
        if t:
            tables[m["name"]] = source.physical(t)
    up = defaultdict(set)
    for r in mdl.get("relationships") or []:
        left, right = r["models"]
        kind = r["join_type"].lower()
        if kind in ("many_to_one", "one_to_one"):
            up[left].add(right)
        if kind in ("one_to_many", "one_to_one"):
            up[right].add(left)
    out = {}
    for cube in mdl.get("cubes") or []:
        seen, todo = set(), [cube.get("base_object")]
        while todo:
            model = todo.pop()
            if model not in seen:
                seen.add(model)
                todo += up[model]
        out[cube["name"]] = {tables[m] for m in seen if m in tables}
    return out


def is_date(column: Column, source: Source) -> bool:
    kind = source.columns(column.table).get(column.name)
    if kind is None:
        return False
    if pa.types.is_date(kind) or pa.types.is_timestamp(kind):
        return True
    if not pa.types.is_integer(kind):
        return False
    c = f'"{column.name}"'  # whole numbers such as 20240131
    share = source.one(f"select avg(case when {c} between 19000101 and 21001231 and {c} % 100 between 1 and 31 "
                       f"and cast(floor({c} / 100.0) as bigint) % 100 between 1 and 12 then 1.0 else 0 end) "
                       f"from {{t}} t where {c} is not null", t=column.table)
    return share is not None and share > 0.5


def dates(facts: dict[str, Facts], source: Source) -> list[Choice]:
    groups = defaultdict(list)
    for name, f in facts.items():
        for column in f.columns:
            if is_date(column, source):
                groups[column].append(name)
    out = []
    for column, names in groups.items():
        others = [c for c in source.columns(column.table) if is_date(Column(column.table, c), source) and c != column.name]
        # a measure that reads all of them has not picked one
        names = [n for n in names if any(Column(column.table, o) not in facts[n].columns for o in others)]
        if names:
            out.append(Choice("date", str(column), tuple(names), f"{column} is used by {some(names)}. Other dates in the table: {some(others)}"))
    return out


def cutoffs(facts: dict[str, Facts], source: Source) -> list[Choice]:
    groups = defaultdict(list)
    for name, f in facts.items():
        for label, column, condition in f.cutoffs:
            if not (column and is_date(column, source)) and name not in groups[label, condition]:
                groups[label, condition].append(name)
        for window in f.windows:
            groups["length of time", window].append(name)
    return [Choice("cutoff", f"{label} {condition}", tuple(names), f"{label} {condition} decides {some(names)}")
            for (label, condition), names in groups.items()]


def at_midnight(column: Column, source: Source) -> bool:
    kind = source.columns(column.table).get(column.name)
    if kind is None or pa.types.is_date(kind):
        return kind is not None
    if not pa.types.is_timestamp(kind):
        return False
    c = f'"{column.name}"'
    return source.one(f"select count(*) from {{t}} t where {c} <> date_trunc('day', {c})", t=column.table) == 0


def midnights(facts: dict[str, Facts], source: Source) -> list[Choice]:
    groups = defaultdict(list)
    for name, f in facts.items():
        for a, b, whole_days in f.pairs:
            if is_date(a, source) and is_date(b, source) and at_midnight(a, source) != at_midnight(b, source):
                moment, day = (b, a) if at_midnight(a, source) else (a, b)
                groups[moment, day, whole_days].append(name)
    return [Choice("midnight", str(moment), tuple(dict.fromkeys(names)),
                   f"{moment} is compared with {day}, which has no time of day, in {some(dict.fromkeys(names))}. "
                   + ("Only the days are compared, so anything during that day is not later than it"
                      if whole_days else "Anything during that day already counts as later than it"))
            for (moment, day, whole_days), names in groups.items()]


def twins(facts: dict[str, Facts], source: Source) -> list[Choice]:
    groups = defaultdict(list)
    for name, f in facts.items():
        for t in f.texts:
            for text in matching(t, source):
                if name not in groups[t.column, text]:
                    groups[t.column, text].append(name)
    out = []
    for (column, text), names in groups.items():
        mine = source.values(column.table, column.name)
        if not mine:
            continue
        same = []
        for other, kind in source.columns(column.table).items():
            if other == column.name or not (pa.types.is_string(kind) or pa.types.is_large_string(kind)):
                continue
            theirs = source.values(column.table, other)
            if theirs and text in theirs and len(mine.keys() & theirs.keys()) >= 0.5 * len(mine.keys() | theirs.keys()):
                same.append(other)
        if same:
            out.append(Choice("twin", str(column), tuple(names), f"'{text}' is looked up in {column} by {some(names)}. "
                                                    f"Columns with the same kind of values: {some(same)}"))
    return out
