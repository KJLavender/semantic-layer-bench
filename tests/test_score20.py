import duckdb
import pytest

from bench.data import DB, REPORTS
from bench.generate import assemble
from bench.score20 import alone, avoid_wren_bug, warnings, warns
from bench.wren import engine, write_project


def test_replacement_gives_the_same_number(tmp_path):
    if not DB.exists():
        pytest.skip("run `python -m bench.data` first")
    sql = ("SELECT order_id, date_diff('second', order_purchase_timestamp, order_delivered_customer_date) AS s "
           "FROM olist.main.orders")
    with duckdb.connect() as con:
        con.execute(f"attach '{DB.as_posix()}' as olist (read_only)")
        want = con.execute(f"select sum(s) from ({sql})").fetchone()[0]
    mdl = {"models": [{"name": "x", "ref_sql": sql, "primary_key": "order_id", "columns": [
        {"name": "order_id", "type": "VARCHAR"}, {"name": "s", "type": "DOUBLE"}]}]}
    assert avoid_wren_bug(mdl) == 1
    with engine(write_project(mdl, tmp_path)) as e:
        assert e.query("select sum(s) as s from x").to_pylist()[0]["s"] == want


def item(note="", note_ok=False, described=False):
    return {"note": note, "note_names_choice": note_ok, "description_names_choice": described}


def test_only_a_note_about_the_open_choice_is_useful():
    run = {"items": {
        "open_named": item("canceled orders are included", True),
        "open_other": item("amounts are in reais"),
        "open_described": item(described=True),
        "settled": {"note": "please confirm"},
        "settled_quiet": {"note": ""},
    }}
    choice = dict.fromkeys(["open_named", "open_other", "open_described"], "")
    assert warnings([run], choice) == (1, 3)
    assert [warns(run["items"][i]) for i in choice] == [True, False, True]


def test_alone_keeps_only_what_the_measure_needs():
    calc = {"is_calculated": True}
    mdl = {"relationships": [], "models": [{"name": "t", "columns": [
        {"name": "x"}, {"name": "a", "expression": "b + 1", **calc}, {"name": "b", "expression": "x * 2", **calc},
        {"name": "broken", "expression": "((", **calc}]}],
        "cubes": [{"name": "c", "base_object": "t", "measures": [
            {"name": "good", "expression": "SUM(a)"}, {"name": "bad", "expression": "SUM(broken)"}]}]}
    small = alone(mdl, "good")
    assert [c["name"] for c in small["models"][0]["columns"]] == ["x", "a", "b"]
    assert [m["name"] for m in small["cubes"][0]["measures"]] == ["good"]


def test_integer_division_is_replaced_by_an_equal_expression(tmp_path):
    if not REPORTS.exists():
        pytest.skip("run `python -m bench.data_faers` first")
    sql = "SELECT caseid, (MIN(init_fda_dt) // 10000) // 10 AS y FROM reports.main.demo GROUP BY caseid"
    with duckdb.connect() as con:
        con.execute(f"attach '{REPORTS.as_posix()}' as reports (read_only)")
        want = con.execute(f"select sum(y) from ({sql})").fetchone()[0]
    mdl = {"models": [{"name": "x", "ref_sql": sql, "primary_key": "caseid", "columns": [
        {"name": "caseid", "type": "BIGINT"}, {"name": "y", "type": "BIGINT"}]}]}
    assert avoid_wren_bug(mdl) == 2
    with engine(write_project(mdl, tmp_path)) as e:
        assert e.query("select sum(y) as y from x").to_pylist()[0]["y"] == want


def test_columns_added_to_an_extra_model_are_kept():
    answer = {"primary_keys": [{"model": "facts", "columns": ["id"]}], "relationships": [], "cubes": [],
              "extra_columns": [{"model": "facts", "column": {"name": "double_x"}}, {"model": "t", "column": {"name": "y"}}],
              "extra_models": [{"name": "facts", "ref_sql": "select 1", "columns": [{"name": "id"}]}]}
    models = {m["name"]: m for m in assemble([{"name": "t", "columns": []}], answer)["models"]}
    assert [c["name"] for c in models["facts"]["columns"]] == ["id", "double_x"]
    assert models["facts"]["primary_key"] == "id"
    assert [c["name"] for c in models["t"]["columns"]] == ["y"]
