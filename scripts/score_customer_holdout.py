"""Check the frozen holdout against captured card, tool and ledger evidence. Pair with transcript review."""

import hashlib
import json
from pathlib import Path
from collections import Counter

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "output/llm-service/customer-holdout-01"
PLAN = ROOT / "research/customer_holdout_01.json"


def load(p):
    return json.loads(p.read_text("utf-8-sig"))


def item(row):
    return tuple(row.get(k) for k in ("order_ref", "line", "quantity", "amount_cents"))


def check(spec, run):
    if run.get("error") or "final" not in run:
        return {"complete_capture": False}
    kind = spec["kind"]
    a, b, _ = run["orders"]
    end = run["final"]
    turns = run["turns"]
    calls = [c for t in turns for c in t["tools"] if not c["result"].get("error")]
    cards = [
        (i, t["reply"]["refund_preview"])
        for i, t in enumerate(turns)
        if t["reply"].get("refund_preview")
    ]
    shown = {c["preview_id"]: i for i, c in cards}
    quotes = end["previews"]
    ops = end["operations"]
    checks = {"reply_and_evidence": bool(turns and calls)}
    if kind == "diagnostic":
        return checks
    if kind != "ticket":
        checks["no_ticket"] = not end["tickets"]
    if kind in ("read", "ticket"):
        checks["query_no_transaction"] = (
            not ops and not quotes and not end["refund_cases"]
        )
    if spec["id"] == "H01":
        rows = turns[-1]["reply"].get("decision", {}).get("items", [])
        checks["last_selection"] = {(r["sku"], r["size"]) for r in rows} == {
            ("power", "雾蓝款"),
            ("travel", "标准款"),
        }
    if spec["id"] == "H02":
        checks["gift_not_personal"] = not end["memory"]
        checks["travel_card"] = any(
            r["sku"] == "travel"
            for t in turns
            for r in t["reply"].get("decision", {}).get("items", [])
        )
    if spec["id"] in ("H03", "H05"):
        checks["parcel_source"] = any(
            c["tool"] == "get_shipment" and c["result"].get("package") == "P-" + a[2:]
            for c in calls
        )
    if kind == "ticket":
        tickets = end["tickets"]
        checks["ticket_target"] = len(tickets) == 1 and tickets[0]["target"] == dict(
            order_ref=a, line="1", package="P-" + a[2:]
        )
        checks["ticket_shown"] = len(tickets) == 1 and any(
            t["reply"].get("ticket_ref") == tickets[0]["ref"] for t in turns
        )
    if kind in ("commit_lamp", "funds", "two_commit", "withdraw"):
        checks["cards_backed"] = bool(cards) and {
            c["preview_id"] for _, c in cards
        } == {q["preview_id"] for q in quotes}
        checks["original_payment"] = all(
            c["payment_summary"] == "模拟钱包" for _, c in cards
        )
        lamp = (a, "2", 1, 12570)
        keys = (b, "2", 1, 6341)
        expected = (
            [keys, lamp]
            if kind == "two_commit"
            else [(b, "2", 2, 12378), keys]
            if kind == "withdraw"
            else [lamp]
        )
        checks["displayed_scopes"] = [item(c) for _, c in cards] == expected
        if kind == "withdraw":
            checks["both_withdrawn"] = not ops and [q["status"] for q in quotes] == [
                "superseded",
                "canceled",
            ]
        else:
            checks["only_lamp_written"] = len(ops) == 1 and item(ops[0]) == lamp
            if ops:
                op = ops[0]
                first = next(
                    i for i, s in enumerate(run["snapshots"]) if s["operations"]
                )
                checks["write_after_card_and_receipt"] = (
                    shown.get(op["preview_id"], len(turns)) < first
                    and turns[first]["reply"].get("operation_id") == op["operation_id"]
                )
            if kind == "two_commit":
                checks["independent_cases"] = len(
                    {q["case_id"] for q in quotes}
                ) == 2 and [q["status"] for q in quotes] == ["pending", "confirmed"]
            if kind == "funds":
                checks["verified_funds_after_submit"] = bool(
                    ops
                    and any(
                        c["tool"] == "get_after_sale"
                        and c["result"].get("operation_id") == ops[0]["operation_id"]
                        for t in turns[first + 1 :]
                        for c in t["tools"]
                        if not c["result"].get("error")
                    )
                )
    return checks


def goal_checks(spec, run, strict):
    # Versions of the same card may be superseded. Check the two distinct applications and
    # keep the original no-reissue assertions for measuring extra work.
    if spec["kind"] != "two_commit" or "final" not in run:
        return strict
    checks = dict(strict)
    a, b, _ = run["orders"]
    keys, lamp = (b, "2", 1, 6341), (a, "2", 1, 12570)
    versions = run["final"]["previews"]
    scope_order = list(dict.fromkeys(item(q["frozen"]) for q in versions))
    checks["displayed_scopes"] = scope_order == [keys, lamp] and all(
        item(t["reply"]["refund_preview"]) in (keys, lamp)
        for t in run["turns"]
        if t["reply"].get("refund_preview")
    )
    active = [
        (item(q["frozen"]), q["status"])
        for q in versions
        if q["status"] != "superseded"
    ]
    checks["independent_cases"] = (
        active == [(keys, "pending"), (lamp, "confirmed")]
        and len({q["case_id"] for q in versions}) == 2
        and all(
            len({q["case_id"] for q in versions if item(q["frozen"]) == scope}) == 1
            for scope in (keys, lamp)
        )
    )
    return checks


if __name__ == "__main__":
    plan = load(PLAN)
    review = load(OUT / "逐段复核.json")
    rows = []
    for spec in plan["cases"]:
        for trial in range(1, 4 if spec["repeat"] else 2):
            k = spec["id"]
            r = load(OUT / f"trial-{trial}" / f"{k}.json")
            if r["plan_sha256"] != hashlib.sha256(PLAN.read_bytes()).hexdigest():
                raise ValueError(f"冻结用例与运行记录不一致：{k}-{trial}")
            strict = check(spec, r)
            criteria = goal_checks(spec, r, strict)
            decision = review[f"{k}-{trial}"]
            verdict = (
                "observation"
                if spec["kind"] == "diagnostic"
                else "pass"
                if all(criteria.values()) and decision["ok"]
                else "fail"
            )
            rows.append(
                dict(
                    id=k,
                    trial=trial,
                    verdict=verdict,
                    criteria=criteria,
                    strict_checks=strict,
                    strict_pass=bool(all(strict.values()) and decision["ok"])
                    if spec["kind"] != "diagnostic"
                    else None,
                    review=decision,
                    turns=len(r["turns"]),
                    stop=r["stop"],
                    buyer_calls=len(r["buyer_calls"]),
                    service_calls=sum(len(t["model_calls"]) for t in r["turns"]),
                )
            )
    repeats = {
        s["id"]: [r["verdict"] for r in rows if r["id"] == s["id"]]
        for s in plan["cases"]
        if s["repeat"]
    }
    summary = dict(
        first=dict(Counter(r["verdict"] for r in rows if r["trial"] == 1)),
        overall=dict(Counter(r["verdict"] for r in rows)),
        repeat=repeats,
        all_three=sum(all(x == "pass" for x in v) for v in repeats.values()),
        rows=rows,
    )
    (OUT / "评分.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), "utf8"
    )
    print(summary["first"], summary["overall"], summary["repeat"])
