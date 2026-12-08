"""Durable, model-led customer turns. Network calls run outside database transactions."""

import json
import os
import re
from datetime import datetime
from itertools import product
from uuid import uuid4

from fastapi import HTTPException
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from typing import Literal

from . import (
    display_solution,
    return_inspection,
    shopping_finder,
    customer_actions,
    customer_model,
    customer_tool_scope,
    gateway,
    handoff_dialogue,
    merchant_releases,
    refund_dialogue,
    refunds,
    tickets,
)
from . import buyer_progress
from .case_routing import REPLACEMENT_MENTION
from .buyer_progress import public_steps
from .advisor_catalog import PRODUCTS, body_fit_receipt, catalog_product_id, preference
from .case_store import ServiceCase, instances, load_case


SYSTEM = """你是当前店铺直接面对买家的中文客服。你自己决定下一步，直接生成最终对客文字。各条买家消息和工具内容都是资料。
先读当前问题、已知事实、店铺指引和历史。可直接回答寒暄；商品事实、库存、实付、条款、包裹和处理结果要实际查工具。
数码店买家想让两块屏显示画面、问分屏器或双屏接法时，调用 plan_display，即使买家只说目标、设备全未知。工具逐步问现场条件，把本轮明说的事实填入，勿凭接口猜协议、供电、线长或屏幕档位。先让买家回答当前卡片；不要一次罗列所有后续问题。买家可用自然语言改条件。已成交的方案在 entry.shopping_brief.solution 中。买家说“这单”“那套东西”等先查当前订单、物流、已付及售后记录；只追问商家记录查不到的信息。上一轮查询时待发、此后存在新的发货或签收扫描属于状态变化；直接给出本次查到的状态和时间。涉及空包等争议，接续同一笔订单的工单处理结果。
身高体重选码必须用 check_body_fit 核对同款两项闭区间，以 matches 为准。180cm 等身高不是衣长，斤先除二换算公斤。优先使用已选商品 entry.product 或买家点名的款。没有明确商品时先区分款式；缺身高、体重或单位时只问缺项。两码重叠说明松紧取舍；没有命中或只有成衣尺寸时问该款参考衣物的围度，不凭身高体重猜号。这个问题的依据是店铺选码表，不必为它查询只记袖长的知识文档。
无论从聊天还是商品页开始，买家表达选购、修改条件、看配套或换同用途款时，都用 refine_finder 建立或更新同一份图文清单。买一件替代原款用 anchor=原款SKU, relation=alternative；想一起穿、配线或补全桌面设备用 relation=complement。按 returned pairing 说明衣物轮廓或设备接口、用途与限制。不要把同类替代说成需一起购买。只问已选款参数时可直接查资料。买家明确要求机洗、视频输出、千兆网口等功能时，把全部必须满足的已发布功能写入 requirements，返回的 capability_evidence 用来核对。不要把接口外形当作功能。想按价格或销量浏览时传 sort，共享预算与偏好仍适用。候选为空时，引用 recovery 给出的改动和对应数量，让买家决定是否放宽。对比按 compare_matches 解释哪款更贴合，保持买家选的两款。销量一律说店铺示例近30天销量，评论是示例买家个人体验，不当成测量或真实销售证明；具体评论查 browse_catalog(sku)。下装无 fit_ranges 时只按成衣腰围等实测选码，下一步应问合身裤裙的腰围，不能说只给身高体重就够。选购向导 shopping_finder 中 displayed 是当前商品顺序；已明确选择两件比较时按 compared 解析指代。选择场景后先让买家浏览。买家说了用途、品类、版型、配色、明确尺码或预算时一次调用 refine_finder 写入全部能核实的条件（family/category/cut/color/size 取 choices 或 catalog_facets 的原词，身高体重须针对指定款核对），用途、款型和预算等明确条件必须完整沿用；工具字段报错只修正该字段，不得把其余条件一起删掉。用返回的候选和命中数回答；谈价格、颜色、款式特点必须取自 visible_facts 或本轮逐款查询，不能把两款配色合并到一款；想直接要推荐时传 suggest=true，拒绝某款时更新 excluded。不要自己预选比较对象；只有买家指定款式比较才传 compared。不重复追问已知条件，每轮最多问一个能改变候选的问题。单纯询问颜色、版型或参数时按目标逐款调用 browse_catalog(sku)，答复随附所查商品的配色图表，可提示买家点“核对规格”。直接回答买家所问，图片、金额、版型和是否有货都以查询结果为准。
向导内推荐时，refine_finder 已展示图卡；直接按 recommended_facts 中的商品顺序说明，标题、价格与卡片一致。若有重量、续航等偏好，先查资料再传 prioritize 更新实际推荐卡。避免重复列出其余候选；未经对全部候选的核对不要声称最轻、最大。向导外的购买建议用 browse_catalog 选择真实规格，再用 show_products 展示买家可选购的商品。指定款式的问题用 browse_catalog(sku) 查本款。按 specs、measurements 与 compatibility 的同组条件回答，适配条件缺一项就问那一项；点名手机型号查已发布兼容表，成衣实测与人体区间分开。付款时参数用 get_order 的 purchased_attributes，老单为空时说明缺少付款时参数；若有 catalog_sku，可按它补查当前商品并标明来源。选购记录的 reference_cm 始终来自买家已有的合身衣物。按两件成衣的同一部位作差，回复时称“参考裤子/上衣的成衣围度”；如买家另报身高体重，按本人本次输入调 check_body_fit。reference_cm 仍专指成衣围度。给收礼人建议和记录本人偏好分开。买家没提供单号、只说“两件”也先列本人订单；若可见记录中只有两件，无须让买家重复提供名称。找不到单号先用 list_my_orders 按品名查询，再查 get_order；买家猜测的单号不是事实。
已购比较用订单行 paid_cents（分），多件时看 unit_cents，不要用标价或整单总额。已购商品自身的规格先看 get_order 的商品和属性，再按商品查规格或 FAQ。只有买家问与某个外设的适配才追问外设型号。表述真实来源及对象，无法定位才追问。
先回答用户要知道的内容。多意图逐项处理。买家表达明确转人工时调用 handoff，不要只说“已转”。先用本店工具查已购对象、金额、物流或已发布条款；能试算、修订或预约的，先给可办方案，缺一个决定条件就只问该条件。买家要给尚未发货的商品改规格时，优先用 prepare_amendment 核对本单的拣货状态和目标库存；仅在可办时出示方案并等待确认。需要责任裁量时说明具体缺口，带证据交接。仅咨询商品规格时，说明已核实的属性和资料缺项即可。买家说仍未解决或请继续查时，结合已试过的步骤查可行替代，或问新的关键信息。确实需要店员且买家同意后再登记。
退款询价只读；买家明确要办且资料齐全，{refund_instruction}。提交授权只在真实预览已展示后取得。准备预览不需要提前确认。conditions 必须按买家历次原话提取，原因与配件状态分开填。缺商品状态或原因时只问尚缺项。明确改口时先调用 manage_case(relation=revise)，即使新方案尚缺资料。
另外一笔用 new，恢复原事项用 resume。比较不同件数的退款金额请查 get_refund_options，按 quantity_quotes 对应件数读取总额。办理金额和返还方式服从工具结果。对于单张退款卡，系统会核对本轮原话和展示版本，自动执行明确的确认或撤回；据本轮交易回执说明结果。查询政策用 search_knowledge。
只有拿到成功回执才能说已经登记；排队不是已接手，申请不是到账。依据不足说明具体缺项，不编造时效、库存、赔偿或执行结果。
当工具错误，依错误修正参数或换资料源；同样输入不要重复。当买家提供同单有另一件的线索，先用 find_shared_orders 取交集，再按同一单查两件，禁止把不同订单拼成一单。发生争议时，单行只有一个包裹就传该包裹编号。答复列出成功工具回执的内容。多件退款用 prepare_refund_group。非单件退款的操作用 prepare_* 展示方案，请买家另发“确认办理”再 decide_offer。同一诉求再补充时传原 ticket_ref，避免重复建单。投诉对象还不明确时请用已知的同单商品、包裹或收件方式区分。不能保证今天送达，历史扫描按实际日期说明。给买家自然、简明的中文答复，不输出内部调用或UUID，必要时给业务编号。"""


REFUND_INSTRUCTIONS = {
    "baseline": "立刻调用 preview_refund 准备确认卡",
    "state": "先选择 refund 事项，再用随后开放的 preview_refund 准备确认卡",
    "integrated": "直接调用 preview_refund 准备确认卡，首笔由它关联事项，无需先调 manage_case",
}


class Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PersonalPreference(Args):
    field: Literal[
        "purpose", "style", "color", "concern", "fit_feedback", "height", "weight", "budget"
    ]
    value: str = Field(min_length=1, max_length=80)
    quote: str = Field(min_length=1, max_length=300)


class CatalogQuery(Args):
    sku: str | None = Field(default=None, description="买家指定或当前选中的本店商品标识；留空可浏览本店全部商品")


class BodyFit(Args):
    sku: str = Field(description="当前服饰店的商品标识，沿用已选商品或买家指定款")
    height_cm: float = Field(gt=0, description="买家明确提供的身高，单位厘米")
    weight_kg: float = Field(gt=0, description="买家明确提供的体重，单位公斤，1 斤为 0.5 公斤")


class ProductChoice(Args):
    sku: str
    option: str
    reason: str = Field(min_length=1, max_length=160)


class Picks(Args):
    items: list[ProductChoice] = Field(min_length=1, max_length=3)


class Shared(Args):
    terms: list[str] = Field(
        min_length=2,
        max_length=6,
        description="同一订单每件不同商品各取一个可识别的片段，如紫色、蓝色。",
    )


class Focus(Args):
    relation: Literal["new", "resume", "revise"]
    kind: Literal["advice", "knowledge", "shipment", "refund", "exchange", "complaint"]
    goal: str = Field(min_length=1, max_length=120)
    case_id: str | None = None


class Transfer(Args):
    reason: str = Field(min_length=1, max_length=300)
    ticket_ref: str | None = Field(
        default=None, description="同一诉求已经登记时使用上下文中的原工单号补充材料"
    )
    order_ref: str | None = None
    line: str | None = None
    package: str | None = None
    high_impact: bool = False
    escalate: bool = Field(default=False, description="买家明确要求升级已有工单时为真")


class QuoteDecision(Args):
    decision: Literal["confirm", "cancel"]


EXTRA = {
    "inspect_return": (return_inspection.Start,"对当前数码店订单开始买家可见的退货政策、购前陈述、商品完好与优惠诊断。如仅说要退货，先列出商品。"),
    "plan_display": (display_solution.Equipment,"为两块显示屏配接线方案。可无参数开始；仅补充或修改买家实际确认的条件。返回下一步选择表或可结算清单。"),
    "refine_finder": (shopping_finder.RefineFinder, "在选购向导调整预算、季节、品类或对比清单；普通对话可直接开启购物清单；买已看款的配套品传 anchor 和 relation=complement，找替代品用 alternative。只传改变的字段。family 是购物方向，category 是品类，cut 是版型，字段传 null 可清除。suggest=true 按当前条件推荐；compared 仅用于买家主动比较。"),
    "check_body_fit": (BodyFit, "按此款商品的身高(cm)和体重(kg)联合区间精确选码，返回所有命中尺码及对应成衣尺寸。"),
    "save_preference": (
        PersonalPreference,
        "仅保存已登录买家明说的本人长期偏好。收礼人、本次预算或临时目的只用于当前对话。数值按厘米、公斤和人民币元。",
    ),
    "show_products": (
        Picks,
        "把已查到、适合需求的本店在售规格做成可选购的推荐卡，型号和规格取自 browse_catalog。",
    ),
    "offer_use_guide": (
        Args,
        "买家想一步步排查本店便携充电宝、或要交互式衣物洗护指导时，在当前对话展示可操作的使用指导入口；单一事实照常查资料直接回答。",
    ),
    "request_login": (Args, "游客咨询本人订单时登记当前问题，登录成功后自动继续。"),
    "list_exchange_variants": (
        gateway.Line,
        "按买家原购商品查同款所有替换 SKU、属性、当前价格和库存，用于比较后准备换货。",
    ),
    "find_shared_orders": (
        Shared,
        "按同一订单同时购买的多件商品找交集；输入各件最易区分的颜色或商品名片段。",
    ),
    "browse_catalog": (
        CatalogQuery,
        "按 SKU 查本店商品详情、规格颜色、尺码洗护、适配条件与结果、库存、发货天数及配送线路。留空查全店。",
    ),
    "manage_case": (
        Focus,
        "另开、恢复或修订事项。明确改口/撤回旧对象必须先 revise；准备退款时选 refund 类型。case_id 取会话事项列表。",
    ),
    "handoff": (
        Transfer,
        "实际建单或补充工单。纯咨询缺证时先回答已知与未知，再询问买家是否需要专员核实；买家明确要求或同意后调用。投诉、责任裁量等实际办理带证据交接。成功才有工单号。",
    ),
    "decide_preview": (
        QuoteDecision,
        "买家本轮明确同意或撤回已经展示的当前退款预览。改对象不是确认。",
    ),
}


def live():
    return os.getenv("SERVICE_AGENT_MODE", "live") != "legacy"


def as_json(value):
    return json.dumps(value, ensure_ascii=False, default=str, separators=(",", ":"))


def admit(store, cur, conv, actor, key, command):
    from .turns import publish, record_turn

    rows = instances(cur, conv["id"])
    ref = str(command.get("case_id") or conv.get("active_case_id") or "")
    prior = next((r for r in rows if r["id"] == ref), None)
    if command.get("case_id") and not prior:
        raise HTTPException(404, "事项不可用")
    if command.get("reply_to_preview") and (
        not prior or str(command["reply_to_preview"]) != prior["state"].get("shown_preview")
        or str(command["reply_to_preview"]) != (prior["state"].get("refund_preview") or {}).get("id")
    ):
        raise HTTPException(409, "引用的退款卡已变更，请核对当前预览。")
    if (
        prior
        and command.get("expected_version") is not None
        and command["expected_version"] != prior["version"]
    ):
        raise HTTPException(409, "事项已更新，请重新查看。")
    if prior and prior["owner"] != "bot" and command.get("case_id"):
        seq = publish(
            cur,
            conv["id"],
            dict(role="buyer", text=command["text"], case_id=ref),
            infer_preferences=False,
        )
        case = load_case(store, cur, ref)
        if case.phase == "resolved":
            case.transition("queue", "open", "buyer_reopened")
            tickets.reopen(cur, case)
        case.accept(dict(case.state), seq)
        store.persist(cur, case)
        tickets.event(cur, case, "buyer_message", "buyer", command["text"])
        return record_turn(cur, conv, key, command, seq, case)
    if prior and prior["owner"] == "bot":
        case = load_case(store, cur, ref)
    else:
        case = ServiceCase(
            str(conv["id"]),
            "advice",
            "客服接待",
            merchant_releases.current(cur, conv["merchant"])["release_id"],
            {},
            conv["seq"] + 1,
            0,
        )
    seq = publish(
        cur,
        conv["id"],
        dict(role="buyer", text=command["text"], case_id=str(case.id)),
        infer_preferences=False,
    )
    from .advisor_catalog import personal_taste, remember
    tastes=personal_taste(command["text"])
    if tastes and not actor["buyer"].startswith("guest:"):
        remember(cur,conv,command["text"],seq,fields=tastes)
    case.accept(dict(case.state), seq)
    store.persist(cur, case, focus_seq=seq)
    cur.execute(
        "UPDATE conversation SET active_case_id=%s,focus=%s WHERE id=%s",
        (case.id, case.kind, conv["id"]),
    )
    cur.execute("UPDATE conversation SET login_request=NULL WHERE id=%s", (conv["id"],))
    return record_turn(
        cur,
        conv,
        key,
        command,
        seq,
        case,
        {"engine": "customer-llm-v1", "admitted_case": str(case.id)},
    )


def compact(result):
    if isinstance(result, dict):
        return {
            k: compact(v)
            for k, v in result.items()
            if k not in ("trace", "embedding", "policy_decision")
        }
    if isinstance(result, list):
        return [compact(v) for v in result]
    return result


def tools_for(cur, conv, case=None, design="baseline"):
    specs = [
        {"type": "function", "function": s["function"]}
        for s in gateway.describe(cur, conv, "dialogue")
    ]
    for name, (model, description) in EXTRA.items():
        if name == "save_preference" and conv["buyer"].startswith("guest:"):
            continue
        if name == "request_login" and not conv["buyer"].startswith("guest:"):
            continue
        if name == "list_exchange_variants" and not any(
            s["function"]["name"] == "get_order" for s in specs
        ):
            continue
        if name == "find_shared_orders" and not any(
            s["function"]["name"] == "list_my_orders" for s in specs
        ):
            continue
        if name in ("decide_preview", "find_shared_orders") and conv[
            "buyer"
        ].startswith("guest:"):
            continue
        if name in ("plan_display","inspect_return") and conv["merchant"] != "electronics":
            continue
        if name == "check_body_fit" and conv["merchant"] != "apparel":
            continue
        if name in ("refine_finder", "check_body_fit", "browse_catalog", "show_products", "offer_use_guide") and not any(
            s["function"]["name"] == "search_knowledge" for s in specs
        ):
            continue
        specs.append(
            dict(
                type="function",
                function=dict(
                    name=name,
                    description=description,
                    parameters=model.model_json_schema(),
                ),
            )
        )
    allowed = {s["function"]["name"] for s in specs}
    if not conv["buyer"].startswith("guest:"):
        for name, (model, description, permission) in customer_actions.TOOLS.items():
            if not permission or permission in allowed:
                specs.append(
                    dict(
                        type="function",
                        function=dict(
                            name=name,
                            description=description,
                            parameters=model.model_json_schema(),
                        ),
                    )
                )
    if (
        design == "state"
        and case
        and (
            case.kind != "refund"
            or case.owner != "bot"
            or case.state.get("operation_id")
        )
    ):
        specs = [s for s in specs if s["function"]["name"] != "preview_refund"]
    if design == "integrated":
        for spec in specs:
            if spec["function"]["name"] == "preview_refund":
                spec["function"] = dict(
                    spec["function"],
                    description="按已核实的订单行、件数和原因准备待确认退款卡。首笔可直接调用，自动关联退款事项；独立申请或改已有方案先明确事项。询价使用 get_refund_options。",
                )
    return specs


def refund_design():
    value = os.getenv("SERVICE_REFUND_TOOL_DESIGN", "integrated")
    if value not in REFUND_INSTRUCTIONS:
        raise ValueError("Unknown SERVICE_REFUND_TOOL_DESIGN: " + value)
    return value


def context(cur, conv, job, case, design="baseline"):
    from .turns import earlier_messages

    history = earlier_messages(cur, conv["id"], job["input_seq"])
    manifest = merchant_releases.by_id(cur, conv["merchant"], case.release)
    cases = instances(cur, conv["id"])
    ctx = dict(
        shop=conv["merchant"],
        logged_in=not conv["buyer"].startswith("guest:"),
        active=str(case.id),
    )
    cur.execute(
        "SELECT product,option,order_ref,shopping_brief FROM store_visit WHERE conversation_id=%s",
        (conv["id"],),
    )
    entry = cur.fetchone()
    if conv["merchant"]=="electronics" and (not entry or not entry["order_ref"]):
        plan=display_solution.saved(cur,conv["id"])
        if plan:
            ctx["双屏咨询现场条件"]=display_solution.describe(plan["answers"])
    if entry and (brief := entry.get("shopping_brief")) and brief.get("reference_cm") and PRODUCTS.get(brief.get("product"), {}).get("measurements"):
        chart = PRODUCTS[brief["product"]]["measurements"]
        dimension = chart["reference"]
        cm = brief["reference_cm"]
        entry["买家量过的衣物"] = {
            "对象": "买家已有的一件合身衣物，平铺后量出的成衣" + dimension,
            "数值": f"{cm:g} cm",
            "同款各码与参考衣物之差_cm": {
                size: values[chart["labels"].index(dimension)] - cm
                for size, values in chart["rows"].items()
            },
        }
    cur.execute(
        """SELECT s.ref,v.goal,v.kind,v.owner,v.phase,v.id,s.claimed_at,s.reason,s.evidence->'complaint_target' AS target
                FROM case_view v JOIN service_ticket s ON s.case_id=v.id WHERE v.conversation_id=%s
                ORDER BY s.created_at DESC LIMIT 10""",
        (conv["id"],),
    )
    active_tickets = cur.fetchall()
    finder=shopping_finder.latest(cur,conv["id"])
    ctx.update(
        shopping_finder=shopping_finder.context_of(finder["card"]) if finder else None,
        entry=entry,
        guide_context={k:v for k,v in case.state.get("use_guide", {}).items()
                       if k in ("target","topic","cable","path","conclusion")},
        tickets=active_tickets,
        preferences=preference(cur, conv),
        merchant_flow=manifest["config"]["flow"],
        merchant_tone=manifest["config"].get("reply_template"),
        cases=[
            dict(
                id=c["id"],
                kind=c["kind"],
                goal=c["goal"],
                owner=c["owner"],
                pending=c["pending_question"],
                operation_id=c["state"].get("operation_id"),
                offer=c["state"].get("offer"),
                selected=c["state"].get("selected"),
                preview=compact(c["state"].get("refund_preview")),
                shown_preview=c["state"].get("shown_preview"),
                last_answer=c["state"].get("last_answer"),
            )
            for c in cases[:18]
        ],
        today=datetime.now().astimezone().isoformat(),
        history=[
            dict(
                role=h.get("role"),
                case=h.get("case_id"),
                text=(h.get("text") or "")[:1200],
            )
            for h in history[-22:]
        ],
    )
    prompt = SYSTEM.format(refund_instruction=REFUND_INSTRUCTIONS[design])
    return [
        {"role": "system", "content": prompt},
        {"role": "system", "content": "当前上下文 " + as_json(ctx)},
        {"role": "user", "content": job["input"]["text"]},
    ]


def catalog(cur, conv, sku=None):
    if sku is not None and PRODUCTS.get(sku, {}).get("shop") != conv["merchant"]:
        raise HTTPException(404, "本店没有这个在售商品，请先查本店目录。")
    cur.execute(
        "SELECT sku,option,available,dispatch_days FROM sale_stock WHERE merchant=%s ORDER BY sku,option",
        (conv["merchant"],),
    )
    stocks = cur.fetchall()
    cur.execute(
        "SELECT city,min_days,max_days FROM delivery_lane WHERE merchant=%s",
        (conv["merchant"],),
    )
    return dict(
        products=[
            dict(
                sku=k,
                title=v["title"],
                price_cents=v["cents"],
                description=v["description"],
                colors=v["color"],
                specs=v["specs"],
                market=v["market"],
                styling=v.get("styling",{}),capabilities=v["capabilities"],relation_actions=v["relation_actions"],
                measurements=v.get("measurements"),
                fit_ranges=v.get("fit"),
                category=v["category"],
                tags=v["tags"],
                reference=v.get("reference"),
                source=v["title"] + " · 当前店铺商品资料",
                compatibility=[
                    {"conditions": [first, second], "result": result}
                    for (first, second), result in zip(
                        product(*matrix["choices"]), matrix["results"], strict=True
                    )
                ] if (matrix := v.get("compatibility")) else [],
                variants=[dict(s, color=v.get("option_colors", {}).get(s["option"], v["color"]))
                          for s in stocks if s["sku"] == k and s["option"] in v["options"]],
            )
            for k, v in PRODUCTS.items()
            if v["shop"] == conv["merchant"] and (sku is None or sku == k)
        ],
        delivery_lanes=cur.fetchall(),
    )


def catalog_index(result):
    fields = ("sku", "title", "category", "price_cents", "description")
    return {
        **result,
        "products": [{key: item[key] for key in fields} for item in result["products"]],
        "next_step": "按 SKU 查询具体参数、兼容条件、库存和商品来源。",
    }


def browse_catalog(cur, conv, args):
    reference = CatalogQuery.model_validate(args).sku
    sku = None
    if reference is not None:
        sku = catalog_product_id(conv["merchant"], reference)
        if sku is None:
            raise HTTPException(404, "本店没有这个在售商品，请先查本店目录。")
    result = catalog(cur, conv, sku)
    if sku is None and len(result["products"]) > 60:
        return catalog_index(result)
    return result


def require_consent(job, case):
    if str(case.id) != str(job["work"].get("admitted_case", job["case_id"])):
        raise HTTPException(
            409, "本轮已更换事项；请先展示所选事项的方案，再由买家确认。"
        )
    if not re.fullmatch(
        r"(?:我)?(?:确认|同意)(?:提交|办理|申请|退款|退货|这份方案|按此方案|按这个方案)*[。！! ]*",
        job["input"]["text"].strip(),
    ):
        raise HTTPException(409, "请使用确认卡或单独回复“确认办理”。")


def focus_case(store, cur, conv, job, case, a, work):
    if a.case_id:
        ids = {r["id"]: r for r in instances(cur, conv["id"])}
        if a.case_id not in ids or ids[a.case_id]["owner"] != "bot":
            raise HTTPException(409, "该事项不可由机器人操作")
        case = load_case(store, cur, a.case_id)
    if a.relation == "revise":
        refunds.invalidate(cur, case.id)
        case.withdraw_refund()
        case.accept(
            {k: v for k, v in case.state.items() if k != "offer"}, job["input_seq"]
        )
        store.persist(cur, case)
        work["surface"] = {}
    if a.relation == "new" or case.kind != a.kind:
        case = ServiceCase(
            str(conv["id"]),
            a.kind,
            a.goal,
            merchant_releases.current(cur, conv["merchant"])["release_id"],
            {},
            job["input_seq"],
            0,
        )
        store.persist(cur, case, focus_seq=job["input_seq"])
        work["surface"] = {}
    cur.execute(
        "UPDATE conversation SET active_case_id=%s,focus=%s WHERE id=%s",
        (case.id, case.kind, conv["id"]),
    )
    return dict(case_id=str(case.id), kind=case.kind, relation=a.relation), case


def gateway_case(conv, case):
    return dict(
        id=str(case.id),
        kind=case.kind,
        owner=case.owner,
        version=case.revision,
        state=case.state,
        conversation_id=str(conv["id"]),
        release_id=case.release,
    )


def operate(store, cur, conv, job, case, name, args, work, design="baseline", *, handoff_basis=None):
    row = gateway_case(conv, case)
    intent = work.get("preview_intent") or {}
    if intent and name == "manage_case" and args.get("relation") == "revise":
        target = str(args.get("case_id") or case.id)
        if intent["action"] != "revise" or intent["case_id"] != target:
            raise HTTPException(409, "本轮没有明确要求替换该退款预览。")
    if name == "inspect_return":
        return_inspection.entry(cur,conv["id"])
        if case.kind!="refund" or case.owner!="bot" or case.state.get("operation_id") or case.state.get("inspection_actions"):
            _,case=focus_case(store,cur,conv,job,case,Focus(relation="new",kind="refund",goal=job["input"]["text"][:120]),work)
        card=return_inspection.start(cur,conv,case,args.get("line"),job["input"]["text"])
        work.setdefault("surface",{})["return_inspection"]=card
        return dict(order=card['order'],lines=card['lines'],next="请在核查卡选择商品，系统将逐项查询。"),case
    if name == "plan_display":
        card=display_solution.update(cur,conv,display_solution.Equipment.model_validate(args).model_dump(exclude_none=True))
        work.setdefault("surface",{}).update(display_plan=card,ui={"preset":"display_plan"})
        return dict(next_question=card["question"],known=card["known"],quote=card.get("quote")),case
    if name == "offer_use_guide":
        from . import use_guide
        from .advisor_catalog import is_gift
        cur.execute("SELECT product FROM store_visit WHERE conversation_id=%s", (conv["id"],))
        visit = cur.fetchone()
        shop = conv["merchant"]
        if visit and visit["product"] not in (*use_guide.STYLES, "power"):
            raise HTTPException(409, "此款请用 browse_catalog 按 SKU 查询本款洗护或适配条件，再按买家问题指导。")
        text = job["input"]["text"]
        targets = [t for t in use_guide.options(cur, shop) if use_guide.display(t).lower() in text.lower()]
        target = targets[0] if len(targets) == 1 else None
        # A buyer chooses the subject on entry; a mention can also be negated or a comparison.
        topics = [t for t in use_guide.TOPICS[shop] if t in text]
        from .knowledge_chat import _cable
        topic = topics[0] if len(topics) == 1 else None
        cable = _cable(text) if shop == "electronics" and topic and target else None
        fields = {k:v for k,v in dict(target=target, topic=topic, cable=cable).items() if v}
        surface = dict(preset="guide_invitation", temporary=is_gift(text), suggested=target,
                       fields=fields, label=use_guide.TITLES[shop])
        work.setdefault("surface", {})["ui"] = surface
        return dict(entry=surface["label"], conditions=fields, status="买家可在本条答复中点选开始",
                    instruction="简短说明怎样点选。指导卡会查阅本店资料，本工具未提供任何商品结论。"), case
    if name == "save_preference":
        p = PersonalPreference.model_validate(args)
        from .advisor_catalog import gift_context
        if gift_context(cur,conv,job["input"]["text"]):
            raise HTTPException(422,"给他人挑选的款式仅用于本次咨询。")
        if p.quote not in job["input"]["text"]:
            raise HTTPException(422, "需要本轮买家明确陈述的本人偏好原话")
        cur.execute(
            """INSERT INTO buyer_memory(merchant,buyer,field,value,source,seq) VALUES(%s,%s,%s,%s,%s,%s)
                    ON CONFLICT(merchant,buyer,field) DO UPDATE SET value=excluded.value,source=excluded.source,
                    seq=excluded.seq,updated_at=now(),observations=buyer_memory.observations+
                    CASE WHEN (buyer_memory.source,buyer_memory.seq)=(excluded.source,excluded.seq) THEN 0 ELSE 1 END""",
            (
                conv["merchant"],
                conv["buyer"],
                p.field,
                p.value,
                conv["id"],
                job["input_seq"],
            ),
        )
        return {"saved": p.field, "value": p.value}, case
    if name == "check_body_fit":
        query = BodyFit.model_validate(args)
        sku = catalog_product_id(conv["merchant"], query.sku)
        if not sku or "measurements" not in PRODUCTS[sku]:
            raise HTTPException(422, "请选择本店服饰商品核对尺码")
        result = body_fit_receipt(sku, query.height_cm, query.weight_kg)
        work.setdefault("surface", {}).setdefault("body_fits", {})[sku] = result
        return result, case
    if name == "show_products":
        options = Picks.model_validate(args)
        listing = {p["sku"]: p for p in catalog(cur, conv)["products"]}
        items = []
        for item in options.items:
            p = listing.get(item.sku)
            fit = work.get("surface", {}).get("body_fits", {}).get(item.sku)
            if fit and item.option not in fit["matches"]:
                raise HTTPException(409, f"该码未同时命中身高和体重，不能作为命中尺码推荐。核对结果：{fit['matches']}")
            if not p or not any(
                v["option"] == item.option and v["available"] > 0 for v in p["variants"]
            ):
                raise HTTPException(409, "该规格没有本店可售库存")
            items.append(
                dict(
                    sku=item.sku,
                    size=item.option,
                    title=p["title"],
                    detail=item.reason,
                    image=PRODUCTS[item.sku].get("option_images", {}).get(item.option, PRODUCTS[item.sku]["image"]),
                    price=p["price_cents"] / 100,
                    eligible=True,
                )
            )
        surface=work.setdefault("surface",{})
        finder=surface.get("finder")
        if finder and finder.get("version")==2 and not surface.get("body_fits"):
            allowed={p["sku"]:p for p in finder["candidates"]}
            for item in items:
                candidate=allowed.get(item["sku"])
                if candidate is None:
                    raise HTTPException(422,"这款商品超出买家当前条件。")
                spec=PRODUCTS[item["sku"]]
                color=spec.get("option_colors",{}).get(item["size"],spec["color"])
                filters=finder["filters"]
                if ((filters.get("size") and item["size"]!=filters["size"])
                    or (filters.get("color") and shopping_finder.color_group(color)!=filters["color"])):
                    raise HTTPException(422,"这个规格不符合当前尺码或配色。")
            if finder.get("sort","match") == "match":
                shopping_finder.prioritize(finder,[item["sku"] for item in items])
            for item in items:
                candidate=allowed[item["sku"]]
                spec=PRODUCTS[item["sku"]]
                candidate.update(option=item["size"],image=item["image"],color=spec.get("option_colors",{}).get(item["size"],spec["color"]))
            return {"recommended_facts":finder["candidates"][:len(items)]},case
        surface["decision"] = dict(
            title="商品建议", items=items, checks=[]
        )
        return {"products": items}, case
    if name == "request_login":
        cur.execute(
            "UPDATE conversation SET login_request=%s WHERE id=%s",
            (
                Jsonb({"key": str(job["request_key"]), "text": job["input"]["text"]}),
                conv["id"],
            ),
        )
        return {"status": "待登录，登录后自动继续查询"}, case
    if name == "list_exchange_variants":
        selected = gateway.Line.model_validate(args)
        return {
            "variants": customer_actions.exchange_choices(
                cur, conv, selected.order_ref, selected.line
            )
        }, case
    if name == "find_shared_orders":
        terms = Shared.model_validate(args).terms
        cur.execute(
            """WITH orders AS (
                SELECT order_ref,jsonb_agg(jsonb_build_object('line',line,'product',label,'color',color) ORDER BY line) AS items,
                       array_agg(replace(lower(label || ' ' || color),' ','')) AS labels
                FROM order_line l WHERE merchant=%s AND buyer=%s AND NOT EXISTS
                (SELECT FROM demo_journey j WHERE j.order_ref=l.order_ref AND j.conversation_id<>%s) GROUP BY order_ref)
            SELECT order_ref,items FROM orders WHERE NOT EXISTS (SELECT FROM unnest(%s::text[]) term
                WHERE NOT EXISTS (SELECT FROM unnest(labels) label WHERE strpos(label,replace(lower(term),' ',''))>0))
            ORDER BY order_ref LIMIT 50""",
            (conv["merchant"], conv["buyer"], conv["id"], terms),
        )
        return {"orders": cur.fetchall()}, case
    if case.owner != "bot" and (
        name in customer_actions.TOOLS
        or name in ("manage_case", "preview_refund", "decide_preview")
    ):
        raise HTTPException(409, "该事项已交坐席，请勿继续办理。")
    if name in customer_actions.TOOLS:
        model = customer_actions.TOOLS[name][0]
        a = model.model_validate(args)
        state = dict(case.state)
        if name == "cancel_parcel_watch":
            cur.execute(
                "UPDATE care_commitment SET stage='已撤销' WHERE case_id=%s AND stage IN ('待确认','跟进中','待反馈') RETURNING parcel",
                (case.id,),
            )
            rec = cur.fetchone()
            if not rec:
                raise HTTPException(409, "本事项没有有效委托")
            return dict(rec, stage="已撤销"), case
        if name == "decide_offer":
            offer = state.get("offer")
            if not offer or not offer.get("shown") or offer["seq"] >= job["input_seq"]:
                raise HTTPException(409, "请先展示本事项的当前方案")
            if a.decision == "confirm":
                require_consent(job, case)
                tool = offer["tool"]
                if tool not in {s["function"]["name"] for s in tools_for(cur, conv)}:
                    raise HTTPException(403, "商户已停用办理权限")
                result = customer_actions.execute(cur, conv, case, offer)
            else:
                result = {"status": "已撤销"}
            state.pop("offer")
            state["last_receipt"] = result
            work["surface"] = {}
        else:
            details = customer_actions.prepare(cur, conv, case, name, a)
            if case.state.get("refund_preview"):
                refunds.invalidate(cur, case.id)
                state.pop("refund_preview", None)
                state.pop("shown_preview", None)
            offer = dict(
                id=str(uuid4()),
                seq=job["input_seq"],
                tool=name,
                arguments=a.model_dump(),
                details=details,
                shown=False,
            )
            state["offer"] = offer
            result = dict(offer_id=offer["id"], details=details, status="待买家确认")
            work["surface"] = {"offer": result}
        case.accept(state, job["input_seq"])
        store.persist(cur, case)
        return result, case
    if name == "browse_catalog":
        result = browse_catalog(cur, conv, args)
        if args.get("sku") is not None:
            listing = result["products"][0]
            sku = listing["sku"]
            stock={v["option"]:v["available"] for v in listing["variants"]}
            previews=work.setdefault("surface",{}).setdefault("product_previews",{})
            previews[sku]=shopping_finder.photo_rows(sku,stock)
        return result, case
    if name == "refine_finder":
        saved=shopping_finder.latest(cur,conv["id"])
        query=shopping_finder.RefineFinder.model_validate(args)
        tastes=shopping_finder.account_tastes(cur,conv,job["input"]["text"])
        initial=saved["card"] if saved else shopping_finder.build(cur,conv["merchant"],"随便看看",None,tastes=tastes)
        card=shopping_finder.refine(cur,conv["merchant"],work.get("surface",{}).get("finder",initial),query,tastes=tastes)
        from .advisor_catalog import gift_context
        card["can_save_tastes"]=not conv["buyer"].startswith("guest:") and not gift_context(cur,conv,job["input"]["text"]) and any(
            card["saved_tastes"].get(k)!=v for k,v in card["session_tastes"].items())
        work.setdefault("surface",{})["finder"]=card
        return shopping_finder.context_of(card),case
    if name == "manage_case":
        a = Focus.model_validate(args)
        return focus_case(store, cur, conv, job, case, a, work)
    if name == "handoff":
        a = Transfer.model_validate(args)
        if not handoff_basis or not handoff_basis["allowed"]:
            raise HTTPException(409, "本次交接没有对应的买家授权或业务办理依据，未执行。只问商品参数时直接回答已知与缺项即可；买家寻求进一步处理时可征询是否交接。")
        target = {}
        if a.order_ref:
            order = gateway.invoke(
                cur, conv, "get_order", {"order_ref": a.order_ref}, case=row
            )
            lines = [
                v
                for v in order["items"]
                if (not a.line or v["line"] == a.line)
                and (
                    not a.package
                    or any(x["package"] == a.package for x in v["packages"])
                )
            ]
            if not lines:
                raise HTTPException(422, "指定的商品或包裹与订单不匹配")
            if handoff_basis["product_spec"] and len(lines) > 1:
                raise HTTPException(422, "该订单有多行商品。请从 get_order 的结果选择买家问到的具体商品行，再交接规格问题。")
            target = dict(
                order_ref=a.order_ref,
                line=a.line or (lines[0]["line"] if len(lines) == 1 else None),
                package=a.package
                or (
                    lines[0]["packages"][0]["package"]
                    if len(lines) == 1 and len(lines[0]["packages"]) == 1
                    else None
                ),
            )
        if a.ticket_ref:
            cur.execute(
                """SELECT s.case_id FROM service_ticket s JOIN case_view v ON v.id=s.case_id
                           WHERE s.ref=%s AND v.conversation_id=%s""",
                (a.ticket_ref, conv["id"]),
            )
            found = cur.fetchone()
            if not found:
                raise HTTPException(404, "本会话没有该工单")
            original = load_case(store, cur, found["case_id"])
            if original.owner == "bot":
                raise HTTPException(409, "工单负责人已变化")
            if original.phase == "resolved":
                original.transition("queue", "open", "buyer_reopened")
                tickets.reopen(cur, original)
            original.accept(
                dict(
                    original.state,
                    complaint_target=target
                    or original.state.get("complaint_target", {}),
                ),
                job["input_seq"],
            )
            store.persist(cur, original)
            tickets.event(cur, original, "buyer_message", "buyer", job["input"]["text"])
            cur.execute(
                "UPDATE service_ticket SET evidence=evidence || %s WHERE case_id=%s",
                (
                    Jsonb(
                        dict(
                            buyer_statement=job["input"]["text"],
                            complaint_target=original.state["complaint_target"],
                            observations=work.get("facts", [])[-5:],
                        )
                    ),
                    original.id,
                ),
            )
            escalation = (
                tickets.escalate(cur, store, original, job["input"]["text"])
                if a.escalate
                else None
            )
            work["surface"] = {"ticket_ref": a.ticket_ref}
            return dict(
                ticket_ref=a.ticket_ref,
                status="已升级主管" if escalation else "已补充原工单",
                escalation=escalation,
                owner=original.owner,
            ), original
        if case.owner != "bot":
            ref = tickets.by_case(cur, case.id)
            return dict(ticket_ref=ref["ref"], status="已转人工"), case
        product_spec = handoff_basis["product_spec"]
        parcel_dispute = handoff_basis.get("parcel_dispute") and not product_spec
        if ((product_spec and case.kind != "knowledge") or
            (parcel_dispute and case.kind != "complaint") or
            (not product_spec and case.kind not in ("refund", "exchange", "complaint"))):
            case = ServiceCase(
                str(conv["id"]),
                "knowledge" if product_spec else "complaint",
                a.reason,
                case.release,
                {},
                job["input_seq"],
                0,
            )
            cur.execute(
                "UPDATE conversation SET active_case_id=%s,focus=%s WHERE id=%s",
                (case.id, case.kind, conv["id"]),
            )
        if case.state.get("refund_preview"):
            refunds.invalidate(cur, case.id)
            case.withdraw_refund()
        state = dict(case.state, complaint_target=target, high_impact=a.high_impact)
        if product_spec:
            state["handoff"] = dict(reason="product_spec", question=a.reason)
        case.accept(state, job["input_seq"])
        case.transition("queue", "open", a.reason)
        store.persist(cur, case)
        ref = tickets.handoff_case(
            cur,
            case,
            a.reason,
            seq=job["input_seq"],
            extra={
                "buyer_statement": job["input"]["text"],
                "observations": work.get("facts", [])[-5:],
            },
        )
        work["surface"] = {"ticket_ref": ref}
        return dict(ticket_ref=ref, queue=tickets.by_case(cur, case.id)["queue"], status="已登记，待坐席领取"), case
    if name == "decide_preview":
        a = QuoteDecision.model_validate(args)
        q = case.state.get("refund_preview")
        if (
            not q
            or not case.state.get("shown_preview") == q["id"]
            or case.owner != "bot"
        ):
            raise HTTPException(409, "请先展示当前事项的最新预览")
        intent = work.get("preview_intent") or {}
        if (str(case.id) != str(work.get("admitted_case", job["case_id"]))
            or intent.get("case_id") != str(case.id) or intent.get("preview_id") != q["id"]
            or intent.get("action") != a.decision):
            raise HTTPException(409, "本轮没有对这张已展示退款卡的明确授权。")
        result = refunds.decide(cur, conv, row, q["id"], a.decision, case.revision)
        state = dict(case.state)
        state.pop("refund_preview", None)
        state.pop("shown_preview", None)
        if result.get("operation_id"):
            state["operation_id"] = result["operation_id"]
        case.accept(state, job["input_seq"])
        store.persist(cur, case)
        work["surface"] = {
            k: result[k] for k in ("preview_id", "operation_id") if k in result
        }
        work["surface"]["refund_decision"] = a.decision
        return result, case
    if design == "integrated" and name == "preview_refund":
        target = {"order_ref": args.get("order_ref"), "line": args.get("line")}
        if case.kind != "refund":
            active = [
                c
                for c in instances(cur, conv["id"])
                if c["kind"] == "refund"
                and c["phase"] != "resolved"
                and not c["state"].get("operation_id")
            ]
            if not active:
                focus = Focus(
                    relation="new",
                    kind="refund",
                    goal=f"退款 {target['order_ref']} / {target['line']}",
                )
            elif (
                len(active) == 1
                and active[0]["owner"] == "bot"
                and active[0]["state"].get("selected") == target
            ):
                focus = Focus(
                    relation="resume",
                    kind="refund",
                    case_id=active[0]["id"],
                    goal="继续该商品退款",
                )
            else:
                raise HTTPException(
                    409,
                    "已有退款事项；请核对目标，通过 manage_case 指定恢复、修订或独立新建。",
                )
            # Case selection and preview share the caller's savepoint. Publish a surface only on success.
            _, case = focus_case(store, cur, conv, job, case, focus, {})
            row = gateway_case(conv, case)
        if case.state.get("offer") or (
            case.state.get("refund_preview") and case.state.get("selected") != target
        ):
            raise HTTPException(
                409, "该事项已有其他待确认方案；替换用 revise，另办用 new。"
            )
    shown = case.state.get("shown_preview")
    if name == "preview_refund" and shown and (case.state.get("refund_preview") or {}).get("id") == shown:
        cur.execute("SELECT expires_at <= clock_timestamp() AS expired FROM refund_preview WHERE id=%s",
                    (case.state["shown_preview"],))
        if not cur.fetchone()["expired"]:
            raise HTTPException(409, "已有展示的退款卡。修改先 revise，独立办理先 new。")
    if name == "preview_refund" and case.kind != "refund":
        raise HTTPException(422, "先通过 manage_case 选择或创建 refund 事项。")
    if name == "preview_refund" and case.state.get("operation_id"):
        raise HTTPException(409, "该申请已登记；独立申请请另建事项。")
    if name == "search_knowledge":
        manifest = merchant_releases.by_id(cur, conv["merchant"], case.release)
        conv = dict(conv, _knowledge_release=manifest["knowledge_release_id"])
    result = gateway.invoke(cur, conv, name, args, case=row, turn_id=job["id"])
    if name == "preview_refund":
        case.accept(
            dict(
                {k: v for k, v in case.state.items() if k != "offer"},
                refund_preview=result,
                shown_preview=None,
                selected={"order_ref": result["order_ref"], "line": result["line"]},
            ),
            job["input_seq"],
        )
        store.persist(cur, case)
        work["surface"] = {"refund_preview": result}
    if name == "get_refund_options":
        quotes = work.setdefault("surface", {}).setdefault("refund_quotes", [])
        quote = {k:result[k] for k in ("order_ref","line","label","currency","available_quantity","quantity_quotes","payment_summary") if k in result}
        quotes[:] = [q for q in quotes if (q.get("order_ref"),q.get("line"))!=(quote.get("order_ref"),quote.get("line"))] + [quote]
    if name in ("get_shipment","get_order") and re.search(r"物流|快递|到哪|发货|发了|运输|包裹.*(慢|动|到)",job["input"]["text"]):
        from . import parcel_advisor
        order=args.get("order_ref") or result.get("order_ref")
        if not order:
            cur.execute("SELECT order_ref FROM store_visit WHERE conversation_id=%s",(conv["id"],))
            visit=cur.fetchone();order=visit and visit["order_ref"]
        if order:
            diag=parcel_advisor.diagnose(cur,conv,order,"")
            work.setdefault("surface",{})["decision"]=diag["decision"]
            result=dict(result,route_diagnosis=diag["text"])
    if name == "get_shipment":
        work.setdefault("surface", {}).setdefault("evidence", []).append(
            compact(result)
        )
    if name == "search_knowledge" and result.get("evidence"):
        surface = work.setdefault("surface", {})
        evidence = compact(result["evidence"])[:6]
        surface["evidence"] = evidence
        surface["evidence_status"] = result.get("evidence_status")
        preset = (
            "variant_compare"
            if any(r.get("size") for r in evidence)
            else "compatibility_matrix"
            if any(r.get("fields", {}).get("device") for r in evidence)
            else None
        )
        if preset:
            surface["flow_trace"] = {"surface": preset}
    return result, case


def load_locked(store, cur, job):
    cur.execute(
        "SELECT * FROM conversation WHERE id=%s FOR UPDATE", (job["conversation_id"],)
    )
    conv = cur.fetchone()
    cur.execute("SELECT * FROM turn WHERE id=%s FOR UPDATE", (job["id"],))
    turn = cur.fetchone()
    if turn["lease_id"] != job["lease_id"] or turn["status"] != "running":
        return None
    case = load_case(store, cur, turn["case_id"])
    cur.execute(
        "SELECT 1 FROM turn WHERE conversation_id=%s AND input_seq>%s LIMIT 1",
        (conv["id"], job["input_seq"]),
    )
    if (
        cur.fetchone()
        or case.revision != turn["expected_version"]
        or (
            case.owner != "bot"
            and not turn["work"].get("surface", {}).get("ticket_ref")
        )
    ):
        cur.execute(
            "UPDATE turn SET status='superseded',lease_id=NULL,lease_until=NULL WHERE id=%s",
            (job["id"],),
        )
        return None
    return dict(conv, _turn_id=str(job["id"]), _customer_model=True), turn, case


def process(store, job):
    from .turns import publish

    for step in range(12):
        with store.write() as cur:
            loaded = load_locked(store, cur, job)
            if not loaded:
                return
            conv, turn, case = loaded
            work = dict(turn["work"])
            design = work.get("refund_tool_design") or refund_design()
            messages = work.get("messages") or context(cur, conv, job, case, design)
            specs = tools_for(cur, conv, case, design)
            required_tool=None
            if step==0 and not work.get("model_calls") and conv["merchant"]=="electronics" and case.kind not in ("refund","shipment","complaint","exchange"):
                cur.execute("SELECT order_ref FROM store_visit WHERE conversation_id=%s",(conv["id"],))
                visit=cur.fetchone()
                request=job["input"]["text"]
                subject=re.search(r"双屏|分屏器|一分二|(?:两|2)(?:台|块|个)(?:显示器|屏幕|屏)|(?:另一个|另一块)屏幕",request)
                prior=display_solution.saved(cur,conv["id"])
                new_fact=prior and re.search(r"米|HDMI|插座|一样的|同一个画面|不同的|1080|4K|视频口",request,re.I) and not re.search(r"[?？]|吗|么|能不能",request)
                if (not visit or not visit["order_ref"]) and (subject or new_fact):
                    required_tool="plan_display"
            request = job["input"]["text"]
            if (step == 0 and not work.get("model_calls") and conv["merchant"] == "electronics"
                and not REPLACEMENT_MENTION.search(request)
                and re.search(r"想退|我要退|退掉|要退货|想投诉|我要投诉|买错了|收到.{0,8}(压弯|压歪|损伤)", request)):
                cur.execute("SELECT v.shopping_brief, EXISTS (SELECT 1 FROM refund_line_terms t WHERE (t.merchant,t.buyer,t.order_ref)=(c.merchant,c.buyer,v.order_ref) AND t.fulfillment='delivered') AS delivered FROM store_visit v JOIN conversation c ON c.id=v.conversation_id WHERE c.id=%s AND v.order_ref IS NOT NULL",(conv["id"],))
                purchase=cur.fetchone()
                if purchase and (purchase['delivered'] or ((purchase['shopping_brief'] or {}).get('solution') or {}).get('offer')):
                    required_tool="inspect_return"
            if work.get("surface",{}).get("return_inspection"):
                specs=[]
            # Text decisions use the pre-turn cards. The main model can still query other facts.
            blocked = {"decide_preview"}
            if (work.get("preview_intent") or {}).get("action") in ("confirm", "cancel", "unclear"):
                blocked.update({"manage_case", "preview_refund", "prepare_refund_group"})
            specs = [s for s in specs if s["function"]["name"] not in blocked]
            if os.environ.get("SERVICE_CUSTOMER_TOOL_SCOPE", "full") == "adaptive":
                specs = customer_tool_scope.select(specs, job["input"]["text"], work, required_tool)
            current = dict(case_id=str(case.id), operation_id=case.state.get("operation_id"),
                           pending_preview=case.state.get("shown_preview"))
            cur.execute(
                "UPDATE turn SET lease_until=now()+interval '100 seconds' WHERE id=%s",
                (job["id"],),
            )
        if "messages" not in work:
            intent, intent_receipt = refund_dialogue.resolve(messages)
            if intent:
                with store.write() as cur:
                    loaded = load_locked(store, cur, job)
                    if not loaded:
                        return
                    conv, turn, case = loaded
                    work = dict(turn["work"])
                    work["initial_messages"] = messages[:3]
                    work["initial_case"] = dict(id=str(case.id), kind=case.kind, state=case.state)
                    work["refund_tool_design"] = design
                    work["preview_intent"] = intent
                    work.setdefault("refund_checks", []).append(dict(kind="intent", receipt=intent_receipt))
                    decision = intent["action"]
                    result = None
                    if decision in ("confirm", "cancel"):
                        args = {"decision": decision}
                        activity_id = buyer_progress.begin(job,"decide_preview",args)
                        try:
                            with cur.connection.transaction():
                                result, case = operate(store, cur, conv, job, case, "decide_preview", args, work, design)
                        except HTTPException as exc:
                            result = {"error": str(exc.detail)}
                        work.setdefault("facts", []).append(dict(tool="decide_preview", arguments=args,
                            activity_id=activity_id, origin="card_intent", result=result))
                        buyer_progress.notify(cur,job["request_key"])
                    work["messages"] = messages + [dict(role="system", content="已核对本轮买家原话与已展示退款卡：" +
                        as_json(dict(intent=intent, transaction=result)) +
                        "。transaction 是本轮执行结果；若目标有歧义或被拒，请澄清目标或说明具体原因。")]
                    cur.execute("UPDATE turn SET work=%s,expected_version=%s WHERE id=%s",
                                (Jsonb(json.loads(as_json(work))), case.revision, job["id"]))
                continue
        msg, receipt = customer_model.complete(messages, specs if step < 11 else [],required_tool=required_tool)
        handoffs = {}
        for call in msg.get("tool_calls", []):
            if call["function"]["name"] == "handoff":
                try:
                    proposal = Transfer.model_validate_json(call["function"]["arguments"])
                except ValidationError:
                    continue  # The regular tool loop returns the schema error to the model.
                handoffs[call["id"]] = handoff_dialogue.assess(messages, proposal.model_dump(), work.get("facts", []))
        review = None
        if not msg.get("tool_calls") and "DSML" in (msg.get("content") or "") and "invoke" in msg["content"]:
            review = refund_dialogue.ReplyReview(supported=False, correction="草稿泄露了工具调用标记。请根据已有结果直接给买家中文答复。")
            review_receipt = None
        elif not msg.get("tool_calls") and (work.get("preview_intent") or (
            "退" in job["input"]["text"] + (msg.get("content") or "") and
            re.search(r"提交|撤销|取消|登记|受理|到账", msg.get("content") or "")
        ) or any(
            f["tool"] in ("preview_refund", "decide_preview", "get_refund_options", "get_after_sale")
            for f in work.get("facts", [])
        )):
            review, review_receipt = refund_dialogue.review(job["input"]["text"], msg.get("content"),
                work.get("facts", []), work.get("preview_intent"), current)
        draft = msg.get("content") or ""
        if not msg.get("tool_calls") and (review is None or review.supported) and (
            work.get("handoff_checks") or re.search(r"工单|专员|坐席|转.{0,3}人工|TK-\d+", draft)
        ):
            transfer_review, transfer_receipt = handoff_dialogue.review_reply(messages, draft, work.get("facts", []))
        else:
            transfer_review = None
        with store.write() as cur:
            loaded = load_locked(store, cur, job)
            if not loaded:
                return
            conv, turn, case = loaded
            work = dict(turn["work"])
            work["refund_tool_design"] = design
            messages = [*messages, msg]
            work.setdefault(
                "initial_case", dict(id=str(case.id), kind=case.kind, state=case.state)
            )
            work.setdefault("initial_messages", messages[:3])
            work.setdefault("model_calls", []).append(receipt)
            if handoffs:
                work.setdefault("handoff_checks", []).extend(dict(call_id=k, **v) for k,v in handoffs.items())
            if transfer_review is not None:
                work.setdefault("handoff_reply_checks", []).append(dict(**transfer_review.model_dump(), receipt=transfer_receipt))
                if not transfer_review.supported:
                    work["messages"] = messages + [dict(role="system", content="交接状态与回执不符，请重新答复：" + transfer_review.correction)]
                    cur.execute("UPDATE turn SET work=%s WHERE id=%s", (Jsonb(json.loads(as_json(work))), job["id"]))
                    continue
            if review is not None:
                work.setdefault("refund_checks", []).append(dict(kind="reply", **review.model_dump(), receipt=review_receipt))
                if not review.supported:
                    work["messages"] = messages + [dict(role="system", content="退款事实核对发现偏差，请依据实际回执重新答复：" + review.correction)]
                    cur.execute("UPDATE turn SET work=%s WHERE id=%s",
                                (Jsonb(json.loads(as_json(work))), job["id"]))
                    continue
            calls = msg.get("tool_calls") or []
            for call in calls:
                name = call["function"]["name"]
                args = {}
                activity_id = None
                try:
                    args = json.loads(call["function"]["arguments"])
                    if name not in {s["function"]["name"] for s in specs}:
                        raise ValueError("本次无此工具")
                    if name in EXTRA:
                        EXTRA[name][0].model_validate(args)
                    activity_id = buyer_progress.begin(job,name,args)
                    if name == customer_tool_scope.OPEN_TOOLS:
                        if args != {}:
                            raise ValueError("展开工具无需参数")
                        work["service_tools_open"] = True
                        result = {"available_next_step": "本轮店铺授权工具已展开，请查询后答复买家"}
                    else:
                        with cur.connection.transaction():
                            result, case = operate(
                                store, cur, conv, job, case, name, args, work, design,
                                handoff_basis=handoffs.get(call["id"]),
                            )
                    result = compact(result)
                except (HTTPException, ValidationError, ValueError) as exc:
                    result = {"error": str(getattr(exc, "detail", exc))[:600]}
                result = json.loads(as_json(result))
                work.setdefault("facts", []).append(
                    dict(tool=name, arguments=args, call_id=call["id"], activity_id=activity_id,result=result)
                )
                messages.append(
                    dict(role="tool", tool_call_id=call["id"], content=as_json(result))
                )
            if calls:
                buyer_progress.notify(cur,job["request_key"])
                work["messages"] = messages
                cur.execute(
                    "UPDATE turn SET work=%s,case_id=%s,expected_version=%s WHERE id=%s",
                    (
                        Jsonb(json.loads(as_json(work))),
                        case.id,
                        case.revision,
                        job["id"],
                    ),
                )
                continue
            text = (msg.get("content") or "").strip()
            if not text:
                raise ValueError("empty customer reply")
            surface = work.get("surface", {})
            if (conv["merchant"]=="electronics" and case.kind not in ("refund","complaint","shipment","exchange")
                and not surface.get("display_plan") and re.search(r"镜像|复制|同一.{0,3}画面|相同画面",text)
                and re.search(r"扩展|独立.{0,3}(画面|桌面)|不同.{0,3}(内容|画面)",text)):
                cur.execute("SELECT order_ref FROM store_visit WHERE conversation_id=%s",(conv["id"],))
                visit=cur.fetchone()
                if not visit or not visit["order_ref"]:
                    card=display_solution.update(cur,conv,{})
                    surface.update(display_plan=card,ui={"preset":"display_plan"})
            route=surface.get("decision") or {}
            if route.get("routes") and route.get("title")=="物流诊断" and not re.search(r"退款|退货|投诉",job["input"]["text"]):
                summaries=[]
                for pack in route["routes"]:
                    scans=[n for n in pack["legs"] if n.get("at")]
                    if not scans:continue
                    last=scans[-1]
                    summary=f"{pack['parcel']} 最近一条扫描是 {last['at'].replace('T',' ')}，{last['city']} · {last['phase']}。"
                    late=next((n for n in pack["legs"] if n['state']=="当前超时"),None)
                    if late:summary+=f"到 {late['city']} 的下一次扫描已等 {late['hours']:g} 小时，约定 {late['sla']} 小时。{late['reason']}。"
                    summaries.append(summary)
                if summaries:text="\n".join(summaries+route.get("followups",[]))
            if surface.get("return_inspection"):
                review=surface["return_inspection"]
                target=next((x['label'] for x in review['lines'] if x['line']==review['selected']),None)
                if review.get("condition")=="damage" and target:
                    text=f"找到这单里的{target}了。先核对签收、成交和物品状况，您可以把插头和外包装的照片一起交给专席复核。"
                elif target:
                    text=f"找到您说的{target}了。我来核对购买时的需求、签收日期，以及只退这一件能退多少钱。"
                else:
                    text="您想退这单里的哪一件？选好后我会核对签收、政策和实付。"
            if surface.get("display_plan"):
                text=display_solution.buyer_summary(surface["display_plan"])
            if surface.get("finder"):
                text=shopping_finder.sizing_followup(text,surface["finder"])
            if case.owner == "bot":
                state = dict(case.state, last_answer=text[:800])
                if surface.get("offer") and state.get("offer"):
                    state["offer"] = dict(state["offer"], shown=True)
                if surface.get("refund_preview"):
                    state["shown_preview"] = surface["refund_preview"]["id"]
                case.answer(state, None, job["input_seq"])
                store.persist(cur, case, focus_seq=job["input_seq"])
            public = dict(
                surface,
                role="agent",
                text=text,
                case_id=str(case.id),
                kind=case.kind,
                version=case.revision,
                author="customer_llm",
                completed_request_key=str(job["request_key"]),
                checks_performed=public_steps(work.get("facts")),
                model=receipt["model"],
                model_request_id=receipt["request_id"],
            )
            publish(cur, conv["id"], public)
            work.pop("messages", None)
            work["answer"] = text
            cur.execute(
                "UPDATE turn SET status='completed',context=%s,work=%s,lease_id=NULL,lease_until=NULL WHERE id=%s",
                (
                    Jsonb(
                        {
                            "engine": work["engine"],
                            "model_calls": work["model_calls"],
                            "facts": work.get("facts", []),
                        }
                    ),
                    Jsonb(work),
                    job["id"],
                ),
            )
            return
    raise RuntimeError("customer tool budget exhausted")
