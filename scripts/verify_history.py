"""Reproduce the published historical comparisons from the per-case records."""
from collections import Counter
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HISTORY = ROOT / "eval/history"


def load(path):
    return json.loads(path.read_text(encoding="utf8"))


def verify():
    panel = [row for path in sorted((HISTORY / "panel").glob("*.json")) for row in load(path)]
    assert len(panel) == len({r["id"] for r in panel}) == 80
    for system, old, calibrated, natural in (("live", 80, 79, 78), ("legacy", 29, 28, 19)):
        assert sum(r[system]["original_pass"] for r in panel) == old
        assert sum(r[system]["regrade"]["verdict"] == "pass" for r in panel) == calibrated
        assert sum(r["blind"]["scores"][system]["ok"] for r in panel) == natural
    assert Counter(r["blind"]["winner"] for r in panel) == {"live": 76, "legacy": 3, "tie": 1}
    print("80 paired goals: blind preference 76/3/1; calibrated passes 79 and 28.")
    rows = [r for name in ["paired", "transfer"] for r in load(HISTORY / "tools" / (name + ".json"))]
    assert len(rows) == 8
    for name, calls, tool_count, errors in [("baseline", 69, 56, 7), ("state", 67, 55, 3), ("integrated", 58, 47, 0)]:
        arms = [r["arms"][name] for r in rows]
        turns = [t for a in arms for t in a["turns"]]
        tools = [op for t in turns for op in t["tools"]]
        assert all(a["passed"] for a in arms)
        assert sum(t["model_calls"] for t in turns) == calls
        assert len(tools) == tool_count and sum("error" in t["result"] for t in tools) == errors
    print("Refund tool trials: 3 x 8 completed; 69/67/58 model calls, 7/3/0 tool errors.")
    for name, n, reps, wins, whole in (("fixed12", 12, 3, 34, 10), ("expansion10", 10, 1, 9, 9), ("formal", 40, 3, 106, 29)):
        cases = [load(p) for p in (HISTORY / "retail" / name).glob("*.json")]
        assert len(cases) == n
        assert all(c["task"]["user_scenario"] and c["task"]["evaluation_criteria"] for c in cases)
        trials = [t for c in cases for t in c["trials"]]
        assert len({t["id"] for t in trials}) == n * reps
        assert all(len(c["trials"]) == reps and all(t["task"] == c["task"]["id"] and t["turns"] for t in c["trials"]) for c in cases)
        counts = [sum(t["reward"]["reward"] == 1 for t in c["trials"]) for c in cases]
        assert sum(counts) == wins and counts.count(reps) == whole
        print(f"{name}: {wins}/{n*reps} conversations, {whole}/{n} all trials.")
    paired = load(HISTORY / "retail/matched-v2-v3.json")["rows"]
    assert len(paired) == len({r["task"] for r in paired}) == 17
    for version, folder, expected in [("v2", "formal-v2", 42), ("v3", "formal", 48)]:
        for row in paired:
            trials = load(HISTORY / "retail" / folder / (row["task"] + ".json"))["trials"]
            assert len(trials) == 3 and sum(t["reward"]["reward"] == 1 for t in trials) == row[version]
        assert sum(r[version] for r in paired) == expected
    ops = load(HISTORY / "store-operations.json")
    assert len(ops) == 4 and all(len(runs) == 5 and all(r["passed"] for r in runs.values()) for runs in ops.values())
    print("Matched 17 tasks: v2 42/51, v3 48/51. Store-specific operations 15/15, boundaries 5/5.")
    receipt = load(ROOT / "output/数码店买家全流程/本次业务回执.json")
    waits = []
    for scene in receipt["scenes"]:
        first, last = scene["source_frames"]
        assert scene["frames"] == last - first
        for win in scene["wait_windows"]:
            assert 0 <= win["start"] < win["end"] <= scene["frames"]/25 + .04
            assert any(f.get("request") == win["request"] for f in scene["facts"])
            waits.append(win)
    assert len(waits) == len({w["request"] for w in waits}) == 7
    print("Nine continuous clips; seven on-screen waits linked to request receipts.")


if __name__ == "__main__":
    verify()

