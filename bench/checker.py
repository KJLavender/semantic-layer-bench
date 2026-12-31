"""Compare an MDL project with the data and report definitions the data contradicts.

Rules (none of them knows anything about a specific dataset):
  key        a declared primary key has duplicates or nulls
  one_side   the "one" side of a relationship has several rows per key
  no_match   most keys on one side of a relationship find nothing on the other
  value      an expression compares a column with text that never appears in it
  fanout     a sum adds up a value that was copied from a parent row
"""
from __future__ import annotations

import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import duckdb
import sqlglot
from sqlglot import exp

from bench.data import DB, REPORTS, SHOP

MIN_MATCH = 0.5  # below this share of matching keys a join is reported


@dataclass(frozen=True)
class Finding:
    rule: str
    where: str
    message: str


def quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def parse(sql: str) -> exp.Expression:
    return sqlglot.parse_one(sql, read="duckdb")


class Checker:
    def __init__(self, mdl: dict, con: duckdb.DuckDBPyConnection):
        self.mdl, self.con = mdl, con
        self.models = {m["name"]: m for m in mdl.get("models") or []}
        self.relations = {r["name"]: r for r in mdl.get("relationships") or []}

    def run(self) -> list[Finding]:
        found = []
        for rule in (self.keys, self.joins, self.values, self.fanout):
            found += rule()
        return list(dict.fromkeys(found))

    # helpers -----------------------------------------------------------
    def source(self, model: str) -> str:
        m = self.models[model]
        if m.get("ref_sql"):
            return f"({m['ref_sql']})"
        t = m["table_reference"]
        return ".".join(quote(t[k]) for k in ("catalog", "schema", "table") if t.get(k))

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
            if target == [col["name"]]:
                return owner, col["name"]
            return self.origin(owner, target)
        return None

    def expressions(self) -> Iterator[tuple[str, str, exp.Expression]]:
        """Every (location, model, expression) in calculated columns and cube measures."""
        for m in self.models.values():
            for c in m["columns"]:
                if c.get("expression"):
                    yield f"{m['name']}.{c['name']}", m["name"], parse(c["expression"])
        for cube in self.mdl.get("cubes") or []:
            if cube["base_object"] in self.models:
                for x in cube.get("measures") or []:
                    yield f"{cube['name']}.{x['name']}", cube["base_object"], parse(x["expression"])

    # rules -------------------------------------------------------------
    def keys(self) -> Iterator[Finding]:
        for name, m in self.models.items():
            pk = m.get("primary_key")
            if not pk:
                continue
            cols = [pk] if isinstance(pk, str) else pk
            dup = self.con.execute(
                f"select count(*) - count(distinct ({', '.join(map(quote, cols))})) from {self.source(name)} t"
            ).fetchone()[0]
            if dup:
                yield Finding("key", name, f"primary key {', '.join(cols)} repeats: {dup:,} extra rows")

    def joins(self) -> Iterator[Finding]:
        for r in self.relations.values():
            left, right = r["models"]
            if left not in self.models or right not in self.models:
                continue
            pairs = []
            for eq in parse(r["condition"]).find_all(exp.EQ):
                a, b = path_of(eq.this), path_of(eq.expression)
                if a[0] == right:
                    a, b = b, a
                pairs.append((a[-1], b[-1]))
            if not pairs:
                continue
            sides = {left: [p[0] for p in pairs], right: [p[1] for p in pairs]}
            one = {"many_to_one": [right], "one_to_many": [left], "one_to_one": [left, right]}.get(
                r["join_type"].lower(), [])
            for model in one:
                cols = ", ".join(map(quote, sides[model]))
                n = self.con.execute(
                    f"select count(*) from (select 1 from {self.source(model)} t group by {cols} having count(*) > 1)"
                ).fetchone()[0]
                if n:
                    yield Finding("one_side", r["name"],
                                  f"declared {r['join_type']}, but {n:,} keys have several rows in {model}")
            on = " and ".join(f"a.{quote(x)} = b.{quote(y)}" for x, y in pairs)
            present = " and ".join(f"a.{quote(x)} is not null" for x, _ in pairs)
            rate = self.con.execute(
                f"""select avg(case when exists (select 1 from {self.source(right)} b where {on}) then 1.0 else 0 end)
                from {self.source(left)} a where {present}"""
            ).fetchone()[0]
            if rate is not None and rate < MIN_MATCH:
                yield Finding("no_match", r["name"], f"only {rate:.1%} of {left} rows find a row in {right}")

    def values(self) -> Iterator[Finding]:
        for where, model, tree in self.expressions():
            for node in tree.find_all(exp.EQ, exp.NEQ, exp.In):
                others = node.expressions if isinstance(node, exp.In) else [node.expression]
                texts = [o.this for o in others if isinstance(o, exp.Literal) and o.is_string]
                if not texts or not isinstance(node.this, (exp.Column, exp.Dot)):
                    continue
                origin = self.origin(model, path_of(node.this))
                if not origin:
                    continue
                owner, col = origin
                for text in texts:
                    hit = self.con.execute(
                        f"select 1 from {self.source(owner)} t where cast({quote(col)} as varchar) = ? limit 1", [text]
                    ).fetchone()
                    if not hit:
                        yield Finding("value", where, f"'{text}' never appears in {owner}.{col}")

    def fanout(self) -> Iterator[Finding]:
        for where, model, tree in self.expressions():
            for total in tree.find_all(exp.Sum):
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
        for name in used:
            r = self.relations[name]
            if self.shared(model, r):
                return owner
        if col.get("expression"):
            e = parse(col["expression"])
            if isinstance(e, (exp.Column, exp.Dot)) and path_of(e) != [col["name"]]:
                return self.copied_from(owner, path_of(e))
        return None

    def shared(self, model: str, r: dict) -> bool:
        """True if several rows of `model` point at the same row on the other side, measured on the data."""
        cols = [p[-1] for eq in parse(r["condition"]).find_all(exp.EQ)
                for p in (path_of(eq.this), path_of(eq.expression)) if p[0] == model]
        if not cols:
            return False
        return self.con.execute(
            f"select 1 from {self.source(model)} t group by {', '.join(map(quote, cols))} having count(*) > 1 limit 1"
        ).fetchone() is not None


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


def check(mdl: dict) -> list[Finding]:
    with duckdb.connect() as con:
        for db in filter(Path.exists, (DB, SHOP, REPORTS)):
            con.execute(f"attach '{db.as_posix()}' as {db.stem} (read_only)")
        return Checker(mdl, con).run()


if __name__ == "__main__":
    import yaml
    findings = check(yaml.safe_load(Path(sys.argv[1]).read_text(encoding="utf-8")))
    for f in findings:
        print(f"[{f.rule}] {f.where}: {f.message}")
    sys.exit(bool(findings))
