# 织答的测试用例与历轮实验

想看客服为什么进步，可以先打开下表前四行。同一个买家目标有改动前后的对话、工具结果或最终账本，可以找出两版第一次做出不同决定的地方。各组用例有重叠，统计时分别使用各自的分母。

| 从哪例读起 | 怎样对照 | 能看出什么 |
|---|---|---|
| [R08：退款卡与匿名质检](history/panel/R.json) | 搜索 `"id": "R08"`，依次看 `live.turns`、`ledger` 和 `blind.scores` | 首轮展示 72.19 元，第二轮才按买家确认登记。盲评认为少了预览，同一文件保留其原判和依据。 |
| [改单与并行申请](history/tools/paired.json) | 找 `revise` 和 `separate`，比较三个 `arms` 的 `turns`、`snapshots` | “改退贵的”要使旧卡失效；“两份都保留”需要两个独立事项。两个场景都在检验工具合并会不会误合并申请。另有[换订单、换措辞的反序复测](history/tools/transfer.json)。 |
| [H04 / H06：退两件是多少钱、只办灯有没有写入](history/refund-repair.json) | 对比冻结原话回放和自由买家两类轨迹，查看每轮回复、工具和账本 | 同件数乘第一个单价会多算，确认句被拒后仍可能回复“已提交”。另见 [H11 未授权建单与修复](history/handoff.json)。 |
| [官方第 74 题](history/retail/formal/74.json) | 看 `task.user_scenario` 和三次 `trials` 的消息、工具实参、断言、数据库终态奖分 | 把退货款去向政策套用到改单差价，会误导买家接受另一个支付方式。另看 [38 题](history/retail/formal/38.json) 的真实授权与固定取消原因冲突、[68 题](history/retail/formal/68.json) 的金额对但订单指错。 |
| [第 18 题早期三轮](history/retail/fixed12/18.json) | 找出被当作替换目标的 SKU，对照目标商品与原 SKU | 库存有货、工具接受参数，仍可能违反“同产品不同规格”的换货要求。 |

**上下文与成功率配对试验。** 38 段真实客服会话对照分组提示、轻量索引和完整目录共用表头。五款询价的输入减少 47.38%，条件查库存则揭示提前查备选的失败。可逐项核对成功率、字段、错例及供应商回执。[配对实验与复算入口](history/context-quality/README.md)

## 按实验查证

**同题复查版本改动。** v2 与 v3 都测过 17 题，每题各跑三次，会话成功率分别为 82.35% 和 94.12%。第 79 题的通过率从 0% 升至 100%，第 18 题从 100% 降至 66.67%。按题号找到第一次选错订单或商品的工具调用。[17 题对照表](history/retail/matched-v2-v3.json) · [v1 原始扩大批次](history/retail/formal-v1) · [v2 原始扩大批次](history/retail/formal-v2) · [v3 正式批次](history/retail/formal)

另有 5 类店内操作，每种从新库重复运行三次，业务通过率为 100%；同价澄清、购买属性缺证、并存预览、换货差额和关闭模型分别检查一次，五项检查的通过率为 100%。[店内专项操作及边界回执](history/store-operations.json)

| 数据 | 样本、观察对象与指标 | 入口 |
|---|---|---|
| 本店四类固定事项 | 20 个任务模板，各 4 个初态；两个系统各 80 段。每题可读原目标、双方逐轮回复、工具、可见卡片和账本、原始程序分、校准后逐项判据、匿名质检的顺序和理由。 | [售前 P](history/panel/P.json) · [订单 O](history/panel/O.json) · [退款 R](history/panel/R.json) · [投诉 C](history/panel/C.json) |
| 退款工具对照 | 6 个主比较任务和 2 个反序复测任务，每个用相同买家话术分别测三版，共 24 段。一种任务、一个版本只跑一次。 | [主比较](history/tools/paired.json) · [反序复测](history/tools/transfer.json) |
| 本店自由买家 | 12 个新目标，预选 6 个各追加两次，另设 D01 观察项。24 段会话的业务完成率为 79.17%，将重复出卡计作失败时为 75%。专项回放和后续自由复验独立统计。 | [冻结目标和逐项判定](cases.json) · [退款复验](history/refund-repair.json) · [交接复验](history/handoff.json) |
| 本地中文固定脚本 | 相同 12 题在修复前后的完整任务通过率均为 0%。10 项受控对照检查了对象改口、另开申请、同价消歧等局部行为。 | [两次逐题分与受控轨迹](history/reference-controls.json) |
| 官方英文零售环境 | 早期固定 12 题 × 3 次，会话成功率为 94.44%，三次均成功的题目占 83.33%。扩测 10 题各一次，成功率为 90%。正式 test 全部 40 题各跑三次，会话成功率为 88.33%，三次均成功的题目占 72.5%。早期按专项选题，与正式题有交集。 | [早期 12 题](history/retail/fixed12) · [扩测 10 题](history/retail/expansion10) · [正式 40 题](history/retail/formal) |
| 中文知识检索与商户流程 | 检索留出 21 问，含缺证、歧义及适用范围。另用服饰和数码商品族留出，对照商户候选策略的动作、追问和工单终态。 | [检索问题、金标准和分项验收](history/retrieval.json) · [商户候选与现行流程](history/merchant-holdout.json) |
| 演示实录 | 同一订单购买、签收、单件退货、余件投诉。九段录屏、四个章节。录像内七个文字请求的等待可由每段 `wait_windows` 与源帧范围核对。 | [九段办理用例](cases.json) |

英文题每题单独一个 JSON。文件先列模拟买家可知信息、隐藏目标和参考动作，再列每轮对话、工具实参、工具返回及 reward 分解。正式批次按模拟 ID 与冻结成绩表逐一对齐，第 7、8 批采用已经调和过的原始记录。程序判断、GPT-4.1 与 Codex 复核分别标注，23 段复核的逐断言判断见[第七批](history/retail/judge-7.json)和[第八批](history/retail/judge-8.json)。上游的英文任务及合成账户资料来自固定修订的 τ²-bench。[原始题库](https://github.com/sierra-research/tau2-bench/tree/a2c024725189473d2d7cea3a5cfdbcc67478e41f/data/tau2/domains/retail) · [许可证](history/retail/LICENSE.txt)

源码仓库根目录运行 `python scripts/verify_submission.py` 即可从数据复算。源文件指纹见 [SHA-256 清单](history/source-sha256.json)。

每轮客服调用在[业务用量回执](history/business-usage.json)中按会话、答复 ID 和模型请求 ID 对齐，模拟买家用量单列。从源码仓库运行 `python scripts/business_metrics.py --details per-turn.json`，可核对每轮的输入、输出、缓存命中和未命中，以及预览、确认、撤回和工单结果。 [故障与转化链路联测回执](history/business-observation-test.json)单列测试夹具的预期行为。

**固定组的费用集中在哪里。** 按上述导出的四组汇总，以本组 token 总量除以全组总量，再以本组按缓存分档估算的费用除以全组费用。四类会话各占 25%，退款占主客服 token 的 39.20%、估算费用的 37.91%。实际店铺的业务构成会影响这两项占比。

以固定组 R08 为例，客服先试算 72.19 元，再按买家确认登记。按同一档历史高峰价逐轮核算，出预览这一轮占本会话模型费用的 65.80%，确认轮占 34.20%。在 `per-turn.json` 的 `sessions` 里取 R08，逐轮将缓存命中输入、未命中输入与输出 token 分别乘以 0.006、0.30 和 1.20 美元／百万 token，再求和。这个样例定位了预览环节的成本，退款组其他会话可用同一方法复核。[逐请求用量](history/business-usage.json) · [买家原话及两轮账本](history/panel/R.json)

**核对图中的三种用量及数码店的首轮费用。** 在仓库根目录运行上面的 `--details per-turn.json` 命令，再在 PowerShell 执行以下代码。第一组按固定组整批回执求占比，第二组把数码店同一次前端实测的用量和等待时间逐行配对。日期与计价范围见[客服业务与响应体验评测](https://github.com/yhnapoleon/MyShopDiplomatist/blob/main/docs/MENTOR_FEEDBACK.md)。

```powershell
@'
import json
from pathlib import Path

def read(path):
    return json.loads(Path(path).read_text(encoding="utf8"))

rates = {"prompt_cache_hit_tokens": 0.006, "prompt_cache_miss_tokens": 0.30, "completion_tokens": 1.20}

def peak_usd(usage):
    return sum(usage[field] * price for field, price in rates.items()) / 1_000_000

fixed = read("per-turn.json")["summary"]["all"]["service"]
for field, price in rates.items():
    volume = fixed[field] / fixed["total_tokens"]
    spend = fixed[field] * price / 1_000_000 / peak_usd(fixed)
    print(field, f"{volume:.2%} of tokens, {spend:.2%} of estimated cost")

for trial in read("eval/history/stream-live.json")["rows"]:
    usage = trial["known_usage"]
    print(trial["scenario"], usage["total_tokens"], f"USD {peak_usd(usage):.7f}", trial["final_ms"], "ms")
'@ | python -
```

退款成本同题实验覆盖只询价、确认、撤回与改退另一件。[主比较](history/refund-context)按用例保存两版买家对话、卡片、逐轮账本和供应商用量；[R08 反序复验](history/refund-context/reverse)单独统计。从源码仓库运行 `python scripts/refund_context_results.py` 即可按原始回执复算。需要重新调用模型时，配置 `MODULE2_TEST_ADMIN_DSN`、DeepSeek 凭据和项目依赖，运行 `python scripts/compare_refund_context.py R08 R10 R01 change --out .local/refund-main`，再运行 `python scripts/compare_refund_context.py R08 --reverse --out .local/refund-main/reverse`。

[撤销退款后改问尺码](history/refund-context/boundary)单列两版回复及尺码工具的原始查询结果。复现实跑沿用上面的配置，并准备配置说明中的本地 BGE-M3 权重，运行 `python scripts/compare_refund_context.py switch --out .local/refund-main/boundary`。旧订单规格与商品推荐分别检查，推荐需要当前商品的尺码依据。以上实跑命令均会调用模型；离线复算直接使用已保存的回执。

按轮工具选择的[新旧对照](history/refund-routing)保存每轮答复、授权前后的账本、模型请求用量，以及每次请求能否看到商品选码工具。四个纯退款目标与两个跨意图目标分列。[商品编号修正后的复验](history/refund-routing/catalog)沿用两道跨意图题，在工具配置不变的条件下比较修正前后。离线运行 `python scripts/refund_context_results.py --routing` 可复算三组结果。

在上述数据库、DeepSeek 和 BGE-M3 配置就绪后，可从仓库根目录按下列命令重新实跑。第一条复现商品工具只接受商品编号时的行为，第二条接受本店商品编号及其已发布的规格编号。输出目录需为新的实验目录。

```powershell
python scripts/compare_refund_context.py switch mixed R08 R10 R01 change --candidate adaptive --legacy-catalog --out .local/routing-study
python scripts/compare_refund_context.py switch mixed --candidate adaptive --out .local/routing-study/catalog
```

[普通数码订单与责任核查](history/store-return-review.json)保存同单报价、退线试算、撤回账本、三组受控购前对话和逐请求模型用量。购前原话作为回放输入，售后请求经真实客服模型；核对买家页面与专席工单中的双方原话。安装 Edge 和项目依赖，准备测试数据库与模型配置后运行 `npm.cmd run build`，再运行 `python scripts/check_store_return_review.py --result .local/store-return-review.json`。该命令使用独立数据库和模拟订单。

[旧版退款断线错例](history/refund-receipt-loss-baseline.json)与[两种断线回执](history/refund-receipt-loss.json)使用普通同单购买场景。Edge 分别在确认请求发出前和服务端实际返回 202 后断开；刷新后核对能否确认、操作号和资金状态，完成寄回与模拟支付，再对照商品占用和支付回执。沿用上节环境，在仓库根目录运行 `python scripts/check_refund_receipt_loss.py --result .local/refund-receipt-loss.json`。归档的模型用量可用 `python scripts/verify_submission.py` 离线复算。

[买家信任与转化](history/buyer-trust-conversion.json)包含逐消息评价、订单页的标价及报价曝光、支付与售后回执。测试用不同会话回放看价离开、双屏建议无需购买、普通同单付款、直接购买单品和改选评价。仓库根目录运行 `npm.cmd run build` 后，执行 `python scripts/check_business_observation.py --browser --result .local/buyer-trust-conversion.json`。复算归档只需 `python scripts/verify_submission.py`。真实试用名单和观察窗口的确定方法见[买家观测口径](https://github.com/yhnapoleon/MyShopDiplomatist/blob/main/docs/BUYER_METRICS.md)。

[真实数码店流式响应](history/stream-live.json)按四类业务提供 Edge 前台首反馈、最终答复、屏幕上出现的工具回执、供应商首片及用量。[旧版受控回放](history/stream-before.json)和[修复后受控回放](history/stream-controlled.json)采用相同的慢流、首片后断流、重试耗尽及事件推送延迟条件；另有[修复后真实物流回执](history/stream-live-after.json)。配置测试 PostgreSQL、设置 `MODULE2_TEST_ADMIN_DSN`、构建网页后，运行 `python scripts/check_stream_experience.py --mode controlled --result .local/stream.json`。供应商已配置时，`--mode live` 会调用真实模型；可加 `--scenario shipment` 只测物流。离线复算运行 `python scripts/verify_submission.py`。

[工具执行中的屏幕记录](history/tool-activity.json)覆盖慢工具、无效商品行、进度推送不可用，以及模型断流和消息晚到。每个工具场景均从买家输入开始，核对查询对象在工具完成前可见，并在刷新后检查本轮回执。真实模型的[物流查询](history/activity-shipment.json)和[录屏对应回执](history/activity-shipment-recording.json)保留逐帧可见信息、最终答复和逐次调用用量。上述受控命令可加 `--scenario tool_lookup` 单独复验慢查询。

[解决率归档](history/resolution.json)含四类冻结目标逐项判定及独立店铺的受控状态回放。离线运行 `python scripts/verify_submission.py` 对照固定目标、公开消息和支付回执复算。配置测试数据库后运行 `python scripts/check_resolution.py --result .local/resolution.json` 可从买家和坐席 HTTP 入口重放售前、物流、投诉与退款。试用数据库设置 `SERVICE_DATABASE_URL` 后运行 `python scripts/observe_conversation.py <会话UUID> [更多会话UUID]`，查看 `case_resolution` 中各事项的结果、依据、工单号、公开办结消息序号和支付回执。

[补寄履约回放](history/replacement-resolution.json)以同一买家购买的两根同款 HDMI 线作对照，依次复查坐席承诺、原运单、另一订单的有效运单、未登记号码和买家重开。运行 `python scripts/check_replacement_resolution.py --result .local/replacement-resolution.json`。配置模型后加 `--live-intake` 可复测口语投诉和受损商品对照题。[真实模型修订前](history/replacement-intake-before.json) · [真实模型同题复验](history/replacement-intake-live.json) · [规则入口原始回执](history/replacement-intake-rules-before.json)。

试用期间可给 `observe_conversation.py` 加 `--replacement-goals goals.json`。JSON 列表中，每个对象填写 `case_id`、`ticket_ref`、`order`、`line`、`buyer_request`（原话）和 `original_packages`（投诉时冻结的原包裹号列表）。复查时把本工单办结结果写明的新单号填入 `reported_tracking`，缺号时省略。导出的 `replacement_check` 保留号码及承运签收依据。可参照回放文件的 `goal` 与各阶段的 `reported_tracking`。

[已签收的补寄回放](history/replacement-delivery.json)覆盖坐席选中原商品、预留库存、仓库重试、新包裹分站扫描、签收和买家重开；其中 `browser` 保留买家在 Edge 看到的待发货、在途、地图、签收文字。构建网页后运行 `python scripts/check_replacement_resolution.py --browser --result .local/replacement-delivery.json`。当前版本对通过坐席入口登记的补寄自动读取工单、原商品与承运扫描；历史文字承诺仍可用人工冻结的目标复核。

[按需工具同题实测](history/replacement-intake-scoped.json)可用 `SERVICE_CUSTOMER_TOOL_SCOPE=adaptive` 配合 `--live-intake` 复现。模型有随机性，已登记工单、查原单和查包裹均成立的运行可与[原完整工具回执](history/replacement-intake-live.json)比较 token 和固定价格下的估算费用。

[买家查询真实超时](history/tool-timeouts.json)记录订单页物流地图和退款卡店规读取在 Edge 的请求序列、实际 HTTP 状态、买家所见提示、恢复后的回执及专席接手的材料。配置 `MODULE2_TEST_ADMIN_DSN` 并构建网页后，在仓库根目录执行 `python scripts/check_tool_timeouts.py --result .local/tool-timeouts.json`。脚本创建独立 PostgreSQL 库，以排他锁阻塞真实站点或条款读取，并核对阻塞会话。模拟模型负责打开退货核查卡；超时、恢复和建单都经过实际业务接口。归档可用 `python scripts/verify_submission.py` 离线复核。

## 上下文膨胀与工程规模

在完整 Git 克隆的根目录运行 `python scripts/context_engineering_metrics.py --check`。程序读取提交 `2df05a9` 的源码树、固定组请求和同题实验，核对多轮会话首两轮的起始输入，再按供应商请求号关联两道跨意图题主客服的首个、最大和累计输入，并在当前事项组装器上运行可控的长历史样例。归档包含采用的源码版本、两道题的逐调用用量、目录返回规模、字符预算实测与分目录工程量。[逐项数据](history/context-engineering.json) · [同题原始轨迹](history/refund-routing)

核对运行时接口和测试需要项目依赖。配好隔离 PostgreSQL 的 `SERVICE_DATABASE_URL` 及配置说明中的本地 BGE-M3 后运行下面两条命令。第一条按应用导出的 OpenAPI 统计 HTTP 方法与路径，第二条执行可发现的单元及数据库集成测试。测试回执记录跳过、失败和错误，历史实验和浏览器轨迹在本导读各专项中单列。[接口清单与本次测试回执](history/engineering-runtime.json)

```powershell
python -c "from service.app import app; from collections import Counter; print(Counter(m for path in app.openapi()['paths'].values() for m in path if m in {'get','post','put','patch','delete','head','options','trace'}))"
python -m unittest discover -s tests -v
```

[目录回放与分步查询实验](history/catalog-context-optimization.json)记录旧回放、新回放和买家工具在同一数据库快照上的商品数、完整回执字符，以及先给索引再逐款或同批提取详情的累计开销。配置项目依赖后，按配置说明初始化独立测试库并指定 `SERVICE_DATABASE_URL`，从完整 Git 克隆运行 `python scripts/check_catalog_context.py --check`。固定测试驱动只负责发起商品查询，运行不需要模型凭据。[独立报告](https://github.com/yhnapoleon/MyShopDiplomatist/blob/main/docs/CONTEXT_ENGINEERING.md)
