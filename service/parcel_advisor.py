"""Diagnose carrier events against the simulated merchant's lane contract."""

import re
from .advisor_catalog import check

LANES = {
    "apparel": [
        ("杭州仓", 120.16, 30.27, "仓库揽收", 0),
        ("嘉兴", 120.75, 30.75, "中转分拣", 8),
        ("上海", 121.47, 31.23, "到达转运中心", 10),
        ("浦东配送站", 121.55, 31.22, "到站派送", 6),
        ("收件点", 121.60, 31.20, "签收", 4),
    ],
    "electronics": [
        ("东莞仓", 113.75, 23.02, "仓库揽收", 0),
        ("深圳", 114.06, 22.55, "到达转运中心", 12),
        ("南山站", 113.93, 22.53, "到站派送", 8),
        ("收件点", 113.91, 22.51, "签收", 4),
    ],
}


def start_route(cur, shop, parcel):
    for i, (city, lon, lat, phase, sla) in enumerate(LANES[shop]):
        cur.execute(
            """INSERT INTO parcel_journey VALUES(%s,%s,%s,%s,%s,%s,%s,%s,
                       CASE WHEN %s=0 THEN localtimestamp END,NULL) ON CONFLICT DO NOTHING""",
            (shop, parcel, i, city, lon, lat, phase, sla, i),
        )


def next_scan(cur, shop, parcel):
    cur.execute(
        """UPDATE parcel_journey SET observed_at=localtimestamp WHERE merchant=%s AND package=%s AND step=(
                  SELECT min(step) FROM parcel_journey WHERE merchant=%s AND package=%s AND observed_at IS NULL)
                  RETURNING phase,city""",
        (shop, parcel, shop, parcel),
    )
    node = cur.fetchone()
    if not node or node["phase"] == "签收":
        return True
    cur.execute(
        "UPDATE parcel SET status=%s, scanned_at=to_char(localtimestamp,'YYYY-MM-DD HH24:MI:SS') WHERE merchant=%s AND package=%s",
        (node["phase"] + " · " + node["city"], shop, parcel),
    )
    return False


def followup(cur, conv, order, parcel, kind, detail):
    cur.execute(
        """INSERT INTO service_followup(merchant,buyer,order_ref,parcel,kind,detail,conversation_id)
       VALUES(%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(merchant,buyer,order_ref,parcel,kind) DO UPDATE SET
       detail=CASE WHEN service_followup.status='待处理' THEN excluded.detail ELSE service_followup.detail END RETURNING id,status""",
        (conv["merchant"], conv["buyer"], order, parcel, kind, detail, conv["id"]),
    )
    return cur.fetchone()


# Merchant lane targets in hours, distinct from the SLA between successive scans.
STATION_TARGETS={"electronics":{"东莞仓":4,"深圳":6,"南山站":2},"apparel":{"杭州仓":4,"嘉兴":6,"上海":6,"浦东配送站":2}}


def station_time(node,next_node,target):
    at=node["observed_at"];out=node.get("departed_at")
    info=dict(dwell=None,holding=None,departed=None,dwell_sla=target,dwell_state=None)
    if not at or target is None:
        return info
    if out and out>=at:
        h=(out-at).total_seconds()/3600
        return dict(info,dwell=round(h,2),departed=out.isoformat(timespec="minutes"),dwell_state="站内超时" if h>target else "站内正常")
    if next_node and not next_node["observed_at"]:
        h=max(0,(node["checked_at"]-at).total_seconds()/3600)
        return dict(info,holding=round(h,2),dwell_state="超出站内目标，待核离站扫描" if h>target else "等待离站扫描")
    return dict(info,dwell_state="缺少离站时间，无法判定本站停留")


def diagnose(cur, conv, order, text, *, register_followup=True):
    cur.execute(
        """SELECT DISTINCT l.order_ref,c.package,p.status FROM order_line l
      LEFT JOIN tracked_order_parcel c USING(merchant,buyer,order_ref,line)
      LEFT JOIN parcel p ON p.package=c.package AND p.merchant=c.merchant
      WHERE l.merchant=%s AND l.buyer=%s AND l.order_ref=%s ORDER BY c.package""",
        (conv["merchant"], conv["buyer"], order),
    )
    packs = cur.fetchall()
    if not packs:
        from .scope_trace import unresolved_parcel
        msg="请从我的订单里选择要查询的订单。"
        return {"text":msg,"decision":unresolved_parcel(order,packs,msg)}
    urgent = bool(
        re.search("急用|很急|加急|尽快|着急|赶着|急需|急着|赶时间", text)
    ) and not re.search("不急|不用加急", text)
    remind = bool(
        re.search("催发货|催一下|催单|催快递|催促|帮我催", text)
    ) and not re.search("不要催|不用催", text)
    routes = []
    checks = []
    messages = []
    notices = []
    all_packs = packs
    checked_objects = {}
    mentioned = {m.upper() for m in re.findall(r"(?<![A-Z0-9])(?:RP|P|E)-\d+",text,re.I)} - {order}
    if mentioned:
        packs = [p for p in packs if p["package"] in mentioned]
        if {p["package"] for p in packs} != mentioned:
            from .scope_trace import unresolved_parcel
            msg="请求中有包裹不在所选订单中，请核对单号。"
            return {"text":msg,"decision":unresolved_parcel(order,all_packs,msg)}
    cur.execute("""SELECT x.package,l.label,x.quantity FROM tracked_order_parcel x JOIN order_line l USING(merchant,buyer,order_ref,line)
        WHERE x.merchant=%s AND x.buyer=%s AND x.order_ref=%s ORDER BY x.package,l.line""",(conv["merchant"],conv["buyer"],order))
    contents={}
    for item in cur.fetchall():
        contents.setdefault(item["package"],[]).append(item["label"]+(f" × {item['quantity']}" if item["quantity"] else ""))
    for p in packs:
        parcel = p["package"] or ""
        if not parcel:
            messages.append(f"{order} 尚未发货，发货安排由店铺仓库负责。")
            checks.append(
                check(
                    "是否发货",
                    "LOG-1",
                    "没有包裹单号时向店铺仓库催发。",
                    order,
                    "等待出库",
                )
            )
        else:
            cur.execute(
                """SELECT *,localtimestamp AS checked_at FROM parcel_journey WHERE merchant=%s AND package=%s ORDER BY step""",
                (conv["merchant"], parcel),
            )
            nodes = cur.fetchall()
            legs = []
            previous = None
            waiting = False
            delayed = False
            for idx,n in enumerate(nodes):
                at = n["observed_at"]
                hours = None
                if previous and not waiting:
                    hours = round(
                        ((at or n["checked_at"]) - previous).total_seconds() / 3600, 2
                    )
                late = hours is not None and hours > n["sla_hours"]
                state = "已到达" if at else "尚未开始" if waiting else "等待扫描"
                if hours is not None and not late:
                    state = "时效正常 · 已到达" if at else "正常等待扫描"
                if late:
                    state = "延误后到达" if at else "当前超时"
                if late and not at:
                    delayed = True
                legs.append(
                    dict(
                        city=n["city"],
                        lon=n["lon"],
                        lat=n["lat"],
                        phase=n["phase"],
                        at=at.isoformat(timespec="minutes") if at else None,
                        hours=hours,
                        **station_time(n,nodes[idx+1] if idx+1<len(nodes) else None,STATION_TARGETS.get(conv['merchant'],{}).get(n['city'])),
                        sla=n["sla_hours"],
                        state=state,
                        reason=n["reason"] or ("承运商尚未说明原因" if late else ""),
                    )
                )
                if not at:
                    waiting = True
                previous = at
            if not nodes:
                cur.execute(
                    """SELECT status,scanned_at FROM shipment_scan WHERE merchant=%s AND package=%s ORDER BY scanned_at""",
                    (conv["merchant"], parcel),
                )
                from datetime import datetime

                for n in cur.fetchall():
                    at = datetime.fromisoformat(n["scanned_at"])
                    legs.append(
                        dict(
                            city=n["status"],
                            phase="承运商扫描",
                            at=n["scanned_at"],
                            hours=round((at - previous).total_seconds() / 3600, 2)
                            if previous
                            else None,
                            sla=None,
                            state="已记录",
                            reason="此线路未提供分段时限",
                            lon=None,
                            lat=None,
                        )
                    )
                    previous = at
            routes.append({"parcel": parcel, "items":contents.get(parcel,[]), "legs": legs})
            messages.append(
                f"{parcel}：{p['status']}。"
                + ("超过该路段的约定时限。" if delayed else "")
            )
            checks.append(
                check(
                    "运输时效",
                    "LOG-2",
                    "逐段以承运商扫描间隔核对线路约定时限；原因只采用承运商记录。",
                    parcel + " · " + (p["status"] or "缺少扫描"),
                    "通知店铺联系承运商" if delayed else "查看分段记录",
                )
            )
            checked_objects[len(checks)-1]=[parcel]
            if delayed:
                if register_followup: notices.append(
                    followup(cur, conv, order, parcel, "物流异常", messages[-1])
                )
        if (urgent or remind) and "签收" not in (p["status"] or ""):
            kind = "急件标记" if urgent else ("催发货" if not parcel else "催配送")
            notices.append(followup(cur, conv, order, parcel, kind, text))
            messages.append(
                f"{kind}已关联{parcel or order}，店铺跟进状态：{notices[-1]['status']}。"
            )
    reply = dict(
        text=" ".join(messages),
        decision=dict(
            title="物流诊断",
            order=order,
            checks=checks,
            routes=routes,
            followups=[f"跟进单 F-{n['id']} · {n['status']}" for n in notices],
        ),
    )

    from .scope_trace import observed, trace
    objects=[observed(p["package"],p["package"]+" · "+(p["status"] or "等待扫描"),"parcel") for p in all_packs if p["package"]]
    unit="parcel" if objects else "order"
    if not objects:
        objects=[observed(order,order,unit)]
    chosen=[p["package"] for p in packs if p["package"]] if unit=="parcel" else [order]
    trace(reply["decision"],context=order,objects=objects,unit=unit,selected=chosen,
          per_check=checked_objects,phase="已关联跟进单" if notices else "已查询",
          conclusion="。".join(messages),receipts=[{"label":"履约跟进单","value":f"F-{n['id']}"} for n in notices])
    return reply
