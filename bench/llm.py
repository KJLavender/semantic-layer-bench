"""Call a model. Claude models go through the local Claude Code CLI (`claude -p`), which uses your Claude login, not an
API key. Models listed in OLLAMA run on your own computer through Ollama."""
import json
import os
import subprocess
import tempfile
import urllib.request

MODEL = os.environ.get("BENCH_MODEL", "sonnet")
OLLAMA = {"qwen": "qwen3.5:9b"}
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")


def generate(system: str, prompt: str, schema: dict, model: str = MODEL) -> tuple[dict, dict]:
    """Returns the structured answer and {"models", "cost_usd"}."""
    if model in OLLAMA:
        return generate_local(system, prompt, schema, OLLAMA[model])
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


def generate_local(system: str, prompt: str, schema: dict, model: str) -> tuple[dict, dict]:
    body = {"model": model, "stream": False, "think": False, "format": schema,
            "options": {"num_ctx": 16384, "num_predict": 7000},
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}]}
    request = urllib.request.Request(f"{OLLAMA_URL}/api/chat", json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=900) as r:
        out = json.load(r)
    if out.get("done_reason") == "length":
        raise RuntimeError("answer was cut off")
    return json.loads(out["message"]["content"]), {"models": [model], "cost_usd": 0, "tokens": out.get("eval_count")}
