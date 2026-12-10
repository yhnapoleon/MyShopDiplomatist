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


def as_table(rows):
    if not rows or not all(
        isinstance(row, dict) and row.keys() == rows[0].keys() for row in rows
    ):
        return rows
    columns = list(rows[0])
    return {"columns": columns, "rows": [[row[k] for k in columns] for row in rows]}


def expand(table):
    if isinstance(table, list):
        return table
    return [
        dict(zip(table["columns"], values, strict=True)) for values in table["rows"]
    ]


def full_catalog_table(messages, exposures):
    calls = {}
    for m in messages:
        for call in m.get("tool_calls", []):
            fn = call["function"]
            if (
                fn["name"] == "browse_catalog"
                and json.loads(fn["arguments"] or "{}").get("sku") is None
            ):
                calls[call["id"]] = True
    projected = []
    for m in messages:
        if m.get("role") != "tool" or m.get("tool_call_id") not in calls:
            projected.append(m)
            continue
        original = json.loads(m["content"])
        products = original.get("products") or []
        if not products or not all("variants" in row for row in products):
            projected.append(m)
            continue
        encoded = {
            **original,
            "products": as_table(
                [{**row, "variants": as_table(row["variants"])} for row in products]
            ),
        }
        wire = customer_agent.as_json(encoded)
        decoded = json.loads(wire)
        decoded["products"] = [
            {**row, "variants": expand(row["variants"])}
            for row in expand(decoded["products"])
        ]
        if decoded != original:
            raise ValueError("Catalog fields or order changed")
        exposures.append(
            {
                "tool_call_id": m["tool_call_id"],
                "original_chars": len(m["content"]),
                "sent_chars": len(wire),
                "sent_sha256": hashlib.sha256(wire.encode()).hexdigest(),
            }
        )
        projected.append({**m, "content": wire})
    return projected


def record_tool_batches(complete, observed, exposures, use_table):
    def call(messages, tools=(), **kwargs):
        if use_table:
            messages = full_catalog_table(messages, exposures)
        msg, receipt = complete(messages, tools, **kwargs)
        if tools and msg.get("tool_calls"):
            observed.append(
                {
                    "request_id": receipt["request_id"],
                    "tools": [
                        {
                            "name": one["function"]["name"],
                            "arguments": one["function"]["arguments"],
                        }
                        for one in msg["tool_calls"]
                    ],
                }
            )
        return msg, receipt

    return call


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
        if name in ("stock", "available"):
            for sku, qty in (
                ("regular", 3 if name == "available" else 0),
                ("collab", 0 if name == "available" else 3),
            ):
                changed = db.execute(
                    "UPDATE sale_stock SET available=%s WHERE merchant=%s AND sku=%s AND option='M'",
                    (qty, shop, sku),
                ).rowcount
                assert changed == 1
        if name == "dispatch":
            for size, quantity, days in [("M", 3, 2), ("L", 11, 4)]:
                assert (
                    db.execute(
                        "UPDATE sale_stock SET available=%s, dispatch_days=%s WHERE merchant=%s AND sku='collab' AND option=%s",
                        (quantity, days, shop, size),
                    ).rowcount
                    == 1
                )
        cid = check_m1.request(
            client, "/v1/conversations", {"client_event_id": str(uuid4())}, 201
        )["conversation_id"]
        rec["cid"] = cid
        rec["before"] = state(db, buyer, cid, shop)
        start = monotonic()
        try:
            for question in messages:
                sequence = []
                exposures = []
                observed = record_tool_batches(
                    customer_agent.customer_model.complete,
                    sequence,
                    exposures,
                    arm == "D" and shop == "apparel",
                )
                with patch.object(customer_agent.customer_model, "complete", observed):
                    row = turn(db, client, cid, question)
                rec["turns"].append(
                    {
                        "buyer": question,
                        "answer": row["reply"]["text"],
                        "facts": row["tools"],
                        "reply_request_id": row["reply"]["model_request_id"],
                        "tool_batches": sequence,
                        "table_exposures": exposures,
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
    parser.add_argument("--candidate", choices=["B", "C", "D"], default="B")
    parser.add_argument(
        "--boundary",
        action="store_true",
        help="Run two independent repeats of the new index boundary targets",
    )
    parser.add_argument(
        "--audit-stock",
        action="store_true",
        help="Recheck the conditional stock lookup with complete tool batches",
    )
    args = parser.parse_args()
    if args.audit_stock and (args.boundary or args.candidate != "C"):
        parser.error("The stock audit evaluates C on its original target")
    if args.boundary and args.candidate != "C":
        parser.error("The boundary cohort evaluates C")
    args.out.mkdir(exist_ok=True, parents=True)
    admin = os.environ["MODULE2_TEST_ADMIN_DSN"]
    with psycopg.connect(admin, autocommit=True) as conn:
        cases = (
            json.loads((STUDY / "boundary-cases.json").read_text("utf8"))
            if args.boundary
            else json.loads((STUDY / "table-cases.json").read_text("utf8"))
            if args.candidate == "D"
            else CASES
        )
        if args.audit_stock:
            cases = [case for case in cases if case[0] == "stock"]
        trials = [
            (case, repeat)
            for repeat in range(2 if args.boundary or args.candidate == "D" else 1)
            for case in cases
        ]
        for number, (case, repeat) in enumerate(trials):
            order = ("A", args.candidate)
            if ((number + repeat) % 2 == 1) != (args.candidate in {"C", "D"}):
                order = order[::-1]
            for arm in order:
                suffix = (
                    f"-{repeat + 1}" if args.boundary or args.candidate == "D" else ""
                )
                path = args.out / f"{case[0]}-{arm}{suffix}.json"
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
