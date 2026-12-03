"""Public policy decisions evaluated from the identified order line, shop terms and buyer statement."""

import re
from datetime import datetime
from pathlib import Path
from .advisor_catalog import PRODUCTS, check


def public_policy(cur, shop, release):
    cur.execute(
        """SELECT d.title,d.revision,o.content FROM merchant_release r
      JOIN knowledge_member m ON m.merchant=r.merchant AND m.release_id=r.knowledge_release_id
      JOIN knowledge_document d ON (d.merchant,d.revision)=(m.merchant,m.revision)
      JOIN knowledge_original o ON (o.merchant,o.sha256)=(d.merchant,d.sha256)
      WHERE r.merchant=%s AND r.release_id=%s AND d.document_key='return-policy'
      AND d.valid_from<=now() AND (d.valid_until IS NULL OR d.valid_until>now()) AND NOT EXISTS
      (SELECT FROM knowledge_revocation x WHERE (x.merchant,x.revision)=(d.merchant,d.revision))""",
        (shop, release),
    )
    row = cur.fetchone()
    if not row:
        return None
    return dict(
        title=row["title"],
        revision=row["revision"],
        text=bytes(row["content"]).decode("utf-8-sig").replace("\r\n", "\n").strip(),
    )


def confirmed_empty_parcel(cur, conv, order, line):
    key=(conv["merchant"],conv["buyer"],order,line)
    cur.execute(
        """SELECT 1 FROM case_view v JOIN service_ticket s ON s.case_id=v.id JOIN conversation c ON c.id=v.conversation_id
      WHERE c.merchant=%s AND c.buyer=%s AND v.state->'complaint_target'->>'order_ref'=%s AND v.phase='resolved'
      AND v.state->'complaint_target'->>'line'=%s AND s.evidence->>'confirmed_empty'='true'
      AND EXISTS (SELECT FROM shipment_component sc WHERE (sc.merchant,sc.buyer,sc.order_ref,sc.line,sc.package)
                  =(c.merchant,c.buyer,%s,%s,v.state->'complaint_target'->>'package'))
      AND (SELECT count(*) FROM shipment_component sc WHERE (sc.merchant,sc.buyer,sc.order_ref,sc.line)=(c.merchant,c.buyer,%s,%s))=1 LIMIT 1""",
        (*key, order, line, order, line),
    )
    return bool(cur.fetchone())


def assess(cur, conv, order, line, text, release, exchange=False, *, applying=False, conditions=None):
    key = (conv["merchant"], conv["buyer"], order, line)
    cur.execute(
        """SELECT l.label,l.variant,t.fulfillment,t.purchased_quantity,l.placed_at,p.scanned_at,p.status,
                current_date AS today FROM order_line l LEFT JOIN refund_line_terms t USING(merchant,buyer,order_ref,line)
                LEFT JOIN parcel p ON (p.merchant,p.package)=(l.merchant,l.package)
                WHERE (l.merchant,l.buyer,l.order_ref,l.line)=(%s,%s,%s,%s)""",
        key,
    )
    row = cur.fetchone()
    policy = public_policy(cur, conv["merchant"], release)
    checks = []
    result = "clarify"
    message = "请先选择本人订单里的具体商品。"
    mode = "待核对"

    def step(title, code, rule, fact, outcome):
        checks.append(check(title, code, rule, fact, outcome))

    target = None
    if row:
        f = row["fulfillment"]
        name = {"unshipped": "未发货", "shipped": "运输中", "delivered": "已签收"}.get(
            f, "履约状态未知"
        )
        mode = (
            "同款换规格" if exchange else "仅退款" if f == "unshipped" else "退货退款"
        )
        step(
            "核对办理类型",
            "TX-1",
            "未发货可撤单；已收到实物一般先寄回。换货需核对原款和目标规格。",
            order + " · " + row["label"] + " · " + name,
            mode,
        )
        verified_empty = f == "delivered" and not exchange and confirmed_empty_parcel(cur, conv, order, line)
        if policy:
            step(
                "店铺条款",
                "R-1",
                next(
                    (
                        line
                        for line in policy["text"].splitlines()
                        if line.strip() and not line.startswith("#")
                    ),
                    "",
                ),
                policy["title"] + " · 版本 " + policy["revision"][:10],
                "已核对发布版本",
            )
        if not policy or not f:
            result, message = (
                "human",
                "缺少可核验的店铺条款或履约信息，需要售后专员核实。",
            )
        elif (
            policy["text"]
            != (
                Path(__file__).parent
                / "knowledge_seed"
                / conv["merchant"]
                / "退货政策.md"
            )
            .read_text(encoding="utf-8-sig")
            .strip()
        ):
            result, message = (
                "human",
                "这份条款已经更新，请专员按当前发布版本复核申请。",
            )
        elif (conditions.get("dispute") in ("quality","battery","damage")
              or (conditions.get("dispute")=="empty" and not verified_empty)
              if conditions is not None else re.search(
            "破损|断了|质量|假货|鼓包|赔偿|损坏|瑕疵|货不对板|开裂",
            re.sub(
                "没有质量问题|没质量问题|质量没问题|质量没有问题|不是质量问题|没有破损|没有瑕疵",
                "",
                text,
            ),
        )):
            result, message = (
                "human",
                "涉及质量或责任认定，请保留商品和包装照片，由售后专员核实承担方。",
            )
            if (conditions.get("dispute")=="battery" if conditions is not None else "鼓包" in text) and conv["merchant"] == "electronics":
                message = "电池鼓包，按本店政策请勿自行寄送。售后专员将联系你安排回收。"
            step(
                "质量与安全",
                "R-EX",
                "质量与责任由售后专员核实。"
                + (
                    "电池鼓包按 R-1 先安排回收。"
                    if conv["merchant"] == "electronics"
                    else ""
                ),
                text,
                message,
            )
        elif (
            not exchange
            and (applying or re.search(
                "退一件|我要退|想退|帮我退|申请退款|撤单|取消.{0,5}订单", text
            ))
            and (not conditions.get("reason") if conditions is not None else not re.search(
                "原因.{1,30}|因为.{1,30}|买错|拍错|下错|重复|不想要|不需要|不要了|不喜欢|不合适|不合身|偏[大小]|太[大小]|多买|来不及|等太久|尺码|颜色|质量|空包|未穿|没穿",
                text,
            ))
        ):
            result, message = (
                "clarify",
                "请告诉我这次想退的原因，例如买错规格、重复购买，还是商品本身有问题？",
            )
            step(
                "申请原因",
                "AS-1",
                "买家说明原因后，按普通退换或质量争议处理。",
                text,
                "等待补充",
            )
        elif f == "unshipped":
            result, message = (
                ("clarify", "尚未发货，可以按发货前改规格核对拣货状态和目标库存；可改时会展示方案供你确认。")
                if exchange
                else (
                    "direct",
                    "尚未发货；核对件数和金额并确认后，可以原路退款，无需寄回。",
                )
            )
        elif f == "shipped":
            result, message = (
                "clarify",
                "包裹已经发出，可以先查最新物流。签收后可按商品状态核对寄回条件；如需拦截，可为这只包裹请求履约协助。",
            )
        else:
            shop = conv["merchant"]
            fact = (
                row["scanned_at"] if row["status"] and "签收" in row["status"] else None
            )
            days = (
                (row["today"] - datetime.fromisoformat(fact).date()).days
                if fact
                else None
            )
            if verified_empty and not exchange:
                result, message, mode = (
                    "review",
                    "本单已有办结的空包争议，可免寄回，由商家核实退款件数。",
                    "争议免寄回",
                )
            elif (conditions.get("no_return") if conditions is not None else re.search("仅退款|只退款|不寄回", text)) and not exchange:
                result, message = (
                    "clarify",
                    "商品已签收，当前资料支持退货退款。若确有少件或空包，请说明实收情况以便核查。",
                )
            elif shop=="electronics" and not exchange and (days is None or not 0<=days<=7):
                result,message,mode="human","需复核签收记录与七日无理由窗口，质量及履约争议可单独办理。","核对时限"
                step("签收及期限","R-1.1","普通数码配件自签收次日起七日内可申请无理由退货。",str(fact or "缺少签收日期"),message)
            elif shop == "apparel":
                known_clause = all(
                    word in policy["text"]
                    for word in ("七天", "未穿着", "吊牌", "原包装", "定制")
                )
                step(
                    "申请时限",
                    "R-1.1",
                    "从签收次日起计算七天。",
                    f"签收 {fact}，相隔 {days} 天" if fact else "缺少签收回执",
                    "在时限内" if days is not None and 0 <= days <= 7 else "需要核实",
                )
                bad = re.search(
                    "剪了|剪掉|吊牌(?:没了|已剪|不在)|(?:已|已经)穿过|原包装(?:丢了|没了)|印制定制",
                    text,
                )
                intact = (
                    bool(re.search("吊牌(?:都?在|完整|没剪|还在|完好)", text))
                    and bool(re.search("未穿|没穿|全新", text))
                    and bool(re.search("原包装(?:还?在|完整|齐全|完好)|包装齐全", text))
                )
                if conditions is not None:
                    values = [conditions.get(k) for k in ("unworn","tags","packaging")]
                    bad = [text] if False in values else None
                    intact = all(v is True for v in values)
                if not known_clause:
                    result, message = "human", "店铺更新了条款，需要专员按新条款复核。"
                elif (
                    days is None
                    or days < 0
                    or days > 7
                    or bad
                    or "定制" in row["label"]
                ):
                    result, message = (
                        "human",
                        "这笔申请需要人工核实。"
                        + ("买家说明：" + bad[0] + "。" if bad else "")
                        + "普通七天退换条件未全部满足，可以向专员说明实际情况。",
                    )
                elif not intact:
                    result, message = (
                        "clarify",
                        "请确认商品是否未穿着、吊牌和原包装是否完整，我再核对退换条件。",
                    )
                else:
                    result, message = (
                        "return",
                        "符合本店普通退换条件；确认后按指引寄回，由商家验收。",
                    )
                step(
                    "商品状态",
                    "R-1.2",
                    "普通退换要求未穿着、吊牌完整、保留原包装；印制定制商品另核。",
                    text,
                    "需要核实"
                    if result == "human"
                    else "等待补充"
                    if not intact
                    else "买家已确认",
                )
            else:
                missing = re.search(
                    "(?:说明书|配件|原包装).{0,3}(?:丢了|缺失|找不到|不在|没有|不齐)|缺(?:少)?(?:说明书|配件|原包装)",
                    text,
                )
                intact = (
                    not missing
                    and bool(re.search("包装.{0,8}(齐全|完整|都在)|原包装在", text))
                    and bool(re.search("配件.{0,6}(齐全|完整|都在)", text))
                    and "说明书" in text
                )
                if conditions is not None:
                    values = [conditions.get(k) for k in ("packaging","manual","accessories")]
                    missing = False in values
                    intact = all(v is True for v in values)
                result, message = (
                    ("return", "可按本店退件流程申请，商家收件时核实包装和配件。")
                    if intact
                    else (
                        "human",
                        "你说明退件资料有缺失，需要专员核对可接受的处理方式。",
                    )
                    if missing
                    else ("clarify", "请确认原包装、说明书和随附配件是否齐全。")
                )
                step("随附物品","R-1.2", "寄回商品时核对包装、说明书和配件。",text,message)
            if exchange and result == "return":
                sku = next(
                    (s for s in PRODUCTS if row["variant"].startswith(s + "-")), None
                )
                targets = re.findall(
                    r"(?:换(?:成|为|个|大|小|到)?\s*|要\s*)(2XL|XL|XS|[SML])(?![a-z])\s*码?", text, re.I
                )
                target = conditions.get("target") if conditions is not None else (targets[-1].upper() if targets else None)
                if sku and not target:
                    options = PRODUCTS[sku]["options"]
                    current = row["variant"][len(sku) + 1 :]
                    direction = 1 if "大一码" in text else -1 if "小一码" in text else 0
                    if (
                        direction
                        and current in options
                        and 0 <= options.index(current) + direction < len(options)
                    ):
                        target = options[options.index(current) + direction]
                if not sku:
                    result, message = (
                        "human",
                        "原订单规格缺少可换库存资料，需要专员核实。",
                    )
                elif not target:
                    result, message = (
                        "clarify",
                        "想换成哪个规格？本款可选："
                        + "、".join(PRODUCTS[sku]["options"]),
                    )
                elif (
                    target not in PRODUCTS[sku]["options"]
                    or row["variant"] == sku + "-" + target
                ):
                    result, message = "clarify", "请选择与原规格不同的本款在售规格。"
                else:
                    message = (
                        "可申请换为 " + target + " 码。确认后生成换货单，保留原订单。"
                    )
    step(
        "处置",
        "AS-2",
        "可自动办理的申请须买家确认；缺少资料先询问，权责争议转人工。",
        mode,
        message,
    )
    decision = dict(
        title="售后资格核对",
        checks=checks,
        result=result,
        summary=message,
        method=mode,
        source=policy,
        target=target,
    )

    from .scope_trace import item_scope, trace
    references = {}
    if policy:
        references["R-1"] = next((c["rule"] for c in checks if c["clause"]=="R-1"),None)
        references.update({"R-1.1":"服饰自签收次日起七天内可申请退货。",
                           "R-1.2":"商品保持未穿着、吊牌完整并保留原包装。"})
        if conv["merchant"]=="electronics":
            references["R-1.2"]="数码商品退回时应一并寄回原包装、说明书及全部随附配件。"
        if conv["merchant"]=="electronics" and "鼓包" in text:
            references["R-EX"]="电池鼓包时先联系售后安排回收，禁止自行寄送。"
    phase={"human":"需专员核实","clarify":"待补充"}.get(result,"资格已核对")
    return trace(decision,**item_scope(cur,conv,order,line if row else None),phase=phase,
                 conclusion=message,references=references)
