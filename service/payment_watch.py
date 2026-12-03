from .case_store import load_case
from .tickets import handoff_case
from .turns import publish


def check_due(store):
    with store.write() as cur:
        cur.execute(
            "SELECT * FROM care_payment_watch WHERE checked_at IS NULL AND due_at<=now() ORDER BY due_at LIMIT 50"
        )
        due = cur.fetchall()
    for row in due:
        with store.write() as cur:
            cur.execute(
                "SELECT id FROM conversation WHERE id=%s FOR UPDATE",
                (row["conversation_id"],),
            )
            cur.execute(
                "SELECT * FROM care_payment_watch WHERE operation_id=%s AND checked_at IS NULL FOR UPDATE",
                (row["operation_id"],),
            )
            if not cur.fetchone():
                continue
            cur.execute(
                "SELECT * FROM refund_operation WHERE id=%s", (row["operation_id"],)
            )
            op = cur.fetchone()
            case = load_case(store, cur, row["case_id"])
            event = dict(role="notice", case_id=str(case.id), kind="refund")
            if op["funds_status"] == "completed":
                result = "支付渠道已确认到账。"
            elif op["after_sale_status"] == "awaiting_return":
                result = "商户已通知寄回，查看售后办理页即可登记退件。"
            elif op["after_sale_status"] == "rejected":
                result = "原申请未通过，可在售后记录核对原因。"
            elif case.owner == "bot" and case.phase != "resolved":
                case.transition("queue", "open", "到期核对原退款，仍缺支付完成回执")
                store.persist(cur, case)
                event["ticket_ref"] = handoff_case(
                    cur,
                    case,
                    "退款进度待核实",
                    extra={
                        "operation_id": str(op["id"]),
                        "funds_status": op["funds_status"],
                    },
                )
                result = (
                    "尚无支付完成回执，已请售后专员核对原操作。工单 "
                    + event["ticket_ref"]
                    + "。"
                )
            else:
                result = "尚无支付完成回执，原事项已交给当前负责人。"
            cur.execute(
                "UPDATE care_payment_watch SET checked_at=now(),result=%s WHERE operation_id=%s",
                (result, op["id"]),
            )
            publish(
                cur,
                row["conversation_id"],
                dict(
                    event,
                    text="退款复查 · "
                    + str(op["upstream_ref"] or op["id"])
                    + " · "
                    + result,
                ),
            )
