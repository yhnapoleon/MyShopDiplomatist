"""Merchant review and adoption of evaluated flow versions in the local demo."""
import json
from typing import Literal
from uuid import UUID, uuid4

from fastapi import HTTPException
from psycopg.types.json import Jsonb
from pydantic import Field

from . import knowledge_store as kb, merchant_releases as releases
from .knowledge_api import Form, Operator, knowledge_transaction
from .knowledge_chat import knowledge_enabled
from .release_api import draft_row, require_parent
from .presentation import Presentation
from .rsi_replay import cases
from .rsi_search import SUITE, experiment
from . import rsi_holdout


class Run(Form):
    expected_parent: UUID
    draft: UUID | None = None
    source_case: UUID | None = None


class Decision(Form):
    action: Literal["approve","reject"]
    candidate: Literal["S1","S2"]
    reason: str = Field(min_length=1, max_length=300, pattern=r"\S")


def pin_world(cur):
    cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
    # A cold encoder may exceed the case recorder's five-second idle timeout.
    cur.execute("SET LOCAL idle_in_transaction_session_timeout = '90s'")


def sources(cur, shop):
    # Only the first input and the preference the case actually bound qualify a
    # historical instance for a curated rubric with known independent facts.
    spec = next(s for s in cases(shop) if s["split"] == "discovery")
    questions = [spec["question"]]
    if shop == "apparel":
        questions += ["常规款 M 和联名款 M 袖长分别多少？", "比较联名款 M 和常规款 M 的袖长"]
    cur.execute("""SELECT v.id,v.release_id,v.created_seq,e.payload->>'text' AS question,
                   v.state->>'service_mode' AS mode,first_reply.payload->'flow_trace'->'nodes' AS nodes,
                   first_reply.payload->'ui'->>'preset' AS first_surface,
                   first_reply.payload->>'evidence_status' AS evidence_status,
                   t.ref AS ticket_ref,t.result AS ticket_result,v.phase,t.queue
                   FROM case_view v JOIN conversation c ON c.id=v.conversation_id
                   LEFT JOIN service_ticket t ON t.case_id=v.id
                   JOIN conversation_event e ON e.conversation_id=c.id AND e.seq=v.created_seq
                   JOIN LATERAL (SELECT payload FROM conversation_event WHERE conversation_id=c.id AND seq>e.seq
                        AND payload->>'case_id'=v.id::text AND payload->>'role'='agent' ORDER BY seq LIMIT 1) first_reply ON true
                   WHERE c.merchant=%s AND v.kind=%s AND e.payload->>'role'='buyer'
                   AND e.payload->>'text'=ANY(%s) AND v.state->>'service_mode'=%s ORDER BY c.id,v.created_seq""",
                (shop,spec["kind"],questions,spec["mode"]))
    return cur.fetchall()


def read_run(cur, shop, key, lock=False):
    cur.execute("SELECT * FROM merchant_rsi_run WHERE merchant=%s AND id=%s" + (" FOR UPDATE" if lock else ""),
                (shop, str(key)))
    row = cur.fetchone()
    if not row:
        raise HTTPException(404, "本店没有这次评测")
    return row


def register(app):
    base = "/v1/merchant/rsi"

    @app.get(base)
    def index(actor: Operator):
        shop = actor["merchant"]
        with knowledge_transaction() as cur:
            cur.execute("""SELECT id,parent_id,created_at,decision,published_id FROM merchant_rsi_run
                           WHERE merchant=%s ORDER BY created_at DESC LIMIT 30""", (shop,))
            return dict(runs=cur.fetchall(), sources=sources(cur,shop), cases=cases(shop))

    @app.get(base + "/{key}")
    def detail(key: UUID, actor: Operator):
        with knowledge_transaction() as cur:
            return read_run(cur, actor["merchant"], key)

    @app.post(base, status_code=201)
    def run(body: Run, actor: Operator):
        shop, key = actor["merchant"], uuid4()
        with app.state.store.write() as cur:
            pin_world(cur)
            parent = releases.current(cur, shop)
            if parent["release_id"] != str(body.expected_parent):
                raise HTTPException(409, "本店已经换版，请刷新后重新评测")
            source = None
            if body.source_case:
                source = next((s for s in sources(cur,shop) if str(s["id"]) == str(body.source_case)), None)
                if not source:
                    raise HTTPException(422, "请选择本店与发现题原话及办理偏好匹配的事项")
                source = dict(source, id=str(source["id"]))
            manual = None
            if body.draft:
                manual = draft_row(cur,shop,body.draft)
                if manual["parent_id"] != parent["release_id"]:
                    raise HTTPException(409, "请用当前版创建流程草稿")

                def other(config):
                    return {**{k:v for k,v in config.items() if k not in ("flow","presentation")},
                            "presentation":Presentation.model_validate(config.get("presentation",{})).model_dump()}
                if manual["revisions"] or other(manual["config"]) != other(parent["config"]):
                    raise HTTPException(422, "本组用例仅评测接待流程，请选择只修改流程的草稿")
            report = experiment(app.state.store, cur, shop, parent, manual=manual, source=source)
            report["search_enabled"] = knowledge_enabled(cur,shop,lock=True)
            cur.execute("""INSERT INTO merchant_rsi_run(merchant,id,parent_id,report,operator)
                           VALUES (%s,%s,%s,%s,%s)""",
                        (shop,key,parent["release_id"],Jsonb(report),actor["operator"]))
            return read_run(cur,shop,key)

    @app.post(base + "/{key}/improver-trial")
    def compare_improvers(key: UUID, actor: Operator):
        from .rsi_trial import trial
        shop = actor["merchant"]
        with app.state.store.write() as cur:
            pin_world(cur)
            row = read_run(cur,shop,key,lock=True)
            if "improver_trial" in row["report"]:
                return row["report"]["improver_trial"]
            if shop != "apparel" or row["parent_id"] != releases.current(cur,shop)["release_id"]:
                raise HTTPException(409, "仅支持当前服饰父版的改进器对照")
            if not row["report"].get("learned_guard"):
                raise HTTPException(422, "本次候选没有产生可对照的偏好条件")
            comparison = trial(app.state.store,cur,row)
            cur.execute("""UPDATE merchant_rsi_run SET report=jsonb_set(report,'{improver_trial}',%s)
                           WHERE merchant=%s AND id=%s""",(Jsonb(comparison),shop,key))
            return comparison

    @app.post(base + "/{key}/holdout")
    def holdout(key: UUID, actor: Operator):
        shop = actor["merchant"]
        with app.state.store.write() as cur:
            pin_world(cur)
            row = read_run(cur,shop,key,lock=True)
            report = row["report"]
            if "holdout" in report:
                return report["holdout"]
            parent = releases.current(cur,shop)
            if row["parent_id"] != parent["release_id"] or report["suite"] != SUITE or knowledge_enabled(cur,shop,lock=True) != report["search_enabled"]:
                raise HTTPException(409,"父版、查询设置或裁判已更新，请重新评测")
            chosen = next((c for c in reversed(report["candidates"]) if c["vs_active"]["eligible"]),None)
            if not chosen:
                raise HTTPException(422,"本次没有通过开发回归的候选")
            result = rsi_holdout.validate(app.state.store,cur,parent,chosen)
            report.update(holdout=result, pilot=dict(eligible=result["eligible"],required=2,
                          unseen_families=len(result["families"]),improved_families=len(result["improved"])))
            cur.execute("UPDATE merchant_rsi_run SET report=%s WHERE merchant=%s AND id=%s",(Jsonb(report),shop,key))
            return result

    @app.post(base + "/{key}/decision")
    def decide(key: UUID, body: Decision, actor: Operator):
        shop, operator = actor["merchant"], actor["operator"]
        with knowledge_transaction() as cur:
            row = read_run(cur,shop,key,lock=True)
            knowledge = kb._lock(cur, shop)
            choice = body.action + "/" + body.candidate
            previous = row["reviews"].get(body.candidate)
            if previous and previous["action"] == body.action and previous["reason"] == body.reason.strip():
                return row
            if previous or row["decision"]:
                raise HTTPException(409, "这个候选已有决定或该评测已结束")
            report = row["report"]
            item = next((i for i in report["candidates"] if i["id"] == body.candidate), None)
            if not item:
                raise HTTPException(422, "没有这个候选")
            rid = None
            if body.action == "approve":
                parent = releases.current(cur,shop)
                require_parent(parent,row["parent_id"])
                if report["suite"] != SUITE:
                    raise HTTPException(409,"参照款解析和裁判已更新，请重新评测后发布")
                if knowledge != report["knowledge"] or knowledge_enabled(cur,shop,lock=True) != report["search_enabled"]:
                    raise HTTPException(409, "资料或查询设置已变，请重新评测")
                if not item["vs_active"]["eligible"]:
                    raise HTTPException(409, "候选未通过本机采用标准，请查看退步和未改善项")
                rid = releases.record(cur,shop,parent,"RSI · "+body.candidate,item["config"],knowledge,operator)
            reviews = {**row["reviews"], body.candidate:dict(action=body.action, reason=body.reason.strip(), operator=operator)}
            complete = rid is not None or len(reviews) == len(report["candidates"])
            cur.execute("""UPDATE merchant_rsi_run SET decision=%s,reason=%s,decided_by=%s,decided_at=now(),
                           published_id=%s,reviews=%s::jsonb WHERE merchant=%s AND id=%s""",
                        (choice if complete else None,body.reason.strip(),operator,rid,json.dumps(reviews),shop,str(key)))
            return read_run(cur,shop,key)
