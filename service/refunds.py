"""Buyer-scoped quotes and atomic refund decisions on the caller's transaction."""

from uuid import UUID, uuid4

from fastapi import HTTPException
from psycopg.types.json import Jsonb


def _buyer_scope(conv):
    if conv["buyer"].startswith("guest:"):
        raise HTTPException(403, "请先登录买家账号")
    return conv["merchant"], conv["buyer"]


def _case_scope(cur, conv, case):
    merchant, buyer = _buyer_scope(conv)
    cur.execute(
        """SELECT v.owner,v.phase,v.version FROM case_view v JOIN conversation c ON c.id=v.conversation_id
           WHERE c.id=%s AND c.merchant=%s AND c.buyer=%s AND v.id=%s AND v.kind='refund'""",
        (conv["id"], merchant, buyer, case["id"]),
    )
    actual = cur.fetchone()
    if not actual:
        raise HTTPException(404, "退款事项不可用")
    return actual


def _can_submit(case):
    if case["owner"] != "bot" or case["phase"] == "resolved":
        raise HTTPException(409, "事项已转人工或办结，请查看当前处理人")


def _line(cur, conv, order_ref, line, *, lock=True):
    scope = (*_buyer_scope(conv), order_ref, line)
    if lock:
        cur.execute(
            """SELECT l.line FROM order_line l JOIN refund_line_terms t USING(merchant,buyer,order_ref,line)
               WHERE (l.merchant,l.buyer,l.order_ref,l.line)=(%s,%s,%s,%s) FOR UPDATE OF l,t""", scope
        )
        locked = cur.fetchone()
    cur.execute(
        """SELECT l.label,l.variant,l.order_ref,l.line,t.purchased_quantity,t.unit_cents,t.currency,
                  t.payment_summary,t.fulfillment,t.version,ARRAY(
                      SELECT c.unit_no FROM refund_unit_claim c WHERE
                        (c.merchant,c.buyer,c.order_ref,c.line)=(l.merchant,l.buyer,l.order_ref,l.line)
                      UNION SELECT e.unit_no FROM exchange_request e WHERE
                        (e.merchant,e.buyer,e.order_ref,e.line)=(l.merchant,l.buyer,l.order_ref,l.line)
                  ) AS occupied
           FROM order_line l LEFT JOIN refund_line_terms t USING(merchant,buyer,order_ref,line)
           WHERE (l.merchant,l.buyer,l.order_ref,l.line)=(%s,%s,%s,%s)""", scope
    )
    terms = cur.fetchone()
    if not terms:
        raise HTTPException(404, "未找到可访问的订单商品")
    if terms["unit_cents"] is None or (lock and not locked):
        raise HTTPException(409, "此商品缺少成交实付明细，请转售后专员核实")
    occupied = set(terms["occupied"])
    available = [n for n in range(1, terms["purchased_quantity"] + 1) if n not in occupied]
    return terms, available


METHODS = {"refund_only": "仅退款", "return_refund": "退货退款"}
FULFILLMENT = {"unshipped": "未发货", "shipped": "运输中", "delivered": "已收货"}


def _return_terms(fulfillment):
    if fulfillment == "unshipped":
        return "refund_only", "无需寄回商品", "本次无需支付退货运费", "本次无需支付退货运费"
    instructions = ("商品在途，请等待商家审核并提供拒收或寄回指引" if fulfillment == "shipped"
                    else "审核通过后按商家提供的地址寄回商品")
    return "return_refund", instructions, "本店模拟规则由买家承担寄回运费", "由商家核实质量凭证后确认运费承担方"


def _unit_amounts(terms, units):
    return [terms["unit_cents"][n - 1] for n in units]


def refund_options(cur, conv, order_ref, line):
    terms, available = _line(cur, conv, order_ref, line, lock=False)
    method, instructions, freight, quality_freight = _return_terms(terms["fulfillment"])
    from .aftercare import confirmed_empty_parcel
    if terms["fulfillment"]=="delivered" and confirmed_empty_parcel(cur,conv,order_ref,line):
        method="refund_only"
        instructions="本包裹的空包工单已核实并办结，免寄回"
        freight=quality_freight="无需寄回运费"
    totals = []
    total = 0
    for quantity, amount in enumerate(_unit_amounts(terms, available), 1):
        total += amount
        totals.append({"quantity": quantity, "amount_cents": total})
    cents = totals[0]["amount_cents"] if totals else None
    text = f"订单 {order_ref} 第 {line} 行「{terms['label']}」{FULFILLMENT[terms['fulfillment']]}，当前可退 {len(available)} 件。"
    if cents is not None:
        text += (f"可申请{METHODS[method]}，按本行成交实付分摊，退一件预计 {cents // 100}.{cents % 100:02d} 元，"
                 f"原路退至{terms['payment_summary']}。{instructions}，{freight}。")
        if quality_freight != freight:
            text += f"如有质量问题，{quality_freight}。"
    return {"order_ref": order_ref, "line": line, "label": terms["label"], "fulfillment": terms["fulfillment"],
            "available_quantity": len(available), "method": method, "method_label": METHODS[method],
            "currency": terms["currency"], "unit_amount_cents": cents, "quantity_quotes": totals,
            "payment_summary": terms["payment_summary"],
            "return_instructions": instructions, "freight": freight, "quality_freight": quality_freight, "text": text}


def _quote(terms, available, quantity, reason, method):
    if quantity == "remaining":
        if not available:
            raise HTTPException(409, "该商品当前可退 0 件")
        quantity = len(available)
    if type(quantity) is not int or quantity <= 0:
        raise HTTPException(422, "请指定要退的正整数件数")
    if quantity > len(available):
        raise HTTPException(409, f"当前可申请 {len(available)} 件，请重新选择数量")
    if not isinstance(reason, str) or not 0 < len(reason.strip()) <= 500:
        raise HTTPException(422, "请填写退款原因（1 至 500 字）")
    reason = reason.strip()
    if any(word in reason for word in ("套装拆退", "拆套", "责任认定", "赔偿争议", "金额争议", "运费争议")):
        raise HTTPException(409, "该申请涉及责任或金额核实，请转售后专员处理")
    fulfillment = terms["fulfillment"]
    allowed, return_instructions, freight, quality_freight = _return_terms(fulfillment)
    if method not in (None, allowed, METHODS[allowed]):
        raise HTTPException(409, f"该商品{FULFILLMENT[fulfillment]}，当前可申请{METHODS[allowed]}，请重新选择")
    quality = any(word in reason for word in ("质量", "破损", "损坏", "断了", "坏了", "瑕疵"))
    if quality:
        freight = quality_freight
    units = available[:quantity]
    amounts = _unit_amounts(terms, units)
    total = sum(amounts)
    label = terms["label"]
    text = (
        f"订单 {terms['order_ref']} 第 {terms['line']} 行「{label}」{FULFILLMENT[fulfillment]}，"
        f"当前可退 {len(available)} 件，本次申请{METHODS[allowed]} {quantity} 件。"
        f"按成交优惠后实付分摊，预计退款 {total // 100}.{total % 100:02d} 元，"
        f"原路退至{terms['payment_summary']}。原因：{reason}。{return_instructions}，{freight}。"
        "确认后提交商家审核。"
    )
    return {
        "order_ref": terms["order_ref"], "line": terms["line"], "variant": terms["variant"], "label": label,
        "quantity": quantity, "available_quantity": len(available), "purchased_quantity": terms["purchased_quantity"],
        "unit_numbers": units, "unit_amounts_cents": amounts, "amount_cents": total,
        "currency": terms["currency"], "fulfillment": fulfillment, "terms_version": terms["version"],
        "method": allowed, "method_label": METHODS[allowed], "payment_summary": terms["payment_summary"],
        "reason": reason, "reason_category": "quality" if quality else "general",
        "return_instructions": return_instructions, "freight": freight, "text": text,
    }


def invalidate(cur, case_id):
    cur.execute(
        "UPDATE refund_preview SET status='superseded' WHERE case_id=%s AND status='pending'",
        (case_id,),
    )


def preview(cur, conv, case, order_ref, line, quantity, reason, method=None, decision=None, conditions=None):
    _can_submit(_case_scope(cur, conv, case))
    terms, available = _line(cur, conv, order_ref, line)
    from .aftercare import assess
    cur.execute("SELECT release_id FROM case_view WHERE id=%s",(case["id"],))
    release=cur.fetchone()["release_id"]
    decision=decision or assess(cur,conv,order_ref,line,reason,release,applying=conditions is not None,conditions=conditions)
    if decision["result"] in ("human","clarify"):
        raise HTTPException(409,decision["summary"])
    # A resolved empty parcel explicitly permits refund-only on a delivered item.
    quote_method = None if decision["method"]=="争议免寄回" and method in ("refund_only","仅退款") else method
    quote = _quote(terms, available, quantity, reason, quote_method)
    from .advisor_catalog import check
    decision['checks'].append(check('实付与件数','TX-2','按订单行的成交优惠分摊金额扣除已售后件数。',
                                    f"可退 {quote['available_quantity']} 件，本次 {quote['quantity']} 件",
                                    f"原路退回 {quote['amount_cents']/100:.2f} 元"))
    if conditions is not None:
        quote["buyer_conditions"] = conditions
    quote.update(policy_decision=decision,automatic=decision["result"]=="direct")
    if quote["automatic"]:
        quote["text"]=quote["text"].replace("确认后提交商家审核。","确认后自动提交原路退款。")
    elif decision["method"]=="争议免寄回":
        quote.update(method="refund_only",method_label="仅退款",return_instructions="根据本单已办结的空包争议免寄回",freight="无需寄回运费")
        quote["text"]=f"按已核实的空包记录免寄回。本次仅退款 {quantity} 件，金额 {quote['amount_cents']/100:.2f} 元，确认后提交商家。"

    invalidate(cur, case["id"])
    preview_id = str(uuid4())
    cur.execute(
        """INSERT INTO refund_preview(id,conversation_id,case_id,case_version,merchant,buyer,revision,frozen)
           SELECT %s,%s,%s,%s,%s,%s,COALESCE(MAX(revision),0)+1,%s FROM refund_preview WHERE case_id=%s
           RETURNING revision,expires_at""",
        (preview_id, conv["id"], case["id"], case["version"], *_buyer_scope(conv), Jsonb(quote), case["id"]),
    )
    revision = cur.fetchone()
    return dict(quote, id=preview_id, preview_id=preview_id, case_version=case["version"],
                revision=revision["revision"], expires_at=revision["expires_at"].isoformat())


def _preview_key(preview_id):
    try:
        return UUID(str(preview_id))
    except ValueError:
        raise HTTPException(404, "此退款预览不可用") from None


def decide(cur, conv, case, preview_id, action, expected_version):
    actual_case = _case_scope(cur, conv, case)
    preview_id = _preview_key(preview_id)
    cur.execute(
        """SELECT *,expires_at<=clock_timestamp() AS expired FROM refund_preview
           WHERE id=%s AND case_id=%s AND conversation_id=%s AND merchant=%s AND buyer=%s FOR UPDATE""",
        (preview_id, case["id"], conv["id"], *_buyer_scope(conv)),
    )
    record = cur.fetchone()
    if not record:
        raise HTTPException(404, "此退款预览不可用")
    if action not in ("confirm", "cancel", "confirm_refund", "cancel_refund"):
        raise HTTPException(422, "请选择确认或取消本次退款预览")
    confirm = action in ("confirm", "confirm_refund")
    canceled = {"preview_id": str(preview_id), "operation_id": None, "status": "canceled",
                "text": "已取消这份退款预览。"}
    if confirm and record["status"] == "confirmed":
        cur.execute("SELECT id FROM refund_operation WHERE preview_id=%s", (preview_id,))
        return get_after_sale(cur, conv, str(cur.fetchone()["id"]))
    if not confirm and record["status"] == "canceled":
        return canceled
    _can_submit(actual_case)
    if record["status"] != "pending":
        raise HTTPException(409, "此预览已确认、取消或被新方案替换，请查看当前事项")
    if expected_version != actual_case["version"]:
        raise HTTPException(409, "退款事项已更新，请刷新后再操作")
    if record["expired"]:
        raise HTTPException(409, "退款预览已到期，请重新试算")
    if not confirm:
        cur.execute("UPDATE refund_preview SET status='canceled',decided_at=clock_timestamp() WHERE id=%s", (preview_id,))
        return canceled
    quote = record["frozen"]
    terms, available = _line(cur, conv, quote["order_ref"], quote["line"])
    cur.execute(
        "SELECT enabled FROM merchant_tool_permission WHERE merchant=%s AND tool='preview_refund' FOR SHARE",
        (conv["merchant"],),
    )
    permission = cur.fetchone()
    if not permission or not permission["enabled"]:
        raise HTTPException(403, "本店当前未开放退款办理")
    cur.execute("SELECT clock_timestamp() >= %s AS expired", (record["expires_at"],))
    if cur.fetchone()["expired"]:
        raise HTTPException(409, "退款预览已到期，请重新试算")
    if (terms["version"] != quote["terms_version"] or len(available) != quote["available_quantity"]
            or available[:quote["quantity"]] != quote["unit_numbers"]):
        raise HTTPException(409, "履约、实付或可退数量已变化，请重新试算并确认")
    from .aftercare import assess
    cur.execute("SELECT release_id FROM case_view WHERE id=%s",(case["id"],))
    updated=assess(cur,conv,quote["order_ref"],quote["line"],quote["reason"],cur.fetchone()["release_id"],applying="buyer_conditions" in quote,conditions=quote.get("buyer_conditions"))
    if updated["result"] in ("human","clarify") or (quote.get("policy_decision") and updated["result"]!=quote["policy_decision"]["result"]):
        raise HTTPException(409,updated["summary"]+" 请重新核对申请。")
    operation_id = str(uuid4())
    scope = (*_buyer_scope(conv), quote["order_ref"], quote["line"])
    cur.execute(
        """INSERT INTO refund_operation(id,preview_id,merchant,buyer,order_ref,line,quantity,amount_cents,frozen)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (operation_id, preview_id, *scope, quote["quantity"], quote["amount_cents"], Jsonb(quote)),
    )
    cur.execute(
        """INSERT INTO refund_unit_claim(merchant,buyer,order_ref,line,operation_id,unit_no,amount_cents)
           SELECT %s,%s,%s,%s,%s,u.unit_no,u.cents FROM unnest(%s::int[],%s::int[]) u(unit_no,cents)""",
        (*scope, operation_id, quote["unit_numbers"], quote["unit_amounts_cents"]),
    )
    cur.execute("UPDATE refund_preview SET status='confirmed',decided_at=clock_timestamp() WHERE id=%s", (preview_id,))
    from .refund_worker import enqueue
    enqueue(cur, operation_id)
    return get_after_sale(cur, conv, operation_id)


OPERATIONS = {"queued": "已登记，等待发送", "dispatching": "正在核对送达情况",
              "unknown": "送达结果待核实", "manual_review": "已转人工查账",
              "accepted": "商家已受理", "rejected": "上游已拒绝"}
AFTER_SALE = {"not_opened": "尚无受理单", "under_review": "商家审核中",
              "awaiting_return": "待买家寄回", "approved": "审核通过", "closed": "已结束", "rejected": "申请被拒绝"}
FUNDS = {"not_started": "尚未开始退款", "processing": "退款处理中", "completed": "已退款"}


def _next_step(op):
    if op["status"] == "manual_review":
        return "售后专员", "请等待专员核对原操作号"
    if op["status"] == "rejected" or op["after_sale_status"] == "rejected":
        return "买家", "可查看拒绝回执后重新咨询"
    if op["funds_status"] == "completed":
        return "支付机构", "可核对原支付方式的退款记录"
    if op["funds_status"] == "processing":
        return "支付机构", "等待资金方退款回执"
    if op["after_sale_status"] == "approved":
        return "支付机构", "等待支付渠道开始处理退款"
    if op["after_sale_status"] == "awaiting_return":
        return "买家", "请按商家指引寄回商品"
    if op["status"] == "accepted":
        return "商家", "请等待商家处理本次申请"
    return "交易服务", "请保留操作号，稍后查看商家回执"


def get_after_sale(cur, conv, operation_id):
    cur.execute(
        """SELECT o.*, COALESCE((
                 SELECT jsonb_agg(to_jsonb(r) ORDER BY r.source) FROM (
                   SELECT DISTINCT ON (source) source,event_id,kind,received_at FROM refund_provider_event
                   WHERE operation_id=o.id ORDER BY source,received_at DESC,event_id DESC
                 ) r
               ),'[]'::jsonb) AS receipts
           FROM refund_operation o WHERE merchant=%s AND buyer=%s AND (id::text=%s OR upstream_ref=%s)""",
        (*_buyer_scope(conv), str(operation_id), str(operation_id)),
    )
    op = cur.fetchone()
    if not op:
        raise HTTPException(404, "未找到可访问的售后记录")
    handler, next_step = _next_step(op)
    receipt = f"售后号 {op['upstream_ref']}。" if op["upstream_ref"] else ""
    payment = next((r for r in op["receipts"] if r["source"] == "simulated_payment"), None)
    payment_receipt = f"支付渠道回执 {payment['event_id']}。" if payment else ""
    text = (f"操作号 {op['id']}，{OPERATIONS[op['status']]}。{receipt}"
            f"售后状态：{AFTER_SALE[op['after_sale_status']]}。资金状态：{FUNDS[op['funds_status']]}。"
            f"{payment_receipt}当前处理方为{handler}。{next_step}。最近更新于 {op['updated_at'].isoformat(timespec='seconds')}。")
    return {
        "operation_id": str(op["id"]), "preview_id": str(op["preview_id"]), "order_ref": op["order_ref"],
        "line": op["line"], "quantity": op["quantity"], "amount_cents": op["amount_cents"],
        "currency": op["frozen"]["currency"], "status": op["status"], "upstream_ref": op["upstream_ref"],
        "after_sale_status": op["after_sale_status"], "funds_status": op["funds_status"],
        "handler": handler, "next_step": next_step, "updated_at": op["updated_at"].isoformat(),
        "receipts": op["receipts"], "text": text,
    }
