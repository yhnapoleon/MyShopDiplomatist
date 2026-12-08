"""Recompute archived results and follow one purchase across its receipts. Standard library only."""
import json
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load(path):
    return json.loads((ROOT / path).read_text(encoding="utf-8"))


def verify():
    for document in [ROOT / "README.md", ROOT / "eval/README.md", *(ROOT / "docs").rglob("*.md")]:
        body = document.read_text(encoding="utf-8")
        assert all(word not in body for word in ("导师", "老师说", "老师要求", "老师指示", "老师提出")), document
    cases = load("eval/cases.json")
    panel = cases["panel"]
    assert Counter(c["scenario"] for c in panel) == dict.fromkeys(["售前", "订单", "退款", "投诉"], 20)
    assert len({c["id"] for c in panel}) == 80
    assert Counter(c["verdict"] for c in panel) == {"pass": 79, "review": 1}
    assert sum(c["legacy_verdict"] == "pass" for c in panel) == 28
    assert all(c["trace"][0]["buyer"] == c["input"] and c["checks"] for c in panel)
    rows = cases["holdout"]["results"]
    scored = [r for r in rows if r["verdict"] != "observation"]
    assert len(scored) == 24 and sum(r["verdict"] == "pass" for r in scored) == 19
    assert sum(r["strict_pass"] for r in scored) == 18
    retail = cases["retail"]["trial_results"]
    assert len(retail) == 40 and all(len(slots) == 3 for slots in retail.values())
    wins = [sum(v["reward"] == 1 for v in slots.values()) for slots in retail.values()]
    assert sum(wins) == 106 and wins.count(3) == 29
    sources = Counter(s["scoring_source"] for slots in retail.values() for s in slots.values())
    assert sources == {"codex": 23, "official_gpt_4.1": 10, "database_and_program_checks": 87}
    print("Panel 79/80 + 1 review (legacy 28/80); holdout 19/24, strict 18/24; retail 106/120, 29/40.")
    catalog = load("service/shop_products.json")
    assert sum(i["shop"] == "electronics" for i in catalog.values()) == 104
    for item in catalog.values():
        assert (ROOT / "apps/web/public" / item["image"].lstrip("/")).is_file(), item["title"]
    take = load("output/数码店买家全流程/本次业务回执.json")
    assert len(take["chapters"]) == 4 and len(take["scenes"]) == 9
    facts = {s["scene"]: s["facts"][-1] for s in take["scenes"]}
    assert all(facts[s["scene"]] == s["receipt"] for s in cases["journey"])
    order = take["transaction"]
    quote = facts["compare"]["quote"]
    refund = facts["receipt"]["refund"]
    assert facts["compare"]["order"] == order["order"] == facts["dispute"]["order"]
    assert sum(i["allocated_discount"] for i in quote["items"]) == quote["discount"] == 3000
    paid = [sum(i["unit_paid"]) for i in quote["items"]]
    assert sum(paid) == quote["paid"] == 27800
    assert refund["id"] == order["op"] and refund["amount"] == paid[0] == 20669
    assert refund["funds"] == "completed" and facts["receipt"]["kept"] == paid[1] == 7131
    route = facts["station"]["route"][0]
    assert route["parcel"] == order["package"] and route["legs"][1]["dwell_state"] == "站内超时"
    assert facts["dispute"]["ticket"]["ref"] == facts["followup"]["ref"] == order["ticket"]
    print("104 digital products; nine capture receipts; 278.00 paid, 206.69 refunded, 71.31 retained.")


if __name__ == "__main__":
    verify()
    from verify_history import verify as verify_history
    verify_history()
    from business_metrics import ARCHIVE, evaluate, read
    cohort=evaluate(read(ARCHIVE))["summary"]["all"]
    usage=cohort["service"]
    assert cohort["sessions"]==80 and cohort["turns"]==95 and usage["calls"]==311
    assert usage["total_tokens"]==2369193 and cohort["autonomous_goal_pass_pct"]==73.75
    print("Customer model receipts match 95 buyer turns. Offline cost and outcome metrics verified.")
    from refund_context_results import report, routing_report
    pairs = report()
    assert len(pairs["primary"]) == 4 and set(pairs["reverse"]) == {"R08"}
    assert all(arm["passed"] for batch in ("primary", "reverse")
               for pair in pairs[batch].values() for arm in pair.values())
    switch = pairs["boundary"]["switch"]
    assert switch["full"]["passed"] and not switch["short"]["passed"]
    print("Paired refund tests verified, including the missing size evidence after an intent switch.")
    routing = routing_report()
    assert all(result["passed"] for group in routing.values() for pair in group.values() for result in pair.values())
    for case, size in (("switch", "M"), ("mixed", "L")):
        for arm, fixed in routing["catalog"][case].items():
            assert fixed["matched_size"] == [size] and not fixed["fetched_entire_catalog"]
            assert routing["cross_intent"][case][arm]["fetched_entire_catalog"]
        experiment = routing["catalog"][case]["adaptive"]
        assert experiment["sizing_visible_initially"] == (case == "switch")
        assert experiment["expanded_in_turn"] == (case == "mixed")
    print("Per-turn tool routing and order-option lookup verified against both cross-intent buyer goals.")


    from business_metrics import calculate, peak_usd
    review = load("eval/history/store-return-review.json")
    ordinary = review["ordinary"]
    assert ordinary["registered"] == 0
    assert ordinary["ledger"] == [{"status":"canceled","amount_cents":7131,"line":"2"}]
    assert [sum(x["paid"]) for x in ordinary["quote"]] == [20669,7131]
    assert sum(x["discount"] for x in ordinary["quote"]) == 3000
    assert set(review["consultation"]) == {"advice_conflict","changed_use","insufficient"}
    assert review["buyer_and_desk_quotes_verified"]
    for label, example in review["consultation"].items():
        check = example["buyer_checks"][1]
        assert check["assessment"] == label and example["desk_checks_match"]
        assert all(any(quote in line for line in check["details"]) for quote in example["pre_purchase"])
    for label, session in review["usage"].items():
        totals = calculate(session["attempts"])
        assert dict(totals) == session["totals"] and peak_usd(totals) == session["usd_peak"]
        ids = {x["request_id"] for x in session["attempts"]}
        expected = ([r["id"] for r in ordinary["replies"]] if label == "ordinary"
                    else [review["consultation"][label]["request"]])
        assert all(i in ids for i in expected)
    print("Ordinary basket refund, canceled preview, pre-sale transcripts and per-turn usage verified.")

    baseline = load("eval/history/refund-receipt-loss-baseline.json")
    assert baseline["http_status_at_server"] == 202 and "重新发送" in baseline["notice"]
    assert len(baseline["ledger"]) == 1 and baseline["ledger"][0]["amount_cents"] == 7131
    recovered = load("eval/history/refund-receipt-loss.json")["cases"]
    assert sorted(row["mode"] for row in recovered) == ["after", "before"]
    assert len({row["order"] for row in recovered}) == len({row["operation"] for row in recovered}) == 2
    for row in recovered:
        op = row["operation"]
        assert row["refunds_before_refresh"] == int(row["mode"] == "after")
        assert row["same_key_and_fresh_key_replay"] and row["amount_cents"] == 7131
        assert row["funds_at_registration"] == "not_started" and row["funds_after_settlement"] == "completed"
        assert row["claims"] == [dict(operation_id=op, line="2", amount_cents=7131)]
        assert row["ledger"] == [dict(id=op, preview_id=row["preview"], line="2", quantity=1,
                                      amount_cents=7131, funds_status="completed")]
        assert len(row["upstream"]) == 1 and row["upstream"][0]["decision"] == "accepted"
        assert row["payment_receipt"] and row["payments"] == [dict(event_id=row["payment_receipt"])]
    for row in [baseline, *recovered]:
        usage = row["usage"]
        assert {call["input_seq"] for call in usage["attempts"]} == {1}
        totals = calculate(usage["attempts"])
        assert dict(totals) == usage["totals"] and peak_usd(totals) == usage["usd_peak"]
    print("Lost confirmation responses verified against the buyer view, unit claim and simulated payment.")

    from datetime import datetime
    from observe_conversation import cohort, conversion_windows
    study = load("eval/history/buyer-trust-conversion.json")["trust_conversion"]
    rows = study["visits"]
    assert len({row["conversation"] for row in rows}) == len(rows)
    for row in rows:
        for quote in row["quotes"]:
            quote["recorded_at"] = datetime.fromisoformat(quote["recorded_at"])
        for card in row["order_cards"]:
            if card["viewed_at"]:
                card["viewed_at"] = datetime.fromisoformat(card["viewed_at"])
    assert cohort(rows) == study["cohort"]
    window = study["windows"]["fixed_window"]
    cutoff = datetime.fromisoformat(window["as_of"])
    windows = conversion_windows(rows, window["hours"], cutoff)
    assert json.loads(json.dumps(windows, default=str)) == study["windows"]
    assert window["conversion_pct"] == 50 and study["cohort"]["paid_without_recorded_quote"] == 2
    assert any(r["order_paid"] is False and r["quotes"] for r in rows)
    print("Buyer-stage feedback and fixed-window conversion recomputed from the recorded replies, views and orders.")

    streams = {name: load("eval/history/stream-" + name + ".json")["rows"]
               for name in ("before","controlled","live","live-after")}
    assert {r["scenario"] for r in streams["live"]} == {"presale","shipment","refund","complaint"}
    assert [r["scenario"] for r in streams["live-after"]] == ["shipment"]
    for rows in streams.values():
        for r in rows:
            assert r["first_progress_ms"] == r["progress"][0]["ms"] < r["final_ms"]
            assert r["first_to_final_ms"] == r["final_ms"] - r["first_progress_ms"]
            assert not r["partial_visible"] and r["reply_seq"] > 0 and r["reply"]
            assert dict(calculate(r["calls"])) == r["known_usage"]
            assert all(c["first_delta_ms"] is None or 0 <= c["first_delta_ms"] <= c["duration_ms"]
                       for c in r["calls"])
    old = next(r for r in streams["before"] if r["scenario"] == "late_delivery")
    assert old["progress_end_ms"] < old["final_ms"]
    for r in streams["controlled"] + streams["live-after"]:
        assert r["progress_end_ms"] == r["final_ms"]
    controlled = {r["scenario"]:r for r in streams["controlled"]}
    assert set(controlled) == {"slow","retry","exhausted","late_delivery"}
    for label, last in (("retry","stop"),("exhausted","interrupted")):
        r = controlled[label]
        assert [c["outcome"] for c in r["calls"]] == ["interrupted",last]
        assert any("恢复" in p["text"] or "中断" in p["text"] for p in r["progress"])
    assert "消息已保留" in controlled["exhausted"]["reply"]
    print("Edge progress timings, streamed model receipts and delayed delivery verified.")

    activity = {r["scenario"]:r for r in load("eval/history/tool-activity.json")["rows"]}
    assert set(activity) == set(controlled) | {"tool_lookup","tool_error","tool_fallback"}
    for name in ("tool_lookup","tool_error","tool_fallback"):
        row = activity[name]
        receipt = next(s for s in row["checks_performed"] if s["tool"] == "get_shipment")
        assert receipt["failed"] == (name == "tool_error") and "E-1001" in receipt["subject"]
        final_state = "未完成" if receipt["failed"] else "已返回"
        def first_seen(state):
            return next(p["ms"] for p in row["progress"] if any(state in s and "get_shipment" in s
                        and "E-1001" in s for s in p["steps"]))
        assert first_seen("执行中") < first_seen(final_state) < row["final_ms"] == row["progress_end_ms"]
        if not receipt["failed"]:
            assert "E-101" in receipt["note"]
    shipment = load("eval/history/activity-shipment.json")["rows"][0]
    assert any(p["ms"] < shipment["final_ms"] and any("get_shipment" in s and "E-101" in s
               for s in p["steps"]) for p in shipment["progress"])
    print("Live shipment receipt and browser-visible running, failed and polling states verified.")

    from resolution_metrics import panel
    from check_resolution import verify as verify_resolution
    resolution = load("eval/history/resolution.json")
    assert resolution["panel"] == panel()
    verify_resolution(resolution["lifecycle"])
    print("Resolution audited per frozen goal and checked against buyer, desk and payment receipts.")

    from check_replacement_resolution import verify as verify_replacement, verify_live
    verify_replacement(load("eval/history/replacement-resolution.json"))
    live = load("eval/history/replacement-intake-live.json")
    verify_live(live)
    before = load("eval/history/replacement-intake-before.json")["intake"]
    assert before["prompt"] == live["intake"]["prompt"] and before["ticket_ledger"] == []
    assert before["kind"] == "refund" and calculate(before["calls"])["total_tokens"] == 8482
    print("Replacement promises, original parcel, unrelated and unregistered numbers checked against carrier receipts.")
    delivered = load("eval/history/replacement-delivery.json")
    verify_replacement(delivered)
    browser = delivered["browser"]
    assert "等待仓库发货" in browser["reserved"] and "运输中" in browser["transit"]
    assert "已签收" in browser["delivered"] and "南山站" in browser["map"]
    trial = load("eval/history/replacement-intake-scoped.json")
    verify_live(trial)
    assert trial["intake"]["prompt"] == live["intake"]["prompt"]
    for evidence in (live,trial):
        assert {"get_order","get_shipment","handoff"} <= {x["tool"] for x in evidence["intake"]["checks"] if not x["failed"]}
    baseline, scoped = (calculate(r["intake"]["calls"]) for r in (live,trial))
    assert round(100*(1-scoped["total_tokens"]/baseline["total_tokens"]),2) == 11.45
    assert round(100*(peak_usd(scoped)/peak_usd(baseline)-1),2) == 18.17
    print("Complaint replacement, buyer tracking and comparable intake token receipts verified.")
    from check_tool_timeouts import verify as verify_timeouts
    verify_timeouts(load("eval/history/tool-timeouts.json"))
    print("Buyer order tracking and refund policy reads recovered from database timeouts; partial handoff verified.")
