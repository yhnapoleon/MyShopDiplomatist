import base64
import binascii
from hashlib import sha256
from urllib.parse import quote
from uuid import UUID

from fastapi import Depends, HTTPException, Response
from pydantic import BaseModel, Field
from .db import transaction
from .knowledge_api import Operator
from .turns import publish


class Photo(BaseModel):
    line:str|None=None
    name: str = Field(min_length=1, max_length=160)
    data: str = Field(min_length=1, max_length=2796204)


def scope(cur, case, actor):
    cur.execute(
        """SELECT v.id,v.phase,c.id AS conversation_id FROM case_view v JOIN conversation c ON c.id=v.conversation_id
        WHERE v.id=%s AND v.kind IN ('complaint','refund') AND c.merchant=%s AND (%s::text IS NULL OR c.buyer=%s)""",
        (str(case), actor["merchant"], actor.get("buyer"), actor.get("buyer")),
    )
    row = cur.fetchone()
    if not row:
        raise HTTPException(404, "找不到这项投诉。")
    return row


def listing(case, actor,line=None):
    with transaction() as cur:
        scope(cur, case, actor)
        cur.execute(
            "SELECT digest,label,submitted_at FROM care_attachment WHERE case_id=%s AND (%s::text IS NULL OR order_line=%s) ORDER BY submitted_at",
            (str(case),line,line),
        )
        return cur.fetchall()


def download(case, digest, actor):
    with transaction() as cur:
        scope(cur, case, actor)
        cur.execute(
            "SELECT label,mime,content FROM care_attachment WHERE case_id=%s AND digest=%s",
            (str(case), digest),
        )
        row = cur.fetchone()
        if not row:
            raise HTTPException(404, "找不到附件。")
        return Response(
            bytes(row["content"]),
            media_type=row["mime"],
            headers={
                "Content-Disposition": "attachment; filename*=UTF-8''"
                + quote(row["label"], safe=""),
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "private, no-store",
            },
        )


def register(app, identity):
    @app.get("/v1/buyer/complaints/{case}/photos")
    def buyer_list(case: UUID, actor=Depends(identity),line:str|None=None):
        return listing(case, actor,line)

    @app.get("/v1/merchant/complaints/{case}/photos")
    def merchant_list(case: UUID, actor: Operator):
        return listing(case, actor)

    @app.get("/v1/buyer/complaints/{case}/photos/{digest}")
    def buyer_file(case: UUID, digest: str, actor=Depends(identity)):
        return download(case, digest, actor)

    @app.get("/v1/merchant/complaints/{case}/photos/{digest}")
    def merchant_file(case: UUID, digest: str, actor: Operator):
        return download(case, digest, actor)

    @app.post("/v1/buyer/complaints/{case}/photos")
    def upload(case: UUID, body: Photo, actor=Depends(identity)):
        try:
            raw = base64.b64decode(body.data, validate=True)
        except (ValueError, binascii.Error):
            raise HTTPException(422, "无法读取图片。")
        mime = (
            "image/png"
            if raw.startswith(bytes.fromhex("89504e470d0a1a0a"))
            else "image/jpeg"
            if raw.startswith(bytes.fromhex("ffd8ff"))
            else None
        )
        if not mime or len(raw) > 2 * 1024 * 1024:
            raise HTTPException(422, "请提交不超过 2 MB 的 PNG 或 JPEG 图片。")
        digest = sha256(raw).hexdigest()
        with app.state.store.write() as cur:
            info = scope(cur, case, actor)
            cur.execute(
                "SELECT id FROM conversation WHERE id=%s FOR UPDATE",
                (info["conversation_id"],),
            )
            if scope(cur, case, actor)["phase"] == "resolved":
                raise HTTPException(409, "这项投诉已经办结。")
            cur.execute(
                """INSERT INTO care_attachment(case_id,digest,label,mime,content,order_line) VALUES(%s,%s,%s,%s,%s,%s)
                ON CONFLICT DO NOTHING RETURNING label""",
                (case, digest, body.name, mime, raw,body.line),
            )
            if cur.fetchone():
                publish(
                    cur,
                    info["conversation_id"],
                    dict(
                        role="notice",
                        case_id=str(case),
                        text="已收到本事项凭据「"
                        + body.name
                        + "」，后续处理人可在本事项查阅。",
                    ),
                )
        return {"digest": digest}
