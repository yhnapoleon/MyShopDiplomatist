"""Interactive post-purchase guidance, backed by the shop's published product documents."""
from datetime import datetime, timezone
from uuid import uuid4

from fastapi import HTTPException

from . import merchant_releases, tickets
from .case_store import ServiceCase, load_case
from .knowledge_chat import DEMO_CHARGER, knowledge_enabled
from .knowledge_store import eligible_segments, get_release
from .presentation import preferences

TITLES = {"apparel": "衣物洗护指导", "electronics": "便携充电宝使用排查"}
STYLES = {"regular": "常规款", "collab": "联名款"}
TOPICS = {"apparel": ["清洗方式", "晾晒方式"], "electronics": ["有线快充", "普通有线充电", "无线充电"]}
OTHER = "其他或不确定"
CHANGE = "重新选择对象"
HUMAN = "仍有疑问，带记录找店员"
CONTINUE = "还没解决，继续排查"
DONE = "已解决"
SAVE = "已解决，记住这个对象"
FORGET = "忘记常用对象"
TEMP = "这次帮别人查"


def route(mode, saved, history):
    """Compare one selection against a shortcut costing two actions on correction.
    Reserve the latest observation as a chronological check before using the shortcut."""
    if not saved:
        return "select"
    if mode == "direct":
        return "reuse"
    if mode == "guided" or len(history) < 3:
        return "select"
    discovery, check = history[:-1], history[-1]
    return "reuse" if 2 * discovery.count(False) < len(discovery) and check else "select"


def documents(cur, shop, memo):
    if not knowledge_enabled(cur, shop, lock=True):
        return []
    sku = memo.get("target") if shop == "apparel" else DEMO_CHARGER
    if not sku:
        return []
    rows = eligible_segments(cur, shop, datetime.now(timezone.utc),
                             kind="wash" if shop == "apparel" else "compatibility",
                             sku=sku, release=get_release(cur, shop, lock=True))
    return [r for r in rows if r["sku"] == sku]


def options(cur, shop):
    if shop == "apparel":
        return list(STYLES)
    return sorted({r["device"] for r in documents(cur, shop, {}) if r.get("device")})


def matching(rows, shop, memo):
    if shop == "apparel":
        return [r for r in rows if memo["topic"] in r["fields"].get("clause", "")]
    return [r for r in rows if r["device"] == memo.get("target")
            and r["fields"].get("usage") == memo["topic"]]


def display(target):
    return STYLES.get(target, target)


def screen(cur, conv, memo):
    shop = conv["merchant"]
    stage = memo["stage"]
    step = []
    evidence = []
    target = display(memo.get("target")) or ""
    if stage == "select":
        choices = options(cur, shop)
        if memo.get("saved") in choices:
            choices.remove(memo["saved"])
            choices.insert(0, memo["saved"])
        prompt = "选择衣物款式。" if shop == "apparel" else "这份指导适用于便携充电宝。请选择正在使用的手机。"
        if memo.get("saved"):
            prompt += " 已保存的对象是" + display(memo["saved"]) + "，也可以选其他对象。"
        step = [(v, display(v)) for v in choices + [OTHER]]
    elif stage == "topic":
        prompt = target + " · 你想核对哪一项？"
        if memo.get("source") == "saved":
            prompt += " 已带入你保存的对象。"
        elif memo.get("source") == "visit":
            prompt += " 已带入当前商品。"
        step = [(v, v) for v in TOPICS[shop]]
    elif stage == "cable":
        prompt = target + " · " + memo["topic"] + "。你实际用的是哪条线？"
        step = [(v, v) for v in memo["cables"]]
    elif stage == "result":
        rows = matching(documents(cur, shop, memo), shop, memo)
        evidence = [{k: r[k] for k in ("segment_id", "revision", "title", "locator", "text", "fields")} for r in rows]
        if not rows:
            conclusion = "店内已发布资料没有覆盖这个组合。可以继续排查，查看资料已验证的用法。"
        elif shop == "apparel":
            conclusion = " ".join(" ".join(filter(None, [r["text"], r["fields"].get("conditions"),
                                                          r["fields"].get("exceptions")])) for r in rows)
        else:
            applicable = [r["fields"] for r in rows if not r["fields"].get("cable")
                          or r["fields"]["cable"] == memo.get("cable")]
            source_lines = "；".join(" · ".join(filter(None, [f.get("protocol"), f.get("cable"), f["result"]]))
                                     for f in (r["fields"] for r in rows))
            if not applicable:
                conclusion = "这条线尚未与表中要求匹配。请核对两端接口，可换用表中列出的线再试。"
            elif len({f["result"] for f in applicable}) > 1:
                conclusion = "资料对这个组合给出了不同结果。可以继续排查其他已有明确记录的用法。"
            elif applicable[0]["result"] == "支持":
                conclusion = "资料支持这个组合。可以试用后反馈是否解决。"
            else:
                conclusion = "资料标记此组合为" + applicable[0]["result"] + "。可以改查另一种充电方式。"
            conclusion += " 原表：" + source_lines + "。"
        prompt = " · ".join(filter(None, [target, memo["topic"], memo.get("cable")])) + "。 " + conclusion
        memo["conclusion"] = prompt
        memo["sources"] = [dict(segment_id=r["segment_id"]) for r in rows]
        step = [(CONTINUE, CONTINUE), (DONE, DONE)]
        if not memo["temporary"] and target != OTHER and rows and not conv["buyer"].startswith("guest:"):
            step.append((SAVE, SAVE))
        step.append(("topic", "查看另一项"))
        if memo.get("cable"):
            step.append(("recheck", "重新核对线材"))
    elif stage == "followup":
        rows = documents(cur, shop, memo)
        if shop == "electronics":
            same = [r for r in rows if r["device"] == memo.get("target")]
            choices = [r for r in same if r["fields"].get("result") == "支持"]
            verified = [" · ".join(filter(None, [r["fields"].get("usage"), r["fields"].get("protocol"),
                        r["fields"].get("cable")])) for r in choices]
            if verified:
                prompt = target + " 有已验证的组合：" + "；".join(verified) + "。请与手上的充电方式和线材两端逐项对照，实际试用后再反馈。"
            elif same:
                prompt = target + " 的资料记录为：" + "；".join(r["fields"]["usage"] + " · " + r["fields"]["result"] for r in same) + "。本表没有列出这台设备已验证的替代组合。可以重新核对手机型号。"
            else:
                prompt = "本表缺少该手机的记录。请从手机设置核对完整型号，再选择对象；型号一致仍无记录时，可把现象告诉对话中的客服。"
            evidence = same
        else:
            clauses = [" ".join(filter(None, [r["text"], r["fields"].get("conditions"), r["fields"].get("exceptions")])) for r in rows]
            prompt = (target + " 的完整洗护步骤：" + " ".join(clauses)) if clauses else "请核对衣物洗标上的款式，再查该款的清洗及晾晒说明。"
            evidence = rows
        evidence = [{k:r[k] for k in ("segment_id","revision","title","locator","text","fields")} for r in evidence]
        memo["conclusion"] = prompt
        memo["sources"] = [dict(segment_id=r["segment_id"]) for r in evidence]
        step = [(DONE,DONE),("topic","查看另一项")]
        if memo.get("cable"):
            step.append(("recheck","重新核对线材"))
    else:
        raise ValueError(stage)
    if stage != "select":
        step.append((CHANGE, CHANGE))
    if memo.get("saved") and not memo["temporary"]:
        step.extend([(TEMP, TEMP), (FORGET, FORGET)])
    if stage == "followup" and not conv["buyer"].startswith("guest:"):
        step.append((HUMAN, HUMAN))
    return prompt, step, evidence


def prepare_result(cur, conv, memo):
    rows = matching(documents(cur, conv["merchant"], memo), conv["merchant"], memo)
    cables = sorted({r["fields"]["cable"] for r in rows if r["fields"].get("cable")})
    if cables:
        memo.update(stage="cable", cables=list(dict.fromkeys(cables + ["USB-A to USB-C", OTHER])))
    else:
        memo["stage"] = "result"


def start(cur, conv, actor, command):
    shop = conv["merchant"]
    tenant = (shop, conv["buyer"])
    mode = preferences(cur, actor)["service_mode"]
    temporary = command.get("temporary", False)
    cur.execute("SELECT target,history FROM buyer_guide_memory WHERE merchant=%s AND buyer=%s", tenant)
    profile = cur.fetchone() or {}
    saved = None if temporary else profile.get("target")
    memo = dict(stage="select", temporary=temporary, saved=saved, mode=mode, path=[])
    cur.execute("SELECT product,order_ref FROM store_visit WHERE conversation_id=%s", (conv["id"],))
    visit = cur.fetchone()
    if visit and visit["order_ref"]:
        memo["order"] = visit["order_ref"]
    if visit and shop == "electronics" and visit["product"] != "power":
        raise HTTPException(409, "当前商品没有便携款的兼容资料，请从店铺咨询进入。")
    target = command.get("target")
    if target is not None:
        if target not in options(cur, shop):
            raise HTTPException(409, "此对象已不在本店使用指导中，请重新选择。")
        memo.update(stage="topic", target=target, source="picked")
    elif visit and shop == "apparel" and visit["product"] in STYLES and mode != "guided" and not temporary and not command.get("choose_object"):
        memo.update(stage="topic", target=visit["product"], source="visit")
    elif not command.get("choose_object") and route(mode, saved, profile.get("history", [])) == "reuse" and saved in options(cur, shop):
        memo.update(stage="topic", target=saved, source="saved")
    supplied_topic = command.get("topic")
    if supplied_topic:
        if target is None or supplied_topic not in TOPICS[shop]:
            raise HTTPException(422, "请选择本店支持的对象和用途。")
        memo["topic"] = supplied_topic
        prepare_result(cur, conv, memo)
        if command.get("cable") and memo["stage"] == "cable" and command["cable"] in memo["cables"]:
            memo.update(cable=command["cable"], stage="result")
    memo["entry"] = memo["stage"]
    case = ServiceCase(str(conv["id"]), "knowledge", TITLES[shop],
                       merchant_releases.current(cur, shop)["release_id"], {}, conv["seq"] + 1, 0)
    label = TITLES[shop] + ("（替别人查）" if temporary else "")
    return case, memo, label


def advance(store, cur, conv, command):
    tenant = (conv["merchant"], conv["buyer"])
    action = command["action"]
    cur.execute("SELECT id FROM case_view WHERE id=%s AND conversation_id=%s", (command["case_id"], conv["id"]))
    if not cur.fetchone():
        raise HTTPException(404, "事项不可用")
    case = load_case(store, cur, command["case_id"])
    memo = dict(case.state.get("use_guide") or {})
    wait = case.state.get("flow_wait", {})
    if (case.owner != "bot" or case.phase == "resolved" or command["expected_version"] != case.revision
            or not memo or memo["stage"] in ("done", "handoff")
            or (action == "guide_choice" and wait.get("surface_ref") != command["surface_ref"])):
        raise HTTPException(409, "这一步已更新，请使用当前卡片。")
    if action == "resume_guide":
        label = "继续使用指导"
    else:
        selected = next((c for c in wait.get("choices", []) if c["ref"] == command["opaque_ref"]), None)
        if not selected:
            raise HTTPException(409, "此选项已更新。")
        value, label = selected["value"], selected["label"]
        stage = memo["stage"]
        memo["path"] = [*memo["path"], label]
        if value == HUMAN:
            memo["stage"] = "handoff"
        elif value == CONTINUE:
            memo["stage"] = "followup"
        elif value in (DONE, SAVE):
            if not memo["temporary"] and not conv["buyer"].startswith("guest:"):
                # A concurrent guide may already have replaced or forgotten this reference.
                if memo.get("saved") and memo.get("source") != "visit":
                    cur.execute("""UPDATE buyer_guide_memory SET history=(history || ARRAY[%s])[
                        greatest(1,cardinality(history)+2-8):] WHERE merchant=%s AND buyer=%s AND target=%s""",
                        (memo.get("target") == memo["saved"], *tenant, memo["saved"]))
                if value == SAVE:
                    cur.execute("""INSERT INTO buyer_guide_memory(merchant,buyer,target) VALUES(%s,%s,%s)
                        ON CONFLICT(merchant,buyer) DO UPDATE SET target=excluded.target,history='{}'
                        WHERE buyer_guide_memory.target<>excluded.target""", (*tenant, memo["target"]))
            memo["stage"] = "done"
        elif value in (CHANGE, TEMP, FORGET):
            if value == FORGET:
                cur.execute("DELETE FROM buyer_guide_memory WHERE merchant=%s AND buyer=%s AND target=%s", (*tenant, memo["saved"]))
            if value in (FORGET, TEMP):
                memo["saved"] = None
            if value == TEMP:
                memo["temporary"] = True
            for field in ("target", "topic", "cable", "conclusion", "sources", "source"):
                memo.pop(field, None)
            memo["stage"] = "select"
        elif stage == "select":
            memo.update(target=value, stage="topic", source="picked")
        elif stage == "topic":
            memo["topic"] = value
            prepare_result(cur, conv, memo)
        elif stage == "cable":
            memo.update(cable=value, stage="result")
        elif value in ("topic", "recheck"):
            memo.pop("cable", None)
            memo.pop("conclusion", None)
            memo.pop("sources", None)
            if value == "topic":
                memo.pop("topic", None)
                memo["stage"] = "topic"
            else:
                prepare_result(cur, conv, memo)

    return case, memo, label


def dispatch(store, cur, conv, actor, key, command):
    from .turns import publish, record_turn

    shop = conv["merchant"]
    if command["action"] == "start_guide":
        case, memo, label = start(cur, conv, actor, command)
    else:
        case, memo, label = advance(store, cur, conv, command)
    seq = publish(cur, conv["id"], dict(role="buyer", case_id=str(case.id), text=label), infer_preferences=False)
    state = dict(case.state, use_guide=memo)
    state.pop("flow_wait", None)
    reply = dict(role="agent", kind=case.kind, case_id=str(case.id))
    pending = None
    if memo["stage"] in ("done", "handoff"):
        text = "已记录你反馈问题已解决。" + (" 下次可复用这个对象。" if label == SAVE else "")
        if memo["stage"] == "handoff":
            text = "已将本次使用问题与核对记录交给店员。"
    else:
        text, choices, evidence = screen(cur, conv, memo)
        binding = dict(surface_ref=str(uuid4()), choices=[dict(ref=str(uuid4()), value=v, label=l) for v, l in choices])
        state["flow_wait"] = binding
        pending = text if memo["stage"] not in ("result","followup") else "查看资料后是否已解决？"
        titles = {"select": "选择衣物款式" if shop == "apparel" else "选择手机型号",
                  "topic": "选择本次要核对的事项", "followup": "继续排查", "cable": "核对线材两端", "result": "洗标说明" if shop == "apparel" else "充电组合核对结果"}
        trail = [{"label":label, "value":value} for label,value in (
            ("对象", display(memo.get("target"))), ("用途", memo.get("topic")), ("线材", memo.get("cable"))) if value]
        reply.update(ui=dict(preset="use_guide", title=titles[memo["stage"]], step=memo["stage"], trail=trail, **binding), evidence=evidence)
    case.answer(state, pending, seq)
    if memo["stage"] == "done":
        case.transition("bot", "resolved", "buyer_resolved")
    elif memo["stage"] == "handoff":
        case.transition("queue", "open", "buyer_requested")
    store.persist(cur, case, focus_seq=seq)
    if memo["stage"] == "handoff":
        ref = tickets.handoff_case(cur, case, "买家请求核实商品使用问题", seq=seq)
        reply["ticket_ref"] = ref
        text += " 工单号 " + str(ref) + "。"
    cur.execute("UPDATE conversation SET active_case_id=%s,focus=%s WHERE id=%s", (case.id, case.kind, conv["id"]))
    publish(cur, conv["id"], dict(reply, text=text, version=case.revision))
    return record_turn(cur, conv, key, command, seq, case)

