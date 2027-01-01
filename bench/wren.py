"""Thin wrapper around WrenAI: write a project to disk, validate it, build it, query it."""
import base64
import contextlib
import json
from pathlib import Path

import yaml
from wren.context import build_json, validate_manifest, validate_project
from wren.engine import WrenEngine
from wren_core import cube_query_to_sql

from bench.data import DB


def write_project(mdl: dict, path: Path, data_source: str = "duckdb") -> Path:
    """`mdl` holds the YAML project as one dict: models, relationships, cubes."""
    def dump(rel: str, obj) -> None:
        f = path / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(yaml.safe_dump(obj, sort_keys=False, allow_unicode=True), encoding="utf-8")

    dump("wren_project.yml", {
        "schema_version": 5, "name": "olist", "version": "1.0",
        "catalog": "wren", "schema": "public", "data_source": data_source,
    })
    for m in mdl.get("models", []):
        dump(f"models/{m['name']}/metadata.yml", m)
    for c in mdl.get("cubes", []):
        dump(f"cubes/{c['name']}/metadata.yml", c)
    dump("relationships.yml", {"relationships": mdl.get("relationships", [])})
    return path


def manifest(path: Path) -> str:
    return base64.b64encode(json.dumps(build_json(path)).encode()).decode()


def validate(path: Path) -> list[str]:
    """The same two checks that `wren context validate --level strict` runs."""
    found = [str(e) for e in validate_project(path)]
    if any(f.startswith("[ERROR]") for f in found):
        return found
    try:
        result = validate_manifest(manifest(path), "duckdb", level="strict")
    except Exception as e:  # build failure counts as caught
        return [*found, f"[ERROR] build: {e}"]
    return found + [f"[ERROR] {e}" for e in result["errors"]] + [f"[WARNING] {w}" for w in result["warnings"]]


@contextlib.contextmanager
def engine(path: Path):
    with WrenEngine(manifest(path), "duckdb", {"url": str(DB.parent), "format": "duckdb"}) as e:
        yield e


def ask(e: WrenEngine, probe: dict) -> list[tuple]:
    """Run a cube query, or plain SQL given as {"sql": ...}. Rows come back sorted, floats to 10 significant digits."""
    sql = probe.get("sql") or cube_query_to_sql(json.dumps(probe), base64.b64decode(e.manifest_str).decode())
    rows = [tuple(float(f"{v:.10g}") if isinstance(v, float) else v for v in r.values()) for r in e.query(sql).to_pylist()]
    return sorted(rows, key=str)
