"""Ticket receipts and desk evidence. The case aggregate owns the right to reply."""

import re

from fastapi import HTTPException
from psycopg.types.json import Jsonb

from .case_routing import COLORS, ORDER, case_order, route, clarify, is_handoff_request
from .gateway import Shipment, get_shipment

DISPUTE = re.compile(
    r"空包|盒子里.{0,5}(?:没|无)|(?:签收|收到).{0,12}(?:没收到|未收到|没拿到)|假货|索赔|我要赔偿"
)
ESCALATE = re.compile(r"催了|催办|投诉客服|找主管|升级投诉|没人处理")
REFERENCE = re.compile(r"(?<![A-Z0-9])(?:TK|ES)-[0-9]+(?![0-9])", re.I)
PARCEL = re.compile(r"(?<![A-Z0-9])(?:P|E)-[0-9]+", re.I)
SPECIAL = re.compile(r"假货|索赔|赔偿|赔付")


def split_complaint_query(text):
    parts = re.split(
        r"[。！？；;，,]\s*(?=(?:还有|另外|另查|再查|顺便|再问))", text, maxsplit=1
    )
    if (
        len(parts) == 2
        and re.search(r"投诉|人工|空包|假货|没收到", parts[0])
        and re.search(r"物流|到哪|在哪|另一单|包裹|订单", parts[1])
    ):
        return parts
    return None


def ticket_route(cur, conv, rows, target, command):
    text = command.get("text", "")
    if not text:
        return None
    ref = REFERENCE.search(text)
    if ref:
        cur.execute(
            """SELECT t.case_id FROM service_ticket t JOIN case_view v ON v.id=t.case_id
                       WHERE v.conversation_id=%s AND %s IN (t.ref,t.escalation_ref)""",
            (conv["id"], ref[0].upper()),
        )
        found = cur.fetchone()
        if not found:
            return route(
                clarification="此会话查不到该工单。可用买家侧的按号查询查看本人本店工单。"
            )
        matched = next(r for r in rows if r["id"] == str(found["case_id"]))
        if command.get("case_id") and str(command["case_id"]) != matched["id"]:
            return route(clarification="所选事项和工单编号不同，请核对。")
        return dict(
            route(matched),
            ticket_action="escalate" if ESCALATE.search(text) else "lookup",
        )
    if (
        target
        and target["owner"] != "bot"
        and target["phase"] != "resolved"
        and is_handoff_request(text)
    ):
        return dict(route(target), ticket_action="lookup")
    if ESCALATE.search(text):
        candidates = [r for r in rows if r["owner"] != "bot"]
        if target and target in candidates:
            return dict(route(target), ticket_action="escalate")
        if len(candidates) == 1:
            return dict(route(candidates[0]), ticket_action="escalate")
        if candidates:
            return route(clarification="请提供要催办的工单号。")
        return dict(route(kind="complaint"), ticket_action="escalate")
    if (
        conv["buyer"].startswith("guest:")
        and ORDER.search(text)
        and (DISPUTE.search(text) or target and target["kind"] == "complaint")
    ):
        return route(clarification="请先登录模拟买家账号，再核对订单。")
    if (
        target
        and target["kind"] == "complaint"
        and target["owner"] != "bot"
        and (
            target["state"].get("needs_package")
            and re.fullmatch(
                r"(?:是|我的)?(?:订单(?:号)?(?:是|为)?\s*)?[AE]-\d+(?:\s*的?\s*(?:白色|蓝色|紫色|黑色|红色)(?:那件|商品)?)?|(?:包裹号?\s*)?[PE]-\d+|白色|蓝色|紫色|黑色|红色",
                text.strip(" 。！？"),
                re.I,
            )
        )
    ):
        return route(target)
    implicit = (
        target
        and target["kind"] == "shipment"
        and "已签收" in str(target["state"].get("shipment", {}).get("status") or "")
        and re.search(r"没收到|未收到|没拿到", text)
    )
    if not (DISPUTE.search(text) or implicit):
        return None
    if len({m[0].upper() for m in ORDER.finditer(text)}) > 1:
        return route(clarification="请先说明有争议的是哪笔订单。")
    order = ORDER.search(text)
    ref_order = order[0].upper() if order else case_order(target) if target else None
    color = next((c for c in COLORS if c in text), None)
    parcel = PARCEL.search(text)
    matches = []
    for row in rows:
        if row["kind"] != "complaint" or row["phase"] == "resolved":
            continue
        bound = row["state"].get("complaint_target", {})
        if ref_order and bound.get("order_ref") != ref_order:
            continue
        if (
            color
            and bound.get("color") != color
            or parcel
            and bound.get("package") != parcel[0].upper()
        ):
            continue
        if not ref_order and not parcel and row != target:
            continue
        if bool(SPECIAL.search(text)) != bool(row["state"].get("high_impact")):
            continue
        matches.append(row)
    if len(matches) > 1:
        return clarify(matches)
    return route(matches[0]) if matches else route(kind="complaint")


def collect_target(cur, conv, active, state, text):
    """Freeze one verified carrier observation. Preserve unresolved references for the next input."""
    if conv["buyer"].startswith("guest:"):
        state["needs_package"] = True
        return
    order_match = ORDER.search(text)
    previous = state.get("complaint_target", {})
    order = order_match[0].upper() if order_match else previous.get("order_ref") or state.get("query",{}).get("order_ref")
    if (
        not order
        and active
        and (not SPECIAL.search(text) or re.search("这件|那件|这单|这笔|这个", text))
    ):
        order = case_order(active)
        if order and active["kind"] != "complaint":
            state["order_source"] = {
                "case_id": active["id"],
                "version": active["version"],
                "order_ref": order,
            }
    color = next((c for c in COLORS if c in text), previous.get("color"))
    pkg = PARCEL.search(text)
    package = (
        pkg[0].upper()
        if pkg
        and (
            not order_match
            or pkg.span() != order_match.span()
            or "包裹" in text[: pkg.start()]
        )
        else None
    )
    if package and order == package:
        order = None
    if not order and not package:
        state["needs_package"] = True
        return
    if order:
        state["query"] = {"order_ref": order}
    params = dict(
        merchant=conv["merchant"],
        buyer=conv["buyer"],
        order=order,
        cid=str(conv["id"]),
        color=color,
        package=package,
    )
    cur.execute(
        """SELECT l.order_ref,l.line,l.color,c.package,p.status FROM order_line l
        JOIN shipment_component c USING(merchant,buyer,order_ref,line) JOIN parcel p ON p.merchant=c.merchant AND p.package=c.package
        WHERE l.merchant=%(merchant)s AND l.buyer=%(buyer)s AND (%(order)s::text IS NULL OR l.order_ref=%(order)s)
        AND (%(order)s::text IS NOT NULL OR NOT EXISTS (
            SELECT FROM demo_journey j WHERE j.order_ref=l.order_ref AND j.conversation_id<>%(cid)s))
        AND (%(color)s::text IS NULL OR l.color=%(color)s) AND (%(package)s::text IS NULL OR c.package=%(package)s)
        ORDER BY l.order_ref,l.line,c.package""",
        params,
    )
    choices = cur.fetchall()
    if len(choices) > 1 and re.search(r"签收|收到的|收到那", text):
        signed = [r for r in choices if r["status"].startswith("已签收")]
        if signed:
            choices = signed
    if len(choices) > 1 and not color and active and active["kind"] == "shipment":
        selected = active["state"].get("shipment", {}).get("package")
        if selected and not re.search(r"另一|那件|另一个", text):
            choices = [r for r in choices if r["package"] == selected] or choices
    state["complaint_target"] = {"order_ref": order, "color": color}
    if len(choices) != 1:
        state["needs_package"] = True
        return
    row = choices[0]
    state["complaint_target"] = dict(row)
    info = get_shipment(
        cur,
        conv,
        None,
        Shipment(order_ref=row["order_ref"], line=row["line"], package=row["package"]),
    )
    state["carrier_evidence"] = info["packages"][0]
    state["needs_package"] = False


def event(cur, case, action, actor, detail):
    cur.execute(
        """INSERT INTO ticket_event(case_id,version,action,actor,detail) VALUES (%s,%s,%s,%s,%s)
                   ON CONFLICT DO NOTHING""",
        (case.id, case.revision, action, actor, detail),
    )


def handoff_case(cur, case, reason, *, seq=None, extra=None):
    """Called after persisting the case, under the conversation lock in that same transaction."""
    state = case.state
    cur.execute(
        """SELECT seq,payload->>'text' AS text FROM conversation_event
        WHERE conversation_id=%s AND payload->>'case_id'=%s AND payload->>'role'='buyer'
        AND (%s::integer IS NULL OR seq<=%s) ORDER BY seq DESC LIMIT 1""",
        (case.cid, str(case.id), seq, seq),
    )
    quote = cur.fetchone()
    evidence = {
        k: state[k]
        for k in (
            "complaint_target",
            "carrier_evidence",
            "order_source",
            "shipment",
            "handoff",
            "dispute",
            "operation_id",
        )
        if state.get(k)
    }
    if quote:
        evidence["statement"] = dict(quote)
    if state.get("knowledge"):
        subject = state["knowledge"]
        evidence["consultation"] = {k: subject[k] for k in ("device", "cable", "topic_question") if subject.get(k)}
    if guide := state.get("use_guide"):
        evidence["use_guide"] = {k: guide[k] for k in ("order", "target", "topic", "cable", "conclusion", "sources", "path") if k in guide}
    evidence.update(extra or {})
    queue = (
        "争议专席"
        if state.get("high_impact")
        else "政策"
        if case.kind == "knowledge" and state.get("handoff", {}).get("reason") == "product_spec"
        else "履约"
        if state.get("complaint_target") or state.get("needs_package")
        else {"exchange":"售后", "refund": "售后", "knowledge": "政策", "shipment": "履约"}.get(
            case.kind, "服务"
        )
    )
    if case.kind in ("fit", "knowledge") and queue in ("政策", "服务"):
        cur.execute("""SELECT r.config->'queues'->>'catalog_support' AS queue
            FROM conversation c JOIN merchant_release r ON r.merchant=c.merchant
            WHERE c.id=%s AND r.release_id=%s""", (case.cid, case.release))
        mapping = cur.fetchone()
        if mapping:
            queue = state.get("handoff", {}).get("queue") or mapping["queue"]
    cur.execute(
        """INSERT INTO service_ticket(case_id,queue,reason,evidence,created_at,queued_at)
        VALUES (%s,%s,%s,%s,now(),now()) ON CONFLICT(case_id) DO NOTHING RETURNING ref""",
        (case.id, queue, reason, Jsonb(evidence)),
    )
    new = cur.fetchone()
    if new:
        event(cur, case, "queued", "system", reason)
        return new["ref"]
    if extra:
        cur.execute(
            "UPDATE service_ticket SET evidence=evidence || %s WHERE case_id=%s",
            (Jsonb(extra), case.id),
        )
    return by_case(cur, case.id)["ref"]


def by_case(cur, case_id):
    cur.execute("SELECT * FROM service_ticket WHERE case_id=%s", (case_id,))
    return cur.fetchone()


def reopen(cur, case):
    cur.execute(
        "UPDATE service_ticket SET queued_at=now(),claimed_at=NULL,assigned_to=NULL,result=NULL WHERE case_id=%s",
        (case.id,),
    )
    event(cur, case, "reopen", "buyer", "重新排队")


def escalate(cur, store, case, text):
    ticket = by_case(cur, case.id)
    if (
        ticket["escalation_ref"]
        and ticket["queue"] == "主管"
        and case.phase != "resolved"
    ):
        return ticket["escalation_ref"]
    case.transition("queue", "open", "escalate")
    store.persist(cur, case)
    cur.execute(
        """UPDATE service_ticket SET queue='主管',queued_at=now(),claimed_at=NULL,assigned_to=NULL,result=NULL,
        escalation_ref=COALESCE(escalation_ref,'ES-' || nextval('ticket_number')),escalated_at=now()
        WHERE case_id=%s RETURNING escalation_ref""",
        (case.id,),
    )
    ref = cur.fetchone()["escalation_ref"]
    event(cur, case, "escalate", "buyer", text)
    return ref


def lookup(cur, conv, ref):
    cur.execute(
        """SELECT t.ref,t.queue,t.created_at,t.queued_at,t.claimed_at,t.result,t.escalation_ref,
        v.id AS case_id,v.conversation_id,v.phase,v.owner,to_char(h.opens,'HH24:MI') AS opens,
        to_char(h.closes,'HH24:MI') AS closes,
        (now() AT TIME ZONE 'Asia/Shanghai')::time BETWEEN h.opens AND h.closes AS in_hours
        FROM service_ticket t JOIN case_view v ON v.id=t.case_id JOIN conversation c ON c.id=v.conversation_id
        JOIN desk_hours h USING(merchant)
        WHERE c.merchant=%s AND c.buyer=%s AND %s IN (t.ref,t.escalation_ref)""",
        (conv["merchant"], conv["buyer"], ref.upper()),
    )
    row = cur.fetchone()
    if not row:
        raise HTTPException(404, "工单不可用")
    cur.execute(
        """SELECT seq,payload->>'text' AS text FROM conversation_event WHERE conversation_id=%s
        AND payload->>'case_id'=%s AND payload->>'role'='human' ORDER BY seq DESC LIMIT 1""",
        (str(row["conversation_id"]), str(row["case_id"])),
    )
    latest = cur.fetchone()
    cur.execute("""SELECT order_ref,line,original_package,package,delivered FROM complaint_replacement
                   WHERE case_id=%s""", (str(row["case_id"]),))
    replacement = cur.fetchone()
    status = (
        "已办结"
        if row["phase"] == "resolved"
        else "排队中"
        if row["owner"] == "queue"
        else "坐席已接手"
    )
    following = {
        "排队中": "等待坐席领取",
        "坐席已接手": "可在原事项补充材料",
        "已办结": "如需继续可按原号重开",
    }[status]
    return dict(
        row,
        status=status,
        next_step=following,
        last_reply=latest,
        replacement=replacement,
        service_hours=f"模拟服务时间 {row['opens']}–{row['closes']}（北京时间）",
    )


def receipt_text(status):
    parts = [
        f"工单 {status['ref']} · {status['queue']}队列 · {status['status']}。",
        status["next_step"] + "。",
    ]
    if status["escalation_ref"]:
        parts.append("升级编号 " + status["escalation_ref"] + "。")
    if status["result"]:
        parts.append("处理结果：" + status["result"])
    if status["status"] == "排队中" and not status["in_hours"]:
        parts.append(status["service_hours"])
    return "".join(parts)


def can_claim(agent, queue):
    return (
        agent == "supervisor"
        or queue != "主管"
        and (queue != "争议专席" or agent == "specialist")
    )


def can_view(agent, ticket):
    return agent == "supervisor" or (
        can_claim(agent, ticket["queue"]) and ticket["assigned_to"] in (None, agent)
    )
