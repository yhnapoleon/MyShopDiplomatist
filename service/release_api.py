"""Operator preview, publication and rollback for the two demonstration shops."""
import json
from datetime import time
from uuid import UUID, uuid4

from fastapi import HTTPException
from pydantic import Field

from . import knowledge_store as kb, merchant_releases as releases
from .knowledge_api import Form, Operator, Rollback, knowledge_transaction
from .presentation import Presentation


class Settings(Form):
    opens: time
    closes: time
    search_enabled: bool


class Configuration(Form):
    presentation: Presentation = Field(default_factory=Presentation)
    flow: dict
    catalog: dict[str, str]
    queues: dict[str, str]
    reply_template: str = Field(min_length=1, max_length=500)


class Draft(Form):
    expected_parent: UUID
    title: str = Field(min_length=1, max_length=100, pattern=r"\S")
    config: Configuration
    revisions: list[UUID] = Field(default_factory=list)
    sleeve_cm: int | None = Field(default=None, gt=0, le=200)


def draft_row(cur, shop, key):
    cur.execute("SELECT * FROM merchant_draft WHERE merchant=%s AND id=%s", (shop, str(key)))
    row = cur.fetchone()
    if not row:
        raise HTTPException(404, "找不到本店草稿")
    return row


def require_parent(parent, expected):
    if parent["release_id"] != str(expected):
        raise kb.ReleaseConflict("本店已经换版，请基于当前版重新预览")


def describe(cur, shop, draft):
    parent = releases.by_id(cur, shop, draft["parent_id"])
    labels = {"flow": "接待流程", "catalog": "组件目录", "queues": "接单队列", "reply_template": "答复模板"}
    changes = [{"label": label, "before": parent["config"][key], "after": draft["config"][key]}
               for key, label in labels.items() if draft["config"][key] != parent["config"][key]]
    before = parent["config"].get("presentation", Presentation().model_dump())
    after = draft["config"].get("presentation", Presentation().model_dump())
    if before != after:
        changes.append({"label": "买家卡片布局", "before": before, "after": after})
    for revision in draft["revisions"]:
        doc = kb.preview_document(cur, shop, revision)
        previous = kb._members(cur, shop, parent["knowledge_release_id"])
        old_id = next((v for (k, start), v in previous.items() if k == doc["document_key"]
                       and start.isoformat() == doc["valid_from"]), None)
        old = kb.preview_document(cur, shop, old_id) if old_id else {"segments": []}
        before = {s["locator"]: s["text"] for s in old["segments"]}
        after = {s["locator"]: s["text"] for s in doc["segments"]}
        for loc in sorted(before.keys() | after.keys()):
            if before.get(loc) != after.get(loc):
                changes.append({"label": f"{doc['title']} · {loc}", "before": before.get(loc), "after": after.get(loc)})
        if before == after:
            changes.append({"label": doc["title"], "before": old_id, "after": revision})
    return dict(draft, changes=changes, examples=releases.preview(draft["config"], shop),
                parent_examples=releases.preview(parent["config"], shop))


def register(app):
    base = "/v1/merchant/releases"

    @app.get(base)
    def dashboard(actor: Operator):
        shop = actor["merchant"]
        with knowledge_transaction() as cur:
            parent = releases.current(cur, shop)
            cur.execute("""SELECT r.release_id,r.edition,r.title,r.operator,r.created_at,r.restored_from,
                       e.id AS evaluation_id FROM merchant_release r LEFT JOIN merchant_rsi_run e
                       ON e.merchant=r.merchant AND e.published_id=r.release_id
                       WHERE r.merchant=%s ORDER BY r.edition DESC""", (shop,))
            history = cur.fetchall()
            cur.execute("""SELECT id,title,parent_id FROM merchant_draft WHERE merchant=%s AND published_id IS NULL
                ORDER BY created_at DESC""", (shop,))
            drafts = cur.fetchall()
            docs = kb.list_documents(cur, shop)["documents"]
            cur.execute("""SELECT to_char(opens,'HH24:MI') AS opens,to_char(closes,'HH24:MI') AS closes,
                enabled AS search_enabled FROM desk_hours JOIN merchant_tool_permission USING(merchant)
                WHERE merchant=%s AND tool='search_knowledge'""", (shop,))
            settings = cur.fetchone()
            cur.execute("""SELECT operator,changed_at FROM merchant_setting_change WHERE merchant=%s
                ORDER BY changed_at DESC LIMIT 1""", (shop,))
            return dict(settings=settings, last_setting_change=cur.fetchone(), merchant=shop, current=parent, history=history, drafts=drafts,
                        imports=[{"revision": d["revision"], "title": d["title"]} for d in docs
                                 if d["status"] == "draft" and not d["issues"]])

    @app.post("/v1/merchant/service-settings")
    def update_settings(body: Settings, actor: Operator):
        if actor["operator"] != "demo-admin":
            raise HTTPException(403, "请使用本店模拟管理员身份")
        if body.opens >= body.closes:
            raise HTTPException(422, "请填写同一日内的接待起止时间")
        shop = actor["merchant"]
        with knowledge_transaction() as cur:
            cur.execute("UPDATE desk_hours SET opens=%s,closes=%s WHERE merchant=%s", (body.opens, body.closes, shop))
            cur.execute("""UPDATE merchant_tool_permission SET enabled=%s WHERE merchant=%s AND tool='search_knowledge'""",
                        (body.search_enabled, shop))
            cur.execute("INSERT INTO merchant_setting_change(merchant,operator,settings) VALUES (%s,%s,%s::jsonb)",
                        (shop, actor["operator"], body.model_dump_json()))
        return body

    @app.post(base, status_code=201)
    def save(body: Draft, actor: Operator):
        shop = actor["merchant"]
        with knowledge_transaction() as cur:
            parent = releases.current(cur, shop)
            require_parent(parent, body.expected_parent)
            config = body.config.model_dump()
            if "presentation" not in body.config.model_fields_set and "presentation" in parent["config"]:
                config["presentation"] = parent["config"]["presentation"]
            releases.preview(config, shop)
            previous_flow = parent["config"]["flow"]
            if config["flow"] != previous_flow:
                config["flow"]["revision"] = previous_flow["revision"] + 1
            revisions = [str(r) for r in body.revisions]
            if body.sleeve_cm is not None:
                revisions.append(releases.size_example(cur, shop, parent, body.sleeve_cm))
            for revision in revisions:
                doc = kb.preview_document(cur, shop, revision)
                if doc["issues"] or doc["revoked"]:
                    raise ValueError("请先核实资料修订或选择有效资料")
            key = str(uuid4())
            cur.execute("""INSERT INTO merchant_draft(merchant,id,parent_id,title,config,revisions)
                VALUES (%s,%s,%s,%s,%s::jsonb,%s)""",
                        (shop, key, parent["release_id"], body.title.strip(), json.dumps(config), revisions))
            return describe(cur, shop, draft_row(cur, shop, key))

    @app.get(base + "/drafts/{key}")
    def view_draft(key: UUID, actor: Operator):
        with knowledge_transaction() as cur:
            return describe(cur, actor["merchant"], draft_row(cur, actor["merchant"], key))

    @app.post(base + "/{key}/publish")
    def publish(key: UUID, actor: Operator):
        shop, operator = actor["merchant"], actor["operator"]
        with knowledge_transaction() as cur:
            knowledge = kb._lock(cur, shop)
            draft = draft_row(cur, shop, key)
            if draft["published_id"]:
                return releases.by_id(cur, shop, draft["published_id"])
            parent = releases.current(cur, shop)
            require_parent(parent, draft["parent_id"])
            if draft["revisions"]:
                knowledge = kb.publish(cur, shop, draft["revisions"], knowledge, operator, sync=False)
            rid = releases.record(cur, shop, parent, draft["title"], draft["config"], knowledge, operator)
            cur.execute("UPDATE merchant_draft SET published_id=%s WHERE merchant=%s AND id=%s", (rid, shop, str(key)))
            return releases.by_id(cur, shop, rid)

    @app.post(base + "/{key}/rollback")
    def rollback(key: UUID, body: Rollback, actor: Operator):
        shop, operator = actor["merchant"], actor["operator"]
        with knowledge_transaction() as cur:
            knowledge = kb._lock(cur, shop)
            parent = releases.current(cur, shop)
            require_parent(parent, body.expected_parent)
            target = releases.by_id(cur, shop, str(key))
            if not target:
                raise HTTPException(404, "找不到本店历史版本")
            if knowledge != target["knowledge_release_id"]:
                knowledge = kb.rollback(cur, shop, target["knowledge_release_id"], knowledge, operator, sync=False)
            rid = releases.record(cur, shop, parent, f"恢复 V{target['edition']} · {target['title']}",
                                  target["config"], knowledge, operator, str(key))
            return releases.by_id(cur, shop, rid)
