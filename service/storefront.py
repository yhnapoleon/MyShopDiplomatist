"""Shopping visits share a conversation, the order ledger, parcel scans and service receipts."""
from typing import Literal
from uuid import UUID, uuid4

from psycopg2.extras import Json
from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field

from .db import transaction
from .buyer_reads import buyer_read
from .knowledge_api import Operator
from .refund_worker import provider_event
from .turns import owned

from .advisor_catalog import PRODUCTS as CATALOG, RELATIONS

class Selection(BaseModel):
    product: str = Field(min_length=1,max_length=80)
    option: str
    quantity: int = Field(ge=1, le=5)

class ReplacementStep(BaseModel):
    action: Literal["ship","scan"]
    expected_step: int = Field(ge=0)

class Checkout(Selection):
    extras: list[Selection] = Field(default_factory=list, max_length=12)
    quote_id: str | None = None


class CardObservation(BaseModel):
    stage: Literal["item_price", "quote", "payment", "shipment", "refund", "complaint"]
    subject: str = Field(min_length=1, max_length=120)
    choice: Literal["trust", "verify"] | None = None


def checkout_quote(cur, body, actor):
    from hashlib import sha256
    import json
    from .wiring_prices import basket

    choices = [body, *body.extras]
    if body.extras and actor["merchant"] != "electronics":
        raise HTTPException(422, "同单选购适用于数码店")
    counts = {}
    stock = {}
    for choice in choices:
        validate(choice, actor)
        if choice.product in counts:
            raise HTTPException(422, "同款商品请调整数量")
        counts[choice.product] = choice.quantity
        cur.execute("SELECT available FROM sale_stock WHERE merchant=%s AND sku=%s AND option=%s",
                    (actor["merchant"], choice.product, choice.option))
        row = cur.fetchone()
        stock[choice.product] = row["available"] if row else 0
    q = basket(counts, stock, body.product, actor["merchant"])
    for item, choice in zip(q["items"], choices, strict=True):
        item["option"] = choice.option
    terms = [(x["sku"], x["option"], x["cents"], x["unit_paid"]) for x in q["items"]]
    q["quote_id"] = sha256(json.dumps([terms, q["offer"]], sort_keys=True).encode()).hexdigest()
    return q


class ShoppingBrief(BaseModel):
    requirements: list[str] = Field(default_factory=list,max_length=12)
    relation: Literal["complement","alternative"] | None = None
    anchor: str | None = Field(default=None,max_length=80)
    purpose: str = Field(max_length=20)
    budget_yuan: int | None = Field(default=None, ge=1, le=10000)
    compared: list[str] = Field(max_length=2)
    filters: dict[Literal["family","category","cut","color","size","season"],str] = Field(default_factory=dict)
    scene_only: bool | None = None
    device_choices: tuple[Literal[0,1], Literal[0,1]] | None = None
    reference_cm: float | None = Field(default=None, gt=0, le=250)

class AdviceSelection(Selection):
    shopping_brief: ShoppingBrief | None = None

class Start(AdviceSelection):
    client_event_id: UUID
    scenario: Literal["merchant_service","shop_service","delivery_dispute","cancel_before_shipping"] | None = "merchant_service"

class Fulfil(BaseModel):
    action: Literal["pick","ship","deliver"]

class RefundEvent(BaseModel):
    action: Literal["awaiting_return","receive","approved","rejected","settle"]

def validate(selection, actor):
    item = CATALOG.get(selection.product)
    if not item or item["shop"] != actor["merchant"] or selection.option not in item["options"]:
        raise HTTPException(422,"这项商品规格不属于当前店铺")
    return item

# One visit has one checkout. All after-sales status comes from the operational tables.
SUMMARY = """
SELECT v.*,COALESCE((SELECT sum(t2.purchased_quantity)::int FROM refund_line_terms t2 WHERE (t2.merchant,t2.buyer,t2.order_ref)=(c.merchant,c.buyer,v.order_ref)),v.quantity) AS purchased_units,c.merchant,c.buyer,COALESCE(v.shopping_brief->'solution'->>'title',l.label) AS label,l.package,l.placed_at,p.scanned_at,p.status AS carrier,t.fulfillment,
       COALESCE((v.shopping_brief->'solution'->>'paid')::integer,t.unit_cents[1]) AS unit_cents,
       COALESCE((v.shopping_brief->'basket'->>'paid')::integer,(v.shopping_brief->'solution'->>'paid')::integer,
                 t.unit_cents[1]*v.quantity) AS paid_cents,
       COALESCE((SELECT jsonb_agg(jsonb_build_object('status',ss.status,'at',ss.scanned_at) ORDER BY ss.scanned_at)
          FROM shipment_scan ss WHERE ss.merchant=c.merchant AND ss.package=l.package),'[]'::jsonb) AS scans,
       COALESCE((SELECT jsonb_agg(jsonb_build_object('id',o.id,'amount',o.amount_cents,'quantity',o.quantity,
         'created_at',o.created_at,'status',o.status,'after',o.after_sale_status,'funds',o.funds_status,'ref',o.upstream_ref,
         'method',o.frozen->>'method','reason',o.frozen->>'reason','return_parcel',rp.parcel,'received_at',rp.received_at,'shipped_at',rp.shipped_at,
         'events',(SELECT COALESCE(jsonb_agg(jsonb_build_object('kind',e.kind,'at',e.received_at)
                       ORDER BY e.received_at),'[]'::jsonb) FROM refund_provider_event e WHERE e.operation_id=o.id))
         ORDER BY o.created_at) FROM refund_operation o LEFT JOIN store_return_parcel rp ON rp.operation_id=o.id
         WHERE (o.merchant,o.buyer,o.order_ref)=
         (c.merchant,c.buyer,v.order_ref)),'[]'::jsonb) AS refunds,
       COALESCE((SELECT jsonb_agg(jsonb_build_object('id',cv.id,'ref',st.ref,'created_at',st.created_at,'claimed_at',st.claimed_at,
         'closed_at',(SELECT max(happened_at) FROM ticket_event te WHERE te.case_id=cv.id AND te.action='resolve'),
         'phase',cv.phase,'result',st.result)
         ORDER BY cv.created_seq) FROM case_view cv JOIN service_ticket st ON st.case_id=cv.id
         WHERE cv.conversation_id=c.id),'[]'::jsonb) AS tickets,
       COALESCE((SELECT jsonb_agg(jsonb_build_object('ref',st.ref,'line',r.line,'label',ol.label,
         'original_package',r.original_package,'package',r.package,'step',r.step,'delivered',r.delivered,
         'status',COALESCE(rp.status,'等待仓库发货')) ORDER BY st.ref)
         FROM complaint_replacement r JOIN service_ticket st USING(case_id)
         JOIN order_line ol USING(merchant,buyer,order_ref,line) LEFT JOIN parcel rp ON
         (rp.merchant,rp.package)=(r.merchant,r.package)
         WHERE (r.merchant,r.buyer,r.order_ref)=(c.merchant,c.buyer,v.order_ref)),'[]'::jsonb) AS replacements
FROM store_visit v JOIN conversation c ON c.id=v.conversation_id
LEFT JOIN LATERAL (SELECT * FROM order_line ln WHERE (ln.merchant,ln.buyer,ln.order_ref)=(c.merchant,c.buyer,v.order_ref) ORDER BY (ln.package IS NULL),ln.line LIMIT 1) l ON true
LEFT JOIN refund_line_terms t ON (t.merchant,t.buyer,t.order_ref,t.line)=(l.merchant,l.buyer,l.order_ref,l.line)
LEFT JOIN parcel p ON (p.merchant,p.package)=(l.merchant,l.package)
"""

def read(cur,cid):
    cur.execute(SUMMARY+" WHERE c.id=%s",(str(cid),))
    value=cur.fetchone()
    if value and value["scenario"] in ("delivery_dispute","cancel_before_shipping"):
        cur.execute("""SELECT st.result,cv.phase,cv.state->'complaint_target'->>'order_ref' AS target
              FROM case_view cv JOIN service_ticket st ON st.case_id=cv.id
              WHERE cv.conversation_id=%s AND cv.kind='complaint'""",(str(cid),))
        resolved=any(t["phase"]=="resolved" and t["result"] and t["target"]==value["order_ref"] for t in cur.fetchall())
        completed=sum(r["quantity"] for r in value["refunds"] if r["funds"]=="completed")
        paid=bool(value["order_ref"])
        if value["scenario"]=="delivery_dispute":
            checks=[("已购买商品",paid),("包裹已签收",value["fulfillment"]=="delivered"),
                    ("本单签收争议已办结",resolved),("一件商品已退款到账",completed==1)]
        else:
            checks=[("已购买商品",paid),("发货前撤单",paid and not value["package"] and completed==value["quantity"]),
                    ("全款已退回模拟钱包",completed==value["quantity"])]
        value["checks"]=[{"goal":goal,"met":bool(met)} for goal,met in checks]
    return value

def fulfill(order:str,body:Fulfil,actor:Operator):
    with transaction() as cur:
        cur.execute("""SELECT c.* FROM conversation c JOIN store_visit v ON v.conversation_id=c.id
            WHERE c.merchant=%s AND v.order_ref=%s FOR UPDATE OF c""",(actor["merchant"],order))
        c=cur.fetchone()
        if not c:
            raise HTTPException(404,"本店没有这笔订单")
        cur.execute("SELECT conversation_id FROM store_visit WHERE conversation_id=%s FOR UPDATE",(c["id"],))
        visit=read(cur,c["id"])
        key=(c["merchant"],c["buyer"],order)
        if body.action=="pick" and visit["fulfillment"]=="unshipped":
            cur.execute("UPDATE store_visit SET picking_at=COALESCE(picking_at,now()) WHERE conversation_id=%s",(c["id"],))
            return read(cur,c["id"])
        if body.action=="ship" and visit["fulfillment"]=="unshipped":
            if any(r["status"]!="rejected" and r["after"]!="rejected" and r["funds"]!="completed" for r in visit["refunds"]):
                raise HTTPException(409,"该订单已有售后申请，请先处理售后")
            cur.execute("""SELECT t.line,t.purchased_quantity-(SELECT count(*) FROM refund_unit_claim f WHERE (f.merchant,f.buyer,f.order_ref,f.line)=(t.merchant,t.buyer,t.order_ref,t.line)) AS remaining,t.purchased_quantity FROM refund_line_terms t WHERE (merchant,buyer,order_ref)=(%s,%s,%s)""",key)
            lines=cur.fetchall()
            if not any(x['remaining'] for x in lines):
                raise HTTPException(409,"整单已退款，无待发商品")
            package="P-"+order[2:]
            cur.execute("""INSERT INTO parcel VALUES (%s,%s,'运输中 · 已揽收',to_char(localtimestamp,'YYYY-MM-DD HH24:MI:SS'))""",(c["merchant"],package))
            for x in lines:
                if x['remaining']:
                    cur.execute("UPDATE order_line SET package=%s WHERE (merchant,buyer,order_ref,line)=(%s,%s,%s,%s)",(package,*key,x['line']))
                    cur.execute("UPDATE shipment_component SET quantity=%s WHERE (merchant,buyer,order_ref,line,package)=(%s,%s,%s,%s,%s)",(x['remaining'],*key,x['line'],package))
            cur.execute("UPDATE store_visit SET canceled_before_ship=%s WHERE conversation_id=%s",(sum(x['purchased_quantity']-x['remaining'] for x in lines),str(c['id'])))
            from .parcel_advisor import start_route
            start_route(cur,c["merchant"],package)
            state="shipped"
        elif body.action=="deliver" and visit["fulfillment"]=="shipped":
            from .parcel_advisor import next_scan
            if not next_scan(cur,c["merchant"],visit["package"]):
                return read(cur,c["id"])
            cur.execute("""UPDATE parcel SET status='已签收 · 收件人',scanned_at=to_char(localtimestamp,'YYYY-MM-DD HH24:MI:SS')
                           WHERE merchant=%s AND package=%s""",(c["merchant"],visit["package"]))
            state="delivered"
        elif body.action=="deliver" and visit["fulfillment"]=="unshipped":
            raise HTTPException(409,"请先为订单发货")
        else:
            return visit
        cur.execute("UPDATE refund_line_terms SET fulfillment=%s WHERE (merchant,buyer,order_ref)=(%s,%s,%s) AND line IN (SELECT line FROM order_line WHERE merchant=%s AND buyer=%s AND order_ref=%s AND package IS NOT NULL)",
                    (state,*key,*key))
        return read(cur,c["id"])

def review(order:str,op:UUID,body:RefundEvent,actor:Operator):
    with transaction() as cur:
        cur.execute("""SELECT p.conversation_id,o.after_sale_status,o.frozen->>'method' AS method,rp.received_at
            FROM refund_operation o JOIN refund_preview p ON p.id=o.preview_id
            LEFT JOIN store_return_parcel rp ON rp.operation_id=o.id
            WHERE o.id=%s AND o.order_ref=%s AND o.merchant=%s""",(str(op),order,actor["merchant"]))
        link=cur.fetchone()
    if not link:
        raise HTTPException(404,"这笔订单没有对应的售后申请")
    if body.action=="receive":
        with transaction() as cur:
            cur.execute("""UPDATE store_return_parcel SET received_at=COALESCE(received_at,now())
                WHERE operation_id=%s RETURNING parcel""",(str(op),))
            if not cur.fetchone():
                raise HTTPException(409,"买家尚未寄回商品")
            return read(cur,link["conversation_id"]) or {"updated":True}
    if body.action=="approved" and link["method"]=="return_refund" and not link["received_at"]:
        raise HTTPException(409,"请先核对退件签收回执")
    kinds=["funds_processing","funds_completed"] if body.action=="settle" else [body.action]
    try:
        for kind in kinds:
            provider_event(str(op),"store-"+str(op)+"-"+kind,kind)
    except ValueError as exc:
        raise HTTPException(409,str(exc)) from exc
    with transaction() as cur:
        return read(cur,link["conversation_id"]) or {"updated":True}


def storefront_products(cur, shop):
    products = {k:dict(p, stock={}) for k,p in CATALOG.items() if p["shop"] == shop}
    cur.execute("SELECT sku,option,available FROM sale_stock WHERE merchant=%s", (shop,))
    for row in cur.fetchall():
        if row["sku"] in products:
            products[row["sku"]]["stock"][row["option"]] = row["available"]
    return products

def purchase_snapshot(item, option):
    facts = dict(source="付款时商品资料", title=item["title"], option=option,
                 color=item.get("option_colors", {}).get(option, item["color"]), specs=item["specs"])
    if chart := item.get("measurements"):
        facts["garment_cm"] = dict(zip(chart["labels"], chart["rows"][option], strict=True))
    if matrix := item.get("compatibility"):
        facts["compatibility"] = matrix
    return facts


def shopping_brief(body,item,actor):
    brief = body.shopping_brief.model_dump() if body.shopping_brief else None
    if brief:
        if any(label not in item["capabilities"] for label in brief["requirements"]):
            raise HTTPException(422,"该商品没有满足清单中的全部必需功能。")
        if anchor := brief.get("anchor"):
            relation = brief.get("relation") or "complement"
            if body.product not in RELATIONS.get(anchor,{}).get(relation,{}):
                raise HTTPException(422,"选购记录中的参照商品与所选款没有这项关系。")
            brief["relation"] = relation
        if brief["reference_cm"] is not None and "measurements" not in item:
            raise HTTPException(422,"成衣围度只适用于服饰商品")
        if any(k not in CATALOG or CATALOG[k]["shop"] != actor["merchant"] for k in brief["compared"]):
            raise HTTPException(422,"对比商品须来自当前店铺")
        if (answers := brief.pop("device_choices")) is not None and (check := item.get("compatibility")):
            brief["device_setup"] = [choices[answer] for choices, answer in zip(check["choices"], answers)]
            brief["device_result"] = check["results"][2*answers[0]+answers[1]]
        brief.update(product=body.product, option=body.option, reference_dimension=(item.get("measurements") or {}).get("reference"))
    return brief

def register(app, identity):
    from . import shopping_finder
    shopping_finder.register(app,identity)
    from . import display_solution
    display_solution.register(app,identity)
    from . import return_inspection
    return_inspection.register(app,identity)

    @app.get("/v1/store")
    def store(actor=Depends(identity)):
        with transaction() as cur:
            cur.execute(SUMMARY+" WHERE c.merchant=%s AND c.buyer=%s ORDER BY v.created_at DESC",
                        (actor["merchant"],actor["buyer"]))
            visits=cur.fetchall()
            cur.execute("""SELECT l.order_ref, max(l.placed_at) AS placed_at,
                       jsonb_agg(jsonb_build_object('label',l.label,'color',l.color) ORDER BY l.line) AS lines
                       FROM order_line l WHERE l.merchant=%s AND l.buyer=%s AND NOT EXISTS
                       (SELECT FROM store_visit v WHERE v.order_ref=l.order_ref)
                       GROUP BY l.order_ref ORDER BY placed_at DESC, l.order_ref""",(actor["merchant"],actor["buyer"]))
            return {"merchant":actor["merchant"],"buyer":"guest" if actor["buyer"].startswith("guest:") else actor["buyer"],
                    "visits":visits, "past_orders":cur.fetchall(),
                    "products":storefront_products(cur, actor["merchant"])}

    @app.post("/v1/store/visits",status_code=201)
    def start(body:Start,actor=Depends(identity)):
        item = validate(body,actor)
        brief = shopping_brief(body,item,actor)
        if actor["buyer"].startswith("guest:"):
            raise HTTPException(403,"请先选择买家身份再办理购物")
        with transaction() as cur:
            cur.execute("""INSERT INTO conversation(id,merchant,buyer,request_key) VALUES (%s,%s,%s,%s)
              ON CONFLICT(merchant,buyer,request_key) DO UPDATE SET request_key=excluded.request_key RETURNING id""",
                        (str(uuid4()),actor["merchant"],actor["buyer"],str(body.client_event_id)))
            cid=cur.fetchone()["id"]
            cur.execute("""INSERT INTO store_visit(conversation_id,product,option,quantity,scenario,shopping_brief) VALUES (%s,%s,%s,%s,%s,%s)
                           ON CONFLICT DO NOTHING""",(cid,body.product,body.option,body.quantity,body.scenario,Json(brief) if brief else None))
            return read(cur,cid)

    @app.post("/v1/store/visits/{cid}/from-advice")
    def choose_advice(cid:UUID,body:AdviceSelection,actor=Depends(identity)):
        item=validate(body,actor)
        brief=shopping_brief(body,item,actor)
        with transaction() as cur:
            owned(cur,cid,actor,lock=True)
            cur.execute("""INSERT INTO store_visit(conversation_id,product,option,quantity,scenario,shopping_brief)
              VALUES(%s,%s,%s,%s,'merchant_service',%s) ON CONFLICT(conversation_id) DO UPDATE SET
              product=excluded.product,option=excluded.option,quantity=excluded.quantity,shopping_brief=COALESCE(excluded.shopping_brief,store_visit.shopping_brief) WHERE store_visit.order_ref IS NULL
              RETURNING conversation_id""",(str(cid),body.product,body.option,body.quantity,Json(brief) if brief else None))
            if not cur.fetchone():raise HTTPException(409,"这段会话已经关联已付款订单，请从服务首页开始另一笔购买。")
            return read(cur,cid)

    @app.get("/v1/store/visits/{cid}/route")
    def route_review(cid:UUID,actor=Depends(identity),package:str | None=None):
        from .parcel_advisor import diagnose
        with transaction() as cur, buyer_read(cur,"包裹站点记录"):
            conv=owned(cur,cid,actor)
            visit=read(cur,cid)
            if not visit or not visit['order_ref']:raise HTTPException(404,"尚无订单")
            if package:
                cur.execute("""SELECT 1 FROM tracked_order_parcel WHERE merchant=%s AND buyer=%s AND
                    order_ref=%s AND package=%s""",(conv["merchant"],conv["buyer"],visit["order_ref"],package))
                if not cur.fetchone():
                    raise HTTPException(404,"该包裹不属于本订单。")
            return diagnose(cur,conv,visit["order_ref"],package or "",register_followup=False)["decision"]

    @app.get("/v1/store/visits/{cid}")
    def visit(cid:UUID,actor=Depends(identity)):
        with transaction() as cur:
            owned(cur,cid,actor)
            value=read(cur,cid)
            if not value:
                raise HTTPException(404,"这段会话没有关联购物记录")
            return dict(value,products=storefront_products(cur, actor["merchant"]))

    @app.post("/v1/store/visits/{cid}/returns/{op}")
    def return_goods(cid:UUID,op:UUID,actor=Depends(identity)):
        with transaction() as cur:
            owned(cur,cid,actor,lock=True)
            cur.execute("""SELECT o.after_sale_status,rp.parcel FROM store_visit v JOIN refund_operation o USING(order_ref)
                LEFT JOIN store_return_parcel rp ON rp.operation_id=o.id WHERE v.conversation_id=%s AND o.id=%s
                AND o.merchant=%s AND o.buyer=%s FOR UPDATE OF o""",
                        (str(cid),str(op),actor["merchant"],actor["buyer"]))
            row=cur.fetchone()
            if not row:
                raise HTTPException(404,"本单没有这笔退款")
            if not row["parcel"]:
                if row["after_sale_status"]!="awaiting_return":
                    raise HTTPException(409,"商家尚未要求寄回商品")
                cur.execute("INSERT INTO store_return_parcel(operation_id,parcel) VALUES (%s,%s)",
                            (str(op),"R-"+uuid4().hex[:14].upper()))
            return read(cur,cid)

    @app.post("/v1/store/visits/{cid}/selection")
    def select(cid:UUID,body:Selection,actor=Depends(identity)):
        validate(body,actor)
        with transaction() as cur:
            owned(cur,cid,actor,lock=True)
            cur.execute("""UPDATE store_visit SET product=%s,option=%s,quantity=%s
                WHERE conversation_id=%s AND order_ref IS NULL""",(body.product,body.option,body.quantity,str(cid)))
            if not cur.rowcount:
                raise HTTPException(409,"购物记录已变化，请刷新核对订单")
            return read(cur,cid)

    @app.post("/v1/store/visits/{cid}/resume")
    def resume(cid:UUID,actor=Depends(identity)):
        with transaction() as cur:
            owned(cur,cid,actor)
            cur.execute("UPDATE store_visit SET simulation_error=NULL WHERE conversation_id=%s AND scenario IS NOT NULL",
                        (str(cid),))
            if not cur.rowcount:
                raise HTTPException(404,"未找到对应的模拟任务")
            return read(cur,cid)

    @app.post("/v1/store/visits/{cid}/quote")
    def quote(cid:UUID,body:Checkout,actor=Depends(identity)):
        with transaction() as cur:
            conv = owned(cur,cid,actor,lock=True)
            if actor["merchant"] != "electronics":
                raise HTTPException(422, "此报价适用于数码店")
            cur.execute("SELECT order_ref FROM store_visit WHERE conversation_id=%s", (str(cid),))
            visit = cur.fetchone()
            quote = checkout_quote(cur, body, actor)
            if visit and not visit["order_ref"] and quote["available"] and quote["items"]:
                cur.execute("""INSERT INTO store_observation(conversation_id,stage,subject,seq)
                    VALUES (%s,'quote',%s,%s) ON CONFLICT DO NOTHING""",
                    (str(cid), quote["quote_id"], conv["seq"]))
            return quote

    @app.post("/v1/store/visits/{cid}/observation")
    def record_card(cid:UUID, body:CardObservation, actor=Depends(identity)):
        with transaction() as cur:
            conv = owned(cur, cid, actor)
            key = (str(cid), body.stage, body.subject)
            if body.stage != "quote":
                visit = read(cur, cid)
                if not visit:
                    raise HTTPException(404, "购物记录不存在")
                subjects = {
                    "item_price": [body.subject] if CATALOG.get(body.subject, {}).get("shop")==actor["merchant"] and not visit["order_ref"] else [],
                    "payment": [visit["order_ref"]],
                    "shipment": [visit["package"], *(r["package"] for r in visit["replacements"] if r["package"])],
                    "refund": [str(r["id"]) for r in visit["refunds"]],
                    "complaint": [r["ref"] for r in visit["tickets"]],
                }
                if body.subject not in subjects[body.stage]:
                    raise HTTPException(404, "本单未找到该回执")
                cur.execute("""INSERT INTO store_observation(conversation_id,stage,subject,seq)
                    VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING""", (*key,conv["seq"]))
            cur.execute("""UPDATE store_observation SET viewed_at=COALESCE(viewed_at,clock_timestamp()),
                feedback_at=CASE WHEN %s::text IS NOT NULL AND choice IS DISTINCT FROM %s::text
                                THEN clock_timestamp() ELSE feedback_at END,
                choice=COALESCE(%s,choice) WHERE (conversation_id,stage,subject)=(%s,%s,%s)
                RETURNING choice""", (body.choice,body.choice,body.choice,*key))
            observed = cur.fetchone()
            if not observed:
                raise HTTPException(404, "本单未找到该报价")
            return observed

    @app.post("/v1/store/visits/{cid}/checkout")
    def checkout(cid:UUID,body:Checkout,actor=Depends(identity)):
        item=validate(body,actor)
        with transaction() as cur:
            owned(cur,cid,actor,lock=True)
            visit=read(cur,cid)
            if not visit:
                raise HTTPException(404,"购物记录不存在")
            if visit["order_ref"]:
                saved = (visit["shopping_brief"] or {}).get("basket")
                if (any(visit[k]!=getattr(body,k) for k in ("product","option","quantity"))
                    or (saved and saved["quote_id"] != body.quote_id) or (body.extras and not saved)):
                    raise HTTPException(409,"已按原规格下单，请查看原订单")
                if saved and [(x.product,x.option,x.quantity) for x in body.extras] != [
                    (x["sku"],x["option"],x["qty"]) for x in saved["items"][1:]]:
                    raise HTTPException(409,"本会话已有其他已付款订单")
                return visit
            q = None
            if body.extras:
                q = checkout_quote(cur, body, actor)
                if q["quote_id"] != body.quote_id:
                    raise HTTPException(409, "请核对最新的商品明细与优惠后再付款")
            lines = q["items"] if q else [dict(sku=body.product,option=body.option,qty=body.quantity,
                                                line="1",unit_paid=[item["cents"]]*body.quantity)]
            for x in sorted(lines, key=lambda x:x["sku"]):
                cur.execute("""UPDATE sale_stock SET available=available-%s WHERE merchant=%s AND sku=%s AND option=%s
                    AND available>=%s""",(x["qty"],actor["merchant"],x["sku"],x["option"],x["qty"]))
                if not cur.rowcount:
                    raise HTTPException(409,"当前规格库存不足，请换一个规格。")
            cur.execute("SELECT nextval('demo_order_number') AS n")
            order=("A-" if item["shop"]=="apparel" else "E-")+str(cur.fetchone()["n"])
            key=(actor["merchant"],actor["buyer"],order)
            for x in lines:
                product = CATALOG[x["sku"]]
                snapshot = purchase_snapshot(product,x["option"])
                snapshot["sku"] = x["sku"]
                if q:
                    snapshot["line_pricing"] = x
                cur.execute("""INSERT INTO order_line(merchant,buyer,order_ref,line,label,color,placed_at,variant,package,purchased_attributes)
                    VALUES (%s,%s,%s,%s,%s,%s,localtimestamp,%s,NULL,%s)""",
                    (*key,x["line"],product["title"]+" · "+x["option"],snapshot["color"],x["sku"]+"-"+x["option"],Json(snapshot)))
                cur.execute("""INSERT INTO refund_line_terms(merchant,buyer,order_ref,line,purchased_quantity,unit_cents,
                    currency,fulfillment,payment_summary) VALUES (%s,%s,%s,%s,%s,%s,'CNY','unshipped','模拟钱包')""",
                    (*key,x["line"],x["qty"],x["unit_paid"]))
            cur.execute("""UPDATE store_visit SET stock_reserved=true,product=%s,option=%s,quantity=%s,order_ref=%s,
                        shopping_brief=COALESCE(shopping_brief,'{}'::jsonb) || %s::jsonb || jsonb_build_object(
                           'checkout_seq',(SELECT seq FROM conversation WHERE id=store_visit.conversation_id),
                           'checkout_at',clock_timestamp())
                        WHERE conversation_id=%s""",
                        (body.product,body.option,body.quantity,order,Json({"basket":q} if q else {}),str(cid)))
            return read(cur,cid)

    @app.get("/v1/merchant/store/orders")
    def queue(actor:Operator):
        with transaction() as cur:
            cur.execute(SUMMARY+" WHERE c.merchant=%s AND v.order_ref IS NOT NULL ORDER BY v.created_at DESC",
                        (actor["merchant"],))
            return cur.fetchall()

    @app.get("/v1/merchant/store/orders/{order}/service")
    def service_history(order:str,actor:Operator):
        from .rsi_api import sources
        with transaction() as cur:
            cur.execute("""SELECT c.id FROM conversation c JOIN store_visit v ON v.conversation_id=c.id
                WHERE c.merchant=%s AND v.order_ref=%s""",(actor["merchant"],order))
            row=cur.fetchone()
            if not row:
                raise HTTPException(404,"本店没有这笔订单")
            cid=row["id"]
            cur.execute("""SELECT seq,payload->>'role' AS role,payload->>'text' AS text,payload->>'case_id' AS case_id,payload->'decision' AS decision
                           FROM conversation_event WHERE conversation_id=%s ORDER BY seq""",(cid,))
            messages=cur.fetchall()
            ids={m["case_id"] for m in messages}
            eligible=[s for s in sources(cur,actor["merchant"]) if str(s["id"]) in ids]
            return {"messages":messages,"sources":eligible}

    app.post("/v1/merchant/store/orders/{order}/fulfillment")(fulfill)
    @app.post("/v1/merchant/store/orders/{order}/replacements/{ref}")
    def replacement_step(order:str,ref:str,body:ReplacementStep,actor:Operator):
        from .replacements import advance
        with transaction() as cur:
            return advance(cur,actor["merchant"],order,ref,body.action,body.expected_step)
    app.post("/v1/merchant/store/orders/{order}/refunds/{op}")(review)
