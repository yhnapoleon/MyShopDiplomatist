"""Measure catalog tool payloads in the buyer and merchant-replay paths on a seeded test DB."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException
import psycopg
from psycopg.rows import dict_row

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from service import customer_agent as agent, customer_replay  # noqa: E402

BASE = "48b78091c72802acc6142bbbbc64a04e5ed0dda9"


def chars(result):
    return len(agent.as_json(agent.compact(result)))


def old_replay():
    source = subprocess.check_output(
        ["git", "show", f"{BASE}:service/customer_replay.py"], cwd=ROOT
    )
    module = ModuleType("service.frozen_customer_replay")
    module.__package__ = "service"
    exec(compile(source, f"{BASE}:service/customer_replay.py", "exec"), module.__dict__)
    return module


def replay(module, cur, conv, args):
    seen = []

    def fixed_model(messages, specs):
        if messages[-1]["role"] == "tool":
            seen.append(json.loads(messages[-1]["content"]))
            return {"role": "assistant", "content": "回执已记录"}, {}
        assert "browse_catalog" in {spec["function"]["name"] for spec in specs}
        return {
            "role": "assistant",
            "tool_calls": [
                {
                    "id": "catalog-1",
                    "type": "function",
                    "function": {
                        "name": "browse_catalog",
                        "arguments": agent.as_json(args),
                    },
                }
            ],
        }, {}

    messages = [
        {"role": "system", "content": ""},
        {"role": "system", "content": "当前上下文 {}"},
        {"role": "user", "content": "查询本店商品"},
    ]
    with patch.object(module.customer_model, "complete", fixed_model):
        branch = module.branch(cur, conv, {}, messages, {"flow": "test"}, None)
    assert len(seen) == 1 and seen[0] == branch["calls"][0]["tools"][0]["result"]
    return seen[0]


def buyer(cur, conv, args):
    case = SimpleNamespace(
        id="case", kind="advice", owner="bot", revision=1, state={}, release="test"
    )
    work = {}
    try:
        result, _ = agent.operate(
            None, cur, conv, {}, case, "browse_catalog", args, work
        )
    except HTTPException as exc:
        return {"error": str(exc.detail)}, {}
    return result, work.get("surface", {}).get("product_previews", {})


def pair(cur, previous, shop, args):
    conv = {"merchant": shop, "buyer": "test", "id": "test"}
    old = replay(previous, cur, conv, args)
    new = replay(customer_replay, cur, conv, args)
    actual, previews = buyer(cur, conv, args)
    assert new == agent.compact(actual)
    products = new.get("products", [])
    if not args and shop == "electronics":
        assert [r["sku"] for r in products] == [r["sku"] for r in old["products"]]
        assert "next_step" in new and all("variants" not in p for p in products)
    if args and products:
        assert len(products) == 1 and products[0]["sku"] in previews
        assert products[0]["variants"] and products[0]["source"]
    if args.get("sku") in {"missing", "regular"} and shop == "electronics":
        assert "error" in new and not previews
    return {
        "shop": shop,
        "arguments": args,
        "old_chars": chars(old),
        "new_chars": chars(new),
        "old_items": len(old.get("products", [])),
        "new_items": len(products),
        "buyer_equal": True,
        "preview_skus": list(previews),
        "error": new.get("error"),
    }


def measure_schedule(cur, conv, steps, *, indexed):
    # Each tuple contains the calls requested in one assistant message.
    prompts = []
    visit = iter(steps)
    query = agent.browse_catalog

    def query_view(cur, conv, args):
        result = query(cur, conv, args)
        return agent.catalog_index(result) if indexed and not args else result

    def fixed_model(messages, specs):
        prompts.append(sum(len(m["content"]) for m in messages if m["role"] == "tool"))
        group = next(visit, None)
        if group is None:
            return {"role": "assistant", "content": "查询完成"}, {}
        assert any(x["function"]["name"] == "browse_catalog" for x in specs)
        return {
            "role": "assistant",
            "tool_calls": [
                {
                    "id": f"{len(prompts)}-{i}",
                    "type": "function",
                    "function": {
                        "name": "browse_catalog",
                        "arguments": agent.as_json(args),
                    },
                }
                for i, args in enumerate(group)
            ],
        }, {}

    messages = [
        {"role": "system", "content": ""},
        {"role": "system", "content": "当前上下文 {}"},
        {"role": "user", "content": "先浏览店铺，再查选中款的详情"},
    ]
    with (
        patch.object(agent, "browse_catalog", query_view),
        patch.object(customer_replay.customer_model, "complete", fixed_model),
    ):
        audit = customer_replay.branch(cur, conv, {}, messages, {"flow": "test"}, None)
    facts = [tool for call in audit["calls"] for tool in call["tools"]]
    expected = [args for group in steps for args in group]
    assert [f["arguments"] for f in facts] == expected
    for fact in facts[1:]:
        sku = fact["arguments"]["sku"]
        assert fact["result"] == query(cur, conv, {"sku": sku})
    return {
        "tools_per_step": [len(group) for group in steps],
        "tool_chars_per_request": prompts,
        "total_tool_chars": sum(prompts),
    }


def index_trial(cur):
    conv = {"merchant": "apparel", "buyer": "test", "id": "test"}
    full, _ = buyer(cur, conv, {})
    index = agent.catalog_index(full)
    keys = ("sku", "title", "category", "price_cents", "description")
    full_items = full["products"]
    assert len(full_items) > 1 and index["delivery_lanes"] == full["delivery_lanes"]
    assert [{k: row[k] for k in keys} for row in full_items] == index["products"]
    assert not any(
        "fit_ranges" in row or "variants" in row for row in index["products"]
    )
    sizes = {}
    for row in full_items:
        detail, _ = buyer(cur, conv, {"sku": row["sku"]})
        assert (
            detail["products"] == [row]
            and detail["delivery_lanes"] == full["delivery_lanes"]
        )
        sizes[row["sku"]] = chars(detail)
    # After each sequential tool response, the next model request sees the index and all preceding details.
    running = chars(index)
    cumulative = running
    curve = []
    # The merchant replay allows eight tool steps, including the initial browse.
    for sku, size in list(sizes.items())[:7]:
        running += size
        cumulative += running
        curve.append({"sku_added": sku, "cumulative_tool_chars": cumulative})
    chosen = [{"sku": sku} for sku in list(sizes)[:5]]
    schedules = {
        "full_browse": measure_schedule(cur, conv, [[{}]], indexed=False),
        "index_browse": measure_schedule(cur, conv, [[{}]], indexed=True),
        "one_detail": measure_schedule(cur, conv, [[{}], [chosen[0]]], indexed=True),
        "four_serial": measure_schedule(
            cur, conv, [[{}], *[[q] for q in chosen[:4]]], indexed=True
        ),
        "five_serial": measure_schedule(
            cur, conv, [[{}], *[[q] for q in chosen]], indexed=True
        ),
        "five_grouped": measure_schedule(cur, conv, [[{}], chosen], indexed=True),
    }
    assert (
        schedules["five_serial"]["total_tool_chars"]
        == curve[4]["cumulative_tool_chars"]
    )
    assert schedules["five_grouped"]["total_tool_chars"] == 2 * chars(index) + sum(
        sizes[q["sku"]] for q in chosen
    )
    return {
        "measured_schedules": schedules,
        "shop": "apparel",
        "full_chars": chars(full),
        "index_chars": chars(index),
        "products": len(full_items),
        "fields_in_index": list(keys),
        "verified_detail_skus": list(sizes),
        "single_detail": {
            "sku": "regular",
            "chars": sizes["regular"],
            "cumulative_tool_chars": 2 * chars(index) + sizes["regular"],
        },
        "sequential_details_in_catalog_order": curve,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    output_mode = parser.add_mutually_exclusive_group()
    output_mode.add_argument("--out", type=Path)
    output_mode.add_argument(
        "--check",
        action="store_true",
        help="Compare a clean seeded database with the archived experiment",
    )
    args = parser.parse_args()
    previous = old_replay()
    with (
        psycopg.connect(os.environ["SERVICE_DATABASE_URL"], row_factory=dict_row) as db,
        db.cursor() as cur,
    ):
        cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        rows = [
            pair(cur, previous, shop, query)
            for shop, query in [
                ("apparel", {"sku": "regular-M"}),
                ("electronics", {"sku": "power"}),
                ("apparel", {}),
                ("electronics", {}),
                ("electronics", {"sku": "missing"}),
                ("electronics", {"sku": "regular"}),
            ]
        ]
        assert all(row["new_items"] == 1 for row in rows[:2])
        assert all(row["old_items"] > 1 for row in rows)
        receipt = {
            "baseline": BASE,
            "method": "Seeded PostgreSQL, actual buyer tool and merchant replay; fixed model tool call, compact JSON Unicode characters.",
            "pairs": rows,
            "index_trial": index_trial(cur),
        }
    output = json.dumps(receipt, indent=2, ensure_ascii=False)
    if args.check:
        archive = ROOT / "eval/history/catalog-context-optimization.json"
        if receipt != json.loads(archive.read_text("utf8")):
            raise SystemExit("Catalog context measurements differ from archive")
        print(
            "Verified both catalog paths, six query schedules, and full detail recovery."
        )
    elif args.out:
        args.out.write_text(output + "\n", "utf8")
    else:
        print(output)


if __name__ == "__main__":
    main()
