"""Buyer-visible tool starts and committed receipts for a single turn."""
from uuid import UUID, uuid4
from .db import transaction

LABELS = {
    "manage_case":"定位办理事项","request_login":"核对登录状态","open_service_tools":"展开店铺服务工具",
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

DEFAULT_SUBJECT = {
    "plan_display":"双屏用途、接口、供电与现有线材","inspect_return":"本单商品、签收记录与购前陈述",
    "list_my_orders":"本店订单与商品行","find_shared_orders":"本次提到的同单商品",
    "browse_catalog":"本店在售商品及库存","refine_finder":"选购条件与候选清单",
    "handoff":"本次诉求及已核实材料","decide_preview":"当前退款预览与买家选择",
    "search_knowledge":"适用的店铺资料","show_products":"本轮候选商品",
}


def subject(tool, args):
    if not isinstance(args,dict):
        args = {}
    parts = []
    for field, prefix in (("order_ref","订单 "),("line","商品行 "),("package","包裹 "),
                          ("sku","商品 "),("product","商品 "),("color","颜色 "),("device","设备 "),
                          ("ticket_ref","工单 "),("operation_id","售后操作 "),("quantity","件数 "),
                          ("option","规格 "),("category","品类 "),("budget_yuan","预算上限（元）"),
                          ("band_a","第一路距离 "),("band_b","第二路距离 "),
                          ("placed_on","下单日期 "),("reference_sku","对比商品 ")):
        value = args.get(field)
        if isinstance(value,(str,int)) and value:
            parts.append(prefix + str(value)[:64])
    if tool == "search_knowledge" and isinstance(args.get("question"),str):
        parts.append("检索「" + " ".join(args["question"].split())[:72] + "」")
    if tool == "find_shared_orders" and isinstance(args.get("terms"),list):
        parts.extend(str(term)[:32] for term in args["terms"][:6] if isinstance(term,str))
    if tool in ("show_products","prepare_refund_group") and isinstance(args.get("items"),list):
        for item in args["items"][:6]:
            if isinstance(item,dict):
                ref = item.get("sku") if tool=="show_products" else item.get("order_ref")
                if isinstance(ref,str):
                    line = item.get("line")
                    parts.append(ref[:64] + (f" · 商品行 {str(line)[:20]}" if line else ""))
    if tool == "plan_display" and args.get("mode") in ("mirror","extend"):
        parts.insert(0,"两屏同画面" if args["mode"]=="mirror" else "两屏独立显示")
    return " · ".join(parts) or DEFAULT_SUBJECT.get(tool, LABELS.get(tool,""))


def progress_channel(key):
    return "buyer_progress_" + UUID(str(key)).hex


def notify(cur,key):
    cur.execute("SELECT pg_notify(%s,'')",(progress_channel(key),))


def begin(job, tool, args):
    if tool not in LABELS:
        return None
    ident = str(uuid4())
    with transaction() as cur:
        cur.execute("""INSERT INTO turn_tool_activity(turn_id,lease_id,activity_id,tool,subject)
            VALUES (%s,%s,%s,%s,%s) ON CONFLICT(turn_id) DO UPDATE SET
            lease_id=excluded.lease_id,activity_id=excluded.activity_id,
            tool=excluded.tool,subject=excluded.subject""",
            (str(job["id"]),str(job["lease_id"]),ident,tool,subject(tool,args)))
        notify(cur,job["request_key"])
    return ident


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
        elif tool == "get_shipment":
            packages = data.get("packages") or []
            note = "；".join(" · ".join(str(p[k]) for k in ("package","status","scanned_at") if p.get(k))
                            for p in packages[:3]) or "已核对订单行与包裹关联"
        elif tool == "list_my_orders" and isinstance(data.get("items"),list):
            note = f"查到 {len(data['items'])} 行订单商品"
        elif tool == "handoff" and data.get("ticket_ref"):
            note = "工单 " + str(data["ticket_ref"])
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
        steps.append(dict(tool=tool,label=LABELS[tool],subject=subject(tool,fact.get("arguments")),
                          note=note,failed="error" in data,state="failed" if "error" in data else "done"))
    return steps

