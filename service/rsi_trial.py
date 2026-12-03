"""Equal-budget local transfer test. Unseen L-size world, same product family."""
from copy import deepcopy

from . import merchant_releases as releases
from .rsi_replay import fit, replay
from .rsi_search import compare, propose


def trial(store, cur, training_run):
    shop = "apparel"
    parent = releases.current(cur, shop)
    if training_run["parent_id"] != parent["release_id"]:
        raise ValueError("该对照需在训练回执的父版运行")
    learned = training_run["report"].get("learned_guard")
    if learned != "service_mode":
        raise ValueError("缺少从训练回退提取的条件")
    # A new size-specific merchant rule asks for confirmation even in direct mode.
    config = deepcopy(parent["config"])
    rules = config["flow"]["nodes"]["resolve"]["routes"]["rules"]
    rules.insert(0,dict(when=[dict(field="target_sku",op="present"),
                              dict(field="target_size",op="eq",value="L")],next="choose"))
    question = "比较联名款 L 和常规款 L 的袖长"
    discovery = fit("new_direct",question,"direct",False,size="L",split="discovery")
    evaluation = [fit("direct_L","常规款 L 和联名款 L 袖长分别多少？","direct",False,size="L"),
                  fit("guided_L","常规款 L 和联名款 L 袖长分别多少？","guided",True,size="L"),
                  fit("ambiguous_L","比较两款袖长，两款都是 L","direct",True,size="L")]
    seen = replay(store,cur,shop,parent,config,[discovery])[discovery["key"]]
    baseline = replay(store,cur,shop,parent,config,evaluation)
    rows = {}
    for name, guard in (("I0",None),("I1",learned)):
        candidate, patch = propose(config,discovery,seen,guard)
        measured = replay(store,cur,shop,parent,candidate,evaluation)
        rows[name] = dict(patch=patch,comparison=compare(baseline,measured),rows=measured,
                          candidates=1,model_calls=0,tokens=0)
    return dict(training_run=str(training_run["id"]), learned_from="S1/direct",
                discovery=discovery,discovery_trace=seen, evaluation=evaluation,baseline=baseline,
                methods=rows,episodes=1+len(evaluation)*3,unseen_product_families=0)
