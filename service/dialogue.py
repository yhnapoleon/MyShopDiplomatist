"""Buyer field revisions and scoped read-only simulator flows."""
import re
from copy import deepcopy
from uuid import NAMESPACE_URL, uuid5

from fastapi import HTTPException

from .gateway import invoke
from .knowledge_chat import fit_reply, knowledge_reply, update_subject
from .case_routing import (
    BARE_ORDINAL, COLORS, SINGLE_SIZE, SIZE, case_order, current_surface, implicit_style, is_handoff_request,
    order_mention, ordinal_number, resolve_case, validate_action,
)

STYLES = ("常规", "联名")
DIRECT_SIZE = re.compile(r"(常规|联名)(?:那件|款|版)?\s*(?:的?尺码)?\s*(?:从\s*[A-Za-z]+\s*码?\s*)?"
                         r"(?:改为|改成|改回|改到|换成|换回|换到|改|换|选|是|要)?\s*" + SIZE, re.I)
SHARED_SIZE = re.compile(r"(?:都是|都选|两款都|同为|均为|都用|都穿)\s*" + SIZE, re.I)
ETA = re.compile(r"什么时候(?:能|会)?(?:送|到)|何时(?:送|到)|预计|几[号点天].*(?:到|送)|多久.*(?:到|送)|今天能到|明天能到")
MISSING = re.compile(r"没收到|未收到|没拿到")


def shipment(cur, conv, selection, *, case=None, channel="refresh"):
    try:
        return invoke(cur, conv, "get_shipment", selection, case=case, channel=channel)
    except HTTPException as exc:
        if exc.status_code == 404:
            return None
        raise


def size_mentions(text, sizes):
    """Return each role's final affirmative mention with offsets in the original input."""
    mentions = [(m.start(), m[1], m.span(2)) for m in DIRECT_SIZE.finditer(text)]
    for m in SHARED_SIZE.finditer(text):
        mentions.extend((m.start(), style, m.span(1)) for style in STYLES)
    if not mentions:
        match = SINGLE_SIZE.fullmatch(text)
        style = implicit_style(sizes, text)
        if match and style:
            mentions.append((match.start(), style, match.span(1)))
        elif all(style in text for style in STYLES):
            # “比较 M 码的常规款和联名款” scopes the single size to both roles.
            common = list(re.finditer(SIZE + r"\s*码(?:的)?\s*(?=常规|联名)", text, re.I))
            if len(common) == 1:
                mentions.extend((common[0].start(), style, common[0].span(1)) for style in STYLES)
    return {style: span for _, style, span in sorted(mentions)}


def apply_size_patch(state, style, value, text, start, end, seq, expected_version=None):
    """Validate and apply one role-bound revision to a detached state; offsets count code points."""
    sizes = state.setdefault("sizes", {})
    old = sizes.get(style, {})
    old_version = old.get("version", 1 if old else 0)
    if expected_version is not None and expected_version != old_version:
        raise ValueError("size revision is stale")
    quote = text[start:end]
    if (style not in STYLES or not (0 <= start < end <= len(text))
            or quote.upper() != value or size_mentions(text, sizes).get(style) != (start, end)):
        raise ValueError("size, role and quoted span must match the source message")
    record_size(state, style, value, quote, start, end, seq)


def record_size(state, style, value, quote, start, end, seq):
    sizes = state.setdefault("sizes", {})
    old = sizes.get(style, {})
    old_version = old.get("version", 1 if old else 0)
    if old.get("value") == value:
        return
    if old:
        state.setdefault("superseded", []).append(
            dict(field=f"sizes.{style}", version=old_version, value=old["value"], source_seq=old.get("source_seq")))
    sizes[style] = {"value": value, "version": old_version + 1, "replaces_version": old_version or None,
                    "role": "reference" if style == "常规" else "target", "source_seq": seq,
                    "source": {"type": "buyer_text", "seq": seq, "start": start, "end": end, "quote": quote}}
    state.setdefault("rows", {}).pop(style, None)


def bind_selection(state, choice, source):
    selected = {k: choice[k] for k in ("order_ref", "line")}
    previous = state.get("selected")
    if previous != selected:
        version = state.get("selected_version", 1 if previous else 0)
        state["selected_version"] = version + 1
        state["selection_replaces_version"] = version or None
        state.pop("shipment", None)
    state.update(selected=selected, selection_source=source, source_seq=source["seq"])
    state.pop("surface", None)


def record_query_source(state, field, value, text, span, seq):
    if span is None:
        return
    sources = state.setdefault("query_sources", {})
    prior = sources.get(field)
    if prior and prior["value"] == value:
        return
    old_version = prior["version"] if prior else 0
    start, end = span
    sources[field] = {"value": value, "version": old_version + 1, "replaces_version": old_version or None,
                      "source": {"type": "buyer_text", "seq": seq, "start": start, "end": end, "quote": text[start:end]}}


def apply_input(case, command, seq):
    """Preserve accepted buyer inputs before asynchronous reads or a later correction."""
    state = deepcopy(case.get("state") or {})
    if state.get("applied_input_seq") == seq:
        return state
    text = command.get("text", "")
    if case["kind"] == "fit":
        for style, (start, end) in size_mentions(text, state.get("sizes", {})).items():
            apply_size_patch(state, style, text[start:end].upper(), text, start, end, seq)
    elif case["kind"] == "shipment":
        surface = state.get("surface") or {}
        options = surface.get("choices", [])
        choice = None
        by_number = BARE_ORDINAL.fullmatch(text.strip())
        ordinal_choice = by_number and not command.get("_candidates") and not command.get("_case_ordinal")
        if "action" in command:
            choice = next((o for o in options if o["ref"] == command["opaque_ref"]), None)
            if not choice:
                raise ValueError("validated order option is missing")
        elif ordinal_choice and options and current_surface(case):
            index = ordinal_number(by_number) - 1
            if 0 <= index < len(options):
                choice = options[index]
        if choice:
            bind_selection(state, choice, {"type": "option", "seq": seq, "surface_ref": surface["ref"],
                                           "opaque_ref": choice["ref"], "surface_version": surface.get("version")})
        elif not ordinal_choice:
            match = order_mention(text)
            color_mention = re.search("|".join(COLORS), text)
            correction = re.search(r"(?:改成|换成|改为|改|换|而是|应该是|，是|,是)\s*(" + "|".join(COLORS) + ")", text)
            color = correction[1] if correction else color_mention[0] if color_mention else None
            day_word = next((word for word in ("昨天", "昨晚") if word in text), None)
            yesterday = bool(day_word)
            old_query = state.get("query", {})
            if match or color or yesterday or not (old_query or state.get("selected") or surface):
                selected = state.get("selected") or {}
                order = match[0].upper() if match else selected.get("order_ref") or old_query.get("order_ref") or case_order(case)
                query = {"order_ref": order, "color": color or old_query.get("color"),
                         "yesterday": yesterday or bool(old_query.get("yesterday"))}
                keep_selected = (selected and selected["order_ref"] == order
                                 and (not color or old_query.get("color") == color) and not yesterday)
                if query != old_query or not (surface or selected):
                    state["query"] = query
                    supplied = {"order_ref": match.span() if match else None,
                                "color": correction.span(1) if correction else color_mention.span() if color_mention else None,
                                "yesterday": (text.index(day_word), text.index(day_word) + len(day_word)) if yesterday else None}
                    for field, span in supplied.items():
                        record_query_source(state, field, query[field], text, span, seq)
                    state.pop("surface", None)
                    if not keep_selected:
                        if state.pop("selected", None):
                            state["selected_version"] = state.get("selected_version", 1) + 1
                        if selected or (old_query.get("order_ref") and old_query["order_ref"] != order):
                            state.pop("delivery_question", None)
                        for key in ("shipment", "selection_source", "source_seq"):
                            state.pop(key, None)
        for topic, pattern in (("eta", ETA), ("receipt", MISSING)):
            question = pattern.search(text)
            if question:
                state["delivery_question"] = {"topic": topic, "source": {"type": "buyer_text", "seq": seq,
                                              "start": question.start(), "end": question.end(), "quote": question[0]}}
                break
        if (re.search(r"只(?:看|查|想知道).*(?:轨迹|物流状态)|不用.*(?:预计|到货时间)", text)
                or (state.get("delivery_question", {}).get("topic") == "receipt"
                    and re.search(r"已经收到|我收到了|找到了包裹", text))):
            state.pop("delivery_question", None)
    elif case["kind"] == "knowledge":
        update_subject(state, text, seq)
    elif case["kind"] in ("refund", "complaint"):
        match = order_mention(text)
        if match:
            state["query"] = {"order_ref": match[0].upper()}
            record_query_source(state, "order_ref", match[0].upper(), text, match.span(), seq)
    state["applied_input_seq"] = seq
    return state


def immediate_pending(case, state):
    """Derive known questions before the read, including during takeover or recovery."""
    prior = case.get("state") or {}
    pending = case.get("pending_question")
    if case["kind"] == "fit":
        sizes = state.get("sizes", {})
        missing = [f"请指定{style}款的尺码" for style in STYLES if style not in sizes]
        if missing:
            return "；".join(missing)
        return pending if sizes == prior.get("sizes") else None
    if case["kind"] == "shipment":
        if state.get("surface"):
            return order_choice_question(state)
        topic = state.get("delivery_question", {}).get("topic")
        if topic:
            return delivery_pending(topic)
        if (prior.get("delivery_question") or prior.get("surface")
                or state.get("query") != prior.get("query") or state.get("selected") != prior.get("selected")):
            return None
    return pending


def delivery_pending(topic):
    return {"eta": "等待承运方提供预计送达时间。", "receipt": "待核实实际签收情况。"}[topic]


def order_choice_question(state):
    return "请选择" + ((state.get("query") or {}).get("order_ref") or "订单列表") + "中的商品。"


def shipment_reply(cur, conv, case, state, command, seq, audit):
    text = command.get("text", "").strip()
    selected = state.get("selected")
    surface = state.get("surface")
    page_cursor = None
    if surface and "下一页" in text and surface.get("next_cursor"):
        page_cursor = surface["next_cursor"]
        state.pop("surface")
        surface = None
    if not selected and not surface:
        query = state.get("query") or {"order_ref": case_order(case), "color": None, "yesterday": False}
        args = {k: query[k] for k in ("order_ref", "color") if query.get(k)}
        if query.get("yesterday"):
            args["placed_on"] = "2026-11-29"  # Store simulator business clock.
        if page_cursor:
            args["cursor"] = page_cursor
        page = invoke(cur, conv, "list_my_orders", args, case=case)
        matches = page["items"]
        audit("list_my_orders", args, matches)
        if len(matches) == 1 and not page_cursor:
            bind_selection(state, matches[0], {"type": "tool", "tool": "list_my_orders", "seq": seq})
            selected = state["selected"]
        elif matches:
            # Stable per turn for recovery; server validation binds every choice to its case and version.
            ref = uuid5(NAMESPACE_URL, f"case/{case['id']}/input/{seq}/orders")
            choices = [dict(m, ref=str(uuid5(ref, f"{m['order_ref']}/{m['line']}"))) for m in matches]
            surface = state["surface"] = {"ref": str(ref), "version": case["version"],
                                          "case_id": str(case["id"]), "choices": choices, "next_cursor": page["next_cursor"]}
        else:
            return {"text": "在你当前店铺的订单里没有找到匹配商品。请确认订单号或商品颜色。",
                    "pending_question": "请确认订单号或商品颜色。"}
    if surface:
        surface["version"] = case["version"]
        surface["case_id"] = str(case["id"])
        question = order_choice_question(state)
        if BARE_ORDINAL.fullmatch(text) and not command.get("_case_ordinal") and not command.get("_candidates"):
            message = f"当前有 {len(surface['choices'])} 个可选商品，请按列表编号选择。"
        else:
            message = "找到以下商品，请选择要查询的那一件。"
        if surface.get("next_cursor"):
            message += "也可以回复“下一页”查看更多商品。"
        return {"text": message, "surface": surface, "pending_question": question}

    row = shipment(cur, conv, selected, case=case, channel="dialogue")
    audit("get_shipment", selected, row)
    if not row:
        state.pop("shipment", None)
        return {"text": "该商品的包裹轨迹暂不可用。", "pending_question": "等待包裹轨迹。"}
    state["shipment"] = dict(row, source_seq=seq, depends_on={"selected": state.get("selected_version", 1)})
    prefix = f"{row['label']} · {row['order_ref']}。"
    if not row["packages"]:
        message = "商品尚未发货。" if row["fulfillment"] == "unshipped" else "商品与包裹的对应关系待核实。"
        return {"text": prefix + message, "evidence": [row], "pending_question": message}
    details = []
    for parcel in row["packages"]:
        units = f"（{parcel['quantity']} 件）" if parcel["quantity"] is not None else "（件数待核实）"
        details.append(f"包裹 {parcel['package']}{units}，{parcel['status']}。"
                       f"{parcel['source']}最近扫描 {parcel['scanned_at']}。")
        for key, label in (("estimated_at", "预计送达"), ("promised_at", "承诺送达")):
            when = parcel[key]
            if when:
                details.append(f"{label} {when['arrival_at']}（{when['source']}，更新于 {when['reported_at']}）。")
    if row["link_status"] == "needs_verification":
        count = row["unassigned_quantity"]
        details.append(f"另有 {count} 件的包裹关系待核实。" if count and count > 0 else "发货件数与包裹对应关系待核实。")
    topic = state.get("delivery_question", {}).get("topic")
    pending = None
    if topic == "eta" and any(not p["estimated_at"] for p in row["packages"]):
        pending = delivery_pending(topic)
        details.append("尚无预估时间的包裹需等待承运方更新。")
    elif topic == "receipt":
        pending = delivery_pending(topic)
        details.append("这条轨迹无法确认实际收件人，请说明收件情况。")
    return {"text": prefix + "".join(details), "evidence": [row], "pending_question": pending}


def evaluate(cur, conv, case, command, seq, *, manifest=None):
    """Only read simulator rows. The caller checks the accepted case version before publishing."""
    state = apply_input(case, command, seq)
    audits = []

    def audit(tool, args, evidence):
        audits.append({"tool": tool, "args": dict(args, merchant=conv["merchant"], buyer=conv["buyer"]),
                       "evidence": evidence})

    from .flow_agent import run_flow, supports_flow
    if manifest and supports_flow(case, state, manifest):
        result = run_flow(cur, conv, case, state, command, seq, manifest, audit)
    elif case["kind"] == "fit":
        result = fit_reply(cur, conv, state, seq, audit, command.get("text", ""))
    elif case["kind"] == "knowledge":
        result = knowledge_reply(cur, conv, case, state, seq, audit, command.get("text", ""))
    elif case["kind"] == "shipment":
        result = shipment_reply(cur, conv, case, state, command, seq, audit)
    else:
        topic = "退款" if case["kind"] == "refund" else "投诉"
        order = (state.get("query") or {}).get("order_ref")
        question = f"请说明{topic}原因和希望的处理方式。" if order else "请提供相关订单号及希望的处理方式。"
        result = {"text": f"已记录这项{topic}诉求。{question}", "pending_question": question}
    return state, result, audits
