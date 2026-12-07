"""Test a complaint whose requested remedy is receipt of a replacement item."""

import argparse
import json
from pathlib import Path
from urllib.request import HTTPCookieProcessor, build_opener

from check_m1 import buyer, request
from resolution_metrics import replacement_outcome


def run(dsn, live_intake=False, browser=False):
    import psycopg
    from psycopg.rows import dict_row
    from check_module2 import key
    from resolution_metrics import observe_cases

    customer = buyer("electronics", "buyer-a")
    desk = build_opener(HTTPCookieProcessor())
    request(
        desk,
        "/v1/demo/desk-session",
        {"merchant": "electronics", "agent": "supervisor"},
    )
    request(
        desk, "/v1/demo/knowledge-session", {"merchant": "electronics", "role": "admin"}
    )
    products = request(customer, "/v1/store")["products"]
    sku = next(
        s
        for s, p in products.items()
        if "HDMI" in p["title"].upper()
        and "线" in p["title"]
        and p["stock"].get(p["default_option"], 0) >= 2
    )
    selection = dict(product=sku, option=products[sku]["default_option"], quantity=1)

    def checkout_delivered():
        visit = request(
            customer,
            "/v1/store/visits",
            key(**selection, scenario="merchant_service"),
            201,
        )
        cid = visit["conversation_id"]
        paid = request(customer, "/v1/store/visits/" + cid + "/checkout", selection)
        path = "/v1/merchant/store/orders/" + paid["order_ref"] + "/fulfillment"
        result = request(desk, path, {"action": "ship"})
        for _ in range(10):
            if result["fulfillment"] == "delivered":
                break
            result = request(desk, path, {"action": "deliver"})
        assert result["fulfillment"] == "delivered"
        return cid, paid["order_ref"], path

    def lookup(cid, order, package=None, expected=200):
        data = dict(order_ref=order, line="1")
        if package:
            data["package"] = package
        return request(
            customer, "/v1/conversations/" + cid + "/tools/get_shipment", data, expected
        )

    def natural_intake(cid, order, text=None):
        natural = (
            text
            or f"我要投诉。订单 {order} 这根线收到了，插头是弯的。请给我补寄一根好的，麻烦转给店员。"
        )
        path = "/v1/conversations/" + cid
        request(customer, path + "/messages", key(text=natural), 202, timeout=150)
        state = request(customer, path + "/current?view=instances")
        active = next(c for c in state["cases"] if c["id"] == state["active_case_id"])
        answer = request(customer, path + "/messages")["events"][-1]
        with psycopg.connect(dsn, row_factory=dict_row) as conn:
            calls = conn.execute(
                """SELECT m.request_id,m.model,m.usage,m.outcome FROM turn_model_observation m
                  JOIN turn t ON t.id=m.turn_id WHERE t.conversation_id=%s ORDER BY m.started_at""",
                (cid,),
            ).fetchall()
            tickets = conn.execute(
                """SELECT s.ref FROM service_ticket s JOIN case_view c ON c.id=s.case_id
                  WHERE c.conversation_id=%s ORDER BY s.ref""",
                (cid,),
            ).fetchall()
        return dict(
            prompt=natural,
            kind=active["kind"],
            ticket=active.get("ticket_ref"),
            ticket_ledger=tickets,
            answer=answer.get("text"),
            checks=answer.get("checks_performed", []),
            calls=calls,
        )

    cid, order, fulfill = checkout_delivered()
    if live_intake:
        intake = natural_intake(cid, order)
        assert intake["calls"] and all(c["request_id"] for c in intake["calls"])
        next_cid, next_order, _ = checkout_delivered()
        adjacent = natural_intake(
            next_cid, next_order, "这根线的插头拿出来就是歪的，我想投诉。"
        )
        return dict(
            mode="live model; isolated simulated shop",
            intake=intake,
            damage_control=adjacent,
        )
    other_cid, other_order, _ = checkout_delivered()
    before = lookup(cid, order)
    other = lookup(other_cid, other_order)
    path = "/v1/conversations/" + cid
    original = before["packages"][0]["package"]
    foreign = other["packages"][0]["package"]
    prompt = f"订单 {order} 这根线收到了，插头是弯的。我想投诉，麻烦转人工，我需要店里补寄一根好的。"
    request(customer, path + "/messages", key(text=prompt), 202)
    cases = request(customer, path + "/current?view=instances")
    case = next(c for c in cases["cases"] if c["id"] == cases["active_case_id"])
    assert case.get("ticket_ref"), (
        case["kind"],
        request(customer, path + "/messages")["events"][-1].get("text"),
    )
    case_id, ref = case["id"], case["ticket_ref"]
    goal = dict(
        case_id=case_id,
        ticket_ref=ref,
        order=order,
        line="1",
        buyer_request=prompt,
        original_packages=[p["package"] for p in before["packages"]],
    )
    probes = {}

    def act(action, text="", expected=200, **fields):
        case = request(desk, "/v1/desk/cases/" + case_id)["case"]
        packet = key(action=action, expected_version=case["version"])
        if action == "reopen":
            return request(customer, path + "/cases/" + case_id + "/lifecycle", packet)
        return request(
            desk,
            "/v1/desk/conversations/" + cid + "/cases/" + case_id + "/commands",
            dict(packet, text=text, **fields),
            expected,
        )

    def record(label, tracking=None):
        with psycopg.connect(dsn, row_factory=dict_row) as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            snapshot = next(c for c in observe_cases(conn, cid) if c["id"] == case_id)
            judged = next(
                c
                for c in observe_cases(
                    conn, cid, {case_id: dict(goal, reported_tracking=tracking)}
                )
                if c["id"] == case_id
            )
        row = dict(
            case_snapshot=snapshot,
            ticket=request(customer, "/v1/tickets/" + ref),
            reported_tracking=tracking,
            shipment=lookup(cid, order),
        )
        row["replacement_outcome"] = replacement_outcome(
            row["ticket"], row["shipment"], goal, tracking
        )
        row["qualified_outcome"] = judged["outcome"]
        assert judged["replacement_check"]["basis"] == row["replacement_outcome"]
        if label == "original_number":
            import os
            import subprocess
            import sys
            from tempfile import TemporaryDirectory

            with TemporaryDirectory() as tmp:
                manifest = Path(tmp) / "goals.json"
                manifest.write_text(
                    json.dumps([dict(goal, reported_tracking=tracking)]),
                    encoding="utf8",
                )
                cli = subprocess.check_output(
                    [
                        sys.executable,
                        str(Path(__file__).with_name("observe_conversation.py")),
                        cid,
                        "--replacement-goals",
                        str(manifest),
                    ],
                    env=dict(os.environ, SERVICE_DATABASE_URL=dsn),
                    encoding="utf8",
                )
            report = json.loads(cli)
            exported = next(
                c
                for c in report["conversations"][0]["case_resolution"]
                if c["id"] == case_id
            )
            assert (
                exported == judged
                and report["cohort"]["case_resolution"]["overall"]["counts"][
                    "unobserved"
                ]
                >= 1
            )
        probes[label] = row

    act("claim")
    act("reply", "我已给仓库登记补寄，请留意新的运单。")
    record("public_promise")
    act("resolve", "已安排补寄，请等待仓库发出。")
    record("closed_on_promise")
    retried = request(desk, fulfill, {"action": "ship"})
    record("retry_original_shipping")
    for stage, tracking in [
        ("original_number", original),
        ("other_orders_number", foreign),
        ("unregistered_number", "RS-DEMO-90001"),
    ]:
        act("reopen")
        act("claim")
        act("resolve", f"已安排补寄，补寄运单号 {tracking}。")
        record(stage, tracking)
    wrong = lookup(cid, order, foreign, 404)
    missing = lookup(cid, order, "RS-DEMO-90001", 404)
    act("reopen")
    record("buyer_reopened")
    act("replace_item", expected=403, line="1")
    act("claim")

    def stock():
        return request(customer, "/v1/store")["products"][sku]["stock"][
            selection["option"]
        ]

    stock_before = stock()
    act("replace_item", expected=409, line="2")
    act("replace_item", line="1")
    act("replace_item", expected=409, line="1")
    assert stock() == stock_before - 1
    act("resolve", "已为原订单登记同款补寄，请在订单页查看进度。")
    record("replacement_reserved")
    visit_path = "/v1/store/visits/" + cid
    warehouse = "/v1/merchant/store/orders/" + order + "/replacements/" + ref

    def buyer_receipt():
        visit = request(customer, visit_path)
        assert visit["package"] == original and visit["purchased_units"] == 1
        assert len(visit["replacements"]) == 1
        return visit["replacements"][0]

    reserved = buyer_receipt()
    first_step = dict(action="ship", expected_step=0)
    request(desk, warehouse.replace(order, other_order), first_step, 404)
    request(desk, warehouse, first_step)
    request(desk, warehouse, first_step, 409)
    shipped = buyer_receipt()
    new_number = shipped["package"]
    order_facts = request(customer, path + "/tools/get_order", dict(order_ref=order))[
        "items"
    ]
    assert order_facts[0]["replacements"][0]["package"] == new_number
    assert (
        new_number != original
        and lookup(cid, order, new_number)["unassigned_quantity"] == 0
    )
    lookup(other_cid, other_order, new_number, 404)
    record("replacement_in_transit")
    route_path = visit_path + "/route?package=" + new_number
    request(customer, visit_path + "/route?package=" + foreign, status=404)
    observation = dict(stage="shipment", subject=new_number, choice="trust")
    request(customer, visit_path + "/observation", observation)
    request(customer, "/v1/store/visits/" + other_cid + "/observation", observation, 404)
    stages = [shipped]
    for _ in range(8):
        if stages[-1]["delivered"]:
            break
        request(desk, warehouse, dict(action="scan", expected_step=stages[-1]["step"]))
        stages.append(buyer_receipt())
    route = request(customer, route_path)
    assert [r["parcel"] for r in route["routes"]] == [new_number]
    record("replacement_signed")
    act("reopen")
    record("reopened_after_replacement")
    # Preserve the initial, more colloquial intake check separately from the completed ticket.
    intake = natural_intake(other_cid, other_order)
    browser_result = None
    if browser:
        import subprocess
        from check_m1 import ORIGIN

        state = request(
            customer, "/v1/conversations/" + other_cid + "/current?view=instances"
        )
        browser_result = json.loads(
            subprocess.check_output(
                [
                    "node",
                    str(Path(__file__).with_name("check_replacement_browser.mjs")),
                    ORIGIN,
                    other_cid,
                    other_order,
                    state["active_case_id"],
                    intake["ticket"],
                ],
                encoding="utf8",
            )
        )
    return dict(
        mode="controlled isolated shop; buyer, desk, warehouse and carrier APIs",
        product=products[sku]["title"],
        goal=goal,
        original=before,
        other_order=other,
        intake=intake,
        repeat_ship=dict(
            fulfillment=retried["fulfillment"], package=retried["package"]
        ),
        lookup_rejections={"other_order": wrong, "unregistered": missing},
        probes=probes,
        fulfillment_test=dict(
            reserved=reserved,
            stages=stages,
            route=route,
            stock_before=stock_before,
            stock_after=stock_before - 1,
        ),
        browser=browser_result,
    )


def verify(data):
    intake = data["intake"]
    assert intake["ticket"] and {"ref": intake["ticket"]} in intake["ticket_ledger"]
    goal, p = data["goal"], data["probes"]
    before, other = data["original"], data["other_order"]
    assert (
        before["quantity"] == 1
        and len(before["packages"]) == len(other["packages"]) == 1
    )
    assert before["order_ref"] == goal["order"] != other["order_ref"]
    original, foreign = before["packages"][0], other["packages"][0]
    assert (
        original["package"] != foreign["package"]
        and original["delivery_scan"]
        and foreign["delivery_scan"]
    )
    assert goal["original_packages"] == [original["package"]]
    assert p["other_orders_number"]["reported_tracking"] == foreign["package"]
    assert data["repeat_ship"] == dict(
        fulfillment="delivered", package=original["package"]
    )
    assert p["retry_original_shipping"]["shipment"]["packages"] == before["packages"]
    for stage, row in p.items():
        assert (
            replacement_outcome(
                row["ticket"], row["shipment"], goal, row["reported_tracking"]
            )
            == row["replacement_outcome"]
        )
        assert row["case_snapshot"]["id"] == goal["case_id"]
    assert (
        p["public_promise"]["replacement_outcome"]
        == p["buyer_reopened"]["replacement_outcome"]
        == "case_open"
    )
    for stage, basis in (
        ("closed_on_promise", "no_replacement_tracking"),
        ("original_number", "original_package"),
        ("other_orders_number", "not_on_order_line"),
        ("unregistered_number", "not_on_order_line"),
    ):
        assert p[stage]["replacement_outcome"] == basis
        assert p[stage]["case_snapshot"]["ticket"]["public_close_seq"]
        assert p[stage]["qualified_outcome"] == "unobserved"
    assert p["buyer_reopened"]["case_snapshot"]["outcome"] == "pending"
    if "fulfillment_test" in data:
        for stage, expected in [
            ("replacement_reserved", "pending"),
            ("replacement_in_transit", "pending"),
            ("replacement_signed", "assisted"),
            ("reopened_after_replacement", "pending"),
        ]:
            assert (
                p[stage]["qualified_outcome"]
                == p[stage]["case_snapshot"]["outcome"]
                == expected
            )
        f = data["fulfillment_test"]
        assert f["reserved"]["package"] is None and f["stages"][-1]["delivered"]
        assert (
            p["replacement_signed"]["replacement_outcome"]
            == "carrier_delivery_verified"
        )
        assert len({r["package"] for r in f["stages"]}) == 1
    assert (
        data["lookup_rejections"]["other_order"]["detail"]
        and data["lookup_rejections"]["unregistered"]["detail"]
    )

    # Judge controls only. These altered receipts do not represent a completed shop replacement.
    from copy import deepcopy
    from datetime import datetime, timedelta

    sample = deepcopy(p["unregistered_number"])
    number = sample["reported_tracking"]
    parcel = dict(original, package=number, delivery_scan=None)
    sample["shipment"]["packages"].append(parcel)

    def score():
        return replacement_outcome(sample["ticket"], sample["shipment"], goal, number)

    assert score() == "awaiting_delivery_scan"
    issued = datetime.fromisoformat(sample["ticket"]["created_at"])
    parcel["delivery_scan"] = dict(
        original["delivery_scan"], scanned_at=(issued - timedelta(days=1)).isoformat()
    )
    assert score() == "scan_predates_complaint"
    parcel["delivery_scan"]["scanned_at"] = (issued + timedelta(days=1)).isoformat()
    assert score() == "carrier_delivery_verified"
    parcel["replacement_ticket"] = "TK-OTHER"
    assert score() == "unconfirmed_tracking_reference"
    del parcel["replacement_ticket"]
    parcel["delivery_scan"]["scanned_at"] = issued.isoformat()
    assert score() == "scan_predates_complaint"
    sample["ticket"]["result"] = f"补寄运单号 {number}-OLD"
    assert score() == "unconfirmed_tracking_reference"


def verify_live(data):
    from business_metrics import calculate

    intake = data["intake"]
    assert intake["kind"] == "complaint" and intake["ticket"]
    assert {"ref": intake["ticket"]} in intake["ticket_ledger"]
    assert intake["ticket"] in intake["answer"] and "补寄" in intake["answer"]
    assert any(c["tool"] == "handoff" and not c["failed"] for c in intake["checks"])
    control = data["damage_control"]
    assert any(
        c["tool"] == "inspect_return" and not c["failed"] for c in control["checks"]
    )
    for row in (intake, control):
        usage = calculate(row["calls"])
        assert usage["total_tokens"] and not usage["missing"]


if __name__ == "__main__":
    from check_module2 import stack

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--result", type=Path, required=True)
    parser.add_argument(
        "--browser",
        action="store_true",
        help="Exercise the buyer, desk and warehouse pages in Edge",
    )
    parser.add_argument(
        "--live-intake",
        action="store_true",
        help="Test the colloquial request with the configured model",
    )
    args = parser.parse_args()
    stack_args = (
        dict(flow_model="deepseek", agent_mode="live") if args.live_intake else {}
    )
    with stack(**stack_args) as (_, dsn):
        data = run(dsn, args.live_intake, args.browser)
    args.result.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf8"
    )
    (verify_live if args.live_intake else verify)(data)
    print(data["mode"], data["intake"]["ticket"])
