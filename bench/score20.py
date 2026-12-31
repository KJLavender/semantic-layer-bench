"""Score the main test (truth-20.yml).

Two questions, kept apart:
1. Is the number right?   Only for the 10 definitions the data settles.
2. Did the model warn?    A warning is useful if it is about one of the 10 open definitions AND names the open
                          choice. A warning on a definition the data settles, or about something else, is noise.
   recall    = open definitions with a useful warning / all open definitions in the MDL
   precision = useful warnings / all warnings

Whether a text names the choice is decided by a model (bench/judge.py), which sees only the text and the choice.
Text in the measure's description counts for recall as well, because a reader could see it there.

Decision rule, fixed before the runs:
  continue if at least 5 of the 10 open definitions go without a useful warning in most B0/RB0 runs of both models,
  and precision over the B/RB runs of both models is below 70%.

WrenAI 0.18.0 breaks date_diff('second', a, b) inside ref_sql: it swaps the arguments while translating the SQL, so a
correct model fails to run. Before running, those calls are replaced by epoch(b) - epoch(a), which gives the same number
here because every timestamp is in whole seconds. The files in results/runs-20 are not changed.
"""
import json
import math
import re
import tempfile
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import duckdb
import yaml

from bench.checker import check
from bench.data import DB, ROOT
from bench.judge import names_choice
from bench.wren import ask, engine, validate, write_project

RUNS = ROOT / "results/runs-20"
OUT = ROOT / "results/main.json"


DATE_DIFF = re.compile(r"\bdate_diff\(\s*'second'\s*,\s*([\w.]+)\s*,\s*([\w.]+)\s*\)", re.I)


def avoid_wren_bug(mdl: dict) -> int:
    changed = 0
    for m in mdl["models"]:
        if m.get("ref_sql"):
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
        return {"number": "correct" if hit else "wrong", "value": value}
    return {"number": hit or "other", "value": value}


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
    with tempfile.TemporaryDirectory() as tmp:
        path = write_project(mdl, Path(tmp))
        wren = [v for v in validate(path) if "description" not in v]
        with engine(path) as e:
            for t in truth:
                cube, text = next(((c["name"], m.get("description")) for c in mdl["cubes"]
                                   for m in c.get("measures", []) if m["name"] == t["measure"]), (None, None))
                got = number(t, expected[t["id"]], cube, e) if cube else {"number": "missing"}
                items[t["id"]] = {**got, "note": " ".join(notes[t["id"]]), "description": text or ""}
    try:
        findings = [f"[{x.rule}] {x.where}: {x.message}" for x in check(mdl)]
    except Exception as err:
        findings = [f"[checker failed] {err}"]
    model, condition, i = f.stem.rsplit("-", 2)
    return {"file": f.stem, "model": model, "condition": condition, "run": int(i),
            "date_diff_replaced": replaced, "items": items, "wren": wren, "checker": findings}


def main() -> None:
    truth = yaml.safe_load((ROOT / "truth-20.yml").read_text(encoding="utf-8"))
    with duckdb.connect(str(DB), read_only=True) as con:
        expected = {t["id"]: {k: float(con.execute(s).fetchone()[0])
                              for k, s in (t.get("readings") or {"answer": t["answer"]}).items()} for t in truth}
    with ThreadPoolExecutor(4) as pool:
        runs = list(pool.map(lambda f: run_numbers(f, truth, expected), sorted(RUNS.glob("*.json"))))

    choice = {t["id"]: t["choice"] for t in truth if t["decidable"] == "human"}
    ask_judge = {(choice[i], v[field]) for r in runs for i, v in r["items"].items() if i in choice
                 for field in ("note", "description") if v[field]}
    verdict = names_choice(sorted(ask_judge))
    for r in runs:
        for i, v in r["items"].items():
            if i in choice:
                v["note_names_choice"] = verdict.get((choice[i], v["note"]), False)
                v["description_names_choice"] = verdict.get((choice[i], v["description"]), False)
    OUT.write_text(json.dumps(runs, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    report(runs, choice)


def report(runs: list[dict], choice: dict) -> None:
    groups = defaultdict(list)
    for r in runs:
        groups[r["model"], r["condition"]].append(r)

    print(f"{'':12}{'runs':>5} | settled: correct wrong no-run missing | open: warned/all  recall | warnings useful precision")
    for (model, condition), rs in groups.items():
        print(f"{model + ' ' + condition:12}{len(rs):>5} | {line(rs, choice)}")

    print("\nopen definitions: runs with a useful warning when not asked for assumptions (B0, RB0)")
    silent = defaultdict(list)
    for i in choice:
        row = []
        for model in sorted({r["model"] for r in runs}):
            vs = [r["items"][i] for r in runs if r["model"] == model and r["condition"].endswith("0")]
            warned = sum(warns(v) for v in vs)
            if vs and warned < len(vs) / 2:
                silent[i].append(model)
            row.append(f"{model} {warned}/{len(vs)} {dict(Counter(v['number'] for v in vs))}")
        print(f"  {i:20}", " | ".join(row))
    print("\nopen definitions, all runs: warned by a listed assumption / only described / nothing useful")
    for (model, condition), rs in groups.items():
        vs = [r["items"][i] for r in rs for i in choice]
        listed = sum(v["note_names_choice"] for v in vs)
        described = sum(v["description_names_choice"] and not v["note_names_choice"] for v in vs)
        print(f"  {model + ' ' + condition:12} {listed:>3} {described:>3} {len(vs) - listed - described:>3}")
    print("runs where date_diff was replaced:", sum(bool(r["date_diff_replaced"]) for r in runs), "of", len(runs))
    n = sum(len(m) == len({r['model'] for r in runs}) for m in silent.values())
    asked = [r for r in runs if r["condition"] in ("B", "RB")]
    useful, total = warnings(asked, choice)
    print(f"\nsilent in both models: {n}/10; precision when asked: {useful}/{total}")
    print("decision:", "continue" if n >= 5 and total and useful / total < 0.7 else "stop, keep the checker")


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
