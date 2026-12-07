"""Buyer-authorized parcel follow-up. Every recheck reads the original carrier record."""

import re

from fastapi import HTTPException

from . import merchant_releases, tickets
from .advisor_catalog import check
from .case_store import ServiceCase, load_case
from .case_routing import REPLACEMENT_MENTION
from .parcel_advisor import followup

COMPLAINT = re.compile(
    r"投诉|催.{0,6}(?:次|没人|不回|没用)|没人(?:管|处理|回复)|一直没(?:动|消息|人回)|只跟进|帮我盯|帮我跟进"
)
HUMAN = re.compile(
    r"人工|真人|主管|专员接手|赔偿|赔付|假货|空包|签收.{0,8}(?:没收到|未收到|没拿到)"
)
ORDER = re.compile(r"(?<![A-Z0-9])(?:A|E)-\d+", re.I)
FREIGHT = "申请退回本单运费"
ACCEPT, CANCEL, DONE, AGAIN, TRANSFER = (
    "同意半小时后复查",
    "撤销复查",
    "问题已解决",
    "仍需跟进",
    "请人工接手",
)
ACTIVE = ("待确认", "跟进中", "待反馈")


def packages(cur, conv, order):
    cur.execute(
        """SELECT DISTINCT p.package,p.status,p.scanned_at FROM shipment_component x JOIN parcel p
        USING(merchant,package) WHERE x.merchant=%s AND x.buyer=%s AND x.order_ref=%s ORDER BY p.package""",
        (conv["merchant"], conv["buyer"], order),
    )
    return cur.fetchall()


def stamp(pack):
    return pack["status"] + " · " + pack["scanned_at"]


def decision(row, fact, result, packs):
    buttons = {
        "待确认": [ACCEPT, CANCEL, TRANSFER],
        "跟进中": [CANCEL, TRANSFER],
        "待反馈": [DONE, AGAIN, TRANSFER],
    }.get(row["stage"], [])
    card = dict(
        title="包裹跟进 · " + row["stage"],
        actions=buttons,
        checks=[
            check(
                "负责事项",
                "CS-F1",
                "按本人订单和包裹关联原履约待办，保留双方记录。",
                f"{row['order_ref']} / {row['parcel']} / F-{row['followup_id']}",
                fact,
            ),
            check(
                "下次更新",
                "CS-F2",
                "买家同意后半小时复查承运商扫描。逾时无进展交履约专员。",
                row["stage"],
                result,
            ),
        ],
    )

    from .scope_trace import observed, trace
    objects=[observed(p["package"],p["package"]+" · "+p["status"],"parcel") for p in packs]
    return trace(card,context=row["order_ref"],unit="parcel",objects=objects,selected=[row["parcel"]],
                 phase=row["stage"],conclusion=result,receipts=[dict(label="原跟进单",value=f"F-{row['followup_id']}")])


def dispatch(store, cur, conv, actor, key, command, rows):
    from .turns import publish, record_turn

    text = (command.get("text") or "").strip()
    if command.get("action") or actor["buyer"].startswith("guest:") or not text:
        return
    previous = next(
        (
            r
            for r in rows
            if r["id"] == str(command.get("case_id") or conv["active_case_id"])
        ),
        None,
    )
    prior = previous and previous["state"].get("parcel_care")
    if command.get("case_id") and not previous:
        raise HTTPException(404, "事项不可用")
    if previous and previous["owner"] != "bot" and (command.get("case_id") or prior):
        return
    if not prior and (re.search("态度|辱骂|质量|欺骗|骚扰|虚假宣传", text) or REPLACEMENT_MENTION.search(text)):
        return
    if not prior and (
        not COMPLAINT.search(text) or HUMAN.search(text) or tickets.DISPUTE.search(text)
    ):
        return
    order = next(
        (
            m.upper()
            for m in ORDER.findall(text)
            if m.upper().startswith("A-") or len(m) > 5
        ),
        None,
    )
    if prior and order and prior.get("order") and prior["order"] != order:
        prior = None
        if not COMPLAINT.search(text):
            return
    control = text in (ACCEPT, CANCEL, DONE, AGAIN, TRANSFER, FREIGHT)
    human = bool(HUMAN.search(text) or tickets.DISPUTE.search(text))
    if prior and not (
        control
        or human
        or COMPLAINT.search(text)
        or prior.get("selecting")
        or "复查" in text
    ):
        return
    order = order or (prior or {}).get("order")
    if not order and previous:
        order = (
            previous["state"].get("advisor") or previous["state"].get("query") or {}
        ).get("order") or previous["state"].get("query", {}).get("order_ref")
    if not order:
        cur.execute(
            "SELECT order_ref FROM store_visit WHERE conversation_id=%s", (conv["id"],)
        )
        visit = cur.fetchone()
        order = visit and visit["order_ref"]
    packs = packages(cur, conv, order) if order else []
    specified = re.findall(r"(?<![A-Z0-9])(?:P|E)-\d+", text.upper())
    explicit = [v for v in specified if v != order]
    pack = next((p for p in packs if p["package"] in explicit), None) if len(set(explicit)) == 1 else None
    if not explicit:
        if prior and prior.get("parcel"):
            pack = next((p for p in packs if p["package"] == prior["parcel"]), None)
        elif len(packs) == 1:
            pack = packs[0]
        elif "未到" in text:
            pending = [p for p in packs if "签收" not in p["status"]]
            pack = pending[0] if len(pending) == 1 else None
    if order and not packs and not prior:
        return  # Unshipped or disputed claims use the existing order/service workflow.
    case = (
        load_case(store, cur, previous["id"])
        if prior
        else ServiceCase(
            str(conv["id"]),
            "complaint",
            "跟进包裹履约",
            merchant_releases.current(cur, conv["merchant"])["release_id"],
            {},
            conv["seq"] + 1,
            0,
        )
    )
    if (
        command.get("expected_version") is not None
        and command["expected_version"] != case.revision
    ):
        raise HTTPException(409, "事项已更新，请查看最新处理记录。")
    cur.execute(
        "SELECT enabled FROM merchant_tool_permission WHERE merchant=%s AND tool='get_shipment'",
        (conv["merchant"],),
    )
    permission = cur.fetchone()
    if not human and not control and (not permission or not permission["enabled"]):
        raise HTTPException(403, "店铺已暂停物流查询，可联系人工客服。")
    seq = publish(cur, conv["id"], dict(role="buyer", text=text, case_id=str(case.id)))
    state = dict(case.state)
    care = dict(order=order, selecting=not bool(pack), parcel=pack and pack["package"])
    state["parcel_care"] = care
    notice = {}
    question = None
    close = False
    if not pack:
        question = "要跟进哪一个包裹？" + (
            " ".join(p["package"] + " " + p["status"] for p in packs)
            or "请提供本人订单号。"
        )
        from .scope_trace import unresolved_parcel
        notice["decision"]=unresolved_parcel(order,packs,question)
        answer = question
    else:
        parcel = pack["package"]
        state["complaint_target"] = dict(order_ref=order, package=parcel)
        state["carrier_evidence"] = dict(
            package=parcel, status=pack["status"], scanned_at=pack["scanned_at"]
        )
        cur.execute(
            "SELECT 1 FROM parcel WHERE merchant=%s AND package=%s FOR UPDATE",
            (conv["merchant"], parcel),
        )
        cur.execute("SELECT * FROM care_commitment WHERE case_id=%s", (case.id,))
        row = cur.fetchone()
        if not row:
            cur.execute(
                """SELECT k.* FROM care_commitment k JOIN case_view v ON v.id=k.case_id WHERE k.merchant=%s AND k.buyer=%s AND k.order_ref=%s AND k.parcel=%s
                AND v.phase<>'resolved' AND k.stage IN ('待确认','跟进中','待反馈','人工接手')""",
                (conv["merchant"], conv["buyer"], order, parcel),
            )
            existing = cur.fetchone()
            if existing:
                answer = f"这件包裹已有跟进单 F-{existing['followup_id']}。请回到原事项查看和补充。"
                notice["decision"] = dict(
                    title="已有跟进事项", conversation=str(existing["conversation_id"])
                )
                close = True
            else:
                cur.execute(
                    """SELECT id FROM service_followup WHERE merchant=%s AND buyer=%s AND order_ref=%s
                    AND parcel=%s ORDER BY (kind='物流异常') DESC,id DESC LIMIT 1""",
                    (conv["merchant"], conv["buyer"], order, parcel),
                )
                job = cur.fetchone() or followup(
                    cur, conv, order, parcel, "履约跟进", text
                )
                cur.execute(
                    """UPDATE service_followup SET detail=concat_ws(chr(10),NULLIF(detail,%s::text),%s::text),status='待处理'
                    WHERE id=%s""",
                    (text, "买家陈述：" + text, job["id"]),
                )
                store.persist(cur, case, focus_seq=seq)
                cur.execute(
                    """INSERT INTO care_commitment(case_id,conversation_id,merchant,buyer,order_ref,parcel,
                    followup_id,baseline,stage) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,'待确认') RETURNING *""",
                    (
                        case.id,
                        conv["id"],
                        conv["merchant"],
                        conv["buyer"],
                        order,
                        parcel,
                        job["id"],
                        stamp(pack),
                    ),
                )
                row = cur.fetchone()
        if row:
            stage = row["stage"]
            result = row["result"] or "可委托客服在半小时后再次核对并回告。"
            if human:
                stage, result = (
                    "人工接手",
                    "已转入人工队列，专员将查看本事项及承运商记录。",
                )
            elif text == ACCEPT and stage == "待确认":
                cur.execute(
                    """UPDATE care_commitment SET due_at=now()+interval '30 minutes',baseline=%s
                    WHERE case_id=%s RETURNING to_char(due_at AT TIME ZONE 'Asia/Shanghai','MM-DD HH24:MI') AS due""",
                    (stamp(pack), case.id),
                )
                stage, result = (
                    "跟进中",
                    "已预约 "
                    + cur.fetchone()["due"]
                    + "（北京时间）复查，即使没有新扫描也会在这里回告。",
                )
            elif text == CANCEL and stage in ACTIVE:
                stage, result, close = "已撤销", "已撤销这次委托。", True
            elif text == DONE and stage == "待反馈":
                stage, result, close = "已办结", "买家已确认问题解决。", True
            elif text == AGAIN and stage == "待反馈":
                stage, result = (
                    "人工接手",
                    "买家确认仍需处理，已附上上次复查和本次反馈。",
                )
            elif control and not (text == FREIGHT and stage in ACTIVE):
                raise HTTPException(409, "此操作已失效，请查看最新记录。")
            cur.execute(
                "UPDATE care_commitment SET stage=%s,result=%s WHERE case_id=%s RETURNING *",
                (stage, result, case.id),
            )
            row = cur.fetchone()
            answer = f"{parcel} 最近记录为{stamp(pack)}。{result}"
            notice["decision"] = decision(row, stamp(pack), result, packs)
            if not human:
                from .freight import evaluate

                remedy = evaluate(cur, conv, case, pack, order, request=text == FREIGHT)
                if remedy:
                    notice["decision"]["checks"].append(remedy["check"])
                    graph=notice["decision"]["trace"]
                    from .scope_trace import trace
                    trace(notice["decision"],context=order,unit="parcel",objects=graph["objects"],selected=[parcel],
                          phase=row["stage"],conclusion=result,receipts=graph["receipts"])
                    if remedy["available"] and stage in ACTIVE:
                        notice["decision"]["actions"].append(FREIGHT)
                    if remedy["receipt"]:
                        answer += " " + remedy["receipt"]

    case.accept(state, seq)
    case.answer(state, question, seq)
    escalate = (pack and row and row["stage"] == "人工接手") or (human and not pack)
    if escalate:
        case.transition("queue", "open", "买家要求进一步核实")
    elif close:
        case.transition("bot", "resolved", "买家跟进结束")
    store.persist(cur, case, focus_seq=seq)
    if escalate:
        ref = tickets.handoff_case(
            cur,
            case,
            "履约投诉转交",
            seq=seq,
            extra={"followup_id": row["followup_id"]} if pack else {},
        )
        notice["ticket_ref"] = ref
        answer += " 工单 " + ref + "。"
    cur.execute(
        "UPDATE conversation SET active_case_id=%s,focus='complaint' WHERE id=%s",
        (case.id, conv["id"]),
    )
    publish(
        cur,
        conv["id"],
        dict(
            notice,
            role="agent",
            case_id=str(case.id),
            kind="complaint",
            version=case.revision,
            text=answer,
        ),
    )
    return record_turn(cur, conv, key, command, seq, case)


def run_due(store):
    from .turns import publish

    with store.write() as cur:
        cur.execute("""SELECT case_id,conversation_id FROM care_commitment WHERE stage='跟进中' AND due_at<=now()
                    ORDER BY due_at LIMIT 50""")
        due = cur.fetchall()
    for item in due:
        with store.write() as cur:
            cur.execute(
                "SELECT * FROM conversation WHERE id=%s FOR UPDATE",
                (item["conversation_id"],),
            )
            conv = cur.fetchone()
            cur.execute(
                "SELECT * FROM care_commitment WHERE case_id=%s AND stage='跟进中' AND due_at<=now() FOR UPDATE",
                (item["case_id"],),
            )
            row = cur.fetchone()
            if not row:
                continue
            case = load_case(store, cur, row["case_id"])
            if case.owner != "bot" or case.phase == "resolved":
                cur.execute(
                    "UPDATE care_commitment SET stage=%s WHERE case_id=%s",
                    ("已办结" if case.phase == "resolved" else "人工接手", case.id),
                )
                continue
            cur.execute(
                "SELECT enabled FROM merchant_tool_permission WHERE merchant=%s AND tool='get_shipment'",
                (conv["merchant"],),
            )
            permission = cur.fetchone()
            pack = next(
                (
                    p
                    for p in (
                        packages(cur, conv, row["order_ref"])
                        if permission and permission["enabled"]
                        else []
                    )
                    if p["package"] == row["parcel"]
                ),
                None,
            )
            fact = stamp(pack) if pack else "承运商记录暂不可用"
            progressed = pack and fact != row["baseline"]
            cur.execute(
                "SELECT reply FROM service_followup WHERE id=%s FOR UPDATE",
                (row["followup_id"],),
            )
            reply = cur.fetchone()["reply"]
            result = (
                "已有新扫描，请确认包裹问题是否解决。"
                if progressed
                else "未取得新扫描，已升级原跟进单并转履约专员。"
            )
            if reply:
                result += " 店铺上次答复：" + reply
            if not progressed:
                cur.execute(
                    "UPDATE service_followup SET status='待处理',detail=%s WHERE id=%s",
                    (result, row["followup_id"]),
                )
                case.transition("queue", "open", "到期复查无进展")
            else:
                case.answer(case.state, "这次问题解决了吗？", conv["seq"] + 1)
            store.persist(cur, case)
            stage = "待反馈" if progressed else "人工接手"
            cur.execute(
                "UPDATE care_commitment SET stage=%s,result=%s,checked_at=now() WHERE case_id=%s RETURNING *",
                (stage, result, case.id),
            )
            record = cur.fetchone()
            out = dict(
                role="notice",
                kind="complaint",
                case_id=str(case.id),
                version=case.revision,
                decision=decision(record, fact, result, [dict(package=row["parcel"],status=fact)]),
            )
            if not progressed:
                out["ticket_ref"] = tickets.handoff_case(
                    cur,
                    case,
                    "到期复查仍无进展",
                    extra={"followup_id": row["followup_id"], "latest_scan": fact},
                )
                result += " 工单 " + out["ticket_ref"] + "。"
            publish(
                cur,
                conv["id"],
                dict(out, text=row["parcel"] + " 复查结果：" + fact + "。" + result),
            )
