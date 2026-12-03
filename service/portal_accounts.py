"""Local role-bound accounts for the two product entry points."""

import os
import secrets
from typing import Literal
from fastapi import HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from .db import transaction

ACCOUNTS = {
    "lin": ("buyer", "apparel", "buyer-a"),
    "chen": ("buyer", "apparel", "buyer-b"),
    "qinglan": ("merchant", "apparel", "supervisor"),
    "digital": ("merchant", "electronics", "supervisor"),
    "qinglan-desk": ("merchant", "apparel", "specialist"),
    "digital-desk": ("merchant", "electronics", "specialist"),
}


class Credentials(BaseModel):
    username: str
    password: str


class Persona(BaseModel):
    username: str


class Shop(BaseModel):
    merchant: Literal["apparel", "electronics"]


def cookie(side):
    return "demo_session" if side == "buyer" else "knowledge_session"


def read_account(cur, request, side):
    token = request.cookies.get(cookie(side))
    cur.execute(
        "SELECT account,side,merchant,principal,desk_token FROM portal_login WHERE token=%s AND side=%s AND expires_at>now()",
        (token, side),
    )
    row = cur.fetchone()
    if not row:
        raise HTTPException(401, "请登录本端账户。")
    return row


def revoke(cur, token):
    cur.execute(
        "DELETE FROM portal_login WHERE token=%s RETURNING side,desk_token", (token,)
    )
    previous = cur.fetchone()
    if previous:
        if previous["side"] == "buyer":
            cur.execute("DELETE FROM demo_session WHERE token=%s", (token,))
        else:
            cur.execute(
                "DELETE FROM knowledge_operator_session WHERE token=%s", (token,)
            )
            cur.execute(
                "DELETE FROM desk_session WHERE token=%s", (previous["desk_token"],)
            )


def register(app):
    @app.middleware("http")
    async def guard_fixtures(request, call_next):
        if (
            request.method == "POST"
            and request.url.path.startswith("/v1/demo/")
            and os.getenv("SERVICE_TEST_FIXTURES") != "1"
        ):
            return JSONResponse({"detail": "请从账户入口登录。"}, status_code=403)
        return await call_next(request)

    @app.post("/v1/account/{side}/login")
    def login(
        side: Literal["buyer", "merchant"],
        body: Credentials,
        request: Request,
        response: Response,
    ):
        name = body.username.strip().lower()
        account = ACCOUNTS.get(name)
        if (
            not account
            or side != account[0]
            or not secrets.compare_digest(body.password.encode(), b"ZhidaDemo26")
        ):
            raise HTTPException(401, "账号或密码不正确。")
        return issue_session(side, name, request, response)

    @app.post("/v1/account/{side}/persona")
    def persona(side: Literal["buyer", "merchant"], body: Persona, request: Request, response: Response):
        account = ACCOUNTS.get(body.username)
        if not account or account[0] != side:
            raise HTTPException(422, "请选择此端的演示身份。")
        return issue_session(side, body.username, request, response)

    def issue_session(side, name, request, response):
        _, shop, principal = ACCOUNTS[name]
        token = secrets.token_urlsafe(32)
        desk = None
        with transaction() as cur:
            revoke(cur, request.cookies.get(cookie(side)))
            if side == "buyer":
                cur.execute(
                    "INSERT INTO demo_session VALUES(%s,%s,%s,now()+interval '8 hours')",
                    (token, shop, principal),
                )
            else:
                desk = secrets.token_urlsafe(32)
                cur.execute(
                    "INSERT INTO knowledge_operator_session VALUES(%s,%s,%s,now()+interval '8 hours')",
                    (
                        token,
                        shop,
                        "demo-admin" if principal == "supervisor" else "demo-editor",
                    ),
                )
                cur.execute(
                    "INSERT INTO desk_session VALUES(%s,%s,%s,now()+interval '8 hours')",
                    (desk, shop, principal),
                )
                response.set_cookie(
                    "desk_session",
                    desk,
                    httponly=True,
                    samesite="strict",
                    max_age=28800,
                )
            cur.execute(
                "INSERT INTO portal_login VALUES(%s,%s,%s,%s,%s,%s,now()+interval '8 hours')",
                (token, name, side, shop, principal, desk),
            )
        response.set_cookie(
            cookie(side), token, httponly=True, samesite="strict", max_age=28800
        )
        return dict(account=name, side=side, merchant=shop, principal=principal)

    @app.get("/v1/account/{side}")
    def me(side: Literal["buyer", "merchant"], request: Request):
        with transaction() as cur:
            row = dict(read_account(cur, request, side))
        row.pop("desk_token")
        return row

    @app.post("/v1/account/{side}/logout")
    def logout(
        side: Literal["buyer", "merchant"], request: Request, response: Response
    ):
        with transaction() as cur:
            revoke(cur, request.cookies.get(cookie(side)))
        response.delete_cookie(cookie(side))
        if side == "merchant":
            response.delete_cookie("desk_session")
        return {"ok": True}

    @app.post("/v1/account/buyer/shop")
    def shop(body: Shop, request: Request):
        with transaction() as cur:
            row = read_account(cur, request, "buyer")
            token = request.cookies.get(cookie("buyer"))
            cur.execute(
                "UPDATE portal_login SET merchant=%s WHERE token=%s",
                (body.merchant, token),
            )
            cur.execute(
                "UPDATE demo_session SET merchant=%s WHERE token=%s",
                (body.merchant, token),
            )
        return {"merchant": body.merchant, "buyer": row["principal"]}
