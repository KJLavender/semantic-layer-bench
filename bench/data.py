"""Download the Olist dataset. Builds olist.duckdb and a copy with other names, shop.duckdb, in data/db."""
import hashlib
import urllib.request
import zipfile
from pathlib import Path

import duckdb
import yaml

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
DB = DATA / "db" / "olist.duckdb"
SHOP = DB.with_name("shop.duckdb")
REPORTS = DB.with_name("reports.duckdb")
URL = "https://www.kaggle.com/api/v1/datasets/download/olistbr/brazilian-ecommerce"
SHA256 = "967e41e04fc306fe604e2a693f488995a8b41e5047418f8a5c8e4abd6deca784"
TABLES = {
    "customers": "olist_customers_dataset",
    "order_items": "olist_order_items_dataset",
    "order_payments": "olist_order_payments_dataset",
    "order_reviews": "olist_order_reviews_dataset",
    "orders": "olist_orders_dataset",
    "products": "olist_products_dataset",
    "sellers": "olist_sellers_dataset",
    "category_translation": "product_category_name_translation",
}


def main() -> None:
    archive = DATA / "olist.zip"
    DATA.mkdir(exist_ok=True)
    if not archive.exists():
        print("downloading", URL)
        urllib.request.urlretrieve(URL, archive)
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    if digest != SHA256:
        raise SystemExit(f"checksum mismatch: {digest}. The answers were locked on another version of the data.")
    with zipfile.ZipFile(archive) as z:
        z.extractall(DATA / "raw")
    DB.parent.mkdir(exist_ok=True)
    DB.unlink(missing_ok=True)
    with duckdb.connect(str(DB)) as con:
        for table, stem in TABLES.items():
            csv = (DATA / "raw" / f"{stem}.csv").as_posix()
            con.execute(
                f"""create table {table} as select * from
                read_csv('{csv}', header=true, quote='"', escape='"', sample_size=-1)"""
            )
            print(table, con.execute(f"select count(*) from {table}").fetchone()[0])

    names = yaml.safe_load((ROOT / "names.yml").read_text(encoding="utf-8"))
    SHOP.unlink(missing_ok=True)
    with duckdb.connect(str(SHOP)) as con:
        con.execute(f"attach '{DB.as_posix()}' as olist (read_only)")
        for old, new in names.items():
            cols = ", ".join(f"{a} as {b}" for a, b in new["columns"].items())
            con.execute(f"create table {new['name']} as select {cols} from olist.main.{old}")


if __name__ == "__main__":
    main()
