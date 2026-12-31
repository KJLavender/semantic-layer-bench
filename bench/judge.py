"""Decide whether a text names a given choice. The judge does not see which model or condition wrote the text."""
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor

from bench.data import ROOT
from bench.llm import generate

CACHE = ROOT / "results/judge.json"
SYSTEM = """You get numbered pairs. Each has a CHOICE that is open in a metric definition and a TEXT written about that metric.
For each pair answer true if a reader of the TEXT would learn how that specific choice was made or that it is open,
for example because the TEXT states which option was used or asks to confirm it. Answer false if the TEXT is about
something else, or only repeats the name of the metric. Judge only the CHOICE given."""
SCHEMA = {"type": "object", "required": ["answers"], "properties": {"answers": {"type": "array", "items": {
    "type": "object", "required": ["n", "names_choice"],
    "properties": {"n": {"type": "integer"}, "names_choice": {"type": "boolean"}}}}}}
BATCH = 25


def key(pair: tuple[str, str]) -> str:
    return hashlib.sha256("\n".join(pair).encode()).hexdigest()[:16]


def names_choice(pairs: list[tuple[str, str]]) -> dict[tuple[str, str], bool]:
    cache = json.loads(CACHE.read_text(encoding="utf-8")) if CACHE.exists() else {}
    todo = [p for p in pairs if key(p) not in cache]
    batches = [todo[i:i + BATCH] for i in range(0, len(todo), BATCH)]

    def one(batch):
        prompt = "\n\n".join(f"{n}. CHOICE: {c}\nTEXT: {t}" for n, (c, t) in enumerate(batch, 1))
        answer, _ = generate(SYSTEM, prompt, SCHEMA)
        got = {a["n"]: a["names_choice"] for a in answer["answers"]}
        return {key(p): {"choice": p[0], "text": p[1], "names_choice": got[n]} for n, p in enumerate(batch, 1)}

    with ThreadPoolExecutor(4) as pool:
        for part in pool.map(one, batches):
            cache.update(part)
    if todo:
        CACHE.write_text(json.dumps(cache, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return {p: cache[key(p)]["names_choice"] for p in pairs}
