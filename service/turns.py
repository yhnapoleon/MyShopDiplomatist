from copy import deepcopy
import logging
import re
import threading
from uuid import NAMESPACE_URL, uuid4, uuid5

import psycopg
import psycopg2
from eventsourcing import persistence
from fastapi import HTTPException
from psycopg.types.json import Jsonb

from . import tickets, model_stream, buyer_progress
from .case_store import ServiceCase, goal_for, instances, load_case
from .context import assemble_context
from .db import transaction
from . import merchant_releases
from .presentation import Presentation, preferences, public_view, resolve_choice, wire_messages
from .knowledge_store import DEMO_AS_OF, get_release
from .knowledge_chat import knowledge_enabled, still_current
from .dialogue import (
    apply_input,
    evaluate,
    immediate_pending,
    is_handoff_request,
    resolve_case,
    validate_action,
)

log = logging.getLogger(__name__)


def owned(cur, cid, actor, lock=False):
    cur.execute(
        "SELECT * FROM conversation WHERE id=%s AND merchant=%s AND buyer=%s"
        + (" FOR UPDATE" if lock else ""),
        (str(cid), actor["merchant"], actor["buyer"]),
    )
    row = cur.fetchone()
    if not row:
        raise HTTPException(404, "会话不可用")
    return row


def publish(cur, cid, payload, *, infer_preferences=True):
    if (payload.get("role")=="agent" or payload.get("ticket_ref")) and not payload.get("decision"):
        from .advisor import evidence_decision
        decision=evidence_decision(cur,cid,payload)
        if decision:
            payload=dict(payload,decision=decision)
    if payload.get("role") in ("agent","notice") and (payload.get("refund_preview") or payload.get("preview_id") or payload.get("operation_id")):
        from .scope_trace import refund_event
        refund_event(cur,cid,payload)
    if payload.get("ticket_ref"):
        from .scope_trace import ticket_event
        ticket_event(cur, cid, payload)
    view = payload.get("ui") or public_view(payload)
    if view:
        cur.execute("""SELECT r.config->'presentation' AS presentation, v.release_id
                       FROM case_view v JOIN conversation c ON c.id=v.conversation_id
                       LEFT JOIN merchant_release r ON r.release_id=v.release_id AND r.merchant=c.merchant
                       WHERE v.id=%s AND c.id=%s""", (payload["case_id"], str(cid)))
        binding = cur.fetchone()
        presentation = Presentation.model_validate(binding["presentation"] or {}).model_dump()
        payload = dict(payload, ui={"schema": 1, **presentation,
                                    "release_id": binding["release_id"], **view,
                                    "messages": wire_messages(payload, view)})
    cur.execute(
        "UPDATE conversation SET seq=seq+1 WHERE id=%s RETURNING seq", (str(cid),)
    )
    seq = cur.fetchone()["seq"]
    cur.execute(
        "INSERT INTO conversation_event(conversation_id,seq,payload) VALUES (%s,%s,%s)",
        (str(cid), seq, Jsonb(payload)),
    )
    if infer_preferences and payload.get("role")=="buyer" and payload.get("text"):
        from .advisor_catalog import remember, stated
        if stated(payload["text"]):
            cur.execute("SELECT id,merchant,buyer FROM conversation WHERE id=%s",(cid,))
            owner=cur.fetchone()
            if not owner['buyer'].startswith('guest:'):
                remember(cur,owner,payload["text"],seq)
    return seq


def choice_label(row):
    obj = row["state"].get("selected") or row["state"].get("query") or {}
    ref = obj.get("order_ref")
    if ref:
        return f"{row['goal']} · {ref}" + (
            f" · 商品行 {obj['line']}" if obj.get("line") else ""
        )
    return f"{row['goal']} · 第 {row['created_seq']} 条消息"


def record_turn(cur, conv, key, command, seq, case=None, work=None, tid=None):
    tid = tid or str(uuid4())
    cur.execute(
        """INSERT INTO turn(conversation_id,request_key,id,input,input_seq,case_id,expected_version,status,work)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (
            conv["id"],
            str(key),
            tid,
            Jsonb(command),
            seq,
            case.id if case else None,
            case.revision if case else None,
            "pending" if work is not None else "completed",
            Jsonb(work) if work is not None else None,
        ),
    )
    return {"turn_id": tid, "input_seq": seq}


def append_input(store, cid, actor, key, command):
    with store.write() as cur:
        conv = owned(cur, cid, actor, lock=True)
        return append_locked(store, cur, conv, actor, key, command)


def append_locked(store, cur, conv, actor, key, command, *, quoted_seq=None, legacy_replay=False):
    cid = conv["id"]
    cur.execute(
        "SELECT id,input,input_seq,business_receipt FROM turn WHERE conversation_id=%s AND request_key=%s",
        (str(cid), str(key)),
    )
    existing = cur.fetchone()
    if existing:
        if existing["input"] != command:
            raise HTTPException(409, "这条消息编号已用于其他内容。")
        return {"turn_id": str(existing["id"]), "input_seq": existing["input_seq"], **(existing["business_receipt"] or {})}
    if command.get("action") in ("start_guide", "resume_guide", "guide_choice"):
        from .use_guide import dispatch
        return dispatch(store, cur, conv, actor, key, command)
    from . import customer_agent
    if not legacy_replay and customer_agent.live() and quoted_seq is None and command.get("text") and "action" not in command:
        return customer_agent.admit(store, cur, conv, actor, key, command)
    if not quoted_seq and not command.get("case_id"):
        pair = tickets.split_complaint_query(command.get("text", ""))
        if pair:
            first, second = pair
            # The turn retains the complete original for idempotent replay. Each
            # case timeline receives the clause that actually concerns it.
            result = append_locked(store, cur, conv, actor, key, {"text":first})
            fresh = owned(cur, cid, actor)
            child_key = uuid5(NAMESPACE_URL, f"ticket-query:{cid}:{key}")
            child = append_locked(store, cur, fresh, actor, child_key, {"text":second}, quoted_seq=result["input_seq"])
            receipt = {"related_turn_id":child["turn_id"]}
            cur.execute("UPDATE turn SET input=%s,business_receipt=%s WHERE id=%s",
                        (Jsonb(command),Jsonb(receipt),result["turn_id"]))
            return dict(result,**receipt)
    rows = instances(cur, cid)
    if quoted_seq is None:
        from . import buyer_care
        care = buyer_care.dispatch(store,cur,conv,actor,key,command,rows)
        if care is not None:
            return care
        from . import shopping_tasks
        sales=shopping_tasks.dispatch(store,cur,conv,actor,key,command,rows)
        if sales is not None:
            return sales
        from .advisor import dispatch
        handled = dispatch(store,cur,conv,actor,key,command,rows)
        if handled is not None:
            return handled
    by_id = {r["id"]: r for r in rows}
    guest = actor["buyer"].startswith("guest:")
    work = dict(command)
    if quoted_seq is not None:
        work["_shipment_followup"] = True
    if conv["candidates"]:
        work["_candidates"] = conv["candidates"]
    target_id = str(command.get("case_id") or conv["active_case_id"] or "")
    target = by_id.get(target_id)
    if command.get("case_id") and not target:
        raise HTTPException(404, "事项不可用。")
    if command.get("action") == "choose_flow":
        work["text"] = resolve_choice(target, command)
        route = {"case_id": target_id}
    else:
        route = tickets.ticket_route(cur, conv, rows, target, command)
    if route is None:
        route = resolve_case(rows, str(conv["active_case_id"] or ""), work, guest=guest)
    if route.get("case_ordinal"):
        work["_case_ordinal"] = True
    ref = route.get("case_id")
    prior = by_id.get(ref)
    if "action" in command and command["action"] != "choose_flow":
        if prior is None:
            raise HTTPException(409, "该选择已过期。")
        validate_action(prior, command)
    if prior:
        case = load_case(store, cur, ref)
    elif route.get("kind") and not route.get("clarification"):
        kind = route["kind"]
        initial = {}
        if kind in ("fit","knowledge"):
            initial = {"flow_enabled":True,"service_mode":preferences(cur,actor)["service_mode"]}
        elif kind in ("shipment","refund","complaint") and not re.search(r"[AE]-\d+|昨天|昨晚|另一|上次",work.get("text",""),re.I):
            cur.execute("SELECT order_ref FROM store_visit WHERE conversation_id=%s AND order_ref IS NOT NULL",(str(cid),))
            visit = cur.fetchone()
            if visit:
                initial = {"query":{"order_ref":visit["order_ref"]},"order_source":{"type":"store_visit","order_ref":visit["order_ref"]}}
        case = ServiceCase(
            str(cid),
            kind,
            goal_for(kind),
            merchant_releases.current(cur, actor["merchant"])["release_id"],
            initial,
            conv["seq"] + 1,
            0,
        )
    else:
        case = None
    note = work.get("text", "选择订单商品")
    if prior and "action" not in command and note.strip().isascii() and note.strip().isdigit() and len(note.strip()) <= 2:
        options = prior["state"].get("flow_wait", {}).get("choices", [])
        index = int(note.strip()) - 1
        if prior["owner"] == "bot" and 0 <= index < len(options):
            work["text"] = options[index]["label"]
    if command.get("action") in ("confirm_refund", "cancel_refund"):
        note = "确认提交退款申请" if command["action"] == "confirm_refund" else "取消本次退款预览"
    if prior and command.get("action") in ("select_line", "select_refund_line"):
        choices = prior["state"].get("refund_choices", []) if command["action"] == "select_refund_line" else prior["state"].get("surface", {}).get("choices", [])
        opt = next((o for o in choices if o["ref"] == command["opaque_ref"]), None)
        if opt:
            note = f"选择 {opt['order_ref']} 的{opt['label']}"
    message = {"role": "buyer", "text": note}
    if quoted_seq is not None:
        message["related_input_seq"] = quoted_seq
    if case:
        message["case_id"] = str(case.id)
    seq = publish(cur, cid, message)
    candidates = route.get("candidates") or []
    login_request = (
        {"key": str(key), "text": note}
        if guest and not case and "登录" in (route.get("clarification") or "")
        else None
    )
    cur.execute(
        "UPDATE conversation SET candidates=%s,login_request=%s WHERE id=%s",
        (
            Jsonb(candidates),
            Jsonb(login_request) if login_request else None,
            str(cid),
        ),
    )
    if case is None:
        reply = {
            "text": route.get("clarification") or "请说明要办理的事项。",
            "role": "agent",
        }
        if candidates:
            reply["case_choices"] = [
                {"id": i, "label": choice_label(by_id[i])} for i in candidates
            ]
        publish(cur, cid, reply)
        return record_turn(cur, conv, key, command, seq)
    case_row = prior or {
        "id": str(case.id),
        "version": case.revision,
        "kind": case.kind,
        "state": case.state,
        "goal": case.goal,
        "phase": case.phase,
        "owner": case.owner,
        "pending_question": None,
    }
    ticket_action = route.get("ticket_action")
    if ticket_action == "lookup" or ticket_action == "escalate" and prior and case.owner != "bot":
        if ticket_action == "escalate":
            tickets.escalate(cur, store, case, note)
        ref = tickets.by_case(cur, case.id)["ref"]
        info = tickets.lookup(cur, conv, ref)
        publish(cur, cid, {"role":"notice", "case_id":str(case.id), "ticket_ref":ref,
                           "text":tickets.receipt_text(info) + ((" 最近答复：" + info["last_reply"]["text"]) if info["last_reply"] else "")})
        return record_turn(cur, conv, key, command, seq, case)
    if case.phase == "resolved" and "action" not in command:
        owner = "bot" if case.owner == "bot" else "queue"
        case.transition(owner, "open", "buyer_reopened")
        if owner == "queue":
            tickets.reopen(cur, case)
        publish(
            cur,
            cid,
            {"role": "notice", "case_id": str(case.id), "text": "已重新打开该事项。"},
        )
    refund_action = command.get("action") in ("select_refund_line", "confirm_refund", "cancel_refund")
    if case.kind == "refund" and (refund_action or (case.owner == "bot" and not route.get("handoff"))):
        from .refund_chat import refund_reply
        if not prior or (prior["phase"] == "resolved" and "action" not in command):
            store.persist(cur, case, focus_seq=seq)
        case_row.update(version=case.revision, phase=case.phase, owner=case.owner)
        tid = str(uuid4())
        state = deepcopy(case.state)
        active = by_id.get(str(conv["active_case_id"]))
        inherited = None
        if active and active["kind"] == "shipment" and any(s in note for s in ("这件", "那件", "这个", "刚才", "色")):
            inherited = active["state"].get("selected") or active["state"].get("query")
        if refund_action and (case.phase == "resolved" or case.owner != "bot") and command.get("action") == "select_refund_line":
            raise HTTPException(409, "该事项当前无法选择商品。")
        reply, question, receipt = refund_reply(cur, conv, case_row, command, state, seq, tid, inherited)
        replay = receipt.get("preview_id") and str(receipt["preview_id"]) != str(
            (case.state.get("refund_preview") or {}).get("id")
        )
        if not replay:
            case.accept(state, seq)
            case.answer(state, question, seq)
            if state.get("dispute", {}).get("source_seq") == seq:
                case.transition("queue", "open", "refund_dispute")
            store.persist(cur, case, focus_seq=seq)
            if state.get("dispute", {}).get("source_seq") == seq:
                ref = tickets.handoff_case(cur, case, "退款争议", seq=seq)
                reply.update(ticket_ref=ref, text=reply["text"] + " 工单 " + ref + "。")
            cur.execute("UPDATE conversation SET active_case_id=%s,focus=%s WHERE id=%s", (case.id, case.kind, cid))
        publish(cur, cid, dict(reply, role="notice" if replay or (customer_agent.live() and refund_action) else "agent", kind=case.kind,
                               case_id=str(case.id), version=case.revision))
        result = record_turn(cur, conv, key, command, seq, case, tid=tid)
        context = assemble_context(
            dict(case_row, id=str(case.id), state=case.state, phase=case.phase, owner=case.owner,
                 version=case.revision, pending_question=case.pending),
            command, seq, earlier_messages(cur, str(cid), seq),
            scope={"merchant": conv["merchant"], "buyer": conv["buyer"], "conversation_id": str(cid)},
            other_cases=[r for r in rows if str(r["id"]) != str(case.id)],
        )
        cur.execute("UPDATE turn SET business_receipt=%s,context=%s WHERE id=%s", (Jsonb(receipt), Jsonb(context), tid))
        return dict(result, **receipt)
    state = apply_input(case_row, work, seq)
    active = by_id.get(str(conv["active_case_id"]))
    if case.kind == "complaint":
        if tickets.SPECIAL.search(note):
            state["high_impact"] = True
        if not state.get("carrier_evidence") and (
            tickets.DISPUTE.search(note) or state.get("needs_package") or "没收到" in note or "未收到" in note
        ):
            tickets.collect_target(cur, conv, active, state, note)
    if case.kind == "knowledge" and active and active["id"] != str(case.id):
        subject = state["knowledge"]
        if subject.get("personal") and not subject.get("order_ref") and active["kind"] in ("shipment", "refund"):
            # An explicit deictic reference points at this conversation's active
            # order. A question about "上周那单" still requires identifying it.
            if any(word in note for word in ("这单", "这笔", "刚才", "这个订单", "这件")):
                selected = active["state"].get("selected") or active["state"].get("query") or {}
                if selected.get("order_ref"):
                    subject.update({k: selected[k] for k in ("order_ref", "line") if selected.get(k)})
                    state["query"] = {"order_ref": selected["order_ref"]}
    case.accept(state, seq)
    accepted_question = immediate_pending(case_row, state)
    if accepted_question != case.pending:
        case.set_question(accepted_question)
    cur.execute(
        "UPDATE conversation SET active_case_id=%s,focus=%s WHERE id=%s",
        (case.id, case.kind, str(cid)),
    )
    if case.owner == "bot" and (
        work.get("_handoff")
        or route.get("handoff")
        or case.kind == "complaint"
        or is_handoff_request(note)
    ):
        if case.kind == "refund" and (case.state.get("refund_preview") or case.state.get("refund_choices")):
            from .refunds import invalidate
            invalidate(cur, str(case.id))
            case.withdraw_refund()
        case.transition("queue", "open", "buyer_requested_handoff")
        store.persist(cur, case, focus_seq=seq)
        ref = tickets.handoff_case(cur, case, "买家提出争议或要求人工", seq=seq)
        if ticket_action == "escalate":
            tickets.escalate(cur, store, case, note)
        text = tickets.receipt_text(tickets.lookup(cur, conv, ref))
        if state.get("needs_package"):
            text += " 请补充订单号、商品颜色或包裹号，以便核对。"
        publish(cur, cid, {"role":"notice","case_id":str(case.id),"ticket_ref":ref,"text":text})
        return record_turn(cur, conv, key, command, seq, case)
    store.persist(cur, case, focus_seq=seq)
    if case.owner != "bot" and case.kind == "complaint" and state.get("carrier_evidence") != case_row["state"].get("carrier_evidence"):
        ticket = tickets.handoff_case(cur, case, "补充包裹", seq=seq, extra={
            "complaint_target":state["complaint_target"], "carrier_evidence":state["carrier_evidence"]})
        tickets.event(cur, case, "evidence", "buyer", "已按补充信息定位包裹")
        publish(cur, cid, {"role":"notice","case_id":str(case.id),"ticket_ref":ticket,"text":"包裹信息已补充到工单 "+ticket+"。"})
    # Freeze cross-case metadata at admission so a delayed answer cannot see
    # a later order selection or future operator update in another case.
    work["_summaries"] = [
        {
            **{
                k: r[k]
                for k in (
                    "id",
                    "kind",
                    "goal",
                    "pending_question",
                    "phase",
                    "version",
                )
            },
            "state": {"selected": r["state"].get("selected")},
        }
        for r in rows
        if r["id"] != str(case.id)
    ]
    return record_turn(
        cur, conv, key, command, seq, case, work if case.owner == "bot" else None
    )


def take_work(store, tid):
    with store.write() as cur:
        lease = str(uuid4())
        cur.execute(
            """UPDATE turn SET status='running',attempts=attempts+1,lease_id=%s,lease_until=now()+interval '90 seconds'
            WHERE id=%s AND ((status='pending' AND available_at<=now()) OR (status='running' AND lease_until<now())) RETURNING *""",
            (lease, str(tid)),
        )
        return cur.fetchone()


def earlier_messages(cur, cid, input_seq):
    cur.execute(
        """SELECT e.seq,e.payload,l.case_id AS legacy_id FROM conversation_event e
        LEFT JOIN legacy_case_input l USING(conversation_id,seq)
        WHERE e.conversation_id=%s AND e.seq<%s ORDER BY e.seq""",
        (cid, input_seq),
    )
    return [
        dict(
            r["payload"],
            seq=r["seq"],
            case_id=r["payload"].get("case_id")
            or (str(r["legacy_id"]) if r["legacy_id"] else None),
        )
        for r in cur.fetchall()
    ]


def prepare_turn(job):
    with transaction() as cur:
        return _prepare(cur, job)


def _prepare(cur, job):
    cid = str(job["conversation_id"])
    cur.execute("SELECT * FROM conversation WHERE id=%s", (cid,))
    conv = cur.fetchone()
    rows = instances(cur, cid)
    case = next(r for r in rows if r["id"] == str(job["case_id"]))
    if case["version"] != job["expected_version"] or case["owner"] != "bot":
        return None
    knowledge = case["kind"] in ("fit", "knowledge")
    manifest = merchant_releases.by_id(cur, conv["merchant"], case["release_id"]) if knowledge else None
    release = manifest["knowledge_release_id"] if manifest else get_release(cur, conv["merchant"]) if knowledge else None
    if manifest:
        conv = dict(conv, _knowledge_release=release)
    enabled = knowledge_enabled(cur, conv["merchant"]) if knowledge else True
    history = earlier_messages(cur, cid, job["input_seq"])
    if enabled:
        state, reply, audits = evaluate(cur, dict(conv, _turn_id=str(job["id"])), case, job["work"],
                                        job["input_seq"], manifest=manifest)
    else:
        state = apply_input(case, job["work"], job["input_seq"])
        for field in ("rows", "evidence", "handoff"):
            state.pop(field, None)
        prompt = "本店暂未开放知识查询，请联系本店客服核实。"
        reply = {"text": prompt, "evidence_status": "unavailable", "evidence": [], "pending_question": prompt}
        audits = [{"tool": "search_knowledge", "args": {"merchant": conv["merchant"], "buyer": conv["buyer"]},
                   "evidence": {"evidence_status": "unavailable", "reason": "permission_disabled"}}]
    input_case = dict(
        case,
        state=state,
        pending_question=reply.get("pending_question", case["pending_question"]),
    )
    scope = {
        "merchant": conv["merchant"],
        "buyer": conv["buyer"],
        "conversation_id": cid,
    }
    fresh_evidence = []
    if knowledge:
        fresh_evidence = reply.get("evidence", [])
        if release:
            input_case["knowledge_release_id"] = release
        if manifest and enabled:
            reply["text"] = manifest["config"]["reply_template"].replace("{answer}", reply["text"])
            reply.update(release_id=manifest["release_id"], release_edition=manifest["edition"])
    elif case["kind"] == "shipment" and any(
        a["tool"] == "get_shipment" and a["evidence"] for a in audits
    ):
        fresh_evidence = [state["shipment"]]
    context = assemble_context(
        input_case,
        job["work"],
        job["input_seq"],
        history,
        scope=scope,
        current_evidence=fresh_evidence,
        revisions={r["segment_id"]: r["doc_revision"] for r in fresh_evidence} if knowledge else None,
        required_refs=[r["ref"] for r in fresh_evidence] if knowledge else (),
        as_of=(reply.get("event_scope") or {}).get("as_of", DEMO_AS_OF) if knowledge else None,
        other_cases=job["work"].get("_summaries", []),
    )
    return state, reply, audits, context, (release, enabled, bool(manifest))


def commit_turn(store, job, prepared):
    with store.write() as cur:
        commit_prepared(store, cur, job, prepared)


def commit_prepared(store, cur, job, prepared):
    cid = str(job["conversation_id"])
    cur.execute("SELECT id FROM conversation WHERE id=%s FOR UPDATE", (cid,))
    cur.execute(
        "SELECT status,lease_id,case_id,expected_version FROM turn WHERE id=%s FOR UPDATE", (job["id"],)
    )
    row = cur.fetchone()
    if row["status"] != "running" or row["lease_id"] != job["lease_id"]:
        return
    case = load_case(store, cur, job["case_id"])
    if (
        prepared is None
        or case.owner != "bot"
        or case.revision != job["expected_version"]
    ):
        cur.execute(
            "UPDATE turn SET status='superseded',lease_id=NULL,lease_until=NULL WHERE id=%s",
            (job["id"],),
        )
        return
    state, reply, audits, context, snapshot = prepared
    if case.kind in ("fit", "knowledge"):
        cur.execute("SELECT merchant FROM conversation WHERE id=%s", (cid,))
        merchant = cur.fetchone()["merchant"]
        if not still_current(cur, merchant, snapshot, reply):
            # Publication and withdrawal use the exclusive side of the shop
            # lock. Refresh the whole answer under our shared commit lock,
            # including missing rows and policy conflicts, before publishing.
            state, reply, audits, context, snapshot = _prepare(cur, job)
            if not still_current(cur, merchant, snapshot, reply):
                raise RuntimeError("Knowledge scope changed while the shop lock was held")
    if context["status"] != "ready":
        prompt = (
            "本轮必要资料超过输入预算，请分开说明要办理的问题。"
            if context["status"] == "needs_split"
            else "当前依据需要重新核实，请确认要查询的对象。"
        )
        reply = {"text": prompt, "pending_question": prompt}
        state.pop("surface", None)
    pending = reply.get("pending_question")
    public = dict(
        {k: v for k, v in reply.items() if k != "pending_question"},
        role="agent",
        case_id=str(case.id),
        kind=case.kind,
        version=case.revision + 1,
    )
    if state.get("surface"):
        state["surface"]["version"] = case.revision + 1
    if public.get("surface"):
        public["surface"]["version"] = case.revision + 1
    case.answer(state, pending, job["input_seq"])
    if state.get("handoff", {}).get("source_seq") == job["input_seq"]:
        case.transition("queue", "open", state["handoff"]["reason"])
        public["version"] = case.revision
    store.persist(cur, case)
    if state.get("handoff", {}).get("source_seq") == job["input_seq"]:
        ref = tickets.handoff_case(cur, case, state["handoff"]["reason"], seq=job["input_seq"])
        public.update(ticket_ref=ref, text=public["text"] + " 工单 " + ref + "。")
    for audit in audits:
        cur.execute(
            "INSERT INTO tool_call VALUES (%s,%s,%s,%s,%s,%s)",
            (
                cid,
                case.id,
                job["input_seq"],
                audit["tool"],
                Jsonb(audit["args"]),
                Jsonb(audit["evidence"]),
            ),
        )
    publish(cur, cid, dict(public, completed_request_key=str(job["request_key"])))
    cur.execute(
        "UPDATE turn SET status='completed',context=%s,failure=NULL,lease_id=NULL,lease_until=NULL WHERE id=%s",
        (Jsonb(context), job["id"]),
    )


TRANSIENT_ERRORS = (
    psycopg.OperationalError, psycopg.InterfaceError,
    psycopg2.OperationalError, psycopg2.InterfaceError,
    persistence.OperationalError, persistence.InterfaceError, persistence.ConnectionUnavailableError,
)


def record_failure(store, job, exc):
    with store.write() as cur:
        cur.execute("SELECT id FROM conversation WHERE id=%s FOR UPDATE", (job["conversation_id"],))
        cur.execute("SELECT status,lease_id,case_id,expected_version FROM turn WHERE id=%s FOR UPDATE", (job["id"],))
        row = cur.fetchone()
        if row["status"] != "running" or row["lease_id"] != job["lease_id"]:
            return
        case = load_case(store, cur, row["case_id"])
        if case.revision != row["expected_version"]:
            status = "superseded"
        elif ((isinstance(exc, TRANSIENT_ERRORS) and job["attempts"] < 3)
              or (isinstance(exc, model_stream.ModelTemporarilyUnavailable) and job["attempts"] < 2)):
            status = "pending"
        else:
            status = "failed"
            publish(cur, job["conversation_id"], {
                "role": "notice", "case_id": str(case.id),
                "completed_request_key": str(job["request_key"]),
                "text": ("客服连接暂时没有恢复。这条消息已保留，您可以查看原事项进度，或请人工接着核对。"
                         if isinstance(exc, model_stream.ModelTemporarilyUnavailable)
                         else "这次查询暂未完成。您可以继续询问，或请人工接着核对当前事项。")
            })
        cur.execute(
            """UPDATE turn SET status=%s,failure=%s,lease_id=NULL,lease_until=NULL,
                      available_at=now()+%s*interval '1 second' WHERE id=%s""",
            (status, type(exc).__name__, min(job["attempts"], 2), job["id"]),
        )
        buyer_progress.notify(cur,job["request_key"])


def process_turn(store, tid):
    # Admission is already durable. Even when the database is unavailable for
    # recording an error, the recovery worker can reclaim the original turn.
    try:
        job = take_work(store, tid)
        if job is None:
            return
        try:
            if (job.get("work") or {}).get("engine") == "customer-llm-v1":
                from . import customer_agent
                token = model_stream.active.set(model_stream.observe(store, job["id"], job["request_key"]))
                try:
                    customer_agent.process(store, job)
                finally:
                    model_stream.active.reset(token)
            else:
                commit_turn(store, job, prepare_turn(job))
        except Exception as exc:
            log.exception("Processing dialogue turn %s failed", tid)
            record_failure(store, job, exc)
    except TRANSIENT_ERRORS:
        log.exception("Dialogue turn %s awaits database recovery", tid)


def submit(store, cid, actor, key, command):
    receipt = append_input(store, cid, actor, key, command)
    process_turn(store, receipt["turn_id"])
    if receipt.get("related_turn_id"):
        process_turn(store,receipt["related_turn_id"])
    return receipt


def recover(store, stop: threading.Event):
    while not stop.is_set():
        try:
            with transaction() as cur:
                cur.execute("""SELECT id FROM turn WHERE
                    (status='pending' AND available_at<=now() AND accepted_at < now()-interval '1 second') OR
                    (status='running' AND lease_until<now()) ORDER BY accepted_at LIMIT 16""")
                jobs = cur.fetchall()
            for row in jobs:
                process_turn(store, row["id"])
        except Exception:
            log.exception("Dialogue worker could not complete work")
        stop.wait(1)
