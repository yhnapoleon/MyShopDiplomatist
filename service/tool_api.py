"""Authenticated function-call discovery and read invocation for a buyer conversation."""

from typing import Any
from uuid import UUID

from fastapi import Body, Depends

from . import gateway
from .db import transaction
from .turns import owned


def register(app):
    from .app import Transfer, identity

    base = "/v1/conversations/{cid}/tools"

    @app.get(base)
    def list_tools(cid: UUID, actor=Depends(identity)):
        with transaction() as cur:
            conv = owned(cur, cid, actor)
            tools = gateway.describe(cur, conv, "api")
            tools.append({"type":"function","version":1,"mode":"command","function":{
                "name":"handoff_case","description":"将指定事项登记为人工工单，重复转接沿用原编号。",
                "parameters":Transfer.model_json_schema()}})
            return {"tools":tools}

    @app.post(base + "/{name}")
    def call_tool(cid: UUID, name: str, arguments: Any = Body(...), actor=Depends(identity)):
        with transaction() as cur:
            conv = owned(cur, cid, actor)
            return gateway.invoke(cur, conv, name, arguments, channel="api")
