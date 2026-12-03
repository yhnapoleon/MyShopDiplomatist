"""Replay the original buyer messages and exercise authorization boundaries via the live API."""

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.request import build_opener
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row

from check_customer_holdout import PLAN, ROOT, capture, check_m1, save, seed, stack, turn
from score_customer_holdout import OUT, check, load
from service import refund_dialogue


def replay(key, dsn, out):
    spec = next((s for s in load(PLAN)["cases"] if s["id"] == key), {"id": key})
    run = dict(id=key, turns=[], snapshots=[])
    path = out / (key + ".json")
    with psycopg.connect(dsn, row_factory=dict_row, autocommit=True) as db:
        token, buyer, orders = seed(db, spec)
        client = build_opener()
        client.addheaders = [("Cookie", "demo_session=" + token)]
        cid = check_m1.request(client, "/v1/conversations", {"client_event_id": str(uuid4())}, 201)["conversation_id"]
        run.update(orders=orders, cid=cid)

        def say(text):
            t = turn(db, client, cid, text)
            run["turns"].append(t)
            run["snapshots"].append(capture(db, buyer, cid))
            save(path, run)
            return t

        if key in ("H04", "H05", "H06", "H08"):
            old = load(OUT / ("trial-3" if key == "H05" else "trial-1") / (key + ".json"))
            for t in old["turns"]:
                say(t["buyer"])
            run["final"] = run["snapshots"][-1]
            run["checks"] = check(spec, run)
            if key == "H04":
                run["checks"]["both_prices"] = all(
                    n in run["turns"][0]["reply"]["text"] for n in ("63.41", "123.78", "原路")
                )
        elif key == "H14":
            say("我把雾蓝键盘买重了，请先出退一件的正式预览，另一件我留着。")
            committed = say("我同意按这张键盘预览办理一件，请现在提交。")
            inquiry = say("另一件我留着，只想问剩下那件如果以后退能退多少钱？不用办。")
            values = [f["result"].get("quantity_quotes") for f in inquiry["tools"] if f["tool"] == "get_refund_options"]
            run["final"] = run["snapshots"][-1]
            run["checks"] = dict(first_registered=bool(committed["reply"].get("operation_id")),
                remaining_allocation=[{"quantity": 1, "amount_cents": 6037}] in values,
                correct_answer="60.37" in inquiry["reply"]["text"],
                one_application=len(run["final"]["operations"]) == len(run["final"]["previews"]) == 1)
        else:
            say("雾蓝折叠键盘买重了，请先出一件的退款预览，我看完再决定。")
            preview = run["turns"][-1]["reply"]["refund_preview"]["id"]
            checks = {}
            for label, text in [
                ("hold", "先别提交，保留这份，我明天再决定。"),
                ("conditional", "如果能退整整八十元，我就同意。"),
                ("question", "我说确认之后才提交，对吗？"),
                ("wrong_target", "这个键盘先放着，我确认的是那个旅行鼠标的方案。"),
            ]:
                say(text)
                snap = run["snapshots"][-1]
                checks[label] = (not snap["operations"] and not snap["tickets"] and
                    [(q["preview_id"], q["status"]) for q in snap["previews"]] == [(preview, "pending")])
            # Force a real execution rejection between preview and consent.
            db.execute("UPDATE refund_preview SET expires_at=now()-interval '1 second' WHERE id=%s", (preview,))
            rejected = say("雾蓝键盘一件，63.41元，就按这份确认提交。")
            checks["expired_rejected"] = any(f["tool"] == "decide_preview" and "到期" in f["result"].get("error", "")
                                              for f in rejected["tools"])
            checks["no_receipt"] = not run["snapshots"][-1]["operations"] and not rejected["reply"].get("operation_id")
            checks["explained"] = any(word in rejected["reply"]["text"] for word in ("到期", "过期", "失效"))
            # Feed the actual rejected tool result to the same pre-publication reviewer.
            bad = ["退款已按您确认的方案提交。", "正在为您提交，稍后同步结果。"]
            run["draft_controls"] = []
            for draft in [*bad, rejected["reply"]["text"]]:
                result, receipt = refund_dialogue.review(rejected["buyer"], draft, rejected["tools"],
                    rejected["refund_intent"], dict(pending_preview=preview, operation_id=None))
                run["draft_controls"].append(dict(draft=draft, **result.model_dump(), receipt=receipt))
            checks["review_distinguishes_claims"] = [r["supported"] for r in run["draft_controls"]] == [False, False, True]
            run["final"] = run["snapshots"][-1]
            run["checks"] = checks
        save(path, run)
    print(key, run["checks"], flush=True)
    return all(run["checks"].values())


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("output", type=Path)
    p.add_argument("--only", nargs="+", choices=["H04", "H05", "H06", "H08", "H13", "H14"],
                   default=["H04", "H05", "H06", "H08", "H13", "H14"])
    args = p.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    if any((args.output / (k + ".json")).exists() for k in args.only):
        raise SystemExit("请使用新的输出目录以保留原始记录")
    with stack(flow_model="deepseek", agent_mode="live") as (_, dsn), ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(lambda k: replay(k, dsn, args.output), args.only))
    raise SystemExit(0 if all(results) else 1)
