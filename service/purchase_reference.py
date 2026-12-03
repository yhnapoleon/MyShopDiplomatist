"""Ground price comparisons in the buyer's named orders before routing to after-sales."""

import re
from fastapi import HTTPException
from .case_routing import ORDER
from .gateway import invoke


RANK = re.compile(r"便宜|低价|更低|最低|贵|高价|更高|最高")
RETURN = re.compile(
    r"退(?:便宜|贵|低价|高价|那|这|到|回)|只(?:想|要)?退|申请退|想退|我要退|帮我退"
)
REPLACE = re.compile(
    r"改主意|改为只退|改成只退|改退|换退|改退为|不退.+(?:只退|改退|改为)|说错了.{0,6}只退"
)
ADD = re.compile(r"另外|另开|另退|也要退|也退|再退|再开|单独")
PRICE = re.compile(r"实付|成交价|支付金额|买入价")
PAID = re.compile(r"收到|已购|买过|买了|我买的|订单|那两单")
PAYMENT = re.compile(
    r"退(?:到|回|至)\s*(?:我的|原)?(信用卡|礼品卡|PayPal|支付宝)", re.I
)
ASK_ONLY = re.compile(
    r"只问|先问|只想知道|只想比较|不(?:要|用|想)?退(?:了|货|款)|先不(?:办|退)"
)


def comparison_request(text, prior):
    rank = RANK.search(text)
    if re.search("预算|打算买|准备买|想买", text) and not (
        ORDER.search(text) or PAID.search(text) or RETURN.search(text)
    ):
        return False
    if re.search("想买|打算买|准备买|推荐|物流|快递", text) and not PRICE.search(text):
        return False
    if prior and (
        rank
        or PRICE.search(text)
        or PAYMENT.search(text)
        or prior.get("waiting_orders")
        and ORDER.search(text)
        or prior.get("waiting_subject")
        and not ORDER.search(text)
        or prior.get("waiting_payment")
        and re.search("包装|原因|配件|原路|礼品卡|信用卡", text)
    ):
        return True
    return bool(
        (rank and (RETURN.search(text) or PAID.search(text)))
        or (
            PRICE.search(text)
            and (ORDER.search(text) or PAID.search(text))
            and re.search("比|哪|两", text)
        )
    )


def resolve(cur, conv, text, prior):
    orders = list(dict.fromkeys(m[0].upper() for m in ORDER.finditer(text)))
    ranks = {
        "min" if v in ("便宜", "低价", "更低", "最低") else "max"
        for v in RANK.findall(text)
    }
    payment = PAYMENT.search(text)
    state = dict(prior)
    if prior.get("waiting_orders") and len(orders) == 1:
        orders = list(dict.fromkeys([*prior.get("orders", []), *orders]))
    if orders:
        state["orders"] = orders
    if re.search(r"(?:别|不要|不退|不是).{0,4}(?:贵|便宜)", text):
        state.pop("rank", None)
    elif len(ranks) == 1:
        state["rank"] = ranks.pop()
    elif ranks:
        state.pop("rank", None)
    if payment:
        state["payment"] = payment[1]
    elif state.get("waiting_payment") and "原路" in text:
        state.pop("payment", None)
    if RETURN.search(text):
        state["refund"] = True
    if ASK_ONLY.search(text) or (
        re.search(r"哪(?:台|件|款|个|一)|谁更|比较|对比|[？?]", text)
        and not RETURN.search(text)
        and not re.search(r"按.+办", text)
    ):
        state["refund"] = False
    # The first utterance may supply the product before either order number.
    if not prior or orders and not prior.get("subject"):
        state["subject"] = text
    state["waiting_orders"] = len(state.get("orders", [])) < 2
    if state["waiting_orders"]:
        return state, None, "请提供要比较的两笔订单号，我会按订单行核对实付。"
    candidates = []
    groups = []
    for ref in state["orders"]:
        try:
            groups.append(invoke(cur, conv, "get_order", {"order_ref": ref})["items"])
        except HTTPException as exc:
            if exc.status_code != 404:
                raise
            return state, None, "其中有订单无法在本店购买记录中核实，请核对订单号。"
    names = {item["label"] for group in groups for item in group}
    mentioned = {name for name in names if name in text}
    if not mentioned:
        mentioned = {name for name in names if name in state.get("subject", "")}
    state["waiting_subject"] = len(mentioned) != 1
    if state["waiting_subject"]:
        return state, None, "请说明要比较的商品名称。"
    state["subject"] = mentioned.pop()
    for group in groups:
        matched = [item for item in group if item["label"] == state["subject"]]
        if (
            len(matched) != 1
            or matched[0]["paid_cents"] is None
            or matched[0]["quantity"] != 1
        ):
            return (
                state,
                None,
                "请核对各订单中的商品行、件数和实付，当前无法唯一比较每件实付。",
            )
        candidates.append(matched[0])
    amounts = [item["paid_cents"] for item in candidates]
    summary = (
        "；".join(
            f"{i['order_ref']} 第{i['line']}行 {i['color']}{i['label']} 实付 {i['paid_cents'] / 100:.2f} 元"
            for i in candidates
        )
        + "。"
    )
    rank = state.get("rank")
    if not rank:
        if state.get("refund") or len(ranks) or re.search("不退|不要|不是", text):
            return state, None, summary + "请说明要选哪件。"
        rank = "max"
    value = min(amounts) if rank == "min" else max(amounts)
    best = [i for i in candidates if i["paid_cents"] == value]
    if len(best) != 1:
        return state, None, summary + "目标价格相同，请按订单号指定商品。"
    chosen = best[0]
    summary += f"实付{'最低' if rank == 'min' else '最高'}的是 {chosen['order_ref']} 的{chosen['color']}{chosen['label']}。"
    if not state.get("refund"):
        return state, None, summary
    if re.search(
        "整单|全单|全部退|如果|除了|保留|不退.{0,8}(贵|便宜)", text
    ) or ADD.search(text):
        return state, None, summary + "请分别说明本次要办理的订单和商品范围。"
    if state.get("payment"):
        options = invoke(
            cur,
            conv,
            "get_refund_options",
            {"order_ref": chosen["order_ref"], "line": chosen["line"]},
        )
        state["waiting_payment"] = (
            state["payment"].casefold() not in options["payment_summary"].casefold()
        )
        if state["waiting_payment"]:
            return (
                state,
                None,
                summary
                + f"该商品只能原路退至{options['payment_summary']}，请确认退款去向。",
            )
    state["waiting_payment"] = False
    return state, chosen, summary
