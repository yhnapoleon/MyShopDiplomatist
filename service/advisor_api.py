"""Read the same recorded decision in both portals and close the resulting service tasks."""

from uuid import UUID
from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field
from .advisor_catalog import FIELD_NAMES
from .db import transaction
from .knowledge_api import Operator
from .turns import publish


class Note(BaseModel):
    text: str = Field(min_length=1, max_length=450, pattern=r"\S")


REFUNDS = """SELECT o.id,o.order_ref,o.frozen->>'label' AS label,o.status,o.after_sale_status AS after,
          o.funds_status AS funds,o.frozen->>'method' AS method,o.amount_cents AS amount,
          p.conversation_id,b.parcel AS booking,b.scanned_at AS pickup_scan,b.decision AS fast_decision,
          COALESCE(b.max_cents,pol.max_cents) AS fast_limit,COALESCE(b.policy_version,pol.version) AS fast_version,
          (SELECT max(received_at) FROM refund_provider_event ev WHERE ev.operation_id=o.id AND ev.kind='funds_completed') AS paid_at,
          o.upstream_ref,r.parcel AS return_parcel,r.received_at FROM refund_operation o
          JOIN refund_preview p ON p.id=o.preview_id LEFT JOIN store_return_parcel r ON r.operation_id=o.id
          LEFT JOIN care_pickup b ON b.operation_id=o.id JOIN care_fast_policy pol ON pol.merchant=o.merchant
          WHERE o.merchant=%s"""


def register(app, identity):
    @app.get("/v1/buyer/profile")
    def profile(actor=Depends(identity)):
        with transaction() as cur:
            cur.execute(
                "SELECT field,value,source,seq,observations,updated_at FROM buyer_memory WHERE merchant=%s AND buyer=%s ORDER BY updated_at DESC,field",
                (actor["merchant"], actor["buyer"]),
            )
            return [dict(r, label=FIELD_NAMES[r["field"]]) for r in cur.fetchall()]

    @app.post("/v1/buyer/profile/{field}/forget")
    def forget(field: str, actor=Depends(identity)):
        with transaction() as cur:
            cur.execute(
                "DELETE FROM buyer_memory WHERE merchant=%s AND buyer=%s AND field=%s",
                (actor["merchant"], actor["buyer"], field),
            )
        return {"ok": True}

    @app.get("/v1/merchant/advisor")
    def console(actor: Operator):
        with transaction() as cur:
            tenant = (actor["merchant"],)
            cur.execute(
                """SELECT e.conversation_id,e.seq,e.payload->'decision' AS decision,e.payload->>'text' AS answer,
                        (SELECT b.payload->>'text' FROM conversation_event b WHERE b.conversation_id=c.id
                         AND b.seq<e.seq AND b.payload->>'role'='buyer' AND b.payload->>'case_id'=e.payload->>'case_id'
                         ORDER BY b.seq DESC LIMIT 1) AS question,c.buyer,v.goal,t.accepted_at
                        FROM conversation_event e JOIN conversation c ON c.id=e.conversation_id
                        JOIN case_view v ON v.id::text=e.payload->>'case_id'
                        LEFT JOIN LATERAL (SELECT accepted_at FROM turn WHERE conversation_id=c.id AND input_seq<=e.seq
                          ORDER BY input_seq DESC LIMIT 1) t ON true
                        WHERE c.merchant=%s AND e.payload ? 'decision' ORDER BY t.accepted_at DESC NULLS LAST,e.seq DESC LIMIT 100""",
                tenant,
            )
            decisions = cur.fetchall()
            cur.execute(
                "SELECT * FROM service_followup WHERE merchant=%s ORDER BY (status='待处理') DESC,id DESC",
                tenant,
            )
            followups = cur.fetchall()
            cur.execute(
                "SELECT * FROM exchange_request WHERE merchant=%s ORDER BY created_at DESC",
                tenant,
            )
            exchanges = cur.fetchall()
            cur.execute(REFUNDS + " ORDER BY o.created_at DESC", tenant)
            return dict(
                decisions=decisions,
                followups=followups,
                exchanges=exchanges,
                refunds=cur.fetchall(),
            )

    @app.post("/v1/merchant/advisor/followups/{ref}")
    def respond(ref: int, body: Note, actor: Operator):
        with app.state.store.write() as cur:
            cur.execute(
                """UPDATE service_followup SET status='已回复',reply=%s WHERE id=%s AND merchant=%s
                           AND status='待处理' RETURNING *""",
                (body.text, ref, actor["merchant"]),
            )
            item = cur.fetchone()
            if not item:
                raise HTTPException(409, "跟进单已处理或不可访问。")
            cur.execute("SELECT conversation_id,case_id FROM care_commitment WHERE followup_id=%s ORDER BY due_at DESC NULLS LAST LIMIT 1",(ref,))
            care = cur.fetchone()
            if care and care["conversation_id"] != item["conversation_id"]:
                publish(cur,care["conversation_id"],dict(role="human",case_id=str(care["case_id"]),text=f"跟进单 F-{ref} · {body.text}"))
            publish(
                cur,
                item["conversation_id"],
                dict(
                    role="human",
                    text=f"跟进单 F-{ref} · {item['parcel'] or item['order_ref']}：{body.text}",
                ),
            )
        return {"ok": True}

    @app.get("/v1/buyer/refunds")
    def refunds(actor=Depends(identity)):
        with transaction() as cur:
            cur.execute(
                REFUNDS + " AND o.buyer=%s ORDER BY o.created_at DESC",
                (actor["merchant"], actor["buyer"]),
            )
            return cur.fetchall()

    @app.post("/v1/buyer/refunds/{ref}/return")
    def return_parcel(ref: UUID, body: Note, actor=Depends(identity)):
        with transaction() as cur:
            cur.execute(
                """SELECT after_sale_status FROM refund_operation WHERE id=%s AND merchant=%s AND buyer=%s FOR UPDATE""",
                (str(ref), actor["merchant"], actor["buyer"]),
            )
            row = cur.fetchone()
            if not row or row["after_sale_status"] != "awaiting_return":
                raise HTTPException(409, "这笔申请当前无需寄回。")
            cur.execute(
                """INSERT INTO store_return_parcel(operation_id,parcel) VALUES(%s,%s) ON CONFLICT(operation_id) DO NOTHING RETURNING parcel""",
                (str(ref), body.text.strip()),
            )
            if not cur.fetchone():
                raise HTTPException(409, "已登记退件。")
        return {"ok": True}

    @app.get("/v1/buyer/exchanges")
    def exchanges(actor=Depends(identity)):
        with transaction() as cur:
            cur.execute(
                "SELECT * FROM exchange_request WHERE merchant=%s AND buyer=%s ORDER BY created_at DESC",
                (actor["merchant"], actor["buyer"]),
            )
            return cur.fetchall()

    def advance_exchange(ref, actor, status, next_status, field, tracking, buyer=None):
        with app.state.store.write() as cur:
            cur.execute(
                """SELECT x.*,v.conversation_id FROM exchange_request x JOIN case_view v ON v.id=x.case_id
                         WHERE x.id=%s AND x.merchant=%s AND (%s::text IS NULL OR x.buyer=%s) FOR UPDATE OF x""",
                (ref, actor["merchant"], buyer, buyer),
            )
            row = cur.fetchone()
            if not row:
                raise HTTPException(404, "找不到这笔换货申请。")
            if row["status"] != status:
                raise HTTPException(409, "换货状态已更新。")
            cur.execute(
                f"UPDATE exchange_request SET status=%s,{field}=%s WHERE id=%s",
                (next_status, tracking, ref),
            )
            publish(
                cur,
                row["conversation_id"],
                dict(
                    role="notice",
                    case_id=str(row["case_id"]),
                    text=f"{row['order_ref']} · 换货{next_status}，物流单号 {tracking}。",
                ),
            )
        return {"ok": True}

    @app.post("/v1/buyer/exchanges/{ref}/return")
    def send_back(ref: UUID, body: Note, actor=Depends(identity)):
        return advance_exchange(
            ref,
            actor,
            "待寄回",
            "待商家验收",
            "return_ref",
            body.text.strip(),
            actor["buyer"],
        )

    @app.post("/v1/merchant/advisor/exchanges/{ref}/replace")
    def replacement(ref: UUID, body: Note, actor: Operator):
        return advance_exchange(
            ref, actor, "待商家验收", "已补发", "replacement_ref", body.text.strip()
        )
