# 配置说明

以下命令在 Windows PowerShell 中执行。准备 Git、Python 3.13 和 Node.js 22.12 或更高版本。应用包含 React 前端、FastAPI 服务、PostgreSQL 和退款 worker。完整买家对话还需要本地知识编码器与可用的 DeepSeek 密钥。

## 安装依赖与知识编码器

```powershell
git clone https://github.com/yhnapoleon/MyShopDiplomatist.git
cd MyShopDiplomatist
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-encoder.txt
npm.cmd ci
.\.venv\Scripts\python.exe scripts/setup_encoder.py
```

下载脚本将 `BAAI/bge-m3` 固定在修订 `5617a9f61b028005a4858fdac845db406aefb181`，按六个文件的 SHA-256 校验，模型位于 `.local/models/bge-m3`。首次安装需要网络。

## 启动与登录

在启动终端设置 `DEEPSEEK_API_KEY`，也可通过 `DEEPSEEK_KEY_FILE` 指向自己的密钥文件。以下示例采用文件方式，请把路径换成本机已有文件。`DEEPSEEK_MODEL` 默认值为 `deepseek-flash`。

```powershell
$env:DEEPSEEK_KEY_FILE = 'C:\path\to\deepseek-key.txt'
npm.cmd start
```

启动器构建前端，初始化本机 PostgreSQL 并执行迁移，然后启动 API 和退款 worker。默认服务端口为 8768，数据库端口为 55439。需要换端口时，在启动前设置 `SERVICE_PORT` 或 `SERVICE_PG_PORT`；使用已有 PostgreSQL 时设置 `SERVICE_DATABASE_URL` 为对应的连接串。

| 入口 | 访问方式与用途 |
| --- | --- |
| 买家页面 | 打开 `http://127.0.0.1:8768/`，使用演示账号 `lin`、密码 `ZhidaDemo26`，首页选择“随行数码”。输入“想在柜台装个双屏，该怎么买啊”，查看选择卡并继续回答现场条件 |
| 坐席台 | 打开 `http://127.0.0.1:8768/?view=desk`，使用 `digital-desk` 登录，查看工单、证据和领取状态 |
| 商户运营页 | 打开 `http://127.0.0.1:8768/?view=releases`，使用 `digital` 登录，查看商户配置及发布记录 |

上述演示账号共用密码 `ZhidaDemo26`。知识编码器可以复用本机已有的相同修订权重，通过 `SERVICE_BGE_MODEL_DIR` 指向目录，并用 `SERVICE_EMBEDDING_PYTHON` 选择安装了编码依赖的 Python。

## 验证服务与复查实验

在仓库根目录打开另一个 PowerShell 窗口。第一条从逐题结果复算本店固定集、独立买家和英文正式批次的指标，并核对视频中的成交、退款与投诉回执。第二条用保存的完整买家对话和逐段复核记录，重判本店独立测试。两条均无需调用模型。

```powershell
.\.venv\Scripts\python.exe scripts/verify_submission.py
.\.venv\Scripts\python.exe scripts/score_customer_holdout.py
```

本店冻结目标见 `research/customer_holdout_01.json`，逐轮记录位于 `output/llm-service/customer-holdout-01`，可对照买家消息、工具参数和最终账本。英文评测的逐题分数及独立复算回执位于 [逐题结果](evidence/retail-v3.json)及[独立复算回执](evidence/retail-verification.json)。

如需重新生成退款对话，保持本机 PostgreSQL 运行并配置模型密钥。以下命令使用隔离数据库，将新结果写入带时间戳的目录。一组重放固定买家原话，另一组让买家模型根据目标自由对话，均会产生模型调用费用。

```powershell
$out = "output/llm-service/refund-recheck-$(Get-Date -Format yyyyMMdd-HHmmss)"
.\.venv\Scripts\python.exe scripts/check_refund_dialogue.py "$out/replay"
.\.venv\Scripts\python.exe scripts/check_customer_holdout.py 1 --only H04 H05 H06 H07 H08 H11 --output "$out/free"
```

重新录制四章演示还需要 Edge、Playwright 的 FFmpeg 和系统 FFmpeg。安装前两项对应组件后，运行 `npx.cmd playwright-core install ffmpeg` 并确认 `ffmpeg -version`、`ffprobe -version` 可用。录制脚本按场校验业务数据，合片入口导出章节并完整解码成片。[完整场景与命令](../output/数码店买家全流程/演示脚本与场景.md)

### 业务指标与故障复验

在仓库根目录直接运行 `python scripts/business_metrics.py --details per-turn.json`，从保存的供应商回执和固定场景账本重算，不需要模型密钥。

在有本店读取权限的环境，将 `SERVICE_DATABASE_URL` 指向应用数据库。运行 `python scripts/observe_conversation.py 会话UUID [更多会话UUID ...] --window-hours 24`，按去重后的会话名单导出逐轮信号与业务回执。首次可购报价可以来自普通同单核价或聊天中的双屏方案。到期且先后顺序可核对的报价会话进入分母，其中在窗口内有支付回执的会话进入分子。未到期与时间不明的会话单列。单品标价进入视口后付款另算。信任观测分别报告评价覆盖率和作答者中的自报信任比例，无人评价时后者为空。[各环节定义、字段与回访命令](BUYER_METRICS.md)

本机 PostgreSQL 已启动后，在已安装项目依赖的 Python 环境运行 `python scripts/check_business_observation.py`。测试创建并清理独立测试库，使用可控模型流，无需供应商额度；已有数据库可通过 `MODULE2_TEST_ADMIN_DSN` 指向有测试建库权限的连接。已安装 Edge 时先运行 `npm.cmd run build`，再加 `--browser` 检查买家实际看到的进度和评价入口。

商品查询和按身高体重选码都支持本店商品编号与订单上的规格编号。模型默认可使用本轮获准的全部工具。对照实验可设置 `$env:SERVICE_CUSTOMER_TOOL_SCOPE='adaptive'` 再启动客服；明确退款时只发送退款相关工具说明，同轮其他业务可展开工具，下一条买家消息重新选择。设为 `full` 可恢复默认配置。[逐轮结果与复现命令](../eval/README.md)
