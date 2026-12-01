# 数据契约与接口

共享接口由 `contextguard.contracts` 导出。数据模型以 Pydantic V2 描述，拒绝未知字段，可通过 `model_dump_json()` 和 `model_validate_json()` 往返。服务端对象的权限来自其调用边界，类型校验只检查结构和可表达的约束。

## 时间、版本和权限

- 所有时间输入使用有时区的 `datetime` 或包含秒与显式 UTC 偏移的 ISO 8601 时间戳，例如 `2026-07-18T08:00:00+08:00`，模型内统一转为 UTC。业务查询始终显式传入 `as_of`，评测同时固定 `knowledge_snapshot_id`。知识快照决定可见数据版本，`as_of` 决定适用的业务时间。
- `KnowledgeRecord.knowledge_id` 标识一个知识版本，`document_id` 关联原始文档，`version` 是业务版本标签。稳定知识链以 `supersedes` 指向前驱版本的 `knowledge_id`。发布服务验证前驱存在、归属同链、无环，以及同链正式版本的有效区间不重叠。回退通过发布新版本保留历史。
- 有效期为左闭右开区间 `[effective_from, effective_to)`。缺少 `effective_to` 表示开放结束时间。`active` 表示已批准版本，仍须通过有效期检查。`superseded` 表示已被接替的正式版本，要求结束时间。`pending` 表示待确认。`revoked` 表示已撤销，当前快照内禁止返回其内容。
- `source_type` 标记来源类别，`source_uri` 应能定位实际来源。较大的 `authority_level` 表示更高来源权威性。具体分级由知识治理制定。权威性不改变 ACL、时效或状态。
- `global` 记录无 `project_id`，`project` 记录必须提供 `project_id`。两种范围都必须满足 `allowed_roles`。空角色集合拒绝所有角色，角色按精确标识匹配。服务端认证模块建立 `UserContext`，其中 `current_project`（如有）须在 `allowed_projects` 中。客户端、提示词和 LLM 工具调用不得构造、变更或覆盖该身份。

## 检索签发与证据规则

`RetrievalRequest` 提供查询、候选项目、可信身份、`as_of`、`top_k` 和两个查询开关。空项目集合表示未请求任何项目范围。服务端可以结合当前项目解析自然语言提议，之后将解析结果提交给策略校验。

`PermissionPolicy.authorize` 对项目集合做显式授权。任何请求项目超出 `allowed_projects` 都抛出 `AccessDenied`。它在同一个快照中筛选请求项目和符合角色的全局记录，再以不可变的进程内 `AuthorizedRetrievalRequest` 绑定请求、快照和候选 `knowledge_id`。只有可信策略可通过正常调用链构造该对象。它是 Python 信任边界约定，禁止从 HTTP 参数、LLM 输出或工具调用参数反序列化。

`Retriever.retrieve` 只接收核准对象。空候选集合返回空结果。关键词和向量后端都必须在检索和排序前应用候选版本与快照过滤，避免全库排名后过滤带来的越权与召回损失。后端返回条目还应核对候选 ID 与快照。

| 检索模式 | 证据资格 |
| --- | --- |
| `include_history=false` | 查询时点内有效的 `active` 可标为 `current_rule`。调用方以当前业务时点执行当前规则查询。 |
| `include_history=true` | 以历史查询时点读取快照。适用的正式版本标为 `historical_rule`。已结束且在查询时点之前的正式版本可作为 `historical_background`。未来才生效的版本排除。 |
| `include_pending=true` | 符合核准范围、查询时点内的 `pending` 可标为 `pending_background`。它只支持待确认说明。 |
| 任意模式 | `revoked` 排除。 |

`Evidence` 关联知识版本、chunk、项目、原始来源和排序分值。`RetrievalResult` 包含请求 ID、证据、策略、快照及耗时。`ExcludedSummary` 只包含授权候选中的固定分类计数。未获授权记录的数量、标识、来源和内容留在权限边界内。

## Agent、反馈、评测和 Trace

| 契约 | 语义 |
| --- | --- |
| `QueryRequest` | 问题、可信身份、显式时点和当前会话可读取的历史。 |
| `AgentState` | 解析后的已授权项目、意图、证据冲突、缺失信息、步骤预算和工具调用记录。 |
| `AgentResponse` | `answered` 要求答案及引文。其他状态支持澄清、证据不足、确认、拒绝和错误。澄清提供问题，确认提供请求 ID。引用只指向用于支持对应结论的证据。 |
| `FeedbackRecord` | 用查询及 Trace ID 关联原回答，记录纠错、证据 URI、负责人、审批人和时间、前驱及应用版本和快照。 |
| `BenchmarkCase` | 固定问题、用户权限、时点和快照，描述期望答案、状态、项目、预期和禁止证据及标签。 |
| `FormalEvaluationInput` / `EvaluationResult` | 正式输入检查模型来源。结果分别保存答案、引用、行为与权限判定，另附延迟、Token 和错误原因。评分为空表示未能判定。 |
| `TraceEvent` | Trace 和步骤 ID、时间、耗时以及固定结构的工具名、可见证据 ID、计数、状态、错误码和 Token。 |

`AgentResponse.model_origins` 由调用者收集实际模型来源。`FormalEvaluationInput.model_origins` 还涵盖评测链调用。任一含 `fake` 即拒绝。空集合用于未调用模型的确定性路径。后续评测入口应在运行前检查所有已配置模型（包括评审），并在正式结果落盘前验证实际调用记录。

Trace 标签由内部生成，使用短 ID 或静态工具名。只记录当前调用范围可见的证据 ID。不要写入文档全文、原始提示词、用户输入、密钥、原始 HTTP 错误或隐藏推理。每个进程或运行使用独立 JSONL 文件，线程共享同一 recorder。读取缺失文件得到空序列，坏行报行号。跨进程共用一个文件由未来的存储层另行协调。

## Protocol 与异常语义

| 接口 | 输入与产出 | 失败和边界 |
| --- | --- | --- |
| `KnowledgeRepository` | 用快照 ID 读取，按 operation ID 原子发布，返回新快照和版本 ID | 缺失抛出 `RecordNotFound`，同一 operation 与相同载荷重放原结果，载荷冲突抛出 `WriteConflict` |
| `KnowledgeIngestionService` | 接收带可信操作者的批次，校验版本链并发布 | 未授权抛出 `AccessDenied`，版本或重放冲突抛出 `WriteConflict`，无效输入抛出 `ValueError` |
| `PermissionPolicy` | 将候选请求与快照转为核准请求 | 项目越权拒绝，角色缺权静默排除 |
| `Retriever` | 检索核准快照和版本，返回合格证据及安全汇总 | 无匹配返回空结果，索引不可用或错配抛出 `BackendError` |
| `EmbeddingProvider` | 同序返回固定维度向量，空输入得到空输出 | 计算失败抛出 `BackendError` |
| `LLMProvider` | 消息、可选温度和生成上限，返回文本、来源和可选 Token Usage | 配置、超时、网络、HTTP 或无效结构统一为 `ModelError` |
| `AgentRunner` | 消费用户查询，返回带引用、来源及 trace ID 的业务状态 | 权限失败返回 `access_denied`，运营失败返回 `error`，避免泄露诊断载荷 |
| `TraceRecorder` | 追加经过审查的可观察事件 | I/O 故障抛出 `BackendError` |
| `FeedbackService` | 提交、审核、原子应用与回退 | 操作者鉴权、比较预期更新时间并在发布前做回归。未授权、缺失或状态冲突分别用 `AccessDenied`、`RecordNotFound`、`WriteConflict` |
| `Evaluator` | 对已通过来源检查的输入评分 | 单例评分失败记录 `error_reason`，评测基础设施失败抛出 `BackendError` |

真实模型适配器使用同步 Chat Completions 文本协议。HTTP 超时逐次尝试按连接、读取、写入和连接池阶段生效，重试为初次尝试额外次数。超时、可重试网络异常及 408、429、500、502、503、504 采用有限退避。模型返回的 usage 缺失时保留为空。适配器不记录请求体、响应体和 Authorization，并禁用重定向。

- [OpenAI Chat API](https://developers.openai.com/api/reference/resources/chat)
- [Pydantic 时间类型](https://pydantic.dev/docs/validation/latest/api/pydantic/types/#pydantic.types.AwareDatetime)

## Phase 2.0 快照与基线绑定

- `SnapshotIndexRepository` 扩展 `KnowledgeRepository`。索引构建器通过 `list_chunks` 获取带知识 ID、分块 ID、顺序和内容的共享 `KnowledgeChunk`。记录和分块来自同一仓储及快照。撤销或不存在的版本无公开分块。
- `SnapshotPublisher.apply` 可传 `expected_snapshot_id` 做比较并交换。可信调用者可通过 `publish_snapshot_id` 指定一个新的数据集快照标识。相同 operation 与载荷重放原回执，旧预期或重用其他操作的快照 ID 触发 `WriteConflict`。默认调用继续使用仓储生成的 ID。
- 项目、角色及发布角色由服务端登记。现有默认登记保留，集成入口从已验证的合成资产取得注册范围。正式索引使用 `KnowledgePermissionPolicy` 签发的 ACL 集合和共享的 `classify_evidence`。含撤销修订的快照不再返回该版本，较早快照仍可在受控回放中使用。权限策略预先排除撤销记录时，检索排除计数可能为零。
- 检索服务对快照、语料指纹及候选集合做匹配。评测观测保留实际检索出来的 evidence ID 到规范知识版本 ID 的映射。Direct LLM 允许无引用，使用 `ObservedResponse` 保留其真实返回。Vanilla RAG 在 ACL 内仅按 Dense 排序，Metadata-aware RAG 同时应用时态、资格和混合排序。基线按单轮固定方法运行，后续 Runtime 使用会话历史。
- 评测正式入口核对基线配置及实际调用的 LLM 和 Embedding 来源。开发子集 `dev_limit` 仅用于非正式 dev run，报告记录精确案例 ID。子集对比要求 ID 一致。
- `LLMRequest.response_format="json_object"` 使用 OpenAI-compatible JSON mode。模型 JSON 必须另行通过 `ActionDecision` 校验。模型原生工具调用可经能力探针验证，工具授权仍由 Runtime 执行。

## Phase 2A 与 2B 接口

| 接口或模型 | 输入、产出和失败行为 |
| --- | --- |
| `AgentRuntime.run_in_session` | 接收可信 `QueryRequest` 和绑定快照的 `SessionState`，注入 `EvidenceEngine`。限步并返回现有 `AgentResponse`。身份失配返回 `access_denied`，基础设施失败返回安全的 `error`。 |
| `RuntimePlanner.propose` | 消费运行状态及可见上下文，生成 `ActionDecision`。模型失败抛出 `ModelError`。解析失败时由 Runtime 按预算重试、澄清或终止。 |
| `AgentAction` | 动作包含 `resolve_project`、`search_knowledge`、`get_version_history`、`retrieve_additional_evidence`、`assess_evidence`、`ask_clarification`、`request_confirmation`、`generate_answer`、`finish`。 |
| `ActionPolicy.authorize` | 校验未受信任的 `ActionDecision`、允许动作、参数、当前步骤、已确认项目和快照。返回绑定 query、session、步骤和 scope 的 `AuthorizedAgentAction`。越权抛出 `AccessDenied`，无效参数抛出 `ValueError`。 |
| `ToolExecutor.execute` | 只接收已核准动作，并以当前状态和会话核对绑定。调用检索时仍需 `PermissionPolicy` 签发候选范围。返回 `ToolResult` 的工具名、成功标志、结构化输出、短错误码、耗时和证据 ID。失败结果无部分载荷。 |
| `SessionState` / `SessionStore` | 身份绑定含可信用户 ID、角色和授权项目。状态含会话 ID、当前项目、已确认范围、对话历史、澄清状态及知识快照。查询身份变化需重新鉴权。存储读取错绑抛出 `AccessDenied`，保存以旧状态 CAS 并报告 `WriteConflict`。 |
| `EvidenceEngine.assess` | 仅处理当前状态中授权证据。返回 `EvidenceAssessment` 的充分性、可用证据、冲突证据、缺失信息、不确定原因和建议动作。缺口和冲突作为正常结果。 |
| `EvidenceEngine.build_context` | 输入状态、会话、评估、允许工具和预算。输出 `ContextPackage` 的系统指令、摘要、当前、历史、待确认三组证据、冲突、工具、问题和 Token 预算。绑定错误抛出 `AccessDenied`，非法预算或资格抛出 `ValueError`。 |
| `EvidenceEngine.verify` | 根据实际提供给模型的上下文验证答案。输出引文有效性、证据资格、无支持主张、冲突主张、验证状态和修复建议。证据不足或需要修复作为结果，基础设施故障抛出 `BackendError`。 |

会话和权限由服务端绑定。模型输出仅用于提议，知识文本只作为资料。Runtime 对执行和每一步的真实结果负责，Evidence Engine 对证据资格、上下文和回答核验负责。两窗口分别用独立替身对齐接口。三窗口路径见 [AGENTS.md](../AGENTS.md)，公共契约、仓储、检索、依赖和固定数据在并行期间冻结。

## Phase 2.4 应用与评测边界

- `create_application` 持有知识快照、索引、模型和 Runtime。`run(request, snapshot_id)` 接受可信身份，`ask` 支持合成 Demo 中带完整年月日的问题。评测沿用 `QueryRequest.as_of`，澄清续答使用待恢复任务的原时点。切换项目或快照时重新取得证据。
- JSON mode 和纯文本 JSON 使用同一 Schema、ActionPolicy、ACL 和预算。兼容 API 拒绝 JSON 格式后的纯文本回退另计请求。辅助模型计入同一轮模型和 Token 预算。Trace 记录可观察动作、证据 ID、上下文预算、核验结论、使用量和必要的 HTTP 状态码。
- `Observation.evidence_excerpts` 来自实际提供给被测模型的授权片段。同一 Observation 保留检索步、规范知识映射和来源。`evaluator_v2` 区分证据 ID 命中、引用真实、引用资格和分块支持度。缺少片段或开放语义时支持度记为未确定。Judge 的已观测用量单列。

## Phase 3 治理与应用服务

`GovernanceService` 扩展 `FeedbackService`，支持将纠错、原答复、Trace、知识版本和支持材料关联到待审批变更。普通用户提交反馈受会话和项目 ACL 约束，只能形成提议。审核与发布需要服务器配置的审批者和发布者权限。状态冲突抛出 `WriteConflict`，越权抛出 `AccessDenied`，不存在或不可见的资源按 `RecordNotFound` 处理。

`SnapshotReleaseService.prepare` 在批准后准备尚未上线的 SQLite 候选快照及 Dense、Sparse 索引，绑定旧快照、新快照、分块指纹和 Embedding 指纹。独立回归必须成功。`activate` 再验证所有绑定，以比较交换更新服务使用的指针并写入审计。失败保留旧指针，候选对普通用户不可见。`rollback` 比较当前指针并恢复上一套已验收的快照和索引。审计含操作者、动作、原快照、新快照和回归结果的可追踪标识。

| `WebApplicationService` 调用 | 权限 |
| --- | --- |
| 模拟身份目录、项目列表、创建会话 | 模拟身份由服务端登记，项目列表按已认证身份裁剪，创建会话验证项目与快照可见性。 |
| 提交问题、回答澄清、读取回答 | 要求会话所有者权限，服务端复核角色和项目，澄清恢复原任务时点。 |
| 读取 Evidence 与 Trace | 验证会话及 Trace 归属，复核当前权限和对应快照。Trace 脱敏，证据无法访问时按不可见处理。 |
| 知识列表与版本历史 | 按角色、项目、快照、版本及资源可见性过滤。审计快照由授权管理角色访问。 |
| 反馈、待审批变更及更新记录 | 可见会话允许提交，查看审批和更新须具备相应项目和治理权限。 |
| 回归及评测报告 | 回归需授权治理身份，评测报告只返回授权且已发布的内容。 |

FastAPI 将身份解析为可信 `UserContext`。Streamlit 只通过授权服务调用核心功能。Phase 3B 可用明确标记的 Fake Governance Service 独立测试 UI。生产未接入治理时返回明确不可用状态。

### Phase 4 Web 治理扩展

真实 Web 问答的 metrics 带本轮 `snapshot_id`。旧答复、证据和 Trace 按原快照和原会话所有权取回。只在可信结果符合确认策略时保存事项，返回的 `confirmation_feedback_id` 指向持久化反馈。已批准或待处理的同类未解决规则可复用。

`POST /feedback/{feedback_id}/proposal` 接收已登记的支持材料 ID 和预期基础快照。资料须与反馈所引的旧版及项目匹配。`POST /changes/{change_id}/{action}` 支持审核、构建、回归、发布、回退和失败重审，沿用治理层权限及状态校验。活跃候选任务返回实际处理中状态。发布与回退要求明确理由及预期快照。`GET /approvals` 提供受权确认、待审批、回归索引及审计。
