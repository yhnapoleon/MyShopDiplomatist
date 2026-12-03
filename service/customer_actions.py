"""Server-calculated offers that may be authorized only after a separate buyer turn."""

from datetime import datetime, timezone
from uuid import uuid4
from typing import Literal
from fastapi import HTTPException
from pydantic import Field
from . import aftercare, buyer_care, freight, gateway, refunds, shopping_tasks
from .advisor_catalog import PRODUCTS
from .parcel_advisor import followup


class Exchange(gateway.Line):
    option: str
    conditions: gateway.BuyerConditions


class Amend(gateway.Order):
    option: str


class Parcel(gateway.Shipment):
    package: str


class Watch(Parcel):
    due_at: str = Field(description="含北京时间偏移的 ISO 8601 日期时间")


class Batch(gateway.Arguments):
    items: list[gateway.Preview] = Field(min_length=2, max_length=20)


class Decide(gateway.Arguments):
    decision: Literal["confirm", "cancel"]


class CancelWatch(gateway.Arguments):
    pass


TOOLS = {
    "prepare_exchange": (
        Exchange,
        "核对原购与目标变体、库存和差价，生成一件商品换货方案。",
        "preview_refund",
    ),
    "prepare_amendment": (
        Amend,
        "核对发货前修改本单同款规格的可行性及影响。",
        "get_order",
    ),
    "prepare_parcel_watch": (
        Watch,
        "按买家指定时间和具体包裹准备授权，到期无进展才转专员。",
        "get_shipment",
    ),
    "cancel_parcel_watch": (
        CancelWatch,
        "撤销本事项正在跟进的物流复查。",
        "get_shipment",
    ),
    "prepare_freight": (
        Parcel,
        "核对该运单送达承诺、实付运费和赔付条件，符合时展示可确认的退运费方案。",
        "get_shipment",
    ),
    "prepare_refund_group": (
        Batch,
        "逐行试算一份多商品退款清单，整体确认后原子受理，排除项不得列入。请先切到 refund 事项。",
        "preview_refund",
    ),
    "decide_offer": (
        Decide,
        "确认或撤销已展示的换货、仓储、复查、运费或整组退货方案。只用于当前事项。",
        None,
    ),
}


def quote_group(cur, conv, case, a):
    if case.kind != "refund":
        raise HTTPException(409, "请先选 refund 事项")
    ids = [(i.order_ref, i.line) for i in a.items]
    if len(set(ids)) != len(ids):
        raise HTTPException(422, "请合并同一行的数量")
    quotes = []
    for i in a.items:
        if not i.conditions:
            raise HTTPException(422, "需要逐行核对退件状态")
        facts = gateway.buyer_conditions(cur, conv, i.conditions)
        decision = aftercare.assess(
            cur,
            conv,
            i.order_ref,
            i.line,
            i.reason,
            case.release,
            applying=True,
            conditions=facts,
        )
        if decision["result"] not in ("direct", "return"):
            raise HTTPException(409, f"{i.order_ref}/{i.line}：{decision['summary']}")
        terms, available = refunds._line(cur, conv, i.order_ref, i.line)
        q = refunds._quote(terms, available, i.quantity, i.reason, i.method)
        quotes.append(
            {
                k: q[k]
                for k in (
                    "order_ref",
                    "line",
                    "label",
                    "quantity",
                    "amount_cents",
                    "payment_summary",
                    "method",
                    "terms_version",
                    "unit_numbers",
                )
            }
        )
    return dict(items=quotes, total_cents=sum(q["amount_cents"] for q in quotes))


def variants(cur, conv, order, line):
    cur.execute(
        """SELECT dest.variant,dest.attributes,dest.price_cents,dest.available,src.variant AS original,src.product
                FROM order_line l JOIN exchange_variant src ON src.merchant=l.merchant AND src.variant=l.variant
                JOIN exchange_variant dest ON (dest.merchant,dest.product)=(src.merchant,src.product)
                WHERE l.merchant=%s AND l.buyer=%s AND l.order_ref=%s AND l.line=%s ORDER BY dest.variant""",
        (conv["merchant"], conv["buyer"], order, line),
    )
    return cur.fetchall()


def exchange_choices(cur, conv, order, line):
    rows = variants(cur, conv, order, line)
    if rows:
        return rows
    cur.execute("""SELECT v.product,v.option FROM order_line l JOIN store_visit v USING(order_ref)
                   JOIN conversation c ON c.id=v.conversation_id AND (c.merchant,c.buyer)=(l.merchant,l.buyer)
                   WHERE l.merchant=%s AND l.buyer=%s AND l.order_ref=%s AND l.line=%s AND l.line='1' AND l.variant IS DISTINCT FROM 'configured-display-kit'""",
                (conv["merchant"], conv["buyer"], order, line))
    visit = cur.fetchone()
    if not visit or not (item := PRODUCTS.get(visit["product"])) or item["shop"] != conv["merchant"]:
        return []
    cur.execute("""SELECT option,available FROM sale_stock WHERE merchant=%s AND sku=%s
                   AND option=ANY(%s) ORDER BY option""", (conv["merchant"], visit["product"], item["options"]))
    return [dict(variant=row["option"], attributes={"规格":row["option"],
                 "颜色":item.get("option_colors", {}).get(row["option"], item["color"])},
                 price_cents=item["cents"], available=row["available"], original=visit["option"],
                 product=visit["product"]) for row in cur.fetchall()]


def prepare(cur, conv, case, name, a):
    if name == "prepare_refund_group":
        return quote_group(cur, conv, case, a)
    if name == "prepare_amendment":
        memo = {"order": a.order_ref}
        _, card, _ = shopping_tasks.amendment(cur, conv, a.option, memo, False)
        if memo.get("offer") != a.option:
            raise HTTPException(409, card["checks"][-1]["outcome"])
        return dict(
            order=a.order_ref,
            original=memo["original"],
            offer=a.option,
            price_difference_cents=0,
        )
    if name == "prepare_exchange":
        facts = gateway.buyer_conditions(cur, conv, a.conditions)
        facts["target"] = a.option
        alternatives = variants(cur, conv, a.order_ref, a.line)
        decision = aftercare.assess(
            cur,
            conv,
            a.order_ref,
            a.line,
            facts.get("reason") or "换货",
            case.release,
            not alternatives,
            conditions=facts,
        )
        if decision["result"] != "return":
            raise HTTPException(409, decision["summary"])
        terms, available = refunds._line(cur, conv, a.order_ref, a.line)
        if alternatives:
            chosen = next(
                (
                    v
                    for v in alternatives
                    if v["variant"] == a.option and v["original"] != a.option
                ),
                None,
            )
            if not chosen or not available:
                raise HTTPException(409, "请选择同款可换规格，并核对原件剩余数量。")
            cur.execute(
                "SELECT available,price_cents FROM exchange_variant WHERE merchant=%s AND variant=%s FOR UPDATE",
                (conv["merchant"], a.option),
            )
            current = cur.fetchone()
            if current["available"] < 1:
                raise HTTPException(409, "目标变体已无货")
            original_paid = terms["unit_cents"][available[0] - 1]
            return dict(
                order=a.order_ref,
                line=a.line,
                sku=chosen["product"],
                original=chosen["original"],
                offer=a.option,
                attributes=chosen["attributes"],
                unit=available[0],
                unit_paid_cents=original_paid,
                target_cents=current["price_cents"],
                price_difference_cents=current["price_cents"] - original_paid,
                payment_summary=terms["payment_summary"],
            )
        cur.execute(
            "SELECT variant FROM order_line WHERE merchant=%s AND buyer=%s AND order_ref=%s AND line=%s",
            (conv["merchant"], conv["buyer"], a.order_ref, a.line),
        )
        variant = cur.fetchone()["variant"]
        sku = next((s for s,item in PRODUCTS.items() if item["shop"] == conv["merchant"]
                    and variant.startswith(s + "-")), None)
        if not sku or a.option not in PRODUCTS[sku]["options"] or variant == sku + "-" + a.option:
            raise HTTPException(409, "请选择原款其他在售规格。")
        cur.execute(
            "SELECT available FROM sale_stock WHERE merchant=%s AND sku=%s AND option=%s FOR UPDATE",
            (conv["merchant"], sku, a.option),
        )
        stock = cur.fetchone()
        if not available or not stock or stock["available"] < 1:
            raise HTTPException(409, "没有可占用的原件或目标库存")
        return dict(
            order=a.order_ref,
            line=a.line,
            sku=sku,
            original=variant,
            offer=a.option,
            unit=available[0],
            price_difference_cents=0,
        )
    pack = next(
        (
            p
            for p in buyer_care.packages(cur, conv, a.order_ref)
            if p["package"] == a.package
        ),
        None,
    )
    cur.execute(
        """SELECT 1 FROM shipment_component WHERE merchant=%s AND buyer=%s AND order_ref=%s AND line=%s AND package=%s""",
        (conv["merchant"], conv["buyer"], a.order_ref, a.line, a.package),
    )
    if not pack or not cur.fetchone():
        raise HTTPException(404, "商品与包裹不匹配")
    if name == "prepare_freight":
        info = freight.evaluate(cur, conv, case, pack, a.order_ref, False)
        if not info or not info["available"]:
            raise HTTPException(409, info or "没有该运单的运费赔付依据")
        return dict(package=a.package, order=a.order_ref, terms=info)
    due = datetime.fromisoformat(a.due_at)
    if due.utcoffset() is None or due <= datetime.now(timezone.utc):
        raise HTTPException(422, "请明确未来的复查时间与时区")
    return dict(
        package=a.package,
        order=a.order_ref,
        baseline=buyer_care.stamp(pack),
        due_at=due.isoformat(),
        condition="无新扫描时交履约专员",
    )


def execute(cur, conv, case, offer):
    name = offer["tool"]
    args = TOOLS[name][0].model_validate(offer["arguments"])
    details = prepare(cur, conv, case, name, args)
    if details != offer["details"]:
        raise HTTPException(409, "业务数据已变化，重新展示方案后才能办理")
    if name == "prepare_amendment":
        _, card, _ = shopping_tasks.amendment(cur, conv, "", dict(details), True)
        return dict(order=details["order"], result=card["checks"][-1])
    if name == "prepare_exchange":
        cur.execute(
            """INSERT INTO exchange_request(id,merchant,buyer,order_ref,line,target,case_id,unit_no)
                    VALUES(%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING id""",
            (
                uuid4(),
                conv["merchant"],
                conv["buyer"],
                args.order_ref,
                args.line,
                args.option,
                case.id,
                details["unit"],
            ),
        )
        rec = cur.fetchone()
        if not rec:
            raise HTTPException(409, "此商品已有换货申请")
        if "attributes" in details:
            cur.execute(
                "UPDATE exchange_variant SET available=available-1 WHERE merchant=%s AND variant=%s",
                (conv["merchant"], args.option),
            )
            cur.execute(
                "UPDATE exchange_request SET price_difference_cents=%s,payment_summary=%s WHERE id=%s",
                (
                    details["price_difference_cents"],
                    details["payment_summary"],
                    rec["id"],
                ),
            )
        else:
            cur.execute(
                "UPDATE sale_stock SET available=available-1 WHERE merchant=%s AND sku=%s AND option=%s",
                (conv["merchant"], details["sku"], args.option),
            )
        return dict(
            exchange_id=str(rec["id"]),
            target=args.option,
            difference_cents=details["price_difference_cents"],
            status="已登记换货申请，待退件",
        )
    if name == "prepare_refund_group":
        records = []
        for i in args.items:
            q = refunds.preview(
                cur,
                conv,
                {"id": case.id, "version": case.revision},
                **i.model_dump(exclude={"conditions"}),
                conditions=i.conditions.model_dump(),
            )
            records.append(
                refunds.decide(
                    cur, conv, {"id": case.id}, q["id"], "confirm", case.revision
                )
            )
        return dict(operations=records, total_cents=details["total_cents"])
    pack = next(
        p
        for p in buyer_care.packages(cur, conv, args.order_ref)
        if p["package"] == args.package
    )
    if name == "prepare_freight":
        return freight.evaluate(cur, conv, case, pack, args.order_ref, True)
    cur.execute(
        """SELECT case_id FROM care_commitment WHERE (merchant,buyer,order_ref,parcel)=(%s,%s,%s,%s)
                AND stage IN ('待确认','跟进中','待反馈')""",
        (conv["merchant"], conv["buyer"], args.order_ref, args.package),
    )
    if cur.fetchone():
        raise HTTPException(409, "该包裹已有有效委托，请前往原事项")
    job = followup(
        cur, conv, args.order_ref, args.package, "履约跟进", "买家授权到期复查"
    )
    cur.execute(
        """INSERT INTO care_commitment(case_id,conversation_id,merchant,buyer,order_ref,parcel,followup_id,baseline,stage,due_at)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,'跟进中',%s)""",
        (
            case.id,
            conv["id"],
            conv["merchant"],
            conv["buyer"],
            args.order_ref,
            args.package,
            job["id"],
            details["baseline"],
            details["due_at"],
        ),
    )
    return dict(followup_id=job["id"], stage="跟进中", due_at=details["due_at"])
