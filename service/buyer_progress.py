"""Buyer-visible receipts projected from completed tool calls in one customer turn."""

LABELS = {
    "plan_display":"核对双屏接法与库存", "inspect_return":"定位退货商品与购前证据",
    "list_my_orders":"查找订单", "find_shared_orders":"匹配同单商品", "get_order":"核对商品与实付",
    "get_shipment":"查询包裹扫描", "search_knowledge":"查阅本店资料", "browse_catalog":"查询商品和库存",
    "check_body_fit":"核对身高与体重",
    "refine_finder":"调整预算与候选清单", "show_products":"整理候选商品", "get_refund_options":"比较可退金额", "preview_refund":"核对退款条件",
    "prepare_refund_group":"逐行试算退款", "get_after_sale":"查询售后进度", "get_ticket":"查询工单",
    "offer_use_guide":"生成排查入口", "prepare_exchange":"核对换货差价", "prepare_amendment":"核对仓库与新规格",
    "prepare_freight":"核对运费条件", "list_exchange_variants":"查询可换规格", "prepare_parcel_watch":"核对复查条件",
    "cancel_parcel_watch":"撤销物流复查", "decide_offer":"处理买家选择", "decide_preview":"处理退款选择",
    "handoff":"交接工单", "save_preference":"保存买家偏好",
}


def public_steps(facts):
    steps = []
    for fact in facts or []:
        tool = fact.get("tool")
        if tool not in LABELS:
            continue
        data = fact.get("result") or {}
        note = "已取得回执"
        if "error" in data:
            note = "本次未办成"
        elif tool == "get_order":
            note = f"{data['order_ref']} · {len(data['items'])} 行商品"
        elif tool == "check_body_fit":
            matched = " / ".join(data["matches"]) or "没有同时命中的尺码"
            note = f"{data['title']} · {matched}"
        elif tool == "search_knowledge":
            hits = data.get("evidence") or []
            note = "、".join(dict.fromkeys(r.get("title") or "店内资料" for r in hits)) if hits else "暂无匹配资料"
        elif tool == "get_refund_options":
            note = f"可退 {data['available_quantity']} 件"
        elif tool == "preview_refund" and "amount_cents" in data:
            note = f"{data['quantity']} 件 · {data['amount_cents']/100:.2f} {data['currency']} · 待确认"
        steps.append(dict(label=LABELS[tool],note=note,failed="error" in data))
    return steps

