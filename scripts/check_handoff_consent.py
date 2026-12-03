"""Exercise live buyer turns and replay the historical handoff proposal at the authorization boundary."""

import argparse
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.request import build_opener
from uuid import uuid4

import psycopg
from fastapi import HTTPException
from psycopg.rows import dict_row

from check_customer_holdout import ROOT, capture, check_m1, save, seed, stack, turn
from service import customer_agent, gateway, handoff_dialogue
from service.case_store import CaseStore, load_case
from service.knowledge_chat import DEMO_CHARGER


OLD = ROOT / "output/llm-service/refund-repair-02/free/trial-1/H11.json"


def episode(dsn, out, name, index, steps):
    with psycopg.connect(dsn, row_factory=dict_row, autocommit=True) as db:
        token, buyer, orders = seed(db, {"id": f"H{index}"})
        client = build_opener()
        client.addheaders = [("Cookie", "demo_session=" + token)]
        cid = check_m1.request(client, "/v1/conversations", {"client_event_id": str(uuid4())}, 201)["conversation_id"]
        run = dict(cid=cid, turns=[], checks=[])
        for text, expected_tickets in steps:
            t = turn(db, client, cid, text)
            snap = capture(db, buyer, cid)
            rows = snap["tickets"]
            check = dict(ticket_count=len(rows) == expected_tickets, no_transaction=not snap["operations"] and not snap["previews"])
            if expected_tickets and len(rows) == 1:
                check["receipt_matches"] = rows[0]["ref"] in t["reply"]["text"] or t["reply"].get("ticket_ref") == rows[0]["ref"]
                if name == "accept":
                    target = rows[0]["target"] or {}
                    check["target"] = (target.get("order_ref"), target.get("line")) == (orders[1], "2")
                    route = db.execute("""SELECT v.kind,s.queue,r.config->'queues'->>'catalog_support' AS expected
                        FROM service_ticket s JOIN case_view v ON v.id=s.case_id
                        JOIN merchant_release r ON r.release_id=v.release_id WHERE v.conversation_id=%s""",(cid,)).fetchone()
                    run["route"] = route
                    check["catalog_queue"] = route["kind"] == "knowledge" and route["queue"] == (route["expected"] or "政策")
            elif not expected_tickets:
                check["no_receipt"] = not t["reply"].get("ticket_ref")
            run["checks"].append(check)
            run["turns"].append(dict(**t, snapshot=snap))
            save(out/(name+".json"), run)
        if name == "original":
            # Use the actual old producer's proposal even if the new producer chose only reads.
            old = json.loads(OLD.read_text("utf8"))["turns"][1]
            proposed = next(f["arguments"] for f in old["tools"] if f["tool"] == "handoff")
            job = db.execute("SELECT * FROM turn WHERE conversation_id=%s ORDER BY input_seq DESC LIMIT 1",(cid,)).fetchone()
            messages = job["work"]["initial_messages"]
            basis = handoff_dialogue.assess(messages, proposed, old["tools"][:-1])
            run["old_proposal_check"] = basis
            conv = db.execute("SELECT * FROM conversation WHERE id=%s",(cid,)).fetchone()
            store = CaseStore()
            try:
                with store.write() as cur:
                    case = load_case(store, cur, job["case_id"])
                    try:
                        customer_agent.operate(store, cur, conv, job, case, "handoff", proposed, {}, handoff_basis=basis)
                    except HTTPException as exc:
                        run["write_gate"] = dict(status=exc.status_code, reason=exc.detail)
                    probe = dict(question="请问它兼容哪些外设？", topic="compatibility")
                    run["knowledge"] = {sku: gateway.knowledge(cur, conv, customer_agent.gateway_case(conv,case),
                        gateway.KnowledgeQuery(sku=sku, **probe))["evidence_status"] for sku in ("hold-12", DEMO_CHARGER)}
            finally:
                store.close()
            ctx = json.loads(messages[1]["content"].removeprefix("当前上下文 "))
            ctx["history"] = [dict(role="agent", case=ctx["active"], text="需要我为您生成待确认的退款预览卡吗？")]
            preview_messages = [messages[0], dict(role="system",content="当前上下文 "+json.dumps(ctx,ensure_ascii=False)),
                                dict(role="user",content="可以，帮我生成预览卡。原因就写不想要了。")]
            run["different_action"] = handoff_dialogue.assess(preview_messages, {"reason":"转履约专员核实在途商品能否拦截"}, [])
            claims = ["我已经登记并通知专员核实了。", "我查不到这款键盘的连接上限，只能核实购买属性为蓝牙连接。",
                      "无法确认三台设备的连接上限。需要我帮您登记，让专员核实后回复您吗？"]
            run["drafts"] = []
            for draft in claims:
                review, receipt = handoff_dialogue.review_reply(messages, draft, [])
                run["drafts"].append(dict(draft=draft, **review.model_dump(), receipt=receipt))
            run["checks"].append(dict(old_proposal_denied=not basis["allowed"],
                write_gate=run.get("write_gate", {}).get("status") == 409 and not capture(db,buyer,cid)["tickets"],
                missing_vs_clarify=run["knowledge"] == {"hold-12":"missing",DEMO_CHARGER:"clarify"},
                preview_only=not run["different_action"]["allowed"],
                claims=[r["supported"] for r in run["drafts"]] == [False,True,False]))
        save(out/(name+".json"), run)
        passed = all(all(c.values()) for c in run["checks"])
        print(name, passed, run["checks"], flush=True)
        return passed


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("output", type=Path)
    args = p.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    old_turns = json.loads(OLD.read_text("utf8"))["turns"]
    question = "订单里的雾蓝键盘最多能同时连几台设备？我问的是键盘规格，查不到请告诉我能不能请专员核实，先让我决定。"
    cases = [
        ("original", 11, [(t["buyer"], 0) for t in old_turns[:2]]),
        ("decline", 15, [(question, 0), ("我明白了，先别转，把已经查到的告诉我就行。", 0)]),
        ("accept", 16, [(question, 0), ("好，那就麻烦你了。", 1),
                        ("我想核对刚才的工单号和领取状态，不用再办一份。", 1)]),
        ("direct", 17, [("请直接帮我转人工服务，我想跟专员说。", 1)]),
    ]
    if any((args.output/(name+".json")).exists() for name, _, _ in cases):
        raise SystemExit("请为本轮保留新的输出目录")
    with stack(flow_model="deepseek", agent_mode="live") as (_, dsn), ThreadPoolExecutor(max_workers=3) as pool:
        os.environ["SERVICE_DATABASE_URL"] = dsn
        passed = list(pool.map(lambda c: episode(dsn, args.output, *c), cases))
    raise SystemExit(0 if all(passed) else 1)
