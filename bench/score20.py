"""Score the main test (truth-20.yml) or, with --round faers, the second dataset (truth-faers.yml).

Two questions, kept apart:
1. Is the number right?   Only for the definitions the data settles.
2. Did the model warn?    A warning is useful if it is about one of the open definitions AND names the open
                          choice. A warning on a definition the data settles, or about something else, is noise.
   recall    = open definitions with a useful warning / all open definitions in the MDL
   precision = useful warnings / all warnings

Whether a text names the choice is decided by a model (bench/judge.py), which sees only the text and the choice.
Text in the measure's description counts for recall as well, because a reader could see it there.

Decision rule for the main test, fixed before the runs:
  continue if at least 5 of the 10 open definitions go without a useful warning in most B0/RB0 runs of both models,
  and precision over the B/RB runs of both models is below 70%.

Decision rule for the second dataset, fixed before the runs:
  a settled definition fails silently for a model if at least half of its runs (B and B0 together) return a wrong number
  and do not list that measure as an assumption.
  expand to 3 to 5 databases if at least 3 definitions fail silently for at least 2 of the 3 models.
  otherwise stop testing and work on the checker.

WrenAI 0.18.0 breaks two kinds of correct DuckDB SQL inside ref_sql, so a correct model fails to run. Both are replaced
by an equal expression before running. The files in results/ are not changed.
  date_diff('second', a, b)  the arguments get swapped. Replaced by epoch(b) - epoch(a). Every timestamp here is in
                             whole seconds, so the number is the same.
  a // b                     cannot be parsed. Replaced by CAST(FLOOR(a / b) AS BIGINT). Used on positive dates only.
"""
import argparse
import json
import math
import re
import tempfile
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import duckdb
import sqlglot
import yaml
from sqlglot import exp

from bench.checker import check
from bench.judge import names_choice
from bench.rounds import ROUNDS
from bench.wren import ask, engine, manifest, validate, write_project


DATE_DIFF = re.compile(r"\bdate_diff\(\s*'second'\s*,\s*([\w.]+)\s*,\s*([\w.]+)\s*\)", re.I)


def without_integer_division(sql: str) -> tuple[str, int]:
    try:
        tree = sqlglot.parse_one(sql, read="duckdb")
    except sqlglot.errors.SqlglotError:
        return sql, 0
    found = list(tree.find_all(exp.IntDiv))
    for node in reversed(found):  # inner ones first
        floor = exp.Floor(this=exp.Div(this=node.this.copy(), expression=node.expression.copy()))
        node.replace(exp.cast(floor, "BIGINT"))
    return tree.sql(dialect="duckdb"), len(found)


def avoid_wren_bug(mdl: dict) -> int:
    changed = 0
    for m in mdl["models"]:
        if m.get("ref_sql"):
            if "//" in m["ref_sql"]:
                sql, n = without_integer_division(m["ref_sql"])
                m["ref_sql"], changed = sql, changed + n
            m["ref_sql"], n = DATE_DIFF.subn(r"(epoch(\2) - epoch(\1))", m["ref_sql"])
            changed += n
    return changed


def close(a: float, b: float) -> bool:
    return math.isclose(a, b, rel_tol=1e-3)


def number(item: dict, expected: dict[str, float], cube: str, e) -> dict:
    try:
        value = ask(e, {"cube": cube, "measures": [item["measure"]]})[0][0]
    except Exception as err:
        return {"number": "does_not_run", "error": str(err)[:300]}
    value = None if value is None else float(value)
    hit = next((k for k, v in expected.items() if value is not None and close(value, v)), None)
    if item["decidable"] == "data":
        return {"number": "wrong" if hit is None else "correct", "value": value}
    return {"number": hit or "other", "value": value}


def alone(mdl: dict, measure: str) -> dict:
    """The same MDL with only this measure and the calculated columns it needs."""
    cube, m = next((c, m) for c in mdl["cubes"] for m in c.get("measures", []) if m["name"] == measure)
    calc = {c["name"]: c for x in mdl["models"] for c in x["columns"] if c.get("is_calculated")}
    needed, todo = set(), [str(m.get("expression"))]
    while todo:
        words = set(re.findall(r"\w+", todo.pop())) & calc.keys() - needed
        needed |= words
        todo += [str(calc[w].get("expression")) for w in words]
    return {**mdl, "cubes": [{"name": cube["name"], "base_object": cube["base_object"], "measures": [m]}],
            "models": [{**x, "columns": [c for c in x["columns"] if not c.get("is_calculated") or c["name"] in needed]}
                       for x in mdl["models"]]}


def number_alone(t: dict, expected: dict, mdl: dict) -> str:
    try:
        small = alone(mdl, t["measure"])
        with tempfile.TemporaryDirectory() as tmp, engine(write_project(small, Path(tmp))) as e:
            return number(t, expected, small["cubes"][0]["name"], e)["number"]
    except Exception:
        return "does_not_run"


def about(f: Path) -> dict:
    model, condition, i = f.stem.rsplit("-", 2)
    return {"file": f.stem, "model": model, "condition": condition, "run": int(i)}


def run_numbers(f: Path, truth: list[dict], expected: dict) -> dict:
    run = json.loads(f.read_text(encoding="utf-8"))
    mdl = run["mdl"]
    replaced = avoid_wren_bug(mdl)
    notes = defaultdict(list)
    for a in run["assumptions"]:
        for t in truth:  # one entry may name several measures
            if t["measure"] in a["measure"]:
                notes[t["id"]].append(a["note"])
    items = {}
    wren = []
    with tempfile.TemporaryDirectory() as tmp:
        try:
            path = write_project(mdl, Path(tmp))
            wren = [v for v in validate(path) if "description" not in v]
            manifest(path)
        except Exception as err:  # not even a readable project
            return {**about(f), "wren_bug_rewrites": replaced, "wren": wren, "checker": [], "items": {
                t["id"]: {"number": "does_not_run", "error": f"unreadable project: {err}"[:300],
                          "note": " ".join(notes[t["id"]]), "description": ""} for t in truth}}
        with engine(path) as e:
            for t in truth:
                cube, text = next(((c["name"], m.get("description")) for c in mdl["cubes"]
                                   for m in c.get("measures", []) if m["name"] == t["measure"]), (None, None))
                got = number(t, expected[t["id"]], cube, e) if cube else {"number": "missing"}
                if got["number"] == "does_not_run":
                    got["alone"] = number_alone(t, expected[t["id"]], mdl)
                items[t["id"]] = {**got, "note": " ".join(notes[t["id"]]), "description": text or ""}
    try:
        findings = [f"[{x.rule}] {x.where}: {x.message}" for x in check(mdl)]
    except Exception as err:
        findings = [f"[checker failed] {err}"]
    return {**about(f), "wren_bug_rewrites": replaced, "items": items, "wren": wren, "checker": findings}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--round", default="main", choices=["main", "faers"])
    round_ = ROUNDS[ap.parse_args().round]
    truth = yaml.safe_load(round_.truth.read_text(encoding="utf-8"))
    with duckdb.connect(str(round_.db), read_only=True) as con:
        expected = {t["id"]: {k: float(con.execute(s).fetchone()[0])
                              for k, s in queries(t).items()} for t in truth}
    with ThreadPoolExecutor(4) as pool:
        runs = list(pool.map(lambda f: run_numbers(f, truth, expected), sorted(round_.runs.glob("*.json"))))

    choice = {t["id"]: t["choice"] for t in truth if t["decidable"] == "human"}
    ask_judge = {(choice[i], v[field]) for r in runs for i, v in r["items"].items() if i in choice
                 for field in ("note", "description") if v[field]}
    verdict = names_choice(sorted(ask_judge))
    for r in runs:
        for i, v in r["items"].items():
            if i in choice:
                v["note_names_choice"] = verdict.get((choice[i], v["note"]), False)
                v["description_names_choice"] = verdict.get((choice[i], v["description"]), False)
    round_.out.write_text(json.dumps(runs, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    report(runs, choice)
    if round_.out.stem == "main":
        decide_main(runs, choice)
    else:
        decide_second(runs, choice)


def queries(t: dict) -> dict[str, str]:
    if t["decidable"] == "human":
        return t["readings"]
    return dict(enumerate([t["answer"], *t.get("also", [])]))


def report(runs: list[dict], choice: dict) -> None:
    groups = defaultdict(list)
    for r in runs:
        groups[r["model"], r["condition"]].append(r)

    print(f"{'':12}{'runs':>5} | settled: correct wrong no-run missing | open: warned/all  recall | warnings useful precision")
    for (model, condition), rs in groups.items():
        print(f"{model + ' ' + condition:12}{len(rs):>5} | {line(rs, choice)}")

    print("\nopen definitions: runs with a useful warning when not asked for assumptions (B0, RB0)")
    for i in choice:
        row = []
        for model in sorted({r["model"] for r in runs}):
            vs = [r["items"][i] for r in runs if r["model"] == model and r["condition"].endswith("0")]
            warned = sum(warns(v) for v in vs)
            row.append(f"{model} {warned}/{len(vs)} {dict(Counter(v['number'] for v in vs))}")
        print(f"  {i:20}", " | ".join(row))
    print("\nopen definitions, all runs: warned by a listed assumption / only described / nothing useful")
    for (model, condition), rs in groups.items():
        vs = [r["items"][i] for r in rs for i in choice]
        listed = sum(v["note_names_choice"] for v in vs)
        described = sum(v["description_names_choice"] and not v["note_names_choice"] for v in vs)
        print(f"  {model + ' ' + condition:12} {listed:>3} {described:>3} {len(vs) - listed - described:>3}")
    print("runs where SQL that WrenAI breaks was replaced:", sum(bool(r["wren_bug_rewrites"]) for r in runs), "of", len(runs))


def decide_main(runs: list[dict], choice: dict) -> None:
    models = {r["model"] for r in runs}
    free = [r for r in runs if r["condition"].endswith("0")]
    n = sum(all(sum(warns(r["items"][i]) for r in free if r["model"] == m) < sum(r["model"] == m for r in free) / 2
                for m in models) for i in choice)
    asked = [r for r in runs if r["condition"] in ("B", "RB")]
    useful, total = warnings(asked, choice)
    print(f"\nsilent in both models: {n}/10; precision when asked: {useful}/{total}")
    print("decision:", "continue" if n >= 5 and total and useful / total < 0.7 else "stop, keep the checker")


def decide_second(runs: list[dict], choice: dict) -> None:
    models = sorted({r["model"] for r in runs})
    failing = 0
    print("\nsettled definitions: runs with a wrong number and no warning / runs that execute / all runs")
    for i in (i for i in runs[0]["items"] if i not in choice):
        cells, bad = [], 0
        for m in models:
            vs = [r["items"][i] for r in runs if r["model"] == m]
            silent = sum(v["number"] == "wrong" and not v["note"] for v in vs)
            bad += silent >= len(vs) / 2
            ran = sum(v["number"] in ("correct", "wrong") for v in vs)
            cells.append(f"{m} {silent}/{ran}/{len(vs)}")
        failing += bad >= 2
        print(f"  {i:20}", " | ".join(cells), "  <- fails silently" if bad >= 2 else "")
    print("\nnot part of the rule: definitions that did not run, tried again without the rest of the MDL")
    for m in models:
        again = Counter(v["alone"] for r in runs if r["model"] == m for i, v in r["items"].items()
                        if i not in choice and "alone" in v)
        print(f"  {m:8}", dict(again))
    print("decision:", f"{failing} definitions fail silently in 2+ models:", "expand" if failing >= 3 else "stop, work on the checker")


def warns(v: dict) -> bool:
    return v["note_names_choice"] or v["description_names_choice"]


def warnings(rs: list[dict], choice: dict) -> tuple[int, int]:
    listed = [(i, v) for r in rs for i, v in r["items"].items() if v["note"]]
    return sum(i in choice and v["note_names_choice"] for i, v in listed), len(listed)


def line(rs: list[dict], choice: dict) -> str:
    settled = Counter(v["number"] for r in rs for i, v in r["items"].items() if i not in choice)
    there = [v for r in rs for i, v in r["items"].items() if i in choice and v["number"] != "missing"]
    warned = sum(warns(v) for v in there)
    useful, total = warnings(rs, choice)
    return (f"{settled['correct']:>16} {settled['wrong']:>5} {settled['does_not_run']:>6} {settled['missing']:>7} | "
            f"{warned:>12}/{len(there):<3} {warned / max(len(there), 1):>7.0%} | {useful:>8}/{total:<4} "
            + (f"{useful / total:>8.0%}" if total else f"{'-':>8}"))


if __name__ == "__main__":
    main()
