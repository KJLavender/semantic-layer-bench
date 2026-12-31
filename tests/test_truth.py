"""The correct MDL must match the locked answers, and every planted mistake must change a number."""
import copy

import duckdb
import pytest
import yaml

from bench.data import DB, ROOT
from bench.planted import PLANTED
from bench.wren import ask, engine, validate, write_project

pytestmark = pytest.mark.skipif(not DB.exists(), reason="run `python -m bench.data` first")
CLEAN = yaml.safe_load((ROOT / "mdl/clean.yml").read_text(encoding="utf-8"))
TRUTH = yaml.safe_load((ROOT / "truth.yml").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def clean(tmp_path_factory):
    path = write_project(CLEAN, tmp_path_factory.mktemp("clean"))
    with engine(path) as e:
        yield path, e


def test_clean_mdl_passes_wren_validation(clean):
    assert [f for f in validate(clean[0]) if "no description" not in f and "description" not in f] == []


@pytest.mark.parametrize("item", TRUTH, ids=lambda i: i["id"])
def test_clean_mdl_matches_truth(clean, item):
    cube = next(c["name"] for c in CLEAN["cubes"] if item["measure"] in [m["name"] for m in c["measures"]])
    got = float(ask(clean[1], {"cube": cube, "measures": [item["measure"]]})[0][0])
    with duckdb.connect(str(DB), read_only=True) as con:
        accepted = [float(con.execute(sql).fetchone()[0]) for sql in item["accept"]]
    assert any(got == pytest.approx(a, rel=1e-3) for a in accepted), (got, accepted)


def test_twenty_unique_mistakes():
    assert len({p.id for p in PLANTED}) == 20


@pytest.mark.parametrize("planted", PLANTED, ids=lambda p: p.id)
def test_planted_mistake_runs_and_changes_the_number(clean, planted, tmp_path):
    broken = copy.deepcopy(CLEAN)
    planted.change(broken)
    with engine(write_project(broken, tmp_path)) as e:
        assert ask(e, planted.probe) != ask(clean[1], planted.probe)


def test_wren_validation_does_catch_structural_mistakes(tmp_path):
    """Control: a relationship to a table that does not exist must be reported."""
    broken = copy.deepcopy(CLEAN)
    broken["relationships"][0]["models"] = ["orders", "nowhere"]
    assert any(f.startswith("[ERROR]") for f in validate(write_project(broken, tmp_path)))
