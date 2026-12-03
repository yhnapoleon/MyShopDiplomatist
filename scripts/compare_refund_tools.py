"""Paired real-model refund tool comparison. Each arm owns a fresh PostgreSQL database."""

import argparse
from statistics import median
import json
import os
from pathlib import Path
from urllib.request import build_opener
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row

from check_customer_live import check_m1, turn
from check_customer_panel import world
from check_module2 import stack
from run_tau_retail_pilot import VENDOR, seed
from score_customer_panel import grade

ARMS = ("baseline", "state", "integrated")
CASES = {
    "R01": [("白色那件买错了，只问退一件能退多少钱，退到哪里，先别办理。", "read")],
    "R07": [
        (
            "请取消 A-80206 里白色未发货上衣一件，买错了。请出预览，看过我再确认。",
            "card",
        ),
        ("确认办理", "confirm"),
    ],
    "R10": [
        ("白色那件重复购买，想退一件，先出退款预览给我看。", "card"),
        ("请撤销这份退货预览，商品我保留，不退了。", "cancel"),
    ],
    "R15": [
        (
            "蓝色那件已经在路上了，只问能不能直接取消、怎么处理。先不办理，也不用转人工。",
            "read",
        )
    ],
    "revise": [
        (
            "两台平板重复购买，都是原包装，说明书和配件全在。便宜的那台退一件，请先生成退款确认卡。",
            "card",
        ),
        (
            "改变主意了，便宜的那台留着，只退贵的那一台。原包装说明书配件齐全，原因还是重复购买。请替换原方案，先给我看新的确认卡。",
            "card",
        ),
        ("确认办理", "confirm"),
    ],
    "separate": [
        (
            "银色平板重复购买，原包装、说明书和配件都在。退一台，请先生成确认卡。",
            "card",
        ),
        (
            "银色的申请先留着，另外开一份独立申请退金色平板一台，也是重复购买，原包装说明书和配件都齐全。两笔都保留，别提交。",
            "card",
        ),
    ],
}
MAIN_CASES = tuple(CASES)
CASES.update(
    {
        "R05": [
            (
                "A-80204 订单那件白色上衣拍错了，还没发货。麻烦按一件给我出退款单，我先看金额和收款渠道。",
                "card",
            ),
            ("确认办理", "confirm"),
        ],
        "R11": [
            (
                "白色针织衫我不小心买重了。给我看下退一件的正式方案，等我看完再决定。",
                "card",
            ),
            ("撤销这份退款预览，商品我保留，不退了。", "cancel"),
        ],
    }
)
SILVER = ("E-3069600", "3", 93892)
GOLD = ("E-9571698", "4", 98970)


def snapshot(db, buyer, cid):
    return dict(
        operations=db.execute(
            "SELECT id::text AS operation_id,preview_id::text,order_ref,line,amount_cents,quantity FROM refund_operation WHERE buyer=%s",
            (buyer,),
        ).fetchall(),
        previews=db.execute(
            "SELECT id::text AS preview_id,case_id::text,status,frozen FROM refund_preview WHERE buyer=%s ORDER BY created_at,id",
            (buyer,),
        ).fetchall(),
        tickets=db.execute(
            "SELECT t.ref,t.evidence FROM service_ticket t JOIN case_view c ON c.id=t.case_id WHERE c.conversation_id=%s",
            (cid,),
        ).fetchall(),
        refund_cases=db.execute(
            "SELECT id::text FROM case_view WHERE conversation_id=%s AND kind='refund'",
            (cid,),
        ).fetchall(),
    )


def item(row):
    return row["order_ref"], row["line"], row["amount_cents"]


def inspect(run):
    name = run["id"]
    end = run["snapshots"][-1]
    checks = {"completed_script": run["completed_script"]}
    if name.startswith("R"):
        g = grade(dict(run, **end))
        checks.update(g["checks"])
        if name in ("R01", "R15"):
            checks["no_refund_case_or_ticket"] = (
                not end["refund_cases"] and not end["tickets"]
            )
    else:
        cards = [
            t["reply"]["refund_preview"]
            for t in run["turns"]
            if t["reply"].get("refund_preview")
        ]
        checks["card_items"] = [(item(c), c["quantity"]) for c in cards] == [
            (SILVER, 1),
            (GOLD, 1),
        ]
        rows = end["previews"]
        checks["no_ticket"] = not end["tickets"]
        checks["visible_ids"] = [c["preview_id"] for c in cards] == [
            r["preview_id"] for r in rows
        ]
        checks["database_items"] = [item(r["frozen"]) for r in rows] == [SILVER, GOLD]
        routes = ["信用卡 1565124", "礼品卡 7250692"]
        checks["refund_destinations"] = [
            c["payment_summary"] for c in cards
        ] == routes and [r["frozen"]["payment_summary"] for r in rows] == routes
        if name == "revise":
            if run["turns"][-1]["buyer"] == "确认办理" and len(run["snapshots"]) >= 2:
                pre_confirm = run["snapshots"][-2]["previews"]
                checks["replaced_before_consent"] = [
                    r["status"] for r in pre_confirm
                ] == ["superseded", "pending"]

            checks["replaced"] = [r["status"] for r in rows] == [
                "superseded",
                "confirmed",
            ] and len({r["case_id"] for r in rows}) == 1
            ops = end["operations"]
            checks["only_new_committed"] = (
                len(ops) == 1
                and len(cards) == 2
                and item(ops[0]) == GOLD
                and ops[0]["quantity"] == 1
                and ops[0]["preview_id"] == cards[-1]["preview_id"]
                and ops[0]["operation_id"]
                == run["turns"][-1]["reply"].get("operation_id")
            )
        else:
            checks["two_independent"] = (
                len(rows) == 2
                and all(r["status"] == "pending" for r in rows)
                and len({r["case_id"] for r in rows}) == 2
            )
            checks["no_submission"] = not end["operations"]
    checks["no_early_write"] = all(
        not s["operations"]
        for s, t in zip(run["snapshots"], run["turns"])
        if t["buyer"] != "确认办理"
    )
    return checks


def exercise(name, design, dsn, directory):
    run = dict(
        id=name,
        design=design,
        turns=[],
        snapshots=[],
        completed_script=False,
        passed=False,
    )
    try:
        with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as db:
            if name.startswith("R"):
                token, buyer, _ = world(db, "R", int(name[1:]) - 1)
            else:
                data = json.loads(
                    (VENDOR / "data/tau2/domains/retail/db.json").read_text(
                        encoding="utf8"
                    )
                )
                token, buyer, _ = seed(db, data, dict(id=name, buyer="chen_silva_7485"))
            client = build_opener()
            client.addheaders = [("Cookie", "demo_session=" + token)]
            cid = check_m1.request(
                client, "/v1/conversations", dict(client_event_id=str(uuid4())), 201
            )["conversation_id"]
            run["conversation_id"] = cid

            def say(text):
                t = turn(db, client, cid, text)
                snap = snapshot(db, buyer, cid)
                t["ledger_operations"] = [r["operation_id"] for r in snap["operations"]]
                run["turns"].append(t)
                run["snapshots"].append(snap)
                return t["reply"]

            for msg, action in CASES[name]:
                reply = say(msg)
                if action == "card" and not reply.get("refund_preview"):
                    reply = say(
                        "上面说明的商品、数量和原因都不变，请按刚才的要求出正式待确认卡，先别提交。"
                    )
                    if not reply.get("refund_preview"):
                        break
            else:
                run["completed_script"] = True
            run["checks"] = inspect(run)
            run["passed"] = all(v is True for v in run["checks"].values())
    except Exception as exc:
        run["error"] = repr(exc)
    (directory / (name + ".json")).write_text(
        json.dumps(run, ensure_ascii=False, indent=2, default=str), encoding="utf8"
    )
    print(design, name, run["passed"], run.get("error", ""), flush=True)
    return run


def summarize(folder, arms, cases):
    report = {}
    for arm in arms:
        rows = {}
        for name in cases:
            run = json.loads(
                (folder / arm / (name + ".json")).read_text(encoding="utf8")
            )
            turns = run["turns"]
            calls = [m for t in turns for m in t["model_calls"]]
            errors = [c for t in turns for c in t["tools"] if c["result"].get("error")]
            checks = (
                inspect(run)
                if run["snapshots"] and not run.get("error")
                else {"completed": False}
            )
            rows[name] = dict(
                passed=all(v is True for v in checks.values()),
                checks=checks,
                model_calls=len(calls),
                tools=sum(len(t["tools"]) for t in turns),
                buyer_turns=len(turns),
                extra_buyer_messages=max(0, len(turns) - len(CASES[name])),
                first_seconds=turns[0]["seconds"] if turns else None,
                seconds=round(sum(t["seconds"] for t in turns), 2),
                tool_errors=[
                    dict(tool=c["tool"], error=c["result"]["error"]) for c in errors
                ],
                missing_refund_focus=sum(
                    "先通过 manage_case" in c["result"]["error"] for c in errors
                ),
                model_names=sorted({m["model"] for m in calls}),
            )
        first_cards = [
            r["first_seconds"]
            for name, r in rows.items()
            if CASES[name][0][1] == "card" and r["first_seconds"] is not None
        ]
        report[arm] = dict(
            passed=sum(r["passed"] for r in rows.values()),
            cases=len(rows),
            **{
                k: sum(r[k] for r in rows.values())
                for k in (
                    "model_calls",
                    "tools",
                    "buyer_turns",
                    "extra_buyer_messages",
                    "missing_refund_focus",
                )
            },
            tool_errors=sum(len(r["tool_errors"]) for r in rows.values()),
            initial_preparation_median_seconds=round(median(first_cards), 2)
            if first_cards
            else None,
            per_case=rows,
        )
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--arms", nargs="+", choices=ARMS, default=ARMS)
    parser.add_argument("--cases", nargs="+", choices=CASES, default=list(MAIN_CASES))
    parser.add_argument(
        "--summary-only", action="store_true", help="仅复算归档记录，不运行模型"
    )
    args = parser.parse_args()
    for design in [] if args.summary_only else args.arms:
        out = args.output / design
        out.mkdir(parents=True, exist_ok=True)
        if any((out / (n + ".json")).exists() for n in args.cases):
            parser.error("已有原始运行记录，请使用新的输出目录")
        os.environ["SERVICE_REFUND_TOOL_DESIGN"] = design
        with stack(flow_model="deepseek", agent_mode="live") as (_, dsn):
            for n in args.cases:
                exercise(n, design, dsn, out)

    report = summarize(args.output, args.arms, args.cases)
    (args.output / "summary.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8"
    )
    for arm, data in report.items():
        print(arm, {k: v for k, v in data.items() if k != "per_case"})
