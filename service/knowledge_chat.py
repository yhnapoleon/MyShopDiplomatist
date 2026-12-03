"""Resolve buyer knowledge questions against the shop catalog or an owned order line."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import re

from fastapi import HTTPException

from .case_routing import COLORS, ORDER, knowledge_topic, order_number, personal_policy, reference_style
from .gateway import invoke
from .knowledge_search import search
from .knowledge_store import DEMO_AS_OF, eligible_segments, get_release, named_fit_products, validate_segments


STYLE_SKUS = {"常规": "regular", "联名": "collab"}
DEMO_CHARGER = "6942297802"
EVENT_LABELS = {"ordered": "下单", "delivered": "签收", "applied": "申请", "submitted": "申请"}
SHOP_TIME = timezone(timedelta(hours=8))
PROMPTS = {
    "device": "请告诉我完整的设备型号，例如 iPhone 15。",
    "cable": "请说明线材两端的接口，例如 USB-C to USB-C。",
    "sku": "请说明要查哪款商品。",
    "order_ref": "请提供这笔订单的订单号。",
    "line": "请说明订单商品行号或商品颜色。",
    "activity": "这条订单商品缺少活动归属，需核实参加的是哪项活动。",
    "as_of": "尚缺这件商品的实际事件时间，需核实后才能判断适用条款。",
    "order": "在本人本店订单中没有找到该商品，请核对订单和商品行。",
}
DEVICE = re.compile(r"(iPhone|小米|Xiaomi|Pixel|Galaxy|Redmi|红米|荣耀|Honor|Huawei|华为|OPPO|vivo|OnePlus)\s*([a-z]*\d+[a-z0-9+.-]*(?:\s+(?!(?:USB|Type-C|Lightning|to|with|and|or)\b)[a-z][a-z0-9+.-]*)*)", re.I)
CABLE = re.compile(r"(?:USB[- ]?[AC]|Type[- ]?C|Lightning)\s*(?:to|转|至|到|对|↔|[-–])\s*(?:USB[- ]?[AC]|Type[- ]?C|Lightning)", re.I)
PROMISE = re.compile(r"(?:客服|商家|商户|主播|直播间|店员|页面|平台).{0,12}(?:承诺|答应|说过|说|写着)|(?:你们|明明|当时|之前).{0,6}(?:承诺|说好|说过)|说法不一")


def _device(text):
    match = DEVICE.search(text)
    if match:
        brand = {"iphone": "iPhone", "xiaomi": "Xiaomi", "小米": "Xiaomi", "pixel": "Pixel"}.get(match[1].lower(), match[1])
        suffix = re.match(r"\s*([\u4e00-\u9fff]{0,8}(?:版|系列))", text[match.end():])
        return f"{brand} {match[2].rstrip('.')}" + (suffix[1] if suffix else "")
    return None


def _cable(text):
    match = CABLE.search(text)
    if not match:
        return None
    ends = re.findall(r"USB[- ]?[AC]|Type[- ]?C|Lightning", match[0], re.I)
    return " to ".join("Lightning" if end.lower() == "lightning" else "USB-" + end[-1].upper() for end in ends)


def _sku(text):
    match = re.search(r"(?<![a-z0-9])SKU[：:\s]*([a-z0-9][a-z0-9_.-]*)", text, re.I) or re.search(r"(?<![\dA-Za-z-])(\d{10})(?![\dA-Za-z-])", text)
    return match[1] if match else None


def _catalog_model(cur, merchant, query, question):
    # Merchant-added models can appear before a clarification. Resolve only
    # against released compatibility rows for this SKU and instant.
    rows = eligible_segments(cur, merchant, query["as_of"], kind="compatibility", sku=query["sku"], release=query.get("release"),
                             region=query.get("region"), activity=query.get("activity"), event=query.get("event"))
    models = {row["device"] for row in rows if row.get("device")}
    hits = []
    for model in models:
        pattern = re.escape(model).replace(r"\ ", r"\s*")
        if re.search(r"(?<![a-z0-9])" + pattern + r"(?![a-z0-9+.-]|\s*[A-Za-z0-9]+(?:\s|$)|系列|青春版|专业版|至尊版)", question, re.I):
            hits.append(model)
    return (hits[0] if len(hits) == 1 else None), bool(models)


def update_subject(state, text, seq):
    """Carry compatible follow-up slots. A new topic or an explicit current-time query
    starts from a fresh subject, so old order times cannot silently constrain it."""
    previous = state.get("knowledge") or {}
    topic = knowledge_topic(text) or ("return" if re.search("能退|可以退|能不能退", text) else previous.get("topic") or "faq")
    current = bool(re.search(r"现在|当前|今天买|本次新购|如果(?:今天)?买|店里一般", text))
    changed = topic != previous.get("topic") or current
    if changed:
        state.pop("flow_wait", None)
        state.pop("flow_confirmed", None)
    subject = {} if changed else dict(previous)
    # A bare model or cable fills a missing prerequisite for the original
    # usage question (for example, fast charging versus ordinary charging).
    selects_prerequisite = previous.get("pending_field") and not re.search(r"快充|无线充|普通充|有线充|怎么|如何|能否|能不能|可以.*吗", text)
    if not changed and previous.get("topic_question") and (selects_prerequisite or ORDER.fullmatch(text.strip()) or not knowledge_topic(text)):
        prior_question = previous["topic_question"]
        if previous.get("pending_field") == "device" and _device(text):
            prior_question = DEVICE.sub("该设备", prior_question)
            subject["topic_question"] = prior_question
        question = prior_question + " " + text
    else:
        question = text
        subject["topic_question"] = text
    subject.update(topic=topic, question=question)
    named = order_number(text)
    if named and named != subject.get("order_ref"):
        for key in ("line", "region", "color"):
            subject.pop(key, None)
    if named:
        subject["order_ref"] = named
    if personal_policy(text):
        subject["personal"] = True
    elif changed and not current and re.search(r"这(?:一)?(?:笔|件)|那(?:一)?(?:笔|件)|当时", text) and previous.get("order_ref"):
        subject.update(order_ref=previous["order_ref"], personal=True)
    for style, sku in STYLE_SKUS.items():
        if style in text:
            subject["sku"] = sku
    if _sku(text):
        subject["sku"] = _sku(text)
    if topic == "faq" and re.search("定制|印花", text):
        subject["sku"] = "custom-print"
    line = re.search(r"(?:商品)?(?:第?\s*(\d+)\s*行|行\s*(\d+))", text)
    if line:
        subject["line"] = line[1] or line[2]
    color = next((c for c in COLORS if c in text), None)
    if color:
        subject.update(color=color)
        if not line:
            subject.pop("line", None)
    device = _device(text)
    if device and device != subject.get("device"):
        if state.get("flow_wait", {}).get("field") == "cable_spec":
            state.pop("flow_wait", None)
        subject.pop("cable", None)
        subject["device"] = device
    cable = _cable(text)
    if cable:
        subject["cable"] = cable
    if previous.get("pending_field") == "sku" and not changed and not subject.get("sku"):
        subject["sku"] = text.strip()
    # Other product names/unknown cables still need an exact catalog check.
    if topic == "compatibility" and previous and not device and not cable:
        if previous.get("pending_field") == "device" and not knowledge_topic(text):
            subject["device"] = text.strip()
        if previous.get("pending_field") == "cable" and not knowledge_topic(text):
            subject["cable"] = text.strip()
    state["knowledge"] = subject
    if subject.get("order_ref"):
        state["query"] = {"order_ref": subject["order_ref"]}
    else:
        state.pop("query", None)


def _instant(value):
    if not value:
        return None
    stamp = datetime.fromisoformat(str(value))
    return (stamp if stamp.tzinfo else stamp.replace(tzinfo=SHOP_TIME)).isoformat()


def _missing(field, message=None):
    return {"evidence_status": "clarify", "evidence": [], "missing_fields": [field],
            "message": message or PROMPTS[field], "trace": {}}


def _order_scope(cur, conv, case, params, topic):
    if conv["buyer"].startswith("guest:"):
        raise HTTPException(403, "请先登录，再查询本人的订单。")
    order = params.get("order_ref")
    if not order:
        return None, _missing("order_ref")
    receipt = invoke(cur, conv, "get_order", {"order_ref": order}, case=case)
    items = [i for i in receipt["items"] if (not params.get("line") or i["line"] == params["line"])
             and (not params.get("color") or i["color"] == params["color"])]
    if not items:
        return None, _missing("order")
    if len(items) > 1:
        choices = "、".join(f"第 {i['line']} 行 {i['label']}" for i in items)
        return None, _missing("line", choices + "。请回复商品行号或颜色。")
    item = items[0]
    if topic == "activity" and not item.get("activity"):
        return None, _missing("activity")
    if topic in ("return", "activity"):
        from .knowledge_store import policy_events
        scope = {"release": conv.get("_knowledge_release"), "sku": item["sku"], "activity": item.get("activity"), "region": item.get("region")}
        events = policy_events(cur, conv["merchant"], topic, **scope)
    else:
        events = {"ordered"}
    applicable, missing_times = [], []
    for event in events:
        if event == "ordered":
            stamp, source = item.get("placed_at"), "get_order.placed_at"
        elif event in ("applied", "submitted"):
            stamp, source = item.get("submitted_at"), "get_order.submitted_at"
        elif event == "delivered":
            shipment = invoke(cur, conv, "get_shipment", {"order_ref": order, "line": item["line"]}, case=case)
            scans = [p.get("delivery_scan") for p in shipment["packages"]]
            times = {scan["scanned_at"] for scan in scans if scan}
            stamp = next(iter(times)) if len(times) == 1 and all(scans) and shipment["link_status"] == "complete" else None
            source = "get_shipment.delivery_scan"
        else:
            return None, _missing("as_of", "已发布条款的适用事件尚未明确，需核实应使用的业务凭据。")
        if not stamp:
            missing_times.append(EVENT_LABELS[event])
            continue
        stamp = _instant(stamp)
        if topic not in ("return", "activity") or eligible_segments(cur, conv["merchant"], stamp, kind=topic, event=event, **scope):
            applicable.append((event, stamp, source))
    if missing_times:
        return None, _missing("as_of", f"{order} 商品行 {item['line']} 缺少能核定适用条款的{'、'.join(missing_times)}时间。")
    if len(applicable) > 1:
        labels = "、".join(EVENT_LABELS[event] for event, _, _ in applicable)
        return None, _missing("as_of", f"该订单行在{labels}时分别有适用材料，需进一步核实具体条款。")
    if not applicable:
        return None, {"evidence_status": "missing", "evidence": [], "missing_fields": ["policy"], "trace": {},
                      "message": "这笔订单的实际事件时点没有可核实的适用条款。"}
    event, stamp, source = applicable[0]
    return {"order_ref": order, "line": item["line"], "sku": item["sku"], "event": event,
            "as_of": _instant(stamp), "source": source, "activity": item.get("activity"),
            "region": item.get("region"), "paid_cents": item.get("paid_cents"),
            "order_paid_cents": item.get("order_paid_cents")}, None


def _public_activity(cur, merchant, params, query):
    from .knowledge_store import activity_catalog
    rows = activity_catalog(cur, merchant, query["as_of"], sku=query.get("sku"), region=query.get("region"), release=query.get("release"))
    options = {}
    for row in rows:
        options.setdefault((row["activity"], row["sku"], row["event"]), []).append(row)
    explicit = params.get("activity")
    question = params["question"].casefold()
    if explicit:
        options = {k: v for k, v in options.items() if k[0] == explicit}
    else:
        named = {k: v for k, v in options.items() if k[0].casefold() in question or any(
            label.casefold() in question for row in v for label in
            (row["title"], re.sub(r"(?:促销)?活动$", "", row["title"])) if len(label.strip()) >= 2)}
        if named:
            options = named
        elif len(options) > 1:
            # A product or prize name can identify the right campaign even when
            # the buyer doesn't know its registered title.
            from .knowledge_rank import tokens
            words = {w for w in tokens(question, merchant) if len(w) > 1} - {
                "活动", "优惠", "参加", "下单", "订单", "赠品", "商品", "现在", "哪个", "什么", "可以"}
            relevant = {k: v for k, v in options.items() if any(
                word in (row["title"] + " " + row["text"]).casefold() for word in words for row in v)}
            if len(relevant) == 1:
                options = relevant
    if len(options) == 1:
        activity, sku, event = next(iter(options))
        query.update(activity=activity, sku=sku or query.get("sku"), event=event)
        return None
    if not options:
        return {"evidence_status": "missing", "evidence": [], "missing_fields": ["activity"], "trace": {},
                "message": "本店当前没有与这项活动及商品匹配的已发布条款。"}
    labels = "、".join(dict.fromkeys(f"{v[0]['title']}（{k[1] or '全店'}）" for k, v in options.items()))
    return _missing("activity", f"有多项适用活动，请说明活动名或商品 SKU。可选活动有{labels}。")


def _search_subject(cur, conv, case, params):
    question = params["question"]
    topic = params.get("topic") or knowledge_topic(question)
    if not topic:
        topic = "size" if params.get("size") or re.search("袖长|尺码|选码", question) else "return" if "退" in question else "faq"
    query = {k: params[k] for k in ("sku", "size", "device", "cable", "region") if params.get(k)}
    query["release"] = conv.get("_knowledge_release")
    if _sku(question):
        query.setdefault("sku", _sku(question))
    if not query.get("device") and _device(question):
        query["device"] = _device(question)
    if not query.get("cable") and _cable(question):
        query["cable"] = _cable(question)
    if topic == "compatibility" and conv["merchant"] == "electronics":
        if len({m[0].casefold() for m in DEVICE.finditer(question)}) > 1:
            return _missing("device", "问题里有多个设备型号，请先指定其中一个型号。")
        query.setdefault("sku", DEMO_CHARGER)
    if topic == "faq" and re.search("定制|印花", question):
        query.setdefault("sku", "custom-print")
    if topic in ("wash", "size"):
        for style, sku in STYLE_SKUS.items():
            if style in question:
                query.setdefault("sku", sku)
        if not query.get("sku"):
            return _missing("sku")
    public = {"as_of": DEMO_AS_OF}
    if params.get("order_ref") or params.get("personal") or personal_policy(question):
        params = dict(params, order_ref=params.get("order_ref") or order_number(question))
        event_scope, error = _order_scope(cur, conv, case, params, topic)
        if error:
            return error
        query.update({k: event_scope[k] for k in ("sku", "region", "activity", "event", "as_of")})
    else:
        event_scope = public
        query.update(public)
        if topic == "activity":
            problem = _public_activity(cur, conv["merchant"], params, query)
            if problem:
                return problem
        if topic == "return":
            from .knowledge_store import policy_events
            scope = {k: query[k] for k in ("sku", "region", "release") if query.get(k)}
            events = [event for event in policy_events(cur, conv["merchant"], topic, **scope)
                      if eligible_segments(cur, conv["merchant"], query["as_of"], kind=topic, event=event, **scope)]
            if len(events) > 1:
                named = [event for event in events if event and EVENT_LABELS.get(event, event) in question]
                if len(named) != 1:
                    return _missing("event", "本店有按不同事件适用的退货条款，请说明想了解下单、签收还是申请时的规则。")
                events = named
            query["event"] = next(iter(events), None)
    if topic == "compatibility" and query.get("sku") and not query.get("device"):
        query["device"], has_models = _catalog_model(cur, conv["merchant"], query, question)
        if not has_models:
            return {"evidence_status": "missing", "evidence": [], "missing_fields": [],
                    "message": "该商品在当前资料版本无已发布的设备适配记录。补充设备型号也不能据此作答。",
                    "event_scope": event_scope, "trace": {"eligible_count": 0}}
    result = search(cur, conv["merchant"], question, topic=topic, **query)
    return dict(result, event_scope=event_scope)


def buyer_search(cur, conv, case, args):
    """Gateway adapter. Caller-supplied parameters never set a transaction's event,
    time, region, activity or SKU. Only an owned line can supply those fields."""
    params = args.model_dump(exclude_none=True) if hasattr(args, "model_dump") else dict(args)
    question = params["question"]
    if params.get("topic") in (None, "size") and not knowledge_topic(question) and any(s in question for s in STYLE_SKUS):
        from .dialogue import size_mentions
        mentions = size_mentions(question, {})
        products = (case or {}).get("state", {}).get("fit_skus", STYLE_SKUS)
        if mentions and not params.get("reference_sku"):
            named, ambiguity = named_fit_products(cur,conv["merchant"],conv.get("_knowledge_release"),question)
            if ambiguity:
                return _missing("sku",ambiguity)
            products = named or products
        sizes = {products[style]: question[start:end].upper() for style, (start, end) in mentions.items()}
        if sizes:
            params["topic"] = "size"
            ref = reference_style(question)
            target_style = ("常规" if ref=="联名" else "联名") if ref else (
                "联名" if "联名" in mentions else "常规")
            params.setdefault("sku", products[target_style])
            if len(sizes) == 2 and params["sku"] in products.values():
                params.setdefault("reference_sku", next(sku for sku in products.values() if sku != params["sku"]))
            params.setdefault("target_size", sizes.get(params["sku"]))
            if params.get("reference_sku"):
                params.setdefault("reference_size", sizes.get(params["reference_sku"]))
    mentioned = {m[0].upper() for m in ORDER.finditer(params["question"])}
    if len(mentioned) > 1 or (params.get("order_ref") and mentioned and params["order_ref"].upper() not in mentioned):
        raise HTTPException(422, "请说明本次要查的单一订单号。")
    order_reference = personal_policy(params["question"]) or (
        re.search(r"这件|那件|这个|刚才", params["question"]) and case and case.get("kind") in ("refund", "shipment"))
    if order_reference and not mentioned and not params.get("order_ref") and case:
        previous = case.get("state") or {}
        selection = previous.get("selected") or previous.get("knowledge") or previous.get("query") or {}
        params.update({k: selection[k] for k in ("order_ref", "line") if k not in params and selection.get(k)})
    params["size"] = params.get("target_size") or params.get("size")
    if params.get("reference_sku") and (params.get("order_ref") or personal_policy(params["question"])):
        raise HTTPException(422, "订单条款按本人订单行逐件查询。")
    first = _search_subject(cur, conv, case, params)
    if not params.get("reference_sku"):
        return first
    second = _search_subject(cur, conv, case, dict(params, sku=params["reference_sku"], size=params.get("reference_size"), topic="size"))
    return {"evidence_status": first["evidence_status"] if first["evidence_status"] == second["evidence_status"] else "partial",
            "sku_status": {params["sku"]: first["evidence_status"], params["reference_sku"]: second["evidence_status"]},
            "evidence": first["evidence"] + second["evidence"], "missing_fields": sorted(set(first["missing_fields"] + second["missing_fields"])),
            "trace": {"target": first["trace"], "reference": second["trace"]}, "event_scope": first.get("event_scope")}


def _citation(row, as_of):
    return dict(row, ref=str(row["segment_id"]), doc_revision=row["revision"], as_of=as_of)


def _public_evidence(result):
    as_of = (result.get("event_scope") or {}).get("as_of", DEMO_AS_OF)
    return [_citation(row, as_of) for row in result["evidence"]]


def fit_reply(cur, conv, state, seq, audit, question, *, retrieved=None):
    if conv["merchant"] != "apparel":
        return {"text": "这家数码店没有服饰尺码表。可以咨询充电设备兼容性。", "pending_question": None}
    details, missing, rows, evidence = [], [], {}, []
    unavailable = conflict = False
    prior = state.get("rows", {})
    for style, sku in state.get("fit_skus", STYLE_SKUS).items():
        slot = state.get("sizes", {}).get(style)
        if not slot:
            missing.append(f"请指定{style}款的尺码")
            continue
        args = {"sku": sku, "topic": "size", "size": slot["value"], "question": question}
        if retrieved is None:
            result = _search_subject(cur, conv, None, args)
            audit("search_knowledge", args, result)
        else:
            status = retrieved.get("sku_status", {}).get(sku, retrieved["evidence_status"])
            result = dict(retrieved, evidence_status=status)
        found = [r for r in _public_evidence(result) if r.get("sku") == sku and r.get("size") == slot["value"]]
        if result["evidence_status"] == "conflict":
            conflict = True
            refs = []
            for row in found:
                evidence.append(row)
                refs.append(f"[{len(evidence)}]")
            missing.append(f"{style}款 {slot['value']} 码有相互冲突的规格记录 {' '.join(refs)}，已交坐席核实")
            continue
        if result["evidence_status"] == "unavailable":
            unavailable = True
            missing.append(f"{style}款 {slot['value']} 码暂时无法检索，请稍后重试")
            continue
        if result["evidence_status"] not in ("supported", "partial") or len(found) != 1:
            missing.append(f"{style}款缺少可确认的 {slot['value']} 码袖长记录")
            continue
        if result["evidence_status"] == "partial":
            missing.append(f"{style}款 {slot['value']} 码缺少" + "、".join(result["missing_fields"]) + "的依据")
        citation = found[0]
        fields = citation["fields"]
        value = fields.get("sleeve_cm", fields.get("value"))
        unit, method = fields.get("unit"), fields.get("method")
        if value is None or not unit:
            missing.append(f"{style}款 {slot['value']} 码缺少袖长数值或单位")
            continue
        old = prior.get(style) or {}
        same_measurement = (not old.get("segment_id") and unit == "cm" and old.get("style") == style
                            and old.get("size") == slot["value"] and old.get("sleeve_cm") == value)
        source_seq = old.get("source_seq", seq) if same_measurement or old.get("segment_id") == citation["segment_id"] else seq
        row = dict(citation, style=style, size=slot["value"], measurement=value, unit=unit, method=method,
                   source_seq=source_seq, source=f"{citation['title']} · {citation['locator']}",
                   depends_on={"sizes." + style: slot.get("version", 1)})
        if unit == "cm":
            row["sleeve_cm"] = value
        rows[style] = row
        evidence.append(row)
        details.append(f"{style}款 {slot['value']} 码袖长 {value} {unit}" + (f"（{method}）" if method else "") + f" [{len(evidence)}]")
    if len(rows) == 2:
        base, target = rows.values()
        if base["unit"] == target["unit"] and base["method"] and base["method"] == target["method"]:
            delta = Decimal(str(target["measurement"])) - Decimal(str(base["measurement"]))
            details.append("两款等长" if delta == 0 else f"{'联名' if delta > 0 else '常规'}款长 {abs(delta):f} {base['unit']}")
        else:
            details.append("两张表的单位或测量口径尚未统一，无法直接比较差值")
    state["rows"] = rows
    status = ("partial" if rows else "missing") if missing else "supported"
    if conflict:
        status = "conflict"
        state["handoff"] = {"reason": "conflicting_sources", "question": question, "source_seq": seq,
                            "evidence": evidence, "pending": "核对同款同码的规格冲突。"}
    elif unavailable and not rows:
        status = "unavailable"
    return {"text": "；".join(details + missing) + "。", "evidence": evidence,
            "evidence_status": status,
            "missing_fields": missing, "event_scope": {"as_of": DEMO_AS_OF}, "pending_question": "；".join(missing) or None}


def knowledge_reply(cur, conv, case, state, seq, audit, text, *, retrieved=None):
    params = state["knowledge"]
    try:
        result = retrieved if retrieved is not None else _search_subject(cur, conv, case, params)
    except HTTPException as exc:
        if exc.status_code == 403 and not conv["buyer"].startswith("guest:"):
            result = {"evidence_status": "unavailable", "evidence": [], "missing_fields": ["order_receipt"],
                      "message": "本店暂未开放所需的订单凭据查询，当前无法确定适用条款。", "trace": {}}
        elif exc.status_code == 404:
            result = _missing("order")
        else:
            raise
    if retrieved is None:
        audit("search_knowledge", params, result)
    evidence = _public_evidence(result)
    status, fields = result["evidence_status"], result["missing_fields"]
    pending = result.get("message")
    scope = result.get("event_scope") or {}
    parts = []
    if scope.get("order_ref"):
        parts.append(f"订单 {scope['order_ref']} 第 {scope['line']} 行按{EVENT_LABELS[scope['event']]}时间 {scope['as_of']} 查阅。")
        if scope.get("paid_cents") is not None:
            parts.append(f"订单记录显示该行实付 {Decimal(scope['paid_cents']) / 100:.2f} 元。")
    for n, row in enumerate(evidence, 1):
        if row["kind"] == "compatibility":
            entry = row["fields"]
            condition = f"，线材要求为 {entry['cable']}" if entry.get("cable") else ""
            parts.append(f"兼容表列明 {entry['device']} {entry['result']}{entry['usage']}（{entry['protocol']}）{condition}。[{n}]")
        else:
            parts.append(f"{row['text']} [{n}]")
        for parent in row.get("parents", []):
            if parent.get("role") in ("exception", "condition") and parent["text"] not in row["text"]:
                parts.append(f"{parent['text']} [{n}]")
    if status == "needs_cable":
        pending = PROMPTS["cable"]
    elif status == "clarify" and not pending:
        pending = " ".join(PROMPTS.get(field, f"请补充{field}。") for field in fields)
    elif status == "unavailable":
        pending = pending or "知识检索暂时不可用，请稍后重试。"
    elif status == "missing":
        pending = pending or ("本店已发布资料中缺少该型号或条件的明确记录。" if params["topic"] == "compatibility" else "本店已发布资料中缺少能回答这个问题的原文。")
    elif status == "partial":
        pending = "关于" + "、".join(fields) + "，现有资料缺少可核实的依据。"
    elif status == "unsupported" and evidence and params.get("cable") and evidence[0]["fields"].get("result") != "不支持":
        parts.append(f"你提供的是 {params['cable']}，与这行要求的线材不符。")
    if status == "conflict" or PROMISE.search(text):
        pending = "请坐席核对上述原文及买家的具体承诺。"
        state["handoff"] = {"reason": "conflicting_sources" if status == "conflict" else "claimed_promise",
                            "question": text, "source_seq": seq, "evidence": evidence, "event_scope": scope, "pending": pending}
        parts.append("已将这项争议及可定位的依据交给坐席。")
    elif status == "supported" and scope.get("order_ref") and params["topic"] == "activity":
        if len(evidence) == 1 and scope.get("paid_cents") is not None:
            row = evidence[0]
            conditions = row["fields"].get("conditions", "")
            threshold = re.search(r"实付满\s*(\d+(?:\.\d+)?)\s*元", row["text"])
            if threshold and "订单行" in conditions and "实付" in conditions:
                meets = Decimal(scope["paid_cents"]) >= Decimal(threshold[1]) * 100
                parts.append(f"该行实付{'达到' if meets else '低于'} {threshold[1]} 元的金额门槛 [1]。")
        parts.append("赠品是否已发放还需核对该笔订单的发放记录。")
    if pending:
        parts.append(pending)
    params["pending_field"] = "cable" if status == "needs_cable" else next(iter(fields), None)
    if scope.get("line"):
        params["line"] = scope["line"]
    state["evidence"] = evidence
    return {"text": "\n".join(parts), "evidence": evidence, "evidence_status": status, "missing_fields": fields,
            "event_scope": scope, "pending_question": pending}


def knowledge_enabled(cur, merchant, *, lock=False):
    cur.execute("SELECT enabled FROM merchant_tool_permission WHERE merchant=%s AND tool='search_knowledge'"
                + (" FOR SHARE" if lock else ""), (merchant,))
    row = cur.fetchone()
    return bool(row and row["enabled"])


def still_current(cur, merchant, snapshot, reply):
    release, enabled, pinned = snapshot
    permitted = knowledge_enabled(cur, merchant, lock=True)
    current = get_release(cur, merchant, lock=True)
    if (not pinned and current != release) or permitted != enabled:
        return False
    evidence = reply.get("evidence", [])
    return validate_segments(cur, merchant, (reply.get("event_scope") or {}).get("as_of", DEMO_AS_OF),
                             [r["segment_id"] for r in evidence], release=release)
