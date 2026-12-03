"""Check live stock and promotion boundaries against the disposable journey fixture; roll back stock edits."""

from pathlib import Path
import sys
import os
import psycopg
from psycopg.rows import dict_row
from check_display_solution import check

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from service.display_solution import assess
from service.wiring_prices import basket
import re

root = Path(__file__).resolve().parents[1]
name = (root / os.getenv("JOURNEY_WORK",".local/journey") / "database-name").read_text().strip()
assert re.fullmatch("module2_http_[0-9a-f]{32}", name)
with (
    psycopg.connect(
        dbname=name,
        host="127.0.0.1",
        port=55439,
        user="postgres",
        password=(root / ".local/pg-password").read_text().strip(),
        row_factory=dict_row,
    ) as db,
    db.cursor() as cur,
):
    check(cur)
    facts = dict(
        mode="mirror",
        host="hdmi",
        screen_a="hdmi",
        screen_b="hdmi",
        resolution="fhd",
        power="socket",
        run_a=0.9,
        run_b=2.4,
        wire_a=1.5,
        wire_b=0,
    )
    cur.execute(
        "UPDATE sale_stock SET available=0 WHERE merchant='electronics' AND sku='hdmm3m'"
    )
    quote = assess(cur, "electronics", facts)["quote"]
    assert quote["items"][-1]["sku"] == "hdmm3mp" and quote["paid"] == 27800
    cur.execute(
        "UPDATE sale_stock SET available=0 WHERE merchant='electronics' AND sku='hdmm3mp'"
    )
    assert assess(cur, "electronics", facts)["quote"]["items"][-1]["sku"] == "hdmm5m"
    cur.execute(
        "UPDATE sale_stock SET available=0 WHERE merchant='electronics' AND sku='hdmm5m'"
    )
    assert assess(cur, "electronics", facts)["blocked"]
    assert (
        sum(
            x
            for i in basket(
                {"st122hd4ku": 1, "hdmm3m": 2},
                {"st122hd4ku": 1, "hdmm3m": 2},
                "st122hd4ku",
            )["items"]
            for x in i["unit_paid"]
        )
        == 31700
    )
    db.rollback()
print("通过：余量、相同长度比价、库存缺货递补、货架无解、替代满减和多件分摊。")
