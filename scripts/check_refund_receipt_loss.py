"""Drop the buyer's refund confirmation before or after admission in Edge."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import check_m1
from business_metrics import calculate, peak_usd
from check_module2 import stack
from service.advisor_catalog import PRODUCTS


def run(dsn, out, modes=("after", "before")):
    buyer = check_m1.buyer("electronics", "buyer-a")
    results = []
    with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as db:
        for mode in modes:
            product = "st122hd4ku"
            cid = check_m1.request(buyer, "/v1/store/visits", {
                "product": product, "option": PRODUCTS[product]["default_option"],
                "quantity": 1, "client_event_id": str(uuid4()),
            }, 201)["conversation_id"]
            browser = subprocess.run(
                ["node", "scripts/check_buyer_partial_return.mjs", check_m1.ORIGIN, cid, mode],
                cwd=ROOT, encoding="utf8", stdout=subprocess.PIPE, check=True,
            )
            observed = json.loads(browser.stdout)
            op = observed["operation"]
            ledger = db.execute("""
                SELECT id::text, preview_id::text, line, quantity, amount_cents, funds_status
                FROM refund_operation WHERE merchant='electronics' AND order_ref=%s
            """, (observed["order"],)).fetchall()
            assert ledger == [dict(id=op, preview_id=observed["preview"], line="2",
                                   quantity=1, amount_cents=7131, funds_status="completed")], ledger
            claims = db.execute("""
                SELECT operation_id::text, line, amount_cents FROM refund_unit_claim
                WHERE merchant='electronics' AND order_ref=%s
            """, (observed["order"],)).fetchall()
            assert claims == [dict(operation_id=op, line="2", amount_cents=7131)], claims
            upstream = db.execute("""
                SELECT upstream_ref,decision FROM simulated_refund_application WHERE operation_id=%s
            """, (op,)).fetchall()
            assert len(upstream) == 1 and upstream[0]["decision"] == "accepted", upstream
            payments = db.execute("""
                SELECT event_id FROM refund_provider_event WHERE operation_id=%s
                  AND source='simulated_payment' AND kind='funds_completed'
            """, (op,)).fetchall()
            assert payments == [dict(event_id=observed["payment_receipt"])], payments
            attempts = db.execute("""
                SELECT t.input_seq,m.request_id,m.usage,m.model,m.outcome FROM turn t
                JOIN turn_model_observation m ON m.turn_id=t.id WHERE t.conversation_id=%s
                ORDER BY t.input_seq,m.started_at
            """, (cid,)).fetchall()
            totals = calculate(attempts)
            observed.update(ledger=ledger, claims=claims, upstream=upstream, payments=payments,
                            usage=dict(attempts=attempts, totals=dict(totals), usd_peak=peak_usd(totals)))
            results.append(observed)
    out.write_text(json.dumps({"cases":results}, ensure_ascii=False, indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--result", required=True, type=Path)
    args = parser.parse_args()
    with stack(flow_model="deepseek", agent_mode="live") as (_, dsn):
        run(dsn, args.result)
