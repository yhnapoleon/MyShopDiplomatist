"""Bounded trace-driven edits to registered merchant branch routes."""
from copy import deepcopy
from itertools import zip_longest

from . import merchant_releases as releases
from .rsi_replay import cases, replay

SUITE = "merchant-consultation-v2"


def compare(before, after):
    fixed, lost, critical, details = [], [], [], {}
    for key, old in before.items():
        new = after[key]
        if new["passed"] != old["passed"]:
            (fixed if new["passed"] else lost).append(key)
        for check, good in old["checks"].items():
            if good and not new["checks"][check] and check != "interaction":
                critical.append(f"{key}.{check}")
        old_path = [node for t in old["turns"] for node in t["nodes"]]
        new_path = [node for t in new["turns"] for node in t["nodes"]]
        divergence = next(([a,b] for a,b in zip_longest(old_path,new_path) if a != b), None)
        details[key] = dict(first_divergence=divergence, turns=[len(old["turns"]),len(new["turns"])])
    return dict(fixed=fixed, lost=lost, critical=critical, details=details,
                eligible=bool(len(fixed) > len(lost) and not critical and not lost))


def propose(config, spec, observed, guard=None):
    """Find the edge taken in the trace and a compatible destination in this graph."""
    if observed["passed"]:
        return None
    nodes = config["flow"]["nodes"]
    path = observed["turns"][0]["nodes"]
    if spec["kind"] == "fit":
        if not all(v for k,v in observed["checks"].items() if k != "interaction"):
            return None
        field, op, value = "target_sku", "present", None
        kind, attribute, expected = (("ask","surface","variant_picker") if spec["ask"] else
                                     ("read","tool","search_knowledge"))
    else:
        if spec["expected"] != "unsupported" or not observed["ticket"] or not observed["checks"]["facts"]:
            return None
        field, op, value = "evidence_status", "eq", "unsupported"
        kind, attribute, expected = "finish", "surface", "compatibility_matrix"
    destination = next((name for name,node in nodes.items() if node["kind"] == kind
                        and node.get(attribute) == expected), None)
    if not destination:
        return None
    for node_id, taken in zip(path, path[1:]):
        node = nodes[node_id]
        if node["kind"] != "branch" or taken == destination:
            continue
        rules = node["routes"]["rules"]
        for i, rule in enumerate(rules):
            if rule["next"] != taken or not any(
                c["field"] == field and c["op"] == op and c.get("value") == value for c in rule["when"]
            ):
                continue
            changed = deepcopy(config)
            target = changed["flow"]["nodes"][node_id]["routes"]["rules"]
            replacement = dict(when=deepcopy(rule["when"]), next=destination)
            if guard and not any(c["field"] == guard for c in rule["when"]):
                replacement["when"].append(dict(field=guard, op="eq", value=spec["mode"]))
                target.insert(i, replacement)
            else:
                target[i] = replacement
            changed["flow"]["revision"] += 1
            releases.preview(changed, config["flow"]["merchant"])
            return changed, dict(node=node_id, before=rule, after=replacement, index=i,
                                 operation="insert" if len(target)>len(rules) else "replace")
    return None


def learn_guard(spec, regressions):
    # Specialize only when an observed counterexample has a different explicit preference.
    if spec["kind"] == "fit" and any(r["kind"] == "fit" and r["mode"] != spec["mode"] and
                                      r["ask"] != spec["ask"] for r in regressions):
        return "service_mode"
    return None


def experiment(store, cur, shop, parent, *, manual=None, source=None):
    specs = cases(shop)
    if source:
        discovery = next(s for s in specs if s["split"] == "discovery")
        discovery.update(question=source["question"], mode=source["mode"])
    by_key = {s["key"]:s for s in specs}
    config = parent["config"]
    baseline = replay(store, cur, shop, parent, config, specs)
    report = dict(suite=SUITE, cases=specs, source=source, baseline=baseline,
                  knowledge=parent["knowledge_release_id"], candidates=[], method="bounded_trace_edit",
                  budget=dict(generations=2, candidates_per_generation=1, model_calls=0, tokens=0),
                  pilot=dict(eligible=False, unseen_families=0, required=2))
    def evaluate_candidate(candidate, origin, patch, feedback, research_parent, previous):
        rows = replay(store, cur, shop, parent, candidate, specs)
        item = dict(id="S" + str(len(report["candidates"])+1), research_parent=research_parent,
                    origin=origin, patch=patch, feedback=feedback, config=candidate, rows=rows,
                    vs_active=compare(baseline, rows), vs_parent=compare(previous, rows))
        report["candidates"].append(item)
        return item

    if manual:
        earlier = config["flow"]["nodes"]
        later = manual["config"]["flow"]["nodes"]
        edits = [{"node": node, "before": earlier.get(node), "after": later.get(node)}
                 for node in sorted(earlier.keys() | later.keys()) if earlier.get(node) != later.get(node)]
        evaluate_candidate(manual["config"], "merchant_draft",
                           {"draft": manual["id"], "nodes": edits, "entry": [config["flow"]["entry"],
                            manual["config"]["flow"]["entry"]]}, [], "S0", baseline)
    else:
        for spec in specs:
            key = spec["key"]
            if spec["split"] != "discovery" or baseline[key]["passed"]:
                continue
            proposal = propose(config, spec, baseline[key])
            if not proposal:
                continue
            candidate, patch = proposal
            first = evaluate_candidate(candidate, "trace_edit", patch, ["S0/"+key], "S0", baseline)
            losses = first["vs_active"]["lost"]
            guard = learn_guard(spec, [by_key[k] for k in losses])
            if guard:
                # Narrow the first edit: restore its overwritten edge, then insert the
                # scoped replacement immediately above it. Other parent edits survive.
                repaired = deepcopy(candidate)
                repaired["flow"]["nodes"][patch["node"]]["routes"]["rules"][patch["index"]] = deepcopy(patch["before"])
                second = propose(repaired, spec, baseline[key], guard)
                if second:
                    revised, diff = second
                    evaluate_candidate(revised, "counterexample_refinement", diff,
                                       ["S0/"+key]+["S1/"+k for k in losses], first["id"], first["rows"])
                    report["learned_guard"] = guard
            break
    report["episode_count"] = (1+len(report["candidates"]))*len(specs)
    return report
