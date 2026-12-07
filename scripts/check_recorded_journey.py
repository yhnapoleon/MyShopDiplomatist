"""Verify the recorded order and exercise counterfactual return checks without changing its data."""

import json
import os
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import psycopg
from psycopg.rows import dict_row

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from service.return_inspection import Facts, entry, items, evaluate
from service.refunds import refund_options
from service.wiring_prices import promotion

folder = ROOT / os.getenv("JOURNEY_WORK", ".local/journey")
st = json.loads((folder / "transaction.json").read_text("utf8"))
name = (folder / "database-name").read_text().strip()
assert re.fullmatch("module2_http_[0-9a-f]{32}", name)
with (
    psycopg.connect(
        dbname=name,
        host="127.0.0.1",
        port=55439,
        user="postgres",
        password=(ROOT / ".local/pg-password").read_text().strip(),
        row_factory=dict_row,
    ) as db,
    db.cursor() as cur,
):
    cur.execute("SELECT * FROM conversation WHERE id=%s", (st["cid"],))
    conv = cur.fetchone()
    v = entry(cur, conv["id"])
    q = v["shopping_brief"]["solution"]
    assert v["shopping_brief"]["equipment"]["band_b"] == "2 至 2.5 米"
    assert q["paid"] == 27800 and q["upgrade"]["accepted"]
    rows = items(cur, conv, v["order_ref"])
    assert (
        len(rows) == 2
        and refund_options(cur, conv, v["order_ref"], "1")["available_quantity"] == 0
    )
    assert refund_options(cur, conv, v["order_ref"], "2")["unit_amount_cents"] == 7131
    cur.execute(
        "SELECT ref,evidence,case_id FROM service_ticket WHERE ref=%s", (st["ticket"],)
    )
    t = cur.fetchone()
    assert t["evidence"]["complaint_target"]["line"] == "2"
    assert {c["step"] for c in t["evidence"]["return_checks"]} == {
        "purchase",
        "consultation",
        "policy",
        "settlement",
    }
    cur.execute(
        "SELECT digest,label FROM care_attachment WHERE case_id=%s", (t["case_id"],)
    )
    files = cur.fetchall()
    assert (
        len(files) == 1
        and files[0]["digest"] == t["evidence"]["attachments"][0]["digest"]
    )
    cur.execute("SELECT release_id FROM case_view WHERE id=%s", (t["case_id"],))
    case = SimpleNamespace(release=cur.fetchone()["release_id"])

    def policy(f, step="policy"):
        return evaluate(cur, conv, case, v, rows[1], f, step)

    f = Facts(line="2", condition="complete")
    assert policy(f)["eligible"]
    assert not policy(Facts(line="2", condition="damage"))["eligible"]
    settlement = policy(f, "settlement")
    assert settlement["amount"] == 7131 and any(
        "¥0.00" in x for x in settlement["details"]
    )
    cur.execute(
        """UPDATE shipment_scan SET scanned_at=to_char(localtimestamp-interval '8 days','YYYY-MM-DD HH24:MI:SS') WHERE merchant=%s AND package=%s AND status LIKE '%%签收%%'""",
        (conv["merchant"], st["package"]),
    )
    assert not policy(f)["eligible"]
    v["shopping_brief"]["equipment"]["mode"] = "extend"
    advice = evaluate(cur, conv, case, v, rows[0], Facts(line="1"), "consultation")
    assert "推荐存在冲突" in advice["conclusion"]
    assert promotion({"usbc-msth2": 1, "hdmm3m": 1}, 55800, "electronics")[2] == 5000
    db.rollback()
print(
    "通过：同单分项实付、购前冲突分支、超期与损伤、已退占用、保留件结算及照片随单交接。"
)
