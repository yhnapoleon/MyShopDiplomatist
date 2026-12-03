"""Stock-aware cable selection and the shop's published bundle promotion. All money is cents."""

import math
import json
from pathlib import Path
from collections import Counter
from .advisor_catalog import PRODUCTS

DISTANCE_BANDS = {
    "1 米以内": 1.0,
    "1 至 1.5 米": 1.5,
    "1.5 至 2 米": 2.0,
    "2 至 2.5 米": 2.5,
    "2.5 至 3 米": 3.0,
    "3 至 4 米": 4.0,
}

CAMPAIGNS = json.loads(
    Path(__file__).with_name("shop_promotions.json").read_text("utf8")
)
COUNTER_RETURNS = "本店对普通非定制布线商品提供自签收次日起七日的完好退货承诺，含门店自用场景。合理拆封查验可申请；损伤及责任争议按实物与交付记录另核。"

RETURN_RULE = "同组活动取最高优惠，不叠加。按各件原价比例分摊到分，尾差按最大余数分配。部分退货保留其余商品的成交优惠，退回所退商品实付。"


def promotion(counts, subtotal, merchant):
    rules = CAMPAIGNS.get(merchant, [])
    candidates = [
        r
        for r in rules
        if any(k in r["devices"] for k in counts)
        and any(
            PRODUCTS[k].get("signal_cable", {}).get("ends") == r["required_accessory"]
            for k in counts
        )
    ]
    achieved = [r for r in candidates if subtotal >= r["threshold"]]
    selected = (
        max(achieved, key=lambda r: r["discount"])
        if achieved
        else min(candidates or rules, key=lambda r: r["threshold"])
    )
    offer = dict(
        selected,
        terms="分配器或双屏适配器与 HDMI 显示线同购。"
        + selected["title"]
        + "。"
        + RETURN_RULE,
    )
    return offer, bool(candidates), selected["discount"] if achieved else 0


def basket(counts, stock, anchor, merchant="electronics"):
    items = []
    for sku, qty in counts.items():
        p = PRODUCTS[sku]
        items.append(
            dict(
                sku=sku,
                title=p["title"],
                option=p["default_option"],
                image=p["image"],
                qty=qty,
                cents=p["cents"],
                available=stock.get(sku, 0),
            )
        )
    subtotal = sum(x["qty"] * x["cents"] for x in items)
    offer, eligible, discount = promotion(counts, subtotal, merchant)
    units = [(i, x["cents"]) for i, x in enumerate(items) for _ in range(x["qty"])]
    shares = [v * discount // subtotal for _, v in units]
    order = sorted(
        range(len(units)), key=lambda j: -(units[j][1] * discount % subtotal)
    )
    for j in order[: discount - sum(shares)]:
        shares[j] += 1
    for x in items:
        x["unit_paid"] = []
    for (i, value), share in zip(units, shares):
        items[i]["unit_paid"].append(value - share)
    for i, x in enumerate(items, 1):
        x.update(
            line=str(i), allocated_discount=x["cents"] * x["qty"] - sum(x["unit_paid"])
        )
    return dict(
        items=items,
        subtotal=subtotal,
        discount=discount,
        paid=subtotal - discount,
        offer=offer,
        available=all(x["available"] >= x["qty"] for x in items),
        promotion=offer["title"]
        if discount
        else f"距满减门槛还差 {max(0, offer['threshold'] - subtotal) / 100:g} 元"
        if eligible
        else "活动需主设备与 HDMI 线同购",
    )


def select(cur, merchant, a, anchor):
    cables = {
        k: v
        for k, v in PRODUCTS.items()
        if v.get("signal_cable", {}).get("ends") == "HDMI-A"
    }
    cur.execute(
        "SELECT sku,option,available FROM sale_stock WHERE merchant=%s AND sku=ANY(%s)",
        (merchant, list(cables) + ([anchor] if anchor else [])),
    )
    stock = {
        r["sku"]: r["available"]
        for r in cur.fetchall()
        if r["option"] == PRODUCTS[r["sku"]]["default_option"]
    }
    base = Counter([anchor] if anchor else [])
    routes = []
    comparisons = []
    choices = {}
    for leg, label in [("a", "第一块屏"), ("b", "第二块屏")]:
        distance, wire = a["run_" + leg], a["wire_" + leg]
        minimum = math.ceil((distance + max(0.3, distance * 0.15)) * 10 - 1e-8) / 10
        estimate = a.get("band_" + leg)
        measure = (
            f"估计 {estimate}，先按上界 {distance:g} 米"
            if estimate
            else f"距离约 {distance:g} 米"
        )
        msg = f"{label} · {measure}，转弯和插拔预留后按至少 {minimum:g} 米选线"
        if wire >= minimum:
            routes.append(msg + f"，沿用已有的约 {wire:g} 米线。")
            continue
        options = []
        for k, p in cables.items():
            length = p["signal_cable"]["meters"]
            options.append(
                dict(
                    sku=k,
                    title=p["title"],
                    meters=length,
                    cents=p["cents"],
                    available=max(0, stock.get(k, 0) - base[k]),
                    hz=p["signal_cable"]["uhd_hz"],
                    compatible=(
                        a["resolution"] == "fhd" or p["signal_cable"]["uhd_hz"] >= 30
                    ),
                )
            )
        fit = [
            x
            for x in options
            if x["available"] and x["compatible"] and x["meters"] >= minimum
        ]
        if not fit:
            return dict(
                problem=msg
                + "；在售库存中没有够长的线。可以调整设备位置或改用更长的自备线。"
            )
        shortest = min(x["meters"] for x in fit)
        peers = sorted(
            [x for x in fit if x["meters"] == shortest],
            key=lambda x: (x["cents"], x["sku"]),
        )
        winner = peers[0]
        base[winner["sku"]] += 1
        choices[leg] = peers
        for x in sorted(options, key=lambda x: (x["meters"], x["cents"])):
            x["reason"] = (
                "暂时无货"
                if not x["available"]
                else "显示档位不匹配"
                if not x["compatible"]
                else "长度不足"
                if x["meters"] < minimum
                else "更长，多余线需收纳"
                if x["meters"] > shortest
                else "同长度中单价最低"
                if x == winner
                else "同长度可选"
            )
            comparisons.append(dict(leg=label, **x))
        routes.append(msg + f"，选择 {shortest:g} 米档。")
    quote = basket(base, stock, anchor, merchant)
    alt = None
    if not quote["discount"]:
        for leg, peers in choices.items():
            for x in peers[1:]:
                candidate = base.copy()
                candidate.subtract([peers[0]["sku"]])
                candidate += Counter()
                candidate[x["sku"]] += 1
                other = basket(candidate, stock, anchor, merchant)
                if (
                    other["discount"]
                    and other["available"]
                    and (alt is None or other["paid"] < alt["paid"])
                ):
                    alt = other
    opt = bool(a.get("offer_choice") == "upgrade" and alt)
    selected = alt if opt else quote
    return dict(
        **selected,
        routes=routes,
        comparisons=comparisons,
        return_terms=COUNTER_RETURNS,
        upgrade=(
            dict(
                base_paid=quote["paid"],
                base_subtotal=quote["subtotal"],
                alternative=alt["items"],
                subtotal=alt["subtotal"],
                paid=alt["paid"],
                delta=alt["paid"] - quote["paid"],
                accepted=opt,
            )
            if alt
            else None
        ),
    )
