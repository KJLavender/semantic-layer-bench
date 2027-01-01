"""How many of the open definitions does the list in bench/choices.py bring up, on every MDL of the two tests?

An open definition counts as brought up if the list has an entry of the right kind, about the right column, that names
the measure. Three of the 16 leave no trace in the SQL and can never be found. They stay in the count.
"""
import json
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from statistics import median

import yaml

from bench.choices import choices, plan
from bench.data import ROOT
from bench.rounds import ROUNDS
from bench.score20 import about, avoid_wren_bug
from bench.source import local_source

# kind of entry, and the column it has to be about (None: any)
EXPECTED = {
    "revenue_filter": ("filter", "order_status"), "cancel_scope": ("filter", "order_status"),
    "late_same_day": ("midnight", None), "installments_scope": ("filter", "payment_type"),
    "sales_year_date": ("date", None), "negative_review": ("cutoff", None), "delivery_start": ("date", None),
    "serious_scope": ("filter", "outc_cod"), "suspect_role": ("filter", "role_cod"), "year_date": ("date", None),
    "country": ("twin", None), "elderly_age": ("cutoff", None), "drugs_scope": ("filter", "role_cod"),
    "order_value_freight": None, "active_window": None, "freight_ratio_base": None,
}
END_OF_DELIVERY = {"order_delivered_customer_date"}  # the open question is where the clock starts
source = None


def start() -> None:
    global source
    source = local_source()


def original_names() -> dict[str, str]:
    """Column names of the renamed orders and payments tables -> the original names."""
    tables = yaml.safe_load((ROOT / "names.yml").read_text(encoding="utf-8"))
    return {new: old for t in ("orders", "order_payments") for old, new in tables[t]["columns"].items()}


def one(job: tuple[str, str]) -> dict:
    round_name, file = job
    round_ = ROUNDS[round_name]
    original = original_names()
    truth = [t for t in yaml.safe_load(round_.truth.read_text(encoding="utf-8")) if t["decidable"] == "human"]
    path = round_.runs / file
    mdl = json.loads(path.read_text(encoding="utf-8"))["mdl"]
    avoid_wren_bug(mdl)
    try:
        facts, failed = plan(mdl, source)
        listed = choices(mdl, facts, source)
    except Exception as e:
        failed, listed = {"project": str(e)[:200]}, []
    names = {m["name"] for c in mdl["cubes"] for m in c.get("measures", [])}
    found = {}
    for t in truth:
        if t["measure"] not in names:
            continue
        want = EXPECTED[t["id"]]
        hits = [c for c in listed if want and c.kind == want[0]
                and any(m.split(".")[1] == t["measure"] for m in c.measures)]
        subjects = {original.get(s, s) for s in (c.subject.split(".")[-1] for c in hits)}
        if want and want[1]:
            subjects &= {want[1]}
        found[t["id"]] = bool(subjects - END_OF_DELIVERY if t["id"] == "delivery_start" else subjects)
    return {"round": round_name, **about(path), "listed": [f"[{c.kind}] {c.message}" for c in listed],
            "not_read": failed, "found": found}


def main() -> None:
    jobs = [(r, f.name) for r in ("main", "faers") for f in sorted(ROUNDS[r].runs.glob("*.json"))]
    with ProcessPoolExecutor(4, initializer=start) as pool:
        rows = list(pool.map(one, jobs, chunksize=3))
    (ROOT / "results/choices.json").write_text(json.dumps(rows, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    for r in ("main", "faers"):
        groups = defaultdict(list)
        for row in (x for x in rows if x["round"] == r):
            groups[row["model"]].append(row)
        for model, rs in groups.items():
            cells = [v for x in rs for v in x["found"].values()]
            print(f"{r:6}{model:8} brought up {sum(cells)}/{len(cells)}, entries per MDL: median "
                  f"{median(len(x['listed']) for x in rs)}, most {max(len(x['listed']) for x in rs)}, "
                  f"measures not read: {sum(len(x['not_read']) for x in rs)}")
        hit, total = Counter(), Counter()
        for x in (x for x in rows if x["round"] == r and x["model"] != "qwen"):
            for i, v in x["found"].items():
                hit[i] += v
                total[i] += 1
        for i in total:
            print(f"    {i:22}{hit[i]}/{total[i]}")


if __name__ == "__main__":
    main()
