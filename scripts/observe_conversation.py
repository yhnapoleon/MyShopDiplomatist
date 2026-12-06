"""Export a conversation's ordered buyer signals and customer-model receipts. Uses SERVICE_DATABASE_URL."""

import argparse
from datetime import datetime, timedelta
import json
import os
from uuid import UUID

import psycopg
from psycopg.rows import dict_row
from business_metrics import calculate, peak_usd


def observe(db, cid):
    turns = db.execute(
        """SELECT id,input_seq,status,attempts FROM turn WHERE conversation_id=%s
                          ORDER BY input_seq""",
        (cid,),
    ).fetchall()
    by_seq = {t["input_seq"]: t for t in turns}
    seen_calls = set()
    all_receipts = []
    missing = 0
    for t in turns:
        calls = db.execute(
            """SELECT model,request_id,usage,outcome,
                   extract(epoch FROM first_delta_at-started_at)::float AS first_delta_seconds,
                   extract(epoch FROM finished_at-started_at)::float AS duration_seconds
                   FROM turn_model_observation WHERE turn_id=%s ORDER BY started_at""",
            (t["id"],),
        ).fetchall()
        t["model_attempts"] = calls
        known_turn_calls = []
        for c in calls:
            if not c["request_id"] or c["usage"] is None:
                missing += 1
            elif c["request_id"] not in seen_calls:
                seen_calls.add(c["request_id"])
                all_receipts.append(c)
                known_turn_calls.append(c)
        known_turn = calculate(known_turn_calls)
        t["known_usage"] = dict(known_turn)
        t["unknown_usage_attempts"] = (
            sum(not c["request_id"] or c["usage"] is None for c in calls)
            + known_turn["missing"]
        )
    visit = db.execute(
        "SELECT order_ref,shopping_brief FROM store_visit WHERE conversation_id=%s",
        (cid,),
    ).fetchone()
    checkout_seq = ((visit or {}).get("shopping_brief") or {}).get("checkout_seq")
    events = db.execute(
        """SELECT e.seq,e.recorded_at,e.payload,f.choice,f.updated_at AS feedback_at FROM conversation_event e LEFT JOIN reply_feedback f
                        USING(conversation_id,seq) WHERE e.conversation_id=%s ORDER BY e.seq""",
        (cid,),
    ).fetchall()
    if (
        not events
        and not db.execute("SELECT 1 FROM conversation WHERE id=%s", (cid,)).fetchone()
    ):
        raise ValueError("Unknown conversation")
    timeline = []
    for e in events:
        p = e["payload"]
        sig = []
        if p.get("role") == "buyer":
            sig.append(p.get("shopping_action") or "buyer_input")
        if p.get("role") == "agent":
            sig.append("agent_reply")
        if p.get("evidence"):
            sig.append("evidence_attached")
        if (p.get("display_plan") or {}).get("quote", {}):
            sig.append("wiring_quote_offered")
        for field, label in (
            ("refund_preview", "refund_preview"),
            ("operation_id", "operation_record"),
            ("ticket_ref", "ticket_link"),
            ("finder", "recommendation"),
        ):
            if p.get(field):
                sig.append(label)
        if e["choice"]:
            sig.append("feedback_" + e["choice"])
        if checkout_seq == e["seq"] and visit["order_ref"]:
            sig.append("order_paid")
        row = dict(
            seq=e["seq"], recorded_at=e["recorded_at"], role=p.get("role"), signals=sig
        )
        if e["choice"]:
            row["feedback_at"] = e["feedback_at"]
        if e["seq"] in by_seq:
            row["turn"] = by_seq[e["seq"]]
        timeline.append(row)
    if checkout_seq == 0 and visit and visit["order_ref"]:
        timeline.insert(0, dict(seq=0, role="store", signals=["order_paid"]))
    counts = calculate(all_receipts)
    peak = peak_usd(counts)
    verdicts = [e["choice"] for e in events if e["choice"]]
    replies = sum(e["payload"].get("role") == "agent" for e in events)
    # Older turns predate attempt logging. A missing receipt is never a zero-cost model call.
    legacy = db.execute(
        """SELECT count(*) AS n FROM turn t WHERE conversation_id=%s
                         AND work->>'engine'='customer-llm-v1' AND NOT EXISTS
                         (SELECT FROM turn_model_observation m WHERE m.turn_id=t.id)""",
        (cid,),
    ).fetchone()["n"]
    other_model_replies = sum(
        e["payload"].get("author") == "finder_llm" for e in events
    )
    priced = peak is not None and not missing and not legacy and not other_model_replies
    return dict(
        conversation=str(cid),
        events=timeline,
        known_usage=dict(counts),
        unknown_usage_attempts=missing + counts["missing"],
        model_scope="customer-llm-v1",
        unmetered_model_turns=legacy,
        other_model_replies=other_model_replies,
        estimated_usd_peak=peak if priced else None,
        estimated_usd_offpeak=peak / 2 if priced else None,
        replies=replies,
        feedback_count=len(verdicts),
        feedback_coverage=len(verdicts) / replies if replies else None,
        trust_among_respondents=verdicts.count("trust") / len(verdicts)
        if verdicts
        else None,
        wiring_quote_offered=any(
            "wiring_quote_offered" in e["signals"] for e in timeline
        ),
        order_paid=bool(visit and visit["order_ref"]),
        checkout_seq=checkout_seq,
        checkout_at=((visit or {}).get("shopping_brief") or {}).get("checkout_at"),
    )


def cohort(rows):
    quoted = selected = paid = unknown_order_sequence = 0
    for row in rows:
        quotes = [
            e["seq"] for e in row["events"] if "wiring_quote_offered" in e["signals"]
        ]
        if not quotes:
            continue
        first = min(quotes)
        quoted += 1
        selected += any(
            e["seq"] > first and "select_offer" in e["signals"] for e in row["events"]
        )
        if row["order_paid"]:
            if row["checkout_seq"] is None:
                unknown_order_sequence += 1
            elif row["checkout_seq"] >= first:
                paid += 1
    replies = sum(r["replies"] for r in rows)
    rated = sum(r["feedback_count"] for r in rows)
    trusted = sum("feedback_trust" in e["signals"] for r in rows for e in r["events"])
    return dict(
        conversations=len(rows),
        quoted=quoted,
        selected_after_quote=selected,
        paid_after_quote=paid,
        unknown_order_sequence=unknown_order_sequence,
        quote_to_paid_pct=round(100 * paid / quoted, 2)
        if quoted and not unknown_order_sequence
        else None,
        eligible_replies=replies,
        rated=rated,
        trust_votes=trusted,
        feedback_coverage_pct=round(100 * rated / replies, 2) if replies else None,
        trust_among_respondents_pct=round(100 * trusted / rated, 2) if rated else None,
    )


def windowed_conversion(rows, hours, as_of):
    """Only mature first quotes with known timestamps enter the denominator."""
    mature = pending = missing = paid = 0
    for row in rows:
        first = next(
            (e for e in row["events"] if "wiring_quote_offered" in e["signals"]), None
        )
        if first is None:
            continue
        start = first["recorded_at"]
        if start is None:
            missing += 1
            continue
        end = start + timedelta(hours=hours)
        if end > as_of:
            pending += 1
            continue
        if row["order_paid"]:
            if row["checkout_seq"] is None or row["checkout_at"] is None:
                missing += 1
                continue
            when = datetime.fromisoformat(row["checkout_at"])
            paid += row["checkout_seq"] >= first["seq"] and start <= when <= end
        mature += 1
    return dict(
        hours=hours,
        as_of=as_of,
        mature=mature,
        awaiting_window=pending,
        unknown_time=missing,
        paid_in_window=paid,
        conversion_pct=round(100 * paid / mature, 2) if mature else None,
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "conversation",
        nargs="+",
        type=UUID,
        help="IDs of the predefined cohort, as of this database snapshot",
    )
    p.add_argument(
        "--window-hours",
        type=int,
        help="Count payments within this many hours of the first quote",
    )
    args = p.parse_args()
    if args.window_hours is not None and not 1 <= args.window_hours <= 8760:
        p.error("--window-hours must be between 1 and 8760")
    with psycopg.connect(
        os.environ["SERVICE_DATABASE_URL"], row_factory=dict_row
    ) as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        as_of = db.execute("SELECT transaction_timestamp() AS at").fetchone()["at"]
        rows = [observe(db, cid) for cid in dict.fromkeys(args.conversation)]
        summary = cohort(rows)
        if args.window_hours is not None:
            summary["fixed_window"] = windowed_conversion(
                rows, args.window_hours, as_of
            )
        print(
            json.dumps(
                dict(cohort=summary, conversations=rows),
                ensure_ascii=False,
                default=str,
                indent=2,
            )
        )
