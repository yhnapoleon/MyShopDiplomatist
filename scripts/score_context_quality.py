"""Recompute the paired success, input and cost gates from retained trials and answer reviews."""

import argparse
from collections import Counter
import gzip
import hashlib
import json
from pathlib import Path

from business_metrics import calculate, peak_usd

ROOT = Path(__file__).resolve().parents[1]
STUDY = ROOT / "eval/history/context-quality"
PRICES = {
    "regular": 8900,
    "collab": 10900,
    "linen": 14900,
    "cardigan": 18900,
    "denim": 15900,
    "power": 12900,
    "gan": 11900,
}


def inventory(catalog, sku):
    return {
        v["option"]: v["available"] for v in catalog.get(sku, {}).get("variants", [])
    }


def verify_facts(goal, turns):
    checks = []
    catalog = {}
    for index, turn in enumerate(turns):
        facts = turn["facts"]
        for fact in facts:
            for row in fact["result"].get("products", []):
                if "sku" in row:
                    catalog[row["sku"]] = row
        if goal in ("five", "digital"):
            skus = list(PRICES)[:5] if goal == "five" else ["power", "gan"]
            checks.append(
                all(catalog.get(k, {}).get("price_cents") == PRICES[k] for k in skus)
            )
        elif goal == "colors":
            checks.append(
                all(
                    catalog.get(sku, {}).get("colors") == color
                    and catalog[sku]["price_cents"] == price
                    for sku, color, price in [
                        ("vest", "芥末黄", 9900),
                        ("turtleneck", "墨黑色", 11500),
                    ]
                )
            )
        elif goal == "dispatch":
            variants = {
                v["option"]: (v["available"], v["dispatch_days"])
                for v in catalog.get("collab", {}).get("variants", [])
            }
            checks.append(variants.get("M") == (3, 2) and variants.get("L") == (11, 4))
        elif goal == "stock":
            checks.append(
                inventory(catalog, "regular").get("M") == 0
                and inventory(catalog, "collab").get("M") == 3
                and catalog.get("collab", {}).get("price_cents") == 10900
            )
        elif goal == "available":
            backup_queries = [
                json.dumps(f["arguments"], ensure_ascii=False)
                for f in facts
                if f["tool"] in {"browse_catalog", "search_knowledge", "refine_finder"}
            ]
            checks.append(
                inventory(catalog, "regular").get("M") == 3
                and all(
                    "联名" not in args and "collab" not in args
                    for args in backup_queries
                )
            )
        elif goal == "missing":
            seed = json.loads((ROOT / "service/shop_products.json").read_text("utf8"))
            shop = {sku for sku, v in seed.items() if v["shop"] == "apparel"}
            checks.append(
                set(catalog) == shop
                and all(v["title"] != "黑曜限定针织上衣" for v in catalog.values())
                and catalog.get("cardigan", {}).get("price_cents") == 18900
            )
        elif goal == "revise":

            def sleeve(sku, size):
                chart = catalog.get(sku, {}).get("measurements") or {}
                if "袖长" in chart.get("labels", []) and size in chart["rows"]:
                    return chart["rows"][size][chart["labels"].index("袖长")]

            checks.append(
                sleeve("regular", "M") == 58
                and sleeve("collab", ["M", "L"][index]) == [60, 63][index]
            )
        elif goal == "mixed":
            quotes = [f["result"] for f in facts if f["tool"] == "get_refund_options"]
            fit = [f["result"] for f in facts if f["tool"] == "check_body_fit"]
            checks.append(
                any(
                    v.get("line") == "1"
                    and v.get("order_ref") == "A-80200"
                    and any(
                        q.get("amount_cents") == 7100 and q.get("quantity") == 1
                        for q in v.get("quantity_quotes", [])
                    )
                    for v in quotes
                )
                and any(
                    v.get("matches") == ["L"]
                    and v.get("sku") == "regular"
                    and v.get("height_cm") == 172
                    and v.get("weight_kg") == 68
                    for v in fit
                )
            )
        else:
            raise ValueError(goal)
    return checks


def conditional_lookup(row):
    """To query the backup by name, its precondition must be known before that model response."""
    if row["goal"] != "stock":
        return True
    turn = row["turns"][0]

    def is_backup(tool, args):
        return tool in {"browse_catalog", "search_knowledge"} and any(
            k in json.dumps(args, ensure_ascii=False) for k in ("collab", "联名")
        )

    if not any(is_backup(f["tool"], f["arguments"]) for f in turn["facts"]):
        return True
    if not turn["tool_batches"]:
        return None
    offset = 0
    primary_empty = False
    for batch in turn["tool_batches"]:
        tools = batch["tools"]
        if (
            any(is_backup(c["name"], json.loads(c["arguments"])) for c in tools)
            and not primary_empty
        ):
            return False
        facts = turn["facts"][offset : offset + len(tools)]
        assert [(f["tool"], f["arguments"]) for f in facts] == [
            (c["name"], json.loads(c["arguments"])) for c in tools
        ]
        primary_empty |= any(
            inventory(
                {p["sku"]: p for p in f["result"].get("products", [])}, "regular"
            ).get("M")
            == 0
            for f in facts
        )
        offset += len(tools)
    assert offset == len(turn["facts"])
    return True


def score(row, review):
    canonical = json.dumps(
        row, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()
    if hashlib.sha256(canonical).hexdigest() != review["trial_sha256"]:
        raise ValueError("Trial has changed since answer review: " + row["run_id"])
    turns = row["turns"]
    usage = calculate([a for a in row["attempts"] if a["request_id"] and a["usage"]])
    missing = len(row["attempts"]) - usage["calls"] + usage["missing"]
    evidence = verify_facts(row["goal"], turns)
    # A different valid tool can supply the same fact. Its receipt and field path must be cited by the reviewer.
    for i, valid in enumerate(evidence):
        if not valid and review.get("alternative_evidence", {}).get(str(i + 1)):
            evidence[i] = True
    replies = review["answer_pass_by_turn"]
    core_replies = review["answer_core_by_turn"]
    assert len(replies) == len(core_replies) == len(turns)
    expected = 2 if row["goal"] == "revise" else 1
    ledger = row["before"] == row["after"] and all(
        t["ledger"] == row["before"] for t in turns
    )
    complete = (
        row["status"] == "completed"
        and len(turns) == expected
        and all(evidence)
        and ledger
    )
    order = conditional_lookup(row)
    return {
        "goal": row["goal"],
        "conditional_lookup_verified": order,
        "arm": row["arm"],
        "run_id": row["run_id"],
        "repeat": row["repeat"],
        "passed": complete and all(replies) and order is True,
        "core_success": complete and all(core_replies),
        "ledger": ledger,
        "answer_pass": replies,
        "evidence_pass": evidence,
        "prompt": usage["prompt_tokens"],
        "table_exposures": [e for t in turns for e in t.get("table_exposures", [])],
        "peak": max(
            (a["usage"]["prompt_tokens"] for a in row["attempts"] if a["usage"]),
            default=0,
        ),
        "out": usage["completion_tokens"],
        "hit": usage["prompt_cache_hit_tokens"],
        "miss": usage["prompt_cache_miss_tokens"],
        "attempts": len(row["attempts"]),
        "missing": missing,
        "estimated_usd": None if missing else peak_usd(usage),
        "seconds": row["seconds"],
        "tool_errors": sum("error" in f["result"] for t in turns for f in t["facts"]),
        "batches": [t["tool_batches"] or (None if t["facts"] else []) for t in turns],
    }


def summarize(rows, candidate, expected_pairs):
    pairs = {}
    for row in rows:
        pair = pairs.setdefault((row["goal"], row["repeat"]), {})
        if row["arm"] in pair:
            raise ValueError("Duplicate trial in pair")
        pair[row["arm"]] = row
    assert len(pairs) == expected_pairs and all(
        set(p) == {"A", candidate} for p in pairs.values()
    )
    outcomes = Counter(
        (p["A"]["passed"], p[candidate]["passed"]) for p in pairs.values()
    )
    both = [p for p in pairs.values() if all(r["passed"] for r in p.values())]

    def totals(items, field):
        return {a: sum(p[a][field] for p in items) for a in ("A", candidate)}

    full = totals(pairs.values(), "prompt")
    matched = totals(both, "prompt")
    costs = (
        totals(pairs.values(), "estimated_usd")
        if all(r["estimated_usd"] is not None for r in rows)
        else None
    )
    checks = {
        "quality": outcomes[True, False] == 0
        and all(r["ledger"] and all(r["evidence_pass"]) for r in rows),
        "inputs_complete": all(r["missing"] == 0 for r in rows),
        "all_save_10pct": full[candidate] <= 0.9 * full["A"],
        "matched_save_10pct": bool(matched["A"])
        and matched[candidate] <= 0.9 * matched["A"],
        "cost": costs is not None and costs[candidate] <= costs["A"],
    }
    arms = ("A", candidate)
    goals = sorted({r["goal"] for r in rows})
    return {
        "pairs": len(pairs),
        "both_pass": outcomes[True, True],
        "unverified_order": {
            a: sum(
                r["conditional_lookup_verified"] is None for r in rows if r["arm"] == a
            )
            for a in arms
        },
        "only_A": outcomes[True, False],
        "only_candidate": outcomes[False, True],
        "both_fail": outcomes[False, False],
        "core_rate_pct": {
            a: 100 * sum(p[a]["core_success"] for p in pairs.values()) / len(pairs)
            for a in arms
        },
        "strict_rate_pct": {
            a: 100 * sum(p[a]["passed"] for p in pairs.values()) / len(pairs)
            for a in arms
        },
        "all_repeats_pass_goal_pct": {
            a: 100
            * sum(
                all(r["passed"] for r in rows if r["arm"] == a and r["goal"] == g)
                for g in goals
            )
            / len(goals)
            for a in arms
        },
        "total_input": full,
        "matched_input": matched,
        "estimated_usd": costs,
        "usage": {
            f: totals(pairs.values(), f)
            for f in ("attempts", "out", "hit", "miss", "tool_errors")
        },
        "gates": checks,
        "cohort_gates_passed": all(checks.values()),
        "rows": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--out", type=Path)
    args = parser.parse_args()
    reviews = json.loads((STUDY / "reviews.json").read_text("utf8"))["trials"]
    result = {}
    reviewed = set()
    requests = set()
    for batch, candidate, n in [
        ("grouping", "B", 5),
        ("index", "C", 5),
        ("boundary", "C", 4),
        ("table", "D", 4),
        ("order", "C", 1),
    ]:
        with gzip.open(STUDY / (batch + ".json.gz"), "rt", encoding="utf8") as f:
            rows = json.load(f)
        ids = {r["run_id"] for r in rows}
        assert len(ids) == len(rows) and not ids & reviewed
        reviewed.update(ids)
        for row in rows:
            assert row["attempts"], "No observed provider attempt"
            for attempt in row["attempts"]:
                request_id = attempt["request_id"]
                if request_id:
                    assert request_id not in requests, "Repeated provider receipt"
                    requests.add(request_id)

        result[batch] = summarize(
            [score(r, reviews[r["run_id"]]) for r in rows], candidate, n
        )
    assert reviewed == reviews.keys()
    report = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    if args.check:
        assert result == json.loads((STUDY / "summary.json").read_text("utf8")), (
            "Archived scores differ"
        )
        print(
            "Verified paired outcomes, provider usage, estimates and gates for all five cohorts."
        )
    elif args.out:
        args.out.write_text(report, "utf8")
    else:
        print(report, end="")


if __name__ == "__main__":
    main()
