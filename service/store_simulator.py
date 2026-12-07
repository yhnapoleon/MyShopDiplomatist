"""Advance the other parties only for explicitly enrolled local shopping scenarios."""
import logging
from uuid import NAMESPACE_URL, uuid5
from fastapi import HTTPException
from .db import transaction
from .ownership import change
from .storefront import Fulfil, RefundEvent, fulfill, review

log=logging.getLogger(__name__)

READY = """
SELECT v.conversation_id AS cid,v.order_ref,c.merchant,COALESCE(v.scenario,'merchant_service') AS scenario,t.fulfillment,
       o.id AS op,o.after_sale_status AS after,o.method,o.received_at,k.id AS ticket,k.owner,k.version,
       EXISTS (SELECT FROM case_view cv JOIN service_ticket st ON st.case_id=cv.id WHERE cv.conversation_id=c.id
               AND cv.kind='complaint' AND cv.phase='resolved' AND cv.state->'complaint_target'->>'order_ref'=v.order_ref
               AND st.evidence->>'confirmed_empty'='true') AS empty_parcel
FROM store_visit v JOIN conversation c ON c.id=v.conversation_id
JOIN LATERAL (SELECT * FROM refund_line_terms x WHERE (x.merchant,x.buyer,x.order_ref)=(c.merchant,c.buyer,v.order_ref) ORDER BY (x.fulfillment='unshipped'),x.line LIMIT 1) t ON true
LEFT JOIN LATERAL (SELECT op.id,op.after_sale_status,op.frozen->>'method' AS method,rp.received_at
    FROM refund_operation op LEFT JOIN store_return_parcel rp ON rp.operation_id=op.id WHERE op.order_ref=v.order_ref
    AND op.merchant=c.merchant AND op.buyer=c.buyer AND op.status='accepted'
    AND (op.after_sale_status IN ('under_review','approved') OR (op.after_sale_status='awaiting_return' AND rp.parcel IS NOT NULL))
    ORDER BY op.created_at LIMIT 1) o ON true
LEFT JOIN LATERAL (SELECT cv.id,cv.owner,cv.version FROM case_view cv JOIN service_ticket st ON st.case_id=cv.id
    WHERE cv.conversation_id=c.id AND cv.phase<>'resolved' AND cv.owner IN ('queue','specialist')
    AND cv.kind='complaint' AND cv.state->'complaint_target'->>'order_ref'=v.order_ref
    AND (st.assigned_to IS NULL OR st.assigned_to='specialist') AND st.queue<>'主管'
    ORDER BY cv.created_seq LIMIT 1) k ON true
WHERE v.simulation_error IS NULL AND
    ((COALESCE(v.scenario,'merchant_service')='merchant_service' AND (t.fulfillment='shipped' OR o.after_sale_status='approved'))
     OR (v.scenario<>'merchant_service' AND
    (o.id IS NOT NULL OR k.id IS NOT NULL OR
    (v.scenario IN ('shop_service','delivery_dispute') AND t.fulfillment IN ('unshipped','shipped') AND NOT EXISTS
       (SELECT FROM refund_operation r WHERE r.order_ref=v.order_ref AND r.status<>'rejected' AND r.after_sale_status<>'rejected'
        AND r.funds_status<>'completed') AND (t.fulfillment='shipped' OR t.purchased_quantity>
             (SELECT COALESCE(sum(r.quantity),0) FROM refund_operation r WHERE r.order_ref=v.order_ref AND r.funds_status='completed'))))
)) ORDER BY v.created_at
"""

def advance(store,row):
    actor={"merchant":row["merchant"]}
    if row["scenario"]=="merchant_service":
        if row["after"]=="approved":
            review(row["order_ref"],row["op"],RefundEvent(action="settle"),actor)
        else:
            fulfill(row["order_ref"],Fulfil(action="deliver"),actor)
    elif row["ticket"]:
        action="claim" if row["owner"]=="queue" else "resolve"
        body={"action":action,"expected_version":row["version"]}
        if action=="resolve":
            if row['scenario']=='delivery_dispute':body['confirmed_empty']=True
            body["text"]=f"已核实订单 {row['order_ref']} 的包裹记录，并登记买家反馈的实收异常。可在原订单申请售后。"
        key=uuid5(NAMESPACE_URL,f"store-simulator:{row['ticket']}:{row['version']}:{action}")
        change(store,row["cid"],row["ticket"],dict(actor,agent="specialist"),key,body,staff=True)
    elif row["op"]:
        if row["after"]=="under_review":
            action="awaiting_return" if row["method"]=="return_refund" and not row["empty_parcel"] else "approved"
        elif row["after"]=="awaiting_return":
            action="approved" if row["received_at"] else "receive"
        else:
            action="settle"
        review(row["order_ref"],row["op"],RefundEvent(action=action),actor)
    else:
        action="ship" if row["fulfillment"]=="unshipped" else "deliver"
        fulfill(row["order_ref"],Fulfil(action=action),actor)

def run(store,stop):
    while not stop.wait(2):
        try:
            from .buyer_care import run_due
            from .fast_refund import collect_ready
            run_due(store)
            collect_ready()
            from .payment_watch import check_due
            check_due(store)
            from .freight import settle
            settle(store)
            from .replacements import scan_due
            with transaction() as cur:
                scan_due(cur)
            with transaction() as cur:
                cur.execute(READY)
                ready=cur.fetchall()
                cur.execute("""SELECT id,after_sale_status,funds_status FROM refund_operation WHERE status='accepted'
                    AND funds_status<>'completed' AND ((frozen->>'automatic'='true' AND after_sale_status='under_review') OR after_sale_status='approved')""")
                direct=cur.fetchall()
            from .refund_worker import provider_event
            for op in direct:
                kind='approved' if op['after_sale_status']=='under_review' else ('funds_processing' if op['funds_status']=='not_started' else 'funds_completed')
                provider_event(op['id'],f"direct-{op['id']}-{kind}",kind)
            for row in ready:
                if stop.is_set():
                    return
                try:
                    advance(store,row)
                except Exception as exc:
                    if isinstance(exc,HTTPException) and exc.status_code==409:
                        log.info("模拟事项 %s 将重新核对状态: %s",row["cid"],exc.detail)
                        continue
                    log.exception("模拟事项 %s 等待恢复",row["cid"])
                    with transaction() as cur:
                        cur.execute("UPDATE store_visit SET simulation_error=%s WHERE conversation_id=%s",
                                    ("模拟环境暂停，请重试或转商户工作台处理。",row["cid"]))
        except Exception:
            log.exception("读取模拟环境待办失败")
