"""Recompute context growth and source inventory from the delivered Git snapshot."""

import argparse
import ast
from collections import Counter
import hashlib
from io import BytesIO
import json
from math import ceil
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
BASE = "2df05a9de5d05ba568bd347ca061cc6b99bf647c"
ROUTING = "eval/history/refund-routing"


def git(*args, data=None):
    return subprocess.check_output(["git", *args], cwd=ROOT, input=data)


def saved(path):
    return json.loads(git("show", f"{BASE}:{path}"))


def scope(path):
    suffix = path.suffix
    if path.parts[:2] == ("apps", "web") and "public" not in path.parts:
        if suffix in {".html", ".css", ".js", ".jsx"}:
            return "web"
    if path.parts[0] == "service":
        if path.as_posix() == "service/knowledge_seed/build_vectors.py":
            return "tooling_and_research"
        if suffix == ".py":
            return "service_python"
        if suffix == ".sql":
            return "service_sql"
    if path.parts[0] in {"scripts", "research"} and suffix in {".py", ".mjs"}:
        return "tooling_and_research"
    if path.parts[0] == "tests" and suffix == ".py":
        return "tests"
    return None


def inventory():
    sources = []
    for entry in git("ls-tree", "-rz", BASE).split(b"\0"):
        if not entry:
            continue
        meta, name = entry.split(b"\t", 1)
        path = Path(name.decode("utf8"))
        group = scope(path)
        if group and meta.split()[1] == b"blob":
            sources.append((meta.split()[2], path, group))
    blobs = BytesIO(
        git("cat-file", "--batch", data=b"".join(sha + b"\n" for sha, _, _ in sources))
    )
    groups = {}
    tests = []
    for sha, path, group in sources:
        obj, kind, size = blobs.readline().split()
        assert (obj, kind) == (sha, b"blob")
        source = blobs.read(int(size)).decode("utf-8-sig")
        if blobs.read(1) != b"\n":
            raise ValueError(f"Missing Git object separator after {path}")
        counts = groups.setdefault(group, Counter())
        counts["files"] += 1
        counts["nonblank_lines"] += sum(
            bool(line.strip()) for line in source.splitlines()
        )
        if group == "tests":
            for cls in ast.parse(source).body:
                if isinstance(cls, ast.ClassDef):
                    tests.extend(
                        f"{path.as_posix()}::{cls.name}.{m.name}"
                        for m in cls.body
                        if isinstance(m, ast.FunctionDef) and m.name.startswith("test_")
                    )
    return {"groups": groups, "test_methods": tests}


def input_shape(values):
    return {
        "calls": len(values),
        "first": values[0],
        "peak": max(values),
        "sum": sum(values),
        "peak_over_first": round(max(values) / values[0], 3),
    }


def long_history():
    # Character-count fixture for the case assembler, independent of provider billing.
    sys.path.insert(0, str(ROOT))
    from service.context import assemble_context, serialize_input

    case = {
        "id": "fit",
        "kind": "fit",
        "version": 2,
        "goal": "核对两款袖长",
        "pending_question": "联名款的当前尺码表是什么？",
        "state": {
            "sizes": {
                "常规": {"value": "M", "source_seq": 1, "version": 1},
                "联名": {"value": "L", "source_seq": 2, "version": 2},
            },
            "rows": {
                "常规": {
                    "style": "常规",
                    "size": "M",
                    "sleeve_cm": 58,
                    "depends_on": {"sizes.常规": 1},
                },
                "联名": {
                    "style": "联名",
                    "size": "M",
                    "sleeve_cm": 60,
                    "depends_on": {"sizes.联名": 1},
                },
            },
        },
    }
    rows = []
    for length in (20, 200, 2000):
        history = []
        for seq in range(1, length + 1):
            text = {1: "两款都看 M 码", 2: "联名款改为 L 码"}.get(seq, "我稍后再确认。")
            history.append(dict(seq=seq, role="buyer", case_id="fit", text=text))
        result = assemble_context(
            case,
            {"text": "继续查两款袖长"},
            length + 1,
            history,
            budget=2048,
            output_reserve=140,
            tool_reserve=128,
            protocol_reserve=40,
            count_tokens=len,
            counter_name="characters/test",
        )
        view, log = result["input"], result["manifest"]
        assert result["status"] == "ready"
        assert view["case"]["sizes"]["联名"]["source_seq"] == 2
        assert view["case"]["sizes"]["联名"]["value"] == "L"
        assert view["case"]["pending_question"] == case["pending_question"]
        assert [r["sleeve_cm"] for r in view["evidence"]] == [58]
        rows.append(
            {
                "history_messages": length,
                "raw_history_chars": len(serialize_input(history)),
                "case_input_chars": len(serialize_input(view)),
                "limit_chars": log["input_limit"],
                "retained_history_messages": len(view["history"]),
                "latest_size": "L",
                "size_source_seq": 2,
                "valid_sleeve_cm": [58],
            }
        )
        assert rows[-1]["case_input_chars"] <= log["input_limit"]
    return {
        "assembler_sha256": hashlib.sha256(
            (ROOT / "service/context.py").read_text(encoding="utf8").encode("utf8")
        ).hexdigest(),
        "rows": rows,
    }


def nearest_rank(values, fraction):
    ordered = sorted(values)
    return round(ordered[ceil(fraction * len(ordered)) - 1], 3)


def panel_growth():
    archive = saved("eval/history/business-usage.json")
    by_group = {}
    first_inputs = {}
    for key, conversation in archive["conversations"].items():
        starts = []
        for turn in conversation["turns"]:
            values = [
                c["usage"]["prompt_tokens"]
                for c in turn["calls"]
                if c["purpose"] == "service"
            ]
            if not values:
                raise ValueError(f"Missing main-service request for {key}")
            by_group.setdefault(key[0], []).append(max(values) / values[0])
            starts.append(values[0])
        if len(starts) > 1:
            first_inputs[key] = starts

    def summarize(values):
        return {
            "turns": len(values),
            "p50_peak_over_first": nearest_rank(values, 0.5),
            "p95_peak_over_first": nearest_rank(values, 0.95),
        }

    within = {
        key: summarize(values)
        for key, values in {
            "all": [v for values in by_group.values() for v in values],
            **by_group,
        }.items()
    }
    ratios = [starts[1] / starts[0] for starts in first_inputs.values()]
    between = {
        "turn_start_prompt_tokens": first_inputs,
        "conversations": len(first_inputs),
        "p50_second_over_first": nearest_rank(ratios, 0.5),
        "p95_second_over_first": nearest_rank(ratios, 0.95),
    }
    return within, between


def routing_trace(case, variant):
    subdir = "catalog/" if variant == "resolved_sku" else ""
    path = f"{ROUTING}/{subdir}{case}-full.json"
    data = saved(path)
    assert data["complete"] and data["passed"] and all(data["checks"].values())
    turn = data["turns"][-1]
    attempts = {attempt["request_id"]: attempt for attempt in data["attempts"]}
    requests = []
    for spec in turn["tool_visibility"]:
        attempt = attempts[spec["request_id"]]
        usage = attempt["usage"]
        requests.append(
            {
                "request_id": attempt["request_id"],
                "prompt_tokens": usage["prompt_tokens"],
                "cache_miss": usage["prompt_cache_miss_tokens"],
            }
        )
    assert requests[-1]["request_id"] == turn["request_id"]
    results = []
    for fact in turn["sizing_evidence"]:
        if fact["tool"] == "browse_catalog":
            result = fact["result"]
            results.append(
                {
                    "arguments": fact["arguments"],
                    "products": len(result.get("products", [])),
                    "error": result.get("error"),
                    "json_chars": len(
                        json.dumps(result, ensure_ascii=False, separators=(",", ":"))
                    ),
                }
            )
    return {
        "source": path,
        "buyer": turn["buyer"],
        "tools": turn["tools"],
        "catalog_results": results,
        "main_requests": requests,
        "shape": input_shape([r["prompt_tokens"] for r in requests]),
        "checks": data["checks"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--out", type=Path, help="Write the reproducible JSON receipt")
    mode.add_argument(
        "--check",
        action="store_true",
        help="Compare with the report's archived figures",
    )
    args = parser.parse_args()
    within, between = panel_growth()
    report = {
        "source_commit": BASE,
        "inventory": inventory(),
        "panel": within,
        "cross_turn": between,
        "case_budget_fixture": long_history(),
        "paired": {
            case: {v: routing_trace(case, v) for v in ["original", "resolved_sku"]}
            for case in ["mixed", "switch"]
        },
    }
    for pair in report["paired"].values():
        assert pair["original"]["buyer"] == pair["resolved_sku"]["buyer"]
    output = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.check:
        reference = ROOT / "eval/history/context-engineering.json"
        if json.loads(reference.read_text("utf8")) != report:
            raise SystemExit(f"Measurements differ from {reference.name}")
        print(
            "Verified source inventory, fixed-panel peaks, paired traces and the long-history fixture."
        )
    elif args.out:
        args.out.write_text(output, encoding="utf8")
    else:
        print(output, end="")


if __name__ == "__main__":
    main()
