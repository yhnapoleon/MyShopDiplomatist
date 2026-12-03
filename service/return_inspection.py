"""Buyer-visible return checks. Read the purchased line, consultation and carrier evidence at request time."""

from uuid import UUID
from typing import Literal
from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field
from . import aftercare, refunds, tickets
from .wiring_prices import COUNTER_RETURNS
from .turns import owned, publish
from .case_store import ServiceCase, load_case

LAW = "https://www.samr.gov.cn/zw/zfxxgk/fdzdgknr/fgs/art/2023/art_26ca8fe29e184edd899fa0a7a060d935.html"
STEPS = ["purchase", "consultation", "policy", "settlement"]


class Start(BaseModel):
    line: str | None = None


class Facts(BaseModel):
    line: str
    intent: Literal["different", "same", "changed", "unspecified"] = "unspecified"
    condition: Literal["unknown", "complete", "damage", "missing"] = "unknown"
    note: str = Field("", max_length=500)


class Act(Facts):
    action: Literal["preview", "handoff"]


def entry(cur, cid):
    cur.execute(
        "SELECT order_ref,shopping_brief FROM store_visit WHERE conversation_id=%s",
        (cid,),
    )
    v = cur.fetchone()
    if not v or not (v["shopping_brief"] or {}).get("solution", {}).get("offer"):
        raise HTTPException(409, "请选择按件结算的布线订单")
    return v


def items(cur, conv, order):
    cur.execute(
        """SELECT l.line,l.label,l.variant,l.package,l.purchased_attributes,t.fulfillment,t.purchased_quantity
        FROM order_line l JOIN refund_line_terms t USING(merchant,buyer,order_ref,line)
        WHERE (merchant,buyer,order_ref)=(%s,%s,%s) ORDER BY line""",
        (conv["merchant"], conv["buyer"], order),
    )
    return cur.fetchall()


def start(cur, conv, case, line, text):
    v = entry(cur, conv["id"])
    rows = items(cur, conv, v["order_ref"])
    import re

    if not line:
        tokens = [
            (r, k)
            for r in rows
            for k in ("分配器", "显示线", "高速线", "适配器")
            if k in r["label"] and k in text
        ]
        hits = {r["line"] for r, k in tokens}
        if not hits and re.search(r"这根线|那根线|线的插头", text):
            hits = {
                r["line"]
                for r in rows
                if r["variant"] in ("hdmm3m", "hdmm3mp", "hdmicable", "hdmm5m")
            }
        if len(hits) == 1:
            line = hits.pop()
    intent = (
        "different"
        if re.search(r"不同内容|价目表.*收银|收银.*价目表", text)
        else "unspecified"
    )
    condition = "damage" if re.search(r"压歪|歪的|凹痕|压弯|开裂", text) else "unknown"
    return dict(
        intent=intent,
        condition=condition,
        statement=text,
        order=v["order_ref"],
        lines=[dict(line=x["line"], label=x["label"]) for x in rows],
        selected=next((x["line"] for x in rows if x["line"] == line), None),
        steps=STEPS,
    )


def evaluate(cur, conv, case, v, x, f, step):
    order = v["order_ref"]
    brief = v["shopping_brief"]
    q = brief["solution"]
    pricing = x["purchased_attributes"]["line_pricing"]

    def result(title, conclusion, *details, **extra):
        return dict(
            step=step,
            title=title,
            conclusion=conclusion,
            details=list(details),
            **extra,
        )

    if step == "purchase":
        return result(
            "定位订单商品",
            x["label"],
            f"订单 {order} · 第 {x['line']} 行 · 购买 {x['purchased_quantity']} 件",
            f"包裹 {x['package'] or '尚未发货'}",
        )
    if step == "consultation":
        cur.execute(
            """SELECT seq,payload->>'text' AS text FROM conversation_event WHERE conversation_id=%s AND seq<=%s AND payload->>'role'='buyer' ORDER BY seq""",
            (conv["id"], brief["checkout_seq"]),
        )
        history = cur.fetchall()
        quotes = [
            r
            for r in history
            if any(
                k in (r["text"] or "")
                for k in (
                    "画面",
                    "收银",
                    "价目表",
                    "镜像",
                    "扩展",
                    "不同",
                    "双屏",
                    "另一块屏",
                    "分屏",
                )
            )
        ]
        supplied = brief["equipment"].get("mode")
        mirror = any(i["sku"] == "st122hd4ku" for i in q["items"])
        recorded_conflict = any(
            any(
                t in r["text"]
                for t in (
                    "分别显示不同",
                    "两边做不同",
                    "里面收银",
                    "里面还要收银",
                    "各看各的",
                )
            )
            for r in quotes
        )
        if mirror and supplied == "extend":
            conclusion = (
                "购前记录出现独立显示诉求，镜像分配器无法满足；推荐存在冲突，需要复核。"
            )
        elif mirror and recorded_conflict:
            conclusion = "原话中出现过独立显示需求，后来确认的却是镜像，两份信息有出入。保留先后记录，由专席核实更正经过。"
        elif f.intent == "different" and mirror:
            conclusion = "下单时确认了相同画面，推荐与该项相符。买家现说明需要独立画面，两次陈述不同；可继续无理由退货或提交原话复核。"
        else:
            conclusion = "购前确认记录与成交方案已匹配。新用途或实物问题另行核对。"
        return result(
            "回看当时怎么选的",
            conclusion,
            *[f"第 {r['seq']} 条 · 买家：{r['text']}" for r in quotes[-5:]],
            "成交时的接法：" + q["connection"],
        )
    if step == "policy":
        pol = aftercare.public_policy(cur, conv["merchant"], case.release)
        cur.execute(
            """SELECT scanned_at AS at, current_date - scanned_at::date AS days FROM shipment_scan WHERE merchant=%s AND package=%s AND status LIKE '%%签收%%' ORDER BY scanned_at LIMIT 1""",
            (conv["merchant"], x["package"]),
        )
        scan = cur.fetchone()
        days = scan["days"] if scan else None
        timed = days is not None and 0 <= days <= 7
        status = (
            "可申请七日无理由，寄回后验收"
            if timed and pol and f.condition == "complete"
            else (
                "买家报告损伤或缺件，需核对实物与交付材料"
                if f.condition in ("damage", "missing")
                else "窗口内，待确认商品状态"
                if timed and pol
                else "需复核签收时间或适用条款"
            )
        )
        return result(
            "核验签收、时限与商品状态",
            status,
            ("签收 " + str(scan["at"]) + f" · 距签收 {days} 天（次日起计七日）")
            if scan
            else "尚无签收回执",
            (
                "店铺条款："
                + pol["title"]
                + " · "
                + str(pol["revision"])
                + "："
                + pol["text"][:300]
            )
            if pol
            else "未取得已发布店规",
            q.get("return_terms") or COUNTER_RETURNS,
            "买家原因的无理由退货按店规承担寄回运费。运输损伤、错误推荐等责任争议另核。",
            eligible=bool(timed and pol and f.condition == "complete"),
            source=LAW,
        )
    opts = refunds.refund_options(cur, conv, order, x["line"])
    available = opts["available_quantity"]
    cents = opts["quantity_quotes"][-1]["amount_cents"] if available else 0
    cur.execute(
        """SELECT t.line,t.purchased_quantity,l.purchased_attributes,(SELECT count(*) FROM refund_unit_claim u WHERE (u.merchant,u.buyer,u.order_ref,u.line)=(t.merchant,t.buyer,t.order_ref,t.line)) AS claimed FROM refund_line_terms t JOIN order_line l USING(merchant,buyer,order_ref,line) WHERE (t.merchant,t.buyer,t.order_ref)=(%s,%s,%s)""",
        (conv["merchant"], conv["buyer"], order),
    )
    retained = sum(
        (
            r["purchased_quantity"]
            - r["claimed"]
            - (available if r["line"] == x["line"] else 0)
        )
        * r["purchased_attributes"]["line_pricing"]["cents"]
        for r in cur.fetchall()
    )
    return result(
        "核算退款与满减",
        f"该商品可退 {available} 件，预计原路退 ¥{cents / 100:.2f}",
        f"全单 ¥{q['subtotal'] / 100:.2f} − 满减 ¥{q['discount'] / 100:.2f} = 原实付 ¥{q['paid'] / 100:.2f}",
        f"本行原价 ¥{pricing['cents'] * pricing['qty'] / 100:.2f} − 分摊优惠 ¥{pricing['allocated_discount'] / 100:.2f} = 本行成交 ¥{sum(pricing['unit_paid']) / 100:.2f}",
        f"本次只退这行，扣除已有退款占用后，留购商品原价合计 ¥{retained / 100:.2f}。"
        + ("低于" if retained < q["offer"]["threshold"] else "仍达到")
        + "活动门槛。",
        q["offer"]["terms"],
        amount=cents,
        quantity=available,
    )


def register(app, identity):
    def scope(cur, cid, case_id, actor, form, lock=False):
        conv = owned(cur, cid, actor, lock=lock)
        cur.execute(
            "SELECT id FROM case_view WHERE conversation_id=%s AND id=%s AND kind='refund'",
            (cid, case_id),
        )
        if not cur.fetchone():
            raise HTTPException(404, "无此订单的退货核查")
        case = load_case(app.state.store, cur, str(case_id))
        v = entry(cur, cid)
        x = next(
            (r for r in items(cur, conv, v["order_ref"]) if r["line"] == form.line),
            None,
        )
        if not x:
            raise HTTPException(404, "本单没有这个商品")
        return conv, case, v, x

    @app.post("/v1/store/inspections/{cid}/{case_id}/checks/{step}")
    def check(cid: UUID, case_id: UUID, step: str, f: Facts, actor=Depends(identity)):
        if step not in STEPS:
            raise HTTPException(404, "无此核查项")
        with app.state.store.write() as cur:
            conv, case, v, x = scope(cur, cid, case_id, actor, f)
            return evaluate(cur, conv, case, v, x, f, step)

    @app.post("/v1/store/inspections/{cid}/{case_id}/decision")
    def action(cid: UUID, case_id: UUID, f: Act, actor=Depends(identity)):
        from .customer_agent import gateway_case

        with app.state.store.write() as cur:
            conv, case, v, x = scope(cur, cid, case_id, actor, f, True)
            key = f"{f.action}/{f.line}"
            if case.state.get("inspection_actions", {}).get(key):
                return case.state["inspection_actions"][key]
            if case.owner != "bot" or case.phase == "resolved":
                raise HTTPException(409, "事项状态已更新，请打开最近记录")
            checks = {s: evaluate(cur, conv, case, v, x, f, s) for s in STEPS}
            seq = publish(
                cur,
                cid,
                dict(
                    role="buyer",
                    case_id=str(case.id),
                    text=(
                        "请复核这件商品的争议。 "
                        if f.action == "handoff"
                        else "请给我看这件商品的退货申请。 "
                    )
                    + x["label"]
                    + " · "
                    + f.note,
                ),
                infer_preferences=False,
            )
            if f.action == "preview":
                if (
                    not checks["policy"]["eligible"]
                    or not checks["settlement"]["quantity"]
                ):
                    raise HTTPException(
                        409, "请先核对商品状态、退货时限与剩余可退件数。"
                    )
                reason = (
                    "七日无理由退货，买家确认商品完好，原包装完整，说明书在，配件齐全。"
                )
                preview = refunds.preview(
                    cur,
                    conv,
                    gateway_case(conv, case),
                    v["order_ref"],
                    x["line"],
                    checks["settlement"]["quantity"],
                    reason,
                )
                state = dict(
                    case.state,
                    refund_preview=preview,
                    shown_preview=preview["id"],
                    selected=dict(order_ref=v["order_ref"], line=x["line"]),
                )
                result = dict(preview_id=preview["id"])
                card = dict(refund_preview=preview, text=preview["text"])
            else:
                target = dict(
                    order_ref=v["order_ref"], line=x["line"], package=x["package"]
                )
                cur.execute(
                    "SELECT label,digest FROM care_attachment WHERE case_id=%s AND order_line=%s",
                    (case.id, x["line"]),
                )
                photos = cur.fetchall()
                reason = f.note.strip() or "请核对商品状况及责任归属"
                ticket = ServiceCase(
                    str(cid), "complaint", reason, case.release, {}, seq, 0
                )
                ticket.accept(dict(complaint_target=target, high_impact=True), seq)
                ticket.transition("queue", "open", reason)
                app.state.store.persist(cur, ticket, focus_seq=seq)
                cur.execute(
                    """INSERT INTO care_attachment(case_id,digest,label,mime,content) SELECT %s,digest,label,mime,content FROM care_attachment WHERE case_id=%s AND order_line=%s ON CONFLICT DO NOTHING""",
                    (ticket.id, case.id, x["line"]),
                )
                ref = tickets.handoff_case(
                    cur,
                    ticket,
                    reason,
                    seq=seq,
                    extra=dict(
                        buyer_statement=reason,
                        return_checks=list(checks.values()),
                        attachments=photos,
                    ),
                )
                cur.execute(
                    "UPDATE conversation SET active_case_id=%s,focus='complaint' WHERE id=%s",
                    (ticket.id, cid),
                )
                result = dict(ticket_ref=ref)
                state = dict(case.state)
                publish(
                    cur,
                    cid,
                    dict(
                        role="agent",
                        case_id=str(ticket.id),
                        version=ticket.revision,
                        ticket_ref=ref,
                        text=f"已交争议专席，工单 {ref}。购前原话、签收回执、退货试算和 {len(photos)} 份附件已随单交接，损伤原因和运费由专席复核。",
                    ),
                )
                card = None
            state["inspection_actions"] = {
                **state.get("inspection_actions", {}),
                key: result,
            }
            case.accept(state, seq)
            app.state.store.persist(cur, case)
            if card:
                publish(
                    cur,
                    cid,
                    dict(
                        role="agent",
                        case_id=str(case.id),
                        version=case.revision,
                        **card,
                    ),
                )
            return result
