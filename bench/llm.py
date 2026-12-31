"""Call a model through the local Claude Code CLI (`claude -p`). Uses your Claude login, no API key."""
import json
import os
import subprocess
import tempfile

MODEL = os.environ.get("BENCH_MODEL", "sonnet")


def generate(system: str, prompt: str, schema: dict, model: str = MODEL) -> tuple[dict, dict]:
    """Returns the structured answer and {"models", "cost_usd"}."""
    cmd = ["claude", "-p", "--output-format", "json", "--model", model, "--effort", "medium",
           "--system-prompt", system, "--json-schema", json.dumps(schema),
           "--tools", "", "--setting-sources", "", "--no-session-persistence"]
    # run outside the repo so the model cannot be given the answers as project context
    with tempfile.TemporaryDirectory() as cwd:
        r = subprocess.run(cmd, input=prompt, capture_output=True, text=True, encoding="utf-8",
                           timeout=600, cwd=cwd)
    if not r.stdout.strip():
        raise RuntimeError(f"claude exited {r.returncode}: {r.stderr[-500:]}")
    out = json.loads(r.stdout)
    if out.get("is_error") or not out.get("structured_output"):
        raise RuntimeError(f"no answer: {str(out.get('result'))[:500]}")
    return out["structured_output"], {"models": sorted(out.get("modelUsage", {})), "cost_usd": out.get("total_cost_usd")}
