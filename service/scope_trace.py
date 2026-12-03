"""Public decision evidence. Adapted from TallyGuard Phase 4 rule_scope_record.validate_record.

A receipt authenticates an object and its type. A matched quote authenticates text.
The business handler supplies applicability and the action that actually occurred.
"""


def observed(key, label, unit):
    return {"key": str(key), "label": label, "unit": unit}


def validate_scope(known, unit, affected, reference=None, source=None):
    errors = []
    for key in affected:
        if key not in known:
            errors.append("unobserved_object")
        elif known[key] != unit:
            errors.append("object_kind_mismatch")
    if reference is not None:
        normalized = " ".join(reference.split())
        if not normalized or normalized not in " ".join((source or "").split()):
            errors.append("unverified_rule_reference")
    return sorted(set(errors))


def trace(
    decision,
    *,
    context,
    objects,
    unit,
    selected,
    phase,
    conclusion,
    per_check=None,
    references=None,
    receipts=(),
):
    """Persist evidence at the decision point, before subsequent turns change the world."""
    known = {o["key"]: o["unit"] for o in objects}
    source = decision.get("source") or {}
    rules = []
    for i, c in enumerate(decision.get("checks", [])):
        targets = list((per_check or {}).get(i, selected))
        quote = (references or {}).get(c["clause"])
        errors = validate_scope(known, unit, targets, quote, source.get("text"))
        rules.append(
            dict(
                clause=c["clause"],
                title=c["title"],
                applies_when=c["rule"],
                fact=c["fact"],
                outcome=c["outcome"],
                scope_unit=unit,
                affected_objects=[key for key in targets if known.get(key) == unit],
                reference=quote if quote and not errors else None,
                revision=source.get("revision") if quote and not errors else None,
                errors=errors,
            )
        )
    chosen = [key for key in selected if known.get(key) == unit]
    decision["trace"] = dict(
        version=1,
        context=context,
        objects=objects,
        selected=chosen,
        unit=unit,
        rules=rules,
        phase=phase,
        conclusion=conclusion,
        receipts=list(receipts),
    )
    return decision


def item_scope(cur, conv, order, line):
    cur.execute(
        """SELECT line,label,color FROM order_line WHERE merchant=%s AND buyer=%s AND order_ref=%s
                   ORDER BY line""",
        (conv["merchant"], conv["buyer"], order),
    )
    rows = cur.fetchall()
    objects = [
        observed(
            order + "/" + r["line"], r["label"] + " · 第 " + r["line"] + " 项", "item"
        )
        for r in rows
    ]
    return dict(
        context=order if rows else "本店订单",
        objects=objects,
        unit="item",
        selected=[order + "/" + str(line)] if line is not None else [],
    )


def parcel_scope(order, packs, selected):
    unique = {p["package"]: p for p in packs if p["package"]}
    return dict(
        context=order if packs else "本店订单",
        unit="parcel",
        selected=selected,
        objects=[
            observed(key, key + " · " + (p["status"] or "等待扫描"), "parcel")
            for key, p in unique.items()
        ],
    )


def unresolved_parcel(order, packs, message):
    from .advisor_catalog import check

    card = dict(
        title="核对包裹",
        checks=[
            check(
                "包裹归属",
                "ID-1",
                "先核对本店本人订单和包裹的关联。",
                "当前单号与申请范围尚未对应",
                "等待选择",
            )
        ],
    )
    return trace(
        card, **parcel_scope(order, packs, []), phase="待选包裹", conclusion=message
    )


def ticket_event(cur, cid, payload):
    from . import tickets
    from .advisor_catalog import check

    ref = payload["ticket_ref"]
    cur.execute(
        """SELECT c.merchant,c.buyer FROM conversation c JOIN case_view v ON v.conversation_id=c.id
           JOIN service_ticket t ON t.case_id=v.id
           WHERE c.id=%s AND v.id=%s AND %s IN (t.ref,t.escalation_ref)""",
        (cid, payload["case_id"], ref),
    )
    conv = cur.fetchone()
    if not conv:
        return
    record = tickets.lookup(cur, conv, ref)
    step = check("人工接办", "CS-TICKET", "按本事项的工单队列和领取记录确定处理进度。",
                 record["ref"] + " · " + record["queue"] + "队列", record["status"])
    card = dict(title="工单处理进度", checks=[step])
    trace(card, context=record["queue"] + "队列", objects=[observed(ref, ref, "ticket")],
          unit="ticket", selected=[ref], phase=record["status"], conclusion=record["next_step"],
          receipts=[dict(label="人工工单", value=ref)])
    existing = payload.get("decision") or {}
    graph = existing.get("trace")
    if not graph:
        payload["decision"] = card
        return
    addition = card["trace"]
    existing["checks"] = [*existing.get("checks", []), step]
    for field in ("objects", "selected", "rules", "receipts"):
        graph[field].extend(addition[field])
    graph["phase"] = record["status"]
    graph["conclusion"] += " " + record["next_step"] + "。"


def refund_event(cur, cid, payload):
    """Bind preview/approval/cancel/channel notices to their actual, conversation-owned records."""
    preview = payload.get("refund_preview")
    operation = payload.get("operation_id")
    preview_id = payload.get("preview_id") or (preview or {}).get("id")
    if not (operation or preview_id) or payload.get("role") == "buyer":
        return
    cur.execute(
        """SELECT p.id,p.frozen,p.status,o.id AS op,o.after_sale_status,o.funds_status
        FROM refund_preview p LEFT JOIN refund_operation o ON o.preview_id=p.id
        WHERE p.conversation_id=%s AND p.case_id=%s AND
        (%s::uuid IS NULL OR p.id=%s) AND (%s::uuid IS NULL OR o.id=%s)""",
        (cid, payload.get("case_id"), preview_id, preview_id, operation, operation),
    )
    r = cur.fetchone()
    if not r:
        return
    from .advisor_catalog import check

    q = r["frozen"]
    phase = "待确认"
    conclusion = "确认后提交这份退款试算。"
    receipts = [dict(label="试算编号", value=str(r["id"]))]
    decision = dict(payload.get("decision") or q.get("policy_decision") or {})
    decision["checks"] = list(decision.get("checks", []))
    if r["op"]:
        phase = "已登记"
        conclusion = "本次确认已绑定退款申请，等待后续回执。"
        if payload.get("role") == "notice":
            phase = {"completed": "已到账", "processing": "支付处理中"}.get(
                r["funds_status"], "渠道更新"
            )
            conclusion = payload["text"]
        receipts.append(dict(label="退款操作号", value=str(r["op"])))
    elif r["status"] == "canceled":
        phase, conclusion = "已取消", "这份试算已经取消。"
    detail = f"{q['label']} · {q['quantity']} 件 · ¥{q['amount_cents'] / 100:.2f}"
    decision.setdefault("title", "退款办理记录")
    decision["checks"].append(
        check(
            "本次交易范围",
            "TX-SCOPE",
            "确认绑定同一份试算的商品、件数和金额。",
            detail,
            phase,
        )
    )
    if payload.get("source") == "partner_carrier" and r["op"]:
        cur.execute(
            """SELECT parcel,max_cents,policy_version,scanned_at,approved,decision FROM care_pickup
                    WHERE operation_id=%s AND scanned_at IS NOT NULL""",
            (r["op"],),
        )
        pickup = cur.fetchone()
        if pickup:
            decision["checks"].append(
                check(
                    "揽收后先退",
                    "FR-" + str(pickup["policy_version"]),
                    "按这一笔申请的商户授权上限、合作揽收和实付预留核对。",
                    f"揽收单 {pickup['parcel']} · 单笔上限 ¥{pickup['max_cents'] / 100:.2f} · 申请 ¥{q['amount_cents'] / 100:.2f}",
                    pickup["decision"],
                )
            )
            phase = "符合先退条件" if pickup["approved"] else "按普通退件办理"
            receipts.append(dict(label="揽收回执", value=pickup["parcel"]))
    op_scope = str(r["op"] or r["id"])
    target = observed(op_scope, detail, "operation")
    trace(
        decision,
        context=q["order_ref"] + " / 商品行 " + q["line"],
        objects=[target],
        unit="operation",
        selected=[op_scope],
        phase=phase,
        conclusion=conclusion,
        receipts=receipts,
    )
    # Keep the original per-line policy checks (including their actual object type and quote).
    policy = (q.get("policy_decision") or {}).get("trace")
    if policy:
        product_rules = {c["clause"]: c for c in policy["rules"]}
        graph = decision["trace"]
        graph["rules"] = [product_rules.get(c["clause"], c) for c in graph["rules"]]
        for rule in graph["rules"]:
            if rule["clause"] == "TX-2":
                rule.update(scope_unit="item", affected_objects=policy["selected"])
        graph["objects"] = policy["objects"] + [target]
        graph["selected"] = policy["selected"] + [op_scope]
    payload["decision"] = decision
