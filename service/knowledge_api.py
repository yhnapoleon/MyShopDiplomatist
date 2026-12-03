"""Merchant-controlled publication and buyer access to the sources of their answers."""

import base64
import binascii
import secrets
from contextlib import contextmanager
from typing import Annotated, Literal
from urllib.parse import quote
from uuid import UUID

from fastapi import Cookie, Depends, Header, HTTPException, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from . import knowledge_store as store
from .knowledge_rank import EncoderUnavailable
from .db import transaction
from .turns import owned


class Form(BaseModel):
    model_config = ConfigDict(extra="forbid")


class OperatorLogin(Form):
    merchant: Literal["apparel", "electronics"]
    role: Literal["editor", "admin"] = "editor"


class Import(Form):
    document_key: str = Field(min_length=1, max_length=100, pattern=r"\S")
    filename: str = Field(min_length=1, max_length=200)
    title: str = Field(min_length=1, max_length=200, pattern=r"\S")
    kind: Literal["size", "compatibility", "activity", "return", "faq", "wash"]
    content_base64: str = Field(min_length=1, max_length=5_592_408)
    valid_from: AwareDatetime
    valid_until: AwareDatetime | None = None
    metadata: dict[str, str] = Field(default_factory=dict, max_length=24)


class Publish(Form):
    expected_parent: UUID | None
    revisions: list[UUID] = Field(min_length=1, max_length=128)


class Rollback(Form):
    expected_parent: UUID


class Revoke(Form):
    reason: str = Field(min_length=1, max_length=500, pattern=r"\S")


def operator_identity(knowledge_session: Annotated[str | None, Cookie()] = None,
                      expected_shop: Annotated[str | None, Header(alias="X-Knowledge-Shop")] = None):
    with transaction() as cur:
        cur.execute(
            "SELECT merchant,operator FROM knowledge_operator_session WHERE token=%s AND expires_at>now()",
            (knowledge_session,),
        )
        actor = cur.fetchone()
    if not actor:
        raise HTTPException(401, "请选择本地模拟运营身份。")
    if expected_shop and expected_shop != actor["merchant"]:
        raise HTTPException(409, "另一个页面已切换运营店铺，请重新进入本店资料库。")
    return actor


Operator = Annotated[dict, Depends(operator_identity)]


@contextmanager
def knowledge_transaction():
    try:
        with transaction() as cur:
            yield cur
    except store.ReleaseConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except EncoderUnavailable as exc:
        raise HTTPException(503, "资料索引构建暂不可用，请检查本地编码器后重试。") from exc
    except KeyError as exc:
        raise HTTPException(404, "本店资料或发布记录不可用。") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


def register(app, buyer_identity):
    base = "/v1/merchant/knowledge"

    @app.post("/v1/demo/knowledge-session")
    def assume_operator(body: OperatorLogin, response: Response,
                        knowledge_session: Annotated[str | None, Cookie()] = None):
        token = secrets.token_urlsafe(32)
        actor = {"merchant": body.merchant, "operator": "demo-" + body.role}
        with transaction() as cur:
            cur.execute("DELETE FROM knowledge_operator_session WHERE token=%s", (knowledge_session,))
            cur.execute(
                """INSERT INTO knowledge_operator_session(token,merchant,operator,expires_at)
                   VALUES (%s,%s,%s,now()+interval '8 hours')""",
                (token, actor["merchant"], actor["operator"]),
            )
        response.set_cookie("knowledge_session", token, httponly=True, samesite="strict", max_age=8*3600)
        return actor

    @app.get(base)
    def inventory(actor: Operator):
        with knowledge_transaction() as cur:
            return dict(store.list_documents(cur, actor["merchant"]), merchant=actor["merchant"])

    @app.post(base + "/imports", status_code=201)
    def import_file(body: Import, actor: Operator):
        try:
            content = base64.b64decode(body.content_base64, validate=True)
        except (ValueError, binascii.Error) as exc:
            raise HTTPException(422, "文件编码无效，请重新选择文件。") from exc
        if len(content) > 4 * 1024 * 1024:
            raise HTTPException(413, "单个文件限 4 MiB。")
        if body.valid_until is not None and body.valid_until <= body.valid_from:
            raise HTTPException(422, "截止时间应晚于生效时间。")
        with knowledge_transaction() as cur:
            return store.import_document(cur, actor["merchant"], body.document_key, body.filename,
                                         content, body.kind, title=body.title, metadata=body.metadata,
                                         valid_from=body.valid_from.isoformat(),
                                         valid_until=body.valid_until.isoformat() if body.valid_until else None)

    @app.get(base + "/imports/{revision}")
    def preview(revision: UUID, actor: Operator):
        with knowledge_transaction() as cur:
            return store.preview_document(cur, actor["merchant"], str(revision))

    @app.get(base + "/imports/{revision}/original")
    def original(revision: UUID, actor: Operator):
        with knowledge_transaction() as cur:
            name, content, digest = store.original_file(cur, actor["merchant"], str(revision))
        return Response(content=content, media_type="application/octet-stream", headers={
            "Content-Disposition": "attachment; filename*=UTF-8''" + quote(name, safe=""),
            "ETag": '"' + digest + '"',
        })

    @app.post(base + "/releases", status_code=201)
    def publish_release(body: Publish, actor: Operator):
        with knowledge_transaction() as cur:
            head = store.publish(cur, actor["merchant"], [str(i) for i in body.revisions],
                                 str(body.expected_parent) if body.expected_parent else None, actor["operator"])
            return {"release_id": head}

    @app.post(base + "/releases/{target}/rollback")
    def rollback(target: UUID, body: Rollback, actor: Operator):
        with knowledge_transaction() as cur:
            head = store.rollback(cur, actor["merchant"], str(target), str(body.expected_parent), actor["operator"])
            return {"release_id": head}

    @app.post(base + "/imports/{revision}/revoke")
    def revoke(revision: UUID, body: Revoke, actor: Operator):
        with knowledge_transaction() as cur:
            store.revoke(cur, actor["merchant"], str(revision), body.reason.strip(), actor["operator"])
            return {"revision": str(revision), "revoked": True}

    @app.get("/v1/conversations/{cid}/sources/{segment_id}")
    def cited_source(cid: UUID, segment_id: str, actor=Depends(buyer_identity)):
        with knowledge_transaction() as cur:
            owned(cur, cid, actor)
            # Only evidence returned to this conversation can open a buyer-facing source.
            # Retrieval traces also contain uncited candidates; restrict this lookup to evidence.
            cur.execute(
                """SELECT EXISTS(
                     SELECT 1 FROM conversation_event e
                     CROSS JOIN LATERAL jsonb_array_elements(e.payload->'evidence') AS hit
                     WHERE e.conversation_id=%s AND hit->>'segment_id'=%s
                     UNION ALL
                     SELECT 1 FROM gateway_call g
                     CROSS JOIN LATERAL jsonb_array_elements(g.result->'evidence') AS hit
                     WHERE g.conversation_id=%s AND g.channel='api' AND g.tool='search_knowledge'
                       AND g.outcome='succeeded' AND hit->>'segment_id'=%s
                   ) AS issued""",
                (str(cid), segment_id, str(cid), segment_id),
            )
            if not cur.fetchone()["issued"]:
                raise HTTPException(404, "此会话没有该来源。")
            source = store.open_segment(cur, actor["merchant"], segment_id)
            if source is None:
                raise HTTPException(404, "该原段不可用。")
            return source

