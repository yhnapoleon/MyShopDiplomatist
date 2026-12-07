"""Scoped function-call registry for the local order and after-sale adapters."""

import base64
import binascii
import json
from dataclasses import dataclass
from datetime import date, datetime
from typing import Annotated, Callable, Literal
from uuid import uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from .db import transaction


class Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


Ref = Annotated[str, Field(min_length=1, max_length=100, pattern=r"\S")]


class OrderList(Arguments):
    order_ref: Ref | None = None
    color: Ref | None = None
    product: Ref | None = None
    placed_on: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    limit: int = Field(default=20, ge=1, le=50)
    cursor: str | None = Field(default=None, min_length=1, max_length=800)

    @field_validator("cursor")
    @classmethod
    def pagination_key(cls, value):
        unpack_cursor(value)
        return value

    @field_validator("placed_on")
    @classmethod
    def calendar_date(cls, value):
        if value is not None:
            date.fromisoformat(value)
        return value


class Order(Arguments):
    order_ref: Ref


class KnowledgeQuery(Arguments):
    question: str = Field(min_length=1, max_length=1000, pattern=r"\S")
    sku: Ref | None = None
    reference_sku: Ref | None = None
    target_size: Ref | None = None
    reference_size: Ref | None = None
    device: Ref | None = None
    cable: Ref | None = None
    order_ref: Ref | None = None
    line: Ref | None = None
    region: Ref | None = None
    activity: Ref | None = None
    topic: Literal["size", "wash", "compatibility", "activity", "return", "faq"] | None = Field(
        default=None, description="商品自身规格用 faq；商品与具体外设的适配关系才用 compatibility。")


class Line(Order):
    line: Ref


class Shipment(Line):
    package: Ref | None = None


class BuyerConditions(Arguments):
    quotes: list[str] = Field(min_length=1,description="直接复制买家说明原因或商品状态的原话；仅根据这些引文填写已知字段。")
    reason: str | None = None
    packaging: bool | None = None
    manual: bool | None = None
    accessories: bool | None = None
    unworn: bool | None = None
    tags: bool | None = None
    dispute: Literal["quality","battery","damage","empty"] | None = None
    no_return: bool = False
    target: str | None = None


def buyer_conditions(cur, conv, conditions):
    cur.execute("""SELECT payload->>'text' AS text FROM conversation_event WHERE conversation_id=%s
                   AND payload->>'role'='buyer' ORDER BY seq DESC LIMIT 40""",(conv["id"],))
    utterances=[r["text"] or "" for r in cur.fetchall()]
    if any(not q.strip() or not any(q in text for text in utterances) for q in conditions.quotes):
        raise HTTPException(422,"状态或原因需要能在本会话找到逐字买家引文。")
    return conditions.model_dump()


class Preview(Line):
    conditions: BuyerConditions | None = None
    quantity: Annotated[int, Field(ge=1)] | Literal["remaining"]
    reason: str = Field(min_length=1, max_length=500, pattern=r"\S")
    method: Literal["refund_only", "return_refund", "仅退款", "退货退款"] | None = None


class TicketQuery(Arguments):
    ticket_ref: Ref


def get_ticket(cur, conv, case, args):
    from .tickets import lookup
    return lookup(cur, conv, args.ticket_ref)


class AfterSale(Arguments):
    operation_id: Ref = Field(description="操作号或上游售后号")


def scope(conv):
    return {"merchant": conv["merchant"], "buyer": conv["buyer"]}


LINE_SELECT = """
    SELECT l.order_ref,l.line,l.label,l.color,l.variant AS sku,l.placed_at::text,
           t.purchased_quantity AS quantity,t.fulfillment,t.version,
           COALESCE((SELECT jsonb_agg(jsonb_build_object('package',c.package,'quantity',c.quantity)
                                      ORDER BY c.package)
                     FROM shipment_component c WHERE (c.merchant,c.buyer,c.order_ref,c.line)
                         =(l.merchant,l.buyer,l.order_ref,l.line)), '[]'::jsonb) AS packages
    FROM order_line l LEFT JOIN refund_line_terms t USING(merchant,buyer,order_ref,line)
    WHERE l.merchant=%(merchant)s AND l.buyer=%(buyer)s
"""


def unpack_cursor(cursor):
    if cursor is None:
        return None, None, None
    try:
        payload = json.loads(base64.b64decode(cursor, altchars=b"-_", validate=True))
        if (
            not isinstance(payload, list)
            or len(payload) != 3
            or not all(
                isinstance(part, str) and 0 < len(part) <= 100 and "\x00" not in part for part in payload
            )
        ):
            raise ValueError
        datetime.fromisoformat(payload[0])
    except (ValueError, UnicodeError, binascii.Error):
        raise HTTPException(422, "订单分页游标无效。") from None
    return tuple(payload)


def list_orders(cur, conv, case, args):
    after, after_order, after_line = unpack_cursor(args.cursor)
    cur.execute(
        LINE_SELECT
        + """
        AND (%(order_ref)s::text IS NULL OR l.order_ref=%(order_ref)s)
        AND (%(order_ref)s::text IS NOT NULL OR NOT EXISTS (
            SELECT FROM demo_journey j WHERE j.order_ref=l.order_ref AND j.conversation_id<>%(cid)s))
        AND (%(color)s::text IS NULL OR l.color=%(color)s)
        AND (%(product)s::text IS NULL OR strpos(l.label,%(product)s)>0 OR l.variant=%(product)s)
        AND (%(placed_on)s::date IS NULL OR l.placed_at::date=%(placed_on)s::date)
        AND (%(after)s::timestamp IS NULL OR (l.placed_at,l.order_ref,l.line)>
                    (%(after)s::timestamp,%(after_order)s::text,%(after_line)s::text))
        ORDER BY l.placed_at,l.order_ref,l.line LIMIT %(fetch)s""",
        dict(
            args.model_dump(),
            **scope(conv),
            cid=str(conv["id"]),
            after=after,
            after_order=after_order,
            after_line=after_line,
            fetch=args.limit + 1,
        ),
    )
    rows = cur.fetchall()
    items = rows[: args.limit]
    cursor = None
    if len(rows) > args.limit:
        key = [items[-1][field] for field in ("placed_at", "order_ref", "line")]
        cursor = base64.urlsafe_b64encode(json.dumps(key).encode()).decode()
    return {"items": items, "next_cursor": cursor}


def get_order(cur, conv, case, args):
    cur.execute(
        LINE_SELECT + " AND l.order_ref=%(order_ref)s ORDER BY l.line",
        dict(scope(conv), order_ref=args.order_ref),
    )
    rows = cur.fetchall()
    if not rows:
        raise HTTPException(404, "订单不可用。")
    cur.execute(
        """SELECT l.line,l.purchased_attributes,t.unit_cents,t.currency,c.activity,c.region,
                  (SELECT jsonb_agg(jsonb_build_object('ticket',st.ref,'package',r.package,
                          'status',COALESCE(p.status,'等待仓库发货')) ORDER BY st.ref)
                   FROM complaint_replacement r JOIN service_ticket st USING(case_id)
                   LEFT JOIN parcel p ON (p.merchant,p.package)=(r.merchant,r.package)
                   WHERE (r.merchant,r.buyer,r.order_ref,r.line)=(l.merchant,l.buyer,l.order_ref,l.line)) AS replacements,
                  COALESCE(l.purchased_attributes->>'sku', (SELECT v.product FROM store_visit v JOIN conversation owner ON owner.id=v.conversation_id
                   WHERE v.order_ref=l.order_ref AND l.line='1' AND (owner.merchant,owner.buyer)=(l.merchant,l.buyer))) AS catalog_sku,
                  (SELECT sum(cent) FROM unnest(t.unit_cents) cent) AS paid_cents,
                  (SELECT CASE WHEN count(*)=1 THEN min(o.created_at)::text END FROM refund_operation o
                   WHERE (o.merchant,o.buyer,o.order_ref,o.line)=(l.merchant,l.buyer,l.order_ref,l.line)) AS submitted_at
           FROM order_line l LEFT JOIN order_campaign c USING(merchant,buyer,order_ref,line)
           LEFT JOIN refund_line_terms t USING(merchant,buyer,order_ref,line)
           WHERE l.merchant=%s AND l.buyer=%s AND l.order_ref=%s""",
        (conv["merchant"], conv["buyer"], args.order_ref),
    )
    facts = {r["line"]: r for r in cur.fetchall()}
    amounts = [r["paid_cents"] for r in facts.values()]
    for row in rows:
        row.update(facts[row["line"]])
        if not row["replacements"]:
            del row["replacements"]
        row["order_paid_cents"] = sum(amounts) if None not in amounts else None
    return {"order_ref": args.order_ref, "items": rows}


def get_shipment(cur, conv, case, args):
    params = dict(scope(conv), **args.model_dump())
    cur.execute(
        "WITH selected AS ("
        + LINE_SELECT
        + " AND l.order_ref=%(order_ref)s AND l.line=%(line)s)"
        + """
        SELECT selected.*,COALESCE((SELECT CASE WHEN selected.fulfillment='unshipped' THEN
               (SELECT COALESCE(sum(o.quantity),0) FROM refund_operation o
                WHERE (o.merchant,o.buyer,o.order_ref,o.line)=(c.merchant,c.buyer,v.order_ref,selected.line)
                  AND o.funds_status='completed') ELSE v.canceled_before_ship END
               FROM store_visit v JOIN conversation c
               ON c.id=v.conversation_id WHERE v.order_ref=selected.order_ref AND c.merchant=%(merchant)s AND c.buyer=%(buyer)s),0)
               AS canceled_before_ship,COALESCE((SELECT jsonb_agg(to_jsonb(observation) ORDER BY observation.package)
        FROM (
        SELECT c.package,c.quantity,c.replacement_ticket,p.status,p.scanned_at,'模拟承运商轨迹'::text AS source,
               (SELECT jsonb_agg(jsonb_build_object('scanned_at',s.scanned_at,'status',s.status,
                                                    'source',s.source) ORDER BY s.scanned_at,s.status)
                FROM shipment_scan s WHERE (s.merchant,s.package)=(c.merchant,c.package)) AS scans,
               (SELECT jsonb_object_agg(d.kind,jsonb_build_object('arrival_at',d.arrival_at::text,
                            'reported_at',d.reported_at::text,'source',d.source))
                FROM shipment_delivery_time d WHERE (d.merchant,d.package)=(c.merchant,c.package)) AS times
        FROM tracked_order_parcel c JOIN parcel p USING(merchant,package)
        WHERE c.merchant=%(merchant)s AND c.buyer=%(buyer)s AND c.order_ref=%(order_ref)s AND c.line=%(line)s
        AND (%(package)s::text IS NULL OR c.package=%(package)s)
        ) observation),'[]'::jsonb) AS observations FROM selected""",
        params,
    )
    line = cur.fetchone()
    if not line:
        raise HTTPException(404, "订单商品不可用。")
    observations = line.pop("observations")
    mapped = line["packages"]
    all_quantities_known = all(p["quantity"] is not None for p in mapped)
    unassigned = (
        line["quantity"] - line["canceled_before_ship"] - sum(p["quantity"] for p in mapped)
        if line["quantity"] is not None and all_quantities_known
        else None
    )
    if line["fulfillment"] == "unshipped" and not mapped:
        link_status = "unshipped"
    elif mapped and unassigned == 0:
        link_status = "complete"
    else:
        link_status = "needs_verification"
    packages = []
    for row in observations:
        times = row.pop("times") or {}
        scans = row["scans"] or []
        if scans:
            latest = next(
                (
                    s
                    for s in reversed(scans)
                    if s["scanned_at"] == scans[-1]["scanned_at"] and s["status"] == row["status"]
                ),
                scans[-1],
            )
            row.update(latest)
        delivered = next((s for s in reversed(scans) if s["status"].startswith("已签收")), None)
        packages.append(
            dict(
                row,
                delivery_scan=delivered,
                estimated_at=times.get("estimated"),
                promised_at=times.get("promised"),
                line=line["line"],
                label=line["label"],
                sku=line["sku"],
            )
        )
    if args.package and not packages:
        raise HTTPException(404, "该商品的包裹不可用。")
    # Compatibility fields refer to a single parcel only. Every split is explicit.
    single = packages[0] if len(packages) == 1 else {}
    return dict(
        line,
        packages=packages,
        link_status=link_status,
        unassigned_quantity=unassigned,
        package=single.get("package"),
        status=single.get("status"),
        scanned_at=single.get("scanned_at"),
    )


def refund_options(cur, conv, case, args):
    from .refunds import refund_options as read_options

    return read_options(cur, conv, args.order_ref, args.line)


def preview(cur, conv, case, args):
    from .refunds import preview as make_preview

    fields = args.model_dump(exclude={"conditions"})
    if args.conditions:
        fields["conditions"] = buyer_conditions(cur,conv,args.conditions)
    elif conv.get("_customer_model"):
        raise HTTPException(422,"退款预览需要 conditions，包括买家原话、原因及已知退件情况。")
    return make_preview(cur, conv, case, **fields)


def after_sale(cur, conv, case, args):
    from .refunds import get_after_sale

    result=get_after_sale(cur, conv, args.operation_id)
    cur.execute("""SELECT parcel,booked_at::text,scanned_at::text,max_cents,policy_version,decision,approved
                FROM care_pickup WHERE operation_id=%s""",(result["operation_id"],))
    result["pickup"]=cur.fetchone()
    return result


def knowledge(cur, conv, case, args):
    from .knowledge_chat import buyer_search

    return buyer_search(cur, conv, case, args)


@dataclass(frozen=True)
class Tool:
    model: type[Arguments]
    adapter: Callable
    description: str
    mode: str = "read"
    version: int = 1
    public: bool = False


REGISTRY = {
    "get_ticket": Tool(TicketQuery, get_ticket, "按工单号或升级编号查询本人本店的办理进度。"),
    "search_knowledge": Tool(KnowledgeQuery, knowledge, "查询本店商品规格、兼容条件和适用政策原文。", public=True),
    "list_my_orders": Tool(OrderList, list_orders, "按日期、颜色、商品或订单号分页查询本人本店订单行。"),
    "get_order": Tool(Order, get_order, "读取本人本店一笔订单的全部商品行、件数与包裹关联。"),
    "get_shipment": Tool(Shipment, get_shipment, "按订单行查看各包裹件数、承运商扫描和送达时间依据。"),
    "get_refund_options": Tool(Line, refund_options, "只读询价。quantity_quotes 按可退件数逐一给出对应总额（分），已扣除占用件；另返回退回条件及去向。"),
    "get_after_sale": Tool(AfterSale, after_sale, "按操作号或售后号查看本人的申请、审核与资金状态。"),
    "preview_refund": Tool(Preview, preview, "在退款事项中按商品、数量和原因试算并生成待确认预览。", "preview"),
}


def describe(cur, conv, channel):
    guest = conv["buyer"].startswith("guest:")
    cur.execute("SELECT tool FROM merchant_tool_permission WHERE merchant=%s AND enabled", (conv["merchant"],))
    allowed = {row["tool"] for row in cur.fetchall()}
    return [
        {
            "type": "function",
            "function": {
                "name": name,
                "description": tool.description,
                "parameters": tool.model.model_json_schema(),
            },
            "version": tool.version,
            "mode": tool.mode,
        }
        for name, tool in REGISTRY.items()
        if name in allowed and (tool.public or not guest) and (tool.mode == "read" or channel == "dialogue")
    ]


def json_value(value):
    return json.dumps(value, ensure_ascii=False, default=str)


def trace_step(audit, statement, params):
    audit.execute(statement, params)
    audit.connection.commit()


def invoke(cur, conv, name, arguments, *, case=None, turn_id=None, channel="dialogue"):
    """Scope and execution context originate in the server, never in model arguments."""
    call_id = str(uuid4())
    tool = REGISTRY.get(name)
    context = case or {}
    turn = turn_id or conv.get("_turn_id")
    guest = conv["buyer"].startswith("guest:")
    with transaction() as audit:
        trace_step(
            audit,
            """INSERT INTO gateway_call
            (call_id,conversation_id,case_id,turn_id,merchant,buyer,role,owner,case_version,
             channel,tool,tool_version,proposed) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb)""",
            (
                call_id,
                str(conv["id"]),
                str(context["id"]) if context else None,
                str(turn) if turn else None,
                conv["merchant"],
                conv["buyer"],
                "guest" if guest else "buyer",
                context.get("owner"),
                context.get("version"),
                channel,
                name,
                tool.version if tool else None,
                json_value(arguments),
            ),
        )
        sent = False
        try:
            if not tool:
                raise HTTPException(404, "未知工具。")
            if guest and not tool.public:
                raise HTTPException(403, "请先登录买家账号。")
            if context.get("conversation_id") and str(context["conversation_id"]) != str(conv["id"]):
                raise HTTPException(403, "该事项不属于当前会话。")
            cur.execute(
                "SELECT enabled FROM merchant_tool_permission WHERE merchant=%s AND tool=%s",
                (conv["merchant"], name),
            )
            permission = cur.fetchone()
            if not permission or not permission["enabled"]:
                raise HTTPException(403, "本店未开放该工具。")
            if tool.mode == "preview" and (
                channel != "dialogue" or context.get("kind") != "refund" or context.get("owner") != "bot"
            ):
                raise HTTPException(403, "请在机器人负责的退款事项内生成预览。")
            try:
                args = tool.model.model_validate(arguments)
            except ValidationError as exc:
                raise HTTPException(
                    422, exc.errors(include_url=False, include_input=False, include_context=False)
                ) from None
            trace_step(
                audit,
                """UPDATE gateway_call SET dispatched_at=clock_timestamp(),outcome='dispatched',
                            sent=%s::jsonb WHERE call_id=%s""",
                (json_value(args.model_dump(exclude_none=True)), call_id),
            )
            sent = True
            result = tool.adapter(cur, conv, case, args)
            update = """UPDATE gateway_call SET outcome='succeeded',result=%s::jsonb,finished_at=clock_timestamp()
                        WHERE call_id=%s"""
            if tool.mode == "preview":
                cur.execute(update, (json_value(result), call_id))
            else:
                trace_step(audit, update, (json_value(result), call_id))
            return result
        except Exception as exc:
            reason = type(exc).__name__
            if isinstance(exc, HTTPException):
                reason = exc.detail if isinstance(exc.detail, str) else json_value(exc.detail)
            trace_step(
                audit,
                """UPDATE gateway_call SET outcome=%s,reason=%s,finished_at=clock_timestamp()
                            WHERE call_id=%s""",
                ("failed" if sent else "rejected", reason, call_id),
            )
            raise
