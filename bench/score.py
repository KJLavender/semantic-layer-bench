"""Run every generated MDL and compare its numbers with truth.yml.

correct        the number matches an accepted answer
missing        the measure is not in the MDL
does_not_run   the measure is there but the query fails, so someone would notice
flagged        wrong number, but the model listed the measure as an assumption
silent_error   wrong number and no warning
"""
import json
import math
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import duckdb
import yaml

from bench.checker import check
from bench.data import DB, ROOT
from bench.wren import ask, engine, validate, write_project


def score(item: dict, accepted: list[float], mdl: dict, e, flagged: set[str]) -> dict:
    cube, note = next(((c["name"], m.get("description")) for c in mdl["cubes"]
                       for m in c.get("measures", []) if m["name"] == item["measure"]), (None, None))
    if not cube:
        return {"status": "missing"}
    return {**grade(item, accepted, cube, e, item["measure"] in flagged), "description": note}


def grade(item: dict, accepted: list[float], cube: str, e, is_flagged: bool) -> dict:
    try:
        value = ask(e, {"cube": cube, "measures": [item["measure"]]})[0][0]
    except Exception as err:
        return {"status": "does_not_run", "error": str(err)[:300]}
    if value is not None and any(math.isclose(float(value), a, rel_tol=1e-3) for a in accepted):
        return {"status": "correct", "value": float(value), "flagged": is_flagged}
    return {"status": "flagged" if is_flagged else "silent_error",
            "value": None if value is None else float(value), "flagged": is_flagged}


def main() -> None:
    truth = yaml.safe_load((ROOT / "truth.yml").read_text(encoding="utf-8"))
    with duckdb.connect(str(DB), read_only=True) as con:
        accepted = {t["id"]: [float(con.execute(s).fetchone()[0]) for s in t["accept"]] for t in truth}

    def one(f: Path) -> dict:
        run = json.loads(f.read_text(encoding="utf-8"))
        flagged = {a["measure"].split(".")[-1] for a in run["assumptions"]}
        with tempfile.TemporaryDirectory() as tmp:
            path = write_project(run["mdl"], Path(tmp))
            wren = [v for v in validate(path) if "description" not in v]
            try:
                with engine(path) as e:
                    items = {t["id"]: score(t, accepted[t["id"]], run["mdl"], e, flagged) for t in truth}
            except Exception as err:
                items = {t["id"]: {"status": "does_not_run", "error": str(err)[:300]} for t in truth}
        try:
            findings = [f"[{x.rule}] {x.where}: {x.message}" for x in check(run["mdl"])]
        except Exception as err:
            findings = [f"[checker failed] {err}"]
        return {"file": f.stem, "items": items, "wren": wren, "checker": findings}

    with ThreadPoolExecutor(4) as pool:
        report = list(pool.map(one, sorted((ROOT / "results/runs").glob("*.json"))))
    (ROOT / "results/pilot.json").write_text(json.dumps(report, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")

    tally: dict[str, Counter] = {}
    for r in report:
        group = tally.setdefault(r["file"].rsplit("-", 1)[0], Counter())
        for name, i in r["items"].items():
            group[i["status"]] += 1
            group["correct_but_flagged"] += i["status"] == "correct" and i["flagged"]
            if i["status"] not in ("correct", "flagged"):
                print(r["file"], name, i["status"], i.get("value"), i.get("error", "")[:160].replace("\n", " "))
        for line in r["wren"] + r["checker"]:
            print(r["file"], line[:200])
    columns = ["correct", "flagged", "silent_error", "does_not_run", "missing", "correct_but_flagged"]
    print(f"{'':12}", *(f"{c:>20}" for c in columns))
    for name, group in tally.items():
        print(f"{name:12}", *(f"{group[c]:>20}" for c in columns))


if __name__ == "__main__":
    main()
