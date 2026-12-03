"""Conversation-backed shopping shortlist and photographed colour variants."""
from collections import Counter
from itertools import zip_longest
import re
from typing import Literal

from uuid import UUID, uuid4

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field

from .advisor_catalog import PRODUCTS, RELATIONS, gift_context, preference, remember
from .turns import owned, publish

SCENES = {
    "apparel": ("通勤","周末","叠穿","出游","随便看看"),
    "electronics": ("通勤","出游","双设备","桌面","随便看看"),
}


FAMILIES = {
    "apparel": {"上装": ["T 恤", "衬衫", "针织", "卫衣", "Polo 衫"], "裤装": ["裤装"],
               "裙装": ["裙装", "连衣裙"], "外套": ["外套"]},
    "electronics": {"充电补电": ["移动电源", "充电器", "桌面充电站", "充电隔离", "电力测量"], "连接与存储": ["扩展坞", "线材", "存储设备", "存储配件", "高速线材", "USB-C 线材", "USB 集线器", "便携扩展坞", "桌面扩展坞", "迁移线", "外设切换器"],
                    "键鼠输入": ["键盘", "鼠标"], "影音通话": ["影音外设", "耳机", "音频配件", "便携屏", "摄像头", "显示适配器", "视频转接"], "网络设备": ["有线网卡","无线网卡"], "开发与影像": ["相机模组","相机支架","单板电脑","键盘电脑","微控制器","调试工具","嵌入式屏幕","电子纸"], "桌面与收纳": ["支架", "桌面照明", "收纳"]},
}
Facet = Literal["family", "category", "cut", "budget", "color", "size", "season"]
QUESTIONS = {"season":"主要想在哪个季节穿？","color":"偏好哪种配色？","size":"平时穿哪个尺码？","category":"具体想看哪一类？","cut":"穿起来更喜欢什么版型？","budget":"大约想花多少钱？"}


Sort = Literal["match", "price_asc", "sales_desc"]
SORT_LABELS = {"match":"推荐顺序","price_asc":"价格从低到高","sales_desc":"示例销量优先"}
Relation = Literal["complement", "alternative"]


class StartFinder(BaseModel):
    purpose: str
    relation: Relation = "complement"
    anchor: str | None = None
    client_event_id: UUID


CAPABILITY_NAMES = sorted({label for item in PRODUCTS.values() for label in item["capabilities"]})


class RefineFinder(BaseModel):
    requirements: list[str] | None = Field(default=None,max_length=12,description="全部必须满足的已发布功能，空列表清除。可选："+"、".join(CAPABILITY_NAMES))
    sort: Sort | None = Field(default=None,description="买家要求按价格/销量排序时使用；match 恢复按场景和偏好推荐。")
    anchor: str | None = Field(default=None,description="已看上的本店商品 SKU；传 null 返回原清单。")
    relation: Relation | None = Field(default=None,description="complement 配套使用，alternative 买一件替代原款；同一选购中只需传改变的字段。")
    scene_only: bool | None = Field(default=None, description="只看当前场景标签匹配的商品；不传则保留当前筛选")
    budget_yuan: int | None = Field(default=None, ge=1, le=10000)
    compared: list[str] | None = Field(default=None, max_length=2)

    family: str | None = None
    category: str | None = None
    cut: str | None = None
    season: Literal["春","夏","秋","冬"] | None = None
    color: str | None = None
    size: str | None = None
    purpose: Literal["通勤","周末","叠穿","出游","双设备","桌面","随便看看"] | None = Field(default=None,description="场景枚举，周末穿或休闲对应周末；值不含动词。")
    skip: Facet | None = None
    suggest: bool | None = None
    prioritize: list[str] | None = Field(default=None,max_length=3,description="买家有具体偏好时，查过事实后选出的优先款；仅限本次筛选合格商品。")
    excluded: list[str] | None = Field(default=None,max_length=60)


class ChangeFinder(RefineFinder):
    remember_tastes: bool = False
    expected_seq: int = Field(ge=1)


def latest(cur, cid):
    cur.execute("""SELECT seq,payload->'finder' AS card FROM conversation_event
                   WHERE conversation_id=%s AND payload ? 'finder' ORDER BY seq DESC LIMIT 1""", (cid,))
    return cur.fetchone()


def photo_rows(sku, stock):
    item = PRODUCTS[sku]
    colors = {}
    for option in item["options"]:
        color = item.get("option_colors", {}).get(option, item["color"])
        if color not in colors:
            colors[color] = dict(color=color, image=item.get("option_images", {}).get(option, item["image"]),
                                 options=[], available_options=[])
        colors[color]["options"].append(option)
        if stock.get(option, 0)>0:
            colors[color]["available_options"].append(option)
    return dict(sku=sku, title=item["title"], shop=item["shop"], cents=item["cents"],
                specs=item["specs"], description=item["description"], tags=item["tags"], market=item["market"], colors=list(colors.values()))


def attributes(p):
    category = p["category"]
    family = next((name for name, categories in FAMILIES[p["shop"]].items() if category in categories), category)
    # A charging-only cable serves a different purpose from a display/data cable.
    if p["shop"] == "electronics" and category == "线材" and ("充电" in p["title"] or "快充" in p["title"]):
        family = "充电补电"
    cut = None
    if p["shop"] == "apparel":
        shape = p["specs"]["剪裁"]
        if re.search("宽松|落肩|宽直|阔腿|宽腿", shape): cut = "宽松"
        elif "修身" in shape: cut = "修身"
        elif "A 字" in shape: cut = "A 字"
        elif re.search("直身|直筒|常规|正肩", shape): cut = "直身常规"
    return {"family":family,"category":category,"cut":cut}


def color_group(name):
    for token,group in (("格","格纹"),("条纹","条纹"),("丁香","紫色"),("石墨","灰色"),("原麻","米色"),
                        ("砂岩","米色"),("卡其","卡其色"),("咖啡","棕色"),("青色","青色")):
        if token in name: return group
    if name=="藏青": return "蓝色"
    return next((token+"色" for token in "黑白蓝绿灰黄橙紫红粉米银" if token in name),name)


def matching_options(p, filters):
    return [o for o in p["options"] if p["stock"][o]>0
            and (not filters.get("size") or filters["size"]==o)
            and (not filters.get("color") or filters["color"]==color_group(p.get("option_colors",{}).get(o,p["color"])))]


def diverse_order(keys, attrs, dimension):
    groups = {}
    for sku in keys:
        groups.setdefault(attrs[sku][dimension], []).append(sku)
    return [sku for row in zip_longest(*groups.values()) for sku in row if sku is not None]


def account_tastes(cur, conv, text=""):
    if conv["buyer"].startswith("guest:") or (conv.get("id") and gift_context(cur,conv,text)):
        return {}
    memory=preference(cur,conv)
    return {target:memory[key] for key,target in (("style","cut"),("color","color")) if memory.get(key)}


def style_match(value,cut):
    if not value or not cut: return False
    if cut=="直身常规": return any(token in value for token in ("合身","直身","常规","直筒","正肩"))
    return cut in value or (cut=="宽松" and any(t in value for t in ("阔腿","落肩")))


def color_match(value,color):
    if not value: return False
    dark=("深","黑","藏青","靛蓝","午夜","炭灰","石墨","苔绿","酒红","咖啡","铁锈","橄榄")
    light=("浅","白","米","天蓝","原麻","砂岩","蜜桃","雾蓝","灰丁香","银")
    if "深色" in value and any(t in color for t in dark): return True
    if "浅色" in value and any(t in color for t in light): return True
    return any(color_group(v) == color_group(color) for v in re.split(r"[、，, /和或]+",value) if v)


def build(cur, shop, purpose, budget, compared=None, *, scene_only=True, filters=None, skipped=(), suggest=False,
          excluded=(), strict_pair=False, tastes=None, session_tastes=None, anchor=None, relation="complement", sort="match", requirements=()):
    from .storefront import storefront_products
    products = storefront_products(cur, shop)
    scene_only = scene_only and purpose!="随便看看"
    attrs = {k:attributes(p) for k,p in products.items()}
    filters = dict(filters or {})
    if anchor is not None and anchor not in products:
        raise HTTPException(422,"请选择本店商品。")
    pairings = RELATIONS[anchor][relation] if anchor else {}
    local=dict(session_tastes or {})
    account_preferences=dict(tastes or {})
    tastes={**account_preferences,**local}
    for key in ("cut","color"):
        if key in filters: tastes[key]=filters[key]
    for key,value in filters.items():
        if key=="season":
            allowed = {"春","夏","秋","冬"}
        elif key=="size":
            allowed = {o for p in products.values() if shop=="apparel" for o in p["options"]}
        elif key=="color":
            allowed = {color_group(p.get("option_colors",{}).get(o,p["color"])) for p in products.values() for o in p["options"]}
        else:
            allowed = {a[key] for a in attrs.values()}
        if value not in allowed:
            raise HTTPException(422, f"本店没有这个筛选选项：{value}")
    if any(k not in products for k in excluded):
        raise HTTPException(422,"请选择本店商品。")
    requirements = list(dict.fromkeys(requirements))
    supported = {label for p in products.values() for label in p["capabilities"]}
    if any(label not in supported for label in requirements):
        raise HTTPException(422,"请选择本店可核对的功能："+"、".join(sorted(supported)))
    def eligible(keys, terms, scene, omitted, required=requirements):
        return [k for k in keys if k not in omitted and matching_options(products[k],terms)
                and all(label in products[k]["capabilities"] for label in required)
                and (not scene or purpose in products[k]["tags"])
                and (not terms.get("season") or terms["season"] in products[k]["market"]["seasons"] or "全年" in products[k]["market"]["seasons"])
                and all(attrs[k][facet]==value for facet,value in terms.items() if facet in attrs[k])]

    keys = pairings if anchor else products
    scope = eligible(keys, filters, scene_only, excluded)
    pool = [k for k in scope if budget is None or products[k]["cents"]<=budget*100]
    recovery = []
    empty_reason = None
    if not pool:
        def offer(label, patch, alternatives):
            if alternatives:
                recovery.append(dict(label=label, change=patch, count=len(alternatives)))
        if budget is not None and scope:
            minimum = (min(products[k]["cents"] for k in scope)+99)//100
            offer(f"预算调至 {minimum} 元", {"budget_yuan":minimum}, [k for k in scope if products[k]["cents"]<=minimum*100])
        affordable = [k for k in keys if budget is None or products[k]["cents"]<=budget*100]
        for facet,value in filters.items():
            remaining={k:v for k,v in filters.items() if k!=facet}
            offer("放宽"+value, {facet:None}, eligible(affordable,remaining,scene_only,excluded))
        for label in requirements:
            other=[r for r in requirements if r!=label]
            offer("放宽"+label, {"requirements":other}, eligible(affordable,filters,scene_only,excluded,other))
        if scene_only:
            offer("放宽"+purpose+"场景", {"scene_only":False}, eligible(affordable,filters,False,excluded))
        if excluded:
            offer("恢复略过的款式", {"excluded":[]}, eligible(affordable,filters,scene_only,[]))
        if not recovery:
            stock_only = eligible(keys,{},False,[],[])
            if stock_only:
                reset = {facet:None for facet in filters}
                reset.update(budget_yuan=None,scene_only=False,excluded=[],requirements=[])
                offer("重新挑选条件",reset,stock_only)
                empty_reason="要同时调整多个条件才有在售款。"
            elif anchor:
                empty_reason="本店还没有登记这款商品的对应选项。" if not pairings else "这款商品的对应选项目前均无可售规格。"
            else:
                empty_reason="本店目前没有可售规格。"
    pool = diverse_order(pool, attrs, "category" if "family" in filters else "family")
    if not scene_only:
        pool.sort(key=lambda k:purpose not in products[k]["tags"])
    def matched(k):
        p=products[k]
        matches=[]
        if style_match(tastes.get("cut"),attrs[k]["cut"]): matches.append("版型 · "+attrs[k]["cut"])
        if any(color_match(tastes.get("color"),p.get("option_colors",{}).get(o,p["color"])) for o in matching_options(p,filters)):
            matches.append("配色 · "+tastes["color"])
        return matches
    matches={k:matched(k) for k in pool}
    def relevance(k):
        seasons=products[k]["market"]["seasons"]
        shared=bool(anchor and set(seasons)&set(products[anchor]["market"]["seasons"]))
        return (-len(matches[k]),not pairings[k]["curated"] if anchor else False,not shared if anchor else False)
    def requested_order(k):
        if sort == "price_asc":
            return products[k]["cents"]
        return -products[k]["market"]["sales_30d"]

    pool.sort(key=relevance)
    if sort != "match":
        pool.sort(key=requested_order)
    counts = {str(n):sum(products[k]["cents"]<=n*100 for k in scope) for n in {100,150,200,budget} if n is not None}
    counts["all"] = len(scope)
    pair = list(compared or [])
    if strict_pair and (len(set(pair))!=len(pair) or any(k not in pool for k in pair)):
        raise HTTPException(422,"请选择当前候选中的商品。")
    pair = [k for k in pair if k in pool]
    facets = {}
    for key in ("family","category","cut"):
        choices = Counter(attrs[k][key] for k in pool if attrs[k][key])
        if key not in filters and len(choices)>1:
            facets[key] = dict(choices.most_common())
    for key in ("color","size"):
        if key in filters or (key=="size" and shop!="apparel"): continue
        choices = Counter()
        for sku in pool:
            p = products[sku]
            options = matching_options(p,filters)
            choices.update(set(options) if key=="size" else {color_group(p.get("option_colors",{}).get(o,p["color"])) for o in options})
        if len(choices)>1:
            facets[key] = dict(sorted(choices.items()))
    if shop=="apparel" and "season" not in filters:
        seasons={s:sum(s in products[k]["market"]["seasons"] for k in pool) for s in ("春","夏","秋","冬")}
        if any(0<n<len(pool) for n in seasons.values()): facets["season"]={s:n for s,n in seasons.items() if n}
    if budget is None and any(0<n<len(pool) for k,n in counts.items() if k!="all"):
        facets["budget"] = {k:v for k,v in counts.items() if k!="all"}
    # First establish the kind of product; only ask questions with different possible outcomes.
    priority = ["family","cut","category","budget"] if shop=="apparel" else ["family","category","budget"]
    if "family" in skipped and "family" not in filters:
        priority = ["budget","cut"] if shop=="apparel" else ["budget"]
    next_key = next((key for key in priority if key in facets and key not in skipped),None)
    evidence = len(requirements) + len(filters) + int(budget is not None)
    ready = bool(pool) and (anchor or suggest or sort!="match" or (evidence and (len(pool)<=4 or evidence>=2)) or (not next_key))
    picks = []
    if ready:
        # Include the lowest price and other distinct categories when available.
        ranked = diverse_order(sorted(pool,key=lambda k:products[k]["cents"]),attrs,"category")
        if not scene_only:
            ranked.sort(key=lambda k:purpose not in products[k]["tags"])
        ranked.sort(key=relevance)
        picks = (pool if sort!="match" else ranked)[:3]
    ordered = picks + [k for k in pool if k not in picks]
    def candidate(k):
        p = products[k]
        reason = p["specs"]["剪裁" if shop=="apparel" else "主要规格"]
        if k in picks:
            if p["cents"] == min(products[s]["cents"] for s in pool):
                reason = "候选中价格最低 · " + reason
            else:
                reason = (purpose+"场景 · " if purpose in p["tags"] else "") + reason
        options = matching_options(p,filters)
        opt = p["default_option"] if p["default_option"] in options else options[0]
        if tastes.get("color"):
            opt=next((o for o in options if color_match(tastes["color"],p.get("option_colors",{}).get(o,p["color"]))),opt)
        pairing = pairings[k]["reason"] if anchor else None
        if anchor and relation == "alternative":
            difference = (p["cents"] - products[anchor]["cents"]) / 100
            price = "与原款同价" if difference == 0 else f"比原款{'贵' if difference>0 else '省'} {abs(difference):g} 元"
            feature = p["specs"].get("剪裁") or p["specs"]["主要规格"]
            pairing = f"{price} · {pairing or feature}"
        return dict(sku=k,title=p["title"],market=p["market"],capability_evidence={r:p["capabilities"][r] for r in requirements},relation_actions=p["relation_actions"],can_style=bool(p.get("styling")),matches=matches[k],pairing=pairing,image=p.get("option_images",{}).get(opt,p["image"]),
                    color=p.get("option_colors",{}).get(opt,p["color"]),option=opt,cents=p["cents"],
                    category=p["category"],family=attrs[k]["family"],cut=attrs[k]["cut"],reason=reason,
                    size_basis=("身高体重区间或成衣尺寸" if p.get("fit") else "用合身裤裙的成衣腰围比尺码表") if shop=="apparel" else None,
                    colors=list(dict.fromkeys(p.get("option_colors",{}).get(o,p["color"]) for o in options)))
    prompt = "这次想挑哪类衣物？" if shop=="apparel" else "主要想解决哪件事？"
    feature_counts = Counter(label for k in ordered for label in products[k]["capabilities"] if label not in requirements)
    return dict(version=2,requirements=requirements,feature_counts=dict(feature_counts.most_common()),sort=sort,purpose=purpose,budget_yuan=budget,scene_only=scene_only,budget_counts=counts,
                tastes=tastes,saved_tastes=account_preferences,session_tastes=local,anchor=anchor,relation=relation if anchor else None,recovery=recovery,empty_reason=empty_reason,
                anchor_item=dict(sku=anchor,title=products[anchor]["title"],category=products[anchor]["category"],cents=products[anchor]["cents"],specs=products[anchor]["specs"],image=products[anchor]["image"],color=products[anchor]["color"]) if anchor else None,
                compare_matches={k:matches[k] for k in pair},
                filters=filters,skipped=list(skipped),suggest=suggest,excluded=list(excluded),
                excluded_titles=[products[k]["title"] for k in excluded],compared=pair,facets=facets,
                next_facet=next_key,question=QUESTIONS.get(next_key,prompt) if next_key else None,
                recommended=picks,candidates=[candidate(k) for k in ordered],
                products=[photo_rows(k,products[k]["stock"]) for k in pair])


def prioritize(card, skus):
    lookup = {p["sku"]:p for p in card["candidates"]}
    if len(skus)!=len(set(skus)) or any(k not in lookup for k in skus):
        raise HTTPException(422,"优先推荐必须是当前条件下不同的在售款。")
    card["priority_order"] = list(skus)
    card["recommended"] = list(skus)
    card["candidates"] = [lookup[k] for k in skus] + [p for p in card["candidates"] if p["sku"] not in skus]
    return card


def refine(cur, shop, card, update, *, tastes=None):
    fields = update.model_fields_set
    restore=card.get("before_outfit")
    anchor=card.get("anchor")
    target = update.anchor if "anchor" in fields else anchor
    relation = update.relation or ("complement" if target!=anchor else card.get("relation") or "complement")
    if update.relation and not target:
        raise HTTPException(422,"请指定作为参照的商品。")
    if target and (target!=anchor or relation!=(card.get("relation") or "complement")):
        if not restore:
            restore={k:card[k] for k in ("purpose","requirements","sort","scene_only","budget_yuan","filters","session_tastes","skipped","suggest","excluded","priority_order","compared") if k in card}
        # A size or product type describes the original choice, not its accessory.
        terms = dict(card.get("filters",{}))
        if relation == "complement" or anchor:
            terms = {k:v for k,v in terms.items() if k=="season"}
        card={**card,"filters":terms,"requirements":[] if relation=="complement" or anchor else card.get("requirements",[]),"compared":[],"skipped":[],"excluded":[],"priority_order":[],"suggest":True}
    elif "anchor" in fields and target is None and restore:
        card={"version":2,**restore}
        restore=None
    anchor=target
    local=dict(card.get("session_tastes") or {})
    for key in ("cut","color"):
        if key in fields:
            value=getattr(update,key)
            if value: local[key]=value
            else: local.pop(key,None)
    budget = update.budget_yuan if "budget_yuan" in fields else card["budget_yuan"]
    scene = update.scene_only if update.scene_only is not None else (True if update.purpose else card.get("scene_only",False))
    filters = dict(card.get("filters",{}))
    for key in ("family","category","cut","color","size","season"):
        if key in fields:
            if key=="family" and update.family and filters.get("category") not in FAMILIES[shop].get(update.family,[]):
                filters.pop("category",None)
            filters.pop(key,None)
            if value := getattr(update,key): filters[key]=value
    skipped = list(card.get("skipped",[]))
    if update.skip and update.skip not in skipped: skipped.append(update.skip)
    excluded = card.get("excluded",[]) if update.excluded is None else list(dict.fromkeys(update.excluded))
    pair = update.compared if update.compared is not None else card.get("compared",[]) if card.get("version")==2 else []
    purpose = update.purpose or card["purpose"]
    if purpose not in SCENES[shop]: raise HTTPException(422,"所选场景不属于本店。")
    result = build(cur,shop,purpose,budget,pair,scene_only=scene,filters=filters,skipped=skipped,
                 suggest=card.get("suggest",False) if update.suggest is None else update.suggest,
                 excluded=excluded,strict_pair=update.compared is not None,
                 tastes=tastes,session_tastes=local,anchor=anchor,relation=relation,sort=update.sort or card.get("sort","match"),
                 requirements=update.requirements if update.requirements is not None else card.get("requirements",[]))
    if restore: result["before_outfit"]=restore
    if result["sort"]!="match" or update.sort=="match":
        return result
    if update.prioritize is not None:
        return prioritize(result,update.prioritize) if update.prioritize else result
    eligible = {p["sku"] for p in result["candidates"]}
    preferred = [k for k in (card.get("priority_order") or []) if k in eligible]
    if preferred:
        return prioritize(result,preferred)
    return result


def context_of(card):
    displayed = card["products"] if len(card["compared"])==2 or not card.get("version") else card["candidates"]
    return dict(requirements=card.get("requirements",[]),available_features=card.get("feature_counts",{}),sort=card.get("sort","match"),relation=card.get("relation"),recovery=card.get("recovery",[]),empty_reason=card.get("empty_reason"),purpose=card["purpose"],budget_yuan=card["budget_yuan"],scene_only=card.get("scene_only",False),
                filters=card.get("filters",{}),choices=card.get("facets",{}),next_question=card.get("question"),
                compared=card["compared"],recommended=card.get("recommended",[]),priority_order=card.get("priority_order",[]),excluded=card.get("excluded",[]),
                tastes=card.get("tastes",{}),compare_matches=card.get("compare_matches",{}),anchor=card.get("anchor_item"),
                displayed=[(p["sku"],p["title"]) for p in displayed],
                candidates=[(p["sku"],p["title"]) for p in card["candidates"]],
                visible_facts=[dict(sku=p["sku"],title=p["title"],price_yuan=p["cents"]/100,
                                    colors=p.get("colors") or ([p["color"]] if p.get("color") else []),
                                    option=p.get("option"),feature=p.get("reason"),matches=p.get("matches"),pairing=p.get("pairing"),sales_30d=(p.get("market") or {}).get("sales_30d"),seasons=(p.get("market") or {}).get("seasons")) for p in card["candidates"] if p.get("cents") is not None],
                recommended_facts=[p for p in card["candidates"] if p["sku"] in card.get("recommended",[])],
                catalog_facets={key:sorted({p[key] for p in card["candidates"] if p.get(key)})
                                for key in ("family","category","cut")})



def relation_text(card):
    sku = card["anchor"]
    label = PRODUCTS[sku]["relation_actions"].get(card["relation"],"找可选商品")
    return f"我看中了{PRODUCTS[sku]['title']}，想{label}。"


def update_text(update,card):
    if {"anchor","relation"} & update.model_fields_set:
        return relation_text(card) if card["anchor"] else "回到原来的选购清单。"
    if update.requirements==[] and update.excluded==[] and update.scene_only is False:
        return "重新挑选这批商品的条件。"
    if update.requirements is not None:
        return "需要同时满足"+"、".join(update.requirements)+"。" if update.requirements else "暂时不限定功能。"
    if update.sort: return "按"+SORT_LABELS[update.sort]+"看这批商品。"
    if update.compared is not None:
        return "加入比较："+"、".join(p["title"] for p in card["products"]) if card["products"] else "清空对比。"
    if update.excluded is not None: return "调整我想看的款式。"
    if update.skip: return "这项暂时没偏好。"
    if update.suggest: return "按现在的条件推荐几款。"
    if update.purpose: return "改看"+card["purpose"]+"场景。"
    if update.scene_only is not None: return "只看"+card["purpose"]+"场景。" if card["scene_only"] else "看看全店。"
    for key in ("family","category","cut","color","size","season"):
        if key in update.model_fields_set: return "想看"+getattr(update,key)+"。" if getattr(update,key) else "取消这项限制。"
    return f"预算 {card['budget_yuan']} 元以内。" if card["budget_yuan"] else "先不限预算。"


def sizing_followup(text,card):
    """Keep a closing sizing question consistent with the recommended garments' reference tables."""
    picks=card.get("recommended",[])
    if not picks or not all(PRODUCTS[k]["shop"]=="apparel" and not PRODUCTS[k].get("fit") for k in picks):
        return text
    ending=re.search(r"(^|[。！？\n])([^。！？\n]*(?:身高|体重)[^。！？\n]*[？?])\s*$",text)
    if not ending: return text
    return text[:ending.start(2)]+"如果想继续选码，可以告诉我一件合身下装的成衣腰围，我帮你对照这款的尺码表。"


def summary(card):
    n = len(card["candidates"])
    if not n and card.get("empty_reason"):
        return card["empty_reason"] + ("可以重新挑选条件。" if card.get("recovery") else "可以返回继续浏览。")
    if not n and card.get("recovery"):
        option=card["recovery"][0]
        return f"当前条件下没有在售款。{option['label']}后有 {option['count']} 款可选，其余条件可以保留。"
    if not n: return "这组条件下暂时没有在售款。可以去掉一个条件，再看看有哪些选择。"
    if len(card["compared"])==2: return "把你挑的两款放在一起了，可以逐项看差别。"
    if card["recommended"]: return f"找到 {n} 款。我把值得先看的款式和选它们的依据放在前面。"
    return f"有 {n} 款可以慢慢看，点商品图就能查详情。"


class SpecChoice(BaseModel):
    sku: str
    option: str
    cid: UUID | None = None
    device_choices: tuple[Literal[0,1] | None,Literal[0,1] | None] = (None,None)


def active_snapshot(cur,cid,actor,expected):
    conv=owned(cur,cid,actor,lock=True)
    saved=latest(cur,cid)
    if not saved or saved["seq"]!=expected:
        raise HTTPException(409,"候选清单已经更新，请使用最新一组。")
    cur.execute("SELECT 1 FROM turn WHERE conversation_id=%s AND status IN ('pending','running')",(cid,))
    if cur.fetchone(): raise HTTPException(409,"客服正在回答，答复后可继续调整清单。")
    return conv,saved


def register(app, identity):
    from .finder_narration import explain,guide

    @app.post("/v1/store/spec-note")
    def spec_note(body:SpecChoice,actor=Depends(identity)):
        p=PRODUCTS.get(body.sku)
        if not p or p["shop"]!=actor["merchant"] or body.option not in p["options"]:
            raise HTTPException(404,"本店没有这个规格。")
        tastes={}
        with app.state.store.write() as cur:
            if body.cid:
                conv=owned(cur,body.cid,actor)
                tastes=account_tastes(cur,conv)
                saved=latest(cur,body.cid)
                if saved: tastes.update(saved["card"].get("session_tastes",{}))
            else: tastes=account_tastes(cur,actor)
        facts=dict(商品=p["title"],规格=body.option,颜色=p.get("option_colors",{}).get(body.option,p["color"]),
                   商品事实=p["specs"],示例资料=p["market"],购物偏好=tastes)
        fallback=p["description"]
        if chart:=p.get("measurements"):
            facts["所选成衣尺寸_cm"]=dict(zip(chart["labels"],chart["rows"][body.option]))
        first,second=body.device_choices
        if first is not None or second is not None:
            matrix=p.get("compatibility")
            if not matrix or first is None: raise HTTPException(422,"请按本款的适配问题选择。")
            facts["使用条件"]=[matrix["choices"][0][first]]
            if second is not None:
                facts["使用条件"].append(matrix["choices"][1][second])
                facts["适配结果"]=fallback=matrix["results"][2*first+second]
            else: facts["待核对"]=matrix["questions"][1]
        return explain(facts,fallback)

    @app.post("/v1/store/finder",status_code=201)
    def start(body:StartFinder, actor=Depends(identity)):
        shop=actor["merchant"]
        if body.purpose not in SCENES[shop]: raise HTTPException(422,"请选择本店提供的使用场景。")
        with app.state.store.write() as cur:
            cur.execute("""INSERT INTO conversation(id,merchant,buyer,request_key) VALUES (%s,%s,%s,%s)
                           ON CONFLICT(merchant,buyer,request_key) DO UPDATE SET request_key=excluded.request_key
                           RETURNING *""",(uuid4(),shop,actor["buyer"],body.client_event_id))
            conv=cur.fetchone()
            cid=conv["id"]
            if conv["seq"]: return {"conversation_id":cid}
            tastes=account_tastes(cur,conv)
            card=build(cur,shop,body.purpose,None,tastes=tastes)
            if body.anchor:
                card=refine(cur,shop,card,RefineFinder(anchor=body.anchor,relation=body.relation),tastes=tastes)
            action=(relation_text(card) if body.anchor else
                    "我想先逛逛。" if body.purpose=="随便看看" else "我想挑适合"+body.purpose+"的商品。")
        note=guide(card,action)
        with app.state.store.write() as cur:
            if not owned(cur,cid,actor,lock=True)["seq"]:
                publish(cur,cid,dict(role="buyer",text=action),infer_preferences=False)
                publish(cur,cid,dict(role="agent",finder=card,**note))
        return {"conversation_id":cid}

    @app.post("/v1/store/finder/{cid}")
    def update(cid:UUID, body:ChangeFinder, actor=Depends(identity)):
        with app.state.store.write() as cur:
            conv,saved=active_snapshot(cur,cid,actor,body.expected_seq)
            card=refine(cur,actor["merchant"],saved["card"],body,tastes=account_tastes(cur,conv))
            personal=not conv["buyer"].startswith("guest:") and not gift_context(cur,conv,"")
            card["can_save_tastes"]=bool(personal and any(card["saved_tastes"].get(k)!=v for k,v in card["session_tastes"].items()))
            action=update_text(body,card)
            if body.remember_tastes:
                if not personal or not card["session_tastes"]:
                    raise HTTPException(422,"请选择本人的版型或配色后再保存。")
                action="请记住我的选购偏好："+"、".join(card["session_tastes"].values())+"。"
                card["saved_tastes"].update(card["session_tastes"])
                card["can_save_tastes"]=False
            cur.execute("SELECT payload->>'text' AS text FROM conversation_event WHERE conversation_id=%s AND seq=%s",
                        (cid,saved["seq"]))
            previous=cur.fetchone()["text"]
            last_seq=conv["seq"]
        note=guide(card,action,previous)
        with app.state.store.write() as cur:
            conv,_=active_snapshot(cur,cid,actor,body.expected_seq)
            if conv["seq"]!=last_seq: raise HTTPException(409,"对话已经更新，请重新选择。")
            input_seq=publish(cur,cid,dict(role="buyer",text=action),infer_preferences=False)
            if body.remember_tastes:
                fields={("style" if k=="cut" else "color"):v for k,v in card["session_tastes"].items()}
                remember(cur,conv,action,input_seq,fields=fields)
            seq=publish(cur,cid,dict(role="agent",finder=card,**note))
        return {"seq":seq}
