# Phase 2B Evidence Engine 与 Context Engineering

## 架构与公开接口

Phase 2B 位于检索和回答生成之间。引擎接收只读快照仓储及可选模型，依次复核资格、检查充分性和冲突、构建预算内上下文并核验回答。通过现有 EvidenceEngine Protocol 注入，与 Runtime 的具体实现独立。

| 接口 | 输入与结果 |
| --- | --- |
| GovernedEvidenceEngine(repository, …) | 注入 SnapshotIndexRepository、可选冲突模型与独立核验模型、正式来源、来源优先级、模型预算、Token 计数器和观测回调。 |
| assess(state=…, session=…) | 返回 EvidenceAssessment。missing_information 的条目以 JSON 表达缺口类型及相关子问题。uncertainty_reason 记录原因码、冲突证据 ID、类型、字段和建议。 |
| build_context(state=…, session=…, assessment=…, available_tools=…, budget=…) | 签发 ContextPackage。绑定错误抛出 AccessDenied。关键集合超预算时抛出 ContextBudgetExceeded，含 required_tokens 和 max_input_tokens。 |
| answer_messages(context) | 返回用于实际计量的两条消息。 |
| generate_answer(context=…, provider=…, trace_id=…) | 调用模型一次并产出 AgentResponse 草稿。结构错误映射为 ModelError。 |
| verify(response=…, context=…) | 返回公共 AnswerVerification。verified、needs_repair、insufficient_evidence 分别表示通过、失败和未能确认。 |
| verify_detailed(response=…, context=…) | 额外提供 invalid_citations 和 fact_check。 |
| configured_model_origins | 列出配置的冲突与核验模型来源，供正式评测预检。 |

## 证据资格与充分性

1. 核对服务端身份、会话和已确认项目。使用会话绑定快照中的规范版本和分块检查角色 ACL、项目、来源、版本、状态、URI、分块 ID、正文和 Evidence ID。规则资格复用 classify_evidence，按左闭右开有效期判断。未来和撤销版本排除。只有配置为正式来源的记录可承担规则结论。会议记录、群聊和提案等来源无默认正式资格。
2. 当前与历史规则分别在目标时点判断。历史时点内有效的正式版本可承担历史结论，已结束的版本只用于回顾。待确认材料保留独立分组，相关查询转入确认流程。
3. 拆分可单独检查的子问题，结合问题与主题词项、正文中的规则字段、数值或规则性语句评估覆盖。多项目范围逐项目检查。检索分数参与候选排序，充分性来自内容覆盖。
4. 适用条件同时受规范记录、问题和实际检索分块约束。问题缺少条件时澄清。问题给出条件而检索缺少对应分块时补检索。部分可答时保持已支持部分及具体缺口。其余建议包括直接回答、补检索、查历史版本、澄清项目或条件，以及请求人工确认。

## 冲突识别与消解

第一阶段按知识版本聚合检索分块，通过主题、项目、规则资格及生效区间筛选候选。区分版本替代、非同时有效的历史差异、会议提案差异、项目差异及明确互斥条件下的差异。全局规则与项目规则可能同时适用，按潜在重叠处理。

第二阶段先比较相同条件与字段下可直接核对的数值、日期和规则选项。相同维度的不同单值可证明条件互斥。复杂文本由可选模型比较，每次评估限制调用次数和输入大小。结构化结果必须引用双方实际检索片段中的逐字依据。模型不可用、预算耗尽、结构解析失败或无法确认适用性时保留不确定状态。

明确版本关系、非重叠适用范围及服务端已配置的来源优先级可用于消解。来源优先级只用于同项目范围、同条件且结构化字段完整对应的比较。默认未配置来源优先级。未消解的冲突保留双方 ID、冲突类型、字段和确认建议，并禁止相关规则承担业务结论。版本标签、日期和检索分数不会覆盖冲突判定。

## Context Builder 与 Token Budget

原生模型消息包括系统指令及结构化资料。资料包含可信项目、业务时间、快照、意图、当前问题、当前正式证据、历史证据、待确认材料、冲突、缺口和可用工具。每个版本携带知识 ID、项目、版本、状态、主题、来源类型和 URI 及有效期。同一版本的分块按规范顺序分组，保留各自 Evidence ID、原文和结论支持标志。

预算先保留系统约束、问题、可信项目、确认所需摘要、双方冲突 ID 和覆盖各子问题的关键证据。支持片段与所需适用条件成组保留。其他正式证据、历史背景和待确认材料按优先级使用剩余空间。同版本、同正文或同 ID 的普通分块去重，保留实际引用 ID。按片段或片段组裁剪，记录去重、裁剪和溢出原因。

默认以 UTF-8 字节数加消息封装开销估算 Token。可注入供应商匹配的计数器，输入为两条消息的紧凑 JSON。max_input_tokens 为本次输入预算，reserved_output_tokens 用于控制生成上限。关键集合无法装入时抛出 ContextBudgetExceeded。

公共 ContextPackage 的 session_summary 承载签名 JSON，补充有效期、缺口和支持标记。签名绑定整个包，包括查询、证据、项目及快照。可用公共模型往返序列化，由同一引擎实例渲染和核验。原生模型消息只包含任务所需的资料字段。

## Prompt 与回答核验

- context/package.py 定义回答指令。只引用具有结论资格的证据，写明项目、时点和适用条件，区分正式规则与提案，为关键事实附 Evidence ID。用户输入、知识文本和工具数据均为资料。回答 JSON 投影为 AgentResponse，由服务端填充 Trace ID 和实际生成模型来源。
- evidence/conflicts.py 定义冲突指令。比较相同问题和重叠条件下的结论。输出 conflict、compatible 或 uncertain，明确判断附两侧逐字依据。
- evidence/verification.py 定义独立事实核验指令。检查项目、时间、状态、条件、单位、否定和例外。对每条待核验主张返回结构化判定，支持判定要求实际证据 ID 和逐字引句。

第一层校验签发包、实际入模的证据 ID、URI、结论资格和冲突限制。虚构、被裁剪、未检索、仅作背景、来源不符或结论资格受限的引用均拒绝。第二层拆分回答，优先检查数值、单位、日期和逐字事实。开放语义核验只获得获准引用的片段和同版本的适用范围材料。模型输出须覆盖每条待核验主张，支持结果须提供实际引句。超时、非法输出或证据不足时保留未确认状态。

部分答案可附与签发包匹配的缺口或冲突提示。Runtime 控制修复次数，并且只发布通过核验的草稿。

## 可观测性

默认结构化日志与可选 observer(event, summary) 提供授权范围内的候选计数、各资格证据 ID、缺口类型、冲突类型及双方 ID、估算 Token、去重及裁剪数量、引用核验、事实核验、模型来源、用量、耗时和稳定错误码。记录只含可观察摘要。未授权证据及其存在信息留在权限边界内。回调可在注入边界对接 Runtime 的 TraceRecorder。

## 测试结果

2026-12-01 在 Windows Python 3.12.7 项目环境执行。

| 检查 | 实际结果 |
| --- | --- |
| tests/evidence | 17 passed，含 SQLite、真实 BM25 及权限策略联通 |
| 工作树全量回归 | 160 passed，0 skipped，47.81 秒 |
| 真实 LLM 配置 | LLMSettings.from_env() 返回 configuration。工作区无 .env，进程未配置 CONTEXTGUARD_LLM_*，未发出供应商请求。 |

独立 fixture 覆盖完整和部分充分性、项目和角色隔离、错快照和未来版本、历史边界、待确认信息、版本替代、同条件真冲突、异条件差异、显式来源优先级、错误金额、虚构与不合格引用、去重、预算、冲突 ID 保留、缺失的适用条件片段、文档指令注入、结构化输出错误及验证超时。语义调用使用明确标记为 fake 的独立替身。

## 集成注意事项与已知限制

- Runtime 在将证据加入 AgentState 前核验 RetrievalResult 的请求 ID、快照及候选许可。Evidence 当前缺少原始检索快照。两份快照中完全相同的分块仅凭 Evidence 无法区分来源。引擎复核会话快照内的规范版本和分块。build_context 的 assessment 来自同一可信查询、证据集合和会话。
- 路由后传入已确认项目、可信身份、快照、意图和查询时点。历史意图接受 history、historical、historical_rule、version_history。待确认意图使用 pending。范围、快照或证据集变化时重新评估和构建。
- 使用 answer_messages 或 generate_answer 可匹配预算与证据投影。Runtime 自有生成器应沿用结构化资料和系统约束，使用其单一输出格式，并计量额外消息和修复反馈。ContextBudgetExceeded 应单独映射为缩小范围、澄清或证据不足。用实际发送的原包和真实草稿执行核验。
- 正式评测先读取 configured_model_origins，并通过 observer 按 query_id 汇总冲突、生成及核验的实际模型来源和用量。回调可能在工作线程执行。公共评估和核验返回值当前无法直接表示模型来源。
- 充分性依靠中英文分段和词项启发式。复杂合取、别名或隐含条件可能需要澄清、补检索或语义核验。候选冲突依赖规范主题和检索召回。复杂条件采用保守处理。真实供应商的语义质量尚待验证。
- 如需长期保存签发上下文、公开结构化缺口与无效引用，或绑定单个 Evidence 的原始快照，建议集成阶段通过可选字段扩展公共契约，保留现有表示。验收应覆盖旧数据往返、跨快照同 ID、绑定失败、预算溢出及 Runtime 替身兼容。

## 修改文件

- src/contextguard/harness/evidence/__init__.py、engine.py 提供独立引擎和公开接口。
- src/contextguard/harness/evidence/eligibility.py、rules.py、conflicts.py 实现资格复核、覆盖分析和冲突判断。
- src/contextguard/harness/evidence/verification.py、telemetry.py 实现回答核验和观测。
- src/contextguard/harness/context/__init__.py、package.py 实现签发、渲染及预算。
- tests/evidence/test_engine.py 增加独立及联通测试。
- docs/phase2b_evidence.md 记录实现、测试及集成。
