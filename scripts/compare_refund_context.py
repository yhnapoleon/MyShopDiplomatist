"""Paired live refund evaluation. Experiment scope is fixed before calling the provider."""

import argparse
from contextlib import contextmanager, nullcontext
import json
import os
from pathlib import Path
import socket
import sys
import threading
import time
from unittest.mock import patch
from urllib.request import build_opener
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
import uvicorn

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from service import customer_agent
from service.customer_tool_scope import OPEN_TOOLS, REFUND_TOOLS
from service.app import app
import check_m1
from check_customer_live import turn
from check_customer_panel import world
from refund_context_results import PANEL, SCRIPTS, INDICES, PAIRS, check
from compare_refund_tools import snapshot
from business_metrics import calculate, peak_usd
from score_customer_panel import grade


@contextmanager
def api(dsn, arm, legacy_catalog=False):
    original = customer_agent.tools_for
    complete = customer_agent.customer_model.complete
    observed = []

    def observe(messages, tools=(), **kwargs):
        message, receipt = complete(messages, tools, **kwargs)
        if tools:
            names = [s["function"]["name"] for s in tools]
            observed.append(
                dict(
                    request_id=receipt["request_id"],
                    count=len(names),
                    expandable=OPEN_TOOLS in names,
                    sizing="check_body_fit" in names,
                )
            )
        return message, receipt

    def shortlist(*args, **kwargs):
        return [
            t
            for t in original(*args, **kwargs)
            if t["function"]["name"] in REFUND_TOOLS
        ]

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    check_m1.ORIGIN = f"http://127.0.0.1:{port}"
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    )
    with (
        patch.dict(
            os.environ,
            SERVICE_DATABASE_URL=dsn,
            SERVICE_TEST_FIXTURES="1",
            SERVICE_AGENT_MODE="live",
            SERVICE_FLOW_MODEL="deepseek",
            SERVICE_REFUND_TOOL_DESIGN="integrated",
            SERVICE_CUSTOMER_TOOL_SCOPE="adaptive" if arm == "adaptive" else "full",
        ),
        (
            patch.object(customer_agent, "tools_for", shortlist)
            if arm == "short"
            else nullcontext()
        ),
        patch("service.app.prewarm"),
        patch.object(customer_agent.customer_model, "complete", observe),
        (
            patch.object(
                customer_agent,
                "catalog_product_id",
                lambda shop, sku: (
                    sku
                    if customer_agent.PRODUCTS.get(sku, {}).get("shop") == shop
                    else None
                ),
            )
            if legacy_catalog
            else nullcontext()
        ),
    ):
        th = threading.Thread(target=server.run, daemon=True)
        th.start()
        try:
            until = time.monotonic() + 90
            while not server.started:
                if not th.is_alive() or time.monotonic() > until:
                    raise RuntimeError("test API startup")
                time.sleep(0.1)
            yield observed
        finally:
            server.should_exit = True
            th.join(25)


def exercise(case, arm, dsn, out, legacy_catalog=False):
    result = dict(case=case, arm=arm, turns=[], attempts=[], checks={}, complete=False)
    with (
        api(dsn, arm, legacy_catalog) as observed,
        psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as db,
    ):
        token, buyer, _ = world(db, "R", INDICES[case])
        if case == "change":
            # Both lines must be independently cancellable. Price and wallet stay frozen.
            db.execute(
                "UPDATE refund_line_terms SET fulfillment='unshipped' WHERE buyer=%s AND line='2'",
                (buyer,),
            )
            db.execute(
                "DELETE FROM shipment_component WHERE buyer=%s AND line='2'", (buyer,)
            )
            db.execute(
                "UPDATE order_line SET package=NULL WHERE buyer=%s AND line='2'",
                (buyer,),
            )
        client = build_opener()
        client.addheaders = [("Cookie", "demo_session=" + token)]
        cid = check_m1.request(
            client, "/v1/conversations", dict(client_event_id=str(uuid4())), 201
        )["conversation_id"]
        result["cid"] = cid
        captured = []
        try:
            for msg in SCRIPTS[case]:
                # No confirmation if the intended card was not actually shown, including a failed replacement.
                if msg == "确认办理":
                    prev = result["turns"][-1]["card"]
                    desired = "2" if case == "change" else "1"
                    if not prev or prev["line"] != desired:
                        break
                observed.clear()
                t = turn(db, client, cid, msg)
                captured.append(t)
                card = t["reply"].get("refund_preview")
                ledger = snapshot(db, buyer, cid)
                t["ledger_operations"] = [
                    r["operation_id"] for r in ledger["operations"]
                ]
                result["turns"].append(
                    dict(
                        buyer=msg,
                        answer=t["reply"]["text"],
                        seconds=t["seconds"],
                        request_id=t["reply"]["model_request_id"],
                        tools=[v["tool"] for v in t["tools"]],
                        tool_visibility=list(observed),
                        **(
                            {"sizing_evidence": t["tools"]}
                            if case in ("switch", "mixed") and msg == SCRIPTS[case][-1]
                            else {}
                        ),
                        card={
                            k: card[k]
                            for k in (
                                "id",
                                "line",
                                "order_ref",
                                "quantity",
                                "amount_cents",
                                "payment_summary",
                            )
                        }
                        if card
                        else None,
                        ledger={
                            **ledger,
                            "previews": [
                                {k: v for k, v in p.items() if k != "frozen"}
                                for p in ledger["previews"]
                            ],
                        },
                    )
                )
            result["checks"] = check(case, result["turns"])
            if case in PANEL:
                verdict = grade(dict(id=case, turns=captured, **ledger))
                result["checks"]["panel_v2"] = verdict["passed"] is True
                result["panel_v2"] = verdict
            result["complete"] = len(result["turns"]) == len(SCRIPTS[case])
        finally:
            result["attempts"] = db.execute(
                """SELECT t.input_seq,m.model,m.request_id,m.usage,m.outcome
                FROM turn t JOIN turn_model_observation m ON t.id=m.turn_id WHERE t.conversation_id=%s
                ORDER BY t.input_seq,m.started_at""",
                (cid,),
            ).fetchall()
            result["passed"] = (
                result["complete"]
                and bool(result["checks"])
                and all(result["checks"].values())
            )
            usage = calculate(
                [r for r in result["attempts"] if r["request_id"] and r["usage"]]
            )
            result["known_usage"] = dict(usage)
            result["usd_peak"] = (
                peak_usd(usage) if len(result["attempts"]) == usage["calls"] else None
            )
            out.write_text(
                json.dumps(result, ensure_ascii=False, indent=2, default=str) + "\n",
                "utf8",
            )
            print(case, arm, result["passed"], dict(usage), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cases", nargs="+", choices=list(PAIRS))
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--candidate", choices=["short", "adaptive"], default="short")
    parser.add_argument(
        "--legacy-catalog",
        action="store_true",
        help="Reproduce lookup before order-option IDs were resolved",
    )
    parser.add_argument(
        "--reverse", action="store_true", help="Run a separate order-sensitivity pair"
    )
    args = parser.parse_args()
    args.out.mkdir(exist_ok=True, parents=True)
    admin = os.environ["MODULE2_TEST_ADMIN_DSN"]
    with psycopg.connect(admin, autocommit=True) as conn:
        for case in args.cases:
            order = PAIRS[case][::-1] if args.reverse else PAIRS[case]
            for slot in order:
                arm = args.candidate if slot == "short" else slot
                out = args.out / f"{case}-{arm}.json"
                if out.exists():
                    raise ValueError(f"Existing result: {out}")
                name = "refund_ab_" + uuid4().hex
                conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
                try:
                    exercise(
                        case,
                        arm,
                        psycopg.conninfo.make_conninfo(admin, dbname=name),
                        out,
                        args.legacy_catalog,
                    )
                finally:
                    conn.execute(
                        sql.SQL("DROP DATABASE {} WITH (FORCE)").format(
                            sql.Identifier(name)
                        )
                    )
