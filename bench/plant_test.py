"""Plant each mistake in the correct MDL and see who notices: WrenAI's validation or bench/checker.py."""
import copy
import json
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

from bench.checker import check
from bench.data import ROOT
from bench.planted import PLANTED
from bench.wren import ask, engine, validate, write_project


def missing_description(message: str) -> bool:
    return "description" in message


def main() -> None:
    clean = yaml.safe_load((ROOT / "mdl/clean.yml").read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory() as tmp:
        clean_dir = write_project(clean, Path(tmp) / "clean")

        def one(p):
            broken = copy.deepcopy(clean)
            p.change(broken)
            path = write_project(broken, Path(tmp) / p.id)
            with engine(clean_dir) as good, engine(path) as bad:
                right, wrong = ask(good, p.probe), ask(bad, p.probe)
            return {
                "id": p.id, "kind": p.kind, "what": p.what, "changes_number": right != wrong,
                "right": str(right[0][0]) if len(right) == 1 else f"{len(right)} rows",
                "wrong": str(wrong[0][0]) if len(wrong) == 1 else f"{len(wrong)} rows",
                "wren": [v for v in validate(path) if not missing_description(v)],
                "checker": [f"[{f.rule}] {f.where}: {f.message}" for f in check(broken)],
            }

        with ThreadPoolExecutor(4) as pool:
            rows = list(pool.map(one, PLANTED))
        false_alarms = {
            "wren": [v for v in validate(clean_dir) if not missing_description(v)],
            "checker": [str(f) for f in check(clean)],
        }

    out = ROOT / "results/planted.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps({"rows": rows, "false_alarms": false_alarms}, indent=2, ensure_ascii=False) + "\n",
                   encoding="utf-8")
    for r in rows:
        print(f"{r['id']:28} {r['right']:>18} -> {r['wrong']:<18} wren={'yes' if r['wren'] else 'no':4}"
              f"checker={'; '.join(r['checker']) or 'no'}")
    total = Counter(r["kind"] for r in rows)
    for who in ("wren", "checker"):
        hit = Counter(r["kind"] for r in rows if r[who])
        print(who, f"{sum(hit.values())}/{len(rows)}", {k: f"{hit[k]}/{total[k]}" for k in total},
              "false alarms on the correct MDL:", len(false_alarms[who]))


if __name__ == "__main__":
    main()
