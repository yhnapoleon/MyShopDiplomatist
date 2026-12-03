"""Catalog-defined complementary and alternative intents, shared with checkout and the agent."""
import json
from pathlib import Path


RULES = json.loads(Path(__file__).with_name("product_relations.json").read_text("utf-8"))


def capability_evidence(sku, item):
    facts = {label:item["specs"][rule["evidence"]] for label,rule in RULES["capabilities"].items() if sku in rule["skus"]}
    care = item["specs"].get("洗护","")
    if "机洗" in care and not any(term in care for term in ("不可机洗","不能机洗","勿机洗","禁止机洗")):
        facts["可机洗"] = care
    return facts


def relation_index(products):
    rules = RULES
    index = {sku: {"complement": {}, "alternative": {}} for sku in products}

    def connect(left, right, intent, reason, curated=True):
        assert left != right and products[left]["shop"] == products[right]["shop"]
        for source, target in ((left, right), (right, left)):
            index[source][intent][target] = {"reason": reason, "curated": curated}

    bottoms = {k:p for k,p in products.items() if p["shop"] == "apparel" and p["category"] in ("裤装","裙装")}
    for sku, p in products.items():
        if not p.get("styling"):
            continue
        for target, bottom in bottoms.items():
            reason = p["styling"].get(target)
            outline = f"{p['color']}上装配{bottom['color']}下装，下装剪裁为{bottom['specs']['剪裁']}。"
            connect(sku, target, "complement", reason or outline, bool(reason))
    for left, right, reason in rules["pairs"]:
        connect(left, right, "complement", reason)
        if products[left]["category"] == "连衣裙":
            del index[right]["complement"][left]

    apparel = {}
    for sku, p in products.items():
        if p["shop"] == "apparel":
            apparel.setdefault(p["category"], []).append(sku)
    for group in [*apparel.values(), *rules["interchangeable"]]:
        for i, left in enumerate(group):
            for right in group[i+1:]:
                connect(left, right, "alternative", "")
    for source, target, reason in rules["directed_alternatives"]:
        assert source != target and products[source]["shop"] == products[target]["shop"]
        index[source]["alternative"][target] = {"reason":reason, "curated":True}
    return index


def relation_actions(sku, products, index):
    p = products[sku]
    actions = {}
    if index[sku]["complement"]:
        label = "找配套商品"
        if p.get("styling"):
            label = "搭下装"
        elif p["category"] in ("裤装","裙装"):
            label = "搭上装"
        elif p["category"] == "连衣裙":
            label = "搭外层"
        actions["complement"] = label
    if index[sku]["alternative"]:
        actions["alternative"] = "看同用途替代款"
    return actions
