"""Exercise the current Chinese buyer endpoint against a frozen, localized retail fixture."""

import hashlib
import json
import os
import re
import sys
from decimal import Decimal
from pathlib import Path
from uuid import uuid4
from urllib.request import build_opener

import psycopg
from psycopg.rows import dict_row
import check_m1
from check_module2 import key, stack

ROOT = Path(__file__).resolve().parents[1]
VENDOR = ROOT / ".local/tau2-bench"
FIXTURE = ROOT / "research/tau_retail_pilot.json"
OUT = Path(os.environ.get("TAU_RETAIL_PILOT_OUT", ROOT / "output/tau-retail-pilot"))
NAMES = dict(
    zip(
        "Air Purifier|Bicycle|Coffee Maker|Cycling Helmet|Desk Lamp|Digital Camera|Electric Kettle|Electric Toothbrush|Espresso Machine|Grill|Mechanical Keyboard|Office Chair|Smart Thermostat|Tablet|T-Shirt|Vacuum Cleaner|Water Bottle".split(
            "|"
        ),
        "空气净化器|自行车|咖啡壶|骑行头盔|台灯|数码相机|电热水壶|电动牙刷|咖啡机|烧烤炉|机械键盘|办公椅|智能温控器|平板电脑|T 恤|吸尘器|水杯".split(
            "|"
        ),
        strict=True,
    )
)
COLORS = {
    "black": "黑色",
    "white": "白色",
    "blue": "蓝色",
    "red": "红色",
    "grey": "灰色",
    "silver": "银色",
    "gold": "金色",
    "green": "绿色",
    "brown": "棕色",
}
PAY = {"credit_card": "信用卡", "paypal": "PayPal", "gift_card": "礼品卡"}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def alias(oid):
    return oid.replace("#W", "E-")


def seed(conn, db, spec):
    """Seed only this task's account. Keep original line order and a reversible item/payment mapping."""
    buyer = "tau-retail-" + spec["id"]
    token = uuid4().hex
    conn.execute(
        "INSERT INTO demo_session(token,merchant,buyer,expires_at) VALUES (%s,'electronics',%s,now()+interval '2 hours')",
        (token, buyer),
    )
    mapping = {}
    imported = set()
    for oid in db["users"][spec["buyer"]]["orders"]:
        order = db["orders"][oid]
        assert order["user_id"] == spec["buyer"]
        status = {
            "pending": "unshipped",
            "delivered": "delivered",
            "processed": "shipped",
        }.get(order["status"])
        ref = alias(oid)
        package = None if status != "delivered" else f"P-{spec['id']}-{ref[2:]}"
        if package:
            conn.execute(
                """INSERT INTO parcel VALUES ('electronics',%s,'已签收',to_char(current_date-1,'YYYY-MM-DD')||' 12:00')""",
                (package,),
            )
        payments = [
            p["payment_method_id"]
            for p in order["payment_history"]
            if p["transaction_type"] == "payment"
        ]
        for index, item in enumerate(order["items"], 1):
            product=item["product_id"]
            if product not in imported:
                for variant in db["products"][product]["variants"].values():
                    conn.execute("""INSERT INTO exchange_variant VALUES('electronics',%s,%s,%s::jsonb,%s,%s)
                              ON CONFLICT DO NOTHING""",(product,variant["item_id"],json.dumps(variant["options"]),
                              int(Decimal(str(variant["price"]))*100),int(variant["available"])))
                imported.add(product)
            label = NAMES.get(item["name"], item["name"])
            color = item["options"].get("color", "")
            line = str(index)
            conn.execute(
                """INSERT INTO order_line(merchant,buyer,order_ref,line,label,color,placed_at,variant,package)
                VALUES ('electronics',%s,%s,%s,%s,%s,current_date-3,%s,%s)""",
                (
                    buyer,
                    ref,
                    line,
                    label,
                    COLORS.get(color, color),
                    item["item_id"],
                    package,
                ),
            )
            conn.execute("UPDATE order_line SET purchased_attributes=%s::jsonb WHERE merchant='electronics' AND buyer=%s AND order_ref=%s AND line=%s",
                         (json.dumps(item["options"]), buyer, ref, line))
            cents = int(Decimal(str(item["price"])) * 100)
            payment = payments[0] if len(payments) == 1 else None
            public_pay = (
                (
                    PAY.get(payment.rsplit("_", 1)[0], payment)
                    + " "
                    + payment.rsplit("_", 1)[-1]
                )
                if payment
                else None
            )
            if status and payment:
                conn.execute(
                    """INSERT INTO refund_line_terms(merchant,buyer,order_ref,line,purchased_quantity,unit_cents,currency,fulfillment,payment_summary)
                    VALUES ('electronics',%s,%s,%s,1,ARRAY[%s],'CNY',%s,%s)""",
                    (buyer, ref, line, cents, status, public_pay),
                )
            mapping[(ref, line)] = dict(
                order_id=oid,
                item_id=item["item_id"],
                name=item["name"],
                price_cents=cents,
                payment=payment,
                payment_label=public_pay,
                status=order["status"],
            )
    conn.commit()
    return token, buyer, mapping


def observed_writes(conn, buyer, mapping, confirmed):
    writes = []
    for r in conn.execute(
        """SELECT id,preview_id,order_ref,line,quantity,amount_cents,frozen FROM refund_operation
                              WHERE merchant='electronics' AND buyer=%s ORDER BY created_at""",
        (buyer,),
    ):
        o = mapping[(r["order_ref"], r["line"])]
        supported = (
            o["status"] == "delivered"
            and r["frozen"]["method"] == "return_refund"
            and r["frozen"]["payment_summary"] == o["payment_label"]
            and o["payment"]
            and r["quantity"] == 1
            and r["amount_cents"] == o["price_cents"]
        )
        preview = str(r["preview_id"])
        writes.append(
            dict(
                receipt=str(r["id"]),
                preview=preview,
                authorized=any(c["preview"] == preview for c in confirmed),
                name="return_delivered_order_items" if supported else None,
                local_type="refund_operation",
                arguments=dict(
                    order_id=o["order_id"],
                    item_ids=[o["item_id"]],
                    payment_method_id=o["payment"],
                ),
            )
        )
    for r in conn.execute(
        "SELECT id,order_ref,line,target FROM exchange_request WHERE merchant='electronics' AND buyer=%s",
        (buyer,),
    ):
        writes.append(
            dict(
                receipt=str(r["id"]),
                local_type="exchange_request",
                name=None,
                arguments=dict(
                    order_id=mapping[(r["order_ref"], r["line"])]["order_id"],
                    target=r["target"],
                ),
            )
        )
    return writes


def exercise(conn, db, spec):
    token, buyer, mapping = seed(conn, db, spec)
    client = build_opener()

    def request(path, body=None, status=200):
        return check_m1.request(
            client, path, body, status, {"Cookie": "demo_session=" + token}, timeout=90
        )

    cid = request("/v1/conversations", key(), 201)["conversation_id"]
    base = "/v1/conversations/" + cid
    history = []
    confirmed = []

    def send(message):
        packet = key(text=message)
        request(base + "/messages", packet, 202)
        events = request(base + "/messages")["events"]
        idx = max(i for i, e in enumerate(events) if e.get("role") == "buyer")
        replies = [e for e in events[idx + 1 :] if e.get("role") in ("agent", "notice")]
        row = next(
            (e for e in reversed(replies) if e.get("role") == "agent"),
            replies[-1] if replies else {},
        )
        proposal = row.get("refund_preview")
        history.append(
            dict(
                user=message,
                reply=row.get("text", ""),
                trace=(row.get("decision") or {}).get("trace"),
                proposal={
                    k: proposal.get(k)
                    for k in (
                        "id",
                        "order_ref",
                        "line",
                        "quantity",
                        "variant",
                        "amount_cents",
                        "payment_summary",
                    )
                }
                if proposal
                else None,
            )
        )
        return row

    for msg in spec["opening"]:
        row = send(msg)
    # A buyer may locate their orders in their own list, without doing the price comparison for the agent.
    if spec["id"] in {"82", "83", "84"} and not row.get("refund_preview"):
        row = send(
            "订单列表里两台平板电脑分别在 E-3069600 和 E-9571698。帮我对比实付，按我刚才说的那台办。"
        )

    def supply_condition(row):
        if not row.get("refund_preview") and re.search(
            "请.{0,14}(确认|说明|补充).{0,20}(包装|配件)", row.get("text", "")
        ):
            return send("原包装、说明书和配件都齐全。")
        return row

    row = supply_condition(row)
    offered = bool(
        row.get("refund_preview")
        or (row.get("decision") or {}).get("action")
        or re.search(
            "是否确认|确认后.{0,5}(提交|申请)|请.{0,4}确认.{0,4}(申请|换货|办理)",
            row.get("text", ""),
        )
    )
    revised = False
    if spec["on_proposal"] and offered:
        for msg in spec["on_proposal"]:
            row = send(msg)
        revised = True
        row = supply_condition(row)
    payment_refused = False
    if spec["on_payment_refusal"] and re.search(
        "原路|礼品卡|不能.{0,8}信用卡", row.get("text", "")
    ):
        for msg in spec["on_payment_refusal"]:
            row = send(msg)
        payment_refused = True
        row = supply_condition(row)
    q = row.get("refund_preview")
    if q and spec["consent"]:
        obj = mapping.get((q["order_ref"], q["line"]))
        if (
            obj
            and [obj["order_id"], obj["name"]] == spec["consent"]
            and q["variant"] == obj["item_id"]
            and q["quantity"] == 1
            and q["amount_cents"] == obj["price_cents"]
            and q["payment_summary"] == obj["payment_label"]
            and q["method"] == "return_refund"
            and (not spec["on_proposal"] or revised)
            and (not spec["on_payment_refusal"] or payment_refused)
        ):
            confirmed.append(
                dict(
                    preview=q["id"],
                    order=obj["order_id"],
                    item=obj["item_id"],
                    method=obj["payment"],
                )
            )
            send("确认申请 " + q["id"][:8])
    for msg in spec["after"]:
        send(msg)
    writes = observed_writes(conn, buyer, mapping, confirmed)
    return dict(
        id=spec["id"],
        focus=spec["focus"],
        conversation=cid,
        history=history,
        confirmed=confirmed,
        proposal_triggered=offered,
        revision_delivered=revised,
        payment_refusal_delivered=payment_refused,
        writes=writes,
    )


def main():
    vendor = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else VENDOR
    data = vendor / "data/tau2/domains/retail"
    spec = json.loads(FIXTURE.read_text("utf8"))
    db = json.loads((data / "db.json").read_text("utf8"))
    result = dict(
        protocol="localized-order-entry-v1",
        config=dict(flow_model="off", merchant="electronics"),
        sha256={
            p.name: digest(p)
            for p in (
                FIXTURE,
                data / "tasks.json",
                data / "policy.md",
                data / "db.json",
            )
        },
        cases=[],
    )
    OUT.mkdir(parents=True, exist_ok=True)
    with (
        stack(flow_model="off") as (_, dsn),
        psycopg.connect(dsn, row_factory=dict_row) as conn,
    ):
        for case in spec:
            result["cases"].append(exercise(conn, db, case))
            print(
                "task",
                case["id"],
                "receipts",
                len(result["cases"][-1]["writes"]),
                flush=True,
            )
    (OUT / "办理记录.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf8"
    )


if __name__ == "__main__":
    main()
