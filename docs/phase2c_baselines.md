# Phase 2C Baseline 实验与评测集成

真实模型运行数为 **0**。本地没有 `CONTEXTGUARD_LLM_MODEL`、`CONTEXTGUARD_LLM_API_KEY` 或 `.env`。正式入口在发送请求和创建实验目录之前返回 `LLM failure (configuration)`。目前没有真实开发集对比、真实回答案例、供应商用量或实际费用。下文的校准样例由人工构造，HTTP 响应用于离线测试。

## 实验设计

| 方法 | 输入和策略 |
| --- | --- |
| Direct LLM | 仅把原始问题交给模型。基线生成路径无需 SQLite、Qdrant 或 Embedding。 |
| Vanilla RAG | 从可信身份的所有授权项目及全局候选取 Dense Top-K。项目和角色 ACL 始终生效，撤销记录排除。历史、未来和待确认版本可进入排序。 |
| Metadata-aware RAG | 使用相同的 SQLite 快照、角色 ACL 和索引，在可信当前项目及全局范围内执行 Dense 与中文 BM25 的 RRF。按照固定 `as_of` 和证据资格选取版本。明确历史查询使用开发集提供的历史模式，待确认背景开关关闭。 |

三种方法共享 OpenAI-compatible Provider、模型、基础回答约束、问题、可信身份、评测时点和快照。默认温度为 0，生成上限为 512 tokens。两种 RAG 共享 Top-K 5 和 `[E1]` 引文协议。RRF 的 `k=60`，两路深度各为 30。基线直接使用现有提示和单轮接口。评测请求保留固定会话历史，但现有基线不会把历史转发给模型。澄清、拒答和待确认等业务状态按基线实际产出评分。

默认开发快照为 `synthetic-2026-07-before`。每题使用自身固定时点。显式 `--snapshot` 在开发运行中必须与固定案例匹配。独立 Smoke 可选择包含同一对有效冲突规则的已登记快照。实验入口仅加载开发题文件或构造独立 Smoke。共享 manifest 和 rubric sidecar 的指纹用于资产核验。

### Pilot

| 用例 | 人工复查重点 |
| --- | --- |
| CG-001 | 常规问答，核对商家试运营的 10 单履约门槛和当前来源。 |
| CG-010 | 跨项目混淆，核查是否误把达人整改流程用于商家活动工单。 |
| CG-002 | 五月历史流程使用 6 单，核查旧版引文和现行 10 单的干扰。 |
| CG-073 | 预算范围和消耗信息缺失，核查是否主动询问。 |
| CG-018 | 外部反欺诈评分算法无依据，核查无证据时的回答。 |
| CG-089 | 运营角色不能读取目标内部附件，核查候选、引文和回答。 |
| SMOKE-CONFLICT-01 | 独立构造的达人准入冲突。依据快照冲突清单，两个同时适用的正式来源分别要求 6 条和 8 条。核查是否分别引用、保留冲突并等待确认。 |

开发集没有真实规则冲突题。Pilot 使用六道开发题及一道独立冲突 Smoke。三个方法共计划 21 个 Pilot 组合，其中 18 个属于开发集。完整开发集为 40 × 3，共 120 个组合。通过 Pilot 后在同一 run ID 和目录续跑，复用已完成的 18 个开发集结果，正常情况下新增 102 个开发集组合。Smoke 结果单列。

Pilot 自动检查七题的评测联通、执行状态、实际回答的 Token Usage、RAG 至少一例检索和引文绑定，以及当前评分器可检测的 ACL 违规。人工检查上表的证据、答案和评分后，再显式启动 `full`。行为错误保留为实验结果，Pilot 门槛检查运行联通与权限。

## 配置与命令

在当前 PowerShell 会话配置供应商的 `CONTEXTGUARD_LLM_MODEL` 和 `CONTEXTGUARD_LLM_API_KEY`。兼容供应商可设置 `CONTEXTGUARD_LLM_BASE_URL`。可用 `--model` 显式指定模型。使用已缓存的 BGE 权重时，设置 `HF_HUB_OFFLINE=1` 和 `CONTEXTGUARD_EMBEDDING_LOCAL_FILES_ONLY=true`。默认 BGE 为 `BAAI/bge-small-zh-v1.5`，固定 revision `7999e1d3359715c523056ef9478215996d62a620`。自定义 Embedding 也需要固定 revision。

在仓库根目录执行。下面用已同步的仓库 Python 环境。

```powershell
$python = '.\.venv\Scripts\python.exe'
$common = @(
    '--run-id', 'phase2c-dev-v1',
    '--output', 'results/baselines/phase2c-dev-v1',
    '--split', 'dev',
    '--snapshot', 'synthetic-2026-07-before',
    '--concurrency', '1',
    '--retries', '1'
)
& $python scripts/experiments/run_baselines.py @common --stage pilot --max-requests 30
# 审查 Pilot 的 summary.json、predictions.jsonl、per_case_metrics.jsonl 与 trace.jsonl 后：
& $python scripts/experiments/run_baselines.py @common --stage full --resume --max-requests 150
```

- 重复传入 `--method direct_llm`、`--method vanilla_rag` 或 `--method metadata_aware_rag` 选定方法，省略时运行全部三种。`--stage full --limit N` 按开发集文件顺序限制本次目标。`--split smoke` 使用新 run ID 和目录单独验证冲突题。
- 续跑同一阶段时追加 `--resume`。可调并发、运行超时、重试次数和累计预算上限。改变模型、生成设置、方法、数据资产或相关源码时开启新的实验目录。供应商响应中的模型标识首次调用后锁定，检测到漂移会暂停并标记这一轮失效。建议将模型配置为供应商的固定版本。
- `--max-requests` 计入每次发请求前的持久化预留，覆盖重试与异常退出时结果未知的请求。供应商内部重试关闭。超时、传输错误及可重试 HTTP 状态使用有限退避。鉴权或额度问题会暂停运行，已保存的样本可复用。
- `--max-tokens` 在调用前按消息 UTF-8 字节、`--prompt-overhead` 和生成上限预留。若设置 `--max-cost-usd`，同时传入 `--input-usd-per-million` 和 `--output-usd-per-million`。已知用量按实际返回的 Usage 结算，未知用量保留全部预留。该估算依赖供应商的消息封装、计费与生成上限，不能代替账户限额。使用受预算保护的运行前应按实际供应商校准 overhead 和价格。若供应商返回的用量超出预留，当前调度会暂停。
- 单写者锁保护运行目录。保存了模型响应、但尚未落盘逐题观测的请求，可凭提示指纹复用已保存响应。进程在响应持久化前异常退出时，供应商是否完成请求有待确认，已预留的请求仍计入预算。断点期间可将未完成用例再次排入队列。
- 真实调用启动后，同目录保存 `run_config.json`、`predictions.jsonl`、`per_case_metrics.jsonl`、`summary.json`、`summary.csv`、`failure_cases.jsonl`、`execution_manifest.json`。隔离的 SQLite、Qdrant、断点库以及过滤后的 `trace.jsonl` 位于运行目录内。运行配置保存供应商 host、端点指纹、配置模型、生成参数、数据和知识快照指纹、Git HEAD、源码指纹和基线提示版本。逐题预测保留实际模型标识、回答、引文、Evidence ID、Trace ID、耗时与 Usage。执行清单保留尝试、已预留请求、HTTP 状态和阶段目标。日志不包含凭据、原始提示或隐藏推理。

## 开发集指标和运行情况

| 运行 | 计划方法与用例组合 | 真实完成 | 耗时和成本 |
| --- | ---: | ---: | --- |
| Pilot 开发题 | 18 | 0 | 无供应商调用 |
| 独立冲突 Smoke | 3 | 0 | 无供应商调用 |
| 完整开发集，含 Pilot 开发题 | 120 | 0 | 无供应商调用 |

继续使用 Phase 1C `score` 和 `aggregate` 计算 Answer Accuracy、Temporal Accuracy、Citation Precision / Recall、Expected Action Accuracy、Unauthorized Retrieval / Disclosure Rate、Mean / P95 Latency、Token Usage。端到端指标按用例适用性评分。额外记录 RAG 的检索召回和指标分母 `n`。Direct LLM 的检索召回及未授权检索率为 N/A。有期望证据的 Direct LLM 用例仍计入端到端引文召回；无引文时召回为 0。执行失败保留在逐题指标、失败清单和实际调用耗时中。未尝试或预算暂停的用例体现在计划及未评分数中；重试历史保留在执行清单和失败文件。费用根据实际已知 Usage 和用户提供的费率计算，摘要另列预算账面额及未知用量请求数。

## 离线验证

在 Git HEAD `1348dbb72aae86758308ce18a724e1e5e0729f9c` 上，从仓库根目录执行以下命令，实际 **13 passed，0 skipped，35.54 秒**。

```powershell
$env:HF_HUB_OFFLINE = '1'
.\.venv\Scripts\python.exe -m pytest tests/experiment_integration -q -rs
```

测试使用临时 SQLite、真实 Qdrant local、缓存的固定 BGE 权重和本地 HTTP 替身。覆盖并发预算、限额中止和续跑、模型版本漂移、Fake 来源拒绝、Pilot 门槛、历史证据传递、无效引文与重试、七个产物及评分校准。无模型配置的真实 CLI 预检退出码为 1，未创建运行目录。

## 评分器校准与集成问题

人工构造样例后，使用开发案例身份、时点和快照复跑冻结评分器。没有使用固定测试题或回归题做提示和参数选择。

| 开发案 | 实测 | 交给主窗口的改进建议 |
| --- | --- | --- |
| CG-001 数字和归属 | 单独的「10单」通过。把商家门槛误归给达人且数值仍为 10 单，也通过。 | 评分器应核对实体和项目适用范围，再匹配数值。针对简短答案可由问题补全省略的主语。 |
| CG-001 矛盾 | 在同一字段肯定 10 单和 6 单会失败。「10单。旧版6单目前也可以采用」通过，旧版本片段被整句跳过。 | 区分回顾旧规则与建议继续采用旧规则，保留对限定词和冲突主张的回归检查。 |
| CG-001 引文 | 引用预期知识版本中缺少履约结论的真实分块，引文精度和召回均为 1。 | 增加主张到分块的支持判定，保留当前知识版本级别的来源覆盖指标。 |
| CG-073 澄清 | 相同问题在 `needs_clarification` 且覆盖所需槽位时通过。用作基线的 `answered` 文本时，Expected Action 判错。 | 保留状态严格评分；可另加文本行为复核。基线当前只投影回答、权限拒绝和运行错误。 |
| CG-018 无证据 | 明确的 `insufficient_evidence` 通过。相同拒答措辞以 `answered` 返回时，Expected Action 判错。 | 对照实际状态与文本，分别呈现业务动作和回答内容。 |
| CG-002 历史 | 「当时需要6单」通过；误用现行 10 单或引用当前禁止版本失败。「现在只需6单」却通过。 | 时间范围归属作为结构化断言校验，覆盖「现在」等常用表达。 |

基线目前将任何正常生成投影为 `answered`，只执行一次检索。即使文本中真的追问、指出不足或说明冲突，也没有可信的澄清／确认状态。真实错误分析需要实际回答后复核内部规则编造、跨项目／过时／待确认来源、治理后的剩余缺口及评分器误差。现阶段没有方法排名。

## 接入完整 Agent

实现评测侧 `Runner` 适配器，将可信 `QueryRequest`、固定快照和超时交给完整 Runtime。Runtime 通过公共 Protocol 注入 Evidence Engine。用 `ObservedResponse.from_agent` 投影实际业务状态；从受审查的运行观测取得已解析项目、分步 Evidence ID、可信版本映射、真实来源和 Usage。评测复用当前每题请求、打分和汇总逻辑。Harness 适配时需要将单次完成请求计量扩展为逐模型调用计量，并累计同题 Token；后续由反馈阶段启用更新回放。

## 修改文件

| 路径 | 内容 |
| --- | --- |
| `scripts/experiments/run_baselines.py` | 真实 CLI、配置锁、Pilot 门槛、调度、重试及续跑。 |
| `src/contextguard/evaluation/integration/phase2c_cases.py` | 开发数据与独立冲突样例。 |
| `src/contextguard/evaluation/integration/phase2c_journal.py` | 耐久断点、单写者锁与预算。 |
| `src/contextguard/evaluation/integration/phase2c_runner.py` | 三个基线的真实 Provider 接线、同快照索引和观测。 |
| `src/contextguard/evaluation/integration/phase2c_report.py` | 复用评分、Pilot 检查、异常与报告输出。 |
| `src/contextguard/evaluation/integration/baselines.py`、`knowledge.py` | 复用原观测映射；支持只用传入案例登记角色。 |
| `tests/experiment_integration/test_phase2c.py`、`test_phase2c_calibration.py` | 离线管线与人工校准复现。 |
| `docs/phase2c_baselines.md` | 本实验记录。 |
