"""Reserve the original variant and track a complaint's separate carrier journey."""

from fastapi import HTTPException
from .case_routing import order_number
from .parcel_advisor import start_route, next_scan


def options(cur, case_id, ticket):
    target = ticket["evidence"].get("complaint_target") or {}
    statement = ticket["evidence"].get("statement") or {}
    order = target.get("order_ref") or order_number(statement.get("text", ""))
    cur.execute(
        """SELECT l.line,l.order_ref,l.label,l.package,l.purchased_attributes
        FROM case_view v JOIN conversation c ON c.id=v.conversation_id
        JOIN order_line l ON (l.merchant,l.buyer)=(c.merchant,c.buyer)
        JOIN refund_line_terms f ON (f.merchant,f.buyer,f.order_ref,f.line)=(l.merchant,l.buyer,l.order_ref,l.line)
        WHERE v.id=%s AND v.kind='complaint' AND l.order_ref=%s AND f.fulfillment='delivered'
        AND (%s::text IS NULL OR l.line=%s) AND (%s::text IS NULL OR l.package=%s)
        AND l.purchased_attributes ? 'sku' AND EXISTS (SELECT FROM shipment_scan s
            WHERE (s.merchant,s.package)=(l.merchant,l.package) AND s.status LIKE '已签收%%')
        ORDER BY l.line""",
        (
            str(case_id),
            order,
            target.get("line"),
            target.get("line"),
            target.get("package"),
            target.get("package"),
        ),
    )
    return cur.fetchall()


def authorize(cur, case, ticket, actor, buyer, line):
    item = next((x for x in options(cur, case.id, ticket) if x["line"] == line), None)
    if not item:
        raise HTTPException(409, "请从投诉关联订单中选择已签收的原商品。")
    key = (actor["merchant"], buyer, item["order_ref"], line)
    cur.execute(
        "SELECT line FROM refund_line_terms WHERE (merchant,buyer,order_ref,line)=(%s,%s,%s,%s) FOR UPDATE",
        key,
    )
    cur.execute("SELECT line FROM complaint_replacement WHERE case_id=%s", (case.id,))
    if cur.fetchone():
        raise HTTPException(409, "本工单已登记补寄，请查看原办理记录。")
    cur.execute(
        """SELECT f.purchased_quantity -
        (SELECT count(*) FROM complaint_replacement r WHERE (r.merchant,r.buyer,r.order_ref,r.line)=(f.merchant,f.buyer,f.order_ref,f.line)) -
        (SELECT count(*) FROM refund_unit_claim u WHERE (u.merchant,u.buyer,u.order_ref,u.line)=(f.merchant,f.buyer,f.order_ref,f.line)) AS available
        FROM refund_line_terms f WHERE (merchant,buyer,order_ref,line)=(%s,%s,%s,%s)""",
        key,
    )
    if cur.fetchone()["available"] < 1:
        raise HTTPException(409, "原商品已登记补寄或退款。")
    facts = item["purchased_attributes"]
    cur.execute(
        """UPDATE sale_stock SET available=available-1 WHERE merchant=%s AND sku=%s
        AND option=%s AND available>0""",
        (actor["merchant"], facts["sku"], facts["option"]),
    )
    if not cur.rowcount:
        raise HTTPException(409, "原规格库存不足，请与买家协商其他方案。")
    cur.execute(
        """INSERT INTO complaint_replacement(case_id,merchant,buyer,order_ref,line,original_package)
        VALUES(%s,%s,%s,%s,%s,%s)""",
        (case.id, *key, item["package"]),
    )
    return f"{ticket['ref']} 已为{item['label']}登记补寄 1 件，等待仓库发货。"


def advance(cur, merchant, order, ref, action, expected_step):
    cur.execute(
        """SELECT r.* FROM complaint_replacement r JOIN service_ticket t USING(case_id)
        WHERE r.merchant=%s AND r.order_ref=%s AND t.ref=%s FOR UPDATE OF r""",
        (merchant, order, ref),
    )
    row = cur.fetchone()
    if not row:
        raise HTTPException(404, "本订单没有这笔补寄。")
    if row["step"] != expected_step or row["delivered"]:
        raise HTTPException(409, "补寄进度已更新，请刷新订单。")
    package = row["package"]
    delivered = False
    if action == "ship" and not package:
        package = "RP-" + ref.removeprefix("TK-")
        cur.execute(
            """INSERT INTO parcel VALUES(%s,%s,'运输中 · 已揽收',
            to_char(localtimestamp,'YYYY-MM-DD HH24:MI:SS'))""",
            (merchant, package),
        )
        start_route(cur, merchant, package)
    elif action == "scan" and package:
        delivered = next_scan(cur, merchant, package)
        if delivered:
            cur.execute(
                """UPDATE parcel SET status='已签收 · 收件人',
                scanned_at=to_char(clock_timestamp(),'YYYY-MM-DD HH24:MI:SS.USOF')
                WHERE merchant=%s AND package=%s""",
                (merchant, package),
            )
    else:
        raise HTTPException(409, "请按当前补寄进度办理。")
    cur.execute(
        """UPDATE complaint_replacement SET package=%s,step=step+1,delivered=%s,
        next_scan_at=CASE WHEN NOT %s THEN clock_timestamp()+interval '6 seconds' END WHERE case_id=%s""",
        (package, delivered, delivered, str(row["case_id"])),
    )
    return dict(package=package, step=expected_step + 1, delivered=delivered)


def scan_due(cur):
    cur.execute("""SELECT r.merchant,r.order_ref,t.ref,r.step FROM complaint_replacement r
        JOIN service_ticket t USING(case_id) WHERE r.next_scan_at <= now() AND NOT r.delivered
        ORDER BY r.next_scan_at LIMIT 20 FOR UPDATE OF r SKIP LOCKED""")
    for row in cur.fetchall():
        advance(cur, row["merchant"], row["order_ref"], row["ref"], "scan", row["step"])
