"""Trace buyer and desk receipts into case-level outcomes on an isolated shop."""

import argparse
import json
import time
from pathlib import Path
from urllib.request import HTTPCookieProcessor, build_opener

from check_m1 import buyer, request
from observe_conversation import observe
from resolution_metrics import case_cohort, case_outcome, panel


def verify(records):
    expected = {
        "presale_policy": "unobserved",
        "buyer_closes_presale": "autonomous",
        "order_answer": "unobserved",
        "buyer_closes_order": "autonomous",
        "complaint_queued": "pending",
        "claimed": "pending",
        "private_note": "pending",
        "public_progress": "pending",
        "public_resolution": "assisted",
        "reopened": "pending",
        "order_after_reopen": "autonomous",
        "refund_preview": "unobserved",
        "refund_registered": "pending",
        "payment_completed": "autonomous",
    }
    assert set(records) == set(expected)
    for stage, expected_outcome in expected.items():
        case = records[stage]["case"]
        assert case_outcome(case) == (expected_outcome, case["basis"]), (stage, case)
        assert case["outcome"] == expected_outcome
    same_ticket = [
        records[s]["case"]
        for s in (
            "complaint_queued",
            "claimed",
            "private_note",
            "public_progress",
            "public_resolution",
            "reopened",
        )
    ]
    assert len({(c["id"], c["ticket"]["ref"]) for c in same_ticket}) == 1
    closed = same_ticket[-2]
    assert (
        closed["ticket"]["public_close_seq"]
        and closed["ticket"]["result"]
        == records["public_resolution"]["public"]["result"]
    )
    assert (
        same_ticket[-1]["ticket_reopens"] == 1
        and same_ticket[-1]["ticket"]["result"] is None
    )
    # A desk status without the matching public event cannot certify resolution.
    assert (
        case_outcome(
            dict(closed, ticket=dict(closed["ticket"], public_close_seq=None))
        )[0]
        == "unobserved"
    )
    assert (
        records["order_answer"]["case"]["id"]
        == records["order_after_reopen"]["case"]["id"]
        != closed["id"]
    )
    assert records["order_answer"]["case"]["kind"] == "shipment"
    assert "E-101" in records["order_answer"]["public"]["text"]
    assert "配件" in records["presale_policy"]["public"]["policy"]
    assert records["public_progress"]["public"]["last_reply"]["text"]
    op = records["payment_completed"]["case"]["refunds"][0]
    assert op["payment_receipt"] and op["amount_cents"] == 8900
    assert op["operation_id"] == records["payment_completed"]["public"]["operation_id"]
    assert op["payment_receipt"] in {
        r["event_id"]
        for r in records["payment_completed"]["public"]["receipts"]
        if r["kind"] == "funds_completed" and r["source"] == "simulated_payment"
    }
    paid = records["payment_completed"]["case"]
    assert (
        case_outcome(dict(paid, refunds=[dict(op, payment_receipt=None)]))[0]
        == "unobserved"
    )
    assert (
        case_outcome(
            dict(closed, refunds=records["refund_registered"]["case"]["refunds"])
        )[0]
        == "pending"
    )
    assert (
        case_outcome(dict(paid, refunds=[dict(op, automatic=False)]))[0]
        == "resolved_route_unknown"
    )
    final = [
        records[s]["case"]
        for s in (
            "buyer_closes_presale",
            "order_after_reopen",
            "reopened",
            "payment_completed",
        )
    ]
    cohort = case_cohort([{"case_resolution": final}])
    assert cohort["overall"]["counts"] == {"autonomous": 3, "pending": 1}
    assert cohort["by_case_kind"]["complaint"]["counts"] == {"pending": 1}


def run(dsn):
    import psycopg
    from psycopg.rows import dict_row
    from check_module2 import key

    client = buyer("electronics", "buyer-a")
    cid = request(client, "/v1/conversations", key(), 201)["conversation_id"]
    path = "/v1/conversations/" + cid
    desk = build_opener(HTTPCookieProcessor())
    request(
        desk,
        "/v1/demo/desk-session",
        {"merchant": "electronics", "agent": "supervisor"},
    )
    records = {}

    def active():
        v = request(client, path + "/current?view=instances")
        return next(c for c in v["cases"] if c["id"] == v["active_case_id"])

    def record(stage, case_id, public=None):
        with psycopg.connect(dsn, row_factory=dict_row) as db:
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            at = db.execute("SELECT transaction_timestamp() AS at").fetchone()["at"]
            row = next(
                c for c in observe(db, cid)["case_resolution"] if c["id"] == case_id
            )
        records[stage] = dict(
            conversation=cid, at=at.isoformat(), case=row, public=public
        )

    request(
        client,
        path + "/messages",
        key(text="购买之前想了解一下退货政策，包装有哪些要求？"),
        202,
    )
    presale = active()
    reply = request(client, path + "/messages")["events"][-1]
    record(
        "presale_policy",
        presale["id"],
        dict(seq=reply["seq"], policy=reply["decision"]["source"]["text"]),
    )
    request(
        client,
        path + "/cases/" + presale["id"] + "/lifecycle",
        key(action="resolve", expected_version=presale["version"]),
    )
    record("buyer_closes_presale", presale["id"])
    request(
        client,
        path + "/messages",
        key(text="订单 E-1001 的充电宝卡在哪了？想看最近的包裹扫描。"),
        202,
    )
    order = active()
    reply = request(client, path + "/messages")["events"][-1]
    record("order_answer", order["id"], dict(seq=reply["seq"], text=reply["text"]))
    request(
        client,
        path + "/cases/" + order["id"] + "/lifecycle",
        key(action="resolve", expected_version=order["version"]),
    )
    record("buyer_closes_order", order["id"])
    request(
        client,
        path + "/messages",
        key(text="订单 E-1001 的充电宝物流记录有争议，我要投诉，请转人工核实。"),
        202,
    )
    ticket = active()
    case_id = ticket["id"]
    ref = ticket["ticket_ref"]

    def status():
        return request(client, "/v1/tickets/" + ref)

    def staff(action, text, stage):
        data = key(action=action, text=text, expected_version=active()["version"])
        url = "/v1/desk/conversations/" + cid + "/cases/" + case_id + "/commands"
        receipt = request(desk, url, data)
        assert request(desk, url, data) == receipt
        record(stage, case_id, status())

    record("complaint_queued", case_id, status())
    staff("claim", "", "claimed")
    staff("note", "内部对单记录", "private_note")
    staff("reply", "我正在核对运单的最后一次扫描。", "public_progress")
    staff(
        "resolve",
        "已核对 E-101 的承运扫描，最近一站是深圳转运中心，尚无南山站到件记录。",
        "public_resolution",
    )
    request(
        client,
        path + "/cases/" + case_id + "/lifecycle",
        key(action="reopen", expected_version=active()["version"]),
    )
    record("reopened", case_id, status())
    record("order_after_reopen", order["id"])

    client = buyer("apparel", "buyer-a")
    cid = request(client, "/v1/conversations", key(), 201)["conversation_id"]
    path = "/v1/conversations/" + cid
    request(
        client, path + "/messages", key(text="订单 A-2001 退一件，原因是买错了"), 202
    )
    refund = active()
    record("refund_preview", refund["id"])
    receipt = request(
        client,
        path + "/actions",
        key(
            action="confirm_refund",
            case_id=refund["id"],
            expected_version=refund["version"],
            preview_id=refund["state"]["refund_preview"]["id"],
        ),
        202,
    )
    record("refund_registered", refund["id"])
    for _ in range(155):
        public = request(
            client,
            path + "/tools/get_after_sale",
            {"operation_id": receipt["operation_id"]},
        )
        if public["funds_status"] == "completed":
            break
        time.sleep(0.4)
    else:
        raise AssertionError(public)
    record("payment_completed", refund["id"], public)
    verify(records)
    return records


if __name__ == "__main__":
    from check_module2 import stack

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--result", type=Path, required=True)
    args = parser.parse_args()
    with stack() as (_, dsn):
        result = dict(panel=panel(), lifecycle=run(dsn))
    args.result.write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf8"
    )
    print(result["panel"]["overall"])
