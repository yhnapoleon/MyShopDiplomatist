"""Three controlled pre-sale transcripts and an ordinary multi-item checkout in Edge."""

import argparse
import json
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
import check_m1
from check_customer_live import turn
from check_module2 import stack

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from service.advisor_catalog import PRODUCTS
from service.turns import publish
from business_metrics import calculate, peak_usd

CASES = {
    "advice_conflict": (
        "两块屏要显示不同内容，里面收银，外面放价目表。",
        "这款分配器可以让两个屏显示不同内容。",
    ),
    "changed_use": ("两块屏只要显示同一个画面。", "这款分配器只能复制同一个画面。"),
    "insufficient": ("想接双屏。", "您看的是这款 HDMI 分配器。"),
}


def run(dsn, out):
    request = check_m1.request
    buyer = check_m1.buyer("electronics", "buyer-a")
    merchant = check_m1.buyer("electronics", "buyer-a")
    request(
        merchant,
        "/v1/account/merchant/login",
        {"username": "digital", "password": "ZhidaDemo26"},
    )
    selection = dict(
        product="st122hd4ku",
        option=PRODUCTS["st122hd4ku"]["default_option"],
        quantity=1,
    )

    def visit():
        return request(
            buyer,
            "/v1/store/visits",
            dict(selection, client_event_id=str(uuid4())),
            201,
        )["conversation_id"]

    with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as db:
        cid = visit()
        browser = subprocess.run(
            ["node", "scripts/check_buyer_partial_return.mjs", check_m1.ORIGIN, cid],
            cwd=ROOT,
            check=True,
            stdout=subprocess.PIPE,
            encoding="utf8",
        )
        ordinary = json.loads(browser.stdout)
        ledger = db.execute(
            "SELECT status,(frozen->>'amount_cents')::int AS amount_cents,frozen->>'line' AS line FROM refund_preview WHERE conversation_id=%s",
            (cid,),
        ).fetchall()
        assert ledger == [dict(status="canceled", amount_cents=7131, line="2")], ledger
        operations = db.execute(
            "SELECT count(*) AS n FROM refund_operation WHERE merchant='electronics' AND order_ref=%s",
            (ordinary["order"],),
        ).fetchone()["n"]
        assert operations == 0
        ordinary.update(ledger=ledger, registered=operations)
        sessions = {"ordinary": cid}
        screens = []
        cases = {}
        for expected, (question, answer) in CASES.items():
            cid = visit()
            # Seed only what the two participants saw before purchase. Checkout fixes the real evidence cutoff.
            with db.transaction(), db.cursor() as cur:
                for role, text in (("buyer", question), ("agent", answer)):
                    publish(
                        cur, cid, dict(role=role, text=text), infer_preferences=False
                    )
            base = "/v1/store/visits/" + cid
            paid = request(buyer, base + "/checkout", selection)
            order = paid["order_ref"]
            path = "/v1/merchant/store/orders/" + order + "/fulfillment"
            receipt = request(merchant, path, dict(action="ship"))
            for _ in range(12):
                if receipt["fulfillment"] == "delivered":
                    break
                receipt = request(merchant, path, dict(action="deliver"))
            assert receipt["fulfillment"] == "delivered"
            t = turn(db, buyer, cid, "分配器想退，现在两块屏要显示不同内容。")
            reply = t["reply"]
            assert reply["return_inspection"]["selected"] == "1"
            api = f"/v1/store/inspections/{cid}/{reply['case_id']}"
            form = dict(line="1", intent="different", condition="complete")
            checks = [
                request(buyer, api + "/checks/" + s, form)
                for s in reply["return_inspection"]["steps"]
            ]
            consultation = checks[1]
            assert consultation["assessment"] == expected, consultation
            assert any(question in s for s in consultation["details"])
            assert any(answer in s for s in consultation["details"])
            assert not any("分配器想退" in s for s in consultation["details"])
            assert checks[2]["eligible"] and checks[3]["amount"] == 22900
            ref = request(
                buyer,
                api + "/decision",
                dict(form, action="handoff", note="请核实购前怎么说的。"),
            )["ticket_ref"]
            evidence = db.execute(
                "SELECT evidence FROM service_ticket WHERE ref=%s", (ref,)
            ).fetchone()["evidence"]
            assert (
                evidence["return_checks"] == checks
                and evidence["complaint_target"]["order_ref"] == order
            )
            ticket_case = db.execute(
                "SELECT case_id FROM service_ticket WHERE ref=%s", (ref,)
            ).fetchone()["case_id"]
            screens.append(
                dict(
                    cid=cid,
                    ticket_case=str(ticket_case),
                    pre_purchase=[question, answer],
                )
            )
            sessions[expected] = cid
            cases[expected] = dict(
                pre_purchase=[question, answer],
                request=reply["model_request_id"],
                order=order,
                buyer_checks=checks,
                ticket=ref,
                desk_checks_match=True,
            )
        subprocess.run(
            [
                "node",
                "scripts/check_buyer_partial_return.mjs",
                check_m1.ORIGIN,
                "--review",
            ],
            cwd=ROOT,
            input=json.dumps(screens),
            text=True,
            check=True,
        )
        usage = {}
        for label, cid in sessions.items():
            receipts = db.execute(
                """SELECT t.input_seq,m.request_id,m.usage,m.model,m.outcome FROM turn t
                  JOIN turn_model_observation m ON m.turn_id=t.id WHERE t.conversation_id=%s
                  ORDER BY t.input_seq,m.started_at""",
                (cid,),
            ).fetchall()
            totals = calculate(receipts)
            usage[label] = dict(
                attempts=receipts, totals=dict(totals), usd_peak=peak_usd(totals)
            )
        out.write_text(
            json.dumps(
                dict(
                    method="受控购前对话回放；实际买家接口与真实模型售后；普通订单用 Edge 购买并撤回。",
                    ordinary=ordinary,
                    consultation=cases,
                    usage=usage,
                    buyer_and_desk_quotes_verified=True,
                ),
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            "utf8",
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--result", type=Path, required=True)
    args = parser.parse_args()
    with stack(flow_model="deepseek", agent_mode="live") as (_, dsn):
        run(dsn, args.result)
