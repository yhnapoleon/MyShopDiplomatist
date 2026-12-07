"""Case-level queue, ownership and visibility. Ticket handling plugs into this boundary."""

from fastapi import HTTPException
from psycopg.types.json import Jsonb

from . import tickets
from .case_store import load_case
from .turns import publish


def remember(cur, case_id, actor_id, key, body, result):
    cur.execute(
        "INSERT INTO case_command VALUES (%s,%s,%s,%s,%s)",
        (case_id, actor_id, str(key), Jsonb(body), Jsonb(result)),
    )
    return result


def change(store, cid, case_id, actor, key, body, *, staff=False):
    actor_id = actor["agent"] if staff else actor["buyer"]
    with store.write() as cur:
        cur.execute(
            """SELECT id,buyer FROM conversation WHERE id=%s AND merchant=%s FOR UPDATE""",
            (str(cid), actor["merchant"]),
        )
        conv = cur.fetchone()
        if not conv or (not staff and conv["buyer"] != actor_id):
            raise HTTPException(404, "事项不可用")
        cur.execute(
            "SELECT id FROM case_view WHERE id=%s AND conversation_id=%s",
            (str(case_id), str(cid)),
        )
        if not cur.fetchone():
            raise HTTPException(404, "事项不可用")
        cur.execute(
            "SELECT body,receipt FROM case_command WHERE case_id=%s AND actor=%s AND request_key=%s",
            (str(case_id), actor_id, str(key)),
        )
        prior = cur.fetchone()
        if prior:
            if prior["body"] != body:
                raise HTTPException(409, "操作编号已用于其他内容")
            return prior["receipt"]
        case = load_case(store, cur, case_id)
        op = body["action"]
        ticket = tickets.by_case(cur, case.id)
        if (
            op == "handoff"
            and not staff
            and ticket
            and case.owner != "bot"
            and case.phase != "resolved"
        ):
            return remember(
                cur,
                case.id,
                actor_id,
                key,
                body,
                {
                    "case_id": str(case.id),
                    "version": case.revision,
                    "owner": case.owner,
                    "phase": case.phase,
                    "ticket_ref": ticket["ref"],
                    "seq": None,
                },
            )
        if body["expected_version"] != case.revision:
            raise HTTPException(409, "事项已更新，请刷新后重试")
        owner, phase = case.owner, case.phase
        text = body.get("text") or ""
        role = "notice"
        if staff:
            if not ticket or not tickets.can_claim(actor_id, ticket["queue"]):
                raise HTTPException(403, "此队列需要对应专席权限")
            if op == "reassign":
                assignee = body.get("assignee")
                if (
                    actor_id != "supervisor"
                    or not assignee
                    or not text.strip()
                    or phase == "resolved"
                ):
                    raise HTTPException(403, "主管需选择接手人并填写重派原因")
                if not tickets.can_claim(assignee, ticket["queue"]):
                    raise HTTPException(422, "目标坐席无此队列权限")
                assignment_note = (
                    f"{ticket['assigned_to'] or case.owner} → {assignee}：{text}"
                )
                owner = "queue"
                cur.execute(
                    "UPDATE service_ticket SET assigned_to=%s,queued_at=now(),claimed_at=NULL WHERE case_id=%s",
                    (assignee, case.id),
                )
                text = "主管已重新派单，等待指定坐席领取。"
            elif op == "claim":
                if ticket["assigned_to"] and ticket["assigned_to"] != actor_id:
                    raise HTTPException(403, "工单已派给其他坐席")
                if owner != "queue" or phase == "resolved":
                    raise HTTPException(409, "事项不在待领取队列")
                owner = actor_id
                text = "坐席已领取该事项。"
            elif owner != actor_id:
                raise HTTPException(403, "请先领取此事项")
            elif op == "replace_item":
                from .replacements import authorize
                if phase == "resolved":
                    raise HTTPException(409, "请先重开工单。")
                text = authorize(cur, case, ticket, actor, conv["buyer"], body.get("line"))
            elif op == "resolve":
                if phase == "resolved":
                    raise HTTPException(409, "该工单已经办结")
                if not text.strip():
                    cur.execute(
                        """SELECT payload->>'text' AS text FROM conversation_event WHERE conversation_id=%s
                        AND payload->>'case_id'=%s AND payload->>'role'='human'
                        AND COALESCE((payload->>'version')::int,0) > COALESCE((SELECT max(version) FROM ticket_event
                            WHERE case_id=%s AND action IN ('reopen','escalate')),0) ORDER BY seq DESC LIMIT 1""",
                        (str(cid), str(case.id), case.id),
                    )
                    reply = cur.fetchone()
                    text = reply["text"] if reply else ""
                if not text.strip():
                    raise HTTPException(422, "请填写可公开的处理结果")
                phase = "resolved"
                if body.get('confirmed_empty'):
                    target=case.state.get('complaint_target') or {}
                    if case.kind!='complaint' or not all(target.get(k) for k in ('order_ref','line','package')):
                        raise HTTPException(409,"请先定位所属订单行和包裹。")
                    cur.execute("UPDATE service_ticket SET evidence=jsonb_set(evidence,'{confirmed_empty}','true') WHERE case_id=%s",(case.id,))
                    text+=" 已核实该包裹为空包，退款免寄回。"
                else:
                    cur.execute("UPDATE service_ticket SET evidence=evidence-'confirmed_empty' WHERE case_id=%s",(case.id,))
                cur.execute(
                    "UPDATE service_ticket SET result=%s WHERE case_id=%s",
                    (text, case.id),
                )
                text = "坐席已办结该事项。处理结果：" + text
            elif op in ("reply", "note", "correct"):
                if phase == "resolved" or not text.strip():
                    raise HTTPException(409, "请确认事项为办理中并填写内容")
                if op == "correct":
                    source = body.get("source_seq")
                    cur.execute(
                        """SELECT 1 FROM conversation_event e LEFT JOIN legacy_case_input l
                        USING(conversation_id,seq) WHERE e.conversation_id=%s AND e.seq=%s
                        AND COALESCE(e.payload->>'case_id',l.case_id::text)=%s""",
                        (str(cid), source, str(case.id)),
                    )
                    if not cur.fetchone():
                        raise HTTPException(422, "请选择本事项的一条来源消息")
                    text = f"摘要纠正（来源消息 {source}）：{text}"
                role = "human"
            else:
                raise HTTPException(422, "未知坐席操作")
        elif op == "handoff":
            if owner != "bot" or phase == "resolved":
                raise HTTPException(409, "请查看当前接手状态")
            owner, phase, text = "queue", "open", "该事项已进入模拟人工队列，等待领取。"
        elif op == "reopen" and phase == "resolved":
            phase = "open"
            owner = "bot" if owner == "bot" else "queue"
            text = "该事项已重新打开。"
        elif op == "resolve" and owner == "bot" and phase != "resolved":
            phase, text = "resolved", "该事项已办结。"
        else:
            raise HTTPException(409, "当前状态无法执行该操作")
        if (
            case.kind == "refund"
            and op in ("resolve", "handoff")
            and (case.state.get("refund_preview") or case.state.get("refund_choices"))
        ):
            from .refunds import invalidate

            invalidate(cur, str(case.id))
            case.withdraw_refund()
        case.transition(owner, phase, op)
        store.persist(cur, case)
        if case.state.get("parcel_care") and op in ("handoff","resolve","claim","reopen"):
            stage = "已办结" if op=="resolve" else "人工接手" if owner!="bot" else "待反馈"
            cur.execute("UPDATE care_commitment SET stage=%s,result=%s WHERE case_id=%s",(stage,text,case.id))
        if op == "handoff":
            ref = tickets.handoff_case(cur, case, "买家主动转人工")
            text = tickets.receipt_text(tickets.lookup(cur, dict(actor), ref))
        elif ticket:
            if op == "reassign":
                tickets.event(cur, case, "reassign_reason", actor_id, assignment_note)
            if op == "claim":
                cur.execute(
                    "UPDATE service_ticket SET claimed_at=COALESCE(claimed_at,now()) WHERE case_id=%s",
                    (case.id,),
                )
            if op == "reopen":
                tickets.reopen(cur, case)
            else:
                tickets.event(cur, case, op, actor_id, text)
        if op in ("note", "correct"):
            cur.execute(
                "INSERT INTO case_private_note VALUES (%s,%s,%s,%s)",
                (case.id, actor_id, case.revision, text),
            )
            seq = None
        else:
            seq = publish(
                cur,
                cid,
                {
                    "role": role,
                    **({"ticket_ref": ref} if op == "handoff" else {"ticket_ref": ticket["ref"]} if ticket else {}),
                    "text": text,
                    "case_id": str(case.id),
                    "kind": case.kind,
                    "version": case.revision,
                },
            )
        result = {
            "case_id": str(case.id),
            "version": case.revision,
            "owner": owner,
            "phase": phase,
            "seq": seq,
        }
        if op == "handoff" or ticket:
            result["ticket_ref"] = ref if op == "handoff" else ticket["ref"]
        return remember(cur, case.id, actor_id, key, body, result)
