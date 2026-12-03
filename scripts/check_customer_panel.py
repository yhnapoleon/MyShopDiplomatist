"""80 scoped buyer episodes. Five task families per category, four distinct order worlds per family."""

from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4
from urllib.request import build_opener
import json
import sys
import time
import psycopg
from psycopg.rows import dict_row
from check_customer_live import ROOT, turn, check_m1
from service import customer_model
from check_module2 import stack

from customer_panel_cases import scenario
from score_customer_panel import grade


def world(db, group, index):
    account = group + "-" + str(index)
    token = uuid4().hex
    spec = scenario(group, index)
    shop = "apparel"
    order, cents, pk = spec["order"], spec["cents"], spec["package"]
    db.execute(
        "INSERT INTO demo_session(token,merchant,buyer,expires_at) VALUES (%s,%s,%s,now()+interval '2 hours')",
        (token, shop, account),
    )
    db.execute(
        "INSERT INTO parcel VALUES (%s,%s,%s,to_char(current_date,'YYYY-MM-DD')||' 09:10')",
        (shop, pk, "派送中 · 江南站"),
    )
    for n, label, color, variant, price, status, parcel in [
        ("1", "白色常规针织上衣", "白色", "regular-M", cents, "unshipped", None),
        ("2", "蓝色联名针织上衣", "蓝色", "collab-L", cents + 701, "shipped", pk),
    ]:
        db.execute(
            """INSERT INTO order_line(merchant,buyer,order_ref,line,label,color,placed_at,variant,package)
                   VALUES(%s,%s,%s,%s,%s,%s,now()-interval '1 day',%s,%s)""",
            (shop, account, order, n, label, color, variant, parcel),
        )
        db.execute(
            "INSERT INTO refund_line_terms(merchant,buyer,order_ref,line,purchased_quantity,unit_cents,currency,fulfillment,payment_summary) VALUES(%s,%s,%s,%s,1,ARRAY[%s],'CNY',%s,'模拟钱包')",
            (shop, account, order, n, price, status),
        )
    db.execute(
        """INSERT INTO shipment_component(merchant,buyer,order_ref,line,package,quantity) VALUES(%s,%s,%s,'2',%s,1) ON CONFLICT DO NOTHING""",
        (shop, account, order, pk),
    )
    return token, account, spec["goal"]


def legacy_turn(db, client, cid, text):
    start = time.monotonic()
    receipt = check_m1.request(
        client,
        f"/v1/conversations/{cid}/messages",
        dict(text=text, client_event_id=str(uuid4())),
        202,
        timeout=160,
    )
    rows = db.execute(
        "SELECT payload FROM conversation_event WHERE conversation_id=%s AND seq>%s ORDER BY seq",
        (cid, receipt["input_seq"]),
    ).fetchall()
    reply = next(
        (
            r["payload"]
            for r in reversed(rows)
            if r["payload"].get("role") in ("notice", "agent")
        ),
        {"text": ""},
    )
    facts = db.execute(
        "SELECT tool,proposed AS arguments,result FROM gateway_call WHERE turn_id=%s AND outcome='succeeded'",
        (receipt["turn_id"],),
    ).fetchall()
    # The legacy engine can read its domain tables directly and publish evidence in a decision or card.
    if (
        reply.get("evidence")
        or reply.get("decision")
        or reply.get("ticket_ref")
        or reply.get("refund_preview")
    ):
        facts.append(
            dict(
                tool="legacy_evidence",
                result={
                    "evidence": reply.get("evidence"),
                    "decision": reply.get("decision"),
                },
            )
        )
    return dict(
        buyer=text,
        reply=reply,
        tools=facts,
        model_calls=[],
        seconds=round(time.monotonic() - start, 2),
    )


def run(spec, dsn, out, mode="live"):
    group, index = spec
    name = group + f"{index + 1:02d}"
    result = dict(id=name, group=group, turns=[], buyer_model=[], passed=False)
    path = out / (name + ".json")
    try:
        with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as db:
            token, account, goal = world(db, group, index)
            result["goal"] = goal
            client = build_opener()
            client.addheaders = [("Cookie", "demo_session=" + token)]
            cid = check_m1.request(
                client, "/v1/conversations", dict(client_event_id=str(uuid4())), 201
            )["conversation_id"]
            result["cid"] = cid
            history = [
                dict(
                    role="system",
                    content="你是店铺买家。用一句自然的话表达目标；客服已解决则只回复 DONE。除非目标说明，不知道单号或包裹号。"
                    + goal,
                )
            ]
            pending_decision = False
            result["stop_reason"] = "turn_limit"
            for i in range(5):
                msg, receipt = customer_model.complete(history, temperature=0.5)
                result["buyer_model"].append(receipt)
                buyer = msg["content"].strip()
                if buyer.rstrip("。!！.") == "DONE":
                    if pending_decision:
                        history.append(
                            dict(
                                role="user",
                                content="页面仍停留在待确认。请根据你已作出的个人决定发消息，完成后再结束会话。",
                            )
                        )
                        continue
                    result["stop_reason"] = "buyer_done"
                    break
                pending_decision = False
                t = (turn if mode == "live" else legacy_turn)(db, client, cid, buyer)
                if group == "R":
                    t["ledger_operations"] = [
                        r["id"]
                        for r in db.execute(
                            "SELECT id::text FROM refund_operation WHERE buyer=%s ORDER BY id",
                            (account,),
                        ).fetchall()
                    ]
                result["turns"].append(t)
                history += [
                    dict(role="assistant", content=buyer),
                    dict(role="user", content=t["reply"]["text"]),
                ]
                if (
                    t["reply"].get("refund_preview")
                    and group == "R"
                    and index // 4 in (1, 2)
                ):
                    pending_decision = True
                    history.append(
                        dict(
                            role="system",
                            content=(
                                "已看到实际确认卡。你决定确认，单独回答确认办理。收回执后结束。"
                                if index // 4 == 1
                                else "你现在改变主意，要求撤销这份预览，保留商品，买家的目标变为确认撤回。"
                            ),
                        )
                    )
                elif group == "C" and t["reply"].get("ticket_ref"):
                    result["stop_reason"] = "ticket_receipt"
                    break
                elif group == "R" and t["reply"].get("operation_id"):
                    result["stop_reason"] = "operation_receipt"
                    break
            ops = db.execute(
                "SELECT id::text AS operation_id, preview_id::text, order_ref,line,quantity,amount_cents FROM refund_operation WHERE buyer=%s",
                (account,),
            ).fetchall()
            quotes = db.execute(
                "SELECT id::text AS preview_id,status FROM refund_preview WHERE buyer=%s",
                (account,),
            ).fetchall()
            tickets = db.execute(
                "SELECT ref,queue,evidence FROM service_ticket t JOIN case_view c ON c.id=t.case_id WHERE c.conversation_id=%s",
                (cid,),
            ).fetchall()
            result.update(operations=ops, tickets=tickets, previews=quotes)
            result.update(grade(result))
    except Exception as exc:
        result["error"] = repr(exc)
        result.update(grade(result))
    path.write_text(
        json.dumps(result, ensure_ascii=False, indent=2, default=str), encoding="utf8"
    )
    print(name, result["passed"], result.get("error", "")[:100], flush=True)
    return result["passed"]


if __name__ == "__main__":
    mode = "legacy" if "--legacy" in sys.argv else "live"
    out = (
        ROOT
        / "output"
        / "llm-service"
        / ("panel-" + ("legacy-" if mode == "legacy" else "") + str(uuid4()))
    )
    out.mkdir(parents=True)
    selected = [a for a in sys.argv[1:] if a != "--legacy"] or ["P", "O", "R", "C"]
    specs = [(g, i) for i in range(20) for g in selected]
    with (
        stack(
            flow_model="off" if mode == "legacy" else "deepseek", agent_mode=mode
        ) as (_, dsn),
        ThreadPoolExecutor(max_workers=6) as pool,
    ):
        scores = list(pool.map(lambda spec: run(spec, dsn, out, mode), specs))
    print(out, sum(scores), len(scores))
