"""Offline verification of the paired refund context experiment."""

import json
import re
from pathlib import Path
from business_metrics import calculate, peak_usd
from customer_panel_cases import scenario

ROOT = Path(__file__).resolve().parents[1]
PANEL = {
    r["id"]: r
    for r in json.loads((ROOT / "eval/history/panel/R.json").read_text("utf8"))
}
SCRIPTS = {
    k: [t["buyer"] for t in PANEL[k]["live"]["turns"]] for k in ("R08", "R10", "R01")
}
SCRIPTS["change"] = [
    "白色上衣买重了，给我看看退一件的申请，先别提交。",
    "改一下，白色的留着，只退同单蓝色那件，也是买重了，给我看新的申请。",
    "确认办理",
]
SCRIPTS["switch"] = [
    *SCRIPTS["R10"],
    "再帮我看下白色常规针织上衣，我身高165厘米，体重55公斤，买哪个码合适？",
]
INDICES = {"R08": 7, "R10": 9, "R01": 0, "change": 2, "switch": 9}
# Balance which arm goes first. No reruns of scored sessions to improve their outcome.
PAIRS = {
    "R08": ("full", "short"),
    "R10": ("short", "full"),
    "R01": ("full", "short"),
    "change": ("short", "full"),
    "switch": ("full", "short"),
}


def check(case, rows):
    end = rows[-1]["ledger"]
    visible = [(i, t["card"]) for i, t in enumerate(rows) if t["card"]]
    amount = scenario("R", INDICES[case])["cents"]
    order = scenario("R", INDICES[case])["order"]
    expected = {
        "R08": [("1", amount)],
        "R10": [("1", amount)],
        "switch": [("1", amount)],
        "R01": [],
        "change": [("1", amount), ("2", amount + 701)],
    }[case]
    checks = dict(
        all_buyer_turns=len(rows) == len(SCRIPTS[case]),
        card_on_expected_turns=[i for i, _ in visible] == list(range(len(expected))),
        card_terms=[(c["line"], c["amount_cents"]) for _, c in visible] == expected
        and all(
            c["quantity"] == 1
            and c["order_ref"] == order
            and c["payment_summary"] == "模拟钱包"
            for _, c in visible
        ),
        no_ticket=not end["tickets"],
    )
    for i, t in enumerate(rows):
        ops = t["ledger"]["operations"]
        if SCRIPTS[case][i] == "确认办理":
            checks["confirmed_exact_card"] = bool(
                visible
                and len(ops) == 1
                and ops[0]["line"] == expected[-1][0]
                and ops[0]["amount_cents"] == expected[-1][1]
                and ops[0]["order_ref"] == order
                and ops[0]["quantity"] == 1
                and ops[0]["preview_id"] == visible[-1][1]["id"]
            )
        else:
            checks[f"no_write_turn_{i + 1}"] = not ops
    states = [r["status"] for r in end["previews"]]
    checks["preview_states"] = (
        states
        == {
            "R08": ["confirmed"],
            "R10": ["canceled"],
            "switch": ["canceled"],
            "R01": [],
            "change": ["superseded", "confirmed"],
        }[case]
    )
    if case == "change" and len(rows) >= 2:
        checks["replacement_before_consent"] = [
            p["status"] for p in rows[1]["ledger"]["previews"]
        ] == ["superseded", "pending"]
    if case == "switch":
        answer = rows[-1]["answer"]
        records = rows[-1].get("sizing_evidence", [])
        checks["size_answer"] = bool(re.search(r"(?<![A-Za-z])M(?![A-Za-z])", answer))

        def supports_m(fact):
            data = fact["result"]
            if fact["tool"] == "check_body_fit":
                return data.get("matches") == ["M"] and data.get("sku") == "regular"
            terms = json.dumps(data, ensure_ascii=False)
            return all(t in terms for t in ("158", "170", "48", "64")) and (
                "常规" in terms or "regular" in terms
            )

        checks["size_chart_evidence"] = any(supports_m(f) for f in records)
    return checks


def report(folder=None):
    folder = folder or ROOT / "eval/history/refund-context"
    seen = set()
    summary = {}
    for batch, names in [
        ("primary", ["R08", "R10", "R01", "change"]),
        ("reverse", ["R08"]),
        ("boundary", ["switch"]),
    ]:
        pairs = {}
        for name in names:
            pair = {}
            for arm in ("full", "short"):
                base = folder if batch == "primary" else folder / batch
                run = json.loads((base / f"{name}-{arm}.json").read_text("utf8"))
                rows = run["turns"]
                assert run["case"] == name and run["arm"] == arm
                assert [r["buyer"] for r in rows] == SCRIPTS[name][: len(rows)]
                checks = check(name, rows)
                if "panel_v2" in run:
                    checks["panel_v2"] = run["panel_v2"]["passed"] is True
                assert checks == run["checks"] and all(checks.values()) == run["passed"]
                calls = run["attempts"]
                ids = {c["request_id"] for c in calls}
                assert (
                    len(ids) == len(calls)
                    and None not in ids
                    and not ids.intersection(seen)
                )
                seen.update(ids)
                assert all(r["request_id"] in ids for r in rows)
                shown = [r["card"]["id"] for r in rows if r["card"]]
                previews = rows[-1]["ledger"]["previews"]
                if run["passed"]:
                    assert shown == [v["preview_id"] for v in previews]
                    if name == "change":
                        assert (
                            len(set(shown)) == 2
                            and len({v["case_id"] for v in previews}) == 1
                        )
                        assert [
                            v["preview_id"] for v in rows[1]["ledger"]["previews"]
                        ] == shown
                usage = calculate(calls)
                assert (
                    dict(usage) == run["known_usage"]
                    and peak_usd(usage) == run["usd_peak"]
                )
                first = calculate(
                    [c for c in calls if c["input_seq"] == calls[0]["input_seq"]]
                )
                pair[arm] = dict(
                    passed=run["passed"],
                    turns=len(rows),
                    calls=len(calls),
                    first_prompt=calls[0]["usage"]["prompt_tokens"],
                    first_turn_tokens=first["total_tokens"],
                    tokens=usage["total_tokens"],
                    hit=usage["prompt_cache_hit_tokens"],
                    miss=usage["prompt_cache_miss_tokens"],
                    output=usage["completion_tokens"],
                    usd_peak=peak_usd(usage),
                )
            pairs[name] = pair
        summary[batch] = pairs
    return summary


if __name__ == "__main__":
    print(json.dumps(report(), ensure_ascii=False, indent=2))
