"""Build a two-display wiring plan from the buyer's equipment and the shop's stock."""

import json
from . import wiring_prices
from typing import Literal
from uuid import UUID

from fastapi import Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from .advisor_catalog import PRODUCTS
from .turns import owned, publish


DistanceBand = Literal[
    "1 米以内", "1 至 1.5 米", "1.5 至 2 米", "2 至 2.5 米", "2.5 至 3 米", "3 至 4 米"
]


class Equipment(BaseModel):
    band_a: DistanceBand | None = None
    band_b: DistanceBand | None = None
    model_config = ConfigDict(extra="forbid")
    offer_choice: Literal["basic", "upgrade"] | None = None
    mode: Literal["mirror", "extend"] | None = Field(
        None,
        description="两屏看同一内容选 mirror；外屏展示、内屏收银等独立任务选 extend",
    )
    host: Literal["hdmi", "dual", "mst", "unknown"] | None = None
    screen_a: Literal["hdmi", "other", "unknown"] | None = None
    screen_b: Literal["hdmi", "other", "unknown"] | None = None
    resolution: Literal["fhd", "uhd30", "higher", "unknown"] | None = None
    power: Literal["socket", "usb", "none"] | None = None
    usb_volts: float | None = Field(
        None, gt=0, le=60, description="实际可用的 USB 输出档位电压，伏"
    )
    usb_amps: float | None = Field(
        None, gt=0, le=10, description="在该电压下单口可提供的电流，安"
    )
    run_a: float | None = Field(
        None, gt=0, le=100, description="第一路沿桌边估计的大致距离（米）"
    )
    run_b: float | None = Field(
        None, gt=0, le=100, description="第二路沿桌边估计的大致距离（米）"
    )
    wire_a: float | None = Field(
        None, ge=0, le=100, description="留给第一路的可用 HDMI 公对公线米数，无线为0"
    )
    wire_b: float | None = Field(
        None,
        ge=0,
        le=100,
        description="留给第二路的另一根可用 HDMI 公对公线米数，无线为0",
    )


class Revision(BaseModel):
    revision: int = Field(ge=1)


class Answer(Revision):
    answers: Equipment


def field(key, label, **choices):
    return dict(
        key=key,
        label=label,
        choices=choices,
        **({"ranges": wiring_prices.DISTANCE_BANDS} if key.startswith("run_") else {}),
    )


ports = dict(hdmi="有标准 HDMI 输入", other="只有其他接口", unknown="我还得看一眼")
stages = [
    (
        "画面用途",
        "两块屏打算放同一幅画面，还是想一边放资料、一边做别的事？",
        [
            field(
                "mode",
                "两块屏显示什么",
                mirror="两边看同一画面",
                extend="两边做不同的事",
            )
        ],
    ),
    (
        "电脑输出",
        "信号从电脑出来。看一下机身上能接显示器的口，哪一项最接近？",
        [
            field(
                "host",
                "电脑可用的视频输出",
                hdmi="一个标准 HDMI 口",
                dual="两个可同时输出的 HDMI 口",
                mst="Windows USB-C 视频口，支持 MST",
                unknown="不知道这个口叫什么",
            )
        ],
    ),
    (
        "屏幕输入",
        "再看两块屏的背面或侧面，每块有没有标 HDMI 或 HDMI IN 的口？",
        [
            field("screen_a", "第一块屏", **ports),
            field("screen_b", "第二块屏", **ports),
        ],
    ),
    (
        "显示档位",
        "两块屏都能用的档位选哪个？可以在显示设置里看分辨率和刷新率。",
        [
            field(
                "resolution",
                "共同支持、准备使用的档位",
                fhd="1080p / 60 Hz",
                uhd30="4K / 30 Hz",
                higher="需要 4K / 60 Hz 或更高",
                unknown="还没查到",
            )
        ],
    ),
    (
        "分配器供电",
        "分配器需要单独供电，电脑旁边能插一个小电源吗？",
        [
            field(
                "power",
                "电脑旁可用的供电",
                socket="有空闲交流插座",
                usb="只有 USB 供电口",
                none="附近没有电源",
            )
        ],
    ),
    (
        "现场走线",
        "从电脑沿桌边到两块屏，各大约多远？估个数就行。手头如果有 HDMI 线，也填大概长度；没有填 0。我会留出转弯和插拔余量，帮你查货。",
        [
            field("run_a", "第一块屏大约距离（米）"),
            field("wire_a", "留给第一块屏的线（米）"),
            field("run_b", "第二块屏大约距离（米）"),
            field("wire_b", "留给第二块屏的另一根线（米）"),
        ],
    ),
]


USB_FIELDS = [
    field("usb_volts", "单口输出电压（V）"),
    field("usb_amps", "该电压下单口可用电流（A）"),
]


def saved(cur, cid):
    cur.execute(
        "SELECT revision,answers,quoted FROM display_solution_plan WHERE conversation_id=%s",
        (cid,),
    )
    return cur.fetchone()


def describe(answers):
    labels = []
    for _, _, fields in stages:
        for f in fields:
            key = f["key"]
            if key in answers and not (
                key == "power" and answers.get("host") not in (None, "hdmi")
            ):
                v = answers[key]
                labels.append(
                    f["label"]
                    + " · "
                    + (
                        (
                            answers.get("band_" + key[-1])
                            if key.startswith("run_")
                            else None
                        )
                        or f["choices"].get(v, str(v))
                    )
                )
    if answers.get("power") == "usb" or "power" not in answers:
        labels.extend(
            f["label"] + " · " + str(answers[f["key"]])
            for f in USB_FIELDS
            if f["key"] in answers
        )
    return labels


def assess(cur, merchant, answers):
    a = answers
    card = dict(answers=a, known=describe(a), steps=[s[0] for s in stages])
    for i, (title, question, fields) in enumerate(stages):
        if i == 4 and a["host"] != "hdmi":
            continue
        current = dict(card, stage=i, title=title, question=question, fields=fields)
        if any(f["key"] not in a for f in fields):
            return current
        reason = None
        if i == 1 and a["host"] == "unknown":
            reason = "先看电脑侧面：HDMI 是扁梯形，USB-C 是圆角椭圆。USB-C 还需核实视频输出能力，查到型号后可以继续。"
        if i == 1 and a["mode"] == "extend" and a["host"] == "hdmi":
            reason = "单个 HDMI 口接一分二只能复制。要显示不同桌面，需要另一条独立视频输出；请再看电脑有没有第二个可用视频口。"
        if i == 2 and any(a[k] != "hdmi" for k in ("screen_a", "screen_b")):
            reason = "这两套接法的屏幕端都是标准 HDMI。请先看另一组输入或查屏幕型号；只有 DP、VGA 或 USB-C 时需另选相应转换方案。"
        if i == 3 and a["resolution"] in ("higher", "unknown"):
            reason = "这份方案只核验到两路 1080p60 或 4K30。若一定要更高刷新率，请保留这个要求另选设备。"
        if i == 4 and a["power"] == "usb":
            supply = dict(current, title="USB 电源规格", fields=USB_FIELDS)
            if any(a.get(f["key"]) is None for f in USB_FIELDS):
                return dict(
                    supply,
                    question="看一下充电头 Output 那一行：和随附 USB 供电线相接的单口，5 V 档标了多少 A？找不到铭牌也可以改用随盒电源接插座。",
                )
            if a["usb_volts"] != 5 or a["usb_amps"] < 2:
                return dict(
                    supply,
                    blocked=True,
                    question="按随附电源的 5 V / 2 A 规格核对，这个档位不能确认适用。可以换用有 5 V、至少 2 A 单口输出的电源，或改用随盒电源接插座。",
                )
        if i == 4 and a["power"] == "none":
            reason = "这款配有 5 V / 2 A 电源和供电线。现有供电条件尚不能确认能带动分配器；可改放到插座旁再量线。"
        if reason:
            return dict(current, question=reason, blocked=True)
    anchor = {"hdmi": "st122hd4ku", "mst": "usbc-msth2", "dual": None}[a["host"]]
    connect = {
        "hdmi": "电脑 HDMI → 分配器自带输入头 → 两路 HDMI 输出；随附电源插交流插座。",
        "mst": "电脑支持 MST 的 USB-C 视频口 → 双 HDMI 适配器 → 两块屏。",
        "dual": "电脑的两个 HDMI 输出各接一块屏，在系统显示设置中选择复制或扩展。",
    }[a["host"]]
    if a["host"] == "hdmi" and a["power"] == "usb":
        connect = "电脑 HDMI → 分配器自带输入头 → 两路 HDMI 输出；随附 USB 供电线接已核实的 5 V 单口电源。"
    priced = wiring_prices.select(cur, merchant, a, anchor)
    if priced.get("problem"):
        return dict(current, question=priced["problem"], blocked=True)
    return dict(
        card,
        stage=6,
        title="双屏接线与购买清单",
        fields=[],
        question="按现场条件，这样接就可以。",
        quote=dict(
            **priced,
            connection=connect,
            title=("双屏镜像" if a["mode"] == "mirror" else "双屏扩展") + "布线组合",
        ),
    )


def buyer_summary(card):
    quote = card.get("quote")
    if not quote:
        return card["question"]
    parts = [quote["connection"], *quote["routes"]]
    if not quote["items"]:
        parts.append("现有设备已经够用，无需加购。")
    else:
        parts.extend(
            f"{x['title']} × {x['qty']}，{x['cents'] * x['qty'] / 100:g} 元"
            for x in quote["items"]
        )
        parts.append(
            f"商品合计 {quote['subtotal'] / 100:g} 元，优惠 {quote['discount'] / 100:g} 元，实付 {quote['paid'] / 100:g} 元。"
        )
    return "\n".join(parts)


def update(cur, conv, patch, expected=None):
    cid = conv["id"]
    cur.execute("SELECT order_ref FROM store_visit WHERE conversation_id=%s", (cid,))
    visit = cur.fetchone()
    if visit and visit["order_ref"]:
        raise HTTPException(409, "本单已经支付，可直接查看订单中的接线清单。")
    old = saved(cur, cid)
    if expected is not None and (not old or old["revision"] != expected):
        raise HTTPException(409, "方案已经更新，请使用最近一张卡。")
    answers = dict(old["answers"] if old else {})
    for leg in "ab":
        band = "band_" + leg
        length = "run_" + leg
        if patch.get(band):
            patch[length] = wiring_prices.DISTANCE_BANDS[patch[band]]
        elif length in patch:
            answers.pop(band, None)
    answers.update(patch)
    if not old or answers != old["answers"]:
        cur.execute(
            """INSERT INTO display_solution_plan(conversation_id,revision,answers) VALUES (%s,1,%s::jsonb)
            ON CONFLICT(conversation_id) DO UPDATE SET answers=excluded.answers,revision=display_solution_plan.revision+1 RETURNING revision""",
            (cid, json.dumps(answers)),
        )
        rev = cur.fetchone()["revision"]
    else:
        rev = old["revision"]
    card = assess(cur, conv["merchant"], answers)
    cur.execute(
        "UPDATE display_solution_plan SET quoted=%s::jsonb WHERE conversation_id=%s",
        (json.dumps(card.get("quote")), cid),
    )
    return dict(card, revision=rev)


def register(app, identity):
    @app.post("/v1/store/display-plans/{cid}/answers")
    def answer(cid: UUID, body: Answer, actor=Depends(identity)):
        with app.state.store.write() as cur:
            conv = owned(cur, cid, actor, lock=True)
            if conv["merchant"] != "electronics":
                raise HTTPException(404, "当前店铺没有双屏布线服务")
            patch = body.answers.model_dump(exclude_none=True)
            if not patch:
                raise HTTPException(422, "请选择要补充的条件")
            card = update(cur, conv, patch, body.revision)
            case_id = str(conv["active_case_id"])
            cur.execute("SELECT version FROM case_view WHERE id=%s", (case_id,))
            ver = cur.fetchone()["version"]
            publish(
                cur,
                cid,
                dict(
                    role="buyer",
                    shopping_action="select_offer" if "offer_choice" in patch else "provide_requirements",
                    text=(
                        "采用同长度优惠方案"
                        if patch.get("offer_choice") == "upgrade"
                        else "采用基础清单"
                    )
                    if "offer_choice" in patch
                    else "；".join(describe(patch)),
                ),
                infer_preferences=False,
            )
            seq = publish(
                cur,
                cid,
                dict(
                    role="agent",
                    text=buyer_summary(card),
                    case_id=case_id,
                    version=ver,
                    display_plan=card,
                    ui=dict(preset="display_plan"),
                ),
            )
            return dict(seq=seq)

    @app.post("/v1/store/display-plans/{cid}/checkout")
    def checkout(cid: UUID, body: Revision, actor=Depends(identity)):
        from .storefront import read

        with app.state.store.write() as cur:
            conv = owned(cur, cid, actor, lock=True)
            if conv["merchant"] != "electronics" or conv["buyer"].startswith("guest:"):
                raise HTTPException(403, "请登录数码店买家账号后结算")
            old = saved(cur, cid)
            if not old or old["revision"] != body.revision:
                raise HTTPException(409, "方案已更新，请核对当前报价。")
            visit = read(cur, cid)
            if visit and visit["order_ref"]:
                if (visit["shopping_brief"] or {}).get("solution"):
                    return dict(order_ref=visit["order_ref"])
                raise HTTPException(409, "本会话已有其他已付款订单")
            q = assess(cur, conv["merchant"], old["answers"]).get("quote")
            if not q or not q["items"]:
                raise HTTPException(409, "这份方案没有待购清单")
            shown = old["quoted"] or {}

            def signature(quote):
                return [
                    (x["sku"], x["qty"], x["unit_paid"]) for x in quote.get("items", [])
                ]

            if signature(shown) != signature(q):
                raise HTTPException(409, "货架或优惠已改变，请更新清单后再支付。")
            for x in sorted(q["items"], key=lambda x: x["sku"]):
                cur.execute(
                    """UPDATE sale_stock SET available=available-%s WHERE merchant=%s AND sku=%s AND option=%s AND available>=%s""",
                    (x["qty"], conv["merchant"], x["sku"], x["option"], x["qty"]),
                )
                if not cur.rowcount:
                    raise HTTPException(409, x["title"] + " 库存不足")
            cur.execute("SELECT nextval('demo_order_number') AS n")
            ref = "E-" + str(cur.fetchone()["n"])
            key = (conv["merchant"], conv["buyer"], ref)
            first = q["items"][0]
            snapshot = dict(
                title=q["title"],
                components=q["items"],
                connection=q["connection"],
                routes=q["routes"],
                promotion=q["promotion"],
                subtotal=q["subtotal"],
                discount=q["discount"],
                paid=q["paid"],
            )
            for item in q["items"]:
                snapshot_line = dict(
                    snapshot, sku=item["sku"], offer=q["offer"], line_pricing=item
                )
                cur.execute(
                    """INSERT INTO order_line(merchant,buyer,order_ref,line,label,color,placed_at,variant,purchased_attributes)
                    VALUES(%s,%s,%s,%s,%s,'标准',localtimestamp,%s,%s::jsonb)""",
                    (
                        *key,
                        item["line"],
                        item["title"],
                        item["sku"],
                        json.dumps(snapshot_line, ensure_ascii=False),
                    ),
                )
                cur.execute(
                    """INSERT INTO refund_line_terms(merchant,buyer,order_ref,line,purchased_quantity,unit_cents,currency,fulfillment,payment_summary)
                    VALUES(%s,%s,%s,%s,%s,%s,'CNY','unshipped','模拟钱包')""",
                    (*key, item["line"], item["qty"], item["unit_paid"]),
                )
            cur.execute("SELECT seq,clock_timestamp()::text AS paid_at FROM conversation WHERE id=%s", (cid,))
            checkout=cur.fetchone()
            brief = dict(
                checkout_seq=checkout["seq"], checkout_at=checkout["paid_at"],
                product=first["sku"],
                option=first["option"],
                purpose=q["title"],
                solution=q,
                equipment=old["answers"],
            )
            cur.execute(
                """INSERT INTO store_visit(conversation_id,product,option,quantity,order_ref,scenario,stock_reserved,shopping_brief)
              VALUES(%s,%s,%s,1,%s,'merchant_service',true,%s::jsonb) ON CONFLICT(conversation_id) DO UPDATE SET product=excluded.product,option=excluded.option,quantity=1,order_ref=excluded.order_ref,scenario=excluded.scenario,stock_reserved=true,shopping_brief=excluded.shopping_brief""",
                (
                    cid,
                    first["sku"],
                    first["option"],
                    ref,
                    json.dumps(brief, ensure_ascii=False),
                ),
            )
            return dict(order_ref=ref)
