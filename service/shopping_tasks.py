"""Shopping deadlines, warehouse amendments and tracing a refund from its original receipt."""

import re
from datetime import timedelta

from fastapi import HTTPException
from . import merchant_releases
from .advisor_catalog import PRODUCTS, check
from .case_store import ServiceCase, load_case
from .scope_trace import trace,observed,item_scope

DEADLINE = re.compile(
    "来得及|能赶上|赶得上|到货时间|哪.{0,4}(?:先到|能到)|(?:周[一二三四五六日天]|明天|后天).{0,8}(?:出发|要用|能到)"
)
AMEND = re.compile(
    r"(?:没发货|发货前|改.{0,4}(?:颜色|规格|尺码|(?:2XL|XL|XS|[SML])码)|能换颜色|修改订单|改成\s*(?:2XL|XL|XS|[SML])|确认修改规格)",
    re.I,
)
PAY = re.compile(
    "退款.{0,5}(?:到哪|到哪一步|去哪|到账|进度)|钱.{0,6}(?:到哪|在哪|没到|到了吗)|退了.{0,5}钱"
)
ORDER = re.compile(r"(?<![A-Z0-9])(?:A|E)-\d{4,}", re.I)


def delivery(cur, conv, text, memo):
    shop = conv["merchant"]
    cur.execute("SELECT (now() AT TIME ZONE 'Asia/Shanghai') AS local_now")
    now = cur.fetchone()["local_now"]
    cur.execute("SELECT * FROM delivery_lane WHERE merchant=%s ORDER BY city", (shop,))
    lanes = cur.fetchall()
    city = next((lane for lane in lanes if lane["city"] in text), None)
    typed_city = re.search(
        r"(?:寄到|送到|我在|寄往)([\u4e00-\u9fff]{2,8}?)(?:[，。！、\s]|$)", text
    )
    if typed_city and not city:
        memo.pop("city", None)
    city = city or next(
        (lane for lane in lanes if lane["city"] == memo.get("city")), None
    )
    if city:
        memo["city"] = city["city"]
    day = memo.get("day")
    weekday = re.search(r"(下周|本周|这周|周|星期)([一二三四五六日天])", text)
    if weekday:
        wd = "一二三四五六日".index(weekday[2].replace("天", "日"))
        days = wd - now.weekday()
        if weekday[1] == "下周" or days < 0:
            days += 7
        day = (now.date() + timedelta(days=days)).isoformat()
    for keyword, offset in [("今天", 0), ("明天", 1), ("后天", 2)]:
        if keyword in text:
            day = (now.date() + timedelta(days=offset)).isoformat()
    memo["day"] = day
    if not city or not day:
        memo["waiting"] = True
        return (
            "请告诉我"
            + ("收货城市" if not city else "")
            + ("和" if not city and not day else "")
            + ("最晚需要哪天收到" if not day else "")
            + "。本店现有时效资料覆盖"
            + "、".join(lane["city"] for lane in lanes)
            + "。",
            dict(title="到货条件核对", checks=[]),
            None,
        )
    cur.execute(
        "SELECT sku,sum(available) AS units,max(dispatch_days) AS dispatch FROM sale_stock WHERE merchant=%s AND sku=ANY(%s) GROUP BY sku ORDER BY dispatch,sku",
        (shop,[k for k,item in PRODUCTS.items() if item["shop"] == shop]),
    )
    checks = []
    summaries = []
    objects=[]
    for row in cur.fetchall():
        start = now.date() + timedelta(days=row["dispatch"] + int(now.hour >= 16))
        early = start + timedelta(days=city["min_days"])
        late = start + timedelta(days=city["max_days"])
        outcome = (
            "有现货，预计能赶上"
            if late.isoformat() <= day
            else "到货区间跨过你的期限"
            if early.isoformat() <= day
            else "预计赶不上"
        )
        if not row["units"]:
            outcome = "无可发库存"
        title = PRODUCTS[row["sku"]]["title"]
        objects.append(observed(row["sku"],title,"product"))
        checks.append(
            check(
                title,
                "SHIP-ETA",
                "按在库商品、北京时间16点截单、备货天数和目的地线路估算。",
                f"{city['city']} · 在库 {row['units']} 件 · 备货 {row['dispatch']} 天 · 运输 {city['min_days']}–{city['max_days']} 天",
                f"{early:%m/%d}–{late:%m/%d} · {outcome}",
            )
        )
        summaries.append(
            f"{title}预计 {early:%m月%d日}至{late:%m月%d日}到，{outcome}。"
        )
    memo["waiting"] = False
    return (
        day
        + " 前需要收到，寄往"
        + city["city"]
        + "。"
        + " ".join(summaries)
        + " 此为承运时效预估。",
        trace(dict(title="比较到货时间",checks=checks),context=city["city"],objects=objects,unit="product",
              selected=[o["key"] for o in objects],per_check={i:[o["key"]] for i,o in enumerate(objects)},
              phase="已估算",conclusion="按 "+day+" 的收货需求逐款比较"),
        None,
    )


def amendment(cur, conv, text, memo, confirm):
    order = memo.get("order")
    cur.execute(
        """SELECT v.*,t.fulfillment,l.label FROM store_visit v JOIN conversation c ON c.id=v.conversation_id
        JOIN order_line l ON l.order_ref=v.order_ref AND l.merchant=c.merchant AND l.buyer=c.buyer AND l.line='1'
        JOIN refund_line_terms t ON (t.merchant,t.buyer,t.order_ref,t.line)=(l.merchant,l.buyer,l.order_ref,l.line)
        WHERE c.merchant=%s AND c.buyer=%s AND v.order_ref=%s FOR UPDATE OF v,t""",
        (conv["merchant"], conv["buyer"], order),
    )
    v = cur.fetchone()
    title = "发货前修改规格"

    def reply(msg, fact, result, action=None):
        card=dict(
                title=title,
                checks=[
                    check(
                        "仓库与库存",
                        "WH-1",
                        "拣货前可修改有货的同商品等价规格。订单有售后占用时先核对原申请。",
                        fact,
                        result,
                    )
                ],
                action=action,
            )
        trace(card,**item_scope(cur,conv,order,"1" if v else None),
              phase="待确认" if action else result,conclusion=msg)
        return msg,card,None

    memo["waiting"] = True
    if not v:
        return reply(
            "请从本人在本店购买的订单中选择。历史单缺少仓储权限时可以联系店铺核实。",
            order or "尚未选单",
            "等待选单",
        )
    if (v.get("shopping_brief") or {}).get("solution"):
        memo["waiting"]=False
        return reply("该订单按整套接线方案结算，组件清单见订单。若要调整已购组合，可联系店员核对。",v["label"],"组合订单")
    item = PRODUCTS.get(v["product"])
    if not item:
        memo["waiting"] = False
        return reply("原款已下架，无法核对可换库存。仍可查询这笔订单的物流和售后条件。", v["label"], "原款已下架")
    if v["picking_at"] or v["fulfillment"] != "unshipped":
        memo["waiting"] = False
        return reply(
            "仓库已开始拣货或发货。可以查看物流，签收后按商品条件申请换货。",
            v["label"],
            "仓库已锁定",
        )
    cur.execute(
        "SELECT 1 FROM refund_unit_claim WHERE merchant=%s AND buyer=%s AND order_ref=%s LIMIT 1",
        (conv["merchant"], conv["buyer"], order),
    )
    if cur.fetchone():
        return reply("订单已有退款占用，请先核对原申请。", order, "保留原申请")
    found = re.search(r"(?<![a-z])(2XL|XL|XS|[SML])(?![a-z])\s*码?", text, re.I)
    target = memo.get("offer") if confirm else found[1].upper() if found else None
    colors = item.get("option_colors", {})
    if not confirm:
        target = next(
            (
                option
                for option, color in colors.items()
                if color in text or option in text
            ),
            target,
        )
    if not target or target not in item["options"]:
        return reply(
            f"本款颜色为{item['color']}，可选规格为 "
            + "、".join(item["options"])
            + "。你想改成哪个规格？",
            v["label"],
            "等待目标规格",
        )
    if target == v["option"]:
        return reply("当前订单已经是这个规格。", v["label"], "无需修改")
    cur.execute(
        "SELECT option,available FROM sale_stock WHERE merchant=%s AND sku=%s ORDER BY option FOR UPDATE",
        (conv["merchant"], v["product"]),
    )
    available = {r["option"]: r["available"] for r in cur.fetchall()}
    if available.get(target, 0) < v["quantity"]:
        return reply("目标规格库存不足，可保留原单或再选一个规格。", target, "库存不足")
    if not confirm:
        memo.update(offer=target, original=v["option"])
        return reply(
            f"{order} 的 {v['quantity']} 件将由 {v['option']} 改为 {target}，价差 ¥0.00。是否确认？",
            f"尚未拣货 · {target} 可用 {available[target]} 件",
            "等待确认",
            "确认修改规格",
        )
    if v["option"] != memo.get("original"):
        raise HTTPException(409, "订单规格已变化，请重新核对。")
    cur.execute(
        "UPDATE sale_stock SET available=available-%s WHERE merchant=%s AND sku=%s AND option=%s",
        (v["quantity"], conv["merchant"], v["product"], target),
    )
    if v["stock_reserved"]:
        cur.execute(
            "UPDATE sale_stock SET available=available+%s WHERE merchant=%s AND sku=%s AND option=%s",
            (v["quantity"], conv["merchant"], v["product"], v["option"]),
        )
    cur.execute(
        "UPDATE store_visit SET option=%s,stock_reserved=true WHERE conversation_id=%s",
        (target, v["conversation_id"]),
    )
    cur.execute(
        "UPDATE order_line SET variant=%s,label=%s,color=%s WHERE merchant=%s AND buyer=%s AND order_ref=%s AND line='1'",
        (
            v["product"] + "-" + target,
            item["title"] + " · " + target,
            colors.get(target, item["color"]),
            conv["merchant"],
            conv["buyer"],
            order,
        ),
    )
    memo.update(waiting=False, offer=None)
    return reply(
        f"已为 {order} 改为 {target}，订单金额不变。",
        f"{v['option']} → {target}",
        "仓库订单已更新",
    )


def payment(cur, conv, memo, case, text):
    order = memo.get("order")
    cur.execute(
        """SELECT o.id,o.order_ref,o.upstream_ref,o.after_sale_status,o.funds_status,o.amount_cents,o.status,
        e.kind,e.received_at FROM refund_operation o LEFT JOIN LATERAL (SELECT kind,received_at FROM refund_provider_event ev
        WHERE ev.operation_id=o.id ORDER BY received_at DESC LIMIT 1) e ON true
        WHERE o.merchant=%s AND o.buyer=%s AND (%s::text IS NULL OR o.order_ref=%s) ORDER BY o.created_at DESC""",
        (conv["merchant"], conv["buyer"], order, order),
    )
    ops = cur.fetchall()
    if not ops:
        memo["waiting"] = True
        return (
            "当前没有查到匹配的退款申请，请核对订单号。",
            dict(title="核对退款记录", checks=[]),
            None,
        )
    rows = []
    checks = []
    watch_action = "半小时后核对退款"
    if text == watch_action and memo.get("watch_ref"):
        cur.execute(
            """INSERT INTO care_payment_watch(operation_id,case_id,conversation_id,due_at)
            SELECT o.id,%s,%s,now()+interval '30 minutes' FROM refund_operation o WHERE o.id=%s
            AND o.buyer=%s AND o.merchant=%s AND o.status='accepted' AND o.after_sale_status IN ('under_review','approved')
            ON CONFLICT DO NOTHING RETURNING due_at""",
            (case.id, conv["id"], memo["watch_ref"], conv["buyer"], conv["merchant"]),
        )
        watch = cur.fetchone()
        if watch:
            return (
                "已预约半小时后核对原退款回执，结果会发回本会话。",
                dict(title="退款复查已登记", checks=[]),
                None,
            )
        return (
            "这笔退款已登记复查或状态已经变化，可查看最新支付记录。",
            dict(title="核对原退款", checks=[]),
            None,
        )
    for op in ops:
        state = (
            "支付渠道已确认到账"
            if op["funds_status"] == "completed"
            else "支付渠道正在处理"
            if op["funds_status"] == "processing"
            else {
                "approved": "审核通过，等支付渠道受理",
                "awaiting_return": "等待寄回及验收",
                "under_review": "商户审核中",
                "rejected": "申请未通过",
            }.get(op["after_sale_status"], "等待渠道受理")
        )
        ref = op["upstream_ref"] or str(op["id"])
        fact = (
            op["received_at"].strftime("%m-%d %H:%M") + " · " + str(op["kind"])
            if op["received_at"]
            else "等待渠道回执"
        )
        rows.append(f"{op['order_ref']} · ¥{op['amount_cents'] / 100:.2f} · {state}。")
        checks.append(
            check(
                "原操作进度",
                "PAY-1",
                "以原退款的售后与支付渠道回执分辨审核、受理、完成。",
                ref + " · " + fact,
                state,
            )
        )
    memo["waiting"] = False
    offer = (
        len(ops) == 1
        and ops[0]["status"] == "accepted"
        and ops[0]["after_sale_status"] in ("under_review", "approved")
    )
    memo["watch_ref"] = str(ops[0]["id"]) if offer else None
    return (
        " ".join(rows),
        trace(dict(title="退款去向",checks=checks,action=watch_action if offer else None),
              context=order or "本店售后",unit="operation",objects=[observed(r["id"],r["order_ref"]+" · "+str(r["upstream_ref"] or r["id"]),"operation") for r in ops],
              selected=[str(r["id"]) for r in ops],per_check={i:[str(r["id"])] for i,r in enumerate(ops)},
              phase="已查询",conclusion="按每笔退款自己的渠道回执核对进度。"),
        None,
    )


def dispatch(store, cur, conv, actor, key, command, rows):
    from .turns import publish, record_turn

    text = (command.get("text") or "").strip()
    if (
        not text
        or command.get("action")
        or actor["buyer"].startswith("guest:")
        or re.search("人工|投诉|赔偿", text)
    ):
        return
    prev = next(
        (
            r
            for r in rows
            if r["id"] == str(command.get("case_id") or conv["active_case_id"])
        ),
        None,
    )
    if (
        prev
        and prev["owner"] != "bot"
        and (command.get("case_id") or prev["kind"] == "complaint")
    ):
        return
    prior = (prev or {}).get("state", {}).get("shopping_task", {})
    if AMEND.search(text) and not re.search("退款|退货|撤单|取消|催发货|物流", text):
        topic = "amend"
    elif text == "半小时后核对退款" and prior.get("watch_ref"):
        topic = "payment"
    elif DEADLINE.search(text):
        topic = "deadline"
    elif PAY.search(text) and (
        ORDER.search(text) or not prev or prev["kind"] != "refund"
    ):
        topic = "payment"
    elif prior.get("waiting") and (
        ORDER.search(text)
        or re.search("寄到|上海|杭州|北京|深圳|周|明天|后天|色|款|码|^(?:2XL|XL|XS|[SML])$", text)
    ):
        topic = prior["topic"]
    else:
        return
    same = prior.get("topic") == topic
    order = ORDER.search(text)
    if same and order and prior.get("order") and order[0].upper() != prior["order"]:
        same = False
    if command.get("case_id") and not prev:
        raise HTTPException(404, "事项不可用")
    title = {
        "amend": "发货前修改规格",
        "deadline": "按到货日期选购",
        "payment": "查询退款去向",
    }[topic]
    case = (
        load_case(store, cur, prev["id"])
        if same
        else ServiceCase(
            str(conv["id"]),
            "refund" if topic == "payment" else "advice",
            title,
            merchant_releases.current(cur, conv["merchant"])["release_id"],
            {},
            conv["seq"] + 1,
            0,
        )
    )
    if (
        command.get("expected_version") is not None
        and command["expected_version"] != case.revision
    ):
        raise HTTPException(409, "事项已更新，请核对最新记录。")
    permission = {
        "amend": "get_order",
        "deadline": "search_knowledge",
        "payment": "get_after_sale",
    }[topic]
    cur.execute(
        "SELECT enabled FROM merchant_tool_permission WHERE merchant=%s AND tool=%s",
        (conv["merchant"], permission),
    )
    permitted = cur.fetchone()
    if not permitted or not permitted["enabled"]:
        raise HTTPException(403, "商户已暂停此工具。")
    memo = dict(prior) if same else dict(topic=topic)
    if order:
        memo["order"] = order[0].upper()
    if not memo.get("order"):
        cur.execute(
            "SELECT order_ref FROM store_visit WHERE conversation_id=%s", (conv["id"],)
        )
        v = cur.fetchone()
        if v:
            memo["order"] = v["order_ref"]
    seq = publish(cur, conv["id"], dict(role="buyer", case_id=str(case.id), text=text))
    if topic == "amend":
        confirm = text == "确认修改规格" and same and bool(memo.get("offer"))
        answer, decision, _ = amendment(cur, conv, text, memo, confirm)
    elif topic == "deadline":
        answer, decision, _ = delivery(cur, conv, text, memo)
    else:
        answer, decision, _ = payment(cur, conv, memo, case, text)
    state = dict(case.state, shopping_task=memo)
    case.accept(state, seq)
    case.answer(state, answer if memo.get("waiting") else None, seq)
    store.persist(cur, case, focus_seq=seq)
    cur.execute(
        "UPDATE conversation SET active_case_id=%s,focus=%s WHERE id=%s",
        (case.id, case.kind, conv["id"]),
    )
    publish(
        cur,
        conv["id"],
        dict(
            role="agent",
            case_id=str(case.id),
            kind=case.kind,
            text=answer,
            decision=decision,
            version=case.revision,
        ),
    )
    return record_turn(cur, conv, key, command, seq, case)
