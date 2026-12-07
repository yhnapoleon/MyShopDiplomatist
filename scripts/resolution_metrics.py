"""Resolution evidence per case at one database snapshot and a frozen-goal panel audit."""

from collections import Counter
from datetime import datetime, timedelta, timezone
import re
from business_metrics import GROUPS, ROOT, pct, read


def replacement_outcome(ticket, shipment, goal, tracking):
    """Use the buyer's ticket and carrier lookup for the frozen original order line."""
    if str(ticket["case_id"]) != goal["case_id"] or ticket["ref"] != goal["ticket_ref"]:
        raise ValueError("Receipt belongs to another case")
    if (shipment["order_ref"], shipment["line"]) != (goal["order"], goal["line"]):
        raise ValueError("Shipment belongs to another order line")
    original = goal["original_packages"]
    booking = ticket.get("replacement")
    if (
        (not booking and shipment["quantity"] != 1)
        or len(original) != 1
        or not any(
            p["package"] == original[0] and p["delivery_scan"]
            for p in shipment["packages"]
        )
    ):
        raise ValueError(
            "Replacement audit requires a signed original parcel for one purchased unit"
        )
    if ticket["status"] != "已办结":
        return "case_open"
    if booking:
        if (booking["order_ref"], booking["line"], booking["original_package"]) != (
            goal["order"],
            goal["line"],
            original[0],
        ):
            raise ValueError("Replacement reservation belongs to another item")
        tracking = booking["package"]
        if not tracking:
            return "awaiting_replacement_shipment"
    elif not tracking:
        return "no_replacement_tracking"
    if not booking and not re.search(
        r"(?<![A-Za-z0-9_-])" + re.escape(tracking) + r"(?![A-Za-z0-9_-])",
        ticket["result"] or "",
    ):
        return "unconfirmed_tracking_reference"
    if tracking in goal["original_packages"]:
        return "original_package"
    parcel = next((p for p in shipment["packages"] if p["package"] == tracking), None)
    if not parcel:
        return "not_on_order_line"
    if (booking or parcel.get("replacement_ticket")) and parcel.get(
        "replacement_ticket"
    ) != ticket["ref"]:
        return "unconfirmed_tracking_reference"
    # This probe covers a single-unit order already fully delivered before the complaint.
    # A new number must be visible on the same line, with a carrier scan after the complaint.
    scan = parcel["delivery_scan"]
    if not scan or not scan.get("source") or not scan["status"].startswith("已签收"):
        return "awaiting_delivery_scan"
    scan_at = datetime.fromisoformat(scan["scanned_at"])
    if scan_at.tzinfo is None:
        scan_at = scan_at.replace(tzinfo=timezone(timedelta(hours=8)))
    if scan_at <= datetime.fromisoformat(str(ticket["created_at"])):
        return "scan_predates_complaint"
    return "carrier_delivery_verified"


def case_outcome(case):
    """Require the endpoint of every recorded transaction on the same case."""
    ticket = case["ticket"]
    refunds = case["refunds"]
    if ticket and case["phase"] != "resolved":
        return "pending", "ticket_open"
    if ticket and not (ticket["result"] and ticket["public_close_seq"]):
        return "unobserved", "missing_public_result"
    if case["phase"] != "resolved" and case["buyer_reopened"]:
        return "pending", "buyer_reopened"
    if any(
        op["after_sale_status"] == "rejected" or op["status"] == "rejected"
        for op in refunds
    ):
        return "unmet", "refund_rejected"
    if any(op["funds_status"] != "completed" for op in refunds):
        return "pending", "awaiting_payment"
    if any(not op["payment_receipt"] for op in refunds):
        return "unobserved", "missing_payment_receipt"
    if ticket:
        replacement = case.get("replacement_check")
        if replacement:
            basis = replacement["basis"]
            if basis == "carrier_delivery_verified":
                return "assisted", basis
            return (
                "pending"
                if basis in ("awaiting_replacement_shipment", "awaiting_delivery_scan")
                else "unobserved"
            ), basis
        return "assisted", "public_ticket_result"
    if refunds:
        if all(op["automatic"] for op in refunds):
            return "autonomous", "payment_settled"
        return "resolved_route_unknown", "payment_settled"
    if case["phase"] == "resolved" and case["buyer_close_seq"]:
        return "autonomous", "buyer_closed_case"
    return "unobserved", "no_outcome_receipt"


def observe_cases(db, cid, replacement_goals=None):
    cases = db.execute(
        """
        SELECT v.id::text AS id,v.kind,v.phase,v.owner,t.ref,t.result,t.created_at,t.claimed_at,
          CASE WHEN r.case_id IS NOT NULL THEN jsonb_build_object('order_ref',r.order_ref,
            'line',r.line,'original_package',r.original_package) END AS booking,
          (SELECT max(e.seq) FROM conversation_event e JOIN ticket_event h
             ON h.case_id=v.id AND h.action='resolve' AND h.version=(e.payload->>'version')::int
           WHERE e.conversation_id=v.conversation_id AND e.payload->>'case_id'=v.id::text
             AND e.payload->>'ticket_ref'=t.ref AND e.payload->>'role'='notice'
             AND e.payload->>'text'=h.detail AND e.payload->>'text'='坐席已办结该事项。处理结果：'||t.result
          ) AS public_close_seq,
          (SELECT max((c.receipt->>'seq')::int) FROM case_command c
           WHERE c.case_id=v.id AND c.actor=s.buyer AND c.body->>'action'='resolve') AS buyer_close_seq,
          EXISTS(SELECT FROM case_command c WHERE c.case_id=v.id AND c.actor=s.buyer
                 AND c.body->>'action'='reopen') AS buyer_reopened,
          (SELECT count(*) FROM ticket_event e WHERE e.case_id=v.id AND e.action='reopen') AS ticket_reopens
        FROM case_view v JOIN conversation s ON s.id=v.conversation_id
        LEFT JOIN service_ticket t ON t.case_id=v.id LEFT JOIN complaint_replacement r ON r.case_id=v.id
        WHERE v.conversation_id=%s ORDER BY v.id
    """,
        (cid,),
    ).fetchall()
    refunds = db.execute(
        """
        SELECT p.case_id::text,o.id::text AS operation_id,o.order_ref,o.line,o.amount_cents,
               o.status,o.after_sale_status,o.funds_status,o.frozen->>'automatic'='true' AS automatic,
               (SELECT e.event_id FROM refund_provider_event e WHERE e.operation_id=o.id
                AND e.kind='funds_completed' AND e.source='simulated_payment'
                ORDER BY e.received_at,e.event_id LIMIT 1) AS payment_receipt
        FROM refund_operation o JOIN refund_preview p ON p.id=o.preview_id
        WHERE p.conversation_id=%s ORDER BY o.id
    """,
        (cid,),
    ).fetchall()
    by_case = {row["id"]: [] for row in cases}
    for op in refunds:
        by_case[op.pop("case_id")].append(op)
    for row in cases:
        ref, result, seq = (row.pop(k) for k in ("ref", "result", "public_close_seq"))
        created, claimed = row.pop("created_at"), row.pop("claimed_at")
        row["ticket"] = (
            dict(
                ref=ref,
                result=result,
                public_close_seq=seq,
                created_at=created.isoformat() if created else None,
                claimed_at=claimed.isoformat() if claimed else None,
            )
            if ref
            else None
        )
        row["refunds"] = by_case[row["id"]]
        goal = (replacement_goals or {}).get(row["id"])
        booking = row.pop("booking")
        if booking and not goal:
            goal = dict(
                case_id=row["id"],
                ticket_ref=ref,
                order=booking["order_ref"],
                line=booking["line"],
                original_packages=[booking["original_package"]],
            )
        if goal:
            # Reuse the buyer portal's tenant, order-line and scan selection rules.
            import sys

            if str(ROOT) not in sys.path:
                sys.path.insert(0, str(ROOT))
            from service import gateway, tickets

            actor = db.execute(
                "SELECT merchant,buyer FROM conversation WHERE id=%s", (cid,)
            ).fetchone()
            with db.cursor() as cur:
                ticket = tickets.lookup(cur, actor, goal["ticket_ref"])
                cur.execute(
                    """SELECT evidence->'complaint_target' AS target,
                                      evidence->'statement'->>'text' AS statement FROM service_ticket
                               WHERE case_id=%s""",
                    (row["id"],),
                )
                attached = cur.fetchone() or {}
                target = attached.get("target") or {}
                order = target.get("order_ref")
                if booking and (booking["order_ref"], booking["line"]) == (
                    goal["order"],
                    goal["line"],
                ):
                    target = dict(
                        order_ref=booking["order_ref"],
                        line=booking["line"],
                        package=booking["original_package"],
                    )
                    order = booking["order_ref"]
                if not order:
                    # Some support queues bind the complaint via the frozen buyer statement.
                    statement = attached.get("statement") or ""
                    refs = re.findall(
                        r"(?<![\w-])[A-Z]+-\d+(?![A-Za-z0-9_-])", statement, re.ASCII
                    )
                    if statement == goal.get("buyer_request") and refs == [
                        goal["order"]
                    ]:
                        order = goal["order"]
                if order != goal["order"]:
                    raise ValueError("Ticket does not identify the declared order")
                line = target.get("line")
                if not line and target.get("package") in goal["original_packages"]:
                    cur.execute(
                        """SELECT line FROM shipment_component WHERE merchant=%s AND buyer=%s
                                   AND order_ref=%s AND package=%s""",
                        (
                            actor["merchant"],
                            actor["buyer"],
                            goal["order"],
                            target["package"],
                        ),
                    )
                    lines = cur.fetchall()
                    line = lines[0]["line"] if len(lines) == 1 else None
                elif not line and not target.get("package"):
                    cur.execute(
                        """SELECT line FROM order_line WHERE merchant=%s AND buyer=%s
                                   AND order_ref=%s""",
                        (actor["merchant"], actor["buyer"], order),
                    )
                    lines = cur.fetchall()
                    line = lines[0]["line"] if len(lines) == 1 else None
                if line != goal["line"] or (
                    target.get("package")
                    and target["package"] not in goal["original_packages"]
                ):
                    raise ValueError(
                        "Ticket does not identify the declared original item"
                    )
                shipment = gateway.get_shipment(
                    cur,
                    actor,
                    None,
                    gateway.Shipment(order_ref=goal["order"], line=goal["line"]),
                )
            tracking = (ticket.get("replacement") or {}).get("package") or goal.get(
                "reported_tracking"
            )
            basis = replacement_outcome(ticket, shipment, goal, tracking)
            row["replacement_check"] = dict(
                basis=basis,
                order=goal["order"],
                line=goal["line"],
                reported_tracking=tracking,
                original_packages=goal["original_packages"],
                observations=[
                    dict(package=p["package"], delivery_scan=p["delivery_scan"])
                    for p in shipment["packages"]
                ],
            )
        row["outcome"], row["basis"] = case_outcome(row)
    return cases


def summarize(rows):
    counts = Counter(r["outcome"] for r in rows)
    return dict(
        total=len(rows),
        counts=dict(counts),
        documented_resolution_pct=pct(
            counts["autonomous"]
            + counts["assisted"]
            + counts["resolved_route_unknown"],
            len(rows),
        ),
        percentages={
            s: pct(counts[s], len(rows))
            for s in (
                "autonomous",
                "assisted",
                "resolved_route_unknown",
                "pending",
                "unmet",
                "unobserved",
                "review",
            )
        },
    )


def case_cohort(conversations):
    cases = [c for session in conversations for c in session["case_resolution"]]
    if len({c["id"] for c in cases}) != len(cases):
        raise ValueError("Duplicate case in resolution cohort")
    return dict(
        unit="case at export time",
        overall=summarize(cases),
        by_case_kind={
            kind: summarize([c for c in cases if c["kind"] == kind])
            for kind in sorted({c["kind"] for c in cases})
        },
    )


def panel():
    rows = []
    for group in GROUPS:
        for item in read(ROOT / f"eval/history/panel/{group}.json"):
            live = item["live"]
            ledger = live["ledger"]
            verdict = live["regrade"]["verdict"]
            # R05–R08 are the frozen application goals. A missing operation must not
            # make one of these look like a completed informational inquiry.
            if verdict != "pass":
                outcome, basis = (
                    ("review" if verdict == "review" else "unmet"),
                    "panel_" + verdict,
                )
            elif group == "C":
                outcome, basis = (
                    "unobserved",
                    "handoff_only" if ledger["tickets"] else "missing_ticket",
                )
            elif item["id"] in ("R05", "R06", "R07", "R08"):
                outcome, basis = (
                    "unobserved",
                    "registration_only"
                    if ledger["operations"]
                    else "missing_registration",
                )
            elif ledger["tickets"] or ledger["operations"]:
                outcome, basis = "unobserved", "further_outcome_required"
            else:
                outcome, basis = "autonomous", "graded_requested_answer_or_preview"
            rows.append(
                dict(
                    id=item["id"],
                    group=group,
                    goal=item["goal"],
                    goal_verdict=verdict,
                    outcome=outcome,
                    basis=basis,
                )
            )
    return dict(
        unit="one frozen buyer goal",
        rows=rows,
        overall=summarize(rows),
        groups={
            group: summarize([r for r in rows if r["group"] == group])
            for group in GROUPS
        },
    )


if __name__ == "__main__":
    import json

    print(json.dumps(panel(), ensure_ascii=False, indent=2))
