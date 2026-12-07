"""Merchant-authored local catalogue and recommendation criteria for the simulated stores."""

import re
from .knowledge_rank import encode

from pathlib import Path
import json

PRODUCTS = json.loads(Path(__file__).with_name('shop_products.json').read_text('utf-8'))

from .product_relations import capability_evidence, relation_actions, relation_index

RELATIONS = relation_index(PRODUCTS)
for sku, item in PRODUCTS.items():
    item["capabilities"] = capability_evidence(sku,item)
    item["relation_actions"] = relation_actions(sku, PRODUCTS, RELATIONS)


def matching_body_sizes(ranges, height_cm, weight_kg):
    """Both inclusive intervals must match the same size of the same SKU."""
    return [size for size, (h_min, h_max, w_min, w_max) in ranges.items()
            if h_min <= height_cm <= h_max and w_min <= weight_kg <= w_max]


def catalog_product_id(merchant, reference):
    """Accept a current product ID or an exact product-option ID from an order."""
    if reference in PRODUCTS:
        return reference if PRODUCTS[reference]["shop"] == merchant else None
    matches = [sku for sku, item in PRODUCTS.items()
               if item["shop"] == merchant and reference.startswith(sku + "-")
               and reference[len(sku) + 1:] in item["options"]]
    return matches[0] if len(matches) == 1 else None


def body_fit_receipt(sku, height_cm, weight_kg):
    product = PRODUCTS[sku]
    chart = product["measurements"]
    ranges = product["fit"]
    matches = matching_body_sizes(ranges, height_cm, weight_kg)
    return dict(sku=sku, title=product["title"], height_cm=height_cm, weight_kg=weight_kg,
                source=product["title"] + " · 店铺示例选码表",
                ranges=ranges, matches=matches, reference=chart["reference"],
                garment_cm={size:dict(zip(chart["labels"], chart["rows"][size])) for size in matches},
                status="matched" if matches else "outside_table" if ranges else "garment_measurements_only")


FIELD_NAMES = {
    "fit_feedback": "本人试穿反馈",
    "height": "身高",
    "weight": "体重",
    "budget": "预算上限",
    "style": "穿着偏好",
    "color": "配色偏好",
    "purpose": "使用场合",
    "concern": "关注的问题",
}


INTERESTS = {
    "wash": ("洗护便捷性", "机洗|好洗|好打理|洗护"),
    "portable": ("轻便携带", "好带|轻便|轻一点|便携"),
    "capacity": ("续航与容量", "续航|大容量|充几次"),
    "service": ("退换服务", "售后服务|退换货政策|七天无理由"),
}
FIELD_NAMES.update({"interest_" + key: "咨询关注点" for key in INTERESTS})


def personal_taste(text):
    if is_gift(text): return {}
    # Only persist a first-person positive preference. A one-off filter is session state.
    facts={}
    for clause in re.split(r"[，,。！？；;]",text):
        m=re.search(r"(?:我(?:自己)?(?:平时|一直|通常|比较|更)?|平时)(?:比较|更)?(?:偏好|喜欢|爱穿|常穿|偏爱)([^。！？]{1,40})",clause)
        if not m: continue
        phrase=re.split("但|不要|不喜欢|不想|不爱",m[1])[0]
        for key,pattern in (("style","宽松|合身|修身|直筒|阔腿|常规|落肩|A 字"),
                            ("color","(?:深色系?|浅色系?|藏青|海军蓝|雾蓝|深蓝|浅蓝|米白|奶白|卡其|[红橙黄绿青蓝紫黑白灰粉米棕银])色?")):
            values=re.findall(pattern,phrase)
            if values: facts[key]="、".join(dict.fromkeys(values))
    return facts


def stated(text):
    fields = {}
    observed=re.search(r"(?:上次|之前|上回|我穿).{0,10}?(2XL|XL|XS|[SML])\s*(?:码)?.{0,4}?(偏紧|太紧|偏松|太松)",text,re.I)
    if observed:
        fields["fit_feedback"]=observed[1].upper()+" 码"+observed[2]
    for key, pattern in [
        ("height", r"(?:身高\s*|(?=\d{3}\s*(?:厘米|cm)))(1\d{2})(?:\s*(?:厘米|cm))?"),
        ("weight", r"(?:体重\s*)?(\d{2,3}(?:\.\d+)?)\s*(公斤|千克|kg|斤)"),
        (
            "budget",
            r"(?:预算(?:在|大概|最多)?|不超过|最多|不超)\s*(\d{2,5})|(?<!\d)(\d{2,5})\s*(?:块|元)?以内",
        ),
    ]:
        m = re.search(pattern, text, re.I)
        if m:
            if key == "weight":
                fields[key] = str(float(m[1]) / (2 if m[2] == "斤" else 1))
            else:
                fields[key] = m[1] or m[2]
    if re.search("一百(?:块|元)?(?:以内|左右)|百元以内", text):
        fields["budget"] = "100"
    for field, terms in {
        "style": ["宽松", "合身", "修身"],
        "purpose": ["通勤", "上班", "出差", "旅行", "休闲", "叠穿"],
    }.items():
        for word in terms:
            if word in text and not re.search(
                "(?:不要|不想|不喜欢|不太喜欢)" + word, text
            ):
                fields[field] = word
                break
    if re.search("在意|关心|最看重", text):
        m = re.search(r"(?:在意|关心|最看重)([^，。！？]{1,24})", text)
        if m:
            fields["concern"] = m[1]
    for key, (label, pattern) in INTERESTS.items():
        if re.search(pattern, text):
            fields["interest_" + key] = label
    fields.update(personal_taste(text))
    return fields


def preference(cur, conv):
    cur.execute(
        "SELECT field,value FROM buyer_memory WHERE merchant=%s AND buyer=%s",
        (conv["merchant"], conv["buyer"]),
    )
    return {r["field"]: r["value"] for r in cur.fetchall()}


def is_gift(text):
    return bool(
        re.search("送人|送给|给别人|替别人|礼物|给(?:我)?(?:妈妈|爸爸|朋友|对象|女友|男友|家人)", text)
    )


def gift_context(cur,conv,text):
    if re.search("给自己|我自己|我本人|我穿|我自己的",text):
        return False
    if is_gift(text) or re.search("替别人|礼物|替朋友",text):
        return True
    cur.execute("""SELECT payload->>'text' AS text FROM conversation_event WHERE conversation_id=%s
        AND payload->>'role'='buyer' AND payload->>'text' ~ '给自己|我自己|本人|我穿|给朋友|送给|给妈妈|给爸爸|替别人|礼物|替朋友|送人'
        ORDER BY seq DESC LIMIT 1""",(conv["id"],))
    last=cur.fetchone()
    return bool(last and (is_gift(last["text"]) or re.search("替别人|礼物|替朋友",last["text"])))


def remember(cur, conv, text, seq, *, fields=None):
    if gift_context(cur,conv,text):
        return
    for field, value in (stated(text) if fields is None else fields).items():
        cur.execute(
            """INSERT INTO buyer_memory(merchant,buyer,field,value,source,seq) VALUES (%s,%s,%s,%s,%s,%s)
            ON CONFLICT(merchant,buyer,field) DO UPDATE SET value=excluded.value,source=excluded.source,seq=excluded.seq,observations=buyer_memory.observations+1,updated_at=now()""",
            (conv["merchant"], conv["buyer"], field, value, conv["id"], seq),
        )


def recommend(cur, conv, text, seq):
    known = {} if gift_context(cur,conv,text) else preference(cur, conv)
    given = stated(text)
    known.update(given)
    goods = [(k, v) for k, v in PRODUCTS.items() if v["shop"] == conv["merchant"]]
    goal = " ".join(
        [text, *[known[k] for k in ("purpose", "style", "concern") if k in known]]
    )
    interests = [value for key, value in known.items() if key.startswith("interest_")]
    if interests:
        goal += " " + " ".join(sorted(interests))
    vectors = encode([goal] + [p["title"] + " " + p["description"] for _, p in goods])
    scored = []
    for (sku, p), vec in zip(goods, vectors[1:]):
        similarity = sum(x * y for x, y in zip(vectors[0], vec))
        eligible = "budget" not in known or p["cents"] <= 100 * int(known["budget"])
        scored.append((eligible, similarity, sku, p))
    scored.sort(key=lambda r: (r[0], r[1]), reverse=True)
    rows = []
    checks = []
    for eligible, _, sku, p in scored:
        rows.append(
            {
                "sku": sku,
                "title": p["title"],
                "price": p["cents"] / 100,
                "detail": p["description"],
                "eligible": eligible,
            }
        )
    eligible, _, sku, best = scored[0]
    checks.append(
        check(
            "选品",
            "CAT-1",
            "先按预算筛选，再用需求与商品卖点的语义匹配排序。",
            goal,
            "预算内有候选" if eligible else "预算内无候选",
        )
    )
    if "interest_service" in known:
        from .aftercare import public_policy
        from . import merchant_releases

        source = public_policy(
            cur,
            conv["merchant"],
            merchant_releases.current(cur, conv["merchant"])["release_id"],
        )
        if source:
            checks.append(
                check(
                    "你关注的售后",
                    "R-1",
                    source["text"],
                    "曾咨询本店退换服务",
                    "购买前可核对条件",
                )
            )
    answer = (
        (
            "我建议先看"
            + best["title"]
            + "，"
            + str(best["cents"] // 100)
            + " 元。"
            + best["description"]
        )
        if eligible
        else "本店目前没有满足这个预算的商品。最低价为 "
        + str(min(p["cents"] for _, p in goods) // 100)
        + " 元。"
    )
    if best["fit"] and eligible:
        if "height" in known and "weight" in known:
            h, w = float(known["height"]), float(known["weight"])
            matches = matching_body_sizes(best["fit"], h, w)
            size = (
                (matches[-1] if known.get("style") == "宽松" else matches[0])
                if matches
                else None
            )
            feedback=known.get("fit_feedback","")
            if len(matches)>1 and "紧" in feedback:
                size=matches[-1]
            elif len(matches)>1 and "松" in feedback:
                size=matches[0]
            if feedback:
                checks.append(check("本人试穿反馈","FIT-2","在本款试穿范围内结合上次反馈选择松紧。",feedback,size or "需要补充尺寸"))
            fit = "；".join(
                f"{k}：{v[0]}–{v[1]} cm、{v[2]}–{v[3]} kg"
                for k, v in best["fit"].items()
            )
            checks.append(
                check(
                    "尺码",
                    "FIT-1",
                    best["title"] + "试穿参考：" + fit,
                    f"身高 {h:g} cm、体重 {w:g} kg",
                    size or "超出试穿样本",
                )
            )
            answer += (
                f" 按这款的试穿记录，建议先试 {size} 码。"
                if size
                else " 你的数据超出了这款的试穿范围，我无法可靠地推荐尺码。可以发一件合身上衣的胸围来核对。"
            )
        else:
            answer += (
                " 想进一步选码的话，可以告诉我"
                + (
                    "体重"
                    if "height" in known
                    else "身高"
                    if "weight" in known
                    else "身高、体重"
                )
                + "和喜欢的松紧程度。"
            )
    if eligible and best["fit"] and "height" in known and "weight" in known and size:
        rows[0]["size"] = size
    if len(rows) > 1 and re.search("比较|对比|区别|怎么选|哪款", text):
        answer += (
            " "
            + rows[1]["title"]
            + "是 "
            + str(int(rows[1]["price"]))
            + " 元，"
            + rows[1]["detail"]
            + (" 超出了你给的预算。" if not rows[1]["eligible"] else "")
        )
    from .scope_trace import observed, trace
    objects=[observed(r["sku"],r["title"],"product") for r in rows]
    decision=trace(dict(title="选购建议",checks=checks,items=rows),context="本店商品",objects=objects,
                   unit="product",selected=[r["sku"] for r in rows],
                   per_check={i:[sku] for i,c in enumerate(checks) if c["clause"] in ("FIT-1","FIT-2")},
                   phase="已比较",conclusion=best["title"]+"优先参考" if eligible else "当前商品超出预算")
    return {"text":answer,"decision":decision}


def check(title, clause, rule, fact, outcome):
    return dict(title=title, clause=clause, rule=rule, fact=fact, outcome=outcome)
