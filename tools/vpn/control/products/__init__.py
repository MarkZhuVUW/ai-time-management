"""Shared product catalog. Product identity is immutable in the current local release."""
from . import global_vpn,china_accelerator

GLOBAL=global_vpn.PRODUCT["id"]
CHINA=china_accelerator.PRODUCT["id"]
PRODUCTS={p["id"]:p for p in (global_vpn.PRODUCT,china_accelerator.PRODUCT)}

def catalog():
    return [{**p,"protocols":list(p["protocols"])} for p in PRODUCTS.values()]

def local_product(value=GLOBAL):
    if not isinstance(value,str) or value not in PRODUCTS:
        raise ValueError("Unknown product")
    if not PRODUCTS[value]["local_available"]:
        raise ValueError("Product not available")
    return value

def requested(data):
    return local_product(data.get("product_id",GLOBAL))

def migrate_product_column(conn,table):
    if table not in ("plans","nodes"):raise ValueError("Unsupported migration table")
    columns={r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
    if "product_id" not in columns:
        conn.execute(f"""ALTER TABLE {table} ADD COLUMN product_id TEXT NOT NULL DEFAULT 'global_vpn'
            CHECK(product_id IN ('global_vpn','china_accelerator'))""")
