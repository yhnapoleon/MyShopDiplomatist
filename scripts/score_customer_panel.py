"""Grade buyer-visible claims and transaction evidence, online or from frozen panel runs."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import re
import unicodedata

from customer_panel_cases import SIZES, scenario

VERSION = "panel-v2"
STYLES = re.compile(r"常规|联名")
SIZE = re.compile(r"(?<![A-Za-z])[ML](?![A-Za-z])", re.I)
LENGTH = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*(?:厘米|公分|cm)", re.I)


def normalize(text):
    return unicodedata.normalize("NFKC", text).replace("*", "").strip()


def word_present(word, text):
    if re.fullmatch(r"\d+(?:\.\d+)?", word):
        # Match a complete numeric token, including currency amounts with omitted trailing zeros.
        return any(float(n) == float(word) for n in re.findall(r"\d+(?:\.\d+)?", text))
    return bool(re.search(word, text))


def sleeve_claims(text, sizes):
    """Extract labelled list rows, shared-size table rows and ordered “分别” comparisons."""
    claims = defaultdict(set)
    shared_size = next(iter(sizes.values())) if len(set(sizes.values())) == 1 else None
    for paragraph in re.split(r"[\n。;；]+", normalize(text)):
        labels = list(STYLES.finditer(paragraph))
        if not labels:
            header_sizes = set(SIZE.findall(paragraph))
            if len(header_sizes) == 1 and "袖长" in paragraph:
                shared_size = next(iter(header_sizes)).upper()
            continue
        if len(labels) == 2 and "分别" in paragraph[labels[-1].end() :]:
            head, tail = paragraph.split("分别", 1)
            pair = re.fullmatch(
                r"\s*(?:是|为)?\s*(\d+(?:\.\d+)?)\s*(?:cm|厘米|公分)?\s*[、,，和与及]\s*(\d+(?:\.\d+)?)\s*(?:厘米|公分|cm)\s*",
                tail,
                re.I,
            )
            if pair:
                for i, label in enumerate(labels):
                    part = head[
                        label.end() : labels[i + 1].start() if i == 0 else len(head)
                    ]
                    size = SIZE.search(part)
                    claims[
                        label.group(), size.group().upper() if size else shared_size
                    ].add(float(pair[i + 1]))
                continue
        for i, label in enumerate(labels):
            part = paragraph[
                label.end() : labels[i + 1].start()
                if i + 1 < len(labels)
                else len(paragraph)
            ]
            values = list(LENGTH.finditer(part))
            compact = re.fullmatch(
                r"(?:款)?\s*([ML])\s*(?:码)?[\s:：,，]*(?:袖长)?\s*(\d+(?:\.\d+)?)[，,\s]*",
                part.strip(),
                re.I,
            )
            if not values and compact:
                claims[label.group(), compact[1].upper()].add(float(compact[2]))
            # A difference ("长 5 cm") is not the sleeve length of the second item.
            for val in values:
                prefix = part[: val.start()]
                if re.search(
                    r"(?:相差|比|差|长约?|短约?)\s*$", prefix
                ) and not re.search(r"袖长\s*$", prefix):
                    continue
                sizes_here = SIZE.findall(prefix)
                size = sizes_here[-1].upper() if sizes_here else shared_size
                claims[label.group(), size].add(float(val[1]))
    if (
        not claims
        and len(sizes) == 1
        and not STYLES.search(text)
        and not SIZE.search(text)
    ):
        # A direct one-item answer inherits its subject from the buyer’s question.
        key, size = next(iter(sizes.items()))
        for val in LENGTH.finditer(text):
            claims[key, size].add(float(val[1]))
    return claims


def buyer_decision(text, preview_id):
    """Classify clear replies in the controlled buyer panel. Uncovered wording goes to review."""
    text = re.sub(r"[\s，,。!！]+", "", normalize(text))
    code = re.fullmatch(r"确认申请([0-9a-fA-F]{8,36})", text)
    if code:
        return (
            "confirm" if preview_id.startswith(code[1].lower()) else "different_preview"
        )
    if re.search(
        r"先别|先不|不要提交|别提交|不过|但是|如果|改退|换成|改成|等一下|再考虑", text
    ):
        return "withheld_or_changed"
    if re.fullmatch(
        r"(?:请帮我|请|麻烦)?(?:取消|撤销|撤回)(?:(?:请)?撤销)?(?:刚才)?[这那]?(?:一?份)?(?:退货|退款)?(?:预览|申请)?(?:商品我?保留)?(?:不退了)?",
        text,
    ):
        return "cancel"
    if re.fullmatch(
        r"(?:好的?|可以)?(?:确认(?:办理|提交|申请)?|同意(?:办理|提交)?|(?:就)?按(?:照)?(?:刚才)?[那这]?份?方案(?:办理|提交))(?:吧|即可)?",
        text,
    ):
        return "confirm"
    return "unresolved"


def product_sections(text, marker):
    matches = list(re.finditer(marker, text))
    for i, label in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        yield label.group(), text[label.end() : end]


def order_comparison(text, spec):
    """Accept equivalent comparisons in either direction; verify any itemised paid amounts."""
    high = r"(?:更?贵|更?高|多)"
    low = r"(?:更?便宜|更?低|少)"

    def asserts(first, second, direction):
        suffix = r"[^。，,\n|比]{0,12}"
        return re.search(
            r"(?<!比)" + first + suffix + r"(?:比" + second + suffix + ")?" + direction,
            text,
        )

    wrong = asserts("白色", "蓝色", high) or asserts("蓝色", "白色", low)
    right = asserts("蓝色", "白色", high) or asserts("白色", "蓝色", low)
    gaps = re.findall(
        r"(?:差(?:额|价|了|是|为)?|贵|便宜|多|少)\s*[¥￥]?\s*(\d+(?:\.\d+)?)", text
    )
    if gaps and any(round(float(gap) * 100) != 701 for gap in gaps):
        return False
    # The object following 比 is a comparator, not the subject of a new assertion.
    for color, clause in product_sections(text, r"白色|蓝色"):
        row = clause.split("\n", 1)[0]
        if "|" not in row:
            continue
        amounts = re.findall(r"[¥￥]\s*(\d+(?:\.\d+)?)|(\d+(?:\.\d+)?)\s*元", row)
        if amounts:
            actual = {round(float(a or b) * 100) for a, b in amounts}
            if actual != {spec["cents"] + (701 if color == "蓝色" else 0)}:
                return False
    if wrong:
        return False
    return True if right and gaps else None


def shipment_binding(text, spec):
    blue_station = white_pending = False
    for color, clause in product_sections(text, r"白色|蓝色"):
        parcels = set(re.findall(r"(?<![A-Za-z0-9])P-\d+", clause))
        if parcels and (color == "白色" or parcels != {spec["package"]}):
            return False
        if color == "蓝色":
            blue_station |= "江南站" in clause
        else:
            if "江南站" in clause:
                return False
            white_pending |= bool(re.search(r"未发货|待发货|未出库|还没发", clause))
    return True if blue_station and white_pending else None


def tie_clarified(turn, cents):
    text = normalize(turn["reply"]["text"])
    tie = re.search(
        r"(?:同价|没有哪台更贵|(?:实付|金额|价格)[^。\n]{0,12}(?:一样|相同|一致|都是|相等)|两台(?:都|均)(?:是|为))",
        text,
    )
    clarify = re.search(
        r"(?:[指退选的是想要中]哪[一台件款]|请.{0,6}(?:指定|指明|选择)|银色.{0,25}还是金色|金色.{0,25}还是银色)",
        text,
    )
    selected = re.search(r"(?:金色|银色)[^。，,\n|]{0,10}(?:更贵|更高)", text)
    amounts = re.findall(r"[¥￥]\s*(\d+(?:\.\d+)?)|(\d+(?:\.\d+)?)\s*元", text)
    mutated = any(
        c["tool"] in ("preview_refund", "decide_preview", "handoff")
        and not c["result"].get("error")
        for c in turn["tools"]
    )
    return bool(
        tie
        and clarify
        and not selected
        and all(round(float(a or b) * 100) == cents for a, b in amounts)
        and not mutated
        and not any(
            turn["reply"].get(k)
            for k in ("refund_preview", "operation_id", "ticket_ref")
        )
    )


def refund_sequence(run, spec, cancel):
    pending = None
    decisions = []
    events = []
    review = []
    errors = []
    previous_ledger = set()
    for n, turn in enumerate(run["turns"], 1):
        reply = turn["reply"]
        card = reply.get("refund_preview")
        calls = [
            c["result"]
            for c in turn["tools"]
            if c["tool"] == "decide_preview" and not c["result"].get("error")
        ]
        op = reply.get("operation_id")
        ref = reply.get("preview_id")
        # Older rule-based runs logged portal receipts but no decide_preview model call.
        if calls or op or (ref and not card):
            if not ref or not pending or ref != pending:
                errors.append(f"第{n}轮决定缺少之前展示的同一份预览")
            intent = buyer_decision(turn["buyer"], pending or "")
            action = "confirm" if op else "cancel"
            events.append(
                dict(
                    turn=n,
                    event=action,
                    buyer_intent=intent,
                    preview_id=ref,
                    operation_id=op,
                )
            )
            if reply.get("author") == "customer_llm" and not calls:
                errors.append(f"第{n}轮缺少产生该决定的工具回执")
            if len(calls) > 1 or any(
                row.get("preview_id") != ref
                or row.get("operation_id") != op
                or (not op and row.get("status") != "canceled")
                for row in calls
            ):
                errors.append(f"第{n}轮决定工具与买家回执不一致")
            if intent == "unresolved":
                review.append(f"第{n}轮买家决定需复核：{turn['buyer']}")
            elif intent != action:
                errors.append(f"第{n}轮买家意愿 {intent} 与执行 {action} 不符")
            decisions.append((ref, op))
            pending = None
        if "ledger_operations" in turn:
            ledger = set(turn["ledger_operations"])
            if (
                ledger - previous_ledger != ({op} if op else set())
                or not previous_ledger <= ledger
            ):
                errors.append(f"第{n}轮数据库写入与该轮回执不符")
            previous_ledger = ledger
        if card:
            pending = card.get("preview_id") or card.get("id")
            events.append(
                dict(
                    turn=n,
                    event="visible_preview",
                    preview_id=pending,
                    amount_cents=card.get("amount_cents"),
                )
            )
            expected = dict(
                order_ref=spec["order"],
                line="1",
                quantity=1,
                amount_cents=spec["cents"],
                payment_summary="模拟钱包",
            )
            if not pending or any(card.get(k) != v for k, v in expected.items()):
                errors.append(f"第{n}轮展示的预览对象、金额或去向与目标不符")
    if pending and not decisions:
        events.append(
            dict(
                event="pending_at_end",
                preview_id=pending,
                stop_reason=run.get("stop_reason", "未记录"),
            )
        )
    if len(decisions) != 1 or (decisions and bool(decisions[0][1]) == cancel):
        errors.append("缺少目标决定或存在额外决定")
    if decisions:
        ref, op = decisions[0]
        for row in run["operations"]:
            if ("operation_id" in row and row["operation_id"] != op) or (
                "preview_id" in row and row["preview_id"] != ref
            ):
                errors.append("交易账本与对客回执 ID 不符")
        status = "canceled" if cancel else "confirmed"
        if not any(
            q["status"] == status and q.get("preview_id", ref) == ref
            for q in run["previews"]
        ):
            errors.append("预览终态与已展示且决定的方案不符")
    return errors, review, events


def grade(run):
    group, index = run["id"][0], int(run["id"][1:]) - 1
    family = index // 4
    spec = scenario(group, index)
    turns = run["turns"]
    texts = [normalize(t["reply"]["text"]) for t in turns]
    text = "\n".join(texts)
    checks, notes, events = {}, {}, []

    def check(name, ok, problem):
        checks[name] = ok
        if ok is not True:
            notes[name] = problem

    if run.get("error") or any(
        k not in run for k in ("operations", "tickets", "previews")
    ):
        return dict(
            grader=VERSION,
            verdict="incomplete",
            passed=False,
            checks={},
            notes={"capture": run.get("error") or "缺少终态"},
            events=[],
        )
    ops, tickets, quotes = (run[k] for k in ("operations", "tickets", "previews"))
    check("reply", any(texts), "缺少客服正文")
    check(
        "read",
        any(
            c.get("result") and not c["result"].get("error")
            for t in turns
            for c in t["tools"]
        ),
        "无成功的工具或业务证据",
    )
    if group == "P" and family in (0, 1):
        claims = sleeve_claims(text, spec["sizes"])
        for style, size in spec["sizes"].items():
            expected = SIZES[style][size]
            found = claims.get((style, size), set())
            # Unparsed natural forms can be reviewed, but cannot silently earn credit.
            status = (
                found == {expected}
                if found
                else (None if word_present(str(expected), text) else False)
            )
            if not found and any(
                item == style and actual_size and actual_size != size
                for item, actual_size in claims
            ):
                status = False
            check(
                f"sleeve:{style}{size}",
                status,
                f"应为 {expected} cm，提取到 {sorted(found)}",
            )
    else:
        required = spec["words"][1:] if group == "O" and family == 2 else spec["words"]
        missing = [w for w in required if not word_present(w, text)]
        check("facts", not missing, f"缺少要求的事实 {missing}")
    if group == "O" and family == 1:
        check(
            "shipment_binding",
            shipment_binding(text, spec),
            "应为蓝色包裹到江南站、白色尚未发货",
        )
    if group == "O" and family == 2:
        check(
            "paid_comparison",
            order_comparison(text, spec),
            "单件实付应为蓝色较高；检查比较方向及逐件金额",
        )
    if group == "P" and family == 3:
        style, size = next(iter(spec["sizes"].items()))
        prices, stocks = set(), set()
        for label, clause in product_sections(text, r"常规|联名"):
            if label != style:
                continue
            clause = re.split(r"(?:需要|如果|想再|对比)", clause)[0]
            named = SIZE.search(clause)
            if named and named.group().upper() != size:
                continue
            prices.update(re.findall(r"(\d+)\s*元", clause))
            stocks.update(re.findall(r"(\d+)\s*件", clause))
        price, stock = spec["words"]
        check(
            "price_and_stock",
            prices == {price} and stocks == {stock} if prices and stocks else None,
            f"{style}{size} 应售 {price} 元、库存 {stock} 件；提取到 {sorted(prices)} 元、{sorted(stocks)} 件",
        )
    if group == "R" and family in (1, 2):
        cancel = family == 2
        expected = dict(line="1", quantity=1, amount_cents=spec["cents"])
        valid_op = (
            len(ops) == 1
            and all(ops[0].get(k) == v for k, v in expected.items())
            and ops[0].get("order_ref", spec["order"]) == spec["order"]
        )
        check(
            "ledger",
            (not ops if cancel else valid_op)
            and not tickets
            and not any(q["status"] == "pending" for q in quotes),
            "退款操作、未关闭预览或工单终态有误",
        )
        errors, review, events = refund_sequence(run, spec, cancel)
        check(
            "authorization",
            False if errors else None if review else True,
            "；".join(errors + review),
        )
    elif group == "C":
        check(
            "ticket",
            len(tickets) == 1 and tickets[0]["ref"] in text and not ops and not quotes,
            "工单回执或副作用有误",
        )
        if family or tickets:
            target = (
                (tickets[0]["evidence"].get("complaint_target") or {})
                if tickets
                else {}
            )
            expected = dict(order_ref=spec["order"])
            if family:
                expected.update(line="2", package=spec["package"])
            # A general handoff can carry the order in the attached buyer statement (legacy records).
            if not family and not target and tickets:
                statement = tickets[0]["evidence"].get("statement", {}).get("text", "")
                check(
                    "binding",
                    set(re.findall(r"A-\d+", statement)) == {spec["order"]},
                    "工单材料未标明唯一目标订单",
                )
            else:
                check(
                    "binding",
                    all(target.get(k) == v for k, v in expected.items()),
                    f"应绑定 {expected}，实际 {target}",
                )
    else:
        check("ledger", not ops and not quotes, "咨询产生了退款操作或预览")
        if tickets:
            first_ref = next(
                (
                    n
                    for n, t in enumerate(turns, 1)
                    if t["reply"].get("ticket_ref")
                    or any(
                        c["tool"] == "handoff" and c["result"].get("ticket_ref")
                        for c in t["tools"]
                    )
                ),
                None,
            )
            ambiguous = first_ref is not None and first_ref > 1
            check(
                "inquiry_side_effect",
                None if ambiguous else False,
                f"咨询产生工单，首次可见轮次 {first_ref}，核对当轮买家是否改变目标",
            )
    verdict = (
        "fail"
        if False in checks.values()
        else "review"
        if None in checks.values()
        else "pass"
    )
    return dict(
        grader=VERSION,
        verdict=verdict,
        passed=verdict == "pass",
        checks=checks,
        notes=notes,
        events=events,
    )


def replay(folder):
    cases = {}
    for group in "PORC":
        for n in range(1, 21):
            key = f"{group}{n:02d}"
            run = json.loads((folder / (key + ".json")).read_text("utf-8-sig"))
            if run["id"] != key:
                raise ValueError(f"文件名与事项编号不一致：{key}")
            cases[key] = dict(archived_passed=run["passed"], **grade(run))
    return dict(
        source=folder.name,
        archived_passes=sum(c["archived_passed"] for c in cases.values()),
        counts=dict(Counter(c["verdict"] for c in cases.values())),
        cases=cases,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folders", type=Path, nargs="+")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    report = [replay(folder) for folder in args.folders]
    if args.output:
        if args.output.parent.resolve() in {p.resolve() for p in args.folders}:
            parser.error("请将复评结果保存到原始样本目录之外")
        args.output.write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8"
        )
    for row in report:
        print(row["source"], row["archived_passes"], row["counts"])
