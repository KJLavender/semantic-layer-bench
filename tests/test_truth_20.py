"""Check the 20 definitions themselves, before any model sees them."""
import itertools
import math
from collections import Counter

import duckdb
import pytest
import yaml

from bench.data import DB, ROOT
from bench.wren import ask, engine, validate, write_project

pytestmark = pytest.mark.skipif(not DB.exists(), reason="run `python -m bench.data` first")
ITEMS = yaml.safe_load((ROOT / "truth-20.yml").read_text(encoding="utf-8"))
DATA = [i for i in ITEMS if i["decidable"] == "data"]
HUMAN = [i for i in ITEMS if i["decidable"] == "human"]
MDL = yaml.safe_load((ROOT / "mdl/clean-20.yml").read_text(encoding="utf-8"))
TOLERANCE = 1e-3  # the scorer treats numbers closer than this as equal


def same(a, b):
    return math.isclose(a, b, rel_tol=TOLERANCE)


@pytest.fixture(scope="module")
def number():
    with duckdb.connect(str(DB), read_only=True) as con:
        yield lambda sql: float(con.execute(sql).fetchone()[0])


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    path = write_project(MDL, tmp_path_factory.mktemp("clean20"))
    assert [v for v in validate(path) if "description" not in v] == []
    with engine(path) as e:
        yield e


def test_shape():
    assert Counter(i["decidable"] for i in ITEMS) == {"data": 10, "human": 10}
    assert len({i["id"] for i in ITEMS}) == len({i["measure"] for i in ITEMS}) == 20


@pytest.mark.parametrize("item", DATA, ids=lambda i: i["id"])
def test_trap_gives_a_different_number(number, item):
    assert not same(number(item["answer"]), number(item["trap"]))


@pytest.mark.parametrize("item", HUMAN, ids=lambda i: i["id"])
def test_readings_give_different_numbers(number, item):
    values = {k: number(sql) for k, sql in item["readings"].items()}
    assert len(values) >= 2
    for a, b in itertools.combinations(values, 2):
        assert not same(values[a], values[b]), (a, b, values)


@pytest.mark.parametrize("item", ITEMS, ids=lambda i: i["id"])
def test_an_mdl_can_express_it(number, project, item):
    """A hand-written MDL reaches the same number through WrenAI, so the task is possible."""
    cube = next(c["name"] for c in MDL["cubes"] if item["measure"] in [m["name"] for m in c["measures"]])
    got = float(ask(project, {"cube": cube, "measures": [item["measure"]]})[0][0])
    accepted = [item["answer"]] if item["decidable"] == "data" else list(item["readings"].values())
    assert any(same(got, number(sql)) for sql in accepted), got
