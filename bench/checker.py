"""Compare an MDL project with the data and report definitions the data contradicts.

Rules (none of them knows anything about a specific dataset):
  key        a declared primary key has duplicates or nulls, or names a column the model does not have
  one_side   the "one" side of a relationship has several rows per key
  no_match   most rows on the "many" side of a relationship find nothing on the "one" side
  value      a condition compares a column with text that never appears in it
  fanout     a sum adds up a value that was copied from a parent row
  rewrite    WrenAI changes the ref_sql of a model, and it then fails or returns something else, see bench/rewrite.py
  unchecked  a part of the MDL could not be read or queried, so nothing is known about it

Run it on a WrenAI project folder (uses the project's own connection profile) or on one YAML file (uses the databases
built by bench/data.py and bench/data_faers.py). It also lists what a person has to confirm, see bench/choices.py.
Exit code: 1 if something is wrong, 2 if only some parts could not be checked, else 0.
"""
from __future__ import annotations

import argparse
import difflib
import sys
from collections import defaultdict
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import sqlglot
from sqlglot import exp

from bench.choices import choices, plan
from bench.facts import Column, read
from bench.rewrite import changes
from bench.source import Source, load, local_source, project_source, quote

MIN_MATCH = 0.5  # below this share of matching keys a join is reported
SIMILAR = 0.8  # a missing text this close to a stored one is taken for a misspelling


@dataclass(frozen=True)
class Finding:
    rule: str
    where: str
    message: str


def parse(sql: str) -> exp.Expression:
    return sqlglot.parse_one(sql, read="duckdb")


class Checker:
    def __init__(self, mdl: dict, source: Source):
        self.mdl, self.source = mdl, source
        self.models = {m["name"]: m for m in mdl.get("models") or []}
        self.relations = {r["name"]: r for r in mdl.get("relationships") or []}
        self.cubes = [c for c in mdl.get("cubes") or [] if c.get("base_object") in self.models]

    def run(self) -> list[Finding]:
        """Every part is checked on its own, so one broken part does not hide the rest."""
        parts: list[tuple[str, Callable, tuple]] = []
        for name, m in self.models.items():
            parts.append((name, self.key, (name,)))
            if m.get("ref_sql"):
                parts.append((name, self.query_values, (name,)))
                parts.append((name, self.rewrite, (name,)))
        for name in self.relations:
            parts.append((name, self.join, (name,)))
        for where, model, text in self.expressions():
            parts.append((where, self.values, (where, model, text)))
            parts.append((where, self.fanout, (where, model, text)))
        found = []
        for where, rule, args in parts:
            try:
                found += rule(*args)
            except Exception as e:
                found.append(Finding("unchecked", where, str(e).strip().splitlines()[0]))
        return list(dict.fromkeys(found))

    # helpers -----------------------------------------------------------
    def table(self, model: str) -> str:
        m = self.models[model]
        return f"({m['ref_sql']})" if m.get("ref_sql") else self.source.physical(m["table_reference"])

    def column(self, model: str, name: str) -> dict | None:
        return next((c for c in self.models[model]["columns"] if c["name"] == name), None)

    def resolve(self, model: str, path: list[str]) -> tuple[str, dict, list[str]] | None:
        """Follow `customer.city` style paths. Returns the owning model, the column and the relationships used."""
        used = []
        for step in path[:-1]:
            link = self.column(model, step)
            if not link or link.get("relationship") not in self.relations:
                return None
            used.append(link["relationship"])
            model = link["type"]
            if model not in self.models:
                return None
        col = self.column(model, path[-1])
        return (model, col, used) if col else None

    def origin(self, model: str, path: list[str]) -> tuple[str, str] | None:
        """The physical column behind a reference, if it is a plain copy of one."""
        hit = self.resolve(model, path)
        if not hit:
            return None
        owner, col, _ = hit
        if not col.get("expression"):
            return owner, col["name"]
        e = parse(col["expression"])
        if isinstance(e, (exp.Column, exp.Dot)):
            target = path_of(e)
            if target == [col["name"]] or not self.resolve(owner, target):  # a renamed physical column
                return (owner, target[0]) if len(target) == 1 else None
            return self.origin(owner, target)
        return None

    def stored(self, model: str, name: str) -> str:
        """The physical column a model column stands for."""
        hit = self.origin(model, [name])
        if not hit or hit[0] != model:
            raise ValueError(f"{model}.{name} is not a stored column")
        return quote(hit[1])

    def expressions(self) -> Iterator[tuple[str, str, str]]:
        """Every (location, model, expression) in calculated columns and cube measures."""
        for m in self.models.values():
            for c in m["columns"]:
                if c.get("expression"):
                    yield f"{m['name']}.{c['name']}", m["name"], c["expression"]
        for cube in self.cubes:
            for x in cube.get("measures") or []:
                yield f"{cube['name']}.{x['name']}", cube["base_object"], x.get("expression") or ""

    # rules -------------------------------------------------------------
    def key(self, name: str) -> Iterator[Finding]:
        pk = self.models[name].get("primary_key")
        if not pk:
            return
        cols = [pk] if isinstance(pk, str) else pk
        unknown = [c for c in cols if not self.column(name, c)]
        if unknown:
            yield Finding("key", name, f"primary key names '{', '.join(unknown)}', which is not a column of the model")
            return
        by = ", ".join(self.stored(name, c) for c in cols)
        no_key = " or ".join(f"k{i} is null" for i in range(len(cols)))
        extra, empty = self.source.rows(
            f"select sum(case when {no_key} then 0 else n - 1 end) as extra, sum(case when {no_key} then n else 0 end) as empty "
            f"from (select {', '.join(f'{self.stored(name, c)} as k{i}' for i, c in enumerate(cols))}, count(*) as n "
            f"from {{t}} t group by {by}) g", t=self.table(name))[0]
        if extra:
            yield Finding("key", name, f"primary key {', '.join(cols)} repeats: {int(extra):,} extra rows")
        if empty:
            yield Finding("key", name, f"primary key {', '.join(cols)} is empty in {int(empty):,} rows")

    def join(self, name: str) -> Iterator[Finding]:
        r = self.relations[name]
        left, right = r["models"]
        if left not in self.models or right not in self.models:
            return
        pairs = []
        for eq in parse(r["condition"]).find_all(exp.EQ):
            a, b = path_of(eq.this), path_of(eq.expression)
            if a[0] == right:
                a, b = b, a
            pairs.append((self.stored(left, a[-1]), self.stored(right, b[-1])))
        if not pairs:
            return
        sides = {left: [p[0] for p in pairs], right: [p[1] for p in pairs]}
        kind = r["join_type"].lower()
        one = {"many_to_one": [right], "one_to_many": [left], "one_to_one": [left, right]}.get(kind, [])
        for model in one:
            cols = ", ".join(sides[model])
            n = self.source.one(f"select count(*) from (select 1 as x from {{t}} t "
                                f"where {' and '.join(f'{c} is not null' for c in sides[model])} "
                                f"group by {cols} having count(*) > 1) g", t=self.table(model))
            if n:
                yield Finding("one_side", name, f"declared {kind}, but {n:,} keys have several rows in {model}")
        # A parent without children is normal, so the rows that should find something are those on the "many" side.
        ways = {"many_to_one": [(left, right)], "one_to_many": [(right, left)]}.get(kind, [(left, right), (right, left)])
        rates = [(self.match_rate(a, b, sides), a, b) for a, b in ways]
        if all(rate is not None and rate < MIN_MATCH for rate, _, _ in rates):
            rate, a, b = max(rates)
            yield Finding("no_match", name, f"only {rate:.1%} of {a} rows find a row in {b}")

    def match_rate(self, a: str, b: str, sides: dict[str, list[str]]) -> float | None:
        keys = ", ".join(f"{y} as k{i}" for i, y in enumerate(sides[b]))
        on = " and ".join(f"a.{x} = b.k{i}" for i, x in enumerate(sides[a]))
        present = " and ".join(f"a.{x} is not null" for x in sides[a])
        # a join instead of EXISTS: Postgres would look up every row on its own without an index
        rate = self.source.one(f"select avg(case when b.k0 is not null then 1.0 else 0 end) from {{a}} a "
                               f"left join (select distinct {keys} from {{b}} t) b on {on} where {present}",
                               a=self.table(a), b=self.table(b))
        return None if rate is None else float(rate)

    def values(self, where: str, model: str, text: str) -> Iterator[Finding]:
        used = defaultdict(list)
        for node in parse(text).find_all(exp.EQ, exp.NEQ, exp.In, exp.Case):
            if isinstance(node, exp.Case):
                others = [i.this for i in node.args["ifs"]] if node.this else []
            else:
                others = node.expressions if isinstance(node, exp.In) else [node.expression]
            texts = [o.this for o in others if isinstance(o, exp.Literal) and o.is_string]
            if texts and isinstance(node.this, (exp.Column, exp.Dot)):
                origin = self.origin(model, path_of(node.this))
                if origin:
                    used[origin] += texts
        for (owner, col), texts in used.items():
            yield from self.absent(where, self.table(owner), col, f"{owner}.{col}", texts)

    def query_values(self, name: str) -> Iterator[Finding]:
        """The same for conditions inside a model's ref_sql."""
        used: dict[Column, list[str]] = defaultdict(list)
        for t in read(self.models[name]["ref_sql"], self.source).texts:
            if not t.any_case:
                used[t.column].append(t.text)
        for column, texts in used.items():
            yield from self.absent(name, column.table, column.name, str(column), texts)

    def rewrite(self, name: str) -> Iterator[Finding]:
        for message in changes(self.models[name]["ref_sql"], self.source):
            yield Finding("rewrite", name, message)

    def absent(self, where: str, table: str, col: str, label: str, texts: list[str]) -> Iterator[Finding]:
        """Texts that are not in the data. One that is listed next to texts that do appear is taken for a precaution,
        unless the data holds a similar text that the condition does not mention."""
        known = self.source.values(table, col)
        if known is None:
            missing = [t for t in dict.fromkeys(texts) if not self.source.one(
                f"select count(*) from {{t}} t where cast({quote(col)} as varchar) = {exp.Literal.string(t).sql('duckdb')}", t=table)]
        else:
            missing = [t for t in dict.fromkeys(texts) if t not in known]
        for t in missing:
            similar = [k for k in known or () if k not in texts
                       and difflib.SequenceMatcher(None, k.lower(), t.lower()).ratio() >= SIMILAR]
            if similar or len(missing) == len(set(texts)):
                yield Finding("value", where, f"'{t}' never appears in {label}"
                              + (f", but '{similar[0]}' does" if similar else ""))

    def fanout(self, where: str, model: str, text: str) -> Iterator[Finding]:
        for total in parse(text).find_all(exp.Sum):
            if isinstance(total.this, exp.Distinct):
                continue
            for ref in added_columns(total.this):
                parent = self.copied_from(model, path_of(ref))
                if parent:
                    yield Finding("fanout", where,
                                  f"sums {'.'.join(path_of(ref))}, which repeats once per {model} row of the same {parent}")

    def copied_from(self, model: str, path: list[str]) -> str | None:
        """Name of the parent model if the value is read across a join where many rows share one parent."""
        hit = self.resolve(model, path)
        if not hit:
            return None
        owner, col, used = hit
        if any(self.shared(model, self.relations[name]) for name in used):
            return owner
        if col.get("expression"):
            e = parse(col["expression"])
            if isinstance(e, (exp.Column, exp.Dot)) and path_of(e) != [col["name"]]:
                return self.copied_from(owner, path_of(e))
        return None

    def shared(self, model: str, r: dict) -> bool:
        """True if several rows of `model` point at the same row on the other side, measured on the data."""
        cols = [self.stored(model, p[-1]) for eq in parse(r["condition"]).find_all(exp.EQ)
                for p in (path_of(eq.this), path_of(eq.expression)) if p[0] == model]
        if not cols:
            return False
        return bool(self.source.rows(
            f"select 1 as x from {{t}} t group by {', '.join(cols)} having count(*) > 1 limit 1", t=self.table(model)))


def path_of(node: exp.Expression) -> list[str]:
    if isinstance(node, exp.Dot):
        return [*path_of(node.this), *path_of(node.expression)]
    if isinstance(node, exp.Column):
        return [p.name for p in node.parts]
    return [node.name]


def added_columns(node: exp.Expression) -> Iterator[exp.Expression]:
    """Columns whose value is being added up, leaving out those only used in CASE conditions."""
    if isinstance(node, (exp.Column, exp.Dot)):
        yield node
    elif isinstance(node, exp.Case):
        for branch in node.args["ifs"]:
            yield from added_columns(branch.args["true"])
        if node.args.get("default"):
            yield from added_columns(node.args["default"])
    else:
        for child in node.iter_expressions():
            yield from added_columns(child)


def check(mdl: dict, source: Source | None = None) -> list[Finding]:
    if source:
        return Checker(mdl, source).run()
    with local_source() as s:
        return Checker(mdl, s).run()


def main() -> int:
    ap = argparse.ArgumentParser(description="Compare a WrenAI project with its data.")
    ap.add_argument("path", type=Path, help="a WrenAI project folder, or one YAML file using this repository's databases")
    ap.add_argument("--profile", help="WrenAI connection profile, if not the one the project uses")
    args = ap.parse_args()
    mdl = load(args.path)
    try:
        source = project_source(args.path, args.profile) if args.path.is_dir() or args.profile else local_source()
    except Exception as e:
        ap.error(f"cannot connect: {e}")
    with source:
        found = check(mdl, source)
        facts, failed = plan(mdl, source)
        open_ = choices(mdl, facts, source)
    unchecked = [f for f in found if f.rule == "unchecked"]
    wrong = [f for f in found if f.rule != "unchecked"]
    print(f"Wrong: {len(wrong)}")
    for f in wrong:
        print(f"  [{f.rule}] {f.where}: {f.message}")
    print(f"\nFor a person to confirm: {len(open_)}")
    for c in open_:
        print(f"  [{c.kind}] {c.message}")
    if unchecked or failed:
        print(f"\nNot checked: {len(unchecked) + len(failed)}")
        for where, why in [*((f.where, f.message) for f in unchecked), *failed.items()]:
            print(f"  {where}: {why}")
    return 1 if wrong else 2 if unchecked or failed else 0


if __name__ == "__main__":
    sys.exit(main())
