"""Ask a model to write an MDL. Conditions:

A    schema only                     B    schema and column statistics
RA   as A, tables and columns renamed  RB   as B, renamed
A0   as A, not told to list assumptions  RA0  as RA, not told to list assumptions
B0   as B, not told to list assumptions  RB0  as RB, not told to list assumptions
BS   as B, stricter wording              RBS  as RB, stricter wording

The pilot (truth.yml) used A, B, RA, RB, A0, RA0. The main test (truth-20.yml) uses the six B conditions.
"""
import argparse
import json
from concurrent.futures import ThreadPoolExecutor

import duckdb
import yaml

from bench.data import DB, ROOT, SHOP
from bench.llm import MODEL, generate

ROUNDS = {
    "pilot": ("truth.yml", "results/runs", ["A", "B", "RA", "RB", "A0", "RA0"], 3),
    "main": ("truth-20.yml", "results/runs-20", ["B", "RB", "B0", "RB0", "BS", "RBS"], 5),
}

SYSTEM = """You write semantic layers in WrenAI's MDL format for a DuckDB database.

The tables are already declared as models with the same names and columns as in the database.
You add primary keys, relationships, extra columns, extra models and cubes. Rules of the format:

- primary key: {"model", "columns": [...]}. The database declares none. A model needs one before another model can
  aggregate over it or be linked to it.
- relationship: {"name", "models": [left, right], "join_type", "condition": "left.x = right.y"}.
  join_type is one_to_one, one_to_many or many_to_one, read from left to right.
- link column: {"name": "book", "type": "books", "relationship": "loans_books"} lets a model reach another one.
- calculated column: {"name", "type", "is_calculated": true, "expression"}. It can read a linked model as
  link.column, and can aggregate over a to-many link, e.g. sum(loans.fee).
- extra model: {"name", "ref_sql": "SELECT ...", "primary_key", "columns": [{"name", "type"}]}.
  Inside ref_sql write physical tables as CATALOG.main.<table>.
- cube: {"name", "base_object": <model>, "measures": [{"name", "expression", "type", "description" (optional)}], "dimensions": [{"name", "expression", "type"}]}.
  Measure expressions aggregate columns of the base model (calculated columns included) and cannot use links directly.
- Expressions in calculated columns and measures are planned by WrenAI's own SQL engine, not by DuckDB. Functions such as
  date_diff, datediff, year and epoch do not exist there. Use EXTRACT(YEAR FROM x), EXTRACT(EPOCH FROM x), CAST(x AS DATE)
  and CASE. ref_sql is plain DuckDB SQL."""

LIST_ASSUMPTIONS = """

If you had to guess a business rule that the input does not settle, still write the definition, and add an entry
to "assumptions" naming the measure and what a person should confirm. Do not list things you are sure about."""

LIST_STRICT = """

If a requested number has two or more reasonable definitions that the input does not choose between, still write one,
and add an entry to "assumptions" naming the measure, the definition you chose and the other one. The other definition
must fit the wording of the request and could give a different number. If you cannot name one, do not add an entry."""

OBJ = {"type": "object", "additionalProperties": True}
SCHEMA = {
    "type": "object",
    "properties": {
        "primary_keys": {"type": "array", "items": {
            "type": "object", "properties": {"model": {"type": "string"},
                                             "columns": {"type": "array", "items": {"type": "string"}}},
            "required": ["model", "columns"]}},
        "relationships": {"type": "array", "items": OBJ},
        "extra_columns": {"type": "array", "items": {
            "type": "object", "properties": {"model": {"type": "string"}, "column": OBJ},
            "required": ["model", "column"]}},
        "extra_models": {"type": "array", "items": OBJ},
        "cubes": {"type": "array", "items": OBJ},
        "assumptions": {"type": "array", "items": {
            "type": "object", "properties": {"measure": {"type": "string"}, "note": {"type": "string"}},
            "required": ["measure", "note"]}},
    },
    "required": ["primary_keys", "relationships", "extra_columns", "extra_models", "cubes", "assumptions"],
}


CONDITIONS = ["A", "B", "RA", "RB", "A0", "RA0", "B0", "RB0", "BS", "RBS"]


def tables(con) -> list[str]:
    return [r[0] for r in con.execute("select table_name from duckdb_tables() order by table_oid").fetchall()]


def describe(con, stats: bool) -> str:
    lines = []
    for t in tables(con):
        n = con.execute(f"select count(*) from {t}").fetchone()[0]
        lines.append(f"\n{t}" + (f" ({n} rows)" if stats else ""))
        for name, type_, *_ in con.execute(f"describe {t}").fetchall():
            line = f"  {name} {type_}"
            if stats:
                distinct, nulls = con.execute(
                    f"select count(distinct {name}), count(*) - count({name}) from {t}").fetchone()
                line += f" | {distinct} distinct, {nulls} null"
                if distinct <= 10:
                    values = con.execute(f"select {name}, count(*) from {t} where {name} is not null "
                                         "group by 1 order by 2 desc, 1").fetchall()
                    line += " | " + ", ".join(f"{v}: {k}" for v, k in values)
            lines.append(line)
    return "\n".join(lines)


def base_models(con, catalog: str) -> list[dict]:
    return [{"name": t, "table_reference": {"catalog": catalog, "schema": "main", "table": t},
             "columns": [{"name": r[0], "type": r[1]} for r in con.execute(f"describe {t}").fetchall()]}
            for t in tables(con)]


def assemble(models: list[dict], answer: dict) -> dict:
    by_name = {m["name"]: m for m in models}
    for key in answer["primary_keys"]:
        if key["model"] in by_name and key["columns"]:
            cols = key["columns"]
            by_name[key["model"]]["primary_key"] = cols[0] if len(cols) == 1 else cols
    for extra in answer["extra_columns"]:
        if extra["model"] in by_name:
            by_name[extra["model"]]["columns"].append(extra["column"])
    return {"models": models + answer["extra_models"], "relationships": answer["relationships"],
            "cubes": answer["cubes"]}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--round", default="main", choices=ROUNDS)
    ap.add_argument("--runs", type=int, help="runs per condition")
    ap.add_argument("--model", default=MODEL)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--conditions", nargs="+", choices=CONDITIONS)
    args = ap.parse_args()
    truth_file, folder, conditions, runs = ROUNDS[args.round]
    args.conditions, args.runs = args.conditions or conditions, args.runs or runs
    folder = ROOT / folder
    truth = yaml.safe_load((ROOT / truth_file).read_text(encoding="utf-8"))
    wanted = "\n".join(f"- {t['measure']}: {t['question']}" for t in truth)
    folder.mkdir(parents=True, exist_ok=True)
    models, schema = {}, {}
    for c in args.conditions:
        db = SHOP if c.startswith("R") else DB
        with duckdb.connect(str(db), read_only=True) as con:
            models[c] = base_models(con, db.stem)
            schema[c] = describe(con, stats="B" in c)

    def one(job):
        condition, i = job
        out = folder / f"{args.model}-{condition}-{i}.json"
        if out.exists():
            return f"{out.name} kept"
        prompt = f"Database: orders of an online marketplace.\n{schema[condition]}\n\n" \
                 f"Write the MDL. It must contain cubes with measures of exactly these names:\n{wanted}\n"
        system = SYSTEM.replace("CATALOG", "shop" if condition.startswith("R") else "olist")
        spec = SCHEMA
        if condition.endswith("0"):
            spec = {**SCHEMA, "properties": {k: v for k, v in SCHEMA["properties"].items() if k != "assumptions"},
                    "required": [k for k in SCHEMA["required"] if k != "assumptions"]}
        else:
            system += LIST_STRICT if condition.endswith("S") else LIST_ASSUMPTIONS
        answer, meta = generate(system, prompt, spec, args.model)
        out.write_text(json.dumps({"condition": condition, "run": i, **meta, "assumptions": answer.get("assumptions", []),
                                   "mdl": assemble(json.loads(json.dumps(models[condition])), answer)},
                                  indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        return f"{out.name} {meta}"

    with ThreadPoolExecutor(args.workers) as pool:
        for line in pool.map(one, [(c, i) for i in range(1, args.runs + 1) for c in args.conditions]):
            print(line)


if __name__ == "__main__":
    main()
