"""One short, evidence-grounded DeepSeek explanation for a shopping decision."""
import json
import logging
import os

from .customer_model import complete
from .advisor_catalog import PRODUCTS

log = logging.getLogger(__name__)
PROMPT = """你是店铺导购。用自然中文回复买家刚做的这个选择，通常两到三句，约60到110字。
说出对买家有用的一个具体事实和它对选择的影响。初次只介绍场景中有什么可逛，不提前替买家决定。选品类、版型、颜色、预算或略过一款后，解释哪件为何留下，或现在该关注的取舍，避免重复上一轮文案。比较时保持买家指定的两件，点明与已知版型、配色偏好最吻合的商品及另一款的取舍。配套购买时用 pairing 的依据讲清怎么一起用、接哪个口或怎么穿。换同用途款时说明相对原款的价差和功能取舍。设备兼容有前提时讲清条件；需要额外核对时问一个具体问题。规格核对说明当前码的成衣数据或已确认的接口条件；没有人体信息不得保证合身。零结果时只介绍已核实的恢复选项及数量；若没有有效单项改动，提示调整多项条件或返回清单。已经显示的追问按钮不用逐个复述。
销量、评价均为店铺演示数据。使用时写“示例近30天售出…”或“有一条示例评价提到…”。评价是个人体验，不代表所有人。按对这次选择是否有帮助决定引用什么；季节、材质、数值、配色只用输入事实。不要列清单、编造优惠或做畅销第一等断言。"""


def explain(facts, fallback):
    if os.getenv("SERVICE_FLOW_MODEL","deepseek") != "off":
        try:
            msg,receipt=complete([{"role":"system","content":PROMPT},
                                  {"role":"user","content":json.dumps(facts,ensure_ascii=False)}])
            text=(msg.get("content") or "").strip()
            if not text: raise ValueError("empty finder commentary")
            return dict(text=text,author="finder_llm",model=receipt["model"],model_request_id=receipt["request_id"])
        except (OSError,RuntimeError,ValueError,KeyError) as exc:
            log.warning("Finder narration unavailable: %s",type(exc).__name__)
    return dict(text=fallback,author="shopping_finder",narration_status="catalog_only")


def guide(card, action, previous=None):
    from .shopping_finder import summary
    selected=card["compared"] or card["recommended"] or [p["sku"] for p in card["candidates"][:3]]
    index={p["sku"]:p for p in card["candidates"]}
    focus=None
    if len(card["compared"])==2:
        first,second=card["compared"]
        scores={k:len(card["compare_matches"][k]) for k in (first,second)}
        if scores[first]!=scores[second]:
            focus=max(scores,key=scores.get)
    elif not card["compared"] and card.get("anchor") and card["recommended"]:
        focus=card["recommended"][0]
        selected=[focus]
    products=[]
    for sku in selected:
        product=index[sku]
        products.append({key:product[key] for key in
                         ("title","category","color","cents","cut","reason","matches","pairing","market")})
        products[-1]["价格元"]=products[-1].pop("cents")/100
        products[-1]["所需功能的核对依据"]=product.get("capability_evidence",{})
        products[-1]["商品参数"]=PRODUCTS[sku]["specs"]
    facts={"本次操作":action,"使用场景":card["purpose"],"硬条件":card["filters"],"必须满足":card.get("requirements",[]),"预算上限元":card["budget_yuan"],
           "可选款数":len(index),"已知软偏好":card["tastes"],"参照商品":card["anchor_item"],"选购意图":card.get("relation"),"空结果原因":card.get("empty_reason"),"核实有效的恢复选项":card.get("recovery"),"排序":card.get("sort"),
           "已选比较款数":len(card["compared"]),"货架样本或当前比较款":products,
           "下一项":card["question"],"上一轮导购":previous}
    if focus:
        target=index[focus]
        facts["已核对的优先款"]=target["title"]
        facts["任务"]="先解释这一款。沿用已经核实的排序。属性与配套理由逐款对应；参照商品的属性不能算作候选自身的属性。"
    elif action.startswith("想看"):
        facts["任务"]="针对刚选的属性给一个新的取舍。选版型讲肩线、腰头或活动余量；选配色讲具体色调。优先用与上一轮不同的一条商品资料或评价。"
    return explain(facts,summary(card))

