"""Exercise the deployed buyer API and retain original model receipts and business postconditions."""

import argparse
import json
import sys
import time
from uuid import uuid4
import psycopg
from psycopg.rows import dict_row
import check_m1
from check_module2 import ROOT, stack

sys.path.insert(0, str(ROOT))


def conversation():
    client = check_m1.buyer("apparel", "buyer-a")
    conv = check_m1.request(
        client, "/v1/conversations", {"client_event_id": str(uuid4())}, 201
    )
    return client, conv["conversation_id"]


def turn(db, client, cid, text):
    start = time.monotonic()
    result = check_m1.request(
        client,
        f"/v1/conversations/{cid}/messages",
        dict(text=text, client_event_id=str(uuid4())),
        202,
        timeout=240,
    )
    q = db.execute(
        "SELECT status,work FROM turn WHERE id=%s", (result["turn_id"],)
    ).fetchone()
    deadline = time.monotonic() + 120
    while q["status"] in ("pending", "running") and time.monotonic() < deadline:
        time.sleep(1)
        q = db.execute("SELECT status,work FROM turn WHERE id=%s", (result["turn_id"],)).fetchone()
    if q["status"] != "completed":
        raise RuntimeError(f"turn {result['turn_id']} ended as {q['status']}")
    events = db.execute(
        "SELECT payload FROM conversation_event WHERE conversation_id=%s AND seq>%s ORDER BY seq",
        (cid, result["input_seq"]),
    ).fetchall()
    reply = next(
        r["payload"] for r in events if r["payload"].get("author") == "customer_llm"
    )
    w = q["work"]
    assert (
        reply["model_request_id"] == w["model_calls"][-1]["request_id"]
        and w["answer"] == reply["text"]
    )
    return dict(
        buyer=text,
        reply=reply,
        tools=w.get("facts", []),
        model_calls=w["model_calls"],
        refund_intent=w.get("preview_intent"),
        refund_checks=w.get("refund_checks", []),
        handoff_checks=w.get("handoff_checks", []),
        handoff_reply_checks=w.get("handoff_reply_checks", []),
        seconds=round(time.monotonic() - start, 2),
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--smoke", action="store_true")
    parser.parse_args()
    output = ROOT / "output" / "llm-service"
    output.mkdir(parents=True, exist_ok=True)
    runs = []
    with (
        stack(flow_model="deepseek", agent_mode="live") as (_, dsn),
        psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as db,
    ):
        client, cid = conversation()
        result = turn(
            db, client, cid, "两件上衣都按 M 码比，哪件袖子短一点？想知道各多少厘米。"
        )
        runs.append(result)
        print(result["reply"]["text"], flush=True)
        (output / ("smoke-" + str(uuid4()) + ".json")).write_text(
            json.dumps(runs, ensure_ascii=False, indent=2), encoding="utf8"
        )
        assert "58" in result["reply"]["text"] and "60" in result["reply"]["text"]
        assert any(f["tool"] == "search_knowledge" for f in result["tools"])
        print("PASS live buyer API, model-selected evidence and generated answer")


if __name__ == "__main__":
    main()
