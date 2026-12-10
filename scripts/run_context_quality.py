"""Run the preregistered paired buyer sessions using actual model calls in isolated databases."""

import argparse
import hashlib
import json
import os
from contextlib import nullcontext
from pathlib import Path
from time import monotonic
from unittest.mock import patch
from urllib.request import build_opener
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from compare_refund_context import (
    ROOT,
    api,
    check_m1,
    customer_agent,
    snapshot,
    turn,
    world,
)

STUDY = ROOT / "research" / "context-quality"
GUIDANCE = next(
    line[2:]
    for line in (STUDY / "PROTOCOL.md").read_text("utf8").splitlines()
    if line.startswith("> ")
)
CASES = json.loads((STUDY / "pilot-cases.json").read_text("utf8"))


def save(path, row):
    path.write_text(
        json.dumps(row, ensure_ascii=False, indent=2, default=str) + "\n", "utf8"
    )


def state(db, buyer, cid, shop):
    ledger = snapshot(db, buyer, cid)
    orders = db.execute(
        "SELECT order_ref,line FROM order_line WHERE merchant=%s AND buyer=%s ORDER BY order_ref,line",
        (shop, buyer),
    ).fetchall()
    return {key: ledger[key] for key in ("operations", "previews", "tickets")} | {
        "order_lines": orders
    }


def compact_apparel_browse(original):
    def query(cur, conv, args):
        result = original(cur, conv, args)
        if conv["merchant"] == "apparel" and args.get("sku") is None:
            return customer_agent.catalog_index(result)
        return result

    return query


def exercise(case, arm, dsn, path):
    name, shop, messages = case
    rec = {
        "goal": name,
        "arm": arm,
        "run_id": str(uuid4()),
        "turns": [],
        "attempts": [],
        "status": "started",
    }
    save(path, rec)
    prompt = customer_agent.SYSTEM + ("\n" + GUIDANCE if arm == "B" else "")
    rec["prompt_sha256"] = hashlib.sha256(prompt.encode()).hexdigest()
    with (
        patch.object(customer_agent, "SYSTEM", prompt),
        (
            patch.object(
                customer_agent,
                "browse_catalog",
                compact_apparel_browse(customer_agent.browse_catalog),
            )
            if arm == "C"
            else nullcontext()
        ),
        api(dsn, "full"),
        psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as db,
    ):
        if name == "mixed":
            token, buyer, _ = world(db, "R", 0)
            client = build_opener()
            client.addheaders = [("Cookie", "demo_session=" + token)]
        else:
            buyer = "buyer-a"
            client = check_m1.buyer(shop, buyer)
        if name == "stock":
            for sku, qty in (("regular", 0), ("collab", 3)):
                changed = db.execute(
                    "UPDATE sale_stock SET available=%s WHERE merchant=%s AND sku=%s AND option='M'",
                    (qty, shop, sku),
                ).rowcount
                assert changed == 1
        cid = check_m1.request(
            client, "/v1/conversations", {"client_event_id": str(uuid4())}, 201
        )["conversation_id"]
        rec["cid"] = cid
        rec["before"] = state(db, buyer, cid, shop)
        start = monotonic()
        try:
            for question in messages:
                row = turn(db, client, cid, question)
                # Keep tool results and the public reply. Internal model deliberations are never needed by the grader.
                latest = db.execute(
                    "SELECT work FROM turn WHERE conversation_id=%s ORDER BY input_seq DESC LIMIT 1",
                    (cid,),
                ).fetchone()["work"]
                sequence = [
                    [call["function"]["name"] for call in m["tool_calls"]]
                    for m in latest.get("messages", [])
                    if m.get("tool_calls")
                ]
                rec["turns"].append(
                    {
                        "buyer": question,
                        "answer": row["reply"]["text"],
                        "facts": row["tools"],
                        "reply_request_id": row["reply"]["model_request_id"],
                        "tool_batches": sequence,
                        "seconds": row["seconds"],
                        "ledger": state(db, buyer, cid, shop),
                    }
                )
                save(path, rec)
            rec["status"] = "completed"
        finally:
            rec["seconds"] = round(monotonic() - start, 2)
            rec["after"] = state(db, buyer, cid, shop)
            rec["attempts"] = db.execute(
                """SELECT t.input_seq,m.request_id,m.model,m.outcome,m.usage
                FROM turn_model_observation m JOIN turn t ON t.id=m.turn_id
                WHERE t.conversation_id=%s ORDER BY t.input_seq,m.started_at""",
                (cid,),
            ).fetchall()
            save(path, rec)
    if rec["before"] != rec["after"] or any(
        r["ledger"] != rec["before"] for r in rec["turns"]
    ):
        raise RuntimeError("Unexpected business write; stop paired experiment")
    print(
        name,
        arm,
        rec["status"],
        len(rec["attempts"]),
        round(rec["seconds"]),
        flush=True,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--candidate", choices=["B", "C"], default="B")
    args = parser.parse_args()
    args.out.mkdir(exist_ok=True, parents=True)
    admin = os.environ["MODULE2_TEST_ADMIN_DSN"]
    with psycopg.connect(admin, autocommit=True) as conn:
        for number, case in enumerate(CASES):
            order = ("A", args.candidate)
            if (number % 2 == 1) != (args.candidate == "C"):
                order = order[::-1]
            for arm in order:
                path = args.out / f"{case[0]}-{arm}.json"
                if path.exists():
                    prior = json.loads(path.read_text("utf8"))
                    if (
                        prior["status"] == "completed"
                        and prior["after"] == prior["before"]
                    ):
                        continue
                    raise RuntimeError(
                        f"Review incomplete or failed run before resuming: {path.name}"
                    )
                name = "context_qa_" + uuid4().hex
                conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
                try:
                    exercise(
                        case,
                        arm,
                        psycopg.conninfo.make_conninfo(admin, dbname=name),
                        path,
                    )
                finally:
                    conn.execute(
                        sql.SQL("DROP DATABASE {} WITH (FORCE)").format(
                            sql.Identifier(name)
                        )
                    )


if __name__ == "__main__":
    main()
