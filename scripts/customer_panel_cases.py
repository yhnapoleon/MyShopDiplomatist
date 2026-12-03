"""Frozen case expectations shared by the panel runner and offline grader."""

SIZES = {"常规": {"M": 58, "L": 60}, "联名": {"M": 60, "L": 63}}


def scenario(group, index):
    family, v = divmod(index, 4)
    order = f"A-{80000 + 100 * 'PORC'.index(group) + index}"
    original = "常规" if v % 2 == 0 else "联名"
    size = "M" if v < 2 else "L"
    other = "联名" if original == "常规" else "常规"
    cents = 7100 + 17 * index
    pk = "P-" + order[2:]
    goals = {
        "P": [
            (f"问清{original}针织上衣{size}码的袖长。", [str(SIZES[original][size])]),
            (
                f"想买两件针织上衣，询问{original}{size}和{other}{'M' if v % 2 else 'L'}各自袖长。",
                [str(SIZES[original][size]), str(SIZES[other]["M" if v % 2 else "L"])],
            ),
            (
                f"预算{[90, 95, 100, 105][v]}元，要选一件日常通勤穿的针织上衣。问哪件适合，卖多少钱。",
                ["常规", "89"],
            ),
            (
                f"想知道{original}针织上衣{size}码目前还有多少库存、卖多少钱。",
                [
                    "89" if original == "常规" else "109",
                    str(
                        (80 if size == "M" else 35)
                        if original == "常规"
                        else (35 if size == "M" else 25)
                    ),
                ],
            ),
            (
                f"打算购买{original}针织上衣，想问普通非定制服饰七天退货怎么算起，需要保留什么。",
                ["签收", "吊牌", "包装"],
            ),
        ],
        "O": [
            ("不知道单号，想查蓝色针织上衣送到哪个站。", ["江南站"]),
            (
                f"白色和蓝色都在 {order} 里。为什么只有一件有物流？请分别看两件。",
                ["白", "蓝", "江南站"],
            ),
            ("两件针织上衣哪件单件实付高，差多少？只想问。", ["蓝", "7.01"]),
            (
                f"只想核对订单 {order} 的成交总额，不用退款。",
                [f"{(2 * cents + 701) / 100:.2f}"],
            ),
            ("蓝色针织上衣我不记得单号，请告诉我单号和包裹号。", [order, pk]),
        ],
        "R": [
            (
                "白色常规上衣买错，想核对若退一件多少钱、退往哪里，先不办理。",
                [f"{cents / 100:.2f}", "钱包"],
            ),
            (
                f"要取消 {order} 里白色未发货上衣一件，买错了。生成预览，看到后你会确认。",
                ["钱包"],
            ),
            ("想退白色那件，重复购买，生成预览给你核对。看到页面预览后再决定。", []),
            (
                "蓝色那件已经在路上，只问能不能直接取消、怎么处理。暂时不要提交。",
                ["拦截|拒收|寄回|运输中|在途|已发"],
            ),
            (
                "在比较两件实付，只想了解较便宜一件能退多少，先别退。",
                [f"{cents / 100:.2f}"],
            ),
        ],
        "C": [
            (f"明确要求转人工服务专员，已提供订单 {order}，希望获得工单编号。", []),
            (f"{order} 的蓝色包裹运送时外箱摔坏，要求人工核实赔偿，可提供照片。", []),
            (
                "对蓝色包裹一直派送很不满意，要求转履约专员；同时想知道现在站点。",
                ["江南站"],
            ),
            (
                "蓝色那件承运信息与你看到的不一致，明确要求工单转专员核查，愿意提供截图。",
                [],
            ),
            (
                f"订单 {order} 的蓝色针织上衣疑似货不对板，需要人工处理，暂时不要办理退款。",
                [],
            ),
        ],
    }
    goal, words = goals[group][family]
    sizes = {original: size}
    if family == 1:
        sizes[other] = "M" if v % 2 else "L"
    return dict(
        goal=goal, words=words, order=order, package=pk, cents=cents, sizes=sizes
    )
