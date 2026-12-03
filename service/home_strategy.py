"""Rank actionable buyer cards. Candidate adjustments come only from calibration misses."""

from functools import lru_cache

FEATURES = (
    "return_action",
    "due_soon",
    "complaint",
    "exception",
    "pinned",
    "shipping",
    "dispatch",
    "recent",
    "shopping",
)
S0 = {"shopping": 1}
S1 = {"shipping": 3, "shopping": 1}

# Each calibration visit contains competing cards and the action the buyer came to take.
CALIBRATION = [
    (["shopping", "dispatch"], 1),
    (["shipping", "return_action"], 1),
    (["shipping", "complaint"], 1),
    (["shipping", "shipping exception"], 1),
    (["shipping", "shipping pinned"], 1),
    (["shipping", "shipping recent"], 1),
    (["shipping recent", "shipping pinned"], 1),
    (["shipping pinned", "complaint"], 1),
    (["complaint", "return_action due_soon"], 1),
    (["return_action", "return_action due_soon"], 1),
    (["shipping exception", "complaint"], 1),
    (["shipping", "dispatch"], 0),
    (["dispatch", "shopping"], 0),
    (["return_action", "shipping exception"], 0),
    (["shipping pinned", "shipping exception"], 1),
    (["return_action", "complaint"], 1),
]


def score(features, weights):
    return sum(weights.get(k, 0) for k in features)


def winner(visit, weights):
    options, _ = visit
    return max(range(len(options)), key=lambda i: score(options[i].split(), weights))


@lru_cache
def learned():
    weights, trace = dict(S1), []
    # Update only features distinguishing the requested card from the wrong winner.
    for epoch in range(64):
        missed = 0
        visits = CALIBRATION + [
            (options[::-1], 1 - goal) for options, goal in CALIBRATION
        ]
        for index, (options, expected) in enumerate(visits):
            predicted = winner((options, expected), weights)
            if predicted == expected:
                continue
            before, after = (
                set(options[predicted].split()),
                set(options[expected].split()),
            )
            for k in after - before:
                weights[k] = weights.get(k, 0) + 1
            for k in before - after:
                weights[k] = weights.get(k, 0) - 1
            trace.append(
                dict(
                    pass_no=epoch + 1,
                    visit=index,
                    wrong=options[predicted],
                    expected=options[expected],
                    weights=dict(weights),
                )
            )
            missed += 1
        if not missed:
            break
    return weights, trace


def rank(cards, preferences, version="S2", target=None):
    if not cards:
        return []
    weights = {"S0": S0, "S1": S1, "S2": learned()[0]}[version]
    if preferences.get("standard"):
        weights = S0

    def priority(card):
        features = list(card["features"])
        if card["id"] == preferences.get("pinned"):
            features.append("pinned")
        return (
            target is not None and card["id"] == target,
            score(features, weights),
            card.get("time") or "",
            card["id"],
        )

    return sorted(
        (
            c
            for c in cards
            if c["id"] not in (preferences.get("hidden") or [])
            or c["id"] == target
            or c["id"] == "shop"
        ),
        key=priority,
        reverse=True,
    )
