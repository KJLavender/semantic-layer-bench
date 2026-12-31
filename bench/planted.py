"""20 mistakes to plant in mdl/clean.yml, one at a time.

Each entry: id, type, what is wrong, how to change the MDL, and a probe query whose
answer the mistake is meant to change. A mistake only counts if the MDL still runs
and the probe returns a different number.
"""
from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class Planted:
    id: str
    kind: str
    what: str
    change: Callable[[dict], None]
    probe: dict


def find(items: list, name: str) -> dict:
    return next(i for i in items if i["name"] == name)


def column(model: str, name: str, **new) -> Callable[[dict], None]:
    return lambda m: find(find(m["models"], model)["columns"], name).update(new)


def measure(cube: str, name: str, expression: str) -> Callable[[dict], None]:
    return lambda m: find(find(m["cubes"], cube)["measures"], name).update(expression=expression)


def relation(name: str, **new) -> Callable[[dict], None]:
    return lambda m: find(m["relationships"], name).update(new)


def both(*changes) -> Callable[[dict], None]:
    def apply(m):
        for c in changes:
            c(m)
    return apply


def add(model: str, col: dict) -> Callable[[dict], None]:
    return lambda m: find(m["models"], model)["columns"].append(col)


def ask(cube: str, measure_: str, **more) -> dict:
    return {"cube": cube, "measures": [measure_], **more}


def by_month(cube: str, measure_: str) -> dict:
    return ask(cube, measure_, timeDimensions=[{"dimension": "order_date", "granularity": "month"}])


PEOPLE_BY_ORDER_KEY = "SELECT o.customer_id AS customer_unique_id, COUNT(*) AS order_count FROM olist.main.orders o GROUP BY 1"

PLANTED = [
    # how tables join
    Planted("rel_payment_one_to_one", "relationship", "payments declared one-to-one with orders, so the sum is dropped",
            both(relation("payments_orders", join_type="one_to_one"),
                 column("orders", "paid_value", expression="payments.payment_value")),
            ask("order_kpi", "avg_order_value")),
    Planted("rel_item_one_to_one", "relationship", "items declared one-to-one with orders, so the sum is dropped",
            both(relation("items_orders", join_type="one_to_one"),
                 column("orders", "items_value", expression="items.price")),
            {"sql": "SELECT COUNT(*) FROM (SELECT order_id, items_value FROM orders)"}),
    Planted("rel_customer_wrong_key", "relationship", "orders joined to customers on customer_unique_id",
            relation("orders_customers", condition="orders.customer_id = customers.customer_unique_id"),
            ask("order_kpi", "customer_count")),
    Planted("rel_seller_wrong_key", "relationship", "items joined to sellers on product_id",
            relation("items_sellers", condition="order_items.product_id = sellers.seller_id"),
            ask("item_kpi", "gmv", dimensions=["seller_state"])),
    Planted("rel_payment_on_items", "relationship", "order payment total copied to every item, then summed",
            both(add("order_items", {"name": "order_paid", "type": "DOUBLE", "is_calculated": True,
                                     "expression": "order.paid_value"}),
                 measure("item_kpi", "gmv", "SUM(order_paid)")),
            ask("item_kpi", "gmv")),
    Planted("rel_review_wrong_key", "relationship", "reviews joined to orders on review_id",
            relation("reviews_orders", condition="order_reviews.review_id = orders.order_id"),
            ask("review_kpi", "avg_score", dimensions=["order_status"])),
    # what a column means
    Planted("col_customer_id", "column", "customer_unique_id filled from customer_id",
            column("orders", "customer_unique_id", expression="customer.customer_id"),
            ask("order_kpi", "customer_count")),
    Planted("col_item_id_as_quantity", "column", "order_item_id (a line number) used as a quantity",
            measure("item_kpi", "gmv", "SUM(price * order_item_id)"), ask("item_kpi", "gmv")),
    Planted("col_approved_as_order_date", "column", "approval time used as the order date",
            lambda m: find(find(m["cubes"], "order_kpi")["time_dimensions"], "order_date").update(
                expression="order_approved_at"),
            by_month("order_kpi", "order_count")),
    Planted("col_freight_as_price", "column", "freight reported as sales",
            measure("item_kpi", "gmv", "SUM(freight_value)"), ask("item_kpi", "gmv")),
    Planted("col_price_in_cents", "column", "price treated as cents",
            measure("item_kpi", "gmv", "SUM(price) / 100"), ask("item_kpi", "gmv")),
    # which rows count
    Planted("flt_revenue_no_filter", "filter", "canceled orders left in revenue",
            measure("item_kpi", "revenue", "SUM(price)"), ask("item_kpi", "revenue")),
    Planted("flt_cancelled_spelling", "filter", "'cancelled' instead of the stored 'canceled'",
            measure("item_kpi", "revenue",
                    "SUM(CASE WHEN order_status NOT IN ('cancelled', 'unavailable') THEN price END)"),
            ask("item_kpi", "revenue")),
    Planted("flt_delivered_case", "filter", "'Delivered' instead of the stored 'delivered'",
            measure("order_kpi", "delivered_orders", "SUM(CASE WHEN order_status = 'Delivered' THEN 1 ELSE 0 END)"),
            ask("order_kpi", "delivered_orders")),
    Planted("flt_late_undelivered", "filter", "undelivered orders counted as on time",
            measure("order_kpi", "late_rate",
                    "AVG(CASE WHEN order_delivered_customer_date > order_estimated_delivery_date THEN 1.0 ELSE 0.0 END)"),
            ask("order_kpi", "late_rate")),
    # how a number is calculated
    Planted("met_repeat_per_order_key", "metric", "repeat rate counted per customer_id",
            lambda m: find(m["models"], "people").update(ref_sql=PEOPLE_BY_ORDER_KEY),
            ask("people_kpi", "repeat_rate")),
    Planted("met_repeat_threshold", "metric", "one order already counts as repeat",
            measure("people_kpi", "repeat_rate", "AVG(CASE WHEN order_count >= 1 THEN 1.0 ELSE 0.0 END)"),
            ask("people_kpi", "repeat_rate")),
    Planted("met_aov_per_customer", "metric", "average order value divided by customers, not orders",
            measure("order_kpi", "avg_order_value", "SUM(paid_value) / COUNT(DISTINCT customer_unique_id)"),
            ask("order_kpi", "avg_order_value")),
    Planted("met_card_share_by_count", "metric", "card share of payments by count, not by value",
            measure("payment_kpi", "card_share", "AVG(CASE WHEN payment_type = 'credit_card' THEN 1.0 ELSE 0.0 END)"),
            ask("payment_kpi", "card_share")),
    Planted("met_units_as_orders", "metric", "units counted as distinct orders",
            measure("item_kpi", "units", "COUNT(DISTINCT order_id)"), ask("item_kpi", "units")),
]
