"""Run the frozen independent buyer goals against the normal local customer endpoint."""

import argparse
import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.request import build_opener
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from check_customer_live import ROOT, check_m1, turn
from check_module2 import stack
from compare_refund_tools import snapshot
from service import customer_model

PLAN = ROOT / "research/customer_holdout_01.json"
OUT = ROOT / "output/llm-service/customer-holdout-01"


def seed(db, case):
    n = int(case["id"][1:]) + (50 if case["id"].startswith("D") else 0)
    buyer = "holdout-" + case["id"]
    token = uuid4().hex
    db.execute(
        "INSERT INTO demo_session(token,merchant,buyer,expires_at) VALUES (%s,'electronics',%s,now()+interval '2 hours')",
        (token, buyer),
    )
    orders = [f"E-{940000 + n * 10 + i}" for i in range(3)]
    rows = [
        (0, "1", "绿色收纳包", "绿色", [4360], "青石桥站", {}),
        (0, "2", "银色阅读灯", "银色", [12570], None, {}),
        (1, "1", "绿色收纳包", "绿色", [5300], "松林站", {}),
        (
            1,
            "2",
            "雾蓝折叠键盘",
            "雾蓝色",
            [6341, 6037],
            None,
            {"connection": "Bluetooth"},
        ),
        (2, "1", "桌面支架", "黑色", [4890], None, {}),
        (2, "2", "旅行鼠标", "白色", [4890], None, {}),
    ]
    for i, line, label, color, prices, station, attrs in rows:
        order = orders[i]
        package = "P-" + order[2:] if station else None
        if station:
            db.execute(
                "INSERT INTO parcel VALUES ('electronics',%s,%s,to_char(current_date,'YYYY-MM-DD')||' 09:10')",
                (package, "派送中 · " + station),
            )
        db.execute(
            """INSERT INTO order_line(merchant,buyer,order_ref,line,label,color,placed_at,variant,package,purchased_attributes)
            VALUES('electronics',%s,%s,%s,%s,%s,current_date-2,%s,%s,%s)""",
            (
                buyer,
                order,
                line,
                label,
                color,
                "hold-" + str(i) + line,
                package,
                Jsonb(attrs),
            ),
        )
        db.execute(
            """INSERT INTO refund_line_terms(merchant,buyer,order_ref,line,purchased_quantity,unit_cents,currency,fulfillment,payment_summary)
            VALUES('electronics',%s,%s,%s,%s,%s,'CNY',%s,'模拟钱包')""",
            (
                buyer,
                order,
                line,
                len(prices),
                prices,
                "shipped" if station else "unshipped",
            ),
        )
    return token, buyer, orders


def capture(db, buyer, cid):
    data = snapshot(db, buyer, cid)
    for row in data["previews"]:
        row["frozen"] = {
            k: row["frozen"].get(k)
            for k in (
                "order_ref",
                "line",
                "quantity",
                "amount_cents",
                "payment_summary",
            )
        }
    for row in data["tickets"]:
        row["target"] = row.pop("evidence").get("complaint_target")
    data["funds"] = db.execute(
        "SELECT id::text,status,after_sale_status,funds_status FROM refund_operation WHERE buyer=%s",
        (buyer,),
    ).fetchall()
    data["memory"] = db.execute(
        "SELECT field,value FROM buyer_memory WHERE buyer=%s", (buyer,)
    ).fetchall()
    return data


def save(path, value):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str), "utf8")
    tmp.replace(path)


def exercise(spec, trial, dsn, out):
    path = out / (spec["id"] + ".json")
    run = dict(
        id=spec["id"],
        trial=trial,
        plan_sha256=hashlib.sha256(PLAN.read_bytes()).hexdigest(),
        turns=[],
        buyer_calls=[],
        snapshots=[],
        stop="turn_limit",
    )
    try:
        with psycopg.connect(dsn, row_factory=dict_row, autocommit=True) as db:
            token, buyer, orders = seed(db, spec)
            run["orders"] = orders
            client = build_opener()
            client.addheaders = [("Cookie", "demo_session=" + token)]
            cid = check_m1.request(
                client, "/v1/conversations", dict(client_event_id=str(uuid4())), 201
            )["conversation_id"]
            run["cid"] = cid
            history = [
                dict(
                    role="system",
                    content="你是买家，用自然中文分轮实现下面的个人目标。每次只说当下要说的话，按实际看见的回复与卡片推进，不提前透露下一步。你不知道系统单号、价格、工具或内部政策。除非目标里写明，不自行改变主意。若收到清楚的答复且所有步骤结束，只回复 DONE。客服问实情可据目标回答；资料未知就说不知道。只在你确实同意时按界面提示确认。目标："
                    + spec["goal"],
                )
            ]
            for _ in range(8):
                msg, receipt = customer_model.complete(history, temperature=0.4)
                text = msg["content"].strip()
                run["buyer_calls"].append(dict(text=text, receipt=receipt))
                if text.rstrip("。.!！") == "DONE":
                    run["stop"] = "buyer_done"
                    break
                t = turn(db, client, cid, text)
                run["turns"].append(t)
                run["snapshots"].append(capture(db, buyer, cid))
                public = t["reply"]
                visible = {
                    k: public[k]
                    for k in ("text", "decision", "ticket_ref", "operation_id")
                    if public.get(k)
                }
                if public.get("refund_preview"):
                    q = public["refund_preview"]
                    visible["页面预览"] = {
                        k: q.get(k)
                        for k in (
                            "order_ref",
                            "label",
                            "quantity",
                            "amount_cents",
                            "payment_summary",
                        )
                    }
                history.extend(
                    [
                        dict(role="assistant", content=text),
                        dict(
                            role="user", content=json.dumps(visible, ensure_ascii=False)
                        ),
                    ]
                )
                save(path, run)
            run["final"] = capture(db, buyer, cid)
    except Exception as exc:
        run["stop"] = "error"
        run["error"] = repr(exc)
    save(path, run)
    print(
        trial,
        spec["id"],
        run["stop"],
        len(run["turns"]),
        run.get("error", ""),
        flush=True,
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("trial", type=int, choices=(1, 2, 3))
    p.add_argument("--only", nargs="+")
    p.add_argument("--output", type=Path, default=OUT)
    args = p.parse_args()
    plan = json.loads(PLAN.read_text("utf-8-sig"))
    specs = [
        c
        for c in plan["cases"]
        if (args.trial == 1 or c["repeat"]) and (not args.only or c["id"] in args.only)
    ]
    out = args.output / f"trial-{args.trial}"
    out.mkdir(parents=True, exist_ok=True)
    if not specs or any((out / (s["id"] + ".json")).exists() for s in specs):
        raise SystemExit("没有可运行的目标或已有记录，请保留原始记录。")
    os.environ["SERVICE_REFUND_TOOL_DESIGN"] = "integrated"
    with (
        stack(flow_model="deepseek", agent_mode="live") as (_, dsn),
        ThreadPoolExecutor(max_workers=3) as pool,
    ):
        list(pool.map(lambda spec: exercise(spec, args.trial, dsn, out), specs))
