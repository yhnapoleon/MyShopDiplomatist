"""Offline integration test using the buyer HTTP API, PostgreSQL and a controlled provider stream."""

import argparse
import io
import json
import os
import socket
import subprocess
import sys
import threading
import time

from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
import uvicorn

import check_m1
from observe_conversation import cohort, observe, windowed_conversion, conversion_windows
from datetime import timedelta

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from service import customer_model, model_stream
from service.app import app


def frame(request, delta=None, finish=None, usage=None):
    value = dict(
        id=request,
        model="deepseek-flash",
        usage=usage,
        choices=[]
        if usage
        else [dict(index=0, delta=delta or {}, finish_reason=finish)],
    )
    return b"data: " + json.dumps(value).encode() + b"\n\n"


def run(dsn, options):
    os.environ.update(
        SERVICE_DATABASE_URL=dsn,
        SERVICE_TEST_FIXTURES="1",
        SERVICE_AGENT_MODE="live",
        SERVICE_FLOW_MODEL="deepseek",
        DEEPSEEK_API_KEY="offline-test-fixture",
    )
    seen = threading.Event()
    release = threading.Event()
    replies = []

    def provider(req, timeout):
        payload = json.loads(req.data)
        assert payload["stream"] and payload["stream_options"]["include_usage"]
        invocation = len(replies)
        replies.append(invocation)
        if invocation in (0, 2, 3):
            raise TimeoutError("fixture: provider timeout")

        class Chunks(io.BytesIO):
            def __iter__(self):
                request = str(uuid4())
                required = (
                    (payload.get("tool_choice") or {}).get("function", {}).get("name")
                )
                if required in ("plan_display", "inspect_return"):
                    call = dict(
                        index=0,
                        id="fixture-tool",
                        function=dict(name=required, arguments="{}"),
                    )
                    yield frame(request, {"tool_calls": [call]}, "tool_calls")
                    yield frame(
                        request,
                        usage=dict(
                            prompt_tokens=10,
                            prompt_cache_hit_tokens=6,
                            prompt_cache_miss_tokens=4,
                            completion_tokens=3,
                            total_tokens=13,
                        ),
                    )
                    yield b"data: [DONE]\n"
                    return
                yield frame(request, {"role": "assistant", "content": "您好"})
                seen.set()
                if "下单前能问你吗" in json.dumps(payload, ensure_ascii=False):
                    time.sleep(3)
                assert release.wait(10)
                yield frame(request, {"content": "，请说。"}, "stop")
                yield frame(
                    request,
                    usage=dict(
                        prompt_tokens=10,
                        prompt_cache_hit_tokens=6,
                        prompt_cache_miss_tokens=4,
                        completion_tokens=3,
                        total_tokens=13,
                    ),
                )
                yield b"data: [DONE]\n"

        return Chunks()

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    check_m1.ORIGIN = f"http://127.0.0.1:{port}"
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    )
    with (
        patch.object(customer_model, "urlopen", provider),
        patch("service.app.prewarm"),
    ):
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 60
            while not server.started:
                assert thread.is_alive() and time.monotonic() < deadline
                time.sleep(0.1)
            client = check_m1.buyer("apparel", "buyer-a")
            cid = check_m1.request(
                client, "/v1/conversations", dict(client_event_id=str(uuid4())), 201
            )["conversation_id"]
            url = "/v1/conversations/" + cid
            key = str(uuid4())
            data = dict(text="你好，想问件事", client_event_id=key)
            rec = check_m1.request(client, url + "/messages", data, 202)
            assert seen.wait(10)
            deadline = time.monotonic() + 5
            while True:
                prog = check_m1.request(client, url + "/progress/" + key)
                if "整理" in prog["note"]:
                    break
                assert time.monotonic() < deadline
                time.sleep(0.03)
            assert not any(
                e.get("author") == "customer_llm"
                for e in check_m1.request(client, url + "/messages")["events"]
            )
            release.set()
            deadline = time.monotonic() + 10
            while (
                check_m1.request(client, url + "/progress/" + key)["status"]
                != "completed"
            ):
                assert time.monotonic() < deadline
                time.sleep(0.05)
            assert (
                check_m1.request(client, url + "/messages", data, 202)["turn_id"]
                == rec["turn_id"]
            )
            events = check_m1.request(client, url + "/messages")["events"]
            answers = [e for e in events if e.get("author") == "customer_llm"]
            assert len(answers) == 1 and answers[0]["text"] == "您好，请说。"
            seq = answers[0]["seq"]
            link = url + f"/replies/{seq}/feedback"
            for choice in ("trust", "trust", "verify"):
                assert (
                    check_m1.request(client, link, dict(choice=choice))["choice"]
                    == choice
                )
            assert (
                check_m1.request(client, url + "/messages")["events"][-1]["feedback"]
                == "verify"
            )
            other = check_m1.buyer("apparel", "buyer-b")
            check_m1.request(other, link, dict(choice="trust"), 404)
            key2 = str(uuid4())
            check_m1.request(
                client,
                url + "/messages",
                dict(text="还有个问题", client_event_id=key2),
                202,
            )
            deadline = time.monotonic() + 12
            while (
                check_m1.request(client, url + "/progress/" + key2)["status"]
                != "failed"
            ):
                assert time.monotonic() < deadline
                time.sleep(0.1)
            with psycopg.connect(dsn, row_factory=dict_row) as db:
                result = observe(db, cid)
            turns = [e["turn"] for e in result["events"] if "turn" in e]
            assert len(replies) == 4 and len(turns) == 2
            assert turns[0]["known_usage"]["total_tokens"] == 13 and turns[1]["unknown_usage_attempts"] == 2
            assert [t["attempts"] for t in turns] == [2, 2] and turns[1][
                "status"
            ] == "failed"
            assert (
                result["known_usage"]["total_tokens"] == 13
                and result["unknown_usage_attempts"] == 3
            )
            assert (
                result["estimated_usd_peak"] is None and result["feedback_count"] == 1
            )
            assert result["trust_among_respondents"] == 0 and not result["order_paid"]
            assert any(
                "人工" in e.get("text", "")
                for e in check_m1.request(client, url + "/messages")["events"]
            )
            # Separate storefront checkout uses the normal API twice, with one paid visit.
            catalog = json.loads(
                (ROOT / "service/shop_products.json").read_text("utf8")
            )
            sku, item = next(
                (k, v) for k, v in catalog.items() if v["shop"] == "apparel"
            )
            selection = dict(product=sku, option=item["default_option"], quantity=1)
            visit = check_m1.request(
                client,
                "/v1/store/visits",
                dict(**selection, client_event_id=str(uuid4())),
                201,
            )
            cid2 = visit["conversation_id"]
            paid = check_m1.request(
                client, f"/v1/store/visits/{cid2}/checkout", selection
            )
            assert (
                check_m1.request(
                    client, f"/v1/store/visits/{cid2}/checkout", selection
                )["order_ref"]
                == paid["order_ref"]
            )
            with psycopg.connect(dsn, row_factory=dict_row) as db:
                purchase = observe(db, cid2)
            assert purchase["order_paid"] and purchase["checkout_seq"] is not None
            assert purchase["trust_among_respondents"] is None
            buyer = check_m1.buyer("electronics", "buyer-a")
            tracked = [result, purchase]
            for should_buy in (False, True):
                cid3 = check_m1.request(
                    buyer, "/v1/conversations", dict(client_event_id=str(uuid4())), 201
                )["conversation_id"]
                chat = "/v1/conversations/" + cid3
                check_m1.request(
                    buyer,
                    chat + "/messages",
                    dict(text="柜台想装双屏", client_event_id=str(uuid4())),
                    202,
                )
                prefix = "/v1/store/display-plans/" + cid3

                def card():
                    return [
                        e["display_plan"]
                        for e in check_m1.request(buyer, chat + "/messages")["events"]
                        if e.get("display_plan")
                    ][-1]

                facts = dict(
                    mode="mirror",
                    host="hdmi",
                    screen_a="hdmi",
                    screen_b="hdmi",
                    resolution="fhd",
                    power="socket",
                    band_a="1 米以内",
                    band_b="2 至 2.5 米",
                    wire_a=1.5,
                    wire_b=0,
                )
                check_m1.request(
                    buyer,
                    prefix + "/answers",
                    dict(revision=card()["revision"], answers=facts),
                )
                assert card()["quote"]["items"]
                if should_buy:
                    check_m1.request(
                        buyer,
                        prefix + "/answers",
                        dict(
                            revision=card()["revision"],
                            answers={"offer_choice": "upgrade"},
                        ),
                    )
                    cost = card()
                    order = check_m1.request(
                        buyer, prefix + "/checkout", dict(revision=cost["revision"])
                    )
                    assert (
                        check_m1.request(
                            buyer, prefix + "/checkout", dict(revision=cost["revision"])
                        )
                        == order
                    )
                with psycopg.connect(dsn, row_factory=dict_row) as db:
                    wiring = observe(db, cid3)
                tracked.append(wiring)
                assert (
                    wiring["wiring_quote_offered"]
                    and wiring["order_paid"] == should_buy
                )
                assert sum(
                    "order_paid" in e["signals"] for e in wiring["events"]
                ) == int(should_buy)
                assert (
                    any("select_offer" in e["signals"] for e in wiring["events"])
                    == should_buy
                )
            quote_time = next(
                e["recorded_at"]
                for e in wiring["events"]
                if "wiring_quote_offered" in e["signals"]
            )
            current_window = windowed_conversion(tracked, 24, quote_time)
            mature_window = windowed_conversion(
                tracked, 24, quote_time + timedelta(hours=25)
            )
            assert (
                current_window["awaiting_window"] == 2
                and current_window["conversion_pct"] is None
            )
            assert mature_window["mature"] == 2 and mature_window["paid_in_window"] == 1
            late = dict(
                wiring, checkout_at=(quote_time + timedelta(hours=25)).isoformat()
            )
            assert (
                windowed_conversion([late], 24, quote_time + timedelta(hours=26))[
                    "paid_in_window"
                ]
                == 0
            )
            sample = cohort(tracked)
            assert (
                sample["quoted"] == 2
                and sample["selected_after_quote"] == sample["paid_after_quote"] == 1
            )
            assert (
                sample["quote_to_paid_pct"] == 50
                and sample["rated"] == 1
                and sample["trust_among_respondents_pct"] == 0
            )
            if options.browser:
                check_m1.request(
                    buyer,
                    chat + "/messages",
                    dict(text="我想退分配器", client_event_id=str(uuid4())),
                    202,
                )
                assert any(
                    e.get("return_inspection")
                    for e in check_m1.request(buyer, chat + "/messages")["events"]
                )
                subprocess.run(
                    [
                        "node",
                        "scripts/check_business_browser.mjs",
                        check_m1.ORIGIN,
                        cid3,
                    ],
                    cwd=ROOT,
                    check=True,
                    timeout=90,
                )
                result_ids = subprocess.check_output(
                    ["node", "scripts/check_trust_conversion.mjs", check_m1.ORIGIN, cid3],
                    cwd=ROOT, timeout=150, encoding="utf8",
                )
                ids = json.loads(result_ids)
                with psycopg.connect(dsn, row_factory=dict_row) as db:
                    baskets = [observe(db, item) for item in ids["baskets"]]
                    guided = observe(db, cid3)
                    no_sale = observe(db, ids["noSale"])
                    singles = [observe(db, item) for item in ids["singles"]]
                assert not no_sale["quotes"] and not no_sale["order_paid"]
                assert all(not r["quotes"] for r in singles)
                combined = [*tracked[:-1], guided, *baskets, no_sale, *singles]
                extended = cohort(combined)
                end = baskets[-1]["quotes"][0]["recorded_at"] + timedelta(hours=25)
                mature = windowed_conversion(combined, 24, end)
                windows = conversion_windows(combined, 24, end)
                assert windows["window_from_basket_card_view"]["conversion_pct"] == 50
                assert all(w["conversion_pct"] == 50 for w in windows["window_by_first_quote_source"].values())
                assert extended["first_quote_by_source"] == {"wiring": 2, "basket": 2}
                assert mature["mature"] == 4 and mature["conversion_pct"] == 50
                assert extended["paid_without_recorded_quote"] == 2
                assert conversion_windows(singles,24,end)["window_from_item_price_view"]["conversion_pct"] == 50
                assert extended["guided_requirements"]["quoted_after_input"] == 2
                trust = extended["trust_by_stage"]
                for stage, (eligible, rated, yes) in {
                    "quote": (2,1,0), "refund": (1,1,1), "complaint": (1,1,0),
                    "shipment": (1,1,0),
                }.items():
                    card = trust[stage]["viewed_cards"]
                    assert (card["eligible"],card["rated"],card["trust"]) == (eligible,rated,yes), (stage, card)
                assert trust["payment"]["viewed_cards"]["trust"] == 1
                assert trust["clarification"]["published_replies"]["eligible"] > 0
                assert trust["clarification"]["published_replies"]["verify"] == 1
                assert trust["guidance"]["published_replies"]["trust"] == 1
                eligible = [{key:r[key] for key in ("conversation","quotes","order_paid","checkout_at",
                             "checkout_seq","order_cards","replies","feedback_count")} for r in combined]
                for archived, row in zip(eligible, combined):
                    archived["events"] = [{k:v for k,v in event.items() if k!="turn"} for event in row["events"]]
            print(
                "PASS: real buyer HTTP, streamed first delta, one retry, exhaustion notice, idempotent replay, "
                "feedback isolation and reload, unknown billing, paid/unpaid visits and repeated checkout."
            )
            if options.result:
                evidence = dict(
                    source="Controlled provider stream and isolated PostgreSQL; simulated buyer actions",
                    recovery=[
                        dict(
                            status=t["status"],
                            attempts=t["attempts"],
                            provider=[c["outcome"] for c in t["model_attempts"]],
                        )
                        for t in turns
                    ],
                    known_usage=result["known_usage"],
                    missing_usage=result["unknown_usage_attempts"],
                    estimated_usd=result["estimated_usd_peak"],
                    controlled_cohort=sample,
                    funnel_examples=[
                        [dict(seq=e["seq"], signals=e["signals"]) for e in r["events"]]
                        for r in tracked[2:]
                    ],
                    buyer_browser_checked=options.browser,
                )
                if options.browser:
                    evidence["trust_conversion"] = dict(cohort=extended, windows=windows, visits=eligible,
                        sample="scripted buyers; Edge UI and local order ledger; maturity clock advanced for verification")
                options.result.write_text(
                    json.dumps(evidence, ensure_ascii=False, indent=2, default=str) + "\n", "utf8"
                )
        finally:
            release.set()
            server.should_exit = True
            thread.join(15)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", action="store_true")
    parser.add_argument(
        "--result", type=Path, help="Write the checked fixture outcomes"
    )
    options = parser.parse_args()
    # Tool-call fragments can span chunks, and an interrupted stream must never dispatch a partial tool.
    a = dict(index=0, id="c1", function=dict(name="get_order", arguments='{"x":'))
    b = dict(index=0, function=dict(arguments="1}"))
    chunks = [
        frame("r", {"tool_calls": [a]}),
        frame("r", {"tool_calls": [b]}, "tool_calls"),
        b"data: [DONE]\n",
    ]
    value = model_stream.receive(chunks, lambda: None)
    assert value["choices"][0]["message"]["tool_calls"][0]["function"] == dict(
        name="get_order", arguments='{"x":1}'
    )
    try:
        model_stream.receive(chunks[:-1], lambda: None)
    except model_stream.ModelTemporarilyUnavailable:
        pass
    else:
        raise AssertionError("Truncated tool call accepted")
    admin = os.getenv("MODULE2_TEST_ADMIN_DSN") or psycopg.conninfo.make_conninfo(
        dbname="postgres",
        host="127.0.0.1",
        port=55439,
        user="postgres",
        password=(ROOT / ".local/pg-password").read_text().strip(),
    )
    name = "business_test_" + uuid4().hex
    with psycopg.connect(admin, autocommit=True) as db:
        db.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            run(psycopg.conninfo.make_conninfo(admin, dbname=name), options)
        finally:
            db.execute(
                sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name))
            )
