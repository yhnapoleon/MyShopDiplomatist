"""Execute a case's published flow using the same branch semantics as the merchant preview."""
import json
import re

from fastapi import HTTPException

from . import flow_model
from .case_routing import SIZE, reference_style
from .flow_graph import walk
from .presentation import prompt_view
from .gateway import invoke
from .knowledge_chat import DEMO_CHARGER, DEVICE, STYLE_SKUS, _cable, _device, fit_reply, knowledge_reply
from .knowledge_store import DEMO_AS_OF, eligible_segments, named_fit_products

STYLES = {sku: style for style, sku in STYLE_SKUS.items()}
SIZES = re.compile(r"(?<![A-Za-z])" + SIZE, re.I)
RESUME = re.compile(r"^(?:继续此事项|继续办理|回到选码)[。！]?$")
NUMERALS = "零一二三四五六七八九"


def generation_text(match):
    word = match[0]
    if "十" in word:
        tens, units = word.split("十", 1)
        return str((NUMERALS.index(tens) if tens else 1) * 10 + (NUMERALS.index(units) if units else 0))
    return str(NUMERALS.index(word))

LABELS = {"target_sku": "这次要比较哪款？回复 1 常规款，或 2 联名款。",
          "reference_sku": "以哪一款作参照？回复 1 常规款，或 2 联名款。",
          "target_size": "目标款选什么尺码？", "reference_size": "参照款选什么尺码？",
          "device_model": "请告诉我设备的完整型号，例如 iPhone 15。",
          "cable_spec": "线材两端分别是什么接口？例如 USB-C to USB-C。",
          "sizes": "常规款和联名款分别选什么尺码？同码可以回复“两款都是 M”。"}


def supports_flow(case, state, manifest):
    if not state.get("flow_enabled"):
        return False
    name = manifest["config"]["flow"]["flow"]
    return ((name == "compare_fit" and case["kind"] == "fit")
            or (name == "check_compatibility" and case["kind"] == "knowledge"
                and state.get("knowledge", {}).get("topic") == "compatibility"))


def proposal(cur, conv, command, field, choices, context):
    # A recheck after retrieval, or recovery of the same turn, reuses its short receipt.
    if "_flow_proposal" not in command:
        receipt = flow_model.propose(field, choices, command.get("text", ""), context)
        command["_flow_proposal"] = receipt
        cur.execute("""UPDATE turn SET work=jsonb_set(work,'{_flow_proposal}',%s::jsonb)
                       WHERE id=%s""", (json.dumps(receipt), conv["_turn_id"]))
    return command["_flow_proposal"]


def fit_slots(cur, conv, state, command, seq):
    from .dialogue import record_size, size_mentions

    text = command.get("text", "")
    products = state.get("fit_skus", STYLE_SKUS)
    mapping, ambiguity = named_fit_products(cur, conv["merchant"], conv.get("_knowledge_release"), text)
    if ambiguity:
        return {}, False, None, ambiguity
    if mapping:
        if products != mapping:
            # Sizes and confirmations from the previous family cannot identify these SKUs.
            from .dialogue import apply_input
            for field in ("sizes","rows","flow_target","flow_wait","flow_confirmed","applied_input_seq"):
                state.pop(field,None)
            state.update(apply_input({"kind":"fit","state":state},command,seq))
        products = state["fit_skus"] = mapping
    sizes = state.get("sizes", {})
    target = next((STYLE_SKUS[style] for style,sku in products.items() if sku == state.get("flow_target")),None)
    named = [sku for style, sku in STYLE_SKUS.items() if style in text]
    waiting = state.get("flow_wait", {}).get("field")
    picked = None
    if waiting in ("target_sku", "reference_sku"):
        pick = re.fullmatch(r"(?:选|第)?\s*([12一二])(?:个|款)?[。！]?", text.strip())
        if pick:
            picked = "regular" if pick[1] in "1一" else "collab"
        elif len(named) == 1:
            picked = named[0]
        elif target and text.strip() in ("确认", "是的", "对"):
            picked = target if waiting == "target_sku" else ("regular" if target == "collab" else "collab")
    if picked:
        target = ("regular" if picked == "collab" else "collab") if waiting == "reference_sku" else picked
    elif not target and named:
        target = "collab" if "collab" in named else named[0]
    reference = reference_style(text)
    if reference:
        target = "regular" if reference == "联名" else "collab"

    correction = list(SIZES.finditer(text))
    size_answer = False
    if waiting in ("target_size", "reference_size") and target and len(correction) == 1:
        sku = target if waiting == "target_size" else ("regular" if target == "collab" else "collab")
        match = correction[0]
        if not re.search(r"不是|不要|不确定|不知", text):
            record_size(state, STYLES[sku], match[0].upper(), match[0], *match.span(), seq)
            sizes = state["sizes"]
            size_answer = True
    receipt = None
    if target and sizes and correction and not size_mentions(text, sizes) and re.search("换|改|试|想要|别拿", text):
        choices = [style + " " + m[0].upper() for style in STYLE_SKUS for m in correction]
        receipt = proposal(cur, conv, command, "款式与新尺码", list(dict.fromkeys(choices)),
                           {"本次目标": STYLES[target], "参照": STYLES["regular" if target == "collab" else "collab"],
                            "原尺码": {k:v["value"] for k,v in sizes.items()}})
        if receipt.get("status") == "proposed":
            style, value = receipt["value"].split()
            quote = receipt["quote"]
            match = next((m for m in reversed(list(SIZES.finditer(quote))) if m[0].upper() == value), None)
            if match and not re.search(r"(?:不要|不是|别拿|别用|不用)\s*$", quote[:match.start()]):
                start = text.index(quote) + match.start()
                record_size(state, style, value, text[start:start+len(value)], start, start+len(value), seq)
                receipt = dict(receipt, accepted=True)
        if not (receipt or {}).get("accepted"):
            return {}, False, receipt, "请说明要调整哪一款和新尺码，例如“联名款改 L”。"
    if target:
        state["flow_target"] = products[STYLES[target]]
        for style, slot in sizes.items():
            slot["role"] = "target" if STYLE_SKUS[style] == target else "reference"
    reference = "regular" if target == "collab" else "collab"
    slots = {"target_sku": products[STYLES[target]] if target else None,
             "reference_sku": products[STYLES[reference]], "question": text,
             "candidate_state": "ambiguous" if not target else "selected",
             "target_size": sizes.get(STYLES.get(target), {}).get("value"),
             "reference_size": sizes.get(STYLES[reference], {}).get("value")}
    return slots, bool(picked) or size_answer, receipt, None


def compatibility_slots(cur, conv, state, command):
    text = command.get("text", "")
    subject = state["knowledge"]
    waiting = state.get("flow_wait", {}).get("field")
    device = subject.get("device")
    cable = subject.get("cable")
    receipt = None
    answered = False
    if not _device(text) and re.search(r"说反了|型号说错|我的是|我用的是", text) and not re.search("线|接口", text):
        rows = eligible_segments(cur, conv["merchant"], DEMO_AS_OF, kind="compatibility",
                                 sku=subject.get("sku") or DEMO_CHARGER, release=conv.get("_knowledge_release"))
        choices = sorted({r["device"] for r in rows if r.get("device")})
        receipt = proposal(cur, conv, command, "纠正后的设备型号", choices, {"之前型号":device})
        if receipt.get("status") != "proposed":
            return {}, False, receipt, "请告诉我完整的设备型号，例如 iPhone 14。"
        # Local catalog choices may differ by just one generation. A negated model is not a correction.
        quote = re.sub(r"[一二三四五六七八九]?十[一二三四五六七八九]?|[零一二三四五六七八九]", generation_text, receipt["quote"])
        digits = re.search(r"\d+", receipt["value"])
        positive = re.sub(r"(?:不是|并非|而非)\s*(?:iPhone|Pixel|小米|Xiaomi)?\s*\d+", "", quote, flags=re.I)
        if digits and digits[0] not in re.findall(r"\d+", positive):
            return {}, False, receipt, "请告诉我确认后的完整型号。"
        device = subject["device"] = receipt["value"]
        subject["question"] = DEVICE.sub("该设备", subject.get("topic_question", text))
        subject["topic_question"] = subject["question"]
        subject.pop("cable", None)
        cable = None
        state.pop("flow_wait", None)
        waiting = None
        receipt = dict(receipt, accepted=True)
    if waiting == "device_model":
        answered = bool(_device(text) or (device == text.strip() and not RESUME.fullmatch(text)))
        if re.search("不知道|不清楚|不记得|记不清|不确定", text):
            answered = False
        if not answered:
            subject.pop("device", None)
            device = None
    if waiting == "cable_spec" or (cable is None and re.search(r"两[头端]|两边|双头", text)):
        cable = _cable(text)
        # One observed end cannot establish the complete cable.
        unknown = RESUME.fullmatch(text) or re.search("没看|不知道|不清楚|不记得|记不清|不确定|只.*一[头端]", text)
        if not cable and not unknown and re.search(r"(?:两[头端边]|双头)\s*(?:都)?(?:是|为)?\s*(?:USB[- ]?|Type[- ]?)?C\s*口?", text, re.I):
            cable = "USB-C to USB-C"
        if not cable and not unknown and re.search(r"[CcAa]\s*口|雷电|苹果|闪电|两[头端]|两边", text):
            choices = ["USB-C to USB-C", "USB-C to Lightning", "USB-A to USB-C", "USB-A to Lightning"]
            receipt = proposal(cur, conv, command, "线材两端", choices, {"设备": device})
            if receipt.get("status") == "proposed":
                quote = receipt["quote"]
                both = re.search(r"两[头端边]|双头|一[头端].*一[头端]|另一[头端]|转|到", quote)
                if both and not re.search("不知|没看|不确定", quote):
                    cable = receipt["value"]
                    receipt = dict(receipt, accepted=True)
        if unknown:
            cable = None
        if cable:
            subject["cable"] = cable
            if waiting == "cable_spec":
                answered = True
        else:
            subject.pop("cable", None)
    return {"question": subject["question"], "target_sku": subject.get("sku") or DEMO_CHARGER,
            "device_model": device, "cable_spec": cable}, answered, receipt, None


def run_flow(cur, conv, case, state, command, seq, manifest, audit):
    config = manifest["config"]
    flow = config["flow"]
    text = command.get("text", "")
    fit = case["kind"] == "fit"
    if fit:
        slots, answered, receipt, clarification = fit_slots(cur, conv, state, command, seq)
    else:
        slots, answered, receipt, clarification = compatibility_slots(cur, conv, state, command)
    slots["service_mode"] = state.get("service_mode", "merchant")
    trace = {"flow": flow["flow"], "revision": flow["revision"], "nodes": [], "reads": [],
             "service_mode": slots["service_mode"]}
    if receipt:
        trace["proposal"] = receipt
    def ask(message):
        return dict(text=message, pending_question=message, evidence=[], evidence_status="clarify", flow_trace=trace)
    if clarification:
        return ask(clarification)
    wait = state.pop("flow_wait", None)
    start = None
    if wait:
        start = wait["node"]
        if wait["field"] != "sizes" and answered:
            state.setdefault("flow_confirmed", {})[start] = slots.get(wait["field"])
            start = flow["nodes"][start]["next"]
            if wait.get("had_read") and flow["nodes"][start]["kind"] != "read":
                start = flow["entry"]  # Rebuild evidence before a downstream branch or finish.
    reply = None
    for key, node in walk(flow, slots, start):
        trace["nodes"].append(key)
        kind = node["kind"]
        if kind == "branch":
            continue
        if kind == "ask":
            field = node["field"]
            if slots.get(field) and state.get("flow_confirmed", {}).get(key) == slots[field]:
                continue
            state["flow_wait"] = {"node": key, "field": field, "had_read": bool(trace["reads"])}
            if not fit:
                state["knowledge"]["pending_field"] = {"device_model":"device", "cable_spec":"cable"}.get(field, field)
            trace["surface"] = node["surface"]
            trace["surface_label"] = config["catalog"][node["surface"]]
            view = prompt_view(state, key, field, node["surface"])
            message = LABELS.get(field, trace["surface_label"])
            if view["choices"] and field not in ("target_sku", "reference_sku"):
                message += " 也可回复编号：" + "、".join(f"{i} {c['label']}" for i,c in enumerate(view["choices"], 1)) + "。"
            return dict(ask(message), ui=view)
        if kind == "read":
            if fit and (not slots.get("target_size") or not slots.get("reference_size")):
                state["flow_wait"] = {"node": key, "field": "sizes"}
                return ask(LABELS["sizes"])
            args = {name:slots[field] for name,field in node["inputs"].items() if slots.get(field) is not None}
            try:
                result = invoke(cur, conv, node["tool"], args, case=case)
            except HTTPException as exc:
                if exc.status_code != 403:
                    raise
                message = "本店暂未开放这项查询，请联系店员核实。"
                return dict(text=message, pending_question=message, evidence=[], evidence_status="unavailable",
                            flow_trace=trace)
            audit(node["tool"], args, result)
            trace["reads"].append({"tool":node["tool"], "args":args, "status":result["evidence_status"]})
            if fit:
                reply = fit_reply(cur, conv, state, seq, audit, text, retrieved=result)
            else:
                reply = knowledge_reply(cur, conv, case, state, seq, audit, text, retrieved=result)
            slots[node["result"]] = result["evidence"]
            slots["evidence_status"] = reply["evidence_status"]
            if reply["evidence_status"] in ("unavailable", "clarify") or state.get("handoff", {}).get("source_seq") == seq:
                return dict(reply, flow_trace=trace)
        elif kind == "finish":
            trace["surface"] = node["surface"]
            return dict(reply, flow_trace=trace) if reply else ask("请补充希望核对的具体问题。")
        elif kind == "handoff":
            reason = ("本店资料不足以确认，请店员继续核实。" if slots.get("evidence_status") in ("missing", "partial")
                      else "已按本店接待流程转交店员核实。")
            state["handoff"] = {"reason":"flow_handoff", "source_seq":seq, "question":slots["question"],
                                "evidence": (reply or {}).get("evidence", []), "queue": config["queues"][node["queue"]],
                                "pending":reason}
            return dict(reply or {}, text=((reply or {}).get("text", "") + " " + reason).strip(),
                        pending_question=reason, flow_trace=trace)
