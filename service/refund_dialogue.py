"""Bind natural-language decisions to the refund cards visible before this turn."""

import json
from typing import Literal

from pydantic import BaseModel

from .customer_model import ReplyReview, structured


class CardIntent(BaseModel):
    action: Literal["confirm", "cancel", "hold", "revise", "unclear", "other"]
    card: int | None
    quote: str


def resolve(messages):
    context = json.loads(messages[1]["content"].removeprefix("当前上下文 "))
    cards = []
    for case in context["cases"]:
        q = case.get("preview")
        if case["owner"] == "bot" and q and q["id"] == case.get("shown_preview"):
            cards.append(dict(case_id=case["id"], preview_id=q["id"], current=case["id"] == context["active"],
                              **{k: q[k] for k in ("label", "order_ref", "line", "quantity", "amount_cents")}))
    if not cards:
        return None, None
    buyer = messages[2]["content"]
    choice, receipt = structured(
        "判断买家本轮对之前展示的哪一份退款卡作出什么决定。card 是列表序号，从 1 起；quote 原样摘录本轮买家决定。"
        "confirm 仅限明确无条件要求现在提交，买家重述的对象、数量、金额均须符合该卡。"
        "cancel 是放弃该申请或决定留下商品。hold 是先等等、保留待定或先别提交。revise 是要换一个对象、数量或方案。"
        "提问、假设、附加未满足的条件、事后再决定都不授权提交。金额单位为分。"
        "可以办理一份并保留另一份，此时只选要办理的卡。目标或授权有歧义、多份都要求操作时用 unclear；"
        "询问、独立新增、进度和其他话题用 other。保留一份待定又要求另出新卡时，保留旧卡并允许另开事项。"
        "若简短同意，用最近对话核对是否确实在请买家提交这张卡。",
        dict(cards=cards, history=context["history"][-6:], buyer=buyer), CardIntent,
    )
    target = cards[choice.card - 1] if choice.card and 1 <= choice.card <= len(cards) else {}
    action = choice.action
    if action in ("confirm", "cancel", "revise") and (
        not target or not choice.quote.strip() or choice.quote not in buyer
    ):
        action = "unclear"
    return dict(action=action, quote=choice.quote, case_id=target.get("case_id"),
                preview_id=target.get("preview_id")), receipt


def review(buyer, draft, facts, intent, current):
    evidence = [
        dict(tool=f["tool"], result=f["result"])
        for f in facts if f["tool"] in (
            "preview_refund", "decide_preview", "get_after_sale", "get_refund_options",
            "manage_case", "decide_offer", "handoff",
        )
    ]
    return structured(
        "核对待发布的客服文字中退款办理、撤回、到账和金额陈述与交易证据是否相符。"
        "仅仅收到确认、尝试调用、工具报错、待确认卡都不能说已登记、正在提交或稍后会自动办理。"
        "撤销卡片须有撤销回执或相应已失效证据；区分暂缓、待定与已撤销。"
        "明确区分申请已登记与款项已到账。金额按对应数量的 quantity_quotes 或冻结金额核对，单位分。"
        "以前已登记可以依据当前事项的 operation_id；只有询价、重复买家的意愿、说明条件或下一步均可。"
        "只判上述事实矛盾。若有误，correction 给出要纠正的具体事实。",
        dict(buyer=buyer, draft=draft, transactions=evidence, intent=intent, current=current),
        ReplyReview,
    )
