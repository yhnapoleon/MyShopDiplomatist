"""Resolve consumer goals, evaluate policy and persist the decision alongside its actual action."""

import re
from uuid import uuid4
from fastapi import HTTPException
from . import aftercare, merchant_releases, purchase_reference, refunds, tickets
from .advisor_catalog import check, recommend, stated
from .parcel_advisor import diagnose
from .case_store import ServiceCase, load_case

BUY = re.compile(
    r"上次.{0,10}(?:偏紧|偏松|太紧|太松)|比较|对比|好洗|轻一点|好打理|怎么洗|推荐|怎么选|怎么挑|适合我|穿什么码|穿多大|穿哪.?码|选什么码|选多大|想买|想挑|买哪|哪款好|哪款更|帮我挑|通勤|预算|上班穿|宽松一点|出差|身高|体重|公斤|千克|\d\s*(?:kg|cm|斤)|哪件更|两款.*(?:区别|有什么不同)",
    re.I,
)
AFTER = re.compile(
    r"换货|换(?:成|为|大|小|个)?\s*[ML]\s*码|换大一?码|换小一?码|退换|吊牌|原包装|仅退款|只退款|退货|七天.*退|能退吗|可以退吗|想退|我要退|帮我退|退[一两二三\d]件|撤单|取消这笔订单|鼓包|质量问题|不合身|穿着太[大小]|退货退款",
    re.I,
)
TRACK = re.compile(
    "路线|每一段|卡在哪|停了|急用|很急|急需|急着|赶时间|催.{0,3}(发货|物流|单|配送|快递)|帮我催|物流异常|物流.{0,5}(慢|没动|不动|进度)|包裹.{0,6}(没动|不动|怎么走)|物流诊断"
)
ORDER = re.compile(r"(?<![A-Z0-9])([AE]-\d{3,})(?!\d)", re.I)


def dispatch(store, cur, conv, actor, key, command, rows):
    from .turns import publish, record_turn

    if command.get("action") or actor["buyer"].startswith("guest:"):
        return None
    text = (command.get("text") or "").strip()
    if not text or "转人工" in text or "投诉" in text or tickets.DISPUTE.search(text):
        return None
    previous = next(
        (
            r
            for r in rows
            if r["id"] == str(command.get("case_id") or conv["active_case_id"])
        ),
        None,
    )
    if command.get("case_id") and not previous:
        raise HTTPException(404, "事项不可用")
    if (
        previous
        and previous["owner"] != "bot"
        and (command.get("case_id") or not (BUY.search(text) or ORDER.search(text)))
    ):
        return None
    last = previous["state"].get("advisor", {}) if previous else {}
    if re.search(
        "确认申请|确认退款|取消预览|查询进度|退款进度|到账了吗|售后号|袖长", text
    ):
        return None
    if (
        previous
        and previous["state"].get("refund_preview")
        and re.fullmatch("算了|不退了|取消|确认", text)
    ):
        return None
    prior_comparison = last.get("comparison", {}) if previous and previous["owner"] == "bot" else {}
    comparison = None
    comparison_line = None
    comparison_text = ""
    if purchase_reference.comparison_request(text, prior_comparison):
        comparison, comparison_line, comparison_text = purchase_reference.resolve(
            cur, conv, text, prior_comparison
        )
        topic = "after" if comparison.get("refund") else "purchase_compare"
    elif (
        last.get("topic") == "after"
        and last.get("waiting")
        and re.search("退货退款|改成退货|同意寄回", text)
    ):
        topic = "after"
    elif TRACK.search(text) or re.search("只到了一件|只到一件|分包|分开发|只收到一件",text) or (
        re.search("物流|快递|包裹到哪", text) and last.get("topic") == "shipping"
    ):
        topic = "shipping"
    elif re.search(
        "售后服务|质量问题怎么处理|如果.{0,8}(不合身|质量问题).*能退|退货政策|退换政策|退换货政策|怎么[可办理]*退换|支持.{0,4}无理由|买之前.*退|买之前.*换",
        text,
    ) and not ORDER.search(text):
        topic = "policy"
    elif AFTER.search(text) or (ORDER.search(text) and re.search(r"只退|也退|再退|另退", text)):
        topic = "after"
    elif (
        last.get("topic") == "after"
        and last.get("waiting")
        and (
            re.search(
                "没穿|未穿|包装|都在|确认换|不换了|齐全|退货|码|都完整|黑色|白色|紫色|蓝色|第一|第二|第1|第2|买错|只退|重复|不想要|不需要|不喜欢|因为|拍错|取消|太大|太小|是的|没问题",
                text,
            )
            or ORDER.search(text)
        )
    ):
        topic = "after"
    elif BUY.search(text) or (
        last.get("topic") == "shopping"
        and (stated(text) or re.search("便宜|好洗|宽松|合身|另一款|不同|区别", text))
    ):
        topic = "shopping"
    elif last.get("topic") == "shipping" and last.get("waiting") and ORDER.search(text):
        topic = "shipping"
    else:
        return None
    if topic == "shopping" and re.search("物流|发货|查询订单", text):
        return None
    # Explicit case links are scoped by the caller. Never reuse another owner's case.
    if (
        previous
        and previous["kind"] == "fit"
        and "袖长" not in text
        and not ORDER.search(text)
        and re.search(r"(?:换|改)(?:成|为)?\s*[ML]", text, re.I)
    ):
        return None
    named = ORDER.search(text)
    order = named[1].upper() if named else None
    if comparison is not None:
        order = comparison_line["order_ref"] if comparison_line else None
    elif topic in ("after", "shipping") and not order:
        if last:
            order = last.get("order")
        if not order and previous:
            selected = (
                previous["state"].get("selected")
                or previous["state"].get("query")
                or {}
            )
            order = selected.get("order_ref")
        if not order:
            cur.execute(
                "SELECT order_ref FROM store_visit WHERE conversation_id=%s",
                (conv["id"],),
            )
            v = cur.fetchone()
            order = v["order_ref"] if v else None
    same = last.get("topic") == topic and (
        not order or not last.get("order") or order == last["order"]
    )
    # The refund dialogue keeps quantities, reasons and revised quotes across turns.
    # A single unshipped item can enter that flow directly without a return inspection.
    if topic == "after" and order and comparison is None and (
        re.search(r"退[一二两三\d]+件", text)
        or previous and previous["kind"] == "refund" and previous["state"].get("draft")
    ) and not re.search("换|争议|仅退款|不退|签收", text):
        cur.execute("""SELECT fulfillment FROM refund_line_terms
                       WHERE merchant=%s AND buyer=%s AND order_ref=%s""",
                    (conv["merchant"],conv["buyer"],order))
        terms = cur.fetchall()
        if len(terms)==1 and terms[0]["fulfillment"]=="unshipped":
            return None
    explicit_addition = topic == "after" and purchase_reference.ADD.search(text)
    comparison_changed = (comparison is not None and prior_comparison and last.get("order")
                          and order != last["order"])
    replacing = (topic == "after" and previous and previous["kind"] == "refund"
                 and previous["owner"] == "bot" and previous["phase"] != "resolved"
                 and not previous["state"].get("operation_id") and not explicit_addition
                 and (purchase_reference.REPLACE.search(text) or comparison_changed))
    if replacing:
        same = True
    elif explicit_addition:
        same = False
    exchange = bool(re.search("换货|换.*码|换成|换为|确认换", text)) or (
        same and last.get("exchange") and not re.search("改退|不换了|我要退", text)
    )
    kind = {
        "shipping": "shipment",
        "shopping": "advice",
        "purchase_compare": "advice",
        "policy": "knowledge",
        "after": "exchange" if exchange else "refund",
    }[topic]
    same = (
        same
        and previous
        and previous["kind"] == kind
        and previous["owner"] == "bot"
        and previous["phase"] != "resolved"
    )
    case = (
        load_case(store, cur, previous["id"])
        if same
        else ServiceCase(
            str(conv["id"]),
            kind,
            {
                "shopping": "挑选适合的商品",
                "purchase_compare": "核对已购商品实付",
                "policy": "了解店铺售后政策",
                "shipping": "包裹时效与跟进",
                "after": "换货申请" if exchange else "退货资格核对",
            }[topic],
            merchant_releases.current(cur, conv["merchant"])["release_id"],
            {},
            conv["seq"] + 1,
            0,
        )
    )
    if command.get("expected_version") and command["expected_version"] != case.revision:
        raise HTTPException(409, "这次判断已更新，请核对当前事项。")
    seq = publish(cur, conv["id"], dict(role="buyer", text=text, case_id=str(case.id)))
    state = dict(case.state)
    if replacing and same:
        refunds.invalidate(cur, case.id)
        for field in ("selected", "query", "draft", "refund_preview", "refund_choices"):
            state.pop(field, None)
    memo = dict(last) if same else {}
    if replacing:
        for field in ("line", "statement", "offer", "comparison", "comparison_target"):
            memo.pop(field, None)
    if comparison is not None:
        memo["comparison"] = comparison
        memo["comparison_target"] = bool(comparison_line)
    memo.update(topic=topic, order=order, exchange=bool(exchange), waiting=False)
    state["advisor"] = memo
    if order:
        state["query"] = {"order_ref": order}
    tool = {
        "shopping": "search_knowledge",
        "purchase_compare": "get_order",
        "policy": "search_knowledge",
        "shipping": "get_shipment",
        "after": "preview_refund",
    }[topic]
    cur.execute(
        "SELECT enabled FROM merchant_tool_permission WHERE merchant=%s AND tool=%s",
        (conv["merchant"], tool),
    )
    perm = cur.fetchone()
    if not perm or not perm["enabled"]:
        raise HTTPException(403, "商户已暂停这项服务，请联系店铺客服。")
    question = None
    manual = False
    if comparison is not None and not comparison_line:
        reply = {"text": comparison_text}
        if "请" in comparison_text or "无法" in comparison_text:
            question = comparison_text
    elif topic == "shopping":
        reply = recommend(cur, conv, text, seq)
    elif topic == "policy":
        source = aftercare.public_policy(cur, conv["merchant"], case.release)
        summary = (
            "这家店当前发布的退换条件如下。办理时会再核对你的订单、签收日期和商品状态。"
            if source
            else "当前缺少有效条款，需要店铺确认。"
        )
        reply = dict(
            text=summary,
            decision=dict(
                title="店铺售后政策",
                source=source,
                checks=[
                    check(
                        "核对发布版本",
                        "R-1",
                        source["text"] if source else "缺少可核验条款",
                        source["title"] if source else "店铺资料",
                        "请对照商品与签收情况",
                    )
                ],
            ),
        )
    elif not order:
        memo["statement"] = (memo.get("statement", "") + " " + text).strip()[-1500:]
        question = "请告诉我订单号，或从「我的订单」选择这笔购买。"
        reply = {
            "text": question,
            "decision": {
                "title": "定位订单",
                "checks": [
                    check(
                        "订单归属",
                        "ID-1",
                        "先定位本人订单和商品，再判断办理条件。",
                        "尚未选单",
                        "等待订单号",
                    )
                ],
            },
        }
    elif topic == "shipping":
        reply = diagnose(cur, conv, order, text)
    else:
        cur.execute(
            "SELECT line,label,color,variant FROM order_line WHERE merchant=%s AND buyer=%s AND order_ref=%s ORDER BY line",
            (conv["merchant"], conv["buyer"], order),
        )
        items = cur.fetchall()
        selected = [
            r for r in items if r["color"] and r["color"] in text or r["label"] in text
        ]
        if re.search(r"第[一1](?:项|件|行|个)", text):
            selected = items[:1]
        if re.search(r"第[二2](?:项|件|行|个)", text):
            selected = items[1:2]
        explicit_item = re.search(r"第[一二三123]([件项行个])|两件都|全部商品|[黑白蓝紫红绿灰银]色",text)
        line = (
            None if explicit_item and len(selected)!=1 else
            items[0]
            if len(items) == 1
            else selected[0]
            if len(selected) == 1
            else next((r for r in items if r["line"] == memo.get("line")), None)
        )
        if comparison_line:
            line = next(r for r in items if r["line"] == comparison_line["line"])
        if not line:
            memo["statement"] = (memo.get("statement", "") + " " + text).strip()[-1500:]
            question = (
                "请核对本店订单号。"
                if not items
                else "这次要办理哪件？"
                + "、".join(r["color"] + r["label"] for r in items)
            )
            reply = {
                "text": question,
                "decision": {
                    "title": "定位售后商品",
                    "checks": [
                        check(
                            "目标商品",
                            "ID-1",
                            "每次申请要绑定本人订单中的一行。",
                            order,
                            question,
                        )
                    ],
                },
            }
            from .scope_trace import item_scope, trace
            trace(reply["decision"],**item_scope(cur,conv,order,None),phase="待选商品",conclusion=question)
        else:
            memo["line"] = line["line"]
            memo["statement"] = (memo.get("statement", "") + " " + text).strip()[-1500:]
            statement = memo["statement"]
            if re.search("改成退货|同意寄回|改为退货|那就退货退款", text):
                statement = re.sub("仅退款|只退款|不寄回", "", statement)
                memo["statement"] = statement
            applying = bool(memo.get("comparison_target") or re.search("只退|也退|再退", text))
            decision = aftercare.assess(
                cur, conv, order, line["line"], statement, case.release, exchange, applying=applying
            )
            result = decision["result"]
            reply = {"text": decision["summary"], "decision": decision}
            state["selected"] = {
                "order_ref": order,
                "line": line["line"],
                "label": line["label"],
            }
            case_row = {"id": str(case.id), "version": case.revision + 2}
            if not same:
                store.persist(cur, case, focus_seq=seq)
            if result == "human":
                manual = True
            elif result == "clarify":
                question = reply["text"]
            elif exchange:
                size = decision.get("target")
                if (
                    text.startswith("确认换为")
                    and size
                    and same
                    and last.get("offer") == size
                ):
                    terms, available = refunds._line(cur, conv, order, line["line"])
                    if not available:
                        reply["text"] = "本行没有剩余可换件数，请核对已有售后。"
                    else:
                        guid = str(uuid4())
                        cur.execute(
                            """INSERT INTO exchange_request(id,merchant,buyer,order_ref,line,target,case_id,unit_no)
                          VALUES(%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(merchant,buyer,order_ref,line) DO NOTHING RETURNING id""",
                            (
                                guid,
                                conv["merchant"],
                                conv["buyer"],
                                order,
                                line["line"],
                                size,
                                case.id,
                                available[0],
                            ),
                        )
                        rec = cur.fetchone()
                        reply["text"] = (
                            "换货申请已受理："
                            + str(rec["id"])[:8]
                            + "。请寄回原件，商家验收后补发 "
                            + size
                            + " 码。"
                            if rec
                            else "这件商品已有换货申请，可在原事项查看进度。"
                        )
                        if rec and reply["decision"].get("trace"):
                            graph=reply["decision"]["trace"]
                            graph.update(phase="已登记换货",conclusion=reply["text"])
                            graph["receipts"].append({"label":"换货申请","value":str(rec["id"])})
                        memo.pop("offer", None)
                else:
                    memo["offer"] = size
                    question = "请确认本单换一件。"
                    reply["decision"]["action"] = (
                        "确认换为 " + size + " 码" if size else None
                    )
            elif (applying or re.search(
                r"退[一二两三\d]件|只退|也退|再退|帮我退|申请退|我要退|想退|撤单|取消.*订单|确认办理退货",
                statement,
            )) and not re.search("不想退|不退了|只问|暂不|先不退", text):
                qtymatch = re.findall(r"退([一二两三\d]+)件", statement)
                if not qtymatch and re.search("只退|也退|再退", text):
                    qtymatch = re.findall(r"(?:只退|也退|再退)[^，。；！？]{0,40}?([一二两三\d]+)件", text)
                from .refund_chat import quantity_of

                qty = (
                    quantity_of(qtymatch[-1])
                    if qtymatch
                    else "remaining"
                    if "撤单" in statement or "取消" in statement
                    else 1
                )
                try:
                    with cur.connection.transaction():
                        preview = refunds.preview(
                            cur,
                            conv,
                            case_row,
                            order,
                            line["line"],
                            qty,
                            statement[-450:],
                            decision=decision,
                        )
                    state["refund_preview"] = preview
                    reply.update(
                        refund_preview=preview,
                        text=decision["summary"] + " " + preview["text"],
                    )
                    question = "请核对并确认申请。"
                except HTTPException as exc:
                    reply["text"] = str(exc.detail)
                    question = reply["text"]
            else:
                question = "如需申请，请告诉我要退几件。"
                reply["text"] += " " + question
    if comparison_line:
        reply["text"] = comparison_text + " " + reply["text"]
    memo["waiting"] = bool(question)
    case.accept(state, seq)
    case.answer(state, question, seq)
    if manual:
        case.transition("queue", "open", "售后条款需要人工核实")
    store.persist(cur, case, focus_seq=seq)
    if manual:
        ref = tickets.handoff_case(
            cur, case, "售后资格复核", seq=seq, extra={"decision": reply["decision"]}
        )
        reply.update(ticket_ref=ref, text=reply["text"] + " 已登记工单 " + ref + "。")
    cur.execute(
        "UPDATE conversation SET active_case_id=%s,focus=%s WHERE id=%s",
        (case.id, kind, conv["id"]),
    )
    publish(
        cur,
        conv["id"],
        dict(
            reply, role="agent", case_id=str(case.id), kind=kind, version=case.revision
        ),
    )
    return record_turn(cur, conv, key, command, seq, case)


def evidence_decision(cur, cid, payload):
    preview = payload.get("refund_preview") or {}
    if preview.get("policy_decision"):
        return preview["policy_decision"]
    if payload.get("operation_id") and payload.get("preview_id"):
        cur.execute(
            "SELECT frozen FROM refund_operation WHERE id=%s AND preview_id=%s",
            (payload["operation_id"], payload["preview_id"]),
        )
        record = cur.fetchone()
        if record:
            frozen = record["frozen"]
            return dict(
                title="退款申请已登记",
                checks=[
                    check(
                        "买家确认",
                        "TX-3",
                        "只有确认有效报价后才登记对应数量和金额。",
                        f"{frozen['order_ref']} · {frozen['quantity']} 件 · {frozen['amount_cents'] / 100:.2f} 元",
                        "已生成操作号 " + str(payload["operation_id"]),
                    )
                ],
            )
    evidence = payload.get("evidence") or []
    if payload.get("kind") == "shipment":
        order = next(
            (
                e.get("order_ref")
                for e in evidence
                if e.get("packages") and e.get("order_ref")
            ),
            None,
        )
        if order:
            cur.execute("SELECT * FROM conversation WHERE id=%s", (cid,))
            return diagnose(cur, cur.fetchone(), order, "")["decision"]
    checks = [
        check(
            "查阅资料",
            e.get("locator") or e.get("ref") or "商品资料",
            str(
                e.get("text")
                or e.get("snippet")
                or e.get("source")
                or "匹配当前商品与问题的已发布资料"
            ),
            e.get("title") or e.get("source") or e.get("segment_id"),
            "用于本次答复",
        )
        for e in evidence
        if e.get("segment_id")
    ]
    if payload.get("ticket_ref"):
        checks.append(
            check(
                "人工处理",
                "CS-1",
                "需要专员核实的争议进入工单，由处理人答复。",
                payload["ticket_ref"],
                "已登记",
            )
        )
    if checks:
        return dict(title="接待依据", checks=checks)
