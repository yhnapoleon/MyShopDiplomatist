"""Replay timed carrier scans only in the disposable database created by start_journey_demo.py."""

import sys, os, re
from pathlib import Path
import psycopg
from psycopg.rows import dict_row

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
name = (root / os.getenv("JOURNEY_WORK",".local/journey") / "database-name").read_text().strip()
if not re.fullmatch(r"module2_http_[a-f0-9]{32}", name):
    raise RuntimeError("需要独立演示数据库")
dsn = psycopg.conninfo.make_conninfo(
    dbname=name,
    host="127.0.0.1",
    port=55439,
    user="postgres",
    password=(root / ".local/pg-password").read_text().strip(),
)
os.environ["SERVICE_DATABASE_URL"] = dsn
from service.storefront import Fulfil, fulfill

order, phase = sys.argv[1:]
actor = dict(merchant="electronics")
with psycopg.connect(dsn, row_factory=dict_row) as db:
    v = db.execute("select * from store_visit where order_ref=%s", (order,)).fetchone()
    if not v or not (v["shopping_brief"] or {}).get("solution"):
        raise ValueError("需要本轮的方案订单")
    if phase == "late":
        db.execute(
            "update store_visit set scenario='carrier_fixture' where order_ref=%s",
            (order,),
        )
        db.commit()
        shipped = fulfill(order, Fulfil(action="ship"), actor)
        pack = shipped["package"]
        if shipped["fulfillment"] != "shipped":
            raise ValueError("已签收")
        with db.cursor() as cur:
            cur.execute(
                "select observed_at from parcel_journey where merchant='electronics' and package=%s and step=1",
                (pack,),
            )
            if not cur.fetchone()["observed_at"]:
                fulfill(order, Fulfil(action="deliver"), actor)
            cur.execute(
                "update store_visit set created_at=now()-interval '22 hours' where order_ref=%s",
                (order,),
            )
            cur.execute(
                "update order_line set placed_at=localtimestamp-interval '22 hours' where order_ref=%s",
                (order,),
            )
            cur.execute(
                """update parcel_journey set observed_at=case step when 0 then localtimestamp-interval '20 hours' when 1 then localtimestamp-interval '11 hours' end,departed_at=case when step=0 then localtimestamp-interval '19 hours' end where merchant='electronics' and package=%s""",
                (pack,),
            )
            cur.execute(
                """update shipment_scan set scanned_at=to_char(localtimestamp-case when status like '%%揽收%%' then interval '20 hours' else interval '11 hours' end,'YYYY-MM-DD HH24:MI:SS') where merchant='electronics' and package=%s""",
                (pack,),
            )
            cur.execute(
                "update parcel set scanned_at=to_char(localtimestamp-interval '11 hours','YYYY-MM-DD HH24:MI:SS') where merchant='electronics' and package=%s",
                (pack,),
            )
    elif phase == "delivered":
        for _ in range(4):
            finished = fulfill(order, Fulfil(action="deliver"), actor)
            if finished["fulfillment"] == "delivered":
                break
        pack = finished["package"]
        db.execute(
            """update parcel_journey set departed_at=case step when 1 then localtimestamp-interval '1 hour 40 minutes' when 2 then localtimestamp-interval '35 minutes' else departed_at end, observed_at=case step when 2 then localtimestamp-interval '1 hour' else observed_at end where merchant='electronics' and package=%s""",
            (pack,),
        )
        db.execute(
            "update shipment_scan set scanned_at=to_char(localtimestamp-interval '1 hour','YYYY-MM-DD HH24:MI:SS') where merchant='electronics' and package=%s and status like '%%派送%%'",
            (pack,),
        )
        db.execute(
            "update store_visit set scenario='merchant_service' where order_ref=%s",
            (order,),
        )
    else:
        raise ValueError(phase)
