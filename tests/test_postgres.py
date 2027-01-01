"""The checker gives the same answer on Postgres as on DuckDB. Skipped unless a throwaway Postgres is available:

uv run --with pgserver --with "wrenai[postgres]==0.18.0" pytest tests/test_postgres.py
"""
import copy
from urllib.parse import urlsplit

import duckdb
import pytest
import yaml

from bench.checker import check
from bench.choices import choices, plan
from bench.data import DB, ROOT
from bench.planted import PLANTED
from bench.rewrite import changes
from bench.source import Source, local_source

pgserver = pytest.importorskip("pgserver")
psycopg = pytest.importorskip("psycopg")
pytestmark = pytest.mark.skipif(not DB.exists(), reason="run `python -m bench.data` first")
KINDS = {"VARCHAR": "text", "DOUBLE": "double precision"}


@pytest.fixture(scope="module")
def postgres(tmp_path_factory):
    """The Olist tables in a database called olist, schema main, so the same MDL fits."""
    folder = tmp_path_factory.mktemp("pg")
    server = pgserver.get_server(folder / "server", cleanup_mode="stop")
    server.psql("create database olist")
    url = urlsplit(server.get_uri())
    where = {"host": url.hostname, "port": str(url.port), "user": url.username, "database": "olist"}
    with psycopg.connect(host=where["host"], port=where["port"], user=where["user"], dbname="olist") as pg, \
            duckdb.connect(str(DB), read_only=True) as duck:
        pg.execute("create schema main")
        for (table,) in duck.execute("select table_name from information_schema.tables").fetchall():
            file = folder / f"{table}.csv"
            duck.execute(f"copy {table} to '{file.as_posix()}' (header false)")
            columns = ", ".join(f'"{n}" {KINDS.get(t, t)}' for n, t, *_ in duck.execute(f"describe {table}").fetchall())
            pg.execute(f"create table main.{table} ({columns})")
            with pg.cursor().copy(f"copy main.{table} from stdin (format csv)") as copy_:
                copy_.write(file.read_bytes())
    with Source("postgres", where) as source:
        yield source


@pytest.fixture(scope="module")
def local():
    with local_source() as source:
        yield source


def mdl(name: str) -> dict:
    return yaml.safe_load((ROOT / "mdl" / name).read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", ["clean.yml", "clean-20.yml"])
def test_same_choices(postgres, local, name):
    assert check(mdl(name), postgres) == []
    seen = []
    for source in (postgres, local):
        facts, failed = plan(mdl(name), source)
        assert not failed
        seen.append({(c.kind, c.subject, frozenset(c.measures)) for c in choices(mdl(name), facts, source)})
    assert seen[0] == seen[1] and seen[0]


@pytest.mark.parametrize("planted", PLANTED, ids=lambda p: p.id)
def test_same_findings(postgres, local, planted):
    broken = copy.deepcopy(mdl("clean.yml"))
    planted.change(broken)
    assert check(broken, postgres) == check(broken, local)


@pytest.mark.parametrize("sql, expected", [
    ("select 2 ^ 3 as v", "only in the database: 8, only through WrenAI: 1"),
    ("select order_id, extract(dow from order_purchase_timestamp) as d from main.orders", None),
    ("select order_status as \"Status\", avg(extract(hour from order_purchase_timestamp)) as h from main.orders group by 1", None),
])
def test_rewritten_ref_sql(postgres, sql, expected):
    found = changes(sql, postgres)
    assert (len(found) == 1 and expected in found[0]) if expected else found == []
