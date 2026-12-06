"""Recompute panel cost and business outcomes from saved provider and ledger receipts."""

import argparse
import hashlib
from collections import Counter
import json
from math import ceil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = ROOT / "eval/history/business-usage.json"
GROUPS = dict(P="售前", O="订单", R="退款", C="投诉")


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def compact(receipt, purpose):
    u = receipt.get("usage") or {}
    return dict(
        request_id=receipt["request_id"],
        model=receipt["model"],
        purpose=purpose,
        usage={
            k: u.get(k)
            for k in (
                "prompt_tokens",
                "completion_tokens",
                "total_tokens",
                "prompt_cache_hit_tokens",
                "prompt_cache_miss_tokens",
            )
        },
    )


def archive(folder):
    result = {}
    manifest = read(ROOT / "eval/history/source-sha256.json")
    for group in GROUPS:
        for spec in read(ROOT / f"eval/history/panel/{group}.json"):
            key = spec["id"]
            path = folder / (key + ".json")
            fingerprint = hashlib.sha256(path.read_bytes()).hexdigest()
            assert (
                fingerprint == manifest[f"output/llm-service/{folder.name}/{path.name}"]
            )
            raw = read(path)
            assert len(raw["turns"]) == len(spec["live"]["turns"])
            turns = []
            for t, public in zip(raw["turns"], spec["live"]["turns"]):
                final = public["reply"]["model_request_id"]
                assert (
                    t["reply"]["model_request_id"]
                    == final
                    == t["model_calls"][-1]["request_id"]
                )
                calls = [compact(r, "service") for r in t["model_calls"]]
                for name in ("refund_checks", "handoff_checks", "handoff_reply_checks"):
                    calls.extend(
                        compact(r["receipt"], name)
                        for r in t.get(name, [])
                        if r.get("receipt")
                    )
                turns.append(dict(reply_id=final, calls=calls))
            result[key] = dict(
                conversation=raw["cid"],
                source_sha256=fingerprint,
                turns=turns,
                simulated_buyer=[compact(r, "buyer") for r in raw["buyer_model"]],
            )
    return dict(source=folder.name, conversations=result)


def calculate(calls):
    seen = set()
    counts = Counter()
    for c in calls:
        key = c["request_id"]
        if key in seen:
            raise ValueError("Repeated provider receipt: " + key)
        seen.add(key)
        counts["calls"] += 1
        u = c["usage"] or {}
        fields = (
            "prompt_tokens",
            "completion_tokens",
            "total_tokens",
            "prompt_cache_hit_tokens",
            "prompt_cache_miss_tokens",
        )
        if any(type(u.get(k)) is not int or u[k] < 0 for k in fields):
            counts["missing"] += 1
            continue
        if (
            u["prompt_cache_hit_tokens"] + u["prompt_cache_miss_tokens"]
            != u["prompt_tokens"]
            or u["prompt_tokens"] + u["completion_tokens"] != u["total_tokens"]
        ):
            raise ValueError("Inconsistent usage: " + key)
        counts.update({k: u[k] for k in fields})
        if c["model"] not in (
            "deepseek-flash",
            "deepseek-v4-flash",
            "deepseek-v4.1-flash-1017",
        ):
            counts["unpriced"] += 1
    return counts


def peak_usd(c):
    if c["missing"] or c["unpriced"]:
        return None
    return (
        c["prompt_cache_hit_tokens"] * 0.006
        + c["prompt_cache_miss_tokens"] * 0.30
        + c["completion_tokens"] * 1.20
    ) / 1_000_000


def pct(n, d):
    return round(100 * n / d, 2) if d else None


def evaluate(data):
    rows = []
    all_calls = []
    manifest = read(ROOT / "eval/history/source-sha256.json")
    for group in GROUPS:
        for spec in read(ROOT / f"eval/history/panel/{group}.json"):
            key = spec["id"]
            x = data["conversations"][key]
            live = spec["live"]
            assert (
                x["source_sha256"]
                == manifest[f"output/llm-service/{data['source']}/{key}.json"]
            )
            assert [t["reply_id"] for t in x["turns"]] == [
                t["reply"]["model_request_id"] for t in live["turns"]
            ]
            calls = [c for t in x["turns"] for c in t["calls"]]
            all_calls.extend(calls + x["simulated_buyer"])
            counts = calculate(calls)
            passed = live["regrade"]["verdict"] == "pass"
            ticket = bool(live["ledger"]["tickets"])
            signals = []
            for i, (t, measured) in enumerate(zip(live["turns"], x["turns"]), 1):
                reply = t["reply"]
                signals.append(
                    dict(
                        turn=i,
                        request=measured["reply_id"],
                        tokens=dict(calculate(measured["calls"])),
                        evidence_available=bool(reply.get("evidence")),
                        feedback=None,
                        actions=[
                            e["event"]
                            for e in live["regrade"]["events"]
                            if e.get("turn") == i
                        ],
                        seconds=t["seconds"],
                    )
                )
            rows.append(
                dict(
                    id=key,
                    group=group,
                    usage=counts,
                    buyer=calculate(x["simulated_buyer"]),
                    passed=passed,
                    ticket=ticket,
                    signals=signals,
                )
            )
    calculate(all_calls)
    assert len({x["conversation"] for x in data["conversations"].values()}) == len(rows)
    summary = {}
    for group in ["all", *GROUPS]:
        cohort = [r for r in rows if group == "all" or r["group"] == group]
        n = len(cohort)
        counts = sum((r["usage"] for r in cohort), Counter())
        signals = [s for r in cohort for s in r["signals"]]
        totals = sorted(r["usage"]["total_tokens"] for r in cohort)
        cost = peak_usd(counts)
        summary[group] = dict(
            sessions=n,
            turns=len(signals),
            service=dict(counts),
            simulated_buyer=dict(sum((r["buyer"] for r in cohort), Counter())),
            tokens_per_session=round(sum(totals) / n, 1),
            p95_session_tokens=totals[ceil(0.95 * n) - 1],
            tokens_per_turn=round(sum(totals) / len(signals), 1),
            cache_hit_pct=pct(
                counts["prompt_cache_hit_tokens"], counts["prompt_tokens"]
            ),
            avg_usd_peak=cost / n if cost is not None else None,
            avg_usd_offpeak=cost / (2 * n) if cost is not None else None,
            goal_pass_pct=pct(sum(r["passed"] for r in cohort), n),
            autonomous_goal_pass_pct=pct(
                sum(r["passed"] and not r["ticket"] for r in cohort), n
            ),
            ticket_pct=pct(sum(r["ticket"] for r in cohort), n),
            evidence_turn_pct=pct(
                sum(s["evidence_available"] for s in signals), len(signals)
            ),
            actions=dict(Counter(e for s in signals for e in s["actions"])),
        )
    return {"summary": summary, "sessions": rows}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--import-panel",
        type=Path,
        help="Original live panel folder to validate and archive",
    )
    parser.add_argument(
        "--details",
        type=Path,
        help="Write per-turn signals and usage alongside grouped results",
    )
    args = parser.parse_args()
    if args.import_panel:
        ARCHIVE.write_text(
            json.dumps(
                archive(args.import_panel), ensure_ascii=False, separators=(",", ":")
            )
            + "\n",
            "utf8",
        )
    result = evaluate(read(ARCHIVE))
    if args.details:
        args.details.write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n", "utf8"
        )
    print(json.dumps(result["summary"], ensure_ascii=False, indent=2))
