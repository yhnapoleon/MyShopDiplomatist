"""Choose which authorized tool descriptions to send on a buyer turn."""

import re
from .case_routing import REPLACEMENT_MENTION


REFUND_TOOLS = {
    "manage_case",
    "list_my_orders",
    "find_shared_orders",
    "get_order",
    "get_shipment",
    "get_refund_options",
    "preview_refund",
    "prepare_refund_group",
    "decide_preview",
    "get_after_sale",
    "search_knowledge",
    "handoff",
    "get_ticket",
    "inspect_return",
}
OPEN_TOOLS = "open_service_tools"
REFUND_REQUEST = re.compile(r"退款|退货|退掉|想退|只退|退一件|退多少|取消订单|买错了")


def select(specs, text, work, required_tool):
    """A new turn starts afresh. A mixed request can expand during its own tool loop."""
    settled = (work.get("preview_intent") or {}).get("action") in ("confirm", "cancel")
    replacement = REPLACEMENT_MENTION.search(text) and re.search(
        r"投诉|人工|店员|专员", text
    )
    if (
        required_tool
        or work.get("service_tools_open")
        or not (REFUND_REQUEST.search(text) or settled or replacement)
    ):
        return specs
    visible = REFUND_TOOLS
    if replacement and not (REFUND_REQUEST.search(text) or settled):
        visible = {
            "get_order",
            "list_my_orders",
            "get_shipment",
            "handoff",
            "get_ticket",
            "manage_case",
            "search_knowledge",
        }
    omitted = [
        s["function"]["name"] for s in specs if s["function"]["name"] not in visible
    ]
    if not omitted:
        return specs
    return [s for s in specs if s["function"]["name"] in visible] + [
        {
            "type": "function",
            "function": {
                "name": OPEN_TOOLS,
                "description": "本轮若还要核对商品、尺码、兼容性或办理其他业务，先调用此工具。"
                "下一步即可使用：" + "、".join(omitted),
                "parameters": {
                    "type": "object",
                    "properties": {},
                    "additionalProperties": False,
                },
            },
        }
    ]
