import asyncio
import json
import logging
import secrets
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID, uuid4, uuid5, NAMESPACE_URL

from fastapi import (
    Cookie,
    Depends,
    FastAPI,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
)
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from .case_store import CaseStore, instances
from .db import initialise, transaction
from .knowledge_store import initialize_knowledge, open_segment
from .knowledge_rank import EncoderUnavailable, prewarm, close_encoder
from .dialogue import shipment
from .ownership import change
from . import tickets
from .presentation import BuyerPreferences, preferences
from .turns import append_locked, owned, process_turn, recover, submit


@asynccontextmanager
async def lifespan(app):
    initialise()
    store = CaseStore()
    stop = threading.Event()
    try:
        store.migrate()
        initialize_knowledge()
        try:
            prewarm()
        except EncoderUnavailable:
            logging.getLogger(__name__).exception("本地知识编码器暂不可用，查询时会重新连接")
        app.state.store = store
        worker = threading.Thread(
            target=recover, args=(store, stop), name="dialogue-recovery", daemon=True
        )
        worker.start()
        simulation = threading.Thread(target=store_simulator.run,args=(store,stop),name="store-simulator",daemon=True)
        simulation.start()
        try:
            yield
        finally:
            stop.set()
            await run_in_threadpool(worker.join)
            await run_in_threadpool(simulation.join)
    finally:
        close_encoder()
        store.close()


app = FastAPI(title="商户客服 · 对话与事项", lifespan=lifespan)
BASE = "/v1/conversations"
Merchant = Literal["apparel", "electronics"]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Guest(Input):
    merchant: Merchant


class Login(Guest):
    buyer: Literal["buyer-a", "buyer-b"]


class DeskLogin(Guest):
    agent: Literal["agent-1", "agent-2", "specialist", "supervisor"]


class Create(Input):
    client_event_id: UUID


class Message(Create):
    text: str = Field(min_length=1, max_length=1000, pattern=r"\S")
    case_id: UUID | None = None
    reply_to_preview: UUID | None = None
    expected_version: int | None = Field(default=None, ge=1)


class Action(Create):
    surface_ref: UUID
    opaque_ref: UUID
    expected_version: int = Field(ge=1)
    action: Literal["select_line"]
    case_id: UUID | None = None


class RefundChoice(Action):
    action: Literal["select_refund_line"]
    case_id: UUID


class FlowChoice(Action):
    action: Literal["choose_flow"]
    case_id: UUID


class StartGuide(Create):
    action: Literal["start_guide"]
    topic: str | None = Field(default=None, max_length=50)
    cable: str | None = Field(default=None, max_length=80)
    choose_object: bool = False
    target: str | None = Field(default=None, max_length=80)
    temporary: bool = False


class ResumeGuide(Create):
    action: Literal["resume_guide"]
    case_id: UUID
    expected_version: int = Field(ge=1)


class GuideChoice(Action):
    action: Literal["guide_choice"]
    case_id: UUID


class RefundDecision(Create):
    action: Literal["confirm_refund", "cancel_refund"]
    case_id: UUID
    preview_id: UUID
    expected_version: int = Field(ge=1)


class BuyerChange(Create):
    expected_version: int = Field(ge=1)
    action: Literal["handoff", "resolve", "reopen"]


class DeskChange(Create):
    confirmed_empty: bool | None = None
    expected_version: int = Field(ge=1)
    action: Literal["claim", "reply", "note", "correct", "resolve", "reassign", "replace_item"]
    line: str | None = Field(default=None, max_length=40)
    source_seq: int | None = Field(default=None, ge=1)
    assignee: Literal["agent-1", "agent-2", "specialist", "supervisor"] | None = None
    text: str | None = Field(default=None, max_length=2000)


def arguments(body):
    return body.model_dump(mode="json", exclude={"client_event_id"}, exclude_none=True)


def make_session(cur, response, merchant, buyer, seconds):
    token = secrets.token_urlsafe(32)
    cur.execute(
        """INSERT INTO demo_session(token,merchant,buyer,expires_at)
                   VALUES (%s,%s,%s,now()+%s*interval '1 second')""",
        (token, merchant, buyer, seconds),
    )
    response.set_cookie(
        "demo_session", token, httponly=True, samesite="strict", max_age=seconds
    )
    return {
        "merchant": merchant,
        "buyer": "guest" if buyer.startswith("guest:") else buyer,
    }


@app.post("/v1/demo/guest")
def guest(
    body: Guest,
    response: Response,
    demo_session: Annotated[str | None, Cookie()] = None,
):
    with transaction() as cur:
        cur.execute("DELETE FROM demo_session WHERE token=%s", (demo_session,))
        return make_session(cur, response, body.merchant, "guest:" + str(uuid4()), 1800)


@app.post("/v1/demo/session")
def login(
    body: Login,
    response: Response,
    demo_session: Annotated[str | None, Cookie()] = None,
):
    resumes = []
    with app.state.store.write() as cur:
        cur.execute(
            "DELETE FROM demo_session WHERE token=%s AND expires_at>now() RETURNING buyer,merchant",
            (demo_session,),
        )
        old = cur.fetchone()
        if (
            old
            and old["merchant"] == body.merchant
            and old["buyer"].startswith("guest:")
        ):
            # Create request IDs are scoped to the original principal. Keep the signed-in
            # principal's previous receipt if both independently used the same UUID.
            cur.execute(
                """UPDATE conversation g SET request_key=gen_random_uuid()
                WHERE g.merchant=%s AND g.buyer=%s AND EXISTS
                (SELECT 1 FROM conversation a WHERE a.merchant=g.merchant AND a.buyer=%s AND a.request_key=g.request_key)""",
                (body.merchant, old["buyer"], body.buyer),
            )
            cur.execute(
                "UPDATE conversation SET buyer=%s WHERE merchant=%s AND buyer=%s RETURNING *",
                (body.buyer, body.merchant, old["buyer"]),
            )
            adopted = cur.fetchall()
            for conv in adopted:
                deferred = conv["login_request"]
                if deferred:
                    key = uuid5(
                        NAMESPACE_URL, "login:" + str(conv["id"]) + deferred["key"]
                    )
                    receipt = append_locked(
                        app.state.store,
                        cur,
                        conv,
                        conv,
                        key,
                        {"text": deferred["text"]},
                    )
                    resumes.append(receipt["turn_id"])
        result = make_session(cur, response, body.merchant, body.buyer, 86400)
    for tid in resumes:
        process_turn(app.state.store, tid)
    return result


def identity(demo_session: Annotated[str | None, Cookie()] = None):
    with transaction() as cur:
        cur.execute(
            "SELECT merchant,buyer FROM demo_session WHERE token=%s AND expires_at>now()",
            (demo_session,),
        )
        actor = cur.fetchone()
    if not actor:
        raise HTTPException(401, "请先选择模拟身份。")
    return actor


Actor = Annotated[dict, Depends(identity)]


@app.get("/v1/demo/session")
def session(actor: Actor):
    return dict(
        actor, buyer="guest" if actor["buyer"].startswith("guest:") else actor["buyer"]
    )


@app.post("/v1/demo/desk-session")
def desk_login(body: DeskLogin, response: Response):
    token = secrets.token_urlsafe(32)
    with transaction() as cur:
        cur.execute(
            "INSERT INTO desk_session VALUES (%s,%s,%s,now()+interval '8 hours')",
            (token, body.merchant, body.agent),
        )
    response.set_cookie(
        "desk_session", token, httponly=True, samesite="strict", max_age=8 * 3600
    )
    return body


def desk_identity(desk_session: Annotated[str | None, Cookie()] = None):
    with transaction() as cur:
        cur.execute(
            "SELECT merchant,agent FROM desk_session WHERE token=%s AND expires_at>now()",
            (desk_session,),
        )
        actor = cur.fetchone()
    if not actor:
        raise HTTPException(401, "请先登录模拟坐席")
    return actor


DeskActor = Annotated[dict, Depends(desk_identity)]


@app.post(BASE, status_code=201)
def create(body: Create, actor: Actor):
    with transaction() as cur:
        cur.execute(
            """INSERT INTO conversation(id,merchant,buyer,request_key) VALUES (%s,%s,%s,%s)
            ON CONFLICT(merchant,buyer,request_key) DO UPDATE SET request_key=excluded.request_key
            RETURNING id,seq""",
            (
                str(uuid4()),
                actor["merchant"],
                actor["buyer"],
                str(body.client_event_id),
            ),
        )
        row = cur.fetchone()
        return {"conversation_id": row["id"], "seq": row["seq"]}


class JourneyStart(Create):
    scenario: Literal["fit","refund","complaint","device"]


@app.post("/v1/demo/journeys", status_code=201)
def start_journey(body: JourneyStart, actor: Actor):
    shop = "electronics" if body.scenario == "device" else "apparel"
    buyer = "buyer-b" if body.scenario == "complaint" else "buyer-a"
    if (actor["merchant"],actor["buyer"]) != (shop,buyer):
        raise HTTPException(409,"演示身份已切换，请重新打开场景")
    with transaction() as cur:
        cur.execute("""INSERT INTO conversation(id,merchant,buyer,request_key) VALUES (%s,%s,%s,%s)
                       ON CONFLICT(merchant,buyer,request_key) DO UPDATE SET request_key=excluded.request_key
                       RETURNING id""",(str(uuid4()),shop,buyer,str(body.client_event_id)))
        cid = cur.fetchone()["id"]
        cur.execute("SELECT * FROM demo_journey WHERE conversation_id=%s",(cid,))
        row = cur.fetchone()
        if row:
            if row["scenario"] != body.scenario:
                raise HTTPException(409,"此次演示已经绑定其他场景")
            return row
        order = None
        if body.scenario == "refund":
            cur.execute("SELECT 'A-' || nextval('demo_order_number') AS ref")
            order = cur.fetchone()["ref"]
            cur.execute("""INSERT INTO order_line(merchant,buyer,order_ref,line,label,color,placed_at,variant,package)
                           SELECT merchant,buyer,%s,line,label,color,'2026-11-24 10:00',variant,package FROM order_line
                           WHERE merchant=%s AND buyer=%s AND order_ref='A-1002' AND line='2'""",(order,shop,buyer))
            cur.execute("""INSERT INTO refund_line_terms(merchant,buyer,order_ref,line,purchased_quantity,unit_cents,
                           currency,fulfillment,payment_summary)
                           SELECT merchant,buyer,%s,line,purchased_quantity,unit_cents,currency,fulfillment,payment_summary
                           FROM refund_line_terms WHERE merchant=%s AND buyer=%s AND order_ref='A-1002' AND line='2'""",
                        (order,shop,buyer))
            if cur.rowcount != 1:
                raise HTTPException(409, "演示商品缺少成交明细，请检查本店基础订单数据。")
            cur.execute("""INSERT INTO shipment_component SELECT merchant,buyer,%s,line,package,quantity
                           FROM shipment_component WHERE merchant=%s AND buyer=%s AND order_ref='A-1002' AND line='2'
                           ON CONFLICT(merchant,buyer,order_ref,line,package)
                           DO UPDATE SET quantity=excluded.quantity""",
                        (order,shop,buyer))
        cur.execute("INSERT INTO demo_journey VALUES (%s,%s,%s) RETURNING *",(cid,body.scenario,order))
        return cur.fetchone()


@app.get("/v1/demo/journeys/{cid}")
def journey(cid: UUID, actor: Actor):
    with transaction() as cur:
        owned(cur,cid,actor)
        cur.execute("SELECT * FROM demo_journey WHERE conversation_id=%s",(str(cid),))
        return cur.fetchone()


@app.get(BASE)
def conversations(actor: Actor):
    with transaction() as cur:
        cur.execute(
            """SELECT c.id,c.seq,COALESCE(v.goal,'新会话') AS goal,
            (SELECT max(t.accepted_at) FROM turn t WHERE t.conversation_id=c.id) AS last_contact FROM conversation c
            LEFT JOIN case_view v ON c.active_case_id=v.id
            WHERE c.merchant=%s AND c.buyer=%s ORDER BY last_contact DESC NULLS LAST,c.id""",
            (actor["merchant"], actor["buyer"]),
        )
        return {"conversations": cur.fetchall()}


@app.post(BASE + "/{cid}/messages", status_code=202)
def message(cid: UUID, body: Message, actor: Actor):
    return submit(app.state.store, cid, actor, body.client_event_id, arguments(body))


@app.post(BASE + "/{cid}/actions", status_code=202)
def action(cid: UUID, body: Action | FlowChoice | RefundChoice | RefundDecision | StartGuide | ResumeGuide | GuideChoice, actor: Actor):
    return submit(app.state.store, cid, actor, body.client_event_id, arguments(body))


@app.get("/v1/buyer/preferences")
def buyer_preferences(actor: Actor):
    with transaction() as cur:
        return preferences(cur, actor)


@app.post("/v1/buyer/preferences")
def set_buyer_preferences(body: BuyerPreferences, actor: Actor):
    with transaction() as cur:
        cur.execute("""INSERT INTO buyer_preferences(merchant,buyer,layout,service_mode) VALUES (%s,%s,%s,%s)
                   ON CONFLICT (merchant,buyer) DO UPDATE SET layout=excluded.layout,service_mode=excluded.service_mode""",
                    (actor["merchant"], actor["buyer"], body.layout, body.service_mode))
    return body


@app.post(BASE + "/{cid}/cases/{case_id}/lifecycle")
def lifecycle(cid: UUID, case_id: UUID, body: BuyerChange, actor: Actor):
    if actor["buyer"].startswith("guest:") and body.action == "resolve":
        raise HTTPException(403, "请先登录买家账号")
    return change(
        app.state.store, cid, case_id, actor, body.client_event_id, arguments(body)
    )


@app.get("/v1/tickets/{ref}")
def buyer_ticket(ref: str, actor: Actor):
    with transaction() as cur:
        return tickets.lookup(cur, actor, ref)


class Transfer(Create):
    case_id: UUID
    expected_version: int = Field(ge=1)


@app.post(BASE + "/{cid}/tools/handoff_case")
def transfer(cid: UUID, body: Transfer, actor: Actor):
    # A transfer is a versioned buyer command on a specific case, also used by the lifecycle button.
    return change(app.state.store, cid, body.case_id, actor, body.client_event_id,
                  {"action":"handoff","expected_version":body.expected_version})


@app.post("/v1/desk/conversations/{cid}/cases/{case_id}/commands")
def desk_command(cid: UUID, case_id: UUID, body: DeskChange, actor: DeskActor,
                x_desk_identity: Annotated[str | None, Header()] = None):
    if x_desk_identity and x_desk_identity != actor["merchant"] + "/" + actor["agent"]:
        raise HTTPException(409,"坐席身份已切换，请重新进入工作台")
    return change(
        app.state.store,
        cid,
        case_id,
        actor,
        body.client_event_id,
        arguments(body),
        staff=True,
    )


@app.get("/v1/desk/cases")
def inbox(actor: DeskActor):
    with transaction() as cur:
        cur.execute(
            """SELECT v.id,v.conversation_id,v.kind,v.goal,v.owner,v.phase,v.pending_question,v.version,
                       t.ref,t.queue,t.reason,t.queued_at,t.claimed_at,t.assigned_to,
                       (t.queue IN ('争议专席','主管')) AS urgent,
                       extract(epoch FROM (COALESCE(t.claimed_at,now())-t.queued_at))::int AS wait_seconds
                       FROM service_ticket t JOIN case_view v ON v.id=t.case_id JOIN conversation c ON c.id=v.conversation_id
                       WHERE c.merchant=%s AND (v.owner IN ('queue',%s) OR %s='supervisor')
                       ORDER BY (v.phase='resolved'),urgent DESC,t.queued_at NULLS LAST,v.id""",
            (actor["merchant"], actor["agent"],actor["agent"]),
        )
        return {"cases": [r for r in cur.fetchall() if tickets.can_view(actor["agent"],r)], "identity":actor}


@app.get("/v1/desk/cases/{case_id}")
def handoff(case_id: UUID, actor: DeskActor):
    with transaction() as cur:
        cur.execute(
            """SELECT v.* FROM case_view v JOIN conversation c ON c.id=v.conversation_id
WHERE v.id=%s AND c.merchant=%s AND (v.owner IN ('queue',%s) OR %s='supervisor') FOR SHARE OF v""",
            (str(case_id), actor["merchant"], actor["agent"], actor["agent"]),
        )
        case = cur.fetchone()
        ticket = tickets.by_case(cur, str(case_id))
        if not case or not ticket or not tickets.can_view(actor["agent"],ticket):
            raise HTTPException(404, "事项不可用")
        cur.execute(
            """SELECT e.seq,e.payload FROM conversation_event e LEFT JOIN legacy_case_input l USING(conversation_id,seq)
               WHERE e.conversation_id=%s AND COALESCE(e.payload->>'case_id',l.case_id::text)=%s
                       ORDER BY seq""",
            (case["conversation_id"], str(case_id)),
        )
        timeline = [dict(r["payload"], seq=r["seq"]) for r in cur.fetchall()]
        cur.execute(
            "SELECT actor,note,version FROM case_private_note WHERE case_id=%s ORDER BY version",
            (str(case_id),),
        )
        notes = cur.fetchall()
        cited = ticket["evidence"].get("handoff", {}).get("evidence", [])
        cited = [*cited, *ticket["evidence"].get("use_guide", {}).get("sources", [])]
        sources = [open_segment(cur,actor["merchant"],ref["segment_id"]) for ref in cited if ref.get("segment_id")]
        ticket["sources"] = [s for s in sources if s]
        from . import replacements
        ticket["replacement_options"] = replacements.options(cur, case_id, ticket) if case["kind"] == "complaint" else []
        cur.execute("SELECT line,package,delivered FROM complaint_replacement WHERE case_id=%s",(str(case_id),))
        ticket["replacement"] = cur.fetchone()
        cur.execute("SELECT * FROM ticket_event WHERE case_id=%s ORDER BY version,happened_at",(str(case_id),))
        return {"case":case,"ticket":ticket,"timeline":timeline,"notes":notes,"audit":cur.fetchall(),"identity":actor}


def event_page(cur, cid, merchant, after):
    cur.execute(
        """SELECT e.seq,e.payload,f.choice FROM conversation_event e
           LEFT JOIN reply_feedback f USING(conversation_id,seq)
           WHERE e.conversation_id=%s AND e.seq>%s ORDER BY e.seq LIMIT 100""",
        (str(cid), after),
    )
    rows = [dict(row["payload"], seq=row["seq"], **({"feedback": row["choice"]} if row["choice"] else {}))
            for row in cur.fetchall()]
    for row in rows:
        if "evidence" in row:
            evidence = row["evidence"]
            if isinstance(evidence, dict):
                evidence = [evidence]
            row["evidence"] = [e for e in evidence if isinstance(e, dict)] if isinstance(evidence, list) else []
    sources = [source for row in rows for source in row.get("evidence", [])
               if isinstance(source.get("segment_id"), str) and isinstance(source.get("revision"), str)]
    if sources:
        cur.execute("""SELECT revision FROM knowledge_revocation
                       WHERE merchant=%s AND revision=ANY(%s)""",
                    (merchant, list({s["revision"] for s in sources})))
        withdrawn = {r["revision"] for r in cur.fetchall()}
        for source in sources:
            if source["revision"] in withdrawn:
                source["revoked"] = True
    return {"events": rows, "next_cursor": rows[-1]["seq"] if rows else after}


def history(cid, actor, after):
    with transaction() as cur:
        owned(cur, cid, actor, lock=True)
        return event_page(cur, cid, actor["merchant"], after)


def poll_history(cid, token, after):
    with transaction() as cur:
        cur.execute("""SELECT c.merchant,c.seq FROM conversation c JOIN demo_session s
                       ON (c.merchant,c.buyer)=(s.merchant,s.buyer)
                       WHERE c.id=%s AND s.token=%s AND s.expires_at>now()""", (str(cid), token))
        conv = cur.fetchone()
        if not conv:
            raise HTTPException(404, "会话不可用")
        if conv["seq"] <= after:
            return {"events": [], "next_cursor": after}
        return event_page(cur, cid, conv["merchant"], after)


@app.get(BASE + "/{cid}/turns/{tid}")
def turn_status(cid: UUID, tid: UUID, actor: Actor):
    with transaction() as cur:
        owned(cur, cid, actor, lock=True)
        cur.execute(
            "SELECT id AS turn_id,input_seq,case_id,status FROM turn WHERE conversation_id=%s AND id=%s",
            (str(cid), str(tid)),
        )
        row = cur.fetchone()
        if not row:
            raise HTTPException(404, "轮次不可用")
        return row


@app.get(BASE + "/{cid}/progress/{request_key}")
def buyer_progress(cid: UUID, request_key: UUID, actor: Actor):
    from .buyer_progress import LABELS, public_steps
    with transaction() as cur:
        owned(cur, cid, actor)
        cur.execute("""SELECT t.status,t.failure,t.attempts,t.work->'facts' AS facts,
                              a.activity_id::text,a.tool,a.subject,
                              m.first_delta_at IS NOT NULL AS generating,m.finished_at
                       FROM turn t LEFT JOIN turn_tool_activity a
                         ON a.turn_id=t.id AND a.lease_id=t.lease_id AND t.status='running'
                       LEFT JOIN LATERAL (
                          SELECT first_delta_at,finished_at FROM turn_model_observation
                          WHERE turn_id=t.id ORDER BY started_at DESC LIMIT 1
                       ) m ON true WHERE t.conversation_id=%s AND t.request_key=%s""", (str(cid), str(request_key)))
        row = cur.fetchone()
        status = row["status"] if row else "receiving"
        note = "正在接收您的问题…"
        if row:
            if status == "pending" and row["failure"]:
                note = "连接暂时中断，正在恢复这一轮办理…"
            elif status == "running" and row["attempts"] > 1 and row["failure"] == "ModelTemporarilyUnavailable":
                note = ("连接已恢复，客服正在继续核对本轮问题…" if row["generating"] and not row["finished_at"]
                        else "客服正在继续办理刚才中断的问题…")
            elif status == "running" and row["generating"] and not row["finished_at"]:
                note = "客服正在整理答复或查询所需资料…"
            elif status == "running":
                note = "正在核对本轮问题和已取得的回执…"
            else:
                note = {"pending":"您的问题已收到，正在等候办理。","completed":"本轮已回复。",
                        "failed":"这次办理暂未完成，可请人工继续。","superseded":"当前事项已更新。"}.get(status, "")
        facts = (row["facts"] or []) if row else []
        steps = public_steps(facts)
        if row and row["activity_id"] and not any(f.get("activity_id")==row["activity_id"] for f in facts):
            label = LABELS[row["tool"]]
            steps.append(dict(tool=row["tool"],label=label,subject=row["subject"],state="running",
                              note="等待工具回执",failed=False))
            note = "正在" + label + "…"
        return {"status": status, "note": note, "steps": steps}


@app.get(BASE + "/{cid}/progress/{request_key}/events")
def progress_events(cid: UUID, request_key: UUID, request: Request, actor: Actor):
    import os
    import psycopg
    from psycopg import sql
    from .buyer_progress import progress_channel

    with transaction() as cur:
        owned(cur,cid,actor)
    token = request.cookies.get("demo_session")
    def updates():
        with psycopg.connect(os.environ["SERVICE_DATABASE_URL"],autocommit=True) as listener:
            listener.execute(sql.SQL("LISTEN {}").format(sql.Identifier(progress_channel(request_key))))
            previous = None
            while True:
                try:
                    state = buyer_progress(cid,request_key,identity(token))
                except HTTPException:
                    return
                if state != previous:
                    yield "event: progress\ndata: " + json.dumps(state,ensure_ascii=False) + "\n\n"
                    previous = state
                if state["status"] in ("completed","failed","superseded"):
                    return
                # Tool starts wake immediately; a timeout also refreshes model and retry status.
                for _ in listener.notifies(timeout=0.75,stop_after=1):
                    pass
                # Permit the streaming response to observe a disconnected browser even in silence.
                yield ": tick\n\n"
    return StreamingResponse(updates(),media_type="text/event-stream",headers={"Cache-Control":"no-cache"})


class ReplyFeedback(Input):
    choice: Literal["trust", "verify"]


@app.post(BASE + "/{cid}/replies/{seq}/feedback")
def feedback(cid: UUID, seq: int, body: ReplyFeedback, actor: Actor):
    with transaction() as cur:
        owned(cur, cid, actor)
        cur.execute("""INSERT INTO reply_feedback(conversation_id,seq,choice)
                       SELECT conversation_id,seq,%s FROM conversation_event
                       WHERE conversation_id=%s AND seq=%s AND payload->>'role'='agent'
                       ON CONFLICT(conversation_id,seq) DO UPDATE SET choice=excluded.choice,updated_at=now()
                       RETURNING choice""", (body.choice, str(cid), seq))
        row = cur.fetchone()
        if not row:
            raise HTTPException(404, "找不到这条客服答复")
        return row


@app.get(BASE + "/{cid}/messages")
def messages(cid: UUID, actor: Actor, after_seq: int = Query(0, ge=0)):
    return history(cid, actor, after_seq)


@app.get(BASE + "/{cid}/current")
def current(cid: UUID, actor: Actor, view: Literal["legacy", "instances"] = "legacy"):
    with transaction() as cur:
        conv = owned(cur, cid, actor, lock=True)
        rows = instances(cur, cid)
        by_kind = {}
        for row in rows:
            by_kind.setdefault(row["kind"], row)
        ship = by_kind.get("shipment", {}).get("state", {}).get("selected")
        live = shipment(cur, conv, ship, case=by_kind["shipment"]) if ship else None
        result = {
            "seq": conv["seq"],
            "shipment": live,
            "active_case_id": conv["active_case_id"],
        }
        if view == "instances":
            cur.execute("""SELECT t.case_id,t.ref FROM service_ticket t JOIN case_view v ON v.id=t.case_id
                           WHERE v.conversation_id=%s""",(str(cid),))
            refs = {str(r["case_id"]):r["ref"] for r in cur.fetchall()}
            for row in rows:
                if row["id"] in refs:
                    row["ticket_ref"] = refs[row["id"]]
            return dict(result, cases=rows)
        return dict(result, focus=conv["focus"], cases=by_kind)


@app.get(BASE + "/{cid}/events")
async def events(
    cid: UUID,
    request: Request,
    actor: Actor,
    after_seq: int = Query(0, ge=0),
    last_event_id: Annotated[int | None, Header(ge=0)] = None,
):
    cursor = max(after_seq, last_event_id or 0)
    batch = await run_in_threadpool(history, cid, actor, cursor)
    token = request.cookies.get("demo_session")

    async def stream():
        nonlocal batch, cursor
        quiet = 0
        while not await request.is_disconnected():
            for row in batch["events"]:
                cursor = row["seq"]
                yield f"id: {cursor}\ndata: {json.dumps(row, ensure_ascii=False)}\n\n"
            if not batch["events"]:
                quiet += 1
                if quiet % 30 == 0:
                    yield ": heartbeat\n\n"
                await asyncio.sleep(0.5)
            try:
                batch = await run_in_threadpool(poll_history, cid, token, cursor)
            except HTTPException:
                break

    return StreamingResponse(
        stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"}
    )


from . import knowledge_api, release_api, rsi_api, tool_api, storefront, store_simulator
from . import portal_accounts, advisor_api
portal_accounts.register(app)
advisor_api.register(app, identity)
from . import care_api
care_api.register(app,identity)
from . import case_evidence
case_evidence.register(app,identity)
storefront.register(app, identity)
tool_api.register(app)
knowledge_api.register(app, identity)
release_api.register(app)
rsi_api.register(app)
from . import customer_replay
customer_replay.register(app)


web = Path(__file__).resolve().parents[1] / ".local/web"
if web.is_dir():
    app.mount("/", StaticFiles(directory=web, html=True))
