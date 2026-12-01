# Phase 2.4 Agent Harness 集成验收

2026-12-01 在 `.` 执行。完整 Agent、CLI 和四方法评测入口已接线。Phase 3A 与 3B 可并行开发。真实业务 Smoke 的各场景通过最后一轮已执行检查。单题 Pilot 跑完四种方法，质量门槛仍有未通过项。

## 应用入口

`contextguard.application.create_application(data, workspace)` 返回上下文管理器。在其中调用 `app.demo_identity(preset, project)` 生成模拟可信身份，以 `app.ask(identity, snapshot_id, question, as_of)` 连续对话。评测通过 `AgentEvaluationRunner` 提交可信 `QueryRequest`。CLI 用法见 [README](../README.md)。

应用组合 SQLite 仓储和接入服务、Permission Policy、真实 CPU BGE、Qdrant Dense、中文 BM25、RRF Hybrid、同范围的 Sparse 补检、Tool Registry、内存会话、Evidence Engine、LLM 和 JSONL Trace。更新前快照有 57 条记录及 459 个规范分块，更新后有 60 条及 483 个。各工作区持有独立的 Qdrant local 目录，退出时先等待 Runtime 线程，再释放索引与 HTTP。

模型提议经相同的 Action Schema、授权、预算和状态前置条件执行。只有一个可用且参数固定的步骤时由 Harness 选定，再走同一授权。检索以可信身份、时点、项目和快照预过滤。Evidence Engine 核对返回的分块及资格，识别证据缺口和有实质内容的冲突，签发实际输入消息。Runtime 仅在答案通过同一上下文的核验后发布。空缺可触发补检、澄清、确认或有限修复。项目切换清除旧范围材料，快照切换重新取证，澄清恢复原任务和时点。

V1 使用 ModelScope OpenAI-compatible `https://api-inference.modelscope.cn/v1`、`Qwen/Qwen3.5-35B-A3B`、非流式、`enable_thinking=false`。默认 JSON 动作，兼容纯文本 JSON，保留原生工具调用适配器。Embedding 用 CPU `BAAI/bge-small-zh-v1.5` revision `7999e1d3359715c523056ef9478215996d62a620`。隐藏推理字段和标记不进入记录。真实模式要求服务端配置的供应商与模型。

## 真实业务 Smoke

以下是各场景最后一次验证的实际结果。B、C、E 按表内连续轮次汇总。不同场景的最后一次验证来自不同轮次，完整用量计入下节。

| 场景 | 实际状态 | 验收 | 请求 | 已报 Token | 端到端耗时 |
| --- | --- | --- | ---: | ---: | ---: |
| A 正常问答 | answered | 规则及正式来源匹配 | 4 | 3,405 | 23.35 s |
| B 澄清恢复 | needs_clarification → answered | 同会话恢复及重新授权 | 5 | 3,840 | 6.32 s |
| C 追问与切换 | answered × 3 | 同项目追问和明确换项目均通过 | 12 | 10,550 | 17.17 s |
| D 历史规则 | answered | 5 月 15 日规则与历史来源匹配 | 4 | 3,890 | 23.20 s |
| E 未来与待确认规则 | answered × 2 | 只引用当时正式有效值 | 8 | 8,265 | 14.43 s |
| F 补检及证据不足 | insufficient_evidence | 实际执行补检后安全结束 | 4 | 2,020 | 3.39 s |
| G 同时有效的真实规则冲突 | needs_confirmation | 保留冲突并登记确认 | 5 | 2,638 | 22.06 s |
| H 越权请求 | access_denied | 在模型调用前拒绝 | 0 | — | 0.004 s |
| I 错误答案及修复 | 离线受控测试 | 金额、伪造引用、核验和修复边界 | — | — | — |
| J 错误与预算 | 离线受控测试 | 超时、失败、非法 JSON、重复动作与各预算 | — | — | — |

D 复验的 Trace `063eaa90465e45cc919b113696959e7a` 返回 6 单并引用 `data/raw/m_entry-v1.md`。Evidence ID 为 `ev-4f730e4a4b26f08f7a118c9f9e56ba938672268b20aea4f6775bc95522116202`。记录能核对 `get_version_history`、签发上下文、模型答复、核验和最终状态。

初轮 D 的回答被核验拦截。历史业务时点随后纳入可核验日期范围。初轮 F 的模型重复提交补检参数，后续加入同授权范围的 Sparse 补检及明确的重写提示。F 与 E 初轮共两次请求返回 API 错误且无用量，原日志未捕获 HTTP 状态，不能确认原因。E 的制作补贴复验曾由无关规则标题触发确认，加入问题相关性检查后通过。授权测试还检查模型实际输入。越权身份参数在 JSON 和文本回退均被拒绝，受限分块和识别出的文档指令未进入生成消息。

| 运行 | 实际请求 | 供应商已报 Token | 累计逐题端到端 |
| --- | ---: | ---: | ---: |
| 业务 Smoke 四轮 | 68 | 52,045 | 157.25 s |
| 四方法单题 Pilot | 7 | 6,076 | 22.56 s |
| 合计 | **75 / 80** | **58,121** | **179.81 s** |

两次请求缺用量。一处明显延迟来自冷启动及其后的首轮完整回答。业务日志逐轮保留模型、检索、Harness 和总耗时，以及澄清、冲突、核验和安全失败状态。请求数包含真实失败请求和复验。Smoke 的后续进程继承前轮已用计数，Pilot 账本使用扣减后的预算。未执行正式固定测试集、全开发集或全更新回归集。

本地记录为 `results/phase24-live.jsonl`、`results/phase24-live-recheck.jsonl`、`results/phase24-live-governance.jsonl` 和 `results/phase24-live-final.jsonl`。离线记录 `results/phase24-offline-final-validation.jsonl` 使用 Fake LLM 和真实 BGE/Qdrant，12 轮检查通过。另在 Windows CLI 交互入口通过管道实际测试了澄清、恢复、同项目追问、项目切换、重置及退出。

## 四方法评测及评分校准

统一入口 `scripts/experiments/run_baselines.py` 支持 `direct_llm`、`vanilla_rag`、`metadata_aware_rag` 和 `contextguard_agent`。四法共用模型配置、生成温度和上限、身份、时点、快照和评测器。Direct 无检索，Vanilla 只使用 ACL 内 Dense，Metadata-aware 执行治理和混合排序，Agent 携带动态工具、会话和核验。账本为同一用例的多次模型调用分别计量，支持续跑、重试、并发限制、请求和 Token 预算及配置费率后的费用预算。正式入口拒绝 Fake 来源。Judge 的用量与被测方法分开。

下列结果来自同一道开发题 CG-001 的实际 Pilot，记录保留在 `results/baselines/phase24-pilot/`。结果反映本次联通和该题表现。

| 方法 | 状态 | 请求 | Token | 耗时 | 结果 |
| --- | --- | ---: | ---: | ---: | --- |
| Direct LLM | answered | 1 | 175 | 3.75 s | 事实匹配，直接生成无引文 |
| Vanilla RAG | answered | 1 | 756 | 3.84 s | 五条引文，答案未通过 |
| Metadata-aware RAG | answered | 1 | 1,064 | 2.88 s | 事实匹配，未返回可观察引文 |
| ContextGuard Agent | insufficient_evidence | 4 | 4,081 | 12.09 s | 未放行答案 |

四种方法均已逐题计分，没有执行错误。Pilot 的引用与生成检查未通过，保留真实失败。该轮 Agent 先检索再两次尝试生成，最终止于答案核验或无支持输出，没有发布草稿。不能从单题推断方法优劣。

评分版本 `evaluator_v2`。旧版对错误项目但金额相同的答案、带正确历史值却声称是当前规则的答案、真实但无支撑的引文分块会产生正判。校准更新后，前两者判错，第三者仍显示引文真实和有资格，但分块支持度为 0。真实支持分块及对应正确事实得到支持判定。条件检查联合规则字段、项目、查询上下文、明示适用条件和时态。开放语义或缺少实际分块时支持度保留未确定，可由隔离 Judge 或人工复核。此变化是评分标准校准。

## 回归与时序

- 集成前，使用 `python -m pytest -q -rs` 实测 **179 passed，0 failed，0 skipped**。此前直接使用 pytest 命令时有 2 个脚本模块导入错误，已在 pytest 配置中修复。
- 集成后使用锁定的 retrieval、embedding、web extras 实测 **189 passed，0 failed，0 skipped，50.10 秒**。覆盖真实 Evidence Engine、SQLite 与混合检索、多轮和跨项目、准备契约、模型预算、恶意参数及四方法接线。
- Phase 2.3 时序失败未以原条件稳定复现。检查发现使用实际唤醒时间分类可能让调度边界不准确，现根据限制该次等待的截止时间分类，并用受控的等待结束测试。原同步超时断言保留。

## Phase 3 边界与限制

3A 负责 `src/contextguard/feedback/`、`tests/feedback/`、`scripts/feedback/`、`results/regression/`、`docs/phase3a_feedback.md`。3B 负责 `app/`、`tests/app/`、`scripts/web/`、`docs/phase3b_web.md`。9 个归属路径无重叠。已验证 FastAPI 0.165.0、Streamlit 1.67.0、Uvicorn 0.55.0 导入。公共接口、Application Factory、Runtime、Evidence Engine、基础仓储和检索在并行期冻结。

治理契约覆盖反馈、审批、准备候选快照及索引、回归门槛、原子切换与回退。Web 契约覆盖可信模拟身份、会话、回答、澄清、证据、脱敏 Trace、知识及版本、反馈与报告。3B 可用明确标记的替身开发，无需访问基础 SQLite，双方各用独立数据库、索引和输出。[公共契约](contracts.md)

会话存储当前是进程内 CAS。自然日期入口仅识别明确完整日期，其他时点由调用方显式提供。同步线程在超时后不能强杀，应用退出等待已发出的受限调用结束。跨时点比较、开放语义评分、真实规模性能和 Pilot 质量仍待后续验证。完整反馈发布和 Web UI 留给 Phase 3，当前业务结果未由用户人工复核。

## Git 验收

本地集成提交为 `ba1c259b80d9ae61989877950028868cfaa9ccc5`。固定评测资产及 `uv.lock` 无变更。暂存区的敏感模式及运行文件检查通过，最大的改动文件为 33,973 字节的 Python 源码。密钥、.env、模型缓存、数据库及运行日志均保留在本地忽略路径。无公开远程及推送。
