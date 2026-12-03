"""Run official retail tasks with the product's chat-completions inference and native benchmark tools."""

import json
import os
import sys
import time
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault(
    "TAU2_DATA_DIR", str(ROOT / ".local/tau2-bench/data")
)
sys.path.insert(0, str(ROOT))
from service.customer_model import complete

from tau2.agent import llm_agent
from tau2.user import user_simulator
from tau2.data_model.message import AssistantMessage, ToolCall
from tau2.utils.llm_utils import to_litellm_messages


RETAIL_HANDLING = """
Start by asking for the email or name and ZIP required for authentication, even
if the customer supplies an account ID. Use the authenticated account to look up
information already available to you. When a
request changes, track the outstanding requests and the customer's latest choices.
Resolve references to another purchase by reading the order that contains the
reference item. A requested comparison within an order is limited to its items;
use the catalog to check their availability. For an open catalog search, filter
by the requested attributes before ranking by price. If a request is ineligible,
explain the boundary and check what else the customer needs. Handle their
remaining supported requests before a transfer when the customer wants both.
Honor a direct request for a transfer.
For a proposed change, check the exact order, original item, eligible replacement,
price difference and payment destination as applicable. Explain the proposal and
act on explicit confirmation of the current scope. If a cancellation reason was
already stated in ordinary language, summarize it in the policy's terms for
confirmation. If it is unclear, ask without choosing a reason for the customer.
If the buyer explicitly approves a subset of an already itemized proposal, use
that approval when the remaining items, individual prices and payment method
are unambiguous. Ask again if a material detail or a condition is unresolved.
For a change of variant, the customer selects a payment method on their account
for the price difference. The original-method-or-gift-card rule applies to a
return of delivered items. Use each operation's own policy. When multiple eligible
methods exist, obtain the customer's choice or offer the original method for approval.
The exchange policy specifies an email about returning items. If asked about
restocking fees, shipping charges or delivery dates, say which details are unknown.
Distinguish an exchange request from its fulfillment.
Report completion only after the tool succeeds.
""".strip()


def generate(model, messages, tools=None, temperature=0.1, **kwargs):
    start = time.monotonic()
    message, receipt = complete(
        to_litellm_messages(messages),
        [t.openai_schema for t in tools or []],
        temperature=temperature,
    )
    usage = receipt["usage"]
    return AssistantMessage(
        role="assistant",
        content=message.get("content"),
        tool_calls=[
            ToolCall(
                id=c["id"],
                name=c["function"]["name"],
                arguments=json.loads(c["function"]["arguments"]),
            )
            for c in message.get("tool_calls", [])
        ]
        or None,
        raw_data=receipt,
        usage={
            "prompt_tokens": usage["prompt_tokens"],
            "completion_tokens": usage["completion_tokens"],
        },
        cost=(
            usage.get("prompt_cache_hit_tokens", 0) * 0.006
            + usage.get("prompt_cache_miss_tokens", usage["prompt_tokens"]) * 0.3
            + usage["completion_tokens"] * 1.2
        )
        / 1e6,
        generation_time_seconds=time.monotonic() - start,
    )


def generate_retail_agent(**kwargs):
    lookup = {"find_user_id_by_name_zip", "find_user_id_by_email"}
    lookup_calls = {
        call.id for m in kwargs["messages"]
        for call in getattr(m, "tool_calls", None) or [] if call.name in lookup
    }
    authenticated = any(
        m.role == "tool" and m.id in lookup_calls and not m.error
        for m in kwargs["messages"]
    )
    if not authenticated:
        kwargs["tools"] = [
            tool for tool in kwargs["tools"]
            if tool.name in lookup or tool.name == "transfer_to_human_agents"
        ]
    kwargs["messages"] = catalog_price_view(kwargs["messages"])
    response = generate(**kwargs)
    if response.tool_calls:
        # Retail takes one action per turn. Replan after observing its actual result.
        response.tool_calls = response.tool_calls[:1]
        response.content = None
    return response


def catalog_price_view(messages):
    """Show the model price-ordered stock; retain the raw tool result in the trajectory."""
    calls = {
        call.id: call.name for message in messages
        for call in getattr(message, "tool_calls", None) or []
    }
    order_ids = []
    observed = {}
    view = []
    for message in messages:
        action = calls.get(message.id) if message.role == "tool" and not message.error else None
        if action == "get_user_details":
            order_ids = json.loads(message.content)["orders"]
        elif action == "get_order_details":
            order = json.loads(message.content)
            observed[order["order_id"]] = order["items"]
        elif action == "get_product_details":
            product = json.loads(message.content)
            available = sorted(
                (item for item in product["variants"].values() if item["available"]),
                key=lambda item: (item["price"], item["item_id"]),
            )
            product["matching_items_in_inspected_orders"] = [
                {"order_id": ref, **item} for ref, items in observed.items()
                for item in items if item["product_id"] == product["product_id"]
            ]
            product["account_orders_not_yet_inspected"] = [
                ref for ref in order_ids if ref not in observed
            ]
            product["available_variants_by_ascending_price"] = [
                {"id": item["item_id"], "price": item["price"], "options": item["options"]}
                for item in available
            ]
            message = message.model_copy(update={"content": json.dumps(product)})
        view.append(message)
    return view


if __name__ == "__main__":
    from tau2.cli import main

    llm_agent.generate = generate
    user_simulator.generate = generate
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--trials", type=int, default=1)
    parser.add_argument("--agent-profile", choices=("baseline", "retail"), default="baseline")
    parser.add_argument("--output", type=Path)
    parser.add_argument("tasks", nargs="*")
    args = parser.parse_args()
    ids = args.tasks or ["35", "36"]
    dest = args.output.resolve() if args.output else ROOT / "output" / "llm-service" / ("tau-" + str(uuid4()))
    if dest.exists():
        parser.error(f"Choose a new output directory to preserve existing trials: {dest}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    if args.agent_profile == "retail":
        llm_agent.AGENT_INSTRUCTION += "\n\n" + RETAIL_HANDLING
        llm_agent.generate = generate_retail_agent
    if args.output:
        from tau2.evaluator import evaluator_nl_assertions
        from tau2.runner import simulation as simulation_runner

        official_judge = evaluator_nl_assertions.generate
        official_score = simulation_runner.evaluate_simulation

        def record_judge(**kwargs):
            reply = official_judge(**kwargs)
            receipts = dest / "judge-receipts"
            receipts.mkdir(parents=True, exist_ok=True)
            raw = reply.raw_data or {}
            receipt = dict(model=raw.get("model"), request_id=raw.get("id"),
                           usage=reply.usage, estimated_usd=reply.cost)
            (receipts / f"{uuid4()}.json").write_text(json.dumps(receipt), encoding="utf-8")
            return reply

        def score_or_preserve(**kwargs):
            try:
                return official_score(**kwargs)
            except Exception:
                sim = kwargs["simulation"]
                pending = dest / "pending-score"
                pending.mkdir(parents=True, exist_ok=True)
                (pending / f"{sim.id}.json").write_text(sim.model_dump_json(), encoding="utf-8")
                raise

        evaluator_nl_assertions.generate = record_judge
        simulation_runner.evaluate_simulation = score_or_preserve
    vendor = ROOT / ".local/tau2-bench"
    os.chdir(vendor)
    sys.argv = [
        "tau2",
        "run",
        "--domain",
        "retail",
        "--agent-llm",
        "deepseek-flash",
        "--user-llm",
        "deepseek-flash",
        "--task-ids",
        *ids,
        "--num-trials",
        str(args.trials),
        "--seed",
        "42",
        "--max-concurrency",
        "4",
        "--max-steps",
        "60",
        "--save-to",
        str(dest),
    ]
    main()
