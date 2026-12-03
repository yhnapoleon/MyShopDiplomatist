"""Durable dispatch, reconciliation and authoritative simulator callbacks for refunds."""

import argparse
import asyncio
import logging
import os
import sys
from datetime import datetime, timezone
from uuid import UUID, uuid4

import psycopg
from procrastinate.exceptions import ConnectorException
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .case_store import CaseStore, load_case
from .refund_queue import QUEUE, enqueue, init_queue as init_queue, worker_app
from .turns import publish

PROVIDER = "simulated_after_sale"
PAYMENT = "simulated_payment"
PROGRESS = {
    "awaiting_return": ("awaiting_return", "not_started", "商家已要求寄回商品，请按商家提供的退回指引办理。"),
    "approved": ("approved", "not_started", "商家已通过售后审核，等待支付渠道处理。"),
    "rejected": ("rejected", "not_started", "商家已拒绝售后申请，本次预留已释放。"),
    "funds_processing": ("approved", "processing", "支付渠道已开始处理退款。"),
    "funds_completed": ("closed", "completed", "支付渠道已确认本次退款完成。"),
}


def connect():
    return psycopg.connect(os.environ["SERVICE_DATABASE_URL"], row_factory=dict_row)


def locked_operation(cur, operation_id):
    cur.execute(
        """SELECT p.conversation_id FROM refund_operation o
                   JOIN refund_preview p ON p.id=o.preview_id
                   JOIN conversation c ON c.id=p.conversation_id WHERE o.id=%s FOR UPDATE OF c""",
        (operation_id,),
    )
    if not cur.fetchone():
        raise ValueError("未知退款操作")
    cur.execute(
        """SELECT o.*,p.case_id,p.conversation_id FROM refund_operation o
                   JOIN refund_preview p ON p.id=o.preview_id WHERE o.id=%s FOR UPDATE OF o""",
        (operation_id,),
    )
    return cur.fetchone()


def audit(cur, op, stage, **evidence):
    cur.execute(
        "INSERT INTO refund_dispatch_audit(operation_id,stage,evidence) VALUES (%s,%s,%s)",
        (op["id"], stage, Jsonb(evidence)),
    )


def notice(cur, op, text, source):
    publish(
        cur,
        op["conversation_id"],
        {
            "case_id": str(op["case_id"]),
            "kind": "refund",
            "role": "notice",
            "operation_id": str(op["id"]),
            "source": source,
            "text": f"{op['order_ref']} 商品行 {op['line']} · {text}",
        },
    )


def record_event(cur, op, source, event_id, kind):
    cur.execute(
        """INSERT INTO refund_provider_event(source,event_id,operation_id,kind)
                   VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING event_id""",
        (source, event_id, op["id"], kind),
    )
    if cur.fetchone():
        return True
    cur.execute(
        "SELECT operation_id,kind FROM refund_provider_event WHERE source=%s AND event_id=%s",
        (source, event_id),
    )
    saved = cur.fetchone()
    if saved["operation_id"] != op["id"] or saved["kind"] != kind:
        raise ValueError("渠道事件编号已用于另一条回执")
    return False


def send_to_provider(op):
    # This connection represents a separately committing remote service.
    with connect() as provider:
        return provider.execute(
            """INSERT INTO simulated_refund_application
            (operation_id,merchant,buyer,upstream_ref,frozen,decision)
            VALUES (%s,%s,%s,%s,%s,CASE WHEN EXISTS
            (SELECT 1 FROM simulated_refund_refusal WHERE operation_id=%s) THEN 'refused' ELSE 'accepted' END)
            RETURNING upstream_ref,decision""",
            (
                op["id"],
                op["merchant"],
                op["buyer"],
                "AS-" + uuid4().hex.upper(),
                Jsonb(op["frozen"]),
                op["id"],
            ),
        ).fetchone()


def project_receipt(cur, op, receipt):
    ref = receipt["upstream_ref"]
    decision = receipt["decision"]
    if not record_event(cur, op, PROVIDER, ref, decision):
        return
    refused = decision == "refused"
    cur.execute(
        """UPDATE refund_operation SET status=%s,after_sale_status=%s,upstream_ref=%s,
                   updated_at=clock_timestamp() WHERE id=%s""",
        ("rejected" if refused else "accepted", "rejected" if refused else "under_review", ref, op["id"]),
    )
    if refused:
        cur.execute("DELETE FROM refund_unit_claim WHERE operation_id=%s", (op["id"],))
    audit(cur, op, "provider_receipt", upstream_ref=ref, decision=decision)
    notice(
        cur,
        op,
        f"渠道回执 {ref}，商家拒绝受理，本次预留已释放。"
        if refused
        else f"售后申请已受理，售后号 {ref}。商家正在审核。",
        PROVIDER,
    )


def manual_review(cur, op):
    store = CaseStore()
    try:
        case = load_case(store, cur, op["case_id"])
        if case.owner == "bot":
            case.transition("queue", "open", "退款渠道回执待人工核对")
            store.persist(cur, case)
        from .tickets import handoff_case
        ticket_ref = handoff_case(cur, case, "退款渠道回执待核对", extra={
            "operation_id":str(op["id"]), "order_ref":op["order_ref"], "line":op["line"],
            "reconciliation":"渠道回执待核对","checked_at":datetime.now(timezone.utc).isoformat()})
        audit(cur, op, "manual_review", owner=case.owner, amount_cents=op["amount_cents"])
    finally:
        store.close()
    notice(
        cur,
        op,
        f"操作 {op['id']} 暂未查到渠道回执，已交人工核对，原申请额度继续保留。工单 {ticket_ref}。",
        "refund_reconciliation",
    )


def reconcile(cur, op, *, schedule=True):
    cur.execute(
        """SELECT upstream_ref,decision FROM simulated_refund_application
                   WHERE operation_id=%s AND merchant=%s AND buyer=%s""",
        (op["id"], op["merchant"], op["buyer"]),
    )
    receipt = cur.fetchone()
    if receipt:
        audit(cur, op, "reconcile_found", upstream_ref=receipt["upstream_ref"])
        project_receipt(cur, op, receipt)
        return
    cur.execute(
        """SELECT clock_timestamp() >= %s AS expired, poll_seconds
                   FROM refund_reconcile_policy WHERE merchant=%s""",
        (op["reconcile_until"], op["merchant"]),
    )
    policy = cur.fetchone()
    audit(cur, op, "reconcile_missing", deadline=op["reconcile_until"].isoformat())
    if op["status"] == "manual_review":
        return
    state = "manual_review" if policy["expired"] else "unknown"
    cur.execute(
        "UPDATE refund_operation SET status=%s,updated_at=clock_timestamp() WHERE id=%s", (state, op["id"])
    )
    if policy["expired"]:
        manual_review(cur, op)
    elif schedule:
        enqueue(cur, op["id"], delay=policy["poll_seconds"])


def process(operation_id):
    with connect() as conn, conn.cursor() as cur:
        op = locked_operation(cur, operation_id)
        if op["status"] in ("dispatching", "unknown"):
            reconcile(cur, op)
            return
        if op["status"] != "queued":
            return
        cur.execute(
            """UPDATE refund_operation o SET status='dispatching',updated_at=clock_timestamp(),
                       reconcile_until=clock_timestamp()+p.timeout_seconds * interval '1 second'
                       FROM refund_reconcile_policy p WHERE o.id=%s AND p.merchant=o.merchant""",
            (op["id"],),
        )
        if cur.rowcount != 1:
            raise ValueError("缺少该商户的退款对账期限")
        audit(cur, op, "dispatch_started", payload=op["frozen"])
    try:
        receipt = send_to_provider(op)
    except (TimeoutError, psycopg.OperationalError):
        with connect() as conn, conn.cursor() as cur:
            op = locked_operation(cur, operation_id)
            if op["status"] == "dispatching":
                audit(cur, op, "response_unknown")
                cur.execute(
                    "UPDATE refund_operation SET status='unknown',updated_at=clock_timestamp() WHERE id=%s",
                    (op["id"],),
                )
                enqueue(cur, operation_id)
        return
    with connect() as conn, conn.cursor() as cur:
        op = locked_operation(cur, operation_id)
        project_receipt(cur, op, receipt)


def provider_event(operation_id, event_id, kind):
    """Operator-only simulator interface. A source event and its local effects commit together."""
    if kind not in PROGRESS or not event_id.strip():
        raise ValueError("无效的渠道回执")
    with connect() as conn, conn.cursor() as cur:
        op = locked_operation(cur, operation_id)
        if op["status"] in ("dispatching", "unknown", "manual_review"):
            reconcile(cur, op, schedule=False)
            op = locked_operation(cur, operation_id)
        return apply_progress(cur, op, event_id, kind)


def apply_progress(cur, op, event_id, kind):
    source = PAYMENT if kind.startswith("funds_") else PROVIDER
    after, funds, text = PROGRESS[kind]
    if op["status"] != "accepted":
        raise ValueError("渠道尚未受理该操作")
    if not record_event(cur, op, source, event_id, kind):
        return False
    current = op["after_sale_status"], op["funds_status"]
    if current == (after, funds):
        return False
    allowed = {
        "awaiting_return": {("under_review", "not_started")},
        "approved": {("under_review", "not_started"), ("awaiting_return", "not_started")},
        "rejected": {("under_review", "not_started"), ("awaiting_return", "not_started")},
        "funds_processing": {("approved", "not_started")},
        "funds_completed": {("approved", "processing")},
    }
    if current not in allowed[kind] or (
        kind == "awaiting_return" and op["frozen"]["method"] != "return_refund"
    ):
        raise ValueError("渠道回执与本单办理方式或当前状态不符")
    cur.execute(
        """UPDATE refund_operation SET after_sale_status=%s,funds_status=%s,updated_at=clock_timestamp()
                   WHERE id=%s""",
        (after, funds, op["id"]),
    )
    if kind == "rejected":
        cur.execute("DELETE FROM refund_unit_claim WHERE operation_id=%s", (op["id"],))
    notice(cur, op, f"售后号 {op['upstream_ref']}。{text}", source)
    return True


async def retry_stalled(app):
    # The library's heartbeat test and retry transition share one row lock so two
    # live supervisors cannot requeue a job after another worker has reclaimed it.
    query = """
            WITH stalled AS MATERIALIZED (
                SELECT j.id FROM procrastinate_jobs j
                LEFT JOIN procrastinate_workers w ON w.id=j.worker_id
                WHERE j.queue_name=%(queue)s AND j.status='doing'
                  AND (w.id IS NULL OR w.last_heartbeat < now()-interval '6 seconds')
                FOR UPDATE OF j SKIP LOCKED
            )
            SELECT procrastinate_retry_job_v2(id,now(),NULL,NULL,NULL) FROM stalled
        """
    while True:
        try:
            await app.connector.execute_query_async(query, queue=QUEUE)
        except ConnectorException as error:
            if not isinstance(error.__cause__, psycopg.OperationalError):
                raise
            logging.getLogger(__name__).warning("退款 worker 与队列暂时失去连接，稍后继续检查滞留任务")
        await asyncio.sleep(2)


async def serve():
    app = worker_app(process)
    async with app.open_async():
        async with asyncio.TaskGroup() as tasks:
            watcher = tasks.create_task(retry_stalled(app))
            try:
                await app.run_worker_async(
                    queues=[QUEUE],
                    listen_notify=False,
                    fetch_job_polling_interval=0.3,
                    update_heartbeat_interval=1,
                    stalled_worker_timeout=6,
                    install_signal_handlers=sys.platform != "win32",
                )
            finally:
                watcher.cancel()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="command")
    event = subs.add_parser("event", help="录入模拟渠道回执")
    event.add_argument("operation_id", type=UUID)
    event.add_argument("event_id")
    event.add_argument("kind", choices=PROGRESS)
    check = subs.add_parser("reconcile", help="按原操作号重新核对人工待查记录")
    check.add_argument("operation_id", type=UUID)
    args = parser.parse_args()
    if args.command and "SERVICE_DATABASE_URL" not in os.environ:
        from pathlib import Path
        from psycopg.conninfo import make_conninfo
        local = Path(__file__).resolve().parents[1] / ".local/pg-password"
        os.environ["SERVICE_DATABASE_URL"] = make_conninfo(
            dbname="postgres", user="postgres", host="127.0.0.1",
            port=os.getenv("SERVICE_PG_PORT", "55439"), password=local.read_text().strip(),
        )
    if args.command == "event":
        print("已更新" if provider_event(args.operation_id, args.event_id, args.kind) else "已记录同一状态")
    elif args.command == "reconcile":
        with connect() as conn, conn.cursor() as cur:
            op = locked_operation(cur, args.operation_id)
            if op["status"] != "manual_review":
                raise ValueError("该操作不在人工核对中")
            reconcile(cur, op, schedule=False)
    else:
        factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
        with asyncio.Runner(loop_factory=factory) as runner:
            runner.run(serve())


if __name__ == "__main__":
    main()
