"""Merchant comparison of two reception guides against a recorded, read-only customer turn."""

import json
from uuid import UUID, uuid4
from fastapi import HTTPException
from psycopg.types.json import Jsonb
from . import customer_agent as agent, customer_model, gateway, merchant_releases
from .knowledge_api import Form, Operator
from .release_api import draft_row


class Compare(Form):
    turn_id: UUID
    draft: UUID | None = None


def branch(cur, conv, row, messages, guide, release):
    context = json.loads(messages[1]["content"].removeprefix("当前上下文 "))
    context.update(
        merchant_flow=guide["flow"], merchant_tone=guide.get("reply_template")
    )
    messages = [
        messages[0],
        dict(role="system", content="当前上下文 " + agent.as_json(context)),
        messages[2],
    ]
    cur.execute(
        "SELECT tool FROM merchant_tool_permission WHERE merchant=%s AND enabled",
        (conv["merchant"],),
    )
    allowed = {r["tool"] for r in cur.fetchall()}
    specs = [
        {"type": "function", "function": s["function"]}
        for s in gateway.describe(cur, conv, "readonly")
        if s["function"]["name"] in allowed
    ]
    if "search_knowledge" in allowed:
        specs.append(
            next(
                s
                for s in agent.tools_for(cur, conv)
                if s["function"]["name"] == "browse_catalog"
            )
        )
    tools = {s["function"]["name"] for s in specs}
    audit = []
    for step in range(9):
        msg, receipt = customer_model.complete(messages, specs if step < 8 else [])
        messages.append(msg)
        calls = msg.get("tool_calls", [])
        audit.append(dict(request=receipt, tools=[]))
        if not calls:
            return dict(reply=msg["content"], calls=audit)
        for call in calls:
            name = call["function"]["name"]
            args = json.loads(call["function"]["arguments"])
            try:
                if name not in tools:
                    raise ValueError("评测中只开放只读工具")
                if name == "browse_catalog":
                    result = agent.browse_catalog(cur, conv, args)
                else:
                    tool = gateway.REGISTRY[name]
                    with cur.connection.transaction():
                        result = tool.adapter(
                            cur,
                            dict(conv, _knowledge_release=release),
                            row,
                            tool.model.model_validate(args),
                        )
            except (HTTPException, ValueError) as exc:
                result = {"error": str(getattr(exc, "detail", exc))}
            result = json.loads(agent.as_json(agent.compact(result)))
            messages.append(
                dict(
                    role="tool", tool_call_id=call["id"], content=agent.as_json(result)
                )
            )
            audit[-1]["tools"].append(dict(tool=name, arguments=args, result=result))
    raise RuntimeError("实验未获得最终回复")


def register(app):
    base = "/v1/merchant/customer-traces"

    @app.get(base)
    def index(actor: Operator):
        with app.state.store.write() as cur:
            cur.execute(
                """SELECT t.id,t.input->>'text' AS question,t.work->>'answer' AS answer,
                        t.work->'facts' AS tools,t.work->'model_calls' AS model_calls,v.release_id,
                        (t.work ? 'initial_messages' AND NOT EXISTS (SELECT FROM jsonb_array_elements(t.work->'facts') f
                            WHERE f->>'tool' NOT IN ('browse_catalog','get_order','get_shipment','list_my_orders','search_knowledge','get_refund_options','get_after_sale','get_ticket'))) AS replayable FROM turn t JOIN conversation c ON c.id=t.conversation_id
                        JOIN case_view v ON v.id=t.case_id WHERE c.merchant=%s AND t.status='completed' AND t.work->>'engine'='customer-llm-v1'
                        ORDER BY t.accepted_at DESC LIMIT 30""",
                (actor["merchant"],),
            )
            return cur.fetchall()

    @app.post(base)
    def compare(body: Compare, actor: Operator):
        shop = actor["merchant"]
        with app.state.store.write() as cur:
            cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            cur.execute(
                """SELECT t.work,v.id,v.kind,v.state,v.release_id,c.id AS cid,c.buyer,c.merchant
                        FROM turn t JOIN conversation c ON c.id=t.conversation_id JOIN case_view v ON v.id=t.case_id
                        WHERE t.id=%s AND c.merchant=%s AND t.work->>'engine'='customer-llm-v1'""",
                (body.turn_id, shop),
            )
            source = cur.fetchone()
            if not source:
                raise HTTPException(404, "找不到本店客服轮次")
            w = source["work"]
            messages = w.get("initial_messages")
            if not messages or any(
                f["tool"]
                not in (
                    "browse_catalog",
                    "get_order",
                    "get_shipment",
                    "list_my_orders",
                    "search_knowledge",
                    "get_refund_options",
                    "get_after_sale",
                    "get_ticket",
                )
                for f in w.get("facts", [])
            ):
                raise HTTPException(422, "请选择具有原始上下文的只读咨询轮次")
            base_release = merchant_releases.by_id(cur, shop, source["release_id"])
            proposed = (
                draft_row(cur, shop, body.draft)
                if body.draft
                else merchant_releases.current(cur, shop)
            )
            if body.draft and proposed["revisions"]:
                raise HTTPException(
                    422, "这次配对使用同批商品与条款资料，请选只修改接待指引的草稿"
                )
            conv = dict(id=source["cid"], buyer=source["buyer"], merchant=shop)
            row = w["initial_case"]
            result = dict(
                source=str(body.turn_id),
                baseline_id=source["release_id"],
                candidate_id=str(body.draft or proposed["release_id"]),
            )
            for key, config in (
                ("baseline", base_release["config"]),
                ("candidate", proposed["config"]),
            ):
                result[key] = branch(
                    cur,
                    conv,
                    row,
                    messages,
                    config,
                    base_release["knowledge_release_id"],
                )
            result["experiment_id"] = str(uuid4())
            cur.execute(
                "INSERT INTO customer_replay(id,merchant,result) VALUES(%s,%s,%s)",
                (result["experiment_id"], shop, Jsonb(result)),
            )
            return result
