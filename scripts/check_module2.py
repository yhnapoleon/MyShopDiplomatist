"""Verify buyer-visible refunds and the actual simulator commits in a fresh database per round."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Barrier
import time
from urllib.request import urlopen
from uuid import uuid4

import psycopg
from psycopg import sql

import check_m1

ROOT = Path(__file__).resolve().parents[1]


def stop(proc):
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
            capture_output=True,
            check=False,
        )
    else:
        proc.terminate()
    proc.wait(timeout=15)


@contextmanager
def stack(*, flow_model="off", agent_mode="legacy"):
    """The randomly named database and all spawned processes belong only to this run."""
    admin_dsn = os.getenv("MODULE2_TEST_ADMIN_DSN") or psycopg.conninfo.make_conninfo(
        dbname="postgres",
        host="127.0.0.1",
        port=55439,
        user="postgres",
        password=(ROOT / ".local/pg-password").read_text().strip(),
    )
    name = "module2_http_" + uuid4().hex
    with (
        psycopg.connect(admin_dsn, autocommit=True) as admin,
        TemporaryDirectory() as temp,
    ):
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        dsn = psycopg.conninfo.make_conninfo(admin_dsn, dbname=name)
        env = dict(os.environ, SERVICE_DATABASE_URL=dsn, PYTHONUTF8="1", SERVICE_TEST_FIXTURES="1", SERVICE_FLOW_MODEL=flow_model, SERVICE_AGENT_MODE=agent_mode)
        children = []
        with open(Path(temp) / "service.log", "w+", encoding="utf-8") as log:
            try:
                subprocess.run(
                    [sys.executable, "-m", "service.migrate"],
                    cwd=ROOT,
                    env=env,
                    check=True,
                )
                with socket.socket() as sock:
                    sock.bind(("127.0.0.1", 0))
                    port = sock.getsockname()[1]
                check_m1.ORIGIN = f"http://127.0.0.1:{port}"
                for args in (
                    [
                        "uvicorn",
                        "service.app:app",
                        "--host",
                        "127.0.0.1",
                        "--port",
                        str(port),
                    ],
                    ["service.refund_worker"],
                ):
                    children.append(
                        subprocess.Popen(
                            [sys.executable, "-m", *args],
                            cwd=ROOT,
                            env=env,
                            stdout=log,
                            stderr=subprocess.STDOUT,
                        )
                    )
                # A cold local BGE-M3 encoder loads and verifies 2.27 GB before readiness.
                deadline = time.monotonic() + 150
                while time.monotonic() < deadline:
                    if any(p.poll() is not None for p in children):
                        raise RuntimeError("Test service stopped before startup")
                    try:
                        with urlopen(check_m1.ORIGIN + "/openapi.json", timeout=0.3):
                            break
                    except OSError:
                        time.sleep(0.2)
                else:
                    raise TimeoutError("Test API startup")
                yield env, dsn
            except BaseException:
                log.flush()
                log.seek(0)
                print(log.read()[-6000:], file=sys.stderr)
                raise
            finally:
                for proc in reversed(children):
                    stop(proc)
                admin.execute(
                    sql.SQL("DROP DATABASE {} WITH (FORCE)").format(
                        sql.Identifier(name)
                    )
                )


def key(**body):
    return dict(client_event_id=str(uuid4()), **body)


def run(env, dsn):
    # Exercise the ordinary seven-day return against a recent delivery in this disposable store.
    with psycopg.connect(dsn) as conn:
        conn.execute("""UPDATE parcel SET scanned_at=to_char(current_date - 1,'YYYY-MM-DD HH24:MI')
                        WHERE merchant='apparel' AND package IN ('P-202','P-204')""")
    request = check_m1.request
    a = check_m1.buyer("apparel", "buyer-a")
    second = check_m1.buyer("apparel", "buyer-a")
    other = check_m1.buyer("apparel", "buyer-b")
    root = "/v1/conversations"
    path = root + "/" + request(a, root, key(), 201)["conversation_id"]

    def say(text):
        return request(a, path + "/messages", key(text=text), 202)

    def current():
        view = request(a, path + "/current?view=instances")
        return next(c for c in view["cases"] if c["id"] == view["active_case_id"])

    def card():
        c = current()
        events = request(a, path + "/messages")["events"]
        assert "refund_preview" in c["state"], events[-1].get("text")
        p = c["state"]["refund_preview"]
        assert any(
            e.get("refund_preview") == p and p["text"] in e["text"] for e in events
        )
        return dict(
            case_id=c["id"], expected_version=c["version"], preview_id=p["id"]
        ), p

    def result(op):
        return request(a, path + "/tools/get_after_sale", {"operation_id": op})

    def wait_accept(op):
        for _ in range(50):
            r = result(op)
            if r["status"] == "accepted":
                assert r["upstream_ref"] and r["funds_status"] == "not_started"
                return r
            time.sleep(0.2)
        raise AssertionError(f"No upstream receipt for {op}")

    def event(op, ident, kind):
        subprocess.run(
            [sys.executable, "-m", "service.refund_worker", "event", op, ident, kind],
            cwd=ROOT,
            env=env,
            check=True,
            stdout=subprocess.DEVNULL,
        )

    say("查订单 A-1002 的蓝色商品物流")
    say("那蓝色这件能退吗？")
    inquiry = request(a, path + "/messages")["events"][-1]
    assert inquiry["decision"]["result"] == "clarify" and "签收后" in inquiry["text"], inquiry
    selected = current()["state"]["selected"]
    assert (selected["order_ref"], selected["line"]) == ("A-1002","2")
    options = request(a, path + "/tools/get_refund_options", {"order_ref":"A-1002","line":"2"})
    assert options["available_quantity"] == 2
    with psycopg.connect(dsn) as conn:
        assert conn.execute("SELECT count(*) FROM refund_preview").fetchone() == (0,)
    # Resolve the requested item and quantity before showing any payable amount.
    say("订单 A-1002 紫色那件退一件，买错了，没穿，吊牌还在，原包装完整")
    color, proposal = card()
    assert proposal["line"] == "1" and proposal["amount_cents"] == 7800
    request(a, path + "/actions", key(action="cancel_refund", **color), 202)
    say("订单 A-2001 退一件或两件，原因是买错了")
    assert "refund_preview" not in current()["state"]
    say("一件")
    say("原因是尺码不合适")
    chosen, proposal = card()
    assert proposal["quantity"] == 1 and proposal["reason"] == "尺码不合适"
    say("改为两件，原因是买错了")
    newer, _ = card()
    request(a, path + "/actions", key(action="cancel_refund", **newer), 202)
    say("订单 A-2001 退一件，原因是买错了")
    keep, _ = card()
    assert (
        request(a, path + "/actions", key(action="cancel_refund", **newer), 202)[
            "status"
        ]
        == "canceled"
    )
    assert card()[0] == keep
    say("订单 A-2001 退一件，原因是买错了")
    old, quote = card()
    assert quote["amount_cents"] == 8900 and "89.00" in quote["text"]
    say("改成两件")
    two, quote = card()
    assert quote["amount_cents"] == 17800 and "178.00" in quote["text"]
    request(a, path + "/actions", key(action="confirm_refund", **old), 409)
    request(a, path + "/actions", key(action="cancel_refund", **two), 202)
    request(a, path + "/actions", key(action="confirm_refund", **two), 409)
    with psycopg.connect(dsn) as conn:
        assert conn.execute("SELECT count(*) FROM refund_operation").fetchone() == (0,)

    say("订单 A-2002 退一件，买错了，没穿，吊牌还在，原包装完整")
    terms, q = card()
    assert q["amount_cents"] == 8900 and q["method"] == "return_refund"
    packet = key(action="confirm_refund", **terms)
    gate = Barrier(2)

    def confirm(client):
        gate.wait(timeout=5)
        return request(client, path + "/actions", packet, 202)

    with ThreadPoolExecutor(2) as pool:
        left, right = list(pool.map(confirm, (a, second)))
    assert left == right
    op = left["operation_id"]
    assert (
        request(a, path + "/actions", key(action="confirm_refund", **terms), 202)[
            "operation_id"
        ]
        == op
    )
    old_code = terms["preview_id"][:8]
    assert say("确认申请 " + old_code)["operation_id"] == op
    wait_accept(op)
    other_path = root + "/" + request(other, root, key(), 201)["conversation_id"]
    request(other, other_path + "/tools/get_after_sale", {"operation_id": op}, 404)
    for kind, expected in (
        ("awaiting_return", "awaiting_return"),
        ("approved", "approved"),
        ("funds_processing", "processing"),
        ("funds_completed", "completed"),
    ):
        event(op, "test-" + kind, kind)
        data = result(op)
        assert expected in (data["after_sale_status"], data["funds_status"])
    before = request(a, path + "/current")["seq"]
    event(op, "test-funds_completed", "funds_completed")
    assert request(a, path + "/current")["seq"] == before

    say("订单 A-2002 剩下的也退，尺码不合适，没穿，吊牌还在，原包装完整")
    t2, q2 = card()
    assert q2["amount_cents"] == 8901 and "89.01" in q2["text"]
    say("另开退款事项，订单 A-2002 退一件，买错了，没穿，吊牌还在，原包装完整")
    competing, _ = card()
    gate = Barrier(2)

    def last_unit(pair):
        client, offer = pair
        gate.wait(timeout=5)
        from urllib.request import Request
        from urllib.error import HTTPError

        req = Request(
            check_m1.ORIGIN + path + "/actions",
            data=json.dumps(key(action="confirm_refund", **offer)).encode(),
            headers={"Content-Type": "application/json"},
        )
        try:
            with client.open(req, timeout=10) as res:
                return res.status, json.load(res)
        except HTTPError as exc:
            return exc.code, json.load(exc)

    with ThreadPoolExecutor(2) as pool:
        both = list(pool.map(last_unit, ((a, t2), (second, competing))))
    assert sorted(s for s, _ in both) == [202, 409], both
    remaining_op = next(v["operation_id"] for s, v in both if s == 202)
    wait_accept(remaining_op)
    say("查售后进度 " + op)
    last_reply = request(a, path + "/messages")["events"][-1]
    assert last_reply["after_sale"]["operation_id"] == op
    assert last_reply["after_sale"]["funds_status"] == "completed"
    with psycopg.connect(dsn) as conn:
        assert conn.execute("""SELECT count(*),sum(amount_cents) FROM refund_unit_claim
                              WHERE order_ref='A-2002'""").fetchone() == (2, 17801)
        assert (
            conn.execute("""SELECT count(*) FROM refund_operation o JOIN simulated_refund_application p
                              ON p.operation_id=o.id AND p.frozen=o.frozen""").fetchone()
            == (2,)
        )
        assert conn.execute(
            "SELECT count(*) FROM simulated_refund_application"
        ).fetchone() == (2,)
    # A dispatch-time business revision cannot be accepted from an earlier card.
    say("订单 A-2001 退一件，原因是买错了")
    terms, _ = card()
    with psycopg.connect(dsn) as conn:
        conn.execute(
            "UPDATE refund_line_terms SET fulfillment='shipped' WHERE order_ref='A-2001'"
        )
    request(a, path + "/actions", key(action="confirm_refund", **terms), 409)
    say("继续此事项")
    waiting = request(a, path + "/messages")["events"][-1]
    assert "签收后" in waiting["text"] and "refund_preview" not in current()["state"]
    with psycopg.connect(dsn) as conn:
        conn.execute("""INSERT INTO parcel(merchant,package,status,scanned_at)
                        VALUES ('apparel','P-test-2001','已签收',to_char(localtimestamp,'YYYY-MM-DD HH24:MI'))""")
        conn.execute("UPDATE order_line SET package='P-test-2001' WHERE order_ref='A-2001'")
        conn.execute("UPDATE refund_line_terms SET fulfillment='delivered' WHERE order_ref='A-2001'")
    say("订单 A-2001 退一件，买错了，没穿，吊牌还在，原包装完整")
    refreshed, proposal = card()
    assert proposal["method"] == "return_refund" and refreshed != terms
    say("运费争议，我要核实")
    assert current()["owner"] == "queue" and "refund_preview" not in current()["state"]
    request(a, path + "/actions", key(action="confirm_refund", **refreshed), 409)
    with psycopg.connect(dsn) as conn:
        assert conn.execute("SELECT count(*) FROM refund_operation").fetchone() == (2,)
    print(
        "PASS price amendment, cancellation, duplicate confirmation, receipt, progress, partial refund and last-unit race",
        flush=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, choices=range(1, 11), default=1)
    for iteration in range(parser.parse_args().rounds):
        with stack() as (env, dsn):
            run(env, dsn)
            print(f"Round {iteration + 1} passed from fresh database", flush=True)
