"""A booked collection becomes evidence only after the carrier's independent scan."""

from .db import transaction
from .refund_worker import (
    apply_progress,
    connect,
    locked_operation,
    notice,
    record_event,
)


def collect_ready():
    with transaction() as cur:
        cur.execute("""SELECT operation_id FROM care_pickup WHERE decision IS NULL
            AND booked_at<=now()-interval '6 seconds' ORDER BY booked_at LIMIT 50""")
        pending = cur.fetchall()
    for record in pending:
        with connect() as conn, conn.cursor() as cur:
            op = locked_operation(cur, record["operation_id"])
            cur.execute(
                "SELECT * FROM care_pickup WHERE operation_id=%s AND decision IS NULL FOR UPDATE",
                (op["id"],),
            )
            booking = cur.fetchone()
            if not booking:
                continue
            if (
                op["after_sale_status"] != "awaiting_return"
                or op["status"] != "accepted"
                or op["funds_status"] != "not_started"
            ):
                reason = "售后状态已变化，预约结束。"
                cur.execute(
                    "UPDATE care_pickup SET decision=%s WHERE operation_id=%s",
                    (reason, op["id"]),
                )
                continue
            cur.execute(
                """INSERT INTO store_return_parcel(operation_id,parcel) VALUES(%s,%s)
                ON CONFLICT(operation_id) DO NOTHING RETURNING parcel""",
                (op["id"], booking["parcel"]),
            )
            if not cur.fetchone():
                cur.execute(
                    "UPDATE care_pickup SET decision='已由买家自行寄回，按普通流程验收。' WHERE operation_id=%s",
                    (op["id"],),
                )
                continue
            record_event(cur, op, "partner_carrier", booking["parcel"], "pickup_scan")
            cur.execute(
                "SELECT count(*) AS n,COALESCE(sum(amount_cents),0) AS amount FROM refund_unit_claim WHERE operation_id=%s",
                (op["id"],),
            )
            claims = cur.fetchone()
            ok = (
                op["frozen"]["method"] == "return_refund"
                and 0 < op["amount_cents"] <= booking["max_cents"]
                and op["quantity"] == claims["n"]
                and claims["amount"] == op["amount_cents"]
            )
            reason = (
                "揽收凭据和已预留的实付金额均符合条款，已提交原路退款。"
                if ok
                else "已揽收，金额或预留件数不符合先退条款，按普通退件流程验收。"
            )
            cur.execute(
                """UPDATE care_pickup SET scanned_at=now(),approved=%s,decision=%s WHERE operation_id=%s""",
                (ok, reason, op["id"]),
            )
            notice(
                cur,
                op,
                f"承运商揽收回执 {booking['parcel']}。快退条款 FR-{booking['policy_version']}，上限 {booking['max_cents'] / 100:.2f} 元。{reason}",
                "partner_carrier",
            )
            if ok:
                apply_progress(cur, op, "fast-" + str(op["id"]), "approved")
