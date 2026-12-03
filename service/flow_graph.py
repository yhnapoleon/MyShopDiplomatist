"""Traverse the published DAG. The caller supplies preview or live slot values."""
def matches(condition, slots):
    value = slots.get(condition["field"])
    if condition["op"] == "eq":
        expected = condition["value"]
        return type(value) is type(expected) and value == expected
    present = value is not None and value != ""
    return present if condition["op"] == "present" else not present


def walk(flow, slots, start=None):
    key = start or flow["entry"]
    while True:
        node = flow["nodes"][key]
        yield key, node
        if node["kind"] in ("finish", "handoff"):
            return
        if node["kind"] == "branch":
            routes = node["routes"]
            key = next((r["next"] for r in routes["rules"] if all(matches(c, slots) for c in r["when"])),
                       routes["default"])
        else:
            key = node["next"]
