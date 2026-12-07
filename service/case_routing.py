"""Resolve buyer references against the authorized cases of one conversation."""
import re

from fastapi import HTTPException


ORDER = re.compile(r"(?<![A-Za-z0-9])[AE]-\d+(?![A-Za-z0-9])", re.I)
COLORS = ("蓝色", "紫色", "黑色", "白色", "红色")
KINDS = {"fit": "选码", "shipment": "物流", "refund": "退款", "complaint": "投诉", "knowledge": "商品与政策"}
INTENTS = (
    ("complaint", r"投诉|转(?:接)?人工|找人工"),
    ("refund", r"退款|退货|售后|撤单|取消(?:这笔|这张|这个)?订单|也退|都退|全部退|帮我退|可退|可以退|能退|想退|申请退|退[零一二两三四五六七八九十0-9]|退这|确认申请|售后进度|钱到账|钱呢|退款进度"),
    ("fit", r"尺码|选码|常规|联名|袖长"),
    ("shipment", r"物流|包裹|发没发|发货|查单|订单|到哪|寄出|快递|那单|那笔|派送|签收|预计.*到|什么时候.*到|何时.*到|多久.*到|没收到|未收到"),
)
KNOWLEDGE_TOPICS = (
    ("wash", r"洗标|洗涤|水洗|机洗|手洗|干洗|怎么洗|如何洗|清洗|护理|烘干|熨烫|褪色"),
    ("activity", r"赠品|赠送|送.{0,4}杯|赠.{0,4}杯|赠礼|满赠|满减|活动|优惠|第二件半价|买一送一|赠杯|送什么|杯子"),
    ("return", r"无理由|退货(?:政策|条件|规则|条款|期限)|售后(?:政策|条件|规则|条款)|原包装|原来的盒子|寄回|运费谁|几天.{0,3}退"),
    ("faq", r"定制|印花|常见问题|FAQ|发票|保养|质保|保修|包装|随箱|随附|盒内|盒里|收纳|存放|防水|材质|面料|成分|重量"),
    ("compatibility", r"兼容|快充|充电宝|充电器|[无有]线充电|能充|接口|协议|线材|数据线|充电线|iphone|小米\s*\d|xiaomi|pixel\s*\d"),
)


def knowledge_topic(text):
    if re.search(r"包装清单|包装里|随盒|盒里|盒内|随箱|随附|长期存放|收纳", text):
        return "faq"
    return next((topic for topic, pattern in KNOWLEDGE_TOPICS if re.search(pattern, text, re.I)), None)


def personal_policy(text):
    return bool(ORDER.search(text) or re.search(r"(?:我|上周|昨天|刚才|那|这)(?:买的|下的|的|笔|一笔)?(?:订单|那单|这单|单)|我买的|我的那笔", text))
ORDINAL = re.compile(r"第\s*(\d+|[一二两三四五六七八九十])\s*(?:笔|单|个|件|项)?")
BARE_ORDINAL = re.compile(r"(?:选|就选)?\s*第?\s*(\d+|[一二两三四五六七八九十])\s*(?:笔|单|个|件|项)?[。！、]?")
RESUME = re.compile(r"回到|回去|恢复|接着|继续|再查|更新|刷新|之前|这个|这单|这件|上次")
SIZE = r"(XXXL|XXL|XL|XXS|XS|S|M|L)(?![A-Za-z])"
SINGLE_SIZE = re.compile(r"\s*(?:再)?(?:改为|改成|改回|换成|换回|选|要)?\s*" + SIZE + r"\s*码?[。！]?\s*", re.I)


REFERENCE_STYLE = re.compile(r"(常规|联名)(?:款|版|那件)?\s*(?:" + SIZE +
                             r"\s*码?\s*)?(?:当|作为|作|做|为)参照", re.I)


def reference_style(text):
    match = REFERENCE_STYLE.search(text)
    return match[1] if match else None


def implicit_style(sizes, text):
    missing = [s for s in ("常规", "联名") if s not in sizes]
    if len(missing) == 1:
        return missing[0]
    if not missing and re.search("改|换", text):
        latest = max(s.get("source_seq") or 0 for s in sizes.values())
        touched = [style for style, slot in sizes.items() if (slot.get("source_seq") or 0) == latest]
        if len(touched) == 1:
            return touched[0]
    return None


REPLACEMENT_MENTION = re.compile(r"补寄|补发|重寄|重新寄|换货|换(?:一|个|根|件|条).{0,4}(?:好|新)")


def is_handoff_request(text):
    return bool(re.fullmatch(r"(?:请|帮我|麻烦|我要|我想|给我|能不能|可以|把这(?:个|件)?事项)*"
                             r"(?:转(?:接)?人工|找人工)(?:客服|坐席)?[啊吧吗。！!？?]*", text.strip()))


def ordinal_number(match):
    word = match[1].replace("两", "二")
    return int(word) if word.isdigit() else "一二三四五六七八九十".index(word) + 1


def order_mention(text):
    matches = list(ORDER.finditer(text))
    if not matches:
        return None
    if len({m[0].upper() for m in matches}) == 1:
        return matches[0]
    lead = text[matches[-2].end():matches[-1].start()]
    if re.search(r"(?:而是|[,，。]\s*是|改(?:成|查|为)|换(?:成|查)|应该是)(?:订单)?\s*$", lead):
        return matches[-1]
    return None


def order_number(text):
    found = order_mention(text)
    return found[0].upper() if found else None


def case_order(case):
    state = case["state"]
    for item in (state.get("selected"), state.get("query")):
        if item and item.get("order_ref"):
            return item["order_ref"]
    return order_number(case.get("goal") or "")


def case_label(case):
    label = KINDS[case["kind"]]
    order = case_order(case)
    return " ".join(filter(None, (label, order, case.get("pending_question") or case.get("goal"))))


def route(case=None, kind=None, clarification=None, candidates=()):
    return {"case_id": str(case["id"]) if case else None, "kind": case["kind"] if case else kind,
            "new": bool(kind and not case and not clarification), "clarification": clarification,
            "candidates": [str(c["id"]) for c in candidates]}


def clarify(options):
    labels = "；".join(f"{i}. {case_label(c)}" for i, c in enumerate(options, 1))
    return route(clarification="你想继续哪一件？" + labels, candidates=options)


def chronological(cases):
    # Old snapshots without creation sequence arrive in descending activity order.
    return sorted(reversed(cases), key=lambda c: c.get("created_seq") or 0)


def current_surface(case):
    surface = case["state"].get("surface") or {}
    if surface.get("version") == case["version"] and str(surface.get("case_id", case["id"])) == str(case["id"]):
        return surface
    return {}


def resolve_case(cases, active_id, command, guest=False):
    text = (command.get("text") or "").strip()
    all_by_id = {str(c["id"]): c for c in cases}
    available = [c for c in cases if not guest or c["kind"] in ("fit", "knowledge", "complaint")]
    by_id = {str(c["id"]): c for c in available}
    active = by_id.get(str(active_id))
    login = "请先登录模拟买家账号，再查询个人订单或办理售后。"

    explicit = command.get("case_id")
    if explicit and str(explicit) not in all_by_id:
        raise HTTPException(404, "事项不可用。")
    if explicit and str(explicit) not in by_id:
        return route(clarification=login)
    if command.get("action") in ("confirm_refund", "cancel_refund", "select_refund_line"):
        if guest or not explicit or by_id[str(explicit)]["kind"] != "refund":
            raise HTTPException(403, "请从本人售后事项操作。")
        return route(by_id[str(explicit)])
    if "action" in command:
        if guest:
            return route(clarification=login)
        # Modern cards carry the target. Legacy cards may act only on the focused case.
        target = by_id.get(str(explicit)) if explicit else active
        validate_action(target, command)
        return route(target)

    target = by_id.get(str(explicit)) if explicit else active
    if is_handoff_request(text) and target:
        return dict(route(target), handoff=True)
    kind = next((k for k, pattern in INTENTS if re.search(pattern, text)), None)
    if command.get("_shipment_followup"):
        kind = "shipment"
    topic = knowledge_topic(text)
    if kind == "fit" and topic == "faq" and re.search(r"袖长|尺码", text):
        topic = None
    specific_refund = re.search(r"申请(?:退款|退货)|帮我退|给我退|我要退|我想退|退[零一二两三四五六七八九十0-9]", text)
    knowledge_target = target and target["kind"] == "knowledge"
    if topic and not specific_refund and (kind != "complaint" or topic in ("activity", "return", "faq")):
        kind = "knowledge"
    elif knowledge_target and not specific_refund and (
        re.fullmatch(r"(?:订单(?:号)?\s*)?[AE]-\d+(?:\s*(?:商品)?行\s*\d+)?[。！]?", text, re.I)
        or re.fullmatch(r"(?:选|是)?(?:商品)?行\s*\d+[。！]?", text)
        or re.search(r"承诺|说法不一|说好的|之前说|客服说|商家说", text)
        or target["state"].get("knowledge", {}).get("pending_field") == "sku" and re.fullmatch(r"(?:常规|联名)(?:那件|款|版)?", text)
    ):
        kind = "knowledge"
    elif not specific_refund and re.search(r"(?:能|可不可以|可以|能不能)退(?:吗|货吗)?[？?。]?$", text) and (
        not target or (target["kind"] not in ("refund", "shipment") and not personal_policy(text))
    ):
        kind = "knowledge"
    order = order_number(text)
    has_order = ORDER.search(text)
    if active and active["kind"] == "refund" and has_order and (
        not kind or (kind == "shipment" and not re.search("物流|包裹|快递|发货|查单|派送|签收", text))
    ):
        kind = "refund"
    if has_order and not kind:
        kind = "shipment"
    if guest and (kind in ("shipment", "refund") or kind == "complaint" and has_order or kind == "knowledge" and personal_policy(text)):
        return route(clarification=login)
    if has_order and not order:
        return route(clarification="消息涉及多个订单，请说明这次要办理的订单号。")
    if (target and target["kind"] == "refund" and target["state"].get("draft")
            and not command.get("_candidates") and not order and (
                re.fullmatch(r"[零〇一二两三四五六七八九十百0-9]+件[。！]?", text)
                or text.startswith("原因") or text in ("尺码不合适", "尺寸不合适")
            )):
        return route(target)
    if (target and target["kind"] == "refund" and order and kind in ("refund", "shipment")
            and re.search(r"改成|改为|换成|不是.*而是|订单号错了", text)
            and not re.search("物流|快递|包裹", text)):
        return route(target)
    waiting = (target or {}).get("state", {}).get("flow_wait")
    if waiting and not order and (not kind or kind == target["kind"]) and not command.get("_candidates"):
        if not re.search(r"另开|新开|另问|新建|回到", text):
            return route(target)
    if explicit:
        target = by_id[str(explicit)]
        if (kind and kind != target["kind"]) or (order and case_order(target) not in (None, order)):
            return route(clarification="所选事项和消息中的业务或订单不同，请选择对应事项或另开一项。")
        if (target["kind"] == "fit" and target.get("owner", "bot") == "bot" and SINGLE_SIZE.fullmatch(text)
                and not implicit_style(target["state"].get("sizes", {}), text)):
            return route(clarification="请说明要调整常规款还是联名款的尺码。")
        if (target["kind"] == "shipment" and target.get("owner", "bot") == "bot"
                and BARE_ORDINAL.fullmatch(text) and not current_surface(target)):
            return route(clarification="当前没有可用的订单选项，请刷新订单列表或提供商品信息。")
        return route(target)

    if target and target["kind"] == "knowledge" and target["state"].get("knowledge", {}).get("pending_field") == "line" and re.fullmatch(
        r"(?:选|是)?\s*(?:商品)?\s*(?:第?\s*[0-9]+\s*行|行\s*[0-9]+)[。！]?", text
    ):
        return route(target)
    same_type = [c for c in available if c["kind"] == kind]
    bare = BARE_ORDINAL.fullmatch(text)
    ordinal = ORDINAL.search(text) or bare
    offered = [by_id[str(cid)] for cid in command.get("_candidates", ()) if str(cid) in by_id]
    if bare and not offered and active and active["kind"] == "refund" and active["state"].get("refund_choices"):
        return route(active)
    if (not explicit and not order and kind == "refund" and active and active["kind"] == "shipment"
            and re.search("这件|那件|这个|刚才|蓝色|紫色|黑色|白色", text)):
        selection = active["state"].get("selected")
        if selection:
            matching = [c for c in same_type if case_order(c) == selection["order_ref"]
                        and c["state"].get("draft", {}).get("line") == selection["line"]]
            if len(matching) > 1:
                return clarify(chronological(matching))
            return route(matching[0]) if matching else route(kind="refund")
        if not case_order(active):
            return route(clarification="当前物流事项还没有选定商品。请先从物流列表选择，或告诉我要退的订单号。")
        return route(kind="refund")
    if ordinal and not order:
        if offered and bare:
            options = offered
        elif bare and active and active.get("owner", "bot") != "bot":
            return route(active)
        elif bare and active and active["kind"] == "shipment" and current_surface(active) and "项" not in text:
            return route(active)
        elif bare and not re.search("单|笔|项", text):
            return route(clarification="当前没有待选列表，请提供订单号或指明要继续的事项。")
        else:
            pool = same_type if kind else available
            if not kind and re.search("笔|单", text):
                pool = [c for c in available if c["kind"] == "shipment"]
            options = chronological(pool)
        index = ordinal_number(ordinal) - 1
        if 0 <= index < len(options):
            return dict(route(options[index]), case_ordinal=True)
        if options:
            return clarify(options)
        return route(clarification="当前没有可按该编号选择的事项或订单。")

    if kind and re.search(r"另外|另(?:查|开|问|一)|再开|新(?:建|开|的事项)", text):
        return route(kind=kind)
    if order:
        matching = [c for c in same_type if case_order(c) == order]
        if len(matching) > 1:
            return clarify(chronological(matching))
        if matching:
            return route(matching[0])
        if kind == "knowledge" and active and active["kind"] == kind and not case_order(active):
            return route(active)
        # A first named order can narrow an existing, unbound order list.
        if (active and active["kind"] == kind and not case_order(active)
                and any(o["order_ref"] == order for o in active["state"].get("surface", {}).get("choices", []))):
            return route(active)
        return route(kind=kind)

    if re.search("刚才|之前那|上次那|前面那|前一", text):
        pool = same_type if kind else available
        if len(pool) > 1:
            return clarify(chronological(pool))
        if pool:
            return route(pool[0])
    if kind:
        if active and active["kind"] == kind:
            return route(active)
        if len(same_type) > 1:
            return clarify(chronological(same_type))
        return route(same_type[0]) if same_type else route(kind=kind)
    if active:
        if (not kind and active["state"].get("flow_enabled")
                and active["state"].get("knowledge", {}).get("topic") == "compatibility"
                and re.search(r"说反了|型号说错|我的是|我用的是", text)):
            return route(active)
        if (not kind and active["kind"] == "fit" and active["state"].get("flow_target")
                and re.search(r"试|换|改|参照|对比", text) and re.search(SIZE, text, re.I)
                and not SINGLE_SIZE.fullmatch(text)):
            return route(active)
        if active["kind"] == "knowledge" and not kind:
            if active.get("owner", "bot") != "bot" or active["state"].get("knowledge", {}).get("pending_field") or RESUME.search(text) or re.search(
                r"例外|门槛|条件|出处|哪条|凭什么|怎么算|有依据|当时|那款|这款|那件", text
            ):
                return route(active)
            return route(clarification="请说明要查询的商品、活动或政策。")
        if active["kind"] == "fit" and SINGLE_SIZE.fullmatch(text):
            if not implicit_style(active["state"].get("sizes", {}), text):
                return route(clarification="请说明要调整常规款还是联名款的尺码。")
            return route(active)
        if (active["kind"] == "shipment" and any(c in text for c in COLORS)
                or active.get("owner", "bot") != "bot" or RESUME.search(text) or active.get("pending_question")):
            return route(active)
    if RESUME.search(text) and available:
        return route(available[0]) if len(available) == 1 else clarify(chronological(available))
    return route(clarification="请告诉我想办理哪件事，例如比较两款袖长，或查询某笔订单的物流。")


def validate_action(case, command):
    if "action" not in command:
        return
    if case and case["kind"] == "refund" and command.get("action") in (
        "confirm_refund", "cancel_refund", "select_refund_line"
    ):
        return  # Refund ledger and displayed list verify identifiers, owner and version under lock.
    if case and case["kind"] == "shipment" and command.get("action") == "select_line":
        surface = case["state"].get("surface") or {}
        if (command.get("expected_version") == case["version"] == surface.get("version")
                and command.get("surface_ref") == surface.get("ref")
                and surface.get("case_id", str(case["id"])) == str(case["id"])
                and str(command.get("case_id") or case["id"]) == str(case["id"])
                and any(o["ref"] == command.get("opaque_ref") for o in surface.get("choices", ()))):
            return
    raise HTTPException(409, "选项已更新，请从当前订单列表重新选择。")
