"""Refund only the separately paid delivery fee authorized by the order-time promise."""

from uuid import uuid4
from fastapi import HTTPException
from .advisor_catalog import check
from .turns import publish


def evaluate(cur, conv, case, package, order, request):
    key = conv["merchant"], conv["buyer"], order, package["package"]
    cur.execute(
        """SELECT *,localtimestamp AS checked FROM order_freight_terms WHERE merchant=%s AND buyer=%s
                AND order_ref=%s AND parcel=%s FOR UPDATE""",
        key,
    )
    terms = cur.fetchone()
    if not terms:
        if request:
            raise HTTPException(409, "这笔运单没有可核对的退运费承诺。")
        return
    signed = "签收" in package["status"]
    from datetime import datetime

    effective = (
        datetime.fromisoformat(package["scanned_at"]) if signed else terms["checked"]
    )
    late = effective > terms["promised_at"]
    cur.execute(
        "SELECT * FROM freight_payment WHERE merchant=%s AND buyer=%s AND order_ref=%s AND parcel=%s",
        key,
    )
    rec = cur.fetchone()
    if request and not late:
        raise HTTPException(409, "当前记录不符合运费退回条件。")
    if request and not rec:
        cur.execute(
            """INSERT INTO freight_payment(id,case_id,merchant,buyer,order_ref,parcel,amount) VALUES(%s,%s,%s,%s,%s,%s,%s)
                       RETURNING *""",
            (uuid4(), case.id, *key, terms["paid_freight"]),
        )
        rec = cur.fetchone()
    amount = f"¥{terms['paid_freight'] / 100:.2f}"
    outcome = (
        ("支付已完成" if rec["paid_at"] else "原路退运费已受理")
        if rec
        else ("可退本单实付运费 " + amount if late else "未超承诺时间")
    )
    return dict(
        available=late and not rec,
        receipt=outcome + " · " + str(rec["id"]) if rec else None,
        check=check(
            "订单送达承诺",
            terms["clause"],
            "超过下单时约定的送达时间，买家可申请退一次本包裹实付运费。",
            f"承诺 {terms['promised_at']:%m-%d %H:%M} · 实付运费 {amount}",
            outcome,
        ),
    )


def settle(store):
    with store.write() as cur:
        cur.execute("""SELECT p.id,v.conversation_id FROM freight_payment p JOIN case_view v ON v.id=p.case_id
            WHERE p.paid_at IS NULL AND p.requested_at<now()-interval '3 seconds' LIMIT 50""")
        pending = cur.fetchall()
    for p in pending:
        with store.write() as cur:
            cur.execute(
                "SELECT id FROM conversation WHERE id=%s FOR UPDATE",
                (p["conversation_id"],),
            )
            cur.execute(
                "UPDATE freight_payment SET paid_at=now() WHERE id=%s AND paid_at IS NULL RETURNING *",
                (p["id"],),
            )
            paid = cur.fetchone()
            if paid:
                publish(
                    cur,
                    p["conversation_id"],
                    dict(
                        role="notice",
                        case_id=str(paid["case_id"]),
                        text=f"{paid['order_ref']} 运费 ¥{paid['amount'] / 100:.2f} 已原路退回。支付回执 {paid['id']}。",
                    ),
                )
