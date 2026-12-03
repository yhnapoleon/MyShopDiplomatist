"""Buyer home projections and account-scoped service commands."""

from typing import Literal
from urllib.parse import urlencode
from uuid import UUID

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field

from .db import transaction
from .home_strategy import rank
from .knowledge_api import Operator


class HomeChoice(BaseModel):
    action: Literal["standard", "adaptive", "pin", "hide", "reset"]
    card: str = Field(default="", max_length=160)


class Limit(BaseModel):
    cents: int = Field(ge=0, le=1000000)


def page(view, shop, **params):
    return "/?" + urlencode(dict(view=view, shop=shop, **params))


def cards(cur, actor):
    tenant = (actor["merchant"], actor["buyer"])
    shop = tenant[0]
    result = []

    def add(
        key, kind, title, detail, reason, label, href, features, time=None, meta=None
    ):
        result.append(
            dict(
                id=key,
                kind=kind,
                title=title,
                detail=detail,
                reason=reason,
                label=label,
                href=href,
                features=features,
                time=str(time or ""),
                meta=meta,
            )
        )

    add(
        "shop",
        "选购咨询",
        "问问购物顾问",
        "按预算、用途或规格挑选商品，也可以先了解售后条件。",
        "常用选购入口",
        "开始咨询",
        page("buyer", shop),
        ["shopping"],
    )
    cur.execute(
        """SELECT k.*,v.phase,v.owner,t.ref FROM care_commitment k JOIN case_view v ON v.id=k.case_id
        LEFT JOIN service_ticket t ON t.case_id=k.case_id WHERE k.merchant=%s AND k.buyer=%s
        AND v.phase<>'resolved' AND k.stage NOT IN ('已撤销','已办结')""",
        tenant,
    )
    for r in cur.fetchall():
        add(
            "care:" + str(r["case_id"]),
            "投诉跟进",
            r["parcel"]
            + " · "
            + ("待人工领取" if r["owner"] == "queue" else r["stage"]),
            r["result"] or "可预约客服再次核实承运商进展。",
            "这个包裹有未办结的委托",
            "查看跟进",
            page("buyer", shop, c=r["conversation_id"], case=r["case_id"]),
            ["complaint"],
            r["checked_at"] or r["due_at"],
            (
                ("等待专员接手 · " if r["owner"] == "queue" else "工单 ") + r["ref"]
                if r["ref"]
                else "Agent 客服"
            )
            + " · F-"
            + str(r["followup_id"]),
        )
    cur.execute(
        """SELECT w.*,o.order_ref FROM care_payment_watch w JOIN refund_operation o ON o.id=w.operation_id
        WHERE o.merchant=%s AND o.buyer=%s AND w.checked_at IS NULL""",
        tenant,
    )
    for r in cur.fetchall():
        add(
            "payment:" + str(r["operation_id"]),
            "退款跟进",
            "已预约核对原退款",
            "客服将在约定时间核对支付渠道回执。",
            "这笔退款已有回告安排",
            "查看退款事项",
            page("buyer", shop, c=r["conversation_id"]),
            ["complaint"],
            r["due_at"],
            r["order_ref"],
        )
    cur.execute(
        """SELECT t.ref,v.goal,v.phase,v.conversation_id,t.assigned_to FROM service_ticket t JOIN case_view v ON v.id=t.case_id
        JOIN conversation c ON c.id=v.conversation_id WHERE c.merchant=%s AND c.buyer=%s AND v.phase<>'resolved'
        AND NOT EXISTS(SELECT FROM care_commitment k WHERE k.case_id=v.id)""",
        tenant,
    )
    for r in cur.fetchall():
        add(
            "ticket:" + r["ref"],
            "人工跟进",
            r["goal"],
            "已由专员接手。" if r["assigned_to"] else "已登记，正在等待专员接手。",
            "这项服务尚未办结",
            "查看工单",
            page("buyer", shop, c=r["conversation_id"]),
            ["complaint"] if r["phase"] == "waiting_user" else [],
            meta=r["ref"],
        )
    cur.execute(
        """SELECT o.id,o.order_ref,o.frozen->>'label' AS label,o.updated_at,
            (e.received_at+interval '7 days') AS target,now()>=e.received_at+interval '6 days' AS soon
        FROM refund_operation o LEFT JOIN store_return_parcel r ON r.operation_id=o.id
        LEFT JOIN care_pickup b ON b.operation_id=o.id
        LEFT JOIN refund_provider_event e ON e.operation_id=o.id AND e.kind='awaiting_return'
        WHERE o.merchant=%s AND o.buyer=%s AND o.after_sale_status='awaiting_return' AND r.parcel IS NULL AND b.operation_id IS NULL""",
        tenant,
    )
    for r in cur.fetchall():
        target = (
            " · 建议 " + r["target"].strftime("%m月%d日") + " 前寄回"
            if r["target"]
            else ""
        )
        add(
            "return:" + str(r["id"]),
            "售后待办",
            "这件商品等你寄回",
            r["label"] + target,
            "商家已同意接收退件",
            "办理寄回",
            page("profile", shop) + "#refund-" + str(r["id"]),
            ["return_action"] + (["due_soon"] if r["soon"] else []),
            r["updated_at"],
            r["order_ref"],
        )
    cur.execute(
        "SELECT * FROM exchange_request WHERE merchant=%s AND buyer=%s AND status='待寄回'",
        tenant,
    )
    for r in cur.fetchall():
        add(
            "exchange:" + str(r["id"]),
            "换货待办",
            "寄回原件即可继续换货",
            "已为本单登记换货，寄出后填写单号。",
            "这项换货需要你操作",
            "登记退件",
            page("profile", shop) + "#exchange-" + str(r["id"]),
            ["return_action"],
            r["created_at"],
            r["order_ref"],
        )
    cur.execute(
        """SELECT DISTINCT x.order_ref,p.package,p.status,p.scanned_at,eta.arrival_at,eta.source,eta.arrival_at<localtimestamp AS eta_passed,
            (SELECT jsonb_agg(jsonb_build_object('name',j.city,'done',j.observed_at IS NOT NULL) ORDER BY j.step)
              FROM parcel_journey j WHERE j.merchant=p.merchant AND j.package=p.package) AS stops,
            EXISTS (SELECT FROM parcel_journey n JOIN parcel_journey prev ON prev.merchant=n.merchant AND prev.package=n.package AND prev.step=n.step-1
             WHERE n.merchant=p.merchant AND n.package=p.package AND n.observed_at IS NULL AND prev.observed_at IS NOT NULL
             AND localtimestamp>prev.observed_at+interval '1 hour'*n.sla_hours) AS late,
            EXISTS (SELECT FROM service_followup f WHERE f.merchant=x.merchant AND f.buyer=x.buyer AND f.parcel=p.package AND f.status='待处理' AND f.kind='急件标记') AS urgent
        FROM shipment_component x JOIN parcel p USING(merchant,package)
        LEFT JOIN shipment_delivery_time eta ON eta.merchant=p.merchant AND eta.package=p.package AND eta.kind='estimated'
        WHERE x.merchant=%s AND x.buyer=%s AND p.status NOT LIKE '%%签收%%'""",
        tenant,
    )
    for r in cur.fetchall():
        parcel = r["package"]
        detail = "最近扫描 " + r["scanned_at"]
        if r["arrival_at"]:
            detail += (
                "。"
                + r["source"]
                + "预计 "
                + r["arrival_at"].strftime("%m月%d日 %H:%M")
                + (
                    " 送达，原预计时间已过，等待承运商更新。"
                    if r["eta_passed"]
                    else " 送达。"
                )
            )
        add(
            "parcel:" + parcel,
            "在途包裹",
            r["status"],
            detail,
            "已标记急用"
            if r["urgent"]
            else "当前路段已超过约定时长"
            if r["late"]
            else "本单仍在运输中",
            "问这个包裹",
            page("buyer", shop, order=r["order_ref"], parcel=parcel),
            ["shipping"] + (["exception"] if r["late"] or r["urgent"] else []),
            r["scanned_at"],
            r["order_ref"] + " / " + parcel,
        )
        result[-1]["stops"] = r["stops"] or []
    cur.execute(
        """SELECT l.order_ref,l.line,l.label,l.placed_at FROM order_line l JOIN refund_line_terms t USING(merchant,buyer,order_ref,line)
        WHERE l.merchant=%s AND l.buyer=%s AND t.fulfillment='unshipped' AND t.purchased_quantity>(
          SELECT count(*) FROM refund_unit_claim u WHERE (u.merchant,u.buyer,u.order_ref,u.line)=(l.merchant,l.buyer,l.order_ref,l.line))""",
        tenant,
    )
    for r in cur.fetchall():
        add(
            "dispatch:" + r["order_ref"] + ":" + r["line"],
            "等待发货",
            r["label"],
            "仓库尚未交给承运商，可以查询发货安排。",
            "本单正在等仓库出库",
            "问发货安排",
            page("buyer", shop, order=r["order_ref"]),
            ["dispatch"],
            r["placed_at"],
            r["order_ref"],
        )
    return result


def register(app, identity):
    @app.get("/v1/buyer/home")
    def home(actor=Depends(identity)):
        tenant = (actor["merchant"], actor["buyer"])
        with transaction() as cur:
            cur.execute(
                """SELECT standard,pinned
                FROM care_home_preference WHERE merchant=%s AND buyer=%s""",
                tenant,
            )
            pref = cur.fetchone() or {}
            cur.execute(
                "SELECT card FROM care_home_snooze WHERE merchant=%s AND buyer=%s AND until_at>now()",
                tenant,
            )
            pref["hidden"] = [r["card"] for r in cur.fetchall()]
            data = cards(cur, actor)
            # A recent package-specific question may break a tie between normal in-transit orders.
            cur.execute(
                """SELECT e.payload->'decision'->'routes' AS routes FROM conversation_event e JOIN conversation c
                ON c.id=e.conversation_id JOIN turn t ON t.conversation_id=c.id AND t.input_seq=e.seq-1
                WHERE c.merchant=%s AND c.buyer=%s AND jsonb_array_length(COALESCE(e.payload->'decision'->'routes','[]'))=1
                AND t.accepted_at>now()-interval '1 day' ORDER BY t.accepted_at DESC LIMIT 1""",
                tenant,
            )
            last = cur.fetchone()
            if last:
                for card in data:
                    if card["id"] == "parcel:" + last["routes"][0]["parcel"]:
                        card["features"].append("recent")
            return dict(
                cards=rank(data, pref),
                preferences=pref,
                version="标准" if pref.get("standard") else "S2",
            )

    @app.post("/v1/buyer/home/preferences")
    def preferences(body: HomeChoice, actor=Depends(identity)):
        tenant = (actor["merchant"], actor["buyer"])
        with transaction() as cur:
            if body.action in ("pin", "hide") and body.card not in {
                c["id"] for c in cards(cur, actor) if c["id"] != "shop"
            }:
                raise HTTPException(409, "该事项已更新。")
            cur.execute(
                "INSERT INTO care_home_preference(merchant,buyer) VALUES(%s,%s) ON CONFLICT DO NOTHING",
                tenant,
            )
            if body.action == "hide":
                cur.execute(
                    """INSERT INTO care_home_snooze VALUES(%s,%s,%s,now()+interval '1 day') ON CONFLICT(merchant,buyer,card)
                    DO UPDATE SET until_at=excluded.until_at""",
                    tenant + (body.card,),
                )
                return {"ok": True}
            if body.action == "reset":
                cur.execute(
                    "DELETE FROM care_home_snooze WHERE merchant=%s AND buyer=%s",
                    tenant,
                )
            updates = {
                "pin": ("pinned=%s", (body.card,)),
                "standard": ("standard=true", ()),
                "adaptive": ("standard=false", ()),
                "reset": ("standard=false,pinned=NULL", ()),
            }
            clause, args = updates[body.action]
            cur.execute(
                "UPDATE care_home_preference SET "
                + clause
                + " WHERE merchant=%s AND buyer=%s",
                args + tenant,
            )
        return {"ok": True}

    @app.get("/v1/buyer/freight")
    def freight(actor=Depends(identity)):
        with transaction() as cur:
            cur.execute(
                """SELECT id,order_ref,parcel,amount,paid_at FROM freight_payment WHERE merchant=%s AND buyer=%s ORDER BY requested_at DESC""",
                (actor["merchant"], actor["buyer"]),
            )
            return cur.fetchall()

    @app.get("/v1/merchant/fast-policy")
    def policy(actor: Operator):
        with transaction() as cur:
            cur.execute(
                "SELECT * FROM care_fast_policy WHERE merchant=%s", (actor["merchant"],)
            )
            return cur.fetchone()

    @app.post("/v1/merchant/fast-policy")
    def configure(body: Limit, actor: Operator):
        if actor["operator"] != "demo-admin":
            raise HTTPException(403, "只有店铺管理员可调整垫付上限。")
        with transaction() as cur:
            cur.execute(
                """UPDATE care_fast_policy SET max_cents=%s,version=version+1 WHERE merchant=%s AND max_cents<>%s""",
                (body.cents, actor["merchant"], body.cents),
            )
        return {"ok": True}

    @app.post("/v1/buyer/refunds/{ref}/pickup")
    def pickup(ref: UUID, actor=Depends(identity)):
        with transaction() as cur:
            cur.execute(
                """SELECT o.*,p.max_cents,p.version FROM refund_operation o JOIN care_fast_policy p USING(merchant)
                WHERE o.id=%s AND o.merchant=%s AND o.buyer=%s FOR UPDATE OF o""",
                (str(ref), actor["merchant"], actor["buyer"]),
            )
            op = cur.fetchone()
            if not op:
                raise HTTPException(404, "找不到这笔退款。")
            cur.execute(
                "SELECT parcel FROM care_pickup WHERE operation_id=%s", (str(ref),)
            )
            booked = cur.fetchone()
            if booked:
                return booked
            cur.execute(
                "SELECT 1 FROM store_return_parcel WHERE operation_id=%s", (str(ref),)
            )
            if (
                cur.fetchone()
                or op["status"] != "accepted"
                or op["after_sale_status"] != "awaiting_return"
                or op["frozen"]["method"] != "return_refund"
            ):
                raise HTTPException(409, "当前没有可预约的退件。")
            cur.execute(
                """INSERT INTO care_pickup(operation_id,parcel,max_cents,policy_version) VALUES(%s,%s,%s,%s) RETURNING parcel""",
                (str(ref), "RT-" + ref.hex.upper(), op["max_cents"], op["version"]),
            )
            return cur.fetchone()
