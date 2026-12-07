"""Buyer-visible return checks. Read the purchased line, consultation and carrier evidence at request time."""

from uuid import UUID
from typing import Literal
from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field
from . import aftercare, refunds, tickets, return_consultation
from .advisor_catalog import PRODUCTS, catalog_product_id
from .turns import owned, publish
from .case_store import ServiceCase, load_case
from .buyer_reads import buyer_read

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
    action: Literal["preview", "handoff", "handoff_policy"]


def entry(cur, cid):
    cur.execute(
        "SELECT v.order_ref,v.shopping_brief,c.merchant FROM store_visit v JOIN conversation c ON c.id=v.conversation_id WHERE c.id=%s",
        (cid,),
    )
    v = cur.fetchone()
    if not v or v["merchant"] != "electronics" or not v["order_ref"]:
        raise HTTPException(409, "请打开已付款的数码店订单")
    return v


def items(cur, conv, order):
    cur.execute(
        """SELECT l.line,l.label,l.variant,l.package,l.purchased_attributes,t.fulfillment,t.purchased_quantity,t.unit_cents
        FROM order_line l JOIN refund_line_terms t USING(merchant,buyer,order_ref,line)
        WHERE (merchant,buyer,order_ref)=(%s,%s,%s) ORDER BY line""",
        (conv["merchant"], conv["buyer"], order),
    )
    return cur.fetchall()


def start(cur, conv, case, line, text):
    v = entry(cur, conv["id"])
    rows = items(cur, conv, v["order_ref"])
    import re

    if not (v["shopping_brief"] or {}).get("solution") and not any(r["fulfillment"] == "delivered" for r in rows):
        raise HTTPException(409, "订单尚未签收，请查询本单退款选项及履约状态")
    named_orders = re.findall(r"(?<![A-Za-z0-9])[A-Z]-[0-9]+(?![A-Za-z0-9])", text, re.I)
    if any(ref.upper() != v["order_ref"] for ref in named_orders):
        raise HTTPException(409, "本页核查针对当前订单，请按买家指定的单号查询。")
    display_lines = {r["line"] for r in rows if catalog_product_id(conv["merchant"], r["variant"]) == "st122hd4ku"}
    hits = {r["line"] for r in rows for noun in ("分配器", "显示线", "高速线", "适配器")
            if noun in r["label"] and noun in text}
    if not hits and re.search(r"这根线|那根线|线的插头", text):
        hits = {r["line"] for r in rows
                if PRODUCTS.get(catalog_product_id(conv["merchant"], r["variant"]), {}).get("signal_cable")}
    if len(rows) == 1:
        line = rows[0]["line"]
    elif hits:
        line = next(iter(hits)) if len(hits) == 1 else None
    elif line not in {r["line"] for r in rows}:
        line = None
    intent = (
        "different"
        if re.search(r"不同内容|价目表.*收银|收银.*价目表", text)
        else "unspecified"
    )
    condition = "damage" if re.search(r"压歪|歪的|凹痕|压弯|开裂", text) else "unknown"
    return dict(
        display_lines=sorted(display_lines),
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
    brief = v["shopping_brief"] or {}
    q = brief.get("basket") or brief.get("solution") or {}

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
        state, message, notes = return_consultation.inspect(
            cur, conv["id"], brief.get("checkout_seq", 0), x, brief, f.intent)
        if q.get("connection"):
            notes.append("成交时的接法：" + q["connection"])
        return result("回看当时怎么选的", message, *notes, assessment=state)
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
            *([q["return_terms"]] if q.get("return_terms") else []),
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
    rows = cur.fetchall()
    cur.execute("""SELECT COALESCE(sum(amount_cents),0) AS cents FROM refund_unit_claim
                   WHERE (merchant,buyer,order_ref)=(%s,%s,%s)""", (conv["merchant"], conv["buyer"], order))
    claimed = cur.fetchone()["cents"]
    original_paid = q.get("paid", sum(x["unit_cents"]))
    retained_paid = original_paid - claimed - cents
    pricing = (x["purchased_attributes"] or {}).get("line_pricing")
    offer = q.get("offer")
    details = [f"订单实付 ¥{original_paid / 100:.2f}，已占用退款 ¥{claimed / 100:.2f}，本次退款后留购实付 ¥{retained_paid / 100:.2f}。"]
    if pricing:
        details.append(f"全单 ¥{q['subtotal'] / 100:.2f} − 满减 ¥{q['discount'] / 100:.2f} = 原实付 ¥{q['paid'] / 100:.2f}")
        details.append(f"本行原价 ¥{pricing['cents'] * pricing['qty'] / 100:.2f} − 分摊优惠 ¥{pricing['allocated_discount'] / 100:.2f} = 本行成交 ¥{sum(pricing['unit_paid']) / 100:.2f}")
    if offer and q.get("discount"):
        retained = sum((r["purchased_quantity"] - r["claimed"] - (available if r["line"] == x["line"] else 0))
                       * r["purchased_attributes"]["line_pricing"]["cents"] for r in rows)
        details.extend([f"留购商品原价合计 ¥{retained / 100:.2f}，" +
                        ("低于" if retained < offer["threshold"] else "仍达到") + "活动门槛。", offer["terms"]])
    else:
        details.append("本单未使用满减，按订单行实付金额试算。")
    return result("核算退款与满减", f"该商品可退 {available} 件，预计原路退 ¥{cents / 100:.2f}",
                  *details, amount=cents, quantity=available, retained_paid=retained_paid)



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
        with app.state.store.write() as cur, buyer_read(cur,"退货核查记录"):
            conv, case, v, x = scope(cur, cid, case_id, actor, f)
            return evaluate(cur, conv, case, v, x, f, step)

    @app.post("/v1/store/inspections/{cid}/{case_id}/decision")
    def action(cid: UUID, case_id: UUID, f: Act, actor=Depends(identity)):
        from .customer_agent import gateway_case

        with app.state.store.write() as cur:
            conv, case, v, x = scope(cur, cid, case_id, actor, f, True)
            pending_policy = f.action == "handoff_policy"
            key = f"{'handoff' if pending_policy else f.action}/{f.line}"
            if case.state.get("inspection_actions", {}).get(key):
                return case.state["inspection_actions"][key]
            if case.owner != "bot" or case.phase == "resolved":
                raise HTTPException(409, "事项状态已更新，请打开最近记录")
            steps = ("purchase","consultation") if pending_policy else STEPS
            checks = {s: evaluate(cur, conv, case, v, x, f, s) for s in steps}
            pending = "请核对签收时间与适用退货条款，再核算可退金额。"
            request_text = {"handoff_policy":"请店员继续核对退货条款。","handoff":"请复核这件商品的争议。",
                            "preview":"请给我看这件商品的退货申请。"}[f.action]
            seq = publish(
                cur,
                cid,
                dict(
                    role="buyer",
                    case_id=str(case.id),
                    text=f"{request_text} {x['label']} · {f.note}",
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
                reason = f.note.strip() or ("请人工接续退货条款核查" if pending_policy else "请核对商品状况及责任归属")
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
                        **({"handoff":{"pending":pending},"reported_condition":f.condition} if pending_policy else {}),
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
                        text=(f"工单 {ref} 已登记。商品和购前记录已随单交接，签收时间、适用条款和可退金额待专席核实。"
                              if pending_policy else f"已交争议专席，工单 {ref}。购前原话、签收回执、退货试算和 {len(photos)} 份附件已随单交接，损伤原因和运费由专席复核。"),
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
