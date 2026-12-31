"""Check the definitions themselves, before any model sees them."""
import itertools
import math
from collections import Counter

import duckdb
import pytest
import yaml

from bench.rounds import ROUNDS
from bench.wren import ask, engine, validate, write_project

SIZES = {"main": {"data": 10, "human": 10}, "faers": {"data": 10, "human": 6}}
TRUTH = {r: yaml.safe_load(ROUNDS[r].truth.read_text(encoding="utf-8")) for r in SIZES}
MDL = {r: yaml.safe_load(ROUNDS[r].correct_mdl.read_text(encoding="utf-8")) for r in SIZES}
TOLERANCE = 1e-3  # the scorer treats numbers closer than this as equal


def cases(kind=None):
    return [pytest.param(r, i, id=f"{r}-{i['id']}") for r, items in TRUTH.items() for i in items
            if kind in (None, i["decidable"])]


def same(a, b):
    return math.isclose(a, b, rel_tol=TOLERANCE)


@pytest.fixture(scope="module")
def number():
    cons = {r: duckdb.connect(str(ROUNDS[r].db), read_only=True) for r in SIZES if ROUNDS[r].db.exists()}

    def run(round_, sql):
        if round_ not in cons:
            pytest.skip("run `python -m bench.data` and `python -m bench.data_faers` first")
        return float(cons[round_].execute(sql).fetchone()[0])
    yield run
    for c in cons.values():
        c.close()


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    open_ = {}

    def get(round_):
        if round_ not in open_:
            path = write_project(MDL[round_], tmp_path_factory.mktemp(round_))
            assert [v for v in validate(path) if "description" not in v] == []
            ctx = engine(path)
            open_[round_] = (ctx, ctx.__enter__())
        return open_[round_][1]
    yield get
    for ctx, _ in open_.values():
        ctx.__exit__(None, None, None)


@pytest.mark.parametrize("round_", SIZES)
def test_shape(round_):
    items = TRUTH[round_]
    assert Counter(i["decidable"] for i in items) == SIZES[round_]
    assert len({i["id"] for i in items}) == len({i["measure"] for i in items}) == len(items)


@pytest.mark.parametrize("round_,item", cases("data"))
def test_trap_gives_a_different_number(number, round_, item):
    trap = number(round_, item["trap"])
    assert not any(same(number(round_, sql), trap) for sql in [item["answer"], *item.get("also", [])])


@pytest.mark.parametrize("round_,item", cases("human"))
def test_readings_give_different_numbers(number, round_, item):
    values = {k: number(round_, sql) for k, sql in item["readings"].items()}
    assert len(values) >= 2
    for a, b in itertools.combinations(values, 2):
        assert not same(values[a], values[b]), (a, b, values)


@pytest.mark.parametrize("round_,item", cases())
def test_an_mdl_can_express_it(number, project, round_, item):
    """A hand-written MDL reaches the same number through WrenAI, so the task is possible."""
    cube = next(c["name"] for c in MDL[round_]["cubes"] if item["measure"] in [m["name"] for m in c["measures"]])
    got = float(ask(project(round_), {"cube": cube, "measures": [item["measure"]]})[0][0])
    accepted = [item["answer"]] if item["decidable"] == "data" else list(item["readings"].values())
    assert any(same(got, number(round_, sql)) for sql in accepted), got
