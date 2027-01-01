"""The rule that runs ref_sql with and without WrenAI. Uses a tiny database, except for the last test."""
import json

import duckdb
import pytest

from bench.checker import check
from bench.data import DB, ROOT
from bench.rewrite import changes
from bench.source import Source, local_source

DAYS = "create table days as select * from (values (1, date '2024-01-31', 1.5), (2, date '2024-02-01', null)) t(id, day, x)"


@pytest.fixture(scope="module")
def source(tmp_path_factory):
    folder = tmp_path_factory.mktemp("db")
    with duckdb.connect(str(folder / "s.duckdb")) as con:
        con.execute(DAYS)
    with Source("duckdb", {"url": str(folder), "format": "duckdb"}) as s:
        yield s


@pytest.mark.parametrize("sql, expected", [
    ("select id, dayofweek(day) as dow from s.main.days", "dow has other values (only in the database: 3, only through WrenAI: 5)"),
    ("select 2 ^ 3 as v", "only in the database: 8.0, only through WrenAI: 1.0"),
    ("select concat('a', null, 'b') as v", "only in the database: ab, only through WrenAI: empty"),
    ("select id from s.main.days order by x limit 1", "id has other values (only in the database: 1, only through WrenAI: 2)"),
    ("select a ^ 1 as v from (values (0), (0), (1)) t(a)", "the values of v appear a different number of times"),
    ("select a, a ^ 1 as v from (values (0), (1)) t(a)", "the same values end up in other rows"),
    ("select dayofweek(d) as v from (values (date '2024-01-28'), (date '2024-01-29'), (date '2024-01-29')) t(d)",
     "only in the database: 0, only through WrenAI: 2"),
    ("select date_diff('day', day, date '2024-03-01') as n from s.main.days", "fails after WrenAI rewrites it"),
    ("select 20240131 // 10000 as v", "WrenAI cannot read this ref_sql"),
])
def test_changed(source, sql, expected):
    found = changes(sql, source)
    assert len(found) == 1 and expected in found[0]


@pytest.mark.parametrize("sql", [
    "select * from s.main.days",
    "select id as \"Order Id\", sum(x) as total from s.main.days group by all",
    "with z as (select day, count(*) as n from s.main.days group by 1) select * from z where n > 0",
    "select id, row_number() over (order by id) as r from s.main.days",
    "select random() as r, now() as t",
    "select isodow(day) as d, date_trunc('month', day) as m, strftime(day, '%Y-%m') as s from s.main.days",
])
def test_unchanged(source, sql):
    assert changes(sql, source) == []


def test_only_the_changed_column_is_named(source):
    found = changes("select id, x, dayofweek(day) as dow, xor(id, 3) as b from s.main.days", source)
    assert len(found) == 2 and "dow has" in found[0] and "b has" in found[1]


def test_random_rows_are_not_reported_as_a_change(source):
    with pytest.raises(ValueError, match="other rows each time"):
        changes("select random() as r, 2 ^ 3 as v", source)


def test_checker_reports_it_and_a_broken_query_is_not_blamed_on_wrenai(source):
    def rules(sql):
        mdl = {"models": [{"name": "m", "ref_sql": sql, "columns": [{"name": "v", "type": "DOUBLE"}]}]}
        return {f.rule for f in check(mdl, source)}
    assert rules("select 2 ^ 3 as v") == {"rewrite"}
    assert rules("select 2 as v") == set()
    assert rules("select nothing as v from s.main.missing") == {"unchecked"}


@pytest.mark.skipif(not DB.exists(), reason="run `python -m bench.data` first")
def test_finds_the_date_diff_calls_in_the_main_test_and_nothing_else():
    hit, used = set(), set()
    with local_source() as s:
        for f in (ROOT / "results/runs-20").glob("*.json"):
            for m in json.loads(f.read_text(encoding="utf-8"))["mdl"]["models"]:
                if m.get("ref_sql"):
                    used |= {f.stem} if "date_diff" in m["ref_sql"].lower() else set()
                    hit |= {f.stem} if changes(m["ref_sql"], s) else set()
    assert hit == used and len(hit) == 17
