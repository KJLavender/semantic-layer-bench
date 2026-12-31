"""The checker stays quiet on the correct MDL and keeps catching what it caught when the results were written."""
import copy

import pytest
import yaml

from bench.checker import check
from bench.data import DB, ROOT, SHOP
from bench.planted import PLANTED

pytestmark = pytest.mark.skipif(not (DB.exists() and SHOP.exists()), reason="run `python -m bench.data` first")
CLEAN = yaml.safe_load((ROOT / "mdl/clean.yml").read_text(encoding="utf-8"))
CAUGHT = {
    "rel_payment_one_to_one": "one_side", "rel_item_one_to_one": "one_side", "rel_customer_wrong_key": "no_match",
    "rel_seller_wrong_key": "no_match", "rel_payment_on_items": "fanout", "rel_review_wrong_key": "no_match",
    "flt_cancelled_spelling": "value", "flt_delivered_case": "value",
}


def test_no_false_alarm_on_clean_mdl():
    assert check(CLEAN) == []


@pytest.mark.parametrize("planted", PLANTED, ids=lambda p: p.id)
def test_planted(planted):
    broken = copy.deepcopy(CLEAN)
    planted.change(broken)
    rules = {f.rule for f in check(broken)}
    assert CAUGHT[planted.id] in rules if planted.id in CAUGHT else not rules


def test_repeated_primary_key():
    broken = copy.deepcopy(CLEAN)
    next(m for m in broken["models"] if m["name"] == "order_reviews")["primary_key"] = "review_id"
    assert [f.rule for f in check(broken)] == ["key"]
