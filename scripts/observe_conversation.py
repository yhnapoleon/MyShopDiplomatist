"""Export a conversation's ordered buyer signals and customer-model receipts. Uses SERVICE_DATABASE_URL."""

import argparse
from datetime import datetime, timedelta
import json
import os
from uuid import UUID

from business_metrics import calculate, peak_usd


def reply_stage(payload, case_kind):
    # Prefer evidence on this reply over the enclosing case (a conversation can switch goals).
    if payload.get("return_inspection") or payload.get("refund_preview") or payload.get("operation_id"):
        return "refund"
    if payload.get("ticket_ref") or case_kind == "complaint":
        return "complaint"
    plan = payload.get("display_plan") or {}
    if plan.get("quote"):
        return "quote" if plan["quote"].get("items") else "guidance"
    if plan:
        return "clarification"
    if case_kind in ("shipment", "refund"):
        return case_kind
    if payload.get("finder") or case_kind == "fit":
        return "guidance"
    return "other"


def observe(db, cid, replacement_goals=None):
    from resolution_metrics import observe_cases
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
        """SELECT e.seq,e.recorded_at,e.payload,f.choice,f.updated_at AS feedback_at,c.kind AS case_kind
           FROM conversation_event e LEFT JOIN reply_feedback f USING(conversation_id,seq)
           LEFT JOIN case_view c ON c.conversation_id=e.conversation_id AND c.id::text=e.payload->>'case_id'
           WHERE e.conversation_id=%s ORDER BY e.seq""",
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
        quote = (p.get("display_plan") or {}).get("quote") or {}
        if quote.get("items") and quote.get("available"):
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
        if p.get("role") == "agent":
            row["stage"] = reply_stage(p, e["case_kind"])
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
    cards = db.execute("""SELECT stage,subject,seq,recorded_at,viewed_at,choice,feedback_at
        FROM store_observation WHERE conversation_id=%s ORDER BY recorded_at,stage,subject""",(cid,)).fetchall()
    quotes = [dict(seq=r["seq"],recorded_at=r["recorded_at"],source="wiring") for r in timeline
              if "wiring_quote_offered" in r["signals"]]
    quotes.extend(dict(seq=r["seq"],recorded_at=r["recorded_at"],source="basket")
                  for r in cards if r["stage"] == "quote")
    quotes.sort(key=lambda q: (q["seq"], q["recorded_at"] is not None, q["recorded_at"]))
    return dict(
        conversation=str(cid),
        case_resolution=observe_cases(db, cid, replacement_goals),
        events=timeline,
        order_cards=cards,
        quotes=quotes,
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


def stage_trust(rows):
    result = {}
    for stage in ("clarification","guidance","item_price","quote","payment","shipment","refund","complaint","other"):
        replies = [e for r in rows for e in r["events"] if e.get("stage") == stage]
        cards = [c for r in rows for c in r["order_cards"] if c["stage"] == stage and c["viewed_at"]]
        samples = {
            "published_replies": [next((s[9:] for s in e["signals"] if s.startswith("feedback_")),None)
                                  for e in replies],
            "viewed_cards": [c["choice"] for c in cards],
        }
        result[stage] = {}
        for surface, choices in samples.items():
            rated = sum(choice is not None for choice in choices)
            trust = choices.count("trust")
            result[stage][surface] = dict(eligible=len(choices),rated=rated,trust=trust,verify=rated-trust,
                coverage_pct=round(100*rated/len(choices),2) if choices else None,
                trust_pct=round(100*trust/rated,2) if rated else None)
    return result


def cohort(rows):
    quoted = selected = paid = unknown_order_sequence = 0
    for row in rows:
        quotes = row["quotes"]
        if not quotes:
            continue
        first = quotes[0]["seq"]
        quoted += 1
        selected += any(
            e["seq"] > first and "select_offer" in e["signals"] for e in row["events"]
        )
        if row["order_paid"]:
            checkout_seq = row["checkout_seq"]
            if checkout_seq is None:
                unknown_order_sequence += 1
            elif checkout_seq > first:
                paid += 1
            elif checkout_seq == first:
                if row["checkout_at"] and quotes[0]["recorded_at"]:
                    paid += datetime.fromisoformat(row["checkout_at"]) >= quotes[0]["recorded_at"]
                else:
                    unknown_order_sequence += 1
    replies = sum(r["replies"] for r in rows)
    rated = sum(r["feedback_count"] for r in rows)
    trusted = sum("feedback_trust" in e["signals"] for r in rows for e in r["events"])
    # Only guided visits have a requirements step. Ordinary baskets enter at quote.
    asked = supplied = quoted_after_input = 0
    for row in rows:
        prompt = next((e["seq"] for e in row["events"] if e.get("stage")=="clarification"),None)
        if prompt is None:
            continue
        asked += 1
        answer = next((e["seq"] for e in row["events"] if e["seq"]>prompt
                       and "provide_requirements" in e["signals"]),None)
        if answer is not None:
            supplied += 1
            quoted_after_input += any(q["seq"]>answer and q["source"]=="wiring" for q in row["quotes"])
    return dict(
        conversations=len(rows),
        guided_requirements=dict(prompted=asked, supplied=supplied, quoted_after_input=quoted_after_input,
            response_pct=round(100*supplied/asked,2) if asked else None,
            input_to_quote_pct=round(100*quoted_after_input/supplied,2) if supplied else None),
        trust_by_stage=stage_trust(rows),
        first_quote_by_source={source:sum(bool(r["quotes"]) and r["quotes"][0]["source"]==source
                                 for r in rows) for source in ("basket","wiring")},
        paid_without_recorded_quote=sum(r["order_paid"] and not r["quotes"] for r in rows),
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
        first = next(iter(row["quotes"]), None)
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


def conversion_windows(rows, hours, as_of):
    by_source = {}
    for source in ("basket", "wiring"):
        group = [r for r in rows if r["quotes"] and r["quotes"][0]["source"] == source]
        by_source[source] = windowed_conversion(group, hours, as_of)
    views = {}
    for stage in ("quote","item_price"):
        viewed = []
        for row in rows:
            cards = [c for c in row["order_cards"] if c["stage"] == stage and c["viewed_at"]]
            if cards:
                first = min(cards, key=lambda c: c["viewed_at"])
                viewed.append(dict(row, quotes=[dict(seq=first["seq"], recorded_at=first["viewed_at"])]))
        views[stage] = windowed_conversion(viewed,hours,as_of)
    return dict(fixed_window=windowed_conversion(rows,hours,as_of),
                window_by_first_quote_source=by_source,
                window_from_basket_card_view=views["quote"], window_from_item_price_view=views["item_price"])


if __name__ == "__main__":
    import psycopg
    from psycopg.rows import dict_row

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
        default=24,
        help="Count payments within this many hours of the first quote",
    )
    p.add_argument("--replacement-goals", help="JSON list of single-item replacement goals and original parcels")
    args = p.parse_args()
    replacement_goals = {}
    if args.replacement_goals:
        with open(args.replacement_goals, encoding="utf8") as file:
            for goal in json.load(file):
                key = str(UUID(goal["case_id"]))
                if key in replacement_goals:
                    p.error("Duplicate replacement case: " + key)
                replacement_goals[key] = goal
    if args.window_hours is not None and not 1 <= args.window_hours <= 8760:
        p.error("--window-hours must be between 1 and 8760")
    with psycopg.connect(
        os.environ["SERVICE_DATABASE_URL"], row_factory=dict_row
    ) as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        as_of = db.execute("SELECT transaction_timestamp() AS at").fetchone()["at"]
        rows = [observe(db, cid, replacement_goals) for cid in dict.fromkeys(args.conversation)]
        observed = {c["id"] for r in rows for c in r["case_resolution"]}
        if replacement_goals.keys() - observed:
            p.error("Replacement case outside the requested conversations")
        summary = cohort(rows)
        from resolution_metrics import case_cohort
        summary["case_resolution"] = dict(as_of=as_of, **case_cohort(rows))
        summary.update(conversion_windows(rows, args.window_hours, as_of))
        print(
            json.dumps(
                dict(cohort=summary, conversations=rows),
                ensure_ascii=False,
                default=str,
                indent=2,
            )
        )
