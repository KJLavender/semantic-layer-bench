"""Checker rules and the list of choices on a tiny database, so nothing has to be downloaded."""
import duckdb
import pytest

from bench.checker import check
from bench.choices import choices, plan
from bench.facts import read
from bench.source import Source

SETUP = """
create table orders as select * from (values
  (1, 'delivered', timestamp '2024-01-01 10:00', timestamp '2024-01-02 00:00', timestamp '2024-01-02 09:00', 'US', 'US'),
  (2, 'canceled',  timestamp '2024-01-02 11:00', timestamp '2024-01-05 00:00', null,                         'FR', 'US'),
  (3, 'delivered', timestamp '2024-01-03 12:00', timestamp '2024-01-06 00:00', timestamp '2024-01-04 08:00', 'US', 'FR'),
  (4, 'shipped',   timestamp '2024-01-04 13:00', timestamp '2024-01-07 00:00', null,                         'FR', 'FR')
) t(id, status, placed, promised, arrived, ship_to, bill_to);
create table items as select * from (values (1, 1, 10.0), (1, 2, 5.0), (2, 1, 7.0), (3, 1, 1.0), (4, 1, 2.0)) t(order_id, line, price);
create table notes as select 1 as order_id, 'x' as body;
"""


@pytest.fixture(scope="module")
def source(tmp_path_factory):
    folder = tmp_path_factory.mktemp("db")
    with duckdb.connect(str(folder / "s.duckdb")) as con:
        con.execute(SETUP)
    with Source("duckdb", {"url": str(folder), "format": "duckdb"}) as s:
        yield s


def model(name: str, columns: list[str], **more) -> dict:
    return {"name": name, "table_reference": {"catalog": "s", "schema": "main", "table": name},
            "columns": [{"name": c, "type": "VARCHAR"} for c in columns], **more}


def project(measures: dict[str, str], relationships=(), base: str = "orders", **more) -> dict:
    orders = model("orders", ["id", "status", "ship_to", "bill_to"], **more)
    orders["columns"] += [{"name": c, "type": "TIMESTAMP"} for c in ("placed", "promised", "arrived")]
    return {"models": [orders, model("items", ["order_id", "line", "price"]), model("notes", ["order_id", "body"])],
            "relationships": list(relationships),
            "cubes": [{"name": "kpi", "base_object": base,
                       "measures": [{"name": n, "expression": e, "type": "DOUBLE"} for n, e in measures.items()]}]}


def rules(mdl: dict, source) -> list[str]:
    return [f.rule for f in check(mdl, source)]


def kinds(mdl: dict, source) -> dict[str, set[str]]:
    facts, failed = plan(mdl, source)
    assert not failed
    out = {}
    for c in choices(mdl, facts, source):
        out.setdefault(c.kind, set()).update(m.split(".")[1] for m in c.measures)
    return out


@pytest.mark.parametrize("condition, reported", [
    ("status IN ('delivered', 'returned')", False),  # a precaution next to a value that exists
    ("status IN ('delivered', 'cancelled')", True),  # misspelled, 'canceled' is in the data
    ("status IN ('canceled', 'cancelled')", False),  # both spellings on purpose
    ("status = 'returned'", True),  # nothing can match
    ("CASE status WHEN 'delivered' THEN 1 WHEN 'returned' THEN 2 END = 1", False),
])
def test_text_that_never_appears(source, condition, reported):
    found = rules(project({"m": f"SUM(CASE WHEN {condition} THEN 1 ELSE 0 END)"}), source)
    assert found == (["value"] if reported else [])


def test_text_inside_ref_sql(source):
    mdl = project({"m": "COUNT(*)"})
    mdl["models"].append({"name": "done", "columns": [{"name": "id", "type": "BIGINT"}],
                          "ref_sql": "SELECT id FROM s.main.orders WHERE status = 'Delivered'"})
    assert rules(mdl, source) == ["value"]


@pytest.mark.parametrize("kind, models, condition, expected", [
    ("one_to_many", ["orders", "notes"], "orders.id = notes.order_id", []),  # few orders have a note, and that is fine
    ("many_to_one", ["notes", "orders"], "notes.order_id = orders.id", []),
    ("many_to_one", ["items", "orders"], "items.price = orders.id", ["no_match"]),  # wrong key
    ("one_to_one", ["orders", "items"], "orders.id = items.order_id", ["one_side"]),
])
def test_relationship(source, kind, models, condition, expected):
    mdl = project({"m": "COUNT(*)"}, [{"name": "r", "models": models, "join_type": kind, "condition": condition}])
    assert rules(mdl, source) == expected


@pytest.mark.parametrize("key, expected", [("id", []), ("status", ["key"]), ("id, status", ["key"]), ("arrived", ["key"])])
def test_primary_key(source, key, expected):
    assert rules(project({"m": "COUNT(*)"}, primary_key=key), source) == expected


def test_a_broken_part_does_not_hide_the_rest(source):
    mdl = project({"broken": "SUM(CASE WHEN", "m": "SUM(CASE WHEN status = 'Delivered' THEN 1 END)"})
    mdl["models"].append({"name": "gone", "ref_sql": "SELECT a FROM s.main.missing", "primary_key": "a",
                          "columns": [{"name": "a", "type": "BIGINT"}]})
    assert set(rules(mdl, source)) == {"unchecked", "value"}


def test_choices(source):
    relation = {"name": "r", "models": ["items", "orders"], "join_type": "many_to_one", "condition": "items.order_id = orders.id"}
    mdl = project({
        "canceled": "SUM(CASE WHEN status = 'canceled' THEN 1 ELSE 0 END)",
        "all_orders": "COUNT(*)",
        "late": "SUM(CASE WHEN arrived > promised THEN 1 ELSE 0 END)",
        "in_2024": "SUM(CASE WHEN EXTRACT(YEAR FROM placed) = 2024 THEN 1 ELSE 0 END)",
        "to_us": "SUM(CASE WHEN UPPER(ship_to) = 'US' THEN 1 ELSE 0 END)",
    }, [relation])
    mdl["cubes"].append({"name": "sales", "base_object": "items", "measures": [
        {"name": "revenue", "expression": "SUM(price)", "type": "DOUBLE"},
        {"name": "big", "expression": "SUM(CASE WHEN price >= 7 THEN 1 ELSE 0 END)", "type": "DOUBLE"}]})
    got = kinds(mdl, source)
    assert {"canceled", "all_orders", "revenue"} <= got["filter"]  # revenue: the status is one join away
    assert got["midnight"] == {"late"}
    assert {"late", "in_2024"} == got["date"]
    assert got["cutoff"] == {"big"}
    assert got["twin"] == {"to_us"}


def test_only_what_the_number_depends_on(source):
    facts = read("""
        WITH a AS (SELECT id, CASE WHEN status = 'shipped' THEN 1 END AS unused, placed FROM s.main.orders WHERE ship_to = 'US'),
             b AS (SELECT order_id, SUM(price) AS total FROM s.main.items WHERE line > 3 GROUP BY 1)
        SELECT COUNT(a.id) FROM a LEFT JOIN b ON b.order_id = a.id""", source)
    assert [t.text for t in facts.texts] == ["US"]
    assert facts.cutoffs == []
    assert {c.name for c in facts.columns} == {"id", "ship_to"}


def test_union(source):
    facts = read("SELECT SUM(n) FROM (SELECT 1 AS n, status FROM s.main.orders WHERE ship_to = 'US' "
                 "UNION ALL SELECT price, NULL FROM s.main.items WHERE price > 5) t", source)
    assert [t.text for t in facts.texts] == ["US"] and facts.cutoffs[0][2] == "> 5"
    assert {c.name for c in facts.columns} == {"ship_to", "price"}
